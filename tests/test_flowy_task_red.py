"""`flowy-task-step red`: run the JSON test command of a check and print one RED- line (ADR 0006)."""
import json
import os
import pathlib
import re
import shlex
import subprocess
import tempfile
import unittest

from tests.helpers import BIN, copy_tree
from tests.state_helper import write_state

PKG = "example.com/m/p"
UNIT_ROW = "| 1 | AC-1 | p.TestA | unit | s | e |\n"
INT_ROW = "| 2 | AC-2 | p.TestI | integration | s | e |\n"


def ev(action, test=None, output=None, package=PKG, **extra):
    e = {"Action": action, "Package": package}
    if test:
        e["Test"] = test
    if output is not None:
        e["Output"] = output
    e.update(extra)
    return json.dumps(e)


def events(*lines):
    return "\n".join(lines) + "\n"


def failing(test):
    return events(ev("run", test), ev("fail", test), ev("fail"))


def passing(test):
    return events(ev("run", test), ev("pass", test), ev("pass"))


class RedStepTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="flowy red ")  # the space exercises shell quoting
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name).resolve()
        self.home = self.root / "home"
        copy_tree(BIN, self.home / "bin")
        self.ws = self.home / "workspaces" / "t"
        self.feature = self.ws / "features" / "f"
        self.task = self.feature / "tasks" / "1"
        self.task.mkdir(parents=True)
        self.ctl = self.root / "ctl"
        self.ctl.mkdir()
        self.repo = self.root / "repo"
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("FLOWY_", "GIT_")) and k != "AGTERM_SESSION_ID"}
        self.env.update(HOME=str(self.root), FLOWY_HOME=str(self.home), FLOWY_WS="t",
                        FLOWY_TASK_DIR=str(self.task))
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True, env=self.env)
        self.git("config", "user.name", "T")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "commit.gpgsign", "false")
        (self.repo / "a.txt").write_text("a\n")
        self.git("add", "a.txt")
        self.git("commit", "-q", "-m", "init")
        self.state = json.dumps({"repo": str(self.repo), "tasks": {"1": {"stage": "implementation"}}})
        write_state(self.feature, json.loads(self.state))
        self.plan(UNIT_ROW)
        self.config({"unit": {"run": "true", "json": self.cat("out.json")}})

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, env=self.env, capture_output=True, text=True,
                              check=True).stdout

    def plan(self, rows):
        (self.task / "0_plan.md").write_text(
            "---\ntask: 1\nfeature: f\ntitle: Red\nbranch: b\nbase: main\n---\n\n# Task 1\n\n"
            "## Tests first\n| # | AC | Test | Kind | Scenario | Expected |\n|---|---|---|---|---|---|\n" + rows)

    def config(self, commands):
        """flowy.yaml as JSON (valid YAML); commands may be any value."""
        (self.ws / "flowy.yaml").write_text(json.dumps({"repo": str(self.repo), "commands": commands}) + "\n")

    def fixture(self, name, text):
        path = self.ctl / name
        path.write_text(text)
        return path

    def cat(self, name, tail=""):
        return f"cat {shlex.quote(str(self.ctl / name))}{tail}"

    def red(self, *args):
        r = subprocess.run([str(self.home / "bin" / "flowy-task-step"), "red", "--task-dir", str(self.task),
                            "--repo", str(self.repo), *args], capture_output=True, text=True, env=self.env)
        return r.returncode, r.stdout, r.stderr

    def first(self, out):
        return out.splitlines()[0] if out.strip() else ""

    def snapshot(self):
        files = {str(p.relative_to(self.task)): p.read_text() for p in sorted((self.task / "validate" / "results").rglob("*"))
                 if p.is_file()}
        return (self.git("rev-parse", "HEAD"), (self.feature / "state.json").read_text(), files)  # raw-state-ok

    # AC-8
    def test_no_json_command(self):
        self.config({"unit": {"run": "make test"}})
        code, out, _ = self.red()
        self.assertEqual(code, 3, out)
        self.assertEqual(self.first(out), "RED-UNJUDGED no json command")
        self.assertIn("duration unavailable", out.splitlines())

    def test_no_json_command_without_workspace_config(self):
        (self.ws / "flowy.yaml").unlink()
        code, out, _ = self.red()
        self.assertEqual(code, 3, out)
        self.assertEqual(self.first(out), "RED-UNJUDGED no json command")

    # AC-8
    def test_red_reports_durations(self):
        with self.subTest("slow test"):
            self.fixture("out.json", events(ev("run", "TestA"), ev("fail", "TestA", Elapsed=3.0), ev("fail")))
            code, out, _ = self.red()
            lines = out.splitlines()
            self.assertEqual(code, 0, out)
            self.assertEqual(lines[0], "RED-OK")
            warns = [i for i, l in enumerate(lines) if re.fullmatch(r"WARN slow test .* 3\.0s \(over 2s\)", l)]
            self.assertEqual(len(warns), 1, out)
            self.assertGreater(warns[0], 0)
            self.assertTrue(any(l.startswith("log ") for l in lines), out)
        with self.subTest("no Elapsed"):
            self.fixture("out.json", failing("TestA"))
            code, out, _ = self.red()
            self.assertEqual(code, 0, out)
            self.assertEqual(self.first(out), "RED-OK")
            self.assertIn("duration unavailable", out.splitlines())
        with self.subTest("no planned tests"):
            self.plan("")
            code, out, _ = self.red()
            self.assertEqual(code, 3, out)
            self.assertEqual(self.first(out), "RED-UNJUDGED no new tests")
            self.assertIn("duration unavailable", out.splitlines())

    # AC-1
    def test_plain_string_unit(self):
        self.fixture("int.json", failing("TestA"))
        self.plan(UNIT_ROW)
        self.config({"unit": "make test", "integration": {"run": "true", "json": self.cat("int.json")}})
        code, out, _ = self.red("--kind", "unit")
        self.assertEqual(code, 0, out)
        self.assertEqual(out.strip(), "RED-ADOPTED integration")
        code, out, _ = self.red()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.first(out), "RED-OK")

    # AC-1
    def test_unit_run_adopts_integration_rows(self):
        self.fixture("out.json", failing("TestA") + failing("TestB"))
        self.plan(UNIT_ROW + "| 2 | AC-2 | p.TestB | integration | s | e |\n")
        code, out, _ = self.red("p")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.first(out), "RED-OK")
        with self.subTest("the adopted row passes"):
            self.fixture("out.json", failing("TestA") + passing("TestB"))
            code, out, _ = self.red("p")
            self.assertEqual(code, 1, out)
            self.assertEqual(self.first(out), "RED-INVALID passes p.TestB")
            self.assertIn("passes p.TestB", out.splitlines()[1:])

    # AC-2
    def test_adopted_row_not_reported(self):
        counter = self.ctl / "runs"
        self.config({"unit": {"json": self.cat("out.json", f"; echo x >> {shlex.quote(str(counter))}")}})
        self.fixture("out.json", failing("TestA"))
        self.plan(UNIT_ROW + "| 2 | AC-2 | p.TestB | integration | s | e |\n")
        expected = "RED-UNJUDGED adopted rows not reported (integration): p.TestB"
        with self.subTest("a: red without --kind"):
            code, out, _ = self.red("p")
            self.assertEqual(code, 3, out)
            self.assertEqual(self.first(out), expected)
            self.assertNotIn("missing p.TestB", out)
        runs = counter.read_text()
        with self.subTest("b: --kind of the adopted kind"):
            code, out, _ = self.red("--kind", "integration", "p")
            self.assertEqual(out.strip(), "RED-ADOPTED unit")
            self.assertEqual(code, 0)
            self.assertEqual(counter.read_text(), runs)
        with self.subTest("c: only adopted rows in the plan"):
            self.fixture("out.json", passing("TestA"))  # TestA is not planned: it must not fail the run
            self.plan("| 2 | AC-2 | p.TestB | integration | s | e |\n")
            code, out, _ = self.red("p")
            self.assertEqual(code, 3, out)
            self.assertEqual(self.first(out), expected)

    # AC-1
    def test_two_json_kinds_keep_own_rows(self):
        self.fixture("both.json", failing("TestA") + failing("TestI"))
        cmd = self.cat("both.json", "; echo {pkgs} > /dev/null")
        self.config({"unit": {"json": cmd}, "integration": {"json": cmd}})
        self.plan(UNIT_ROW + INT_ROW)
        code, out, _ = self.red("p", "q")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.first(out), "RED-OK")
        self.assertEqual(len([l for l in out.splitlines() if l.startswith("log ")]), 2, out)
        with self.subTest("unit rows only"):
            self.plan(UNIT_ROW)
            self.fixture("both.json", failing("TestA"))  # TestI is not planned: no unplanned failure
            code, out, _ = self.red("p", "q")
            self.assertEqual(code, 0, out)
            self.assertEqual(self.first(out), "RED-OK")
            self.assertEqual(len([l for l in out.splitlines() if l.startswith("log ")]), 1, out)

    # AC-1: an unplanned failing test of a multi-json run is still a regression
    def test_two_json_kinds_unplanned_failure_is_regress(self):
        self.fixture("both.json", failing("TestA") + failing("TestI") + failing("TestOld"))
        cmd = self.cat("both.json")
        self.config({"unit": {"json": cmd}, "integration": {"json": cmd}})
        self.plan(UNIT_ROW + INT_ROW)
        code, out, _ = self.red("p")
        self.assertEqual(code, 1, out)
        self.assertEqual(self.first(out), f"RED-INVALID regress {PKG}.TestOld")

    # AC-9
    def test_command_exit_without_failure(self):
        self.fixture("out.json", passing("TestA"))
        self.config({"unit": {"json": self.cat("out.json", "; exit 1")}})
        self.plan("| 1 | AC-1 | p.Other | unit | s | e |\n")
        code, out, _ = self.red()
        self.assertEqual(code, 3, out)
        self.assertTrue(self.first(out).startswith("RED-UNJUDGED"), out)

    def test_command_cannot_start(self):
        self.config({"unit": {"json": "/nonexistent/tool-for-red --json"}})
        code, out, _ = self.red()
        self.assertEqual(code, 3, out)
        self.assertEqual(self.first(out).split(":")[0], "RED-UNJUDGED cannot run", out)
        self.assertIn("tool-for-red", self.first(out))
        self.assertTrue(any(l.startswith("log ") for l in out.splitlines()), out)

    def test_command_cannot_start_log_dir_is_file(self):
        (self.task / "validate").mkdir()
        (self.task / "validate" / "logs").write_text("not a directory")
        self.fixture("out.json", failing("TestA"))
        code, out, _ = self.red()
        self.assertEqual(code, 3, out)
        self.assertTrue(self.first(out).startswith("RED-UNJUDGED cannot run:"), out)

    def test_unreadable_output(self):
        self.fixture("out.json", "just some text\nno events\n")
        code, out, _ = self.red()
        self.assertEqual(code, 3, out)
        self.assertEqual(self.first(out), "RED-UNJUDGED unreadable output")
        log = [l for l in out.splitlines() if l.startswith("log ")]
        self.assertEqual(len(log), 1, out)
        self.assertIn("no events", pathlib.Path(log[0][4:]).read_text())

    # AC-11
    def test_integration_kind(self):
        self.fixture("out.json", passing("TestA"))  # the unit command would give RED-INVALID passes
        self.fixture("int.json", failing("TestI"))
        self.plan(UNIT_ROW + INT_ROW)
        self.config({"unit": {"json": self.cat("out.json")}, "integration": {"json": self.cat("int.json")}})
        code, out, _ = self.red("--kind", "integration")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.first(out), "RED-OK")
        code, out, _ = self.red()
        self.assertEqual(code, 1, out)
        self.assertEqual(self.first(out), "RED-INVALID passes p.TestA")

    # AC-12
    def test_red_writes_nothing(self):
        self.fixture("out.json", passing("TestA") + "".join(failing(f"Extra{i}") for i in range(100)))
        results = self.task / "validate" / "results"
        results.mkdir(parents=True)
        (results / "unit.json").write_text('{"status": "pass"}\n')
        before = self.snapshot()
        code, out, _ = self.red()
        self.assertEqual(code, 1, out)
        self.assertTrue(self.first(out).startswith("RED-INVALID"), out)
        lines = out.strip().splitlines()
        self.assertLessEqual(len(lines), 63, out)
        log = [l for l in lines if l.startswith("log ")]
        self.assertEqual(len(log), 1, out)
        path = pathlib.Path(log[0][4:])
        self.assertTrue(path.is_file(), out)
        self.assertEqual(path.parent, self.task / "validate" / "logs")
        self.assertRegex(path.name, r"^red-unit-\d{6}-\d+\.log$")
        self.assertEqual(self.snapshot(), before)

        self.fixture("out.json", failing("TestA"))
        code, out, _ = self.red()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.first(out), "RED-OK")
        self.assertEqual(self.snapshot(), before)

    # AC-17
    def test_keep_and_approved(self):
        head = ("## Tests first\n| # | AC | Test | Kind | Scenario | Expected | Action |\n|---|---|---|---|---|---|---|\n")
        keep, new = "| 1 | AC-1 | p.TestK | unit | s | e | keep |\n", "| 2 | AC-1 | p.TestA | unit | s | e | new: x |\n"
        self.fixture("out.json", passing("TestK") + failing("TestA") + failing("TestX"))
        self.config({"unit": {"run": "true", "json": self.cat("out.json", "; exit 1")}})
        plan = self.task / "0_plan.md"
        plan.write_text(head + keep + new)
        code, out, err = self.red()
        self.assertEqual((code, self.first(out)), (1, f"RED-INVALID regress {PKG}.TestX"), out + err)
        code, out, err = self.red("--approved", "p.TestX")
        self.assertEqual((code, self.first(out)), (0, "RED-OK"), out + err)
        plan.write_text(head + keep)
        code, out, err = self.red()
        self.assertEqual(code, 3, out + err)
        self.assertIn("every planned test is a keep row", self.first(out))

    def test_no_planned_tests(self):
        self.fixture("out.json", passing("TestA"))  # not planned, and not a failure of the run
        self.plan(INT_ROW)
        code, out, _ = self.red()
        self.assertEqual(code, 3, out)
        self.assertEqual(self.first(out), "RED-UNJUDGED adopted rows not reported (integration): p.TestI")
        self.assertNotIn("no new tests", out)
        self.plan("")
        code, out, _ = self.red()
        self.assertEqual(code, 3, out)
        self.assertEqual(self.first(out), "RED-UNJUDGED no new tests")

    # AC-18
    def test_no_packages(self):
        self.config({"unit": {"json": self.cat("out.json") + " {pkgs}"}})
        self.fixture("out.json", failing("TestA"))
        code, out, _ = self.red()
        self.assertEqual(code, 3, out)
        self.assertEqual(self.first(out), "RED-UNJUDGED no packages")

    def test_packages_are_shell_quoted(self):
        args = self.ctl / "args"
        self.config({"unit": {"json": f"printf '%s\\n' {{pkgs}} > {shlex.quote(str(args))}; " + self.cat("out.json")}})
        self.fixture("out.json", failing("TestA"))
        code, out, _ = self.red("./a b", "./c")
        self.assertEqual(code, 0, out)
        self.assertEqual(self.first(out), "RED-OK")
        self.assertEqual(args.read_text().splitlines(), ["./a b", "./c"])

    # AC-18
    def test_bad_commands_block(self):
        self.config(["unit", "integration"])
        code, out, _ = self.red()
        self.assertEqual(code, 3, out)
        self.assertTrue(self.first(out).startswith("RED-UNJUDGED "), out)
        self.assertIn("not a map", self.first(out))


if __name__ == "__main__":
    unittest.main()
