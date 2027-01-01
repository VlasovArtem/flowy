"""The decisions of `flowy-tick-step` run in this process: what a script's output, a red report, the planned
test names or a CI poll become. flowy-task-step, flowy-run, Git and yq are scripted; the real processes stay in
test_flowy_tick_step."""
import contextlib
import hashlib
import io
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

from tests.helpers import BIN
from tests.test_flowy_task_worktree import BRANCH
from tests.tick_step_case import (load_step,
                                  AGENT_KINDS,
                                  STRIPPED,
                                  TEST_ONE,
                                  TEST_TWO,
                                  TEST_FILE,
                                  PLAN,
                                  FAKE_SCRIPT,
                                  FAKE_GH,
                                  check_entry,
                                  HEAD,
                                  OTHER_HEAD,
                                  OLD_LINK,
                                  NEW_LINK,
                                  EXTERNAL_LINK,
                                  ci_key,
                                  reported,
                                  rerun_record, StepHelpers)
from tests.state_helper import write_state

sys.path.insert(0, str(BIN))
import flowy_actions  # noqa: E402
import flowy_events  # noqa: E402
import flowy_github  # noqa: E402
import flowy_schedule_inputs  # noqa: E402
import flowy_tick_report  # noqa: E402


class MergeGit:
    """A scripted git for `merge-base`: what fetch, status, merge, the unmerged listing and MERGE_HEAD answer.

    merge: clean | uptodate | conflict | refused. unmerged: path -> the index stages it has once a merge conflicted.
    Every call is kept in `calls` (the arguments after `git`)."""

    def __init__(self, gitdir, fetch_ok=True, dirty="", merge="clean", unmerged=None, merging=False, ancestor=False):
        self.gitdir, self.fetch_ok, self.dirty, self.mode = pathlib.Path(gitdir), fetch_ok, dirty, merge
        self.unmerged, self.merging, self.ancestor, self.calls = unmerged or {}, merging, ancestor, []

    def named(self, cmd):
        return [c for c in self.calls if c[0] == cmd]

    def aborted(self):
        return ["merge", "--abort"] in self.calls

    def __call__(self, args, done):
        self.calls.append(list(args))
        cmd = args[0]
        code_of = {(1, 2, 3): "UU", (2, 3): "AA", (1, 2): "UD", (1, 3): "DU"}
        if cmd == "fetch":
            return done(0) if self.fetch_ok else done(128, "", "fatal: unable to access the remote")
        if cmd == "status":
            if self.merging:
                return done(0, "".join(f"{code_of[tuple(st)]} {f}\n" for f, st in self.unmerged.items()))
            return done(0, self.dirty)
        if cmd == "rev-parse" and "MERGE_HEAD" in args:
            if "--git-path" in args:
                path = self.gitdir / "MERGE_HEAD"
                path.unlink(missing_ok=True)
                if self.merging:
                    path.write_text("abc\n")
                return done(0, str(path) + "\n")
            return done(0, "abc\n") if self.merging else done(1)
        if cmd == "rev-parse":
            return done(0, "a" * 40 + "\n")
        if cmd == "merge" and "--abort" in args:
            self.merging = False
            return done(0)
        if cmd == "merge":
            if self.mode == "conflict":
                self.merging = True
                return done(1, "CONFLICT (content): Merge conflict in a.txt\nAutomatic merge failed; fix conflicts\n")
            if self.mode == "refused":
                return done(1, "", "error: The following untracked working tree files would be overwritten by merge:"
                                   "\n\tnew.txt\nAborting")
            return done(0, "Already up to date.\n" if self.mode == "uptodate" else "Merge made by the 'ort' strategy.\n")
        if cmd == "merge-base":
            return done(0 if self.ancestor else 1)
        if cmd == "ls-files" and ("-u" in args or "--unmerged" in args):
            return done(0, "".join(f"100644 {'b' * 40} {n}\t{f}\n" for f, st in self.unmerged.items() for n in st))
        if cmd == "diff" and any("diff-filter=U" in a for a in args):
            return done(0, "".join(f"{f}\n" for f in self.unmerged) if self.merging else "")
        if cmd == "commit":
            self.merging = False
        return done(0)


