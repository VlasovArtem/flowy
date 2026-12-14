"""The CI workflow: its settings, and the behaviour of its "Tools" and "Tests" step scripts."""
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

    def job(self):
        job = self.wf.get("jobs", {}).get("test")
        self.assertIsNotNone(job, "the workflow has no job `test`")
        return job

    def step(self, name):
        for step in self.job().get("steps", []):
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

    @staticmethod
    def suite(summary, code=0):
        """A `python3` stub that ends like a unittest run: the summary on stderr."""
        return f"printf '%s\\n' {shlex.quote(summary)} >&2\nexit {code}"

    def test_triggers(self):
        on = self.wf.get("on", {})
        self.assertIn("pull_request", on)
        filters = on["pull_request"] or {}
        for key in ("branches", "branches-ignore", "paths", "paths-ignore"):
            self.assertNotIn(key, filters)
        self.assertEqual((on.get("push") or {}).get("branches"), ["main"])
        self.assertNotIn("pull_request_target", on)

    def test_runner_and_test_command(self):
        self.assertEqual(self.job().get("runs-on"), "ubuntu-24.04")
        self.assertIn("python3 -m unittest discover -s tests -t .", self.step("Tests").get("run", ""))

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

    def test_skipped_test_fails_the_step(self):
        for summary, passes in (
            ("OK (skipped=7)", False),
            ("OK", True),
            ("OK (expected failures=1, skipped=2)", False),
            # test output that only mentions a skip count is not the summary line
            ("render: (skipped=3)\nOK", True),
        ):
            with self.subTest(summary=summary):
                r = self.run_step("Tests", {"python3": self.suite(summary)})
                check = self.assertEqual if passes else self.assertNotEqual
                check(r.returncode, 0, r.stdout + r.stderr)

    def test_failing_suite_fails_the_step(self):
        r = self.run_step("Tests", {"python3": self.suite("FAILED (failures=1)", 1)})
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.step("Tests").get("shell"), "bash")
        for name, job in self.wf["jobs"].items():
            self.assertNotIn("continue-on-error", job, name)
            for step in job.get("steps", []):
                self.assertNotIn("continue-on-error", step, step.get("name"))

    def test_read_only_token_and_no_secrets(self):
        self.assertEqual(self.wf.get("permissions"), {"contents": "read"})
        self.job()
        for name, job in self.wf["jobs"].items():
            self.assertNotIn("permissions", job, name)
        self.assertNotIn("secrets.", self.raw)
        checkouts = [s for s in self.job().get("steps", []) if s.get("uses", "").startswith("actions/checkout@")]
        self.assertEqual(len(checkouts), 1)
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
