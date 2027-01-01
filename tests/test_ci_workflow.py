"""The CI workflow: its settings, the behaviour of the "Tools" step script, and the shape of the "Tests" step."""
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import tempfile
import unittest

from tests.helpers import ROOT

WORKFLOW = ROOT / ".github" / "workflows" / "ci.yml"
YQ_VERSION = "yq (https://github.com/mikefarah/yq/) version v4.54.3"
TOOLS = ("zsh", "yq", "git", "gh", "shellcheck", "python3")


@unittest.skipUnless(shutil.which("yq"), "yq is needed to read the workflow")
class CiWorkflowTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.raw = ""
        cls.wf = {}
        if WORKFLOW.is_file():
            cls.raw = WORKFLOW.read_text()
            r = subprocess.run(["yq", "-o=json", ".", str(WORKFLOW)], capture_output=True, text=True, check=True)
            cls.wf = json.loads(r.stdout)

    def job(self, name="test"):
        job = self.wf.get("jobs", {}).get(name)
        self.assertIsNotNone(job, "the workflow has no job `%s`" % name)
        return job

    def step(self, name, job="test"):
        for step in self.job(job).get("steps", []):
            if step.get("name") == name:
                return step
        self.fail(f"the job `test` has no step named {name!r}")

    def run_step(self, name, stubs):
        """Run a step's script as Actions does, with `stubs` ({command: sh body}) first on PATH."""
        script = self.step(name).get("run", "")
        self.assertTrue(script, f"step {name!r} has no `run` script")
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            for d in ("bin", "work", "runner"):
                (base / d).mkdir()
            for cmd, body in stubs.items():
                p = base / "bin" / cmd
                p.write_text(f"#!/bin/sh\n{body}\n")
                p.chmod(0o755)
            env = {"PATH": f"{base / 'bin'}:/usr/bin:/bin", "RUNNER_TEMP": str(base / "runner"),
                   "HOME": str(base / "work"), "CI": "true"}
            return subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
                                  cwd=base / "work", env=env, capture_output=True, text=True, timeout=60)

    def test_triggers(self):
        on = self.wf.get("on", {})
        self.assertIn("pull_request", on)
        filters = on["pull_request"] or {}
        for key in ("branches", "branches-ignore", "paths", "paths-ignore"):
            self.assertNotIn(key, filters)
        self.assertEqual((on.get("push") or {}).get("branches"), ["main"])
        self.assertIn("schedule", on)
        self.assertIn("workflow_dispatch", on)
        self.assertNotIn("pull_request_target", on)

    def test_a_new_push_cancels_only_the_same_pull_requests_run(self):
        concurrency = self.wf.get("concurrency", {})
        self.assertEqual(concurrency.get("group"), "ci-${{ github.event.pull_request.number || github.run_id }}")
        self.assertIs(concurrency.get("cancel-in-progress"), True)

    def test_runner_and_both_blocking_test_commands(self):
        self.assertEqual(self.job().get("runs-on"), "ubuntu-24.04")
        self.assertEqual(self.job("integration").get("runs-on"), "ubuntu-24.04")
        for name, job, command in (("Unit tests", "test", "tests/run-parallel --suite unit"),
                                   ("Integration tests", "integration",
                                    "tests/run-parallel --suite integration --without-browser "
                                    "--partition ${{ matrix.partition }}/4")):
            with self.subTest(step=name):
                step = self.step(name, job)
                self.assertEqual(step.get("run", "").strip(), command)
                self.assertEqual(step.get("shell"), "bash")
        names = [st.get("name") for st in self.job().get("steps", [])]
        self.assertNotIn("Integration tests", names)

    def test_integration_runs_as_four_partitions_that_cover_the_suite(self):
        job = self.job("integration")
        self.assertEqual(job["strategy"]["matrix"]["partition"], [1, 2, 3, 4])
        self.assertIs(job["strategy"]["fail-fast"], False)
        run = self.step("Integration tests", "integration")["run"]
        self.assertIn("--partition ${{ matrix.partition }}/4", run)
        self.assertEqual(run.count("--suite"), 1)
        for name in ("Install", "Tools"):
            self.assertEqual(self.step(name, "integration").get("run"), self.step(name).get("run"))
        for name in ("Lint", "Syntax check", "Unit tests"):
            self.assertNotIn(name, [st.get("name") for st in job["steps"]])
        for name in ("Lint", "Syntax check", "Unit tests"):
            self.step(name)

    def test_one_check_fails_when_any_job_fails(self):
        job = self.job("ci")
        self.assertEqual(sorted(job["needs"]), ["browser", "integration", "test"])
        self.assertIn("always()", job["if"])
        script = job["steps"][0]["run"]
        for results, code in (("success success success success success", 0),
                              ("success failure success success success", 1),
                              ("success cancelled success success success", 1),
                              ("skipped success success success success", 1)):
            with self.subTest(results=results):
                env = {"PATH": os.environ["PATH"], "RESULTS": results}
                r = subprocess.run(["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c", script],
                                   env=env, capture_output=True, text=True)
                self.assertEqual(r.returncode, code, r.stdout + r.stderr)

    def test_only_the_browser_job_installs_a_browser_for_a_pr(self):
        installs = [name for name, job in self.wf["jobs"].items()
                    if any(st.get("name") == "Install browser" for st in job.get("steps", []))]
        self.assertEqual(sorted(installs), ["all-tests", "browser"])
        self.assertEqual(self.step("Browser tests", "browser").get("run", "").strip(),
                         "tests/run-parallel tests.test_flowy_visual_capture tests.test_flowy_visual_run")
        self.assertIn("browser", self.job("ci").get("needs", []))

    def test_all_tests_job_is_scheduled_and_fails_visibly(self):
        self.assertEqual(self.job().get("timeout-minutes"), 20)
        on = self.wf.get("on", {})
        self.assertIn("schedule", on)
        self.assertIn("workflow_dispatch", on)
        job = self.wf.get("jobs", {}).get("all-tests")
        self.assertIsNotNone(job, "the workflow has no job `all-tests`")
        self.assertNotIn("continue-on-error", job)  # a red nightly run must show as failed
        cond = job.get("if", "")
        self.assertIn("schedule", cond)
        self.assertIn("workflow_dispatch", cond)
        self.assertNotIn("pull_request", cond)
        runs = [str(st.get("run", "")).strip() for st in job.get("steps", [])]
        self.assertIn("tests/run-parallel --all", runs)

    def test_tools_step_fails_on_missing_tool(self):
        stubs = {t: "exit 0" for t in TOOLS}
        stubs["yq"] = f"echo {shlex.quote(YQ_VERSION)}"
        r = self.run_step("Tools", stubs)
        self.assertEqual(r.returncode, 0, r.stderr)
        for tool in TOOLS:
            with self.subTest(missing=tool):
                self.assertNotEqual(self.run_step("Tools", {**stubs, tool: "exit 127"}).returncode, 0)
        with self.subTest("other yq"):
            self.assertNotEqual(self.run_step("Tools", {**stubs, "yq": "echo 'yq 3.4.0'"}).returncode, 0)

    def test_both_suite_steps_run_in_bash_and_can_fail(self):
        self.assertEqual(self.step("Unit tests").get("shell"), "bash")
        self.assertEqual(self.step("Integration tests", "integration").get("shell"), "bash")
        for name, job in self.wf["jobs"].items():
            if name != "all-tests":  # the scheduled --all job is non-blocking by design (AC-3)
                self.assertNotIn("continue-on-error", job, name)
            for step in job.get("steps", []):
                self.assertNotIn("continue-on-error", step, step.get("name"))

    def test_read_only_token_and_no_secrets(self):
        self.assertEqual(self.wf.get("permissions"), {"contents": "read"})
        self.job()
        for name, job in self.wf["jobs"].items():
            self.assertNotIn("permissions", job, name)
        self.assertNotIn("secrets.", self.raw)
        for job in ("test", "integration"):
            checkouts = [s for s in self.job(job).get("steps", []) if s.get("uses", "").startswith("actions/checkout@")]
            self.assertEqual(len(checkouts), 1, job)
            self.assertIs(checkouts[0].get("with", {}).get("persist-credentials"), False)

    def test_lint_and_syntax_steps(self):
        lint = self.step("Lint").get("run", "")
        self.assertIn("shellcheck -S warning", lint)
        self.assertIn("bin/* adapters/agents/* install tui/board", lint)
        syntax = self.step("Syntax check").get("run", "")
        self.assertIn("compile(", syntax)
        self.assertIn("zsh -n", syntax)

    def test_adr_and_readme(self):
        adr = ROOT / "docs" / "adr" / "0016-ci-on-github-actions.md"
        self.assertTrue(adr.is_file(), f"{adr} is missing")
        self.assertIn("Status: Accepted", adr.read_text())
        self.assertIn(os.path.relpath(WORKFLOW, ROOT), (ROOT / "README.md").read_text())


if __name__ == "__main__":
    unittest.main()
