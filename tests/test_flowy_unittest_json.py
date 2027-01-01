"""bin/flowy-unittest-json: unittest results as `go test -json`-shaped events (ADR 0006), and `red` over them."""
import json
import os
import pathlib
import shlex
import subprocess
import sys
import tempfile
import textwrap
import unittest

from tests.helpers import BIN, copy_tree
from tests.state_helper import write_state

RUNNER = BIN / "flowy-unittest-json"

MIXED = """
    import unittest

    class T(unittest.TestCase):
        def test_pass(self):
            pass

        def test_fail(self):
            self.assertEqual(1, 2)

        def test_error(self):
            raise ValueError("boom")

        def test_notimpl(self):
            raise NotImplementedError("later")

        @unittest.skip("not now")
        def test_skip(self):
            pass

        def test_sub(self):
            for i in range(3):
                with self.subTest(i=i):
                    self.assertNotEqual(i, 1)
"""

SETUPS = """
    import unittest

    class A(unittest.TestCase):
        @classmethod
        def setUpClass(cls):
            raise RuntimeError("class setup")

        def test_a1(self):
            pass

        def test_a2(self):
            pass

    class B(unittest.TestCase):
        def setUp(self):
            self.assertTrue(False, "setup assertion")

        def test_b(self):
            pass
"""

BAD_IMPORT = """
    import no_such_module_anywhere
"""


class RunnerBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="flowy ut ")
        self.addCleanup(tmp.cleanup)
        self.dir = pathlib.Path(tmp.name).resolve()

    def module(self, name, body):
        (self.dir / f"{name}.py").write_text(textwrap.dedent(body))

    def run_runner(self, *names):
        r = subprocess.run([sys.executable, str(RUNNER), *names], cwd=self.dir, capture_output=True, text=True,
                           timeout=60)
        events = []
        for line in r.stdout.splitlines():
            events.append(json.loads(line))
        return r.returncode, events, r.stderr


class RedHarness(RunnerBase):
    def setUp(self):
        super().setUp()
        self.home = self.dir / "home"
        copy_tree(BIN, self.home / "bin")
        self.ws = self.home / "workspaces" / "t"
        self.feature = self.ws / "features" / "f"
        self.task = self.feature / "tasks" / "1"
        self.task.mkdir(parents=True)
        self.repo = self.dir / "repo"
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("FLOWY_", "GIT_")) and k != "AGTERM_SESSION_ID"}
        self.env.update(HOME=str(self.dir), FLOWY_HOME=str(self.home), FLOWY_WS="t", FLOWY_TASK_DIR=str(self.task))
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True, env=self.env)
        self.git("config", "user.name", "T")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "commit.gpgsign", "false")
        (self.repo / "a.txt").write_text("a\n")
        self.git("add", "a.txt")
        self.git("commit", "-q", "-m", "init")
        write_state(self.feature, {"repo": str(self.repo), "tasks": {"1": {"stage": "implementation"}}})
        runner = shlex.quote(str(self.home / "bin" / "flowy-unittest-json"))
        (self.ws / "flowy.yaml").write_text(json.dumps({
            "repo": str(self.repo),
            "commands": {"unit": {"run": "true", "json": f"{shlex.quote(sys.executable)} {runner} {{pkgs}}"}}}) + "\n")
        self.module_in_repo("mod_red", """
            import unittest

            class C(unittest.TestCase):
                def test_a(self):
                    self.assertEqual(1, 2)

                def test_boom(self):
                    raise ValueError("boom")
        """)
        self.module_in_repo("mod_ok", """
            import unittest

            class C(unittest.TestCase):
                def test_ok(self):
                    pass
        """)

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, env=self.env, capture_output=True, text=True,
                              check=True).stdout

    def module_in_repo(self, name, body):
        (self.repo / f"{name}.py").write_text(textwrap.dedent(body))

    def plan(self, *names):
        rows = "".join(f"| {i} | AC-1 | {n} | unit | s | e |\n" for i, n in enumerate(names, 1))
        (self.task / "0_plan.md").write_text(
            "---\ntask: 1\nfeature: f\ntitle: Red\nbranch: b\nbase: main\n---\n\n# Task 1\n\n"
            "## Tests first\n| # | AC | Test | Kind | Scenario | Expected |\n|---|---|---|---|---|---|\n" + "".join(rows))

    def red(self, *pkgs):
        r = subprocess.run([str(self.home / "bin" / "flowy-task-step"), "red", "--task-dir", str(self.task),
                            "--repo", str(self.repo), *pkgs], capture_output=True, text=True, env=self.env,
                           timeout=60)
        return r.returncode, r.stdout