class StepDecisionTest(StepHelpers, unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="flowy-tickstep-unit-")
        self.addCleanup(tmp.cleanup)
        self.t = pathlib.Path(tmp.name).resolve()
        home = mock.patch.dict(os.environ, {"HOME": str(self.t)})  # the device of the state files
        home.start()
        self.addCleanup(home.stop)
        self.fh = self.t / "engine"
        self.ws_dir = self.t / "workspaces" / "ws"
        self.feature = self.ws_dir / "features" / "demo"
        self.task = self.feature / "tasks" / "3"
        self.task.mkdir(parents=True)
        self.wt = self.t / "wt"
        self.result_file = self.t / "result.json"
        self.plan_file = self.task / "0_plan.md"
        self.plan_file.write_text(PLAN)
        write_state(self.feature, {"feature": "demo", "tasks": {"3": {"stage": "implementation", "attempt": 0, "worktree": str(self.wt)}}})
        clock = mock.patch.object(time, "sleep", lambda seconds: None)  # polls with a zero interval
        clock.start()
        self.addCleanup(clock.stop)
        fake = mock.patch.object(subprocess, "run", self.fake_run)
        fake.start()
        self.addCleanup(fake.stop)

    # -- the scripted boundaries

    def make_worktree(self):
        self.wt.mkdir(exist_ok=True)

    def commit_sources(self, *extra):
        for path in extra:
            (self.wt / path).write_text("extra\n")

    def fake_scripts(self):
        pass  # flowy-task-step and flowy-run are always scripted here

    def write_config(self, generate=None, extra_steps=()):
        steps = [self.flow_map(step) for step in extra_steps]
        self.ws_dir.mkdir(parents=True, exist_ok=True)
        if generate:
            steps.insert(0, {"name": "gen", "run": generate})
        (self.ws_dir / "flowy.yaml").write_text(json.dumps({"commands": {"generate": steps} if steps else {}}))

    @staticmethod
    def flow_map(step):
        """`- {name: x, when: 'y'}` of a commands list as a dict."""
        return {k: v.strip("'") for k, v in re.findall(r"(\w+): ('[^']*'|[^,}]+)", step)}

    def fake_run(self, cmd, *args, **kwargs):
        argv = [str(c) for c in cmd]
        name = pathlib.Path(argv[0]).name

        def done(code, out="", err=""):
            return subprocess.CompletedProcess(argv, code, out, err)

        if name in ("flowy-task-step", "flowy-run", "flowy-visual"):
            key = {"flowy-run": "run:", "flowy-visual": "visual:"}.get(name, "") + argv[2 if name == "flowy-visual" else 1]
            with open(self.t / "calls.log", "a") as f:
                f.write(json.dumps({"key": key, "argv": argv[1:], "cwd": str(kwargs.get("cwd"))}) + "\n")
            table = json.loads((self.t / "fake.json").read_text())
            out, code, err = table.get(key, ["", 2, "unscripted call " + key])
            return done(code, out + "\n" if out else "", err)
        if name == "yq":
            config = json.loads(pathlib.Path(argv[-1]).read_text())
            return done(0, json.dumps(config.get("commands")))
        if name == "git":
            if argv[1] in ("rev-parse", "remote"):  # no origin ref and no remote
                return done(1)
            if argv[1] == "merge-base":
                return done(0, "base\n")
            if argv[1] == "diff":
                return done(0)
            if argv[1] == "ls-files":
                files = [p.relative_to(self.wt).as_posix() for p in sorted(self.wt.rglob("*")) if p.is_file()]
                return done(0, "".join(f + "\0" for f in files))
        if argv[0] == sys.executable and any(a.endswith("flowy-cost.py") for a in argv):
            return done(0)
        raise AssertionError(f"unexpected subprocess call: {argv}")

    def tick(self, kind, *args, env=None):
        self.result_file.unlink(missing_ok=True)
        module = load_step()
        out, err = io.StringIO(), io.StringIO()
        environ = {"FLOWY_RESULT": str(self.result_file), "FLOWY_CI_INTERVAL": "0", **(env or {})}
        with mock.patch.dict(os.environ, environ), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = module.main([kind, "--task-dir", str(self.task), *args])
        return subprocess.CompletedProcess([kind, *args], code, out.getvalue(), err.getvalue())

    def result(self, kind, *args, env=None):
        """(type, data) of a successful step, checked against the event schema and the one-line limit."""
        r = self.tick(kind, *args, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.result_file.exists(), r.stdout + r.stderr)
        out = json.loads(self.result_file.read_text())
        self.assertEqual(set(out), {"type", "data"})
        self.assert_valid(out)
        return out["type"], out["data"]

    # -- tests

    def test_result_mapping(self):
        self.write_config("true")
        self.make_worktree()
        self.write_sources()
        self.fake_scripts()

        with self.subTest("RED-OK"):
            self.script(red=("RED-OK\nlog /p/red.log", 0))
            self.assertEqual(self.result("red")[0], "red-ok")
            self.assert_worktree_repo("red")
            self.assertIn("tests.test_app", self.calls("red")[0]["argv"])
        with self.subTest("RED-INVALID"):
            self.script(red=("RED-INVALID regress tests.test_old.T.test_x\nregress tests.test_old.T.test_x\n"
                             "log /p/red.log", 1))
            kind, data = self.result("red")
            self.assertEqual(kind, "red-invalid")
            self.assertIn("regress", data["reason"])
        with self.subTest("RED-UNJUDGED"):
            self.script(red=("RED-UNJUDGED no packages\nlog /p/red.log", 3))
            kind, data = self.result("red")
            self.assertEqual(kind, "red-unjudged")
            self.assertIn("no packages", data["text"])
            self.assertIn("/p/red.log", data["text"])
        with self.subTest("GATE-OK"):
            self.script(gate=("GATE-OK tree=abc123", 0))
            kind, data = self.result("gate")
            self.assertEqual((kind, data["result"]), ("checks-passed", "GATE-OK"))
            self.assertFalse(data.get("left"))
            self.assert_worktree_repo("gate")
        with self.subTest("GATE-BLOCKED"):
            self.script(gate=("GATE-BLOCKED lint\nlint: no result\nleft p", 1))
            kind, data = self.result("gate")
            self.assertEqual((kind, data["failed"]), ("checks-failed", ["lint"]))
            self.assertFalse(data.get("generators"))
            self.assertEqual(data["left"], ["p"])
        with self.subTest("GATE-BLOCKED generator"):
            self.script(gate=("GATE-BLOCKED gen, lint\ngen: no result\nlint: no result", 1))
            kind, data = self.result("gate")
            self.assertEqual(sorted(data["failed"]), ["gen", "lint"])
            self.assertEqual(data["generators"], ["gen"])
        with self.subTest("check PASS"):
            self.script(run_lint=("PASS: lint (1s)", 0))
            kind, data = self.result("check", "--name", "lint")
            self.assertEqual(kind, "checks-passed")
            self.assertTrue(data["result"])
            self.assertEqual(self.calls("run:lint")[0]["cwd"], str(self.wt))
        with self.subTest("check FAIL"):
            self.script(run_lint=("FAIL: lint (exit 1, 2s) full log: /p/lint.log\nx.py:1:1: bad", 1))
            kind, data = self.result("check", "--name", "lint")
            self.assertEqual((kind, data["failed"]), ("checks-failed", ["lint"]))
            self.assertEqual(data["sig"], "x.py:N:N: bad")
        header = "FAIL: lint (exit 1, 2s) full log: /p/lint.log"
        for name, out, sig in (
                ("check FAIL blank lines before the text", f"{header}\n\n  \nx.py:12 bad   7", "x.py:N bad N"),
                ("check FAIL header only", header, None),
                ("check FAIL a second FAIL header only", f"{header}\nFAIL: unit (exit 1, 2s)", None),
                ("check FAIL header, FAIL:, text", f"{header}\nFAIL:\ntext", None),
                ("check FAIL ANSI", f"{header}\n\x1b[31mboom 12", "ANSI"),
                ("check FAIL credential look-alike", f"{header}\nghp_" + "a" * 22, None),
                ("check FAIL long line", f"{header}\n" + "w" * 300, "w" * 200)):
            with self.subTest(name):
                self.script(run_lint=(out, 1))
                kind, data = self.result("check", "--name", "lint")
                self.assertEqual((kind, data["failed"]), ("checks-failed", ["lint"]))
                if sig is None:
                    self.assertNotIn("sig", data)
                elif sig == "ANSI":
                    self.assertNotIn("\x1b", data["sig"])
                    self.assertTrue(data["sig"].endswith("boom N"), data["sig"])
                else:
                    self.assertEqual(data["sig"], sig)
        with self.subTest("check FAIL with empty output"):
            self.script(run_lint=("", 1))
            kind, data = self.result("check", "--name", "lint")
            self.assertEqual((kind, data), ("checks-failed", {"failed": ["lint"]}))
        with self.subTest("check infrastructure error stays an error"):
            self.script(run_lint=("FAIL: unknown check lint (not in commands of y)", 2))
            self.assertNotEqual(self.tick("check", "--name", "lint").returncode, 0)
        with self.subTest("gate never sends sig"):
            self.script(gate=("GATE-BLOCKED lint\nlint: no result 5", 1))
            kind, data = self.result("gate")
            self.assertEqual(kind, "checks-failed")
            self.assertNotIn("sig", data)
        with self.subTest("generate"):
            self.script(run_gen=("PASS: gen (1s, 0 files dirty after generate)", 0))
            self.assertEqual(self.result("generate")[0], "generated")
            self.assertEqual(len(self.calls("run:gen")), 1)
        with self.subTest("COMMIT-OK left"):
            self.script(commit=("COMMIT-OK sha=abc files=1\nleft p", 0))
            kind, data = self.result("commit")
            self.assertEqual((kind, data["left"]), ("committed", ["p"]))
            self.assert_worktree_repo("commit")
        with self.subTest("SHIP-OK"):
            self.script(ship=("SHIP-OK pr=7 url=https://github.com/o/r/pull/7", 0))
            kind, data = self.result("ship")
            self.assertEqual((kind, int(data["pr"])), ("shipped", 7))
            self.assert_worktree_repo("ship")
            argv = self.calls("ship")[0]["argv"]
            self.assertIn("--title", argv)
            self.assertIn("--body-file", argv)
        with self.subTest("BRANCH-BLOCKED"):
            self.script(worktree=(str(self.wt), 0), branch=("BRANCH-BLOCKED dirty working tree y", 1))
            kind, data = self.result("branch")
            self.assertEqual((kind, data["cause"]), ("blocked", "metadata"))
            self.assertIn("dirty working tree y", data["text"])
            self.assert_worktree_repo("branch")
        with self.subTest("unknown failure"):
            self.script(gate=("", 2, "flowy-task-step: boom"))
            r = self.tick("gate")
            self.assertNotEqual(r.returncode, 0)
            self.assertFalse(self.result_file.exists())
            self.assertTrue(self.calls("gate"), "the step did not run the gate")

    # -- narrowed fix-round rechecks (ADR 0063)

    def narrow_world(self, changed=(), files=(), run=None, gate=None, pkgs=True):
        """A worktree with `files`, a git diff of `changed` and a flowy-run that `run(argv)` answers; its calls."""
        self.make_worktree()
        (self.wt / "tests").mkdir(exist_ok=True)
        shutil.copy(BIN.parent / "tests" / "run-parallel", self.wt / "tests" / "run-parallel")
        for path in files:
            target = self.wt / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("x = 1\n")
        unit = {"run": "true", "pkgs": "true {pkgs}"} if pkgs else "true"
        self.ws_dir.mkdir(parents=True, exist_ok=True)
        (self.ws_dir / "flowy.yaml").write_text(json.dumps({"commands": {"unit": unit, "lint": {"run": "true"}}}))
        self.script()
        calls, base = [], self.fake_run

        def wrapped(cmd, *args, **kwargs):
            argv = [str(c) for c in cmd]
            name = pathlib.Path(argv[0]).name
            if name == "flowy-run":
                calls.append(argv[1:])
                out, code = run(argv[1:])
                return subprocess.CompletedProcess(argv, code, out + "\n" if out else "", "")
            if name == "flowy-task-step" and argv[1] == "gate":
                out, code = gate()
                return subprocess.CompletedProcess(argv, code, out + "\n", "")
            if name == "git" and argv[1] == "diff":
                return subprocess.CompletedProcess(argv, 0, "".join(f + "\0" for f in changed), "")
            if name == "git" and argv[1] == "ls-files":
                return subprocess.CompletedProcess(argv, 0, "", "")
            return base(cmd, *args, **kwargs)

        patch = mock.patch.object(subprocess, "run", wrapped)
        patch.start()
        self.addCleanup(patch.stop)
        return calls

    def failed_log(self, *lines):
        log = self.t / "unit.log"
        log.write_text("".join(line + "\n" for line in lines))
        return f"FAIL: unit (exit 1, 3s) full log: {log}"

    def failed_record(self, name="unit"):
        path = self.task / "validate" / f"failed-{name}.json"
        return json.loads(path.read_text()) if path.exists() else None

    def test_targeted_check_runs_touched_modules(self):
        calls = self.narrow_world(
            changed=("tests/test_flowy_inbox.py", "bin/flowy-schedule", "README.md"),
            files=("tests/test_flowy_inbox.py", "tests/test_flowy_schedule.py", "bin/flowy-schedule"),
            run=lambda argv: ("PASS: unit (1s)", 0))
        kind, data = self.result("check", "--name", "unit", "--targeted")
        self.assertEqual(kind, "checks-passed")
        self.assertEqual(calls, [["unit", "tests.test_flowy_inbox", "tests.test_flowy_schedule"]])

    def test_targeted_check_adds_failed_modules(self):
        first = self.failed_log("tests.test_flowy_red FAIL 3.0s", "tests.test_flowy_inbox ok 1.0s")
        outputs = [(first, 1)]
        calls = self.narrow_world(
            changed=("tests/test_flowy_inbox.py",),
            files=("tests/test_flowy_inbox.py", "tests/test_flowy_red.py", "tests/test_flowy_scope.py"),
            run=lambda argv: outputs.pop(0) if outputs else ("PASS: unit (1s)", 0))
        with self.subTest("a full failure records the module"):
            kind, data = self.result("check", "--name", "unit")
            self.assertEqual((kind, data["failed"]), ("checks-failed", ["unit"]))
            self.assertIn("tests.test_flowy_red", self.failed_record() or [])
        with self.subTest("the recheck includes it"):
            second = self.failed_log("tests.test_flowy_scope FAIL 2.0s")
            outputs.append((second, 1))
            kind, _ = self.result("check", "--name", "unit", "--targeted")
            self.assertEqual(kind, "checks-failed")
            self.assertEqual(calls[1], ["unit", "tests.test_flowy_inbox", "tests.test_flowy_red"])
            self.assertEqual(sorted(self.failed_record() or []), ["tests.test_flowy_red", "tests.test_flowy_scope"])
        with self.subTest("a narrowed pass keeps the record"):
            kind, _ = self.result("check", "--name", "unit", "--targeted")
            self.assertEqual(kind, "checks-passed")
            self.assertEqual(calls[2][0:2], ["unit", "tests.test_flowy_inbox"])
            self.assertIn("tests.test_flowy_scope", calls[2])
            self.assertTrue(self.failed_record())
        with self.subTest("a full pass deletes it"):
            kind, _ = self.result("check", "--name", "unit")
            self.assertEqual(kind, "checks-passed")
            self.assertEqual(calls[3], ["unit"])
            self.assertIsNone(self.failed_record())

    def test_targeted_check_falls_back_to_full(self):
        cases = (
            ("no changed test and no failed module", dict(changed=("README.md",), files=("tests/test_flowy_inbox.py",)), None),
            ("failed module file deleted", dict(changed=(), files=()), ["tests.test_flowy_red"]),
            ("no pkgs form", dict(changed=("tests/test_flowy_inbox.py",), files=("tests/test_flowy_inbox.py",), pkgs=False), None),
        )
        for name, world, failed in cases:
            with self.subTest(name):
                calls = self.narrow_world(run=lambda argv: ("PASS: unit (1s)", 0), **world)
                if failed:
                    record = self.task / "validate" / "failed-unit.json"
                    record.parent.mkdir(parents=True, exist_ok=True)
                    record.write_text(json.dumps(failed))
                kind, _ = self.result("check", "--name", "unit", "--targeted")
                self.assertEqual(kind, "checks-passed")
                self.assertEqual(calls, [["unit"]])
        with self.subTest("a failed module that exists narrows"):
            calls = self.narrow_world(files=("tests/test_flowy_red.py",), run=lambda argv: ("PASS: unit (1s)", 0))
            record = self.task / "validate" / "failed-unit.json"
            record.parent.mkdir(parents=True, exist_ok=True)
            record.write_text(json.dumps(["tests.test_flowy_red"]))
            self.result("check", "--name", "unit", "--targeted")
            self.assertEqual(calls, [["unit", "tests.test_flowy_red"]])

    def test_check_without_target_is_full(self):
        for name, pkgs in (("plain check", True), ("string-only command", False)):
            with self.subTest(name):
                calls = self.narrow_world(changed=("tests/test_flowy_inbox.py",), files=("tests/test_flowy_inbox.py",),
                                          run=lambda argv: ("PASS: unit (1s)", 0), pkgs=pkgs)
                self.result("check", "--name", "unit")
                self.assertEqual(calls, [["unit"]])
        with self.subTest("string-only command, targeted"):
            calls = self.narrow_world(changed=("tests/test_flowy_inbox.py",), files=("tests/test_flowy_inbox.py",),
                                      run=lambda argv: ("PASS: unit (1s)", 0), pkgs=False)
            self.result("check", "--name", "unit", "--targeted")
            self.assertEqual(calls, [["unit"]])
        with self.subTest("same world with a pkgs form: only the targeted check narrows"):
            calls = self.narrow_world(changed=("tests/test_flowy_inbox.py",), files=("tests/test_flowy_inbox.py",),
                                      run=lambda argv: ("PASS: unit (1s)", 0))
            self.result("check", "--name", "unit")
            self.result("check", "--name", "unit", "--targeted")
            self.assertEqual(calls, [["unit"], ["unit", "tests.test_flowy_inbox"]])

    def test_gate_runs_narrowed_checks_in_full(self):
        for name, reason in (("older failed full record", "unit: failed (exit 1)"),
                             ("narrowed only", "unit: narrowed run only")):
            with self.subTest(name):
                answers = [("GATE-BLOCKED unit\n" + reason, 1), ("GATE-OK tree=abc", 0)]
                calls = self.narrow_world(run=lambda argv: ("PASS: unit (1s)", 0), gate=lambda: answers.pop(0))
                kind, data = self.result("gate")
                self.assertEqual(kind, "checks-passed")
                self.assertEqual(data.get("result"), "GATE-OK")
                self.assertEqual(calls, [["unit"]])
                self.assertEqual(answers, [])

    def test_gate_full_run_failure_is_a_failed_check(self):
        answers = [("GATE-BLOCKED unit\nunit: narrowed run only", 1), ("GATE-OK tree=abc", 0)]
        calls = self.narrow_world(run=lambda argv: (self.failed_log("tests.test_flowy_red FAIL 1.0s"), 1),
                                  gate=lambda: answers.pop(0))
        kind, data = self.result("gate")
        self.assertEqual((kind, data["failed"]), ("checks-failed", ["unit"]))
        self.assertTrue(data.get("detail") is None or isinstance(data["detail"], str))
        self.assertEqual(calls, [["unit"]])
        self.assertEqual(len(answers), 1, "the gate was not rerun after a failed full run")
        self.assertIn("tests.test_flowy_red", self.failed_record() or [])

    def test_narrowed_selection_error_runs_full(self):
        def run(argv):
            return ("FAIL: unit (exit 2, 1s) full log: /nonexistent.log", 2) if len(argv) > 1 else ("PASS: unit (2s)", 0)
        calls = self.narrow_world(changed=("tests/test_flowy_inbox.py",), files=("tests/test_flowy_inbox.py",), run=run)
        kind, data = self.result("check", "--name", "unit", "--targeted")
        self.assertEqual(kind, "checks-passed")
        self.assertEqual(calls, [["unit", "tests.test_flowy_inbox"], ["unit"]])
        self.assertIsNone(self.failed_record())

    def test_targeted_check_filters_by_suite(self):
        calls = self.narrow_world(changed=("tests/test_flowy_tick_step.py",), files=("tests/test_flowy_tick_step.py",),
                                  run=lambda argv: ("PASS: unit (1s)", 0))
        kind, _ = self.result("check", "--name", "unit", "--targeted")
        self.assertEqual(kind, "checks-passed")
        self.assertEqual(calls, [["unit"]])
        with self.subTest("a unit module next to it is kept"):
            calls = self.narrow_world(changed=("tests/test_flowy_tick_step.py", "tests/test_flowy_inbox.py"),
                                      files=("tests/test_flowy_tick_step.py", "tests/test_flowy_inbox.py"),
                                      run=lambda argv: ("PASS: unit (1s)", 0))
            self.result("check", "--name", "unit", "--targeted")
            self.assertEqual(calls, [["unit", "tests.test_flowy_inbox"]])

    def test_check_detail(self):
        self.write_config("true")
        self.make_worktree()
        self.write_sources()
        self.fake_scripts()
        header = "FAIL: lint (exit 1, 2s) full log: /p/lint.log"
        cases = (
            ("go", f"{header}\n=== RUN TestX\n--- FAIL: TestX (0.00s)\n    x_test.go:5: got 1", "--- FAIL: TestX (0.00s) x_test.go:5: got 1"),
            ("pytest", f"{header}\nFAILED t.py::test_a - boom", "FAILED t.py::test_a - boom"),
            ("unittest", f"{header}\n======\nFAIL: test_b (m.C)\n------\nAssertionError: 1 != 2",
             "FAIL: test_b (m.C) AssertionError: 1 != 2"),
            ("unittest traceback", f"{header}\nFAIL: test_b (m.C)\n------\nTraceback (most recent call last):\n  File \"x.py\", line 3, in test_b\n    self.assertEqual(1, 2)\nAssertionError: 1 != 2",
             "FAIL: test_b (m.C) AssertionError: 1 != 2"),
            ("colored marker", f"{header}\n\x1b[31mFAILED t.py::test_a - boom\x1b[0m", "FAILED t.py::test_a - boom"),
            ("aggregate summary", f"{header}\nTraceback (most recent call last):\nFAILED (errors=1)", None),
            ("no test line", f"{header}\nx.py:1:1: bad", None),
            ("header only", header, None),
            ("credential", f"{header}\nFAILED t.py::test_a - ghp_" + "a" * 22, None),
        )
        for name, out, want in cases:
            with self.subTest(name):
                self.script(run_lint=(out, 1))
                kind, data = self.result("check", "--name", "lint")
                self.assertEqual((kind, data["failed"]), ("checks-failed", ["lint"]))
                if want is None:
                    self.assertNotIn("detail", data)
                else:
                    self.assertEqual(data.get("detail"), want)
        with self.subTest("ANSI is stripped"):
            self.script(run_lint=(f"{header}\nFAILED t.py::test_a - \x1b[31mboom", 1))
            kind, data = self.result("check", "--name", "lint")
            self.assertNotIn("\x1b", data.get("detail", ""))
            self.assertTrue(data.get("detail", "").startswith("FAILED t.py::test_a"))
        with self.subTest("a long line is cut to 300"):
            self.script(run_lint=(f"{header}\nFAILED t.py::test_a - " + "w" * 500, 1))
            kind, data = self.result("check", "--name", "lint")
            self.assertEqual(len(data.get("detail", "")), 300)
            self.assertNotIn("\n", data.get("detail", ""))
        with self.subTest("sig is unchanged"):
            self.script(run_lint=(f"{header}\nFAILED t.py::test_a - boom 12", 1))
            kind, data = self.result("check", "--name", "lint")
            self.assertEqual(data["sig"], "FAILED t.py::test_a - boom N")
            self.assertIn("detail", data)

    def test_visual_result_mapping(self):
        plan = PLAN.replace("review: standard\n", "review: standard\nscreens: work, list\n")
        self.plan_file.write_text(plan)
        self.make_worktree()
        shot = "demo/tasks/3/visual/r{k}/{name}/{what}.png"

        def report(name, score, k=1, max_score=0.05, exit_code=0):
            out = self.task / "visual" / f"r{k}" / name
            return (json.dumps({"screens": [{"name": name, "score": score, "max_score": max_score,
                                             "side_by_side": str(out / "side-by-side.png"),
                                             "diff": str(out / "diff.png")}], "exit": exit_code}), exit_code)

        def row(name, score, k=1):
            return {"name": name, "score": score, "max_score": 0.05,
                    "side_by_side": shot.format(k=k, name=name, what="side-by-side"),
                    "diff": shot.format(k=k, name=name, what="diff")}

        with self.subTest("both screens at or below the score"):
            self.script(**{"visual:work": report("work", 0.01), "visual:list": report("list", 0.0)})
            self.assertEqual(self.result("visual"),
                             ("visual-done", {"screens": [row("work", 0.01), row("list", 0.0)], "round": 1}))
            for name in ("work", "list"):
                (call,) = self.calls(f"visual:{name}")
                self.assertEqual(call["cwd"], str(self.wt))
                self.assertEqual(call["argv"][:2], ["run", name])
                self.assertIn("--json", call["argv"])
                self.assertEqual(call["argv"][call["argv"].index("--out") + 1], str(self.task / "visual" / "r1"))
        with self.subTest("a score above max_score"):
            self.script(**{"visual:work": report("work", 0.01), "visual:list": report("list", 0.2, exit_code=1)})
            kind, data = self.result("visual")
            self.assertEqual((kind, data.get("round")), ("visual-failed", 1))
            self.assertEqual(data.get("screens"), [row("work", 0.01), row("list", 0.2)])
        with self.subTest("a capture error is a step-failed that names the screen"):
            self.script(**{"visual:work": report("work", 0.01),
                           "visual:list": ("", 2, "selector #x matches nothing")})
            kind, data = self.result("visual")
            self.assertEqual(kind, "step-failed")
            self.assertIn("list", data["text"])
            self.assertIn("selector #x matches nothing", data["text"])
        with self.subTest("a report that is not JSON is a step-failed"):
            self.script(**{"visual:work": ("not json", 0), "visual:list": report("list", 0.0)})
            kind, data = self.result("visual")
            self.assertEqual(kind, "step-failed")
            self.assertIn("work", data["text"])
        with self.subTest("the round follows the stored one"):
            self.set_task(flow={"visual": {"round": 2}})
            self.script(**{"visual:work": report("work", 0.01, 3), "visual:list": report("list", 0.0, 3)})
            kind, data = self.result("visual")
            self.assertEqual((kind, data.get("round")), ("visual-done", 3))
            self.assertEqual(data.get("screens"), [row("work", 0.01, 3), row("list", 0.0, 3)])
            call = self.calls("visual:work")[0]
            self.assertEqual(call["argv"][call["argv"].index("--out") + 1], str(self.task / "visual" / "r3"))
        with self.subTest("a plan without screens calls nothing"):
            self.plan_file.write_text(PLAN)
            self.set_task(flow={})
            self.script()
            self.assertEqual(self.result("visual"), ("visual-done", {"screens": [], "round": 1}))
            self.assertEqual(self.lines("calls.log"), [])

    def test_visual_pr_round_and_bounded_result(self):
        plan = PLAN.replace("review: standard\n", "review: standard\nscreens: work\n")
        self.plan_file.write_text(plan)
        self.make_worktree()
        old = self.task / "visual" / "r1"
        old.mkdir(parents=True)
        (old / "keep.txt").write_text("evidence")

        def report(name, score, base):
            out = base / name
            return (json.dumps({"screens": [{"name": name, "score": score, "max_score": 0.05,
                                             "side_by_side": str(out / "side-by-side.png"),
                                             "diff": str(out / "diff.png")}]}), 0)

        with self.subTest("a pull request round keeps the earlier images"):
            self.set_task(flow={"pr_round": {"round": 1, "only": []}})
            self.script(**{"visual:work": report("work", 0.01, self.task / "visual" / "p1" / "r1")})
            kind, data = self.result("visual")
            self.assertEqual(kind, "visual-done")
            self.assertTrue((old / "keep.txt").is_file())
            self.assertIn("/visual/p1/r1/", data["screens"][0]["side_by_side"])
        with self.subTest("an error does not show absolute paths"):
            self.set_task(flow={})
            self.script(**{"visual:work": ("", 2, f"missing {self.task}/x.png")})
            kind, data = self.result("visual")
            self.assertEqual(kind, "step-failed")
            self.assertNotIn(str(self.task), data["text"])
        with self.subTest("many screens give a bounded result"):
            names = [f"screen{i}" for i in range(100)]
            self.plan_file.write_text(PLAN.replace("review: standard\n", "review: standard\nscreens: " + ", ".join(names) + "\n"))
            self.set_task(flow={})
            self.script(**{f"visual:{n}": report(n, 0.01, self.task / "visual" / "r1") for n in names})
            kind, data = self.result("visual")
            self.assertEqual(kind, "visual-done")
            self.assertLess(len(json.dumps(data)), 9000)
            self.assertEqual(len(data["screens"]), 100)

    SIGNOFF_SAMPLE = """# Visual check: task 3 (round 1)

## work
diff=0.031 (max 0.050)
![work side-by-side](visual/r1/work/side-by-side.png)
[diff](visual/r1/work/diff.png)
missing: visual/r1/work/diff.png

## list
diff=0.020 (no max)
![list side-by-side](visual/r1/list/side-by-side.png)
missing: visual/r1/list/side-by-side.png
[diff](visual/r1/list/diff.png)
missing: visual/r1/list/diff.png"""

    def signoff_flow(self, answer=None, screens=True, **extra):
        shot = "demo/tasks/3/visual/r1/{}/{}.png"
        rows = [{"name": "work", "score": 0.031, "max_score": 0.05, "side_by_side": shot.format("work", "side-by-side"),
                 "diff": shot.format("work", "diff")},
                {"name": "list", "score": 0.02, "max_score": None}] if screens else []
        action = {"id": "s1", "kind": "signoff", "status": "pending", "timeout": 9}
        if answer is not None:
            action["signoff_answer"] = answer
        flow = {"open": [action], "visual": {"round": 1, "screens": rows}, **extra}
        self.set_task(flow=flow)
        return flow

    def test_signoff_note_keeps_its_own_punctuation(self):
        self.make_worktree()
        for text, expected in (("Request changes \u2014 -4px on .header", ("changes-requested", {"note": "-4px on .header"})),
                               ("Request changes \u2014 .header is off", ("changes-requested", {"note": ".header is off"})),
                               ("Approve - fine", ("signed-off", {"answer": "approve", "note": "fine"}))):
            with self.subTest(text):
                self.signoff_flow(text)
                self.assertEqual(self.result("signoff"), expected)

    def test_signoff_links_a_pr_round_to_its_own_captures(self):
        self.make_worktree()
        shot = self.task / "visual" / "p1" / "r1" / "work"
        shot.mkdir(parents=True)
        (shot / "side-by-side.png").write_bytes(b"png")
        self.signoff_flow(pr_round={"round": 1})
        self.result("signoff")
        text = (self.task / "visual.md").read_text()
        self.assertIn("![work side-by-side](visual/p1/r1/work/side-by-side.png)", text)
        self.assertNotIn("](visual/r1/", text)
        self.assertNotIn("missing: visual/p1/r1/work/side-by-side.png", text)

    def test_signoff_asks_and_reads_the_answer(self):
        import flowy_flow
        self.make_worktree()
        shot = self.task / "visual" / "r1" / "work"
        shot.mkdir(parents=True)
        (shot / "side-by-side.png").write_bytes(b"png")
        visual_md = self.task / "visual.md"

        with self.subTest("no answer yet: the question and visual.md"):
            self.signoff_flow()
            kind, data = self.result("signoff")
            self.assertEqual(kind, "question")
            self.assertEqual((data["k"], data["kind"], data["options"]),
                             (1, "visual-ok", list(flowy_flow.VISUAL_OK_OPTIONS)))
            for part in ("work diff=0.031 (max 0.050)", "list diff=0.020 (no max)", "demo/tasks/3/visual.md"):
                self.assertIn(part, data["text"])
            self.assertEqual(visual_md.read_text().rstrip("\n"), self.SIGNOFF_SAMPLE)
        answers = (
            ("Approve", "signed-off", {"answer": "approve", "note": ""}),
            ("Approve \u2014 looks right", "signed-off", {"answer": "approve", "note": "looks right"}),
            ("Accept as is \u2014 1px font hinting", "signed-off", {"answer": "accept", "note": "1px font hinting"}),
            ("Request changes \u2014 header 4px too tall", "changes-requested", {"note": "header 4px too tall"}),
        )
        for text, kind, data in answers:
            with self.subTest(text):
                self.signoff_flow(text)
                self.assertEqual(self.result("signoff"), (kind, data))
        for text in ("Accept as is", "Request changes \u2014 "):
            with self.subTest(f"{text!r} without a note asks again"):
                self.signoff_flow(text)
                kind, data = self.result("signoff")
                self.assertEqual((kind, data["kind"]), ("question", "visual-ok"))
                self.assertIn("note", data["text"])
        for text in ("maybe later", "Approve only if the header is fixed"):
            with self.subTest(f"{text!r} is no answer"):
                self.signoff_flow(text)
                kind, data = self.result("signoff")
                self.assertEqual((kind, data["kind"]), ("question", "visual-ok"))
        with self.subTest("only the answer field is never read"):
            flow = self.signoff_flow()
            flow["open"][0]["answer"] = "Approve"
            self.set_task(flow=flow)
            kind, data = self.result("signoff")
            self.assertEqual((kind, data["kind"]), ("question", "visual-ok"))
        with self.subTest("k counts the earlier visual-ok questions of this task"):
            self.signoff_flow()
            events = [("3", "question", {"k": 1, "kind": "visual-ok", "text": "q"}),
                      ("3", "question", {"k": 1, "text": "plain"}),
                      ("4", "question", {"k": 1, "kind": "visual-ok", "text": "other task"})]
            with open(self.feature / "events.jsonl", "a") as f:
                for i, (task, typ, data) in enumerate(events):
                    f.write(json.dumps({"v": "1.1", "id": f"q{i}", "feature": "demo", "task": task, "attempt": 0,
                                        "type": typ, "action": f"a{i}", "ts": "2026-01-01T00:00:00",
                                        "producer": {"role": "launcher", "session": "s1"}, "data": data}) + "\n")
            self.assertEqual(self.result("signoff")[1]["k"], 2)
        with self.subTest("a flow without screens"):
            self.signoff_flow(screens=False)
            self.result_file.unlink(missing_ok=True)
            r = self.tick("signoff")
            self.assertEqual(r.returncode, 1)
            self.assertFalse(self.result_file.exists())
        with self.subTest("a screen name that is a path"):
            flow = self.signoff_flow()
            flow["visual"]["screens"] = [{"name": "../x", "score": 0.1, "max_score": 0.05}]
            self.set_task(flow=flow)
            self.result("signoff")
            text = visual_md.read_text()
            self.assertIn("## ../x", text)
            section = text.split("## ../x", 1)[1]
            self.assertIn("refused name: ../x", section)
            self.assertNotIn("](", section)
            self.assertNotIn("visual/r1/../x", text)

    def test_final_records_the_sign_off(self):
        self.final_setup()
        report = self.task / "result.md"
        with self.subTest("accepted as is"):
            self.set_task(flow={"signoff": {"answer": "accept", "note": "1px font hinting"}})
            self.assertEqual(self.result("final"), ("final-checked", {"ok": True}))
            text = report.read_text()
            for part in ("## Visual sign-off", "Accepted as is", "1px font hinting"):
                self.assertIn(part, text)
        with self.subTest("approved"):
            self.set_task(flow={"signoff": {"answer": "approve", "note": ""}})
            self.assertEqual(self.result("final"), ("final-checked", {"ok": True}))
            text = report.read_text()
            self.assertIn("## Visual sign-off", text)
            self.assertIn("Approved", text)
            self.assertNotIn("Accepted as is", text)
        with self.subTest("no sign-off"):
            self.set_task(flow={})
            self.assertEqual(self.result("final"), ("final-checked", {"ok": True}))
            self.assertNotIn("## Visual sign-off", report.read_text())

    def test_final_exempts_visual_ac(self):
        plan = PLAN.replace("AC-1, AC-2.", "AC-1, AC-2, AC-3.")
        specs = lambda third: ("# Specs\n\n## Acceptance criteria\n- **AC-1** one\n- **AC-2** two\n"
                               f"- **AC-3** {third}\n\n## Notes\nx\n")
        self.final_setup(plan=plan)
        visual = specs("The work screen looks right:\n  screen work: diff \u2264 0.05")
        with self.subTest("a visual AC with the visual step"):
            (self.feature / "0_specs.md").write_text(visual)
            self.set_task(flow={"config": {"visual": True}})
            self.assertEqual(self.result("final"), ("final-checked", {"ok": True}))
        with self.subTest("a plain AC without a planned test"):
            (self.feature / "0_specs.md").write_text(specs("the page loads"))
            kind, data = self.result("final")
            self.assertEqual(kind, "blocked")
            self.assertIn("AC-3", data["text"])
        with self.subTest("a visual AC in a flow without the visual step"):
            (self.feature / "0_specs.md").write_text(visual)
            self.set_task(flow={"config": {}})
            kind, data = self.result("final")
            self.assertEqual(kind, "blocked")
            self.assertIn("AC-3", data["text"])

    def test_visual_pr_section(self):
        start, end = "<!-- flowy-visual:start -->", "<!-- flowy-visual:end -->"
        shipped = lambda flow: pathlib.Path(flowy_tick_report.write_reports(self.task, flow)[1]).read_text()
        screens = [
            {"name": "work", "score": 0.1234, "max_score": 0.05,
             "side_by_side": "demo/tasks/3/visual/r1/work/side-by-side.png",
             "diff": "demo/tasks/3/visual/r1/work/diff.png"},
            {"name": "menu", "score": 0.0, "max_score": None,
             "side_by_side": str(self.t / "elsewhere" / "side-by-side.png"), "diff": str(self.t / "d.png")}]
        body = shipped({"visual": {"round": 1, "screens": screens}})
        self.assertTrue(body.startswith(f"{start}\n## Visual check"), body[:80])
        self.assertIn("| work | 0.123 | 0.050 | demo/tasks/3/visual/r1/work/side-by-side.png |", body)
        self.assertIn("| menu | 0.000 | none |", body)
        self.assertLess(body.index(end), body.index("## ACs"))
        self.assertNotIn(str(self.t), body)
        for name, flow in (("no visual", {}), ("no screens", {"visual": {"round": 1, "screens": []}})):
            with self.subTest(name):
                plain = shipped(flow)
                self.assertNotIn(start, plain)
                self.assertNotIn("Visual check", plain)
                self.assertTrue(plain.startswith("## ACs"), plain[:40])

    def test_compact_visual_event_keeps_rows(self):
        features = self.task.parent.parent.parent
        rel = "demo/tasks/3/visual/r1"
        full = [{"name": f"s{i}", "score": 0.0, "max_score": 0.05,
                 "side_by_side": f"{rel}/s{i}/side-by-side.png", "diff": f"{rel}/s{i}/diff.png"} for i in range(50)]
        (features / rel).mkdir(parents=True, exist_ok=True)
        (features / rel / "report.json").write_text(json.dumps({"screens": full, "round": 1}))
        lean = [{"name": r["name"], "score": r["score"], "max_score": r["max_score"]} for r in full]
        flow = {"visual": {"round": 1, "screens": lean, "report": f"{rel}/report.json"}}
        body = pathlib.Path(flowy_tick_report.write_reports(self.task, flow)[1]).read_text()
        self.assertIn(f"| s49 | 0.000 | 0.050 | {rel}/s49/side-by-side.png |", body)
        stale = {"visual": {**flow["visual"], "round": 2}}
        self.assertNotIn("side-by-side.png", pathlib.Path(flowy_tick_report.write_reports(self.task, stale)[1]).read_text())

    def test_pr_text_hides_capture_paths(self):
        text = f"missing {self.t}/f/tasks/1/visual/r1/work/diff.png here"
        out = flowy_tick_report.scrub_paths(text, self.t)
        self.assertNotIn(str(self.t), out)
        self.assertIn("f/tasks/1/visual/r1/work/diff.png", out)
        out = flowy_tick_report.scrub_paths("/Users/x/ws/features/f/tasks/1/visual/r1/w/diff.png")
        self.assertEqual(out, "f/tasks/1/visual/r1/w/diff.png")

    def test_title_keywords(self):
        for keyword in ("Closes #1", "fix: GH-2", "resolve o/r#3", "Fixes https://x/y"):
            with self.subTest(keyword):
                self.assertNotIn(keyword.split()[0].rstrip(":"), flowy_tick_report.inert(keyword, title=True))
        self.assertEqual(flowy_tick_report.inert("Close idle sessions", title=True), "Close idle sessions")

    def test_long_left_fits_the_result(self):
        self.make_worktree()
        self.write_sources()
        self.fake_scripts()
        left = "".join(f"\nleft build/dépendance-{i:04d}-" + "é" * 80 for i in range(600))
        for step, out in (("commit", "COMMIT-OK sha=abc files=1"), ("gate", "GATE-OK tree=abc")):
            with self.subTest(step):
                self.script(**{step: (out + left, 0)})
                _, data = self.result(step)
                self.assertLess(self.result_file.stat().st_size, 12000)
                self.assertIn("left-0000", data["left"][0].replace("build/dépendance", "left"))
                self.assertRegex(data["left"][-1], r"and \d+ more")

    def test_red_invalid_details(self):
        self.make_worktree()
        self.write_sources()
        self.fake_scripts()
        self.script(red=("RED-INVALID build\nbuild: app.py:3 undefined\nlog /p/red.log", 1))
        reason = self.result("red")[1]["reason"]
        for expected in ("build", "undefined", "log /p/red.log"):
            self.assertIn(expected, reason)
        with self.subTest("row and signature lines"):
            self.script(red=(f"RED-INVALID regress {TEST_ONE}\nrow unit {TEST_ONE} regress\nsignature abc123\nlog /p/red.log", 1))
            kind, data = self.result("red")
            self.assertEqual(kind, "red-invalid")
            self.assertEqual(data.get("signature"), "abc123")
            self.assertEqual(data.get("rows"), [{"kind": "unit", "name": TEST_ONE, "reason": "regress"}])
            self.assertNotIn("signature", data.get("reason", ""))
            self.assertNotIn("row unit", data.get("reason", ""))
        with self.subTest("row lines do not break the passes-only check"):
            self.script(red=(f"RED-INVALID passes {TEST_ONE}\nrow unit {TEST_ONE} passes\nsignature x\nlog /p/red.log", 1))
            kind, data = self.result("red")
            self.assertEqual(kind, "red-invalid")
            self.assertEqual(data.get("passing"), [TEST_ONE])
            self.assertEqual(data.get("signature"), "x")
        with self.subTest("many row lines fit the result"):
            rows = "\n".join(f"row unit {TEST_TWO}_{i:03d}_" + "x" * 100 + " build" for i in range(200))
            self.script(red=(f"RED-INVALID build\nbuild: app.py:3 undefined\n{rows}\nsignature deadbeefdeadbeef\nlog /p/red.log", 1))
            kind, data = self.result("red")
            self.assertEqual(kind, "red-invalid")
            self.assertLess(len(json.dumps(data).encode()), flowy_actions.MAX_RESULT)
            self.assertEqual(data.get("signature"), "deadbeefdeadbeef")

    def test_red_unjudged_fits_the_result(self):
        self.make_worktree()
        self.write_sources()
        self.fake_scripts()
        names = [f"p.{i}_" + "\u4e2d" * 130 for i in range(8)]
        rows = "\n".join(f"row integration {n} unjudged" for n in names)
        self.script(red=(f"RED-UNJUDGED adopted rows not reported (integration): {' '.join(names)}\n{rows}\nsignature deadbeefdeadbeef\nlog /p/red.log", 3))
        kind, data = self.result("red")
        self.assertEqual(kind, "red-unjudged")
        self.assertEqual(data.get("signature"), "deadbeefdeadbeef")
        self.assertLess(len(json.dumps(data).encode()), flowy_actions.MAX_RESULT)

    def test_red_passes_the_approved_tests(self):
        self.write_config("true")
        self.make_worktree()
        self.write_sources()
        self.fake_scripts()
        self.script(red=("RED-OK\nlog /p/red.log", 0))
        absent = TEST_ONE.rsplit(".", 1)[0] + ".test_absent"
        self.set_task(flow={"attempt": 0, "approved_tests": [TEST_ONE, absent, "test_bare"]})
        self.assertEqual(self.result("red")[0], "red-ok")
        argv = self.calls("red")[0]["argv"]
        self.assertEqual([a for a in argv if a.startswith("--approved")], [f"--approved={TEST_ONE}"])

    def test_red_exempt(self):
        self.make_worktree()
        self.write_sources()
        self.fake_scripts()
        self.script(red=("RED-INVALID build\nbuild: app.py:3 undefined", 1))
        exempt = PLAN.replace("type: feat\n", 'type: feat\nred: none\nred_reason: "refactor: tests already pass"\n')
        with self.subTest("none with a reason is exempt"):
            self.plan_file.write_text(exempt)
            self.assertEqual(self.result("red"), ("red-ok", {}))
            self.assertEqual(self.calls("red"), [])
        for label, plan in (("empty reason", exempt.replace('red_reason: "refactor: tests already pass"', "red_reason:")),
                            ("absent reason", exempt.replace('red_reason: "refactor: tests already pass"\n', "")),
                            ("None", exempt.replace("red: none", "red: None"))):
            with self.subTest(label):
                self.plan_file.write_text(plan)
                self.assertEqual(self.result("red")[0], "red-invalid")
                self.assertTrue(self.calls("red"))

    def test_frontmatter_reason_with_punctuation(self):
        plan = PLAN.replace("type: feat\n", "type: feat\nred: none\nred_reason: \"perf: keep 'a' # and x\"\n")
        front = flowy_tick_report.frontmatter(plan)
        self.assertEqual(front["red_reason"], "perf: keep 'a' # and x")
        self.assertEqual(front["red"], "none")

    def test_red_reports_missing_names(self):
        self.make_worktree()
        with self.subTest("a planned test is not in the source"):
            self.write_sources(TEST_FILE.replace("def test_two", "def other"))
            kind, data = self.result("red")
            self.assertEqual(kind, "red-invalid")
            self.assertEqual(data.get("missing"), [TEST_TWO])
            self.assertEqual(data["reason"], f"missing tests: {TEST_TWO}")
        self.write_sources()
        self.fake_scripts()
        with self.subTest("the script verdict is missing"):
            out = f"RED-INVALID missing {TEST_ONE}\nmissing {TEST_ONE}\nmissing {TEST_TWO}\nlog /p/red.log"
            self.script(red=(out, 1))
            kind, data = self.result("red")
            self.assertEqual(kind, "red-invalid")
            self.assertEqual(data.get("missing"), [TEST_ONE, TEST_TWO])
            self.assertEqual(data["reason"],
                             f"missing {TEST_ONE} log /p/red.log missing {TEST_ONE} / missing {TEST_TWO}")
        with self.subTest("another verdict that lists a missing test"):
            self.script(red=(f"RED-INVALID build\nbuild: app.py:3 undefined\nmissing {TEST_ONE}\nlog /p/red.log", 1))
            kind, data = self.result("red")
            self.assertEqual(kind, "red-invalid")
            self.assertNotIn("missing", data)
        with self.subTest("one call: missing names and a build row"):
            self.plan_file.write_text(PLAN.replace(f"{TEST_TWO} | unit", f"{TEST_TWO} | integration"))
            self.script(red=(f"RED-INVALID missing {TEST_ONE}\nmissing {TEST_ONE}\nrow unit {TEST_ONE} missing\n"
                             "row integration x build\nsignature abc\nlog /p/red.log", 1))
            kind, data = self.result("red")
            self.assertEqual(kind, "red-invalid")
            self.assertEqual(data.get("missing"), [TEST_ONE])
            self.assertEqual(len(self.calls("red")), 1)

    def test_red_reports_passing_names(self):
        self.make_worktree()
        self.write_sources()
        self.fake_scripts()
        with self.subTest("every invalid line is a passes line"):
            self.script(red=(f"RED-INVALID passes {TEST_ONE}\npasses {TEST_ONE}\npasses {TEST_TWO}\nlog /p/red.log", 1))
            kind, data = self.result("red")
            self.assertEqual(kind, "red-invalid")
            self.assertEqual(data.get("passing"), [TEST_ONE, TEST_TWO])
            self.assertNotIn("missing", data)
        with self.subTest("duration and WARN lines are not details"):
            self.script(red=(f"RED-INVALID passes {TEST_ONE}\npasses {TEST_ONE}\npasses {TEST_TWO}\n"
                             "duration 0.2s total, 2 tests\nWARN slow total 11.0s (over 10s)\nlog /p/red.log", 1))
            kind, data = self.result("red")
            self.assertEqual(kind, "red-invalid")
            self.assertEqual(data.get("passing"), [TEST_ONE, TEST_TWO])
        with self.subTest("another verdict: no passing"):
            self.script(red=(f"RED-INVALID build\nbuild: app.py:3 undefined\npasses {TEST_ONE}\nlog /p/red.log", 1))
            kind, data = self.result("red")
            self.assertEqual(kind, "red-invalid")
            self.assertNotIn("passing", data)
        with self.subTest("capped at 50 names of 150 characters"):
            names = [f"{TEST_TWO}_{i:03d}_" + "x" * 200 for i in range(55)]
            out = "RED-INVALID passes " + names[0] + "\n" + "\n".join(f"passes {n}" for n in names)
            self.script(red=(out, 1))
            kind, data = self.result("red")
            self.assertEqual(kind, "red-invalid")
            self.assertEqual(len(data.get("passing", [])), 50)
            self.assertTrue(all(1 <= len(n) <= 150 for n in data.get("passing", [])))

    def test_red_passing_names_fit_the_result_non_ascii(self):
        self.make_worktree()
        self.write_sources()
        self.fake_scripts()
        names = [f"{TEST_TWO}_{i:03d}_" + "é" * 130 for i in range(50)]
        out = "RED-INVALID passes " + names[0] + "\n" + "\n".join(f"passes {n}" for n in names)
        self.script(red=(out, 1))
        kind, data = self.result("red")
        self.assertEqual(kind, "red-invalid")
        self.assertLess(self.result_file.stat().st_size, flowy_actions.MAX_RESULT)
        self.assertGreater(len(data["passing"]), 0)

    def test_red_truncated_report_has_no_passing(self):
        self.make_worktree()
        self.write_sources()
        self.fake_scripts()
        out = f"RED-INVALID passes {TEST_ONE}\n" + "\n".join(f"passes {TEST_ONE}_{i}" for i in range(60))
        self.script(red=(out, 1))
        kind, data = self.result("red")
        self.assertEqual(kind, "red-invalid")
        self.assertNotIn("passing", data)

    def test_long_missing_names_fit_the_result(self):
        self.make_worktree()
        self.write_sources()
        row = next(line for line in PLAN.splitlines() if TEST_TWO in line)
        for case, fill in (("ascii", "x"), ("non-ascii", "é")):
            with self.subTest(case):
                names = [f"{TEST_TWO}_{i:03d}_" + fill * 200 for i in range(200)]
                self.plan_file.write_text(PLAN.replace(row, "\n".join(row.replace(TEST_TWO, n) for n in names)))
                kind, data = self.result("red")
                self.assertEqual(kind, "red-invalid")
                self.assertLess(self.result_file.stat().st_size, flowy_actions.MAX_RESULT)
                self.assertEqual(data["missing"], [n[:150] for n in names[:len(data["missing"])]])
                if case == "ascii":
                    self.assertEqual(len(data["missing"]), 50)
                else:
                    self.assertGreater(len(data["missing"]), 0)

    def test_red_one_call_for_all_kinds(self):
        other = "tests.test_other.OtherTest.test_two"
        self.plan_file.write_text(PLAN.replace(f"{TEST_TWO} | unit", f"{other} | integration"))
        self.make_worktree()
        self.write_sources()
        (self.wt / "tests" / "test_other.py").write_text(
            "import unittest\n\n\nclass OtherTest(unittest.TestCase):\n    def test_two(self):\n        pass\n")
        self.fake_scripts()
        self.script(red=("RED-OK", 0))
        self.assertEqual(self.result("red")[0], "red-ok")
        calls = self.calls("red")
        self.assertEqual(len(calls), 1)
        argv = " ".join(calls[0]["argv"])
        self.assertNotIn("--kind", calls[0]["argv"])
        self.assertIn("test_app", argv)
        self.assertIn("test_other", argv)
        nojson = ("RED-UNJUDGED no json command", 3)
        with self.subTest("no json command is red-ok with a logged reason"):
            self.script(red=nojson)
            kind, data = self.result("red")
            self.assertEqual(kind, "red-ok")
            self.assertIn("no json command", data.get("text", ""))
        with self.subTest("another unjudged reason stays red-unjudged"):
            self.script(red=("RED-UNJUDGED no packages", 3))
            self.assertEqual(self.result("red")[0], "red-unjudged")

    def test_red_no_json_without_planned_names_stays_unjudged(self):
        self.plan_file.write_text(PLAN.replace(TEST_ONE, " ").replace(TEST_TWO, " "))
        self.make_worktree()
        self.write_sources()
        self.fake_scripts()
        self.script(red=("RED-UNJUDGED no json command", 3))
        self.assertEqual(self.result("red")[0], "red-unjudged")

    def test_go_names(self):
        rows = PLAN.replace(TEST_ONE, "internal/foo.TestParse/ok").replace(TEST_TWO, "foo.TestA")
        self.plan_file.write_text(rows.replace("`tests/test_app.py`", "`internal/foo/foo_test.go`"))
        self.make_worktree()
        source = self.wt / "internal" / "foo" / "foo_test.go"
        source.parent.mkdir(parents=True)
        source.write_text('func TestParse(t *T) { t.Run("ok", f) }\nfunc TestA(t *T) {}\n')
        self.fake_scripts()
        self.script(red=("RED-OK", 0))
        self.assertEqual(self.result("red")[0], "red-ok")
        self.assertEqual(self.calls("red")[0]["argv"][-1], "./internal/foo")
        self.assertNotIn("foo", self.calls("red")[0]["argv"])
        with self.subTest("the subtest word without its top-level test"):
            source.write_text("func TestA(t *T) { v, ok := m[k] }\n")
            kind, data = self.result("red")
            self.assertEqual(kind, "red-invalid")
            self.assertIn("TestParse", data["reason"])
            self.assertNotIn("TestA", data["reason"])
        with self.subTest("locate keeps Go and Python results"):
            source.write_text('func TestParse(t *T) { t.Run("ok", f) }\n')
            step = object.__new__(load_step().Step)
            step.task, step.plan = {"worktree": str(self.wt)}, self.plan_file.read_text()
            self.assertEqual(step.locate("internal/foo.TestParse/ok")[0], "./internal/foo")
            self.assertEqual(step.locate(TEST_ONE)[0], "tests.test_app")

    def test_rust_names_present(self):
        with self.subTest("module path and integration-style names"):
            self.rust_setup(
                ["app/Cargo.toml", "app/src/sessions_page.rs", "app/tests/sessions_page_ui.rs"],
                ["sessions_page::tests::header_texts", "sessions_page_ui::fresh_start_shows_stored_cost"],
                {"app/Cargo.toml": self.cargo("app"),
                 "app/src/sessions_page.rs": "#[cfg(test)]\nmod tests {\n    #[test]\n    fn header_texts() {}\n}\n",
                 "app/tests/sessions_page_ui.rs": "#[test]\nasync fn fresh_start_shows_stored_cost() {}\n"})
            self.assertEqual(self.result("red")[0], "red-ok")
            argv = self.calls("red")[0]["argv"]
            self.assertEqual(argv[-1], "app")
            self.assertEqual(argv.count("app"), 1)
        with self.subTest("the module path need not match the file"):
            self.rust_setup(["app/Cargo.toml", "app/src/a.rs", "app/src/b.rs"], ["a::tests::t"],
                            {"app/Cargo.toml": self.cargo("app"), "app/src/a.rs": "fn other() {}\n",
                             "app/src/b.rs": "#[test]\nfn t() {}\n"})
            self.assertEqual(self.result("red")[0], "red-ok")
            self.assertEqual(len(self.calls("red")), 1)
        with self.subTest("quotes and urls before the fn"):
            self.rust_setup(["app/Cargo.toml", "app/src/a.rs"], ["a::tests::t"],
                            {"app/Cargo.toml": self.cargo("app"),
                             "app/src/a.rs": "let q = '\"';\nlet u = \"http://x\";\n#[test]\nfn t() {}\n"})
            self.assertEqual(self.result("red")[0], "red-ok")
        with self.subTest("the crate that defines the test"):
            self.rust_setup(["crates/core/Cargo.toml", "crates/core/src/lib.rs", "crates/ui/Cargo.toml",
                             "crates/ui/src/lib.rs"], ["ui::tests::t"],
                            {"crates/core/Cargo.toml": self.cargo("core"), "crates/core/src/lib.rs": "fn x() {}\n",
                             "crates/ui/Cargo.toml": self.cargo("ui"), "crates/ui/src/lib.rs": "#[test]\nfn t() {}\n"})
            self.assertEqual(self.result("red")[0], "red-ok")
            self.assertEqual(self.calls("red")[0]["argv"][-1], "ui")

    def test_rust_names_missing(self):
        name = "sessions_page::tests::header_texts"
        cases = {
            "only outside Files": {"app/src/other.rs": "fn header_texts() {}\n"},
            "line comment": {"app/src/sessions_page.rs": "// fn header_texts() {}\n"},
            "block comment": {"app/src/sessions_page.rs": "/* fn header_texts */\nfn x() {}\n"},
            "string": {"app/src/sessions_page.rs": 'let s = "fn header_texts";\n'},
            "not a fn": {"app/src/sessions_page.rs": "let header_texts = 1;\n"},
            "longer identifier": {"app/src/sessions_page.rs": "fn header_texts_more() {}\n"},
        }
        for label, sources in cases.items():
            with self.subTest(label):
                self.rust_setup(["app/Cargo.toml", "app/src/sessions_page.rs"], [name],
                                {"app/Cargo.toml": self.cargo("app"), **sources})
                kind, data = self.result("red")
                self.assertEqual(kind, "red-invalid")
                self.assertEqual(data["missing"], [name])
                self.assertEqual(self.calls("red"), [])
        with self.subTest("bare name in an .rs row"):
            self.rust_setup(["app/Cargo.toml", "app/src/a.rs"], ["header_texts"],
                            {"app/Cargo.toml": self.cargo("app"), "app/src/a.rs": "fn header_texts() {}\n"})
            self.assertEqual(self.result("red")[0], "red-ok")
        with self.subTest("bare name only in a .py row while an .rs row exists"):
            self.rust_setup(["app/Cargo.toml", "app/src/a.rs", "src/app.py"], ["header_texts"],
                            {"app/Cargo.toml": self.cargo("app"), "app/src/a.rs": "fn x() {}\n",
                             "src/app.py": "def header_texts():\n    pass\n"})
            kind, data = self.result("red")
            self.assertEqual((kind, data.get("missing")), ("red-invalid", ["header_texts"]))
        with self.subTest("bare name in a Python plan"):
            self.plan_file.write_text(PLAN.replace(TEST_ONE, "test_one"))
            self.write_sources()
            self.fake_scripts()
            self.script(red=("RED-OK", 0))
            self.assertEqual(self.result("red")[0], "red-ok")

    def test_rust_crate_package(self):
        with self.subTest("the final gate finds the fn"):
            files = ["src/app.py", "tests/test_app.py", "app/Cargo.toml", "app/src/a.rs"]
            plan = self.rust_plan(files, [TEST_ONE, TEST_TWO, "a::tests::t"]).replace(
                "| AC-1 | a::tests::t |", "| AC-2 | a::tests::t |")
            self.final_setup(plan=plan)
            (self.wt / "app/src").mkdir(parents=True)
            (self.wt / "app/Cargo.toml").write_text(self.cargo("app"))
            (self.wt / "app/src/a.rs").write_text("#[test]\nfn t() {}\n")
            self.commit_sources()
            (self.task / "result.md").write_text(
                f"## ACs\n| AC-1 | {TEST_ONE} |\n| AC-1 | {TEST_TWO} |\n| AC-2 | a::tests::t |\n")
            self.assertEqual(self.result("final"), ("final-checked", {"ok": True}))
            (self.wt / "app/src/a.rs").write_text("// fn t() {}\n")
            self.commit_sources()
            kind, data = self.result("final")
            self.assertEqual((kind, data.get("cause")), ("blocked", "metadata"))
            self.assertIn("AC-2", data["text"])
        with self.subTest("the name of the nearest Cargo.toml"):
            self.rust_setup(["app/Cargo.toml", "app/src/a.rs"], ["a::tests::t"],
                            {"app/Cargo.toml": self.cargo("my-app"), "app/src/a.rs": "fn t() {}\n"})
            self.assertEqual(self.result("red")[0], "red-ok")
            self.assertEqual(self.calls("red")[0]["argv"][-1], "my-app")
        with self.subTest("no Cargo.toml: no empty package"):
            self.rust_setup(["app/src/a.rs"], ["a::tests::t"], {"app/src/a.rs": "fn t() {}\n"})
            self.script(red=("RED-UNJUDGED no packages", 3))
            self.assertEqual(self.result("red")[0], "red-unjudged")
            self.assertNotIn("", self.calls("red")[0]["argv"])
        with self.subTest("two crates expand to -p a -p b"):
            self.rust_setup(["alpha/Cargo.toml", "alpha/src/a.rs", "beta/Cargo.toml", "beta/src/b.rs"],
                            ["a::tests::t", "b::tests::u"],
                            {"alpha/Cargo.toml": self.cargo("alpha"), "alpha/src/a.rs": "fn t() {}\n",
                             "beta/Cargo.toml": self.cargo("beta"), "beta/src/b.rs": "fn u() {}\n"})
            self.assertEqual(self.result("red")[0], "red-ok")
            self.assertEqual(self.calls("red")[0]["argv"][-3:], ["alpha", "-p", "beta"])
        with self.subTest("a test without a crate leaves the kind unjudged"):
            self.rust_setup(["alpha/Cargo.toml", "alpha/src/a.rs", "loose/b.rs"],
                            ["a::tests::t", "b::tests::u"],
                            {"alpha/Cargo.toml": self.cargo("alpha"), "alpha/src/a.rs": "fn t() {}\n",
                             "loose/b.rs": "fn u() {}\n"})
            self.assertEqual(self.result("red")[0], "red-unjudged")
        with self.subTest("a manifest with a non-table package is skipped"):
            self.rust_setup(["app/src/a.rs"], ["a::tests::t"],
                            {"app/Cargo.toml": 'package = "alpha"\n', "app/src/a.rs": "fn t() {}\n"})
            self.script(red=("RED-UNJUDGED no packages", 3))
            self.assertEqual(self.result("red")[0], "red-unjudged")

    def test_python_presence_needs_the_class(self):
        self.make_worktree()
        self.write_sources(TEST_FILE.replace("    def test_two", "    def other(self):\n        pass  # test_two\n\n\n"
                                             "class Other(unittest.TestCase):\n    def test_two"))
        kind, data = self.result("red")
        self.assertEqual(kind, "red-invalid")
        self.assertIn("test_two", data["reason"])
        self.assertNotIn("test_one", data["reason"])

    def test_generate_when_and_failure(self):
        self.write_config(extra_steps=[
            "    - {name: match, run: 'true', when: 'src/*.py'}",
            "    - {name: other, run: 'true', when: 'docs/*'}",
            "    - {name: pkgsonly, pkgs: 'x {pkgs}', when: 'src/*'}",
            "    - {name: pkgsother, pkgs: 'x {pkgs}', when: 'docs/*'}"])
        self.make_worktree()
        self.write_sources()
        self.fake_scripts()
        passed = ("PASS: x (1s)", 0)
        self.script(run_match=passed, run_pkgsonly=passed)
        self.assertEqual(self.result("generate")[0], "generated")
        calls = [json.loads(l) for l in self.lines("calls.log")]
        self.assertEqual([c["argv"] for c in calls], [["match"], ["pkgsonly", "./src"]])
        self.script(run_match=("FAIL: match (exit 1, 1s) full log: /p/x.log\nboom", 1))
        kind, data = self.result("generate")
        self.assertEqual(kind, "step-failed")
        self.assertIn("boom", data["text"])

    def test_ci_green(self):
        case = self.ci_run([check_entry("lint-job", "pass"), check_entry("unit-job", "pass")])
        self.assertEqual(case.result[0], "ci-passed", case.result)
        self.assertEqual((case.polls, case.reruns), (2, []))  # the set must be stable: two equal polls

    def test_ci_follows_the_live_setting(self):
        with self.subTest("tick.ci false passes without asking GitHub"):
            case = self.ci_run([check_entry("unit-job", "pass")], ci="false")
            self.assertEqual(case.result, ("ci-passed", {}))
            self.assertEqual((case.polls, case.reruns), (0, []))
        with self.subTest("an unreadable setting warns and watches CI"):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                case = self.ci_run([check_entry("unit-job", "pass")],
                                   ci=flowy_schedule_inputs.InputError("tick.ci: broken"))
            self.assertEqual(case.result[0], "ci-passed")
            self.assertEqual(case.polls, 2)
            lines = [l for l in err.getvalue().splitlines() if "tick.ci" in l]
            self.assertEqual(len(lines), 1, err.getvalue())
            self.assertIn("broken", lines[0])
        with self.subTest("an unreadable setting never passes a red CI"):
            with contextlib.redirect_stderr(io.StringIO()):
                case = self.ci_run([check_entry("unit-job", "fail")],
                                   ci=flowy_schedule_inputs.InputError("tick.ci: broken"))
            self.assertEqual(case.result[0], "ci-failed")

    def test_ci_red_reports_the_log_tail(self):
        noise = "".join(f"noise line {i} " + "x" * 80 + "\n" for i in range(200))
        case = self.ci_run([check_entry("unit-job", "pass"), check_entry("lint-job", "fail")],
                           log=noise + "LAST-LINE-MARKER boom\n")
        kind, data = case.result
        self.assertEqual(kind, "ci-failed", data)
        self.assertIn("lint-job", data["text"])
        self.assertIn("LAST-LINE-MARKER", data["text"])
        self.assertEqual(case.reruns, [])

    def test_ci_pending_never_passes(self):
        pending = [check_entry("unit-job", "pending")]
        case = self.ci_run(pending, pending, pending, [check_entry("unit-job", "pass")])
        self.assertEqual(case.result[0], "ci-passed")
        self.assertGreater(case.polls, 3)  # no verdict from a pending poll: it passed on the stable passing set

    def test_ci_waits_for_a_stable_set(self):
        module = load_step()
        fast, slow = check_entry("dco", "pass"), check_entry("unit-job", "pass")
        with mock.patch.dict(os.environ, {"FLOWY_CI_INTERVAL": "0"}):
            (kind, _), polls = self.ci_step(module, [fast], [fast, slow], [fast, slow])
        self.assertEqual((kind, polls), ("ci-passed", 3))

    def test_ci_without_checks_blocks_after_the_limit(self):
        module = load_step()
        now = [1000.0]
        clock = types.SimpleNamespace(monotonic=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
        with mock.patch.object(module, "time", clock), mock.patch.dict(os.environ, {"FLOWY_CI_INTERVAL": "60"}):
            (kind, data), polls = self.ci_step(module, [])
        self.assertEqual((kind, data["cause"]), ("blocked", "metadata"))
        self.assertEqual(polls, module.NO_CHECKS_LIMIT // 60 + 1)

    def test_ci_conflicting_pr_returns_conflict_at_once(self):
        conflicting = {"mergeable": "CONFLICTING"}
        for name, checks in (("no checks", []), ("pending", [check_entry("unit-job", "pending")]),
                             ("passed", [check_entry("unit-job", "pass")]), ("failed", [check_entry("unit-job", "fail")])):
            with self.subTest(name):
                case = self.ci_run(checks, clock=True, view=conflicting)
                kind, data = case.result
                self.assertEqual(kind, "ci-conflict", case.result)
                self.assertEqual((str(data["pr"]), data["base"]), ("7", "main"))
                self.assertIn("main", data["text"])
                self.assertLessEqual(case.polls, 1)  # no wait to the 600 s limit
                self.assertEqual((case.reruns, case.record), ([], None))

    def test_ci_unknown_mergeable_keeps_the_limit(self):
        for name, view in (("UNKNOWN is polled again", {"mergeable": "UNKNOWN"}), ("a failed view", "fail"),
                           ("conflict of another head", {"mergeable": "CONFLICTING", "headRefOid": OTHER_HEAD})):
            with self.subTest(name):
                case = self.ci_run([], clock=True, view=view)
                kind, data = case.result
                self.assertEqual((kind, data["cause"]), ("blocked", "metadata"), case.result)
                self.assertIn("no CI checks reported", data["text"])
                self.assertEqual(case.polls, 11)  # 600 s at a 60 s interval, as before
                self.assertEqual(case.views, case.polls)  # the PR is asked at every poll
        with self.subTest("green checks still pass"):
            case = self.ci_run([check_entry("unit-job", "pass")], view={"mergeable": "UNKNOWN"})
            self.assertEqual(case.result[0], "ci-passed", case.result)
            self.assertEqual(case.views, case.polls)

    # -- merge-base

    def merge_step(self, *args, **git):
        """(type, data, MergeGit) of `flowy-tick-step merge-base` with git scripted by `git`."""
        self.make_worktree()
        fake = MergeGit(self.t, **git)

        def route(cmd, *a, **kw):
            if pathlib.Path(str(cmd[0])).name == "git":
                argv = [str(c) for c in cmd]
                return fake(argv[1:], lambda code, out="", err="": subprocess.CompletedProcess(argv, code, out, err))
            return self.fake_run(cmd, *a, **kw)

        with mock.patch.object(subprocess, "run", route):
            kind, data = self.result("merge-base", *args)
        return kind, data, fake

    def assert_no_push(self, fake):
        self.assertFalse([c for c in fake.calls if c[0] in ("push", "rebase", "stash", "reset", "checkout")], fake.calls)
        self.assertFalse([c for c in fake.calls if any(a.startswith("--force") or a == "-f" for a in c)], fake.calls)

    def assert_conflict_block(self, kind, data, reason=""):
        self.assertEqual((kind, data.get("cause")), ("blocked", "conflict"), (kind, data))
        self.assertIn("main", data["text"])
        self.assertIn(reason, data["text"])

    def test_merge_base_clean(self):
        ci = self.task / ".run" / "ci.json"
        for mode in ("clean", "uptodate"):
            with self.subTest(mode):
                ci.parent.mkdir(exist_ok=True)
                ci.write_text("{}")
                kind, data, fake = self.merge_step(merge=mode)
                self.assertEqual(kind, "base-merged", data)
                self.assertEqual(data["text"], "conflict: main merged cleanly")
                self.assertFalse(ci.exists())  # the rerun record belongs to the tree that was merged
                merges = fake.named("merge")
                self.assertEqual(len(merges), 1, fake.calls)
                self.assertIn("origin/main", merges[0])
                self.assert_no_push(fake)

    def test_merge_base_blocks_and_changes_nothing(self):
        with self.subTest("fetch fails"):
            kind, data, fake = self.merge_step(fetch_ok=False)
            self.assert_conflict_block(kind, data)
            self.assertFalse(fake.named("merge"), fake.calls)
            self.assert_no_push(fake)
        with self.subTest("tracked changes in the worktree"):
            kind, data, fake = self.merge_step(dirty=" M src/app.py\n")
            self.assert_conflict_block(kind, data)
            self.assertFalse(fake.named("merge"), fake.calls)
            self.assert_no_push(fake)
        with self.subTest("git refuses the merge"):
            kind, data, fake = self.merge_step(merge="refused")
            self.assert_conflict_block(kind, data)
            self.assertFalse(fake.named("add") + fake.named("commit"), fake.calls)
            self.assert_no_push(fake)
        for name, stages, body in (("modify/delete", (1, 2), "x\n"), ("deleted by us", (1, 3), "x\n"),
                                   ("binary", (1, 2, 3), "\x00\x01 <<<<<<< HEAD\n=======\n>>>>>>> o\n")):
            with self.subTest(name):
                self.make_worktree()
                (self.wt / "a.txt").write_text(body)
                kind, data, fake = self.merge_step(merge="conflict", unmerged={"a.txt": stages})
                self.assert_conflict_block(kind, data)
                self.assertTrue(fake.aborted(), fake.calls)
                self.assertFalse(fake.named("commit"), fake.calls)
                self.assert_no_push(fake)
        with self.subTest("markers left after the agent"):
            self.make_worktree()
            (self.wt / "a.txt").write_text("a\n<<<<<<< HEAD\nmine\n=======\ntheirs\n>>>>>>> origin/main\n")
            kind, data, fake = self.merge_step("--conclude", merging=True, unmerged={"a.txt": (1, 2, 3)})
            self.assert_conflict_block(kind, data)
            self.assertTrue(fake.aborted(), fake.calls)
            self.assertFalse(fake.named("commit"), fake.calls)
            self.assert_no_push(fake)

    def test_merge_base_retry_after_abort_merges_again(self):
        with self.subTest("no merge in progress and the base not merged: a fresh merge"):
            kind, data, fake = self.merge_step("--conclude", merge="clean")
            self.assertEqual(kind, "base-merged", data)
            self.assertEqual(len(fake.named("merge")), 1, fake.calls)
            self.assertIn("origin/main", fake.named("merge")[0])
        with self.subTest("the base is already an ancestor"):
            kind, data, fake = self.merge_step("--conclude", ancestor=True)
            self.assertEqual(kind, "base-merged", data)
            self.assertFalse(fake.named("merge"), fake.calls)
        with self.subTest("a merge in progress without conclude is handed to the agent again"):
            self.make_worktree()
            (self.wt / "a.txt").write_text("a\n<<<<<<< HEAD\nmine\n=======\ntheirs\n>>>>>>> origin/main\n")
            kind, data, fake = self.merge_step(merging=True, unmerged={"a.txt": (1, 2, 3)})
            self.assertEqual(kind, "merge-conflicted", data)
            self.assertEqual(data["files"], ["a.txt"])
            self.assertFalse(fake.named("merge"), fake.calls)  # neither a new merge nor an abort

    def test_ci_old_failure_is_rerun_not_reported(self):
        lint = lambda bucket, link: [check_entry("lint-job", bucket, link)]
        case = self.ci_run(lint("fail", OLD_LINK), lint("pending", NEW_LINK), lint("pass", NEW_LINK),
                           events=[reported(HEAD, OLD_LINK)])
        kind, data = case.result
        self.assertEqual(kind, "ci-passed", data)
        self.assertEqual(case.reruns, [["run", "rerun", "123", "--failed"]])
        self.assertEqual((data.get("head"), data.get("rerun_runs")), (HEAD, ["123"]))
        self.assertEqual((case.record or {}).get("runs"), ["123"])
        self.assertEqual((case.record or {}).get("attempt"), 1)

    def test_ci_used_rerun_blocks(self):
        fail = [check_entry("lint-job", "fail", NEW_LINK)]
        events = [reported(HEAD, OLD_LINK), reported(HEAD, NEW_LINK)]
        case = self.ci_run(fail, events=events, record=rerun_record())
        kind, data = case.result
        self.assertEqual((kind, data.get("cause")), ("blocked", "metadata"), data)
        self.assertIn(HEAD[:7], data.get("text") or "")
        self.assertEqual(case.reruns, [])
        with self.subTest("a record of an older attempt is ignored"):
            case = self.ci_run([check_entry("lint-job", "fail", OLD_LINK)], [check_entry("lint-job", "pass", NEW_LINK)],
                               events=[reported(HEAD, OLD_LINK)], record=rerun_record(attempt=0), attempt=1)
            self.assertEqual(case.result[0], "ci-passed", case.result)
            self.assertEqual(case.reruns, [["run", "rerun", "123", "--failed"]])

    def test_ci_failed_rerun_reports_new_log(self):
        case = self.ci_run([check_entry("lint-job", "fail", OLD_LINK)], [check_entry("lint-job", "fail", NEW_LINK)],
                           events=[reported(HEAD, OLD_LINK)])
        kind, data = case.result
        self.assertEqual(kind, "ci-failed", data)
        self.assertIn("NEWLOG", data.get("text") or "")
        self.assertEqual(data.get("links"), [ci_key(NEW_LINK)])
        self.assertEqual((data.get("head"), data.get("rerun_runs")), (HEAD, ["123"]))
        self.assertEqual(len(case.reruns), 1)

    def test_ci_new_head(self):
        old = [check_entry("lint-job", "fail", OLD_LINK)]
        with self.subTest("stale Actions checks are waited out"):
            case = self.ci_run(old, [check_entry("lint-job", "pass", NEW_LINK)],
                               events=[reported(OTHER_HEAD, OLD_LINK)])
            self.assertEqual(case.result[0], "ci-passed", case.result)
            self.assertEqual(case.reruns, [])
        with self.subTest("an external check with the same URL is reported"):
            case = self.ci_run([check_entry("ext", "fail", EXTERNAL_LINK)], events=[reported(OTHER_HEAD, EXTERNAL_LINK)])
            kind, data = case.result
            self.assertEqual(kind, "ci-failed", data)
            self.assertEqual((data.get("head"), data.get("links")), (HEAD, [ci_key(EXTERNAL_LINK)]))
            self.assertEqual(case.reruns, [])
        with self.subTest("no recorded ci-failed"):
            case = self.ci_run(old)
            self.assertEqual(case.result[0], "ci-failed", case.result)
            self.assertEqual(case.reruns, [])
        with self.subTest("a failure of another attempt does not count"):
            case = self.ci_run(old, events=[reported(HEAD, OLD_LINK, attempt=0)], attempt=1)
            self.assertEqual(case.result[0], "ci-failed", case.result)
            self.assertEqual(case.reruns, [])

    def test_ci_pending_rerun_waits_then_blocks(self):
        old = [check_entry("lint-job", "fail", OLD_LINK)]
        case = self.ci_run(old, events=[reported(HEAD, OLD_LINK)], record=rerun_record(), clock=True)
        kind, data = case.result
        self.assertEqual((kind, data.get("cause")), ("blocked", "metadata"), data)
        self.assertEqual(case.reruns, [])
        self.assertGreaterEqual(case.polls, load_step().NO_CHECKS_LIMIT // 60)
        self.assertEqual(data.get("rerun_runs"), ["123"])

    def test_ci_rerun_impossible_blocks(self):
        ext = [check_entry("ext", "fail", EXTERNAL_LINK)]
        old = [check_entry("lint-job", "fail", OLD_LINK)]
        events = [reported(HEAD, OLD_LINK)]
        with self.subTest("an external check on the same head"):
            case = self.ci_run(ext, events=[reported(HEAD, EXTERNAL_LINK)])
            kind, data = case.result
            self.assertEqual((kind, data.get("cause")), ("blocked", "metadata"), data)
            self.assertTrue(data.get("text"))
            self.assertEqual(case.reruns, [])
        with self.subTest("gh run rerun exits non-zero"):
            failing = lambda: types.SimpleNamespace(returncode=1, stdout="", stderr="HTTP 403 needs actions write")
            case = self.ci_run(old, events=events, rerun=failing)
            kind, data = case.result
            self.assertEqual((kind, data.get("cause")), ("blocked", "metadata"), data)
            self.assertIn("403", data.get("text") or "")
            self.assertIn("403", (case.record or {}).get("error") or "")
        with self.subTest("gh run rerun raises"):
            def broken():
                raise flowy_github.GitHubError("no token for the workspace")
            case = self.ci_run(old, events=events, rerun=broken)
            kind, data = case.result
            self.assertEqual((kind, data.get("cause")), ("blocked", "metadata"), data)
            self.assertIn("no token", data.get("text") or "")
            self.assertIn("no token", (case.record or {}).get("error") or "")

    def test_ci_failed_keys_are_bounded(self):
        checks = [check_entry(f"job-{i}", "fail", f"https://ci.example.com/{i}/" + "x" * 2500) for i in range(300)]
        case = self.ci_run(checks)
        kind, data = case.result
        self.assertEqual(kind, "ci-failed", data)
        expected = sorted({ci_key(c["link"]) for c in checks})[:200]
        self.assertEqual(data.get("links"), expected)
        self.assertTrue(all(re.fullmatch(r"[0-9a-f]{12}", k) for k in data.get("links") or []))
        self.assertLess(len(json.dumps(data)), 16000)
        event = reported(HEAD)
        event["data"]["links"] = data.get("links")
        again = self.ci_run(checks, events=[event])
        self.assertEqual(again.result[0], "blocked", again.result)
        self.assertEqual(again.reruns, [])

    def test_ci_rerun_review_findings(self):
        other = lambda bucket="pass": check_entry("dco", bucket, "https://github.com/o/r/actions/runs/999/job/1")
        lint = lambda bucket, link: check_entry("lint-job", bucket, link)
        rec = rerun_record()
        with self.subTest("a passing set without a new attempt is not accepted"):
            case = self.ci_run([other()], clock=True, events=[reported(HEAD, OLD_LINK)], record=rec)
            self.assertEqual(case.result[0], "blocked", case.result)
            self.assertEqual(case.result[1].get("rerun_runs"), ["123"])
        with self.subTest("an unrelated pending check does not move the deadline"):
            case = self.ci_run([other("pending"), lint("fail", OLD_LINK)], clock=True,
                               events=[reported(HEAD, OLD_LINK)], record=rec)
            self.assertEqual(case.result[0], "blocked", case.result)
            self.assertLessEqual(case.polls, 12)
        with self.subTest("no checks after a rerun keep the rerun data"):
            case = self.ci_run([], clock=True, events=[reported(HEAD, OLD_LINK)], record=rec)
            self.assertEqual((case.result[0], case.result[1].get("head"), case.result[1].get("rerun_runs")),
                             ("blocked", HEAD, ["123"]))
        with self.subTest("a details URL that is not a GitHub Actions run is not rerun"):
            url = "https://ci.example.org/actions/runs/123/job/456"
            case = self.ci_run([lint("fail", url)], events=[reported(HEAD, url)])
            self.assertEqual(case.result[0], "blocked", case.result)
            self.assertEqual(case.reruns, [])
        with self.subTest("a stale job of an earlier commit is not reported with a fresh one"):
            fresh = check_entry("unit-job", "fail", "https://github.com/o/r/actions/runs/124/job/5")
            case = self.ci_run([lint("fail", OLD_LINK), fresh], events=[reported(OTHER_HEAD, OLD_LINK)])
            kind, data = case.result
            self.assertEqual(kind, "ci-failed", data)
            self.assertEqual(data["links"], [ci_key(fresh["link"])])
            self.assertEqual(case.reruns, [])
        with self.subTest("a partial failure lists only the runs requested"):
            links = [f"https://github.com/o/r/actions/runs/{n}/job/1" for n in (1, 2, 3)]
            fail = [check_entry(f"j{n}", "fail", l) for n, l in enumerate(links)]
            bad = lambda: types.SimpleNamespace(returncode=1, stdout="", stderr="nope")
            case = self.ci_run(fail, events=[reported(HEAD, *links)], rerun=bad)
            self.assertEqual(case.result[0], "blocked", case.result)
            self.assertNotIn("rerun_runs", case.result[1])
            self.assertEqual(len(case.reruns), 1)


if __name__ == "__main__":
    unittest.main()
