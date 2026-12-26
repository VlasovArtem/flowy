"""Tests for `flowy-tick-step`: script actions that write result files (event-driven coordinator, task 1)."""
import hashlib
import importlib.machinery
import importlib.util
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

from tests.helpers import BIN, clone_fixture, copy_tree, ROOT
from tests.test_flowy_task_worktree import BRANCH, HAS_YQ, Fixture, git, write_exec

sys.path.insert(0, str(BIN))
import flowy_actions  # noqa: E402
import flowy_events  # noqa: E402
import flowy_flow  # noqa: E402
import flowy_github  # noqa: E402
import flowy_tick_report  # noqa: E402


def load_step():
    loader = importlib.machinery.SourceFileLoader("flowy_tick_step", str(BIN / "flowy-tick-step"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module

AGENT_KINDS = {"tests", "implement", "fix", "review", "verify", "decider", "pr-fix"}
STRIPPED = ("FLOWY_RESULT", "FLOWY_AGENT_SESSION", "AGTERM_SESSION_ID", "FLOWY_STATE_HOOK")
TEST_ONE = "tests.test_app.AppTest.test_one"
TEST_TWO = "tests.test_app.AppTest.test_two"
TEST_FILE = """import unittest


class AppTest(unittest.TestCase):
    def test_one(self):
        pass

    def test_two(self):
        pass
"""
PLAN = f"""---
task: 3
feature: demo
title: Demo step
branch: {BRANCH}
base: main
review: standard
type: feat
scope: demo
---

# Task 3

## Goal
Do the thing. ACs covered: AC-1, AC-2.

## Files
| File | New / changed | What |
|---|---|---|
| `src/app.py` | new | code |
| `tests/test_app.py` | new | tests |

## Tests first
| # | AC | Test (package.Name/sub) | Kind | Scenario | Expected |
|---|---|---|---|---|---|
| 1 | AC-1 | {TEST_ONE} | unit | one | ok |
| 2 | AC-2 | {TEST_TWO} | unit | two | ok |

## Steps
1. Write it.
"""

# a fake of flowy-task-step / flowy-run: scripted output per subcommand, every call logged
FAKE_SCRIPT = """#!/usr/bin/env python3
import json, os, pathlib, sys
T = pathlib.Path(__file__).resolve().parents[2]
key = {prefix!r} + sys.argv[1]
with open(T / "calls.log", "a") as f:
    f.write(json.dumps({{"key": key, "argv": sys.argv[1:], "cwd": os.getcwd()}}) + "\\n")
table = json.loads((T / "fake.json").read_text())
kind = sys.argv[sys.argv.index("--kind") + 1] if "--kind" in sys.argv else ""
out, code, err = table.get(key + ":" + kind) or table.get(key, ["", 2, "unscripted call " + key])
if out:
    print(out)
if err:
    print(err, file=sys.stderr)
sys.exit(code)
"""

FAKE_GH = """#!/usr/bin/env python3
import json, pathlib, sys
T = pathlib.Path(__file__).resolve().parents[1]
args = sys.argv[1:]
URL = "https://github.com/o/r/pull/7"


def value(flag):
    return args[args.index(flag) + 1] if flag in args else None


with open(T / "gh.log", "a") as f:
    f.write(json.dumps(args) + "\\n")
pr = T / "pr"
if args[:2] == ["pr", "create"]:
    if pr.exists():
        sys.exit('a pull request for branch "x" into branch "main" already exists:\\n' + URL)
    pr.write_text("7")
    with open(T / "created", "a") as f:
        f.write("x\\n")
    body = value("--body-file")
    (T / "pr-body").write_text(pathlib.Path(body).read_text() if body else value("--body") or "")
    print(URL)
elif args[:2] in (["pr", "view"], ["pr", "list"]):
    found = {{"number": 7, "url": URL}}
    if args[1] == "list":
        print(json.dumps([found] if pr.exists() else []))
    elif pr.exists():
        print(json.dumps(found))
    else:
        sys.exit("no pull requests found")
elif args[:2] == ["pr", "checks"]:
    checks = json.loads((T / "checks.json").read_text())
    if checks is None:
        sys.exit("no checks reported on the 'x' branch")
    if "--json" in args:
        print(json.dumps(checks))
    else:
        for c in checks:
            print("\\t".join((c["name"], c["bucket"], "1s", c["link"])))
    buckets = {{c["bucket"] for c in checks}}
    sys.exit(8 if "pending" in buckets else 1 if "fail" in buckets else 0)
elif args[:2] == ["run", "view"]:
    print((T / "run.log").read_text())
elif args[:2] == ["run", "rerun"]:
    # the failed jobs start again under new job ids and pass
    checks = json.loads((T / "checks.json").read_text())
    for c in checks:
        if c["bucket"] == "fail":
            c.update(bucket="pass", state="SUCCESS", link=c["link"].replace("/job/456", "/job/789"))
    (T / "checks.json").write_text(json.dumps(checks))
else:
    sys.exit("unsupported")
"""


def check_entry(name, bucket, link=None):
    return {"name": name, "bucket": bucket, "state": {"pass": "SUCCESS", "fail": "FAILURE"}.get(bucket, "PENDING"),
            "link": link or "https://github.com/o/r/actions/runs/123/job/456"}


HEAD = "a1b2c3d4e5f6" + "0" * 28
OTHER_HEAD = "f" * 40
OLD_LINK = "https://github.com/o/r/actions/runs/123/job/456"
NEW_LINK = "https://github.com/o/r/actions/runs/123/job/789"
EXTERNAL_LINK = "https://ci.example.com/build/1"


def ci_key(link):
    return hashlib.sha256(link.encode()).hexdigest()[:12]


def reported(head, *links, attempt=1, task="3"):
    """A recorded ci-failed event."""
    return {"v": "1.1", "id": f"e-{head[:6]}-{attempt}-{len(links)}", "feature": "demo", "task": task,
            "attempt": attempt, "type": "ci-failed", "producer": {}, "ts": "2026-01-01T00:00:00", "action": "a1",
            "data": {"text": "failed checks: x", "head": head, "links": sorted(ci_key(l) for l in links)}}


def rerun_record(attempt=1, head=HEAD, runs=("123",), links=(OLD_LINK,), error=None):
    return {"attempt": attempt, "head": head, "runs": list(runs), "links": sorted(ci_key(l) for l in links),
            "error": error}


@unittest.skipUnless(HAS_YQ, "yq is required")
class StepTest(Fixture, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._template = cls("test_ci_green")
        cls._template.addCleanup = cls.addClassCleanup
        cls._template.make_fixture()
        # flowy-task-step reads 1_plan.md with it
        copy_tree(ROOT / "tui", cls._template.fh / "tui")

    def fresh(self):
        """A copy of the class fixture with its absolute paths repointed."""
        template = self._template
        base = pathlib.Path(tempfile.mkdtemp(prefix="flowy-tickstep-")).resolve()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        root = base / "root"
        clone_fixture(template.t, root)

        def moved(path):
            return root / path.relative_to(template.t)

        self.t = root
        for attr in ("origin", "repo", "fh", "ws_dir", "feature", "task", "worktree_path"):
            setattr(self, attr, moved(getattr(template, attr)))
        self.env = {k: v.replace(str(template.t), str(root)) for k, v in template.env.items()}

    def setUp(self):
        self.fresh()
        self.elsewhere = self.t / "elsewhere"
        self.elsewhere.mkdir()
        self.result_file = self.t / "result.json"
        for name in STRIPPED:
            self.env.pop(name, None)
        fakebin = self.t / "fakebin"
        write_exec(fakebin / "gh", FAKE_GH.format())
        self.env.update(PATH=f"{fakebin}{os.pathsep}{self.env['PATH']}", FLOWY_CI_INTERVAL="0.1")
        self.plan_file = self.task / "0_plan.md"
        self.plan_file.write_text(PLAN)

    # -- helpers

    def make_worktree(self):
        r = subprocess.run([str(self.fh / "bin" / "flowy-task-step"), "worktree", "--task-dir", str(self.task)],
                           cwd=self.elsewhere, env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.wt = self.worktree_path

    def write_sources(self, test_text=TEST_FILE):
        for path, text in (("src/app.py", "X = 1\n"), ("tests/test_app.py", test_text)):
            target = self.wt / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)

    def commit_sources(self, *extra):
        for path in extra:
            (self.wt / path).write_text("extra\n")
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-q", "-m", "work")

    def command(self, kind, *args):
        return [str(self.fh / "bin" / "flowy-tick-step"), kind, "--task-dir", str(self.task), *args]

    def tick(self, kind, *args, env=None):
        self.result_file.unlink(missing_ok=True)
        return subprocess.run(self.command(kind, *args), cwd=self.elsewhere, capture_output=True, text=True,
                              env={**self.env, "FLOWY_RESULT": str(self.result_file), **(env or {})}, timeout=120)

    def result(self, kind, *args, env=None):
        """(type, data) of a successful step, checked against the event schema and the one-line limit."""
        r = self.tick(kind, *args, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.result_file.exists(), r.stdout + r.stderr)
        out = json.loads(self.result_file.read_text())
        self.assertEqual(set(out), {"type", "data"})
        self.assert_valid(out)
        return out["type"], out["data"]

    def assert_valid(self, out):
        event = {"v": "1.1", "id": "e1", "feature": "demo", "task": "3", "attempt": 0, "producer": {},
                 "ts": "2026-01-01T00:00:00", "action": "a1", **out}
        schema = json.loads(flowy_events.SCHEMA_PATH.read_text())
        flowy_events.check_schema(event, schema, schema, "")
        stack = [out["data"]]
        while stack:
            value = stack.pop()
            if isinstance(value, str):
                self.assertLessEqual(len(value), flowy_events.MAX_TEXT)
                self.assertEqual(len(value.splitlines()), 1 if value else 0, repr(value))
            elif isinstance(value, dict):
                stack += value.values()
            elif isinstance(value, list):
                stack += value

    def state_file(self):
        return json.loads((self.feature / "state.json").read_text())

    def set_task(self, **fields):
        state = self.state_file()
        state["tasks"]["3"].update(fields)
        (self.feature / "state.json").write_text(json.dumps(state))

    def lines(self, name):
        path = self.t / name
        return path.read_text().splitlines() if path.exists() else []

    def fake_scripts(self):
        for name, prefix in (("flowy-task-step", ""), ("flowy-run", "run:")):
            write_exec(self.fh / "bin" / name, FAKE_SCRIPT.format(prefix=prefix))

    def script(self, **outputs):
        """outputs: key -> (stdout, exit[, stderr]); `run_x` stands for the flowy-run check x."""
        table = {k.replace("run_", "run:"): [v[0], v[1], v[2] if len(v) > 2 else ""] for k, v in outputs.items()}
        (self.t / "fake.json").write_text(json.dumps(table))
        (self.t / "calls.log").unlink(missing_ok=True)

    def calls(self, key):
        return [c for c in map(json.loads, self.lines("calls.log")) if c["key"] == key]

    def assert_worktree_repo(self, key):
        calls = self.calls(key)
        self.assertTrue(calls, f"{key} was not called")
        for c in calls:
            self.assertIn("--repo", c["argv"], c)
            self.assertEqual(c["argv"][c["argv"].index("--repo") + 1], str(self.wt), c)

    # -- the CLI

    def test_every_script_kind_has_a_step(self):
        kinds = set(flowy_flow.RESULTS) - AGENT_KINDS
        self.assertTrue(kinds)
        for kind in sorted(kinds):
            with self.subTest(kind):
                r = self.tick(kind, "--help")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn("invalid choice", self.tick(kind).stderr)
        for kind in ("bogus", "implement"):
            with self.subTest(kind):
                r = self.tick(kind)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(kind, r.stderr)
                self.assertFalse(self.result_file.exists())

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

    # -- commit and ship on real git

    def test_commit_repeated(self):
        self.make_worktree()
        self.write_sources()
        before = git(self.wt, "rev-list", "--count", "HEAD").stdout
        self.assertEqual(self.result("commit")[0], "committed")
        self.assertEqual(self.result("commit")[0], "committed")
        after = git(self.wt, "rev-list", "--count", "HEAD").stdout
        self.assertEqual(int(after), int(before) + 1)
        subject = git(self.wt, "log", "-1", "--format=%s").stdout
        self.assertIn("feat", subject)
        self.assertIn("demo", subject)
        self.assertIn("Demo step", subject)
        self.set_task(flow={"attempt": 0, "step": "commit", "open": [], "round": 1})
        (self.wt / "src" / "app.py").write_text("X = 2\n")
        self.assertEqual(self.result("commit")[0], "committed")
        self.assertIn("apply review fixes", git(self.wt, "log", "-1", "--format=%s").stdout)
        (self.wt / "src" / "app.py").write_text("X = 3\n")
        self.assertEqual(self.result("commit-tests")[0], "committed")
        subject = git(self.wt, "log", "-1", "--format=%s").stdout
        self.assertTrue(subject.startswith("test"), subject)
        self.assertIn("add tests for Demo step", subject)
        self.set_task(flow={"attempt": 4, "step": "commit", "open": [], "pr_round": {"round": 1, "only": []}})
        (self.wt / "src" / "app.py").write_text("X = 4\n")
        count = int(git(self.wt, "rev-list", "--count", "HEAD").stdout)
        self.assertEqual(self.result("commit")[0], "committed")
        subject = git(self.wt, "log", "-1", "--format=%s").stdout
        self.assertTrue(subject.startswith("fix"), subject)
        self.assertIn("address review comments (round 1)", subject)
        self.assertEqual(int(git(self.wt, "rev-list", "--count", "HEAD").stdout), count + 1)
        self.assertEqual(self.result("commit")[0], "committed")  # nothing changed: no second commit
        self.assertEqual(int(git(self.wt, "rev-list", "--count", "HEAD").stdout), count + 1)

    def test_ship_repeated(self):
        self.make_worktree()
        self.write_sources()
        self.commit_sources()
        for _ in range(2):
            kind, data = self.result("ship")
            self.assertEqual((kind, int(data["pr"])), ("shipped", 7))
        self.assertEqual(len(self.lines("created")), 1)
        self.assertEqual(git(self.origin, "rev-parse", BRANCH).stdout, git(self.wt, "rev-parse", "HEAD").stdout)
        self.set_task(pr="7", flow={"attempt": 4, "step": "ship", "open": [], "pr": 7,
                                    "pr_round": {"round": 1, "only": []}})
        (self.wt / "src" / "app.py").write_text("X = 5\n")
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-q", "-m", "round fix")
        kind, data = self.result("ship")
        self.assertEqual((kind, int(data["pr"])), ("shipped", 7))
        calls = [json.loads(line) for line in self.lines("gh.log")]
        self.assertFalse([c for c in calls if c[:2] in (["pr", "edit"], ["pr", "ready"])], calls)
        self.assertEqual(len(self.lines("created")), 1)
        self.assertEqual(git(self.origin, "rev-parse", BRANCH).stdout, git(self.wt, "rev-parse", "HEAD").stdout)

    # -- CI

    def ci_setup(self, checks):
        self.make_worktree()
        self.state("task", "3", "pr=7")
        (self.t / "checks.json").write_text(json.dumps(checks))

    def test_ci_green(self):
        self.ci_setup([check_entry("lint-job", "pass"), check_entry("unit-job", "pass")])
        self.assertEqual(self.result("ci")[0], "ci-passed")

    def test_ci_red(self):
        self.ci_setup([check_entry("unit-job", "pass"), check_entry("lint-job", "fail")])
        noise = "".join(f"noise line {i} " + "x" * 80 + "\n" for i in range(200))
        (self.t / "run.log").write_text(noise + "LAST-LINE-MARKER boom\n")
        kind, data = self.result("ci")
        self.assertEqual(kind, "ci-failed")
        self.assertIn("lint-job", data["text"])
        self.assertIn("LAST-LINE-MARKER", data["text"])

    def test_ci_pending_never_passes(self):
        self.ci_setup([check_entry("unit-job", "pending")])
        for name, checks in (("pending", [check_entry("unit-job", "pending")]), ("none reported", None)):
            with self.subTest(name):
                (self.t / "checks.json").write_text(json.dumps(checks))
                (self.t / "gh.log").unlink(missing_ok=True)
                self.result_file.unlink(missing_ok=True)
                p = subprocess.Popen(self.command("ci"), cwd=self.elsewhere, stdout=subprocess.DEVNULL,
                                     stderr=subprocess.DEVNULL, start_new_session=True,
                                     env={**self.env, "FLOWY_RESULT": str(self.result_file)})
                try:
                    deadline = time.monotonic() + 30
                    while len(self.lines("gh.log")) < 3 and p.poll() is None and time.monotonic() < deadline:
                        time.sleep(0.05)
                    self.assertIsNone(p.poll(), "the step ended while CI had no verdict")
                    self.assertGreaterEqual(len(self.lines("gh.log")), 3, "the step does not poll")
                    self.assertFalse(self.result_file.exists())
                finally:
                    try:
                        os.killpg(p.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    p.wait()

    # -- final

    def final_setup(self, *extra, plan=PLAN, test_text=TEST_FILE):
        self.plan_file.write_text(plan)
        self.make_worktree()
        self.write_sources(test_text)
        self.commit_sources(*extra)
        (self.task / "result.md").write_text(f"## ACs\n| AC-1 | {TEST_ONE} |\n| AC-2 | {TEST_TWO} |\n")

    def test_final_ok(self):
        self.final_setup()
        self.set_task(pr="7")
        self.assertEqual(self.result("final"), ("final-checked", {"ok": True}))
        result = (self.task / "result.md").read_text()
        self.assertIn("Status: DONE", result)
        self.assertIn("PR: #", result.replace("\u200b", ""))

    def test_final_resets_approved(self):
        self.final_setup()
        self.set_task(pr="7", flow={"attempt": 4, "step": "final", "open": [], "pr": 7,
                                    "pr_round": {"round": 1, "only": []}})
        replies = self.task / "pr" / "replies.json"
        replies.parent.mkdir(exist_ok=True)
        replies.write_text(json.dumps([{"id": "t1", "kind": "thread", "reply_to": 5, "body": "done", "approved": True},
                                       {"id": "t2", "kind": "comment", "body": "", "approved": True}]))
        (self.wt / "stray_file.txt").write_text("left by the fixer\n")
        kind, data = self.result("final")
        self.assertEqual(kind, "blocked")
        self.assertIn("stray_file.txt", data["text"])
        self.assertTrue(all(r["approved"] for r in json.loads(replies.read_text())), "blocked: replies untouched")
        (self.wt / "stray_file.txt").unlink()
        kind, data = self.result("final")  # the fixer left no round file
        self.assertEqual(kind, "blocked")
        self.assertIn("round-1.md", data["text"])
        self.assertTrue(all(r["approved"] for r in json.loads(replies.read_text())), "blocked: replies untouched")
        (self.task / "pr" / "round-1.md").write_text("what the round did\n")
        self.assertEqual(self.result("final"), ("final-checked", {"ok": True}))
        rows = json.loads(replies.read_text())
        self.assertEqual([r["id"] for r in rows], ["t1", "t2"])
        self.assertEqual([r["approved"] for r in rows], [False, False])
        self.assertEqual(rows[0]["body"], "done")

    def test_final_out_of_plan(self):
        self.final_setup("extra_file.txt")
        kind, data = self.result("final")
        self.assertEqual((kind, data["cause"]), ("blocked", "scope"))
        self.assertIn("extra_file.txt", data["text"])

    def test_final_missing_ac(self):
        self.final_setup(plan=PLAN.replace("AC-1, AC-2.", "AC-1, AC-2, AC-3."))
        kind, data = self.result("final")
        self.assertEqual((kind, data["cause"]), ("blocked", "metadata"))
        self.assertIn("AC-3", data["text"])
        self.assertNotIn("AC-1", data["text"])

    def test_missing_test_and_changed_plan(self):
        self.make_worktree()
        self.write_sources(TEST_FILE.replace("def test_two", "def other"))
        with self.subTest("red names the missing test"):
            kind, data = self.result("red")
            self.assertEqual(kind, "red-invalid")
            self.assertIn("test_two", data["reason"])
            self.assertNotIn("test_one", data["reason"])
        with self.subTest("final sees the AC without its test"):
            self.commit_sources()
            kind, data = self.result("final")
            self.assertEqual((kind, data["cause"]), ("blocked", "metadata"))
            self.assertIn("AC-2", data["text"])
        self.set_task(plan_hash=hashlib.sha256(self.plan_file.read_bytes()).hexdigest())
        self.plan_file.write_text(PLAN + "\nedited after the start\n")
        (self.wt / "src" / "app.py").write_text("X = 2\n")
        head = git(self.wt, "rev-parse", "HEAD").stdout
        for step in ("commit", "ship", "final"):
            with self.subTest(step):
                kind, data = self.result(step)
                self.assertEqual((kind, data["cause"]), ("blocked", "scope"))
        self.assertEqual(git(self.wt, "rev-parse", "HEAD").stdout, head)
        self.assertEqual(self.lines("created"), [])

    # -- reports

    def review_history(self):
        """A review with a refuted finding and a disputed one the fixer resolved, as events.jsonl and the flow."""
        poison = "Closes #1 @x please"
        findings = [{"id": "R-2", "severity": "major", "text": f"refuted: {poison}"},
                    {"id": "R-3", "severity": "critical", "text": f"disputed: {poison}"}]
        resolution = {"id": "R-3", "test": TEST_ONE, "passed": True}
        events = [
            ("3", "review-done", {"findings": findings}),
            ("3", "verified", {"verdicts": [{"id": "R-2", "verdict": "REFUTED", "path": "src/app.py:1"},
                                            {"id": "R-3", "verdict": "UNSETTLED", "path": "src/app.py:1"}]}),
            ("3", "fixed", {"unresolved": [], "resolutions": [resolution]}),
            ("4", "review-done", {"findings": [{"id": "OTHER-TASK", "severity": "major"}]}),
        ]
        with open(self.feature / "events.jsonl", "a") as f:
            for i, (task, kind, data) in enumerate(events):
                f.write(json.dumps({"v": "1.1", "id": f"e{i}", "feature": "demo", "task": task, "attempt": 0,
                                    "type": kind, "action": f"a{i}", "ts": "2026-01-01T00:00:00",
                                    "producer": {"role": "launcher", "session": "s1"}, "data": data}) + "\n")
        (self.task / ".run").mkdir(exist_ok=True)
        (self.task / ".run" / "sessions.jsonl").write_text(
            "not json\n" + json.dumps({"spawn": "s1", "name": "security", "role": "reviewer"}) + "\n")
        self.set_task(flow={"attempt": 0, "step": "ship", "open": [], "round": 1, "resolutions": [resolution]})

    def ledger(self):
        rows = []
        for line in self.lines(str(self.feature / "findings.jsonl")):
            try:
                rows.append(json.loads(line))
            except ValueError:
                pass
        return [r for r in rows if isinstance(r, dict)]

    def assert_inert(self, text):
        self.assertNotRegex(text, re.compile(r"\b(clos|fix|resolv)(e|es|ed)?\s+#1\b", re.I))
        self.assertNotRegex(text, r"@x\b")

    def test_report_files_and_draft_pr(self):
        self.make_worktree()
        self.write_sources()
        self.commit_sources()
        self.review_history()
        self.assertEqual(self.result("ship")[0], "shipped")
        result = (self.task / "result.md").read_text()
        for expected in ("Demo step", "AC-1", "AC-2", TEST_ONE, TEST_TWO, BRANCH):
            self.assertIn(expected, result)
        review = (self.task / "review.md").read_text()
        self.assertIn("R-3", review)
        create = [a for a in map(json.loads, self.lines("gh.log")) if a[:2] == ["pr", "create"]]
        self.assertEqual(len(create), 1)
        self.assertIn("--draft", create[0])
        self.assertIn("PR: https://github.com/o/r/pull/7 (draft)", result)
        self.assertNotIn("Status: DONE", result)
        self.assertIn("Demo step", create[0][create[0].index("--title") + 1])
        body = (self.t / "pr-body").read_text()
        for expected in ("AC-1", "AC-2", "R-3"):
            self.assertIn(expected, body)
        self.assertRegex(body, r"(?i)validation")
        self.assertRegex(body, r"(?i)review")

    def test_review_report_and_body_safety(self):
        self.make_worktree()
        self.write_sources()
        self.commit_sources()
        self.review_history()
        (self.feature / "findings.jsonl").write_text("\n[1]\n{truncated\n")
        for _ in range(2):
            self.assertEqual(self.result("ship")[0], "shipped")
        review = (self.task / "review.md").read_text()
        for finding in ("R-2", "R-3"):
            self.assertIn(finding, review)
        self.assertNotIn("OTHER-TASK", review)
        rows = self.ledger()
        self.assertEqual(len(rows), 2, rows)
        by_id = {r["note"].split()[0]: r for r in rows}
        self.assertEqual(by_id["R-2"]["status"], "rejected")
        self.assertEqual(by_id["R-3"]["status"], "accepted")
        for row in rows:
            self.assertEqual((str(row["task"]), row["stage"]), ("3", "review"))
            self.assertEqual(row["reviewer"], "security")
        self.assert_inert((self.t / "pr-body").read_text())
        self.assertFalse((self.feature / "cost.md").exists())
        ledger = self.feature / "findings.jsonl"  # flowy-cost.py does not take the broken lines
        ledger.write_text("".join(json.dumps(row) + "\n" for row in self.ledger()))
        r = self.tick("final")
        self.assertEqual(r.stdout.strip(), "final-checked", r.stderr)
        self.assertNotIn("warning", r.stderr)
        self.assertTrue((self.feature / "cost.md").exists())

    # -- review findings

    def commit_subject(self):
        return git(self.wt, "log", "-1", "--format=%s").stdout.strip()

    def test_commit_type_and_ticket(self):
        self.plan_file.write_text(PLAN.replace("type: feat\n", "").replace("Demo step", "Fix login bug"))
        self.make_worktree()
        (self.feature / "1_plan.md").write_text("---\ntype: bugfix\n---\n")
        self.write_sources()
        self.assertEqual(self.result("commit")[0], "committed")
        self.assertEqual(self.commit_subject(), "fix(demo): demo | Fix login bug")
        with self.subTest("the task issue"):
            self.set_task(issue="12")
            (self.wt / "src" / "app.py").write_text("X = 2\n")
            self.result("commit")
            self.assertEqual(self.commit_subject(), "fix(demo): #12 | Fix login bug")
        with self.subTest("the feature ticket, also in the PR title"):
            state = self.state_file()
            state["ticket"] = "#387"
            (self.feature / "state.json").write_text(json.dumps(state))
            (self.wt / "src" / "app.py").write_text("X = 3\n")
            self.result("commit")
            self.assertEqual(self.commit_subject(), "fix(demo): #387 | Fix login bug")
            title, _ = flowy_tick_report.write_reports(self.task, {})
            self.assertEqual(title, "fix(demo): #387 | Fix login bug")

    def test_title_keywords(self):
        for keyword in ("Closes #1", "fix: GH-2", "resolve o/r#3", "Fixes https://x/y"):
            with self.subTest(keyword):
                self.assertNotIn(keyword.split()[0].rstrip(":"), flowy_tick_report.inert(keyword, title=True))
        self.assertEqual(flowy_tick_report.inert("Close idle sessions", title=True), "Close idle sessions")

    def test_status_and_disputed(self):
        confirmed = {"verdict": "CONFIRMED", "path": "a.py:1"}
        self.assertEqual(flowy_tick_report.status(confirmed, {"proof": "a.py:2"}), "accepted")
        self.assertEqual(flowy_tick_report.status({"verdict": "UNSETTLED"}, {"proof": "a.py:2"}), "rejected")
        findings = [{"id": "SETTLED", "severity": "major", "protected": True},
                    {"id": "NO-PATH", "severity": "major"}]
        events = [("review-done", {"findings": findings}),
                  ("verified", {"verdicts": [dict(confirmed, id="SETTLED"), {"id": "NO-PATH", "verdict": "CONFIRMED"}]})]
        (self.feature / "events.jsonl").write_text("".join(
            json.dumps({"task": "3", "type": kind, "data": data}) + "\n" for kind, data in events))
        _, body = flowy_tick_report.write_reports(
            self.task, {"resolutions": [{"id": i, "proof": "a.py:2"} for i in ("SETTLED", "NO-PATH")]})
        disputed = pathlib.Path(body).read_text().split("Disputed findings settled by the fixer:")[1]
        self.assertIn("NO-PATH", disputed)
        self.assertNotIn("SETTLED", disputed)

    def test_minor_follow_ups(self):
        findings = [{"id": "MAJOR", "severity": "major", "text": "major text"},
                    {"id": "DONE", "severity": "minor", "text": "done text"},
                    {"id": "OPEN", "severity": "minor", "file": "a.py", "line": 7, "text": "Closes #1 @x open text"}]
        events = [("review-done", {"findings": findings}),
                  ("verified", {"verdicts": [{"id": "MAJOR", "verdict": "CONFIRMED", "path": "a.py:1"}]}),
                  ("fixed", {"unresolved": [], "minors_fixed": ["DONE", "MAJOR", "UNKNOWN", {}]}),
                  ("fixed", {"unresolved": [], "minors_fixed": "OPEN"})]
        (self.feature / "events.jsonl").write_text("".join(
            json.dumps({"task": "3", "type": kind, "data": data}) + "\n" for kind, data in events))
        _, body = flowy_tick_report.write_reports(self.task, {})
        for path in (pathlib.Path(body), self.task / "result.md"):
            with self.subTest(path.name):
                text = path.read_text()
                self.assertIn("Accepted: 2. Rejected: 0. Dropped: 0. Minor follow-ups: 1.", text)
                self.assertIn("OPEN a.py:7", text)
                self.assertIn("open text", text)
                self.assertNotIn("done text", text)
                self.assertNotIn("Disputed", text)
                self.assert_inert(text)
        self.assertRegex((self.task / "review.md").read_text(), r"\| OPEN \| minor \|.*\| follow-up \|")
        self.assertEqual({r["note"].split()[0]: r["status"] for r in self.ledger()},
                         {"MAJOR": "accepted", "DONE": "accepted", "OPEN": "dropped"})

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

    # -- Rust names

    def rust_plan(self, files, names):
        head = PLAN.split("## Files")[0]
        rows = "".join(f"| `{f}` | new | x |\n" for f in files)
        tests = "".join(f"| {i} | AC-1 | {n} | unit | s | ok |\n" for i, n in enumerate(names, 1))
        return (head + "## Files\n| File | New / changed | What |\n|---|---|---|\n" + rows +
                "\n## Tests first\n| # | AC | Test (package.Name/sub) | Kind | Scenario | Expected |\n"
                "|---|---|---|---|---|---|\n" + tests + "\n## Steps\n1. Write it.\n")

    def rust_setup(self, files, names, sources):
        """A worktree with the plan's rows and the sources (path -> text) written, fake red scripts."""
        self.plan_file.write_text(self.rust_plan(files, names))
        if getattr(self, "wt", None) is None:
            self.make_worktree()
        for folder in ("app", "crates"):
            shutil.rmtree(self.wt / folder, ignore_errors=True)
        for path, text in sources.items():
            target = self.wt / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)
        self.fake_scripts()
        self.script(red=("RED-OK", 0))

    def cargo(self, name):
        return f'[package]\nname = "{name}"\nversion = "0.1.0"\n'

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

    def ci_case(self, module, *polls, head=HEAD, events=(), record=None, attempt=1, rerun=None):
        """ci() of a Step with a task folder, a feature folder with `events`, an optional rerun `record`, a fake
        git giving `head` and a fake gh giving each poll's checks in turn, the last one for ever. `rerun` fakes
        flowy_github.run_gh."""
        base = pathlib.Path(tempfile.mkdtemp(prefix="flowy-ci-")).resolve()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        feature_dir = base / "feature"
        task_dir = feature_dir / "tasks" / "3"
        (task_dir / ".run").mkdir(parents=True)
        (base / "wt").mkdir()
        if events:
            (feature_dir / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
        if record is not None:
            (task_dir / ".run" / "ci.json").write_text(json.dumps(record))
        step = object.__new__(module.Step)
        step.flow, step.task, step.n, seen = {"pr": 7}, {"attempt": attempt, "worktree": str(base / "wt")}, "3", []
        step.task_dir, step.feature_dir = task_dir, feature_dir
        step.git = lambda *args: head + "\n"

        def gh(*args):
            if args[:2] == ("run", "view"):
                return types.SimpleNamespace(stdout="NEWLOG boom\n", stderr="", returncode=0)
            checks = polls[min(len(seen), len(polls) - 1)]
            seen.append(args)
            return types.SimpleNamespace(stdout=json.dumps(checks), stderr="", returncode=0)

        step.gh = gh
        calls = []

        def run_gh(args, **kw):
            calls.append(list(args))
            return (rerun or (lambda: types.SimpleNamespace(returncode=0, stdout="", stderr="")))()

        with mock.patch.object(flowy_github, "run_gh", run_gh):
            result = step.ci()
        record_path = task_dir / ".run" / "ci.json"
        stored = json.loads(record_path.read_text()) if record_path.exists() else None
        return types.SimpleNamespace(result=result, polls=len(seen), reruns=calls, record=stored)

    def ci_run(self, *polls, clock=False, **kw):
        """ci_case with no sleeping: a zero interval, or a fake clock with a 60 s interval."""
        module = load_step()
        if not clock:
            with mock.patch.dict(os.environ, {"FLOWY_CI_INTERVAL": "0"}):
                return self.ci_case(module, *polls, **kw)
        now = [1000.0]
        fake = types.SimpleNamespace(monotonic=lambda: now[0], sleep=lambda s: now.__setitem__(0, now[0] + s))
        with mock.patch.object(module, "time", fake), mock.patch.dict(os.environ, {"FLOWY_CI_INTERVAL": "60"}):
            return self.ci_case(module, *polls, **kw)

    def ci_step(self, module, *polls):
        """ci() of a Step whose gh gives each poll's checks in turn, the last one for ever."""
        case = self.ci_case(module, *polls)
        return case.result, case.polls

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

    def test_ci_flaky_failure_passes_after_rerun(self):
        self.ci_setup([check_entry("unit-job", "pass"), check_entry("lint-job", "fail")])
        (self.t / "run.log").write_text("flaky boom\n")
        kind, data = self.result("ci")
        self.assertEqual(kind, "ci-failed", data)
        attempt = self.task_state().get("attempt", 0)
        event = {"v": "1.1", "id": "e-flaky", "feature": "demo", "task": "3", "attempt": attempt, "type": kind,
                 "producer": {}, "ts": "2026-01-01T00:00:00", "action": "a1", "data": data}
        with open(self.feature / "events.jsonl", "a") as f:
            f.write(json.dumps(event) + "\n")
        kind, data = self.result("ci")
        self.assertEqual(kind, "ci-passed", data)
        reruns = [l for l in self.lines("gh.log") if json.loads(l)[:2] == ["run", "rerun"]]
        self.assertEqual([json.loads(l) for l in reruns], [["run", "rerun", "123", "--failed"]])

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

    # -- the launcher's environment

    def test_children_env(self):
        real = self.fh / "bin" / "flowy-task-step"
        real.rename(real.with_name("flowy-task-step.real"))
        write_exec(real, f"""#!/usr/bin/env python3
import json, os, sys
with open({str(self.t / "env.log")!r}, "a") as f:
    f.write(json.dumps([sys.argv[1], [n for n in {STRIPPED!r} if n in os.environ]]) + "\\n")
os.execv({str(real) + ".real"!r}, [{str(real) + ".real"!r}, *sys.argv[1:]])
""")
        launcher = {"FLOWY_AGENT_SESSION": "agent-1", "AGTERM_SESSION_ID": "session-1", "FLOWY_STATE_HOOK": "off"}
        self.assertEqual(self.result("branch", env=launcher)[0], "branch-ready")
        calls = [json.loads(l) for l in self.lines("env.log")]
        self.assertEqual([c[0] for c in calls], ["worktree", "branch"])
        self.assertEqual([c[1] for c in calls], [[], []])
        task = self.task_state()
        self.assertEqual(task["stage"], "implementation")
        self.assertEqual(task["worktree"], str(self.worktree_path))
        self.assertFalse(task.get("session"))
        self.assertEqual(git(self.repo, "symbolic-ref", "HEAD").stdout.strip(), "refs/heads/main")


if __name__ == "__main__":
    unittest.main()
