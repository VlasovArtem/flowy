"""Tests for `flowy-tick-step`: script actions that write result files (event-driven coordinator, task 1)."""
import hashlib
import json
import os
import re
import signal
import subprocess
import sys
import time
import unittest

from tests.helpers import BIN, ROOT
from tests.test_flowy_task_worktree import BRANCH, HAS_YQ, Fixture, git, write_exec

sys.path.insert(0, str(BIN))
import flowy_events  # noqa: E402
import flowy_flow  # noqa: E402

AGENT_KINDS = {"tests", "implement", "fix", "review", "verify", "decider"}
STRIPPED = ("FLOWY_RESULT", "FLOWY_AGENT_SESSION", "AGTERM_SESSION_ID")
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
T = pathlib.Path({t!r})
key = {prefix!r} + sys.argv[1]
with open(T / "calls.log", "a") as f:
    f.write(json.dumps({{"key": key, "argv": sys.argv[1:], "cwd": os.getcwd()}}) + "\\n")
out, code, err = json.loads((T / "fake.json").read_text()).get(key, ["", 2, "unscripted call " + key])
if out:
    print(out)
if err:
    print(err, file=sys.stderr)
sys.exit(code)
"""

FAKE_GH = """#!/usr/bin/env python3
import json, pathlib, sys
T = pathlib.Path({t!r})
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
else:
    sys.exit("unsupported")
"""


def check_entry(name, bucket):
    return {"name": name, "bucket": bucket, "state": {"pass": "SUCCESS", "fail": "FAILURE"}.get(bucket, "PENDING"),
            "link": "https://github.com/o/r/actions/runs/123/job/456"}


@unittest.skipUnless(HAS_YQ, "yq is required")
class StepTest(Fixture, unittest.TestCase):
    def setUp(self):
        self.make_fixture()
        self.elsewhere = self.t / "elsewhere"
        self.elsewhere.mkdir()
        self.result_file = self.t / "result.json"
        for name in STRIPPED:
            self.env.pop(name, None)
        fakebin = self.t / "fakebin"
        write_exec(fakebin / "gh", FAKE_GH.format(t=str(self.t)))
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
            write_exec(self.fh / "bin" / name, FAKE_SCRIPT.format(t=str(self.t), prefix=prefix))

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
            self.script(red=("RED-UNJUDGED no json command\nlog /p/red.log", 3))
            kind, data = self.result("red")
            self.assertEqual(kind, "red-unjudged")
            self.assertIn("no json command", data["text"])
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

    def test_ship_repeated(self):
        self.make_worktree()
        self.write_sources()
        self.commit_sources()
        for _ in range(2):
            kind, data = self.result("ship")
            self.assertEqual((kind, int(data["pr"])), ("shipped", 7))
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
        self.assertEqual(self.result("final"), ("final-checked", {"ok": True}))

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
                                    "producer": {"role": "reviewer"}, "data": data}) + "\n")
        self.set_task(flow={"attempt": 0, "step": "ship", "open": [], "round": 1, "resolutions": [resolution]})

    def ledger(self):
        return [json.loads(l) for l in self.lines(str(self.feature / "findings.jsonl"))]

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
        self.assert_inert((self.t / "pr-body").read_text())
        self.assertFalse((self.feature / "cost.md").exists())
        self.assertEqual(self.result("final")[0], "final-checked")
        self.assertTrue((self.feature / "cost.md").exists())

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
        launcher = {"FLOWY_AGENT_SESSION": "agent-1", "AGTERM_SESSION_ID": "session-1"}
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