class RunnerTest(RedHarness):
    @staticmethod
    def final(events):
        """(package, test) -> (last action, FailureKind)."""
        out = {}
        for e in events:
            if e.get("Test") and e["Action"] in ("pass", "fail", "skip"):
                out[(e["Package"], e["Test"])] = (e["Action"], e.get("FailureKind"))
        return out

    # AC-10
    def test_runner_events(self):
        self.module("mixed", MIXED)
        code, events, err = self.run_runner("mixed")
        self.assertEqual(code, 1, err)
        got = self.final(events)
        self.assertEqual(got, {
            ("mixed", "T.test_pass"): ("pass", None),
            ("mixed", "T.test_fail"): ("fail", "assert"),
            ("mixed", "T.test_error"): ("fail", "error"),
            ("mixed", "T.test_notimpl"): ("fail", "assert"),
            ("mixed", "T.test_skip"): ("skip", None),
            ("mixed", "T.test_sub"): ("fail", "assert"),
        })
        runs = [e["Test"] for e in events if e["Action"] == "run"]
        self.assertEqual(sorted(runs), sorted(t for _, t in got))
        ends = [e["Test"] for e in events if e["Action"] in ("pass", "fail", "skip") and e.get("Test")]
        self.assertEqual(len(ends), len(set(ends)), "one final event per test method")
        finals = [e for e in events if e["Action"] in ("pass", "fail", "skip") and e.get("Test")]
        self.assertTrue(finals)
        for e in finals:
            with self.subTest(test=e["Test"]):
                self.assertIn("Elapsed", e)
                self.assertIsInstance(e["Elapsed"], (int, float))
                self.assertNotIsInstance(e["Elapsed"], bool)
                self.assertGreaterEqual(e["Elapsed"], 0)
        for e in events:
            if e["Action"] == "run":
                self.assertNotIn("Elapsed", e)

    def test_runner_all_pass_exit_zero(self):
        self.module("ok", """
            import unittest

            class T(unittest.TestCase):
                def test_one(self):
                    pass
        """)
        code, events, err = self.run_runner("ok")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.final(events), {("ok", "T.test_one"): ("pass", None)})

    # AC-10
    def test_runner_load_and_setup_errors(self):
        self.module("badmod", BAD_IMPORT)
        code, events, err = self.run_runner("badmod")
        self.assertEqual(code, 1, err)
        builds = [e for e in events if e["Action"] == "build-fail"]
        self.assertEqual(len(builds), 1, events)
        self.assertEqual(builds[0]["ImportPath"], "badmod")
        self.assertIn("Traceback", builds[0]["Output"])
        self.assertIn("no_such_module_anywhere", builds[0]["Output"])

        self.module("setups", SETUPS)
        code, events, err = self.run_runner("setups")
        self.assertEqual(code, 1, err)
        got = self.final(events)
        self.assertEqual(got, {
            ("setups", "A.test_a1"): ("fail", "error"),
            ("setups", "A.test_a2"): ("fail", "error"),
            ("setups", "B.test_b"): ("fail", "error"),
        })

    # AC-10
    def test_runner_skip_in_setup_class_and_module(self):
        self.module("skipcls", """
            import unittest

            class A(unittest.TestCase):
                @classmethod
                def setUpClass(cls):
                    raise unittest.SkipTest("nope")

                def test_a1(self):
                    pass

                def test_a2(self):
                    pass

            class B(unittest.TestCase):
                def test_b(self):
                    pass
        """)
        code, events, err = self.run_runner("skipcls")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.final(events), {
            ("skipcls", "A.test_a1"): ("skip", None),
            ("skipcls", "A.test_a2"): ("skip", None),
            ("skipcls", "B.test_b"): ("pass", None),
        })
        self.module("skipmod", """
            import unittest

            def setUpModule():
                raise unittest.SkipTest("nope")

            class A(unittest.TestCase):
                def test_a(self):
                    pass
        """)
        code, events, err = self.run_runner("skipmod")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.final(events), {("skipmod", "A.test_a"): ("skip", None)})

    # AC-10
    def test_runner_import_crash_is_build_fail(self):
        self.module("syn", "def broken(:\n")
        self.module("fine", MIXED)
        code, events, err = self.run_runner("fine", "syn")
        self.assertEqual(code, 1, err)
        builds = [e for e in events if e["Action"] == "build-fail"]
        self.assertEqual([b["ImportPath"] for b in builds], ["syn"], events)
        self.assertIn("SyntaxError", builds[0]["Output"])

    # AC-10
    def test_runner_teardown_error_and_buffer_replay(self):
        self.module("tear", """
            import unittest

            class A(unittest.TestCase):
                @classmethod
                def tearDownClass(cls):
                    raise ValueError("td")

                def test_a(self):
                    print("noise out")
                    self.assertEqual(1, 2)

                def test_b(self):
                    pass
        """)
        r = subprocess.run([sys.executable, str(RUNNER), "tear"], cwd=self.dir, capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 1, r.stderr)
        events = [json.loads(line) for line in r.stdout.splitlines()]  # every stdout line is JSON
        self.assertNotIn("noise out", r.stderr)
        self.assertEqual(self.final(events), {("tear", "A.test_a"): ("fail", "assert"),
                                              ("tear", "A.test_b"): ("pass", None)})
        ends = [e["Test"] for e in events if e["Action"] in ("pass", "fail", "skip")]
        self.assertEqual(len(ends), len(set(ends)), "teardown error must not re-emit finished tests")

    # AC-10
    def test_runner_async_setup_is_error(self):
        self.module("asy", """
            import unittest

            class A(unittest.IsolatedAsyncioTestCase):
                async def asyncSetUp(self):
                    self.assertEqual(1, 2)

                async def test_a(self):
                    pass
        """)
        code, events, err = self.run_runner("asy")
        self.assertEqual(code, 1, err)
        self.assertEqual(self.final(events), {("asy", "A.test_a"): ("fail", "error")})

    def test_runner_no_modules_given(self):
        code, events, err = self.run_runner()
        self.assertNotEqual(code, 0)
        self.assertEqual(events, [])

    # AC-10
    def test_red_with_runner(self):
        self.plan("mod_red.C.test_a")
        code, out = self.red("mod_red")
        self.assertEqual(code, 1, out)  # test_boom is an unplanned failure: a regression
        self.assertEqual(out.splitlines()[0], "RED-INVALID regress mod_red.C.test_boom")

        self.plan("mod_red.C.test_a", "mod_red.C.test_boom")
        code, out = self.red("mod_red")
        self.assertEqual(code, 1, out)
        self.assertEqual(out.splitlines()[0], "RED-INVALID error mod_red.C.test_boom")

        self.module_in_repo("mod_one", """
            import unittest

            class C(unittest.TestCase):
                def test_a(self):
                    self.assertEqual(1, 2)
        """)
        self.plan("mod_one.C.test_a")
        code, out = self.red("mod_one")
        self.assertEqual(code, 0, out)
        self.assertEqual(out.splitlines()[0], "RED-OK")

        self.plan("mod_ok.C.test_ok")
        code, out = self.red("mod_ok")
        self.assertEqual(code, 1, out)
        self.assertEqual(out.splitlines()[0], "RED-INVALID passes mod_ok.C.test_ok")


if __name__ == "__main__":
    unittest.main()
