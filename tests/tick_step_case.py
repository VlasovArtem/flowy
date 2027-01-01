"""Fixture data and helpers of the bin/flowy-tick-step tests (test_flowy_tick_step and its unit module)."""
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import re
import shutil
import sys
import tempfile
import types
from unittest import mock

from tests.helpers import BIN
from tests.test_flowy_task_worktree import BRANCH, git
from tests.state_helper import read_state, write_state

sys.path.insert(0, str(BIN))
import flowy_events  # noqa: E402
import flowy_github  # noqa: E402
import flowy_schedule_inputs  # noqa: E402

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
    found = {{"number": 7, "url": URL, "mergeable": "MERGEABLE", "headRefOid": "", "baseRefName": "main"}}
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


class StepHelpers:
    """Helpers over a task fixture: `self.t`, `self.fh`, `self.feature`, `self.task`, `self.wt`, `self.result_file`."""

    def write_sources(self, test_text=TEST_FILE):
        for path, text in (("src/app.py", "X = 1\n"), ("tests/test_app.py", test_text)):
            target = self.wt / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text)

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
        return read_state(self.feature)

    def set_task(self, **fields):
        state = self.state_file()
        state["tasks"]["3"].update(fields)
        write_state(self.feature, state, home=self.t)

    def lines(self, name):
        path = self.t / name
        return path.read_text().splitlines() if path.exists() else []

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

    # -- final
    def final_setup(self, *extra, plan=PLAN, test_text=TEST_FILE):
        self.plan_file.write_text(plan)
        self.make_worktree()
        self.write_sources(test_text)
        self.commit_sources(*extra)
        (self.task / "result.md").write_text(f"## ACs\n| AC-1 | {TEST_ONE} |\n| AC-2 | {TEST_TWO} |\n")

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

    # -- review findings
    def commit_subject(self):
        return git(self.wt, "log", "-1", "--format=%s").stdout.strip()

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

    def ci_case(self, module, *polls, head=HEAD, events=(), record=None, attempt=1, rerun=None, log="NEWLOG boom\n",
                ci="true", view=None):
        """ci() of a Step with a task folder, a feature folder with `events`, an optional rerun `record`, a fake
        git giving `head` and a fake gh giving each poll's checks in turn, the last one for ever. `rerun` fakes
        flowy_github.run_gh. `view` is what `gh pr view --json mergeable,headRefOid,baseRefName` gives: None is a
        MERGEABLE PR at `head`, a dict overrides those fields, "fail" is a failing call."""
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
        step.conclude = False
        views = []

        def gh(*args):
            if args[:2] == ("pr", "view"):
                views.append(args)
                if view == "fail":
                    return types.SimpleNamespace(stdout="", stderr="gh: boom", returncode=1)
                fields = {"mergeable": "MERGEABLE", "headRefOid": head, "baseRefName": "main", **(view or {})}
                return types.SimpleNamespace(stdout=json.dumps(fields), stderr="", returncode=0)
            if args[:2] == ("run", "view"):
                return types.SimpleNamespace(stdout=log, stderr="", returncode=0)
            if len(seen) >= 200:  # a wait that never ends fails here instead of hanging
                raise AssertionError("ci() polled 200 times without a result")
            checks = polls[min(len(seen), len(polls) - 1)]
            seen.append(args)
            return types.SimpleNamespace(stdout=json.dumps(checks), stderr="", returncode=0)

        step.gh = gh
        calls = []

        def run_gh(args, **kw):
            calls.append(list(args))
            return (rerun or (lambda: types.SimpleNamespace(returncode=0, stdout="", stderr="")))()

        setting = {"side_effect" if isinstance(ci, Exception) else "return_value": ci}  # `flowy ws tick.ci`
        with (mock.patch.object(flowy_github, "run_gh", run_gh),
              mock.patch.object(flowy_schedule_inputs, "_setting", **setting)):
            result = step.ci()
        record_path = task_dir / ".run" / "ci.json"
        stored = json.loads(record_path.read_text()) if record_path.exists() else None
        return types.SimpleNamespace(result=result, polls=len(seen), reruns=calls, record=stored, views=len(views))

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
