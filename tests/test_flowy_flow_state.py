"""flowy-state flow-start / decide and the 1.1 path of event (ADR 0033), run as a subprocess."""
import contextlib
import fcntl
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from copy import deepcopy
from unittest import mock

from tests.helpers import BIN, ROOT
from tests.state_inproc import run_state
from tests.test_flowy_events import BRANCH, REPO_NAME, SCRIPT, EventCase, event as old_event
from tests.state_helper import read_state

sys.path.insert(0, str(BIN))
import flowy_actions  # noqa: E402
import flowy_events  # noqa: E402

CONFIG = {"timeout": 30, "max_actions": 50, "checks": ["lint", "unit"], "reviewers": ["a", "b"]}
TO_CHECKS = ("branch-ready", "tests-written", "red-ok", "committed", "implemented", "generated")
GATE_OK = {"result": "GATE-OK"}


def load_state_script():
    """bin/flowy-state as a module, to inject crashes in process."""
    loader = importlib.machinery.SourceFileLoader("flowy_state_script", str(BIN / "flowy-state"))
    spec = importlib.util.spec_from_loader("flowy_state_script", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class FlowStateTest(EventCase):
    """flowy-state flow-start / decide / event run in this process (tests.state_inproc): the decisions, not the CLI.

    The helpers below are borrowed by the subprocess-based action and PR-round modules, which supply their own `cmd`."""

    def _event_build(self):
        pathlib.Path(self.repo).mkdir(parents=True, exist_ok=True)
        self.dir.mkdir()
        self.ok("init", "--title", "Feat")
        self.ok("task", "1", "stage=implementation", f"branch={BRANCH}")
        self.patch_state(repo=self.repo, github_repo=REPO_NAME)
        self.patch_task("1", attempt=1)

    def cmd(self, *args):
        return run_state(self.dir, *args, env=self.env)

    def setUp(self):
        super().setUp()
        self.patch_state(github_repo=REPO_NAME)
        self.patch_state(plan_approval={"need": "approve-plan", "answer": "reviewed x", "ts": "2026-01-01T00:00:00"})

    # helpers

    def task(self, n="1"):
        return self.state()["tasks"][n]

    def flow(self, n="1"):
        return self.task(n)["flow"]

    def open_actions(self, n="1"):
        return self.flow(n)["open"]

    def action(self, kind, n="1", name=None):
        found = [a for a in self.open_actions(n)
                 if a["kind"] == kind and (name is None or a.get("name") == name)]
        self.assertEqual(len(found), 1, self.open_actions(n))
        return found[0]["id"]

    def start(self, n="1"):
        return json.loads("\n".join(self.ok("flow-start", n, "--config", json.dumps(CONFIG))))

    def make(self, type_, action, data=None, n="1", attempt=None, **extra):
        attempt = self.task(n).get("attempt", 0) if attempt is None else attempt
        slot = "answered" if type_ == "answered" else "result"
        e = {"v": "1.1", "id": flowy_events.action_event_id(n, attempt, action, slot), "feature": "feat",
             "task": n, "attempt": attempt, "type": type_, "producer": {"role": "script"},
             "ts": "2026-12-19T10:00:00", "action": action, "data": {} if data is None else data}
        e.update(extra)
        return e

    def decide(self, n="1"):
        """The printed actions, or None when `decide` printed nothing."""
        out = "\n".join(self.ok("decide", n))
        return json.loads(out) if out else None

    def step(self, type_, action, data=None, n="1"):
        e = self.make(type_, action, data, n=n)
        self.accept(e)
        return self.decide(n)

    def to_checks(self, n="1"):
        self.start(n)
        for type_ in TO_CHECKS:
            self.assertEqual(len(self.open_actions(n)), 1)
            self.step(type_, self.open_actions(n)[0]["id"], n=n)
        self.assertEqual([a["kind"] for a in self.open_actions(n)], ["check", "check"])

    def to_gate(self, n="1"):
        self.to_checks(n)
        for name in ("lint", "unit"):
            self.step("checks-passed", self.action("check", n, name), GATE_OK, n=n)

    def to_reviews(self, n="1"):
        self.to_gate(n)
        self.step("checks-passed", self.action("gate", n), GATE_OK, n=n)
        self.step("committed", self.action("commit", n), n=n)
        self.assertEqual([a["kind"] for a in self.open_actions(n)], ["review", "review"])

    def logged(self):
        return [json.loads(line) for line in self.log_lines()]

    def decisions(self, event_id=None):
        return [e for e in self.logged()
                if e.get("type") == "decision" and (event_id is None or e.get("event") == event_id)]

    def action_events(self):
        return [e for e in self.logged() if "action" in e and e.get("type") != "decision"]

    def refuse_both(self, e, field):
        """`event` and `event --check` give the same refusal and write nothing."""
        self.refuse(e, field)
        before = self.snapshot()
        r = self.cmd("event", "--check", json.dumps(e, ensure_ascii=False))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stderr, rf"^flowy-state: event: {field.replace('.', chr(92) + '.')}: ")
        self.assertEqual(self.snapshot(), before)
        return r.stderr

    def duplicate(self, e, first_id):
        before = self.snapshot()
        r = self.send(e)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [f"duplicate {first_id}"])
        self.assertEqual(self.snapshot(), before)

    def in_process(self, module, *args, feature_dir=None):
        out = io.StringIO()
        argv = [SCRIPT, str(feature_dir or self.dir), *args]
        with mock.patch.dict(os.environ, self.env), mock.patch.object(sys, "argv", argv), \
                contextlib.redirect_stdout(out):
            module.main()
        return out.getvalue()

    # AC-1

    def test_flow_start(self):
        actions = self.start()
        self.assertEqual([a["kind"] for a in actions], ["branch"])
        self.assertEqual(actions[0]["status"], "pending")
        task, flow = self.task(), self.flow()
        self.assertEqual((task["attempt"], flow["attempt"]), (2, 2))
        self.assertEqual(task["stage"], "implementation")
        self.assertEqual(flow["config"], CONFIG)
        self.assertEqual((flow["feature"], flow["task"], flow["step"]), ("feat", "1", "branch"))
        self.assertEqual(flow["open"], actions)
        claim = flowy_events.action_event_id("1", 2, "claim-next")
        self.assertRegex(claim, r"^t1-a2-[0-9a-f]{16}$")
        self.assertEqual(actions[0]["id"], f"{claim}.0")
        self.assertEqual(flow["last"]["event"], claim)
        self.assertEqual(len(self.logged()), 1)
        line = self.logged()[0]
        self.assertEqual(
            {k: line[k] for k in ("v", "type", "id", "feature", "task", "attempt", "event", "step", "actions")},
            {"v": "1.1", "type": "decision", "id": f"decision-{claim}", "feature": "feat", "task": "1",
             "attempt": 2, "event": claim, "step": "branch", "actions": [f"{claim}.0"]})
        self.assertTrue(line["ts"])

    def test_flow_start_refusals(self):
        self.patch_task("2", stage="closed")
        self.patch_task("3", attempt=0)
        self.start()
        good = json.dumps(CONFIG)
        no_checks = json.dumps({k: v for k, v in CONFIG.items() if k != "checks"})
        cases = {"unknown task": ("9", good), "closed task": ("2", good), "active flow": ("1", good),
                 "no checks": ("3", no_checks), "not JSON": ("3", "{timeout"), "not an object": ("3", "[]"),
                 "zero timeout": ("3", json.dumps(dict(CONFIG, timeout=0))),
                 "repeated reviewer": ("3", json.dumps(dict(CONFIG, reviewers=["a", "a"])))}
        for name, (n, config) in cases.items():
            with self.subTest(name):
                before = self.snapshot()
                r = self.cmd("flow-start", n, "--config", config)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertRegex(r.stderr, r"^flowy-state: \S")
                self.assertNotIn("Traceback", r.stderr)
                self.assertEqual(r.stdout, "")
                self.assertEqual(self.snapshot(), before)

    # --done task-<n>

    def needs(self):
        return [n["id"] for n in self.state()["needs"]]

    def test_flow_start_continue_done_need(self):
        config = json.dumps(CONFIG)
        with self.subTest("flow-start closes the need with the attempt"):
            self.ok("need", "task-1", "look at it")
            self.ok("need", "other", "stays")
            actions = json.loads("\n".join(self.ok("flow-start", "1", "--config", config, "--done", "task-1")))
            self.assertEqual([a["kind"] for a in actions], ["branch"])
            self.assertEqual(self.task()["attempt"], 2)
            self.assertEqual(self.needs(), ["other"])
        with self.subTest("flow-continue with --done and an undecided event refuses and keeps the need"):
            self.ok("need", "task-1", "look at it")
            self.accept(self.make("branch-ready", self.action("branch")))
            before = self.snapshot()
            r = self.cmd("flow-continue", "1", "--done", "task-1")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertRegex(r.stderr, r"^flowy-state: flow-continue: ")
            self.assertEqual(self.snapshot(), before)
            self.assertIn("task-1", self.needs())
        with self.subTest("flow-continue with --done closes the need with the attempt"):
            self.decide()
            attempt = self.task()["attempt"]
            self.ok("flow-continue", "1", "--done", "task-1")
            self.assertEqual(self.task()["attempt"], attempt + 1)
            self.assertNotIn("task-1", self.needs())
            self.assertIn("other", self.needs())
        with self.subTest("flow-continue without --done leaves the need"):
            self.ok("need", "task-1", "again")
            attempt = self.task()["attempt"]
            self.ok("flow-continue", "1")
            self.assertEqual(self.task()["attempt"], attempt + 1)
            self.assertIn("task-1", self.needs())
        with self.subTest("--done with no such open need succeeds and changes no need"):
            self.ok("done", "task-1")
            needs = self.state()["needs"]
            attempt = self.task()["attempt"]
            self.ok("flow-continue", "1", "--done", "task-1")
            self.assertEqual(self.task()["attempt"], attempt + 1)
            self.assertEqual(self.state()["needs"], needs)
        with self.subTest("flow-start with --done and no such need"):
            self.patch_task("2", attempt=0)
            needs = self.state()["needs"]
            self.ok("flow-start", "2", "--config", config, "--done", "task-2")
            self.assertEqual(self.task("2")["attempt"], 1)
            self.assertEqual(self.state()["needs"], needs)

    def test_done_need_other_id_refused(self):
        config = json.dumps(CONFIG)
        self.ok("need", "task-1", "x")
        self.ok("need", "other", "y")
        self.ok("need", "task-9", "z")
        self.start()
        cases = {"other id": ("--done", "other"), "other task": ("--done", "task-9"), "no id": ("--done",),
                 "task-1x": ("--done", "task-1x")}
        for cmd, base in (("flow-start", ("flow-start", "1", "--config", config)), ("flow-continue", ("flow-continue", "1"))):
            for name, extra in cases.items():
                with self.subTest(cmd=cmd, case=name):
                    before = self.snapshot()
                    r = self.cmd(*base, *extra)
                    self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                    self.assertIn("--done task-", r.stderr)
                    self.assertNotIn("Traceback", r.stderr)
                    self.assertEqual(self.snapshot(), before)

    def test_usage_lists_done(self):
        r = self.cmd()
        text = r.stdout + r.stderr
        self.assertIn("flow-start <n> --config <json> [--done task-<n>]", text)
        self.assertIn("flow-continue <n> [--done task-<n>]", text)

    # AC-2

    def test_event_admission(self):
        self.start()
        action = self.action("branch")
        first = self.make("branch-ready", action)
        self.accept(first)
        self.duplicate(first, first["id"])
        self.duplicate(self.make("blocked", action, {"text": "x"}, id="other-id"), first["id"])
        self.patch_task("2", attempt=0)
        self.start("2")
        fresh = self.make("branch-ready", self.action("branch", "2"), n="2")
        before = self.snapshot()
        r = self.cmd("event", "--check", json.dumps(fresh))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), ["valid"])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual([e["id"] for e in self.action_events()], [first["id"]])
        self.decide()
        self.duplicate(first, first["id"])  # a retry that comes after the decision

    def test_event_refusals(self):
        self.start()
        a = self.action("branch")
        secret = "ghp_" + "a" * 36
        cases = {
            "wrong attempt": (self.make("branch-ready", a, attempt=1), "attempt"),
            "not open": (self.make("branch-ready", "nope"), "action"),
            "wrong type for kind": (self.make("fixed", a, {"unresolved": []}), "type"),
            "claim-next": (self.make("claim-next", "claim-next"), "type"),
            "missing data field": (self.make("blocked", a), "data.text"),
            "wrong id": (self.make("branch-ready", a, id="e-1"), "id"),
            "newline": (self.make("blocked", a, {"text": "a\nb"}), "data.text"),
            "long text": (self.make("blocked", a, {"text": "a" * 2001}), "data.text"),
            "too large": (self.make("blocked", a, {"text": "x", "more": ["a" * 1900] * 10}), "event"),
            "credential": (self.make("blocked", a, {"text": secret}), "data.text"),
            "not waiting": (self.make("answered", a, {"answer": "yes"}), "action"),
            "other repo": (self.make("shipped", a, {"pr": "https://github.com/other/repo/pull/3"}), "data.pr"),
            "unknown task": (self.make("branch-ready", a, n="1", task="9"), "task"),
        }
        for name, (e, field) in cases.items():
            with self.subTest(name):
                err = self.refuse_both(e, field)
                self.assertNotIn(secret, err)
                if name == "not open":
                    self.assertIn("action: not open; stop: ", err)
        with self.subTest("closed task"):
            closed = self.make("branch-ready", a)
            self.patch_task("1", stage="closed")
            self.refuse_both(closed, "task")

    def test_schema_interpreter(self):
        schema = json.loads((ROOT / "docs/event-1.1.schema.json").read_text())
        cases = json.loads((ROOT / "tests/fixtures/flow/transitions.json").read_text())
        rules = {r["if"]["properties"]["type"]["const"]: r["then"]["properties"]["data"]
                 for r in schema["allOf"]}
        removed = set()
        for case in cases:
            e = case["event"]
            with self.subTest(case["name"]):
                flowy_events.check_schema(e, schema, schema, "")
            for key in rules.get(e["type"], {}).get("required", []):
                with self.subTest(case["name"], removed=key):
                    bad = deepcopy(e)
                    del bad["data"][key]
                    with self.assertRaises(flowy_events.EventError) as caught:
                        flowy_events.check_schema(bad, schema, schema, "")
                    self.assertEqual(caught.exception.field, f"data.{key}")
                    removed.add(e["type"])
        self.assertLessEqual({"blocked", "fixed", "decided", "review-done", "shipped"}, removed)
        sample = cases[0]["event"]
        secret = "not-to-be-repeated"
        for bad in (dict(sample, attempt=True), dict(sample, v="1.0"), dict(sample, type=secret),
                    dict(sample, action="")):
            with self.subTest(bad=bad), self.assertRaises(flowy_events.EventError) as caught:
                flowy_events.check_schema(bad, schema, schema, "")
            self.assertNotIn(secret, str(caught.exception))
        unknown = {"type": "object", "maxProperties": 1}
        with self.assertRaises(ValueError):
            flowy_events.check_schema({}, unknown, unknown, "")

    def test_red_invalid_missing_schema(self):
        schema = json.loads((ROOT / "docs/event-1.1.schema.json").read_text())
        sample = {"v": "1.1", "id": "e", "feature": "f", "task": "1", "attempt": 1, "type": "red-invalid",
                  "producer": {}, "ts": "now", "action": "a", "data": {"reason": "r"}}
        for name, data in (("no missing", {}), ("a list of names", {"missing": ["a"]})):
            with self.subTest(name):
                flowy_events.check_schema(dict(sample, data={"reason": "r", **data}), schema, schema, "")
        for name, missing in (("a text", "a"), ("a number in the list", [1])):
            with self.subTest(name):
                with self.assertRaises(flowy_events.EventError) as caught:
                    flowy_events.check_schema(dict(sample, data={"reason": "r", "missing": missing}),
                                              schema, schema, "")
                self.assertEqual(caught.exception.field, "data.missing")
        for name, data in (("no passing", {}), ("a list of names", {"passing": ["a"]}),
                           ("both lists", {"passing": ["a"], "missing": ["b"]})):
            with self.subTest(name):
                flowy_events.check_schema(dict(sample, data={"reason": "r", **data}), schema, schema, "")
        for name, passing in (("a text", "a"), ("a number in the list", [1])):
            with self.subTest("passing " + name):
                with self.assertRaises(flowy_events.EventError) as caught:
                    flowy_events.check_schema(dict(sample, data={"reason": "r", "passing": passing}),
                                              schema, schema, "")
                self.assertEqual(caught.exception.field, "data.passing")

    def test_question_and_answer(self):
        self.start()
        self.step("branch-ready", self.action("branch"))
        tests = self.action("tests")
        self.step("question", tests, {"k": 1, "text": "which?"})
        self.assertEqual(self.flow()["step"], "decider")
        decider = self.action("decider")
        self.refuse(self.make("answered", tests, {"answer": "early"}), "action")  # still with the decider
        self.assertEqual(self.step("decided", decider, {"decision": "ask"}), [])
        self.assertEqual(self.flow()["step"], "waiting")
        self.refuse(self.make("answered", decider, {"answer": "yes"}), "action")
        answer = self.make("answered", tests, {"answer": "yes"})
        self.assertNotEqual(answer["id"], flowy_events.action_event_id("1", 2, tests))
        self.accept(answer)
        actions = self.decide()
        self.assertEqual([(a["kind"], a.get("answer")) for a in actions], [("tests", "yes")])
        self.assertNotEqual(actions[0]["id"], tests)
        self.assertEqual(self.flow()["step"], "tests")
        self.duplicate(dict(answer, id="second-answer"), answer["id"])

    # AC-3

    def two_checks_logged(self):
        """Both checks reported, unit first; returns the two events."""
        self.to_checks()
        events = [self.make("checks-passed", self.action("check", name=name), GATE_OK)
                  for name in ("unit", "lint")]
        for e in events:
            self.accept(e)
        return events

    def test_decide_in_log_order(self):
        unit, lint = self.two_checks_logged()
        self.assertEqual(self.decide(), [])
        self.assertIn(unit["id"], self.task()["handled"])
        self.assertNotIn(lint["id"], self.task()["handled"])
        self.assertEqual([a["kind"] for a in self.decide()], ["gate"])
        self.assertIn(lint["id"], self.task()["handled"])
        before = self.snapshot()
        self.assertIsNone(self.decide())
        self.assertEqual(self.snapshot(), before)

    def test_crash_around_write(self):
        self.start()
        e = self.make("branch-ready", self.action("branch"))
        self.accept(e)
        other = tempfile.TemporaryDirectory()
        self.addCleanup(other.cleanup)
        twin = pathlib.Path(other.name) / "feat"
        shutil.copytree(self.dir, twin)
        module = load_state_script()
        replace = pathlib.Path.replace

        def crash(path, target):
            if path.name == "state.json.tmp":
                raise OSError("crash before the rename")
            return replace(path, target)

        before = self.snapshot()
        with mock.patch.object(pathlib.Path, "replace", crash), self.assertRaises(OSError):
            self.in_process(module, "decide", "1")
        self.assertEqual(self.snapshot(), before)
        self.assertNotIn(e["id"], self.task().get("handled", []))

        self.in_process(module, "decide", "1", feature_dir=twin)
        self.decide()
        undisturbed = read_state(twin)["tasks"]["1"]
        self.assertEqual(self.flow(), undisturbed["flow"])
        self.assertEqual(self.flow()["step"], "tests")
        done = (self.task()["handled"], self.flow())
        self.assertIsNone(self.decide())
        self.assertEqual((self.task()["handled"], self.flow()), done)
        self.assertEqual(len(self.decisions(e["id"])), 1)

    def test_concurrent_decide(self):
        events = self.two_checks_logged()
        procs = [subprocess.Popen([SCRIPT, str(self.dir), "decide", "1"], cwd=self.repo, env=self.env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in events]
        results = [(p.communicate(timeout=60), p.returncode) for p in procs]
        for (_, err), code in results:
            self.assertEqual(code, 0, err)
        printed = sorted((json.loads(out) for (out, _), _ in results), key=len)
        self.assertEqual([[a["kind"] for a in actions] for actions in printed], [[], ["gate"]])
        for e in events:
            self.assertEqual(self.task()["handled"].count(e["id"]), 1)
            self.assertEqual(len(self.decisions(e["id"])), 1)

    def test_corrupt_flow(self):
        self.start()
        e = self.make("branch-ready", self.action("branch"))
        self.accept(e)
        good = self.flow()
        self.patch_task("1", flow=dict(good, open="branch"))
        before = self.snapshot()
        r = self.cmd("decide", "1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(self.snapshot(), before)

        self.patch_task("1", flow=good)
        log = self.dir / "events.jsonl"
        lines = self.log_lines()
        log.write_text("\n".join(lines[:-1] + ["{broken", lines[-1]]) + "\n")
        r = self.cmd("decide", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("skipped", r.stderr)
        self.assertIn(e["id"], self.task()["handled"])
        self.assertEqual(self.flow()["step"], "tests")

    # AC-4

    def crash_on_decision_line(self, module):
        append = flowy_events.append

        def crash(fdir, row):
            if row.get("type") == "decision":
                raise RuntimeError("crash after the write")
            return append(fdir, row)

        with mock.patch.object(flowy_events, "append", crash), contextlib.suppress(RuntimeError):
            self.in_process(module, "decide", "1")

    def test_decision_line_repaired(self):
        module = load_state_script()
        self.start()
        first = self.make("branch-ready", self.action("branch"))
        self.accept(first)
        self.crash_on_decision_line(module)
        self.assertIn(first["id"], self.task()["handled"])
        self.assertEqual(self.decisions(first["id"]), [])
        for _ in range(2):
            self.assertIsNone(self.decide())
            lines = self.decisions(first["id"])
            self.assertEqual([line["id"] for line in lines], [f"decision-{first['id']}"])
            self.assertEqual(lines[0]["step"], "tests")
            self.assertEqual(lines[0]["actions"], [self.action("tests")])

        second = self.make("tests-written", self.action("tests"))
        self.accept(second)
        self.crash_on_decision_line(module)
        self.assertEqual(self.decisions(second["id"]), [])
        self.ok("attempt", "1")
        self.start()
        self.assertEqual(len(self.decisions(second["id"])), 1)
        self.assertEqual(self.decisions(second["id"])[0]["attempt"], 2)
        self.assertEqual(self.flow()["attempt"], 4)

    def test_event_done_refused(self):
        self.start()
        e = self.make("branch-ready", self.action("branch"))
        self.accept(e)
        for event_id in (e["id"], self.decisions()[0]["id"]):
            with self.subTest(event_id):
                before = self.snapshot()
                r = self.cmd("event-done", event_id)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertEqual(self.snapshot(), before)
                self.assertNotIn(event_id, self.task().get("handled", []))

    # AC-4, AC-5, AC-6, AC-8, AC-9: `event --done <need-id>`

    USAGE = "event [--check] '<json>' | event --done <need-id> '<json>'"

    def test_event_with_done(self):
        self.start()
        self.ok("need", "tq-1-1", "q", "--task", "1")
        self.ok("need", "tq-1-2", "other", "--task", "1")
        e = self.make("branch-ready", self.action("branch"))
        r = self.cmd("event", "--done", "tq-1-1", json.dumps(e))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [f"ok {e['id']}"])
        self.assertEqual([x["id"] for x in self.logged() if x["id"] == e["id"]], [e["id"]])
        self.assertEqual([n["id"] for n in self.state()["needs"]], ["tq-1-2"])

    def test_event_with_done_refusals(self):
        self.start()
        self.ok("need", "tq-1-1", "q", "--task", "1")
        e = self.make("branch-ready", self.action("branch"))
        raw = json.dumps(e)
        with self.subTest("unknown need"):
            before = self.snapshot()
            r = self.cmd("event", "--done", "tq-1-9", raw)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("no need tq-1-9", r.stderr)
            self.assertEqual(self.snapshot(), before)
        bad_attempt = self.make("branch-ready", self.action("branch"), attempt=7)
        bad_envelope = dict(e)
        del bad_envelope["producer"]
        for name, bad in (("wrong attempt", bad_attempt), ("invalid envelope", bad_envelope)):
            with self.subTest(name):
                before = self.snapshot()
                plain = self.cmd("event", json.dumps(bad))
                self.assertEqual(plain.returncode, 1, plain.stdout + plain.stderr)
                r = self.cmd("event", "--done", "tq-1-1", json.dumps(bad))
                self.assertEqual((r.returncode, r.stdout, r.stderr), (plain.returncode, plain.stdout, plain.stderr))
                self.assertEqual(self.snapshot(), before)
                self.assertIn("tq-1-1", [n["id"] for n in self.state()["needs"]])
        for args in (["--done"], ["--done", "tq-1-1"], ["--done", "tq-1-1", "--check", raw],
                     ["--done", "tq-1-1", "--check"], ["--done", "--check", raw],
                     ["--check", "--done", "tq-1-1", raw], ["--done", "bad id!", raw]):
            with self.subTest(args=args):
                before = self.snapshot()
                r = self.cmd("event", *args)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn(self.USAGE, r.stderr)
                self.assertEqual(self.snapshot(), before)

    # AC-5

    def kept(self, n="1"):
        flow = self.flow(n)
        return {k: flow.get(k) for k in ("step", "open", "count", "reason", "before")}

    def test_late_sibling_events(self):
        self.to_reviews()
        a, b = self.action("review", name="a"), self.action("review", name="b")
        blocked = self.make("blocked", a, {"cause": "scope", "text": "outside the plan"})
        late = self.make("review-done", b, {"findings": []})
        self.accept(blocked)
        self.accept(late)
        self.assertEqual(self.decide(), [])
        self.assertEqual((self.flow()["step"], self.open_actions()), ("blocked", []))
        self.assertEqual([x["id"] for x in self.flow()["before"]["open"]], [a, b])
        kept = self.kept()
        self.assertEqual(self.decide(), [])
        self.assertIn(late["id"], self.task()["handled"])
        self.assertEqual(self.kept(), kept)
        self.assertTrue(self.decisions(late["id"])[0]["refused"])
        self.assertNotIn("refused", self.decisions(blocked["id"])[0])

        with self.subTest("sent after the decision"):
            self.patch_task("2", attempt=0)
            self.to_reviews("2")
            a, b = self.action("review", "2", "a"), self.action("review", "2", "b")
            self.step("blocked", a, {"cause": "scope", "text": "x"}, n="2")
            self.refuse(self.make("review-done", b, {"findings": []}, n="2"), "action")

        with self.subTest("earlier attempt"):
            self.patch_task("3", attempt=0)
            self.start("3")
            old = self.make("branch-ready", self.action("branch", "3"), n="3")
            self.accept(old)
            self.ok("attempt", "3")
            self.start("3")
            kept = self.kept("3")
            self.assertEqual(self.decide("3"), [])
            self.assertIn(old["id"], self.task("3")["handled"])
            self.assertEqual(self.kept("3"), kept)
            self.assertTrue(self.decisions(old["id"])[0]["refused"])

    # AC-6

    def test_reducer_error_blocks(self):
        with self.subTest("generators outside failed"):
            self.to_gate()
            e = self.make("checks-failed", self.action("gate"),
                          {"failed": ["lint"], "generators": ["codegen"]})
            self.accept(e)
            self.assertEqual(self.decide(), [])
            self.assertEqual((self.flow()["step"], self.open_actions()), ("blocked", []))
            self.assertTrue(self.flow()["reason"])
            self.assertIn(e["id"], self.task()["handled"])

        with self.subTest("unknown unresolved id"):
            self.patch_task("2", attempt=0)
            self.to_reviews("2")
            a, b = self.action("review", "2", "a"), self.action("review", "2", "b")
            self.step("review-done", a, {"findings": [{"id": "m", "severity": "major"}]}, n="2")
            self.step("review-done", b, {"findings": []}, n="2")
            self.step("verified", self.action("verify", "2"),
                      {"verdicts": [{"id": "m", "verdict": "CONFIRMED", "path": "a:1"}]}, n="2")
            fix = self.action("fix", "2")
            e = self.make("fixed", fix, {"unresolved": ["zzz"]}, n="2")
            self.accept(e)
            self.assertEqual(self.decide("2"), [])
            flow = self.flow("2")
            self.assertEqual((flow["step"], flow["open"], flow["reason"]), ("blocked", [], "invalid event data"))
            self.assertEqual([x["id"] for x in flow["before"]["open"]], [fix])
            self.assertEqual(self.decisions(e["id"])[0]["reason"], "invalid event data")
            self.assertIn(e["id"], self.task("2")["handled"])
            self.assertIsNone(self.decide("2"))

    def test_agent_exited_is_admitted_and_retried(self):
        self.start()
        action = self.action("branch")
        actions = self.step("agent-exited", action, {"code": 1})
        self.assertEqual([a["kind"] for a in actions], ["branch"])
        self.assertNotEqual(actions[0]["id"], action)

    def test_deep_nesting(self):
        deep = 1
        for _ in range(900):
            deep = [deep]
        self.start()
        e = self.make("branch-ready", self.action("branch"), {"x": deep})
        self.refuse_both(e, "event")
        self.patch_task("2", attempt=0)
        before = self.snapshot()
        r = self.cmd("flow-start", "2", "--config", json.dumps(dict(CONFIG, extra=deep)))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(self.snapshot(), before)

        # a line already in the log blocks the flow instead of failing every decide
        with open(self.dir / "events.jsonl", "a") as log:
            log.write(json.dumps(e) + "\n")
        self.assertEqual(self.decide(), [])
        self.assertEqual((self.flow()["step"], self.flow()["reason"]), ("blocked", "invalid event data"))
        self.assertIn(e["id"], self.task()["handled"])

    def test_corrupt_optional_fields(self):
        self.start()
        e = self.make("agent-exited", self.action("branch"), {"code": 1})
        self.accept(e)
        good = self.flow()
        bad = {"retries": [1], "continuation": "x"}
        bad.update({k: {} for k in ("failures", "findings", "prior", "unresolved", "queued", "resolutions",
                                   "missing_tests")})
        for key, value in bad.items():
            with self.subTest(key):
                self.patch_task("1", flow=dict(good, **{key: value}))
                before = self.snapshot()
                r = self.cmd("decide", "1")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(key, r.stderr)
                self.assertEqual(self.snapshot(), before)

    def test_config_error_names_the_field(self):
        cases = {"checks": {k: v for k, v in CONFIG.items() if k != "checks"},
                 "timeout": dict(CONFIG, timeout=0), "max_actions": dict(CONFIG, max_actions="5"),
                 "reviewers": dict(CONFIG, reviewers=["a", "a"]), "level": dict(CONFIG, level="x")}
        for key, config in cases.items():
            with self.subTest(key):
                r = self.cmd("flow-start", "1", "--config", json.dumps(config))
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(f"config.{key}", r.stderr)

    def test_decision_line_repair_fails(self):
        module = load_state_script()
        self.start()
        self.accept(self.make("branch-ready", self.action("branch")))
        self.crash_on_decision_line(module)
        log = self.dir / "events.jsonl"
        log.chmod(0o444)
        self.addCleanup(log.chmod, 0o644)
        commands = {"decide": ["decide", "1"], "flow-start": ["flow-start", "1", "--config", json.dumps(CONFIG)]}
        for name, args in commands.items():
            with self.subTest(name):
                if name == "flow-start":
                    self.ok("attempt", "1")
                before = self.snapshot()
                r = self.cmd(*args)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertNotIn("Traceback", r.stderr)
                self.assertRegex(r.stderr, rf"^flowy-state: {name}: ")
                self.assertEqual(self.snapshot(), before)

    # AC-17

    def test_old_path_unchanged(self):
        self.patch_task("2", attempt=0)
        self.start("2")
        flow_event = self.make("branch-ready", self.action("branch", "2"), n="2")
        self.accept(flow_event)
        self.accept(old_event("old-1"))
        self.accept(old_event("old-2", v="1.1"))
        self.refuse(old_event("old-3", v="1.1", action="a"), "action")
        before = self.snapshot()
        self.assertEqual(self.ok("event", "--check", json.dumps(old_event("old-4"))), ["valid"])
        self.assertEqual(self.snapshot(), before)
        for args in ((), ("--all",)):
            with self.subTest(args=args):
                self.assertEqual([r["id"] for r in self.rows(*args)], ["old-1", "old-2"])
        self.ok("attempt", "2")
        self.assertEqual([r["id"] for r in self.rows("--all")], ["old-1", "old-2"])
        self.ok("event-done", "old-1")
        self.assertIn("old-1", self.task()["handled"])

    # AC-18

    def test_lock_busy(self):
        self.patch_task("2", attempt=0)
        self.start()
        self.ok("need", "tq-1-1", "q", "--task", "1")
        e = json.dumps(self.make("branch-ready", self.action("branch")))
        commands = (["flow-start", "2", "--config", json.dumps(CONFIG)], ["decide", "1"],
                    ["event", e], ["event", "--check", e], ["event", "--done", "tq-1-1", e])
        env = dict(self.env, FLOWY_STATE_LOCK_TIMEOUT="1")
        before = self.snapshot()
        with open(self.dir / ".state.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            procs = [subprocess.Popen([SCRIPT, str(self.dir), *args], cwd=self.repo, env=env,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                     for args in commands]
            results = [(p.communicate(timeout=60), p.returncode) for p in procs]
        for args, ((out, err), code) in zip(commands, results):
            with self.subTest(args[:2]):
                self.assertEqual(code, 2, out + err)
                self.assertIn("lock busy", err)
        self.assertEqual(self.snapshot(), before)

    # AC-36

    def test_flowy_version_at_every_attempt(self):
        root = pathlib.Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        (root / "VERSION").write_text("9.9.9\n")
        self.env["FLOWY_VERSION_ROOT"] = str(root)
        config = json.dumps(CONFIG)

        def stale(n="1"):
            self.patch_task(n, flowy_version="0.0.0")

        with self.subTest("flow-start"):
            stale()
            self.ok("flow-start", "1", "--config", config)
            self.assertEqual(self.task()["flowy_version"], "9.9.9")
        with self.subTest("flow-continue"):
            self.accept(self.make("branch-ready", self.action("branch")))
            self.decide()
            stale()
            self.ok("flow-continue", "1")
            self.assertEqual(self.task()["flowy_version"], "9.9.9")
        with self.subTest("flow-pr-round"):
            old = "old-final"
            cfg = dict(CONFIG, checks=["lint"], reviewers=["a"])
            flow = {"feature": "feat", "task": "1", "attempt": 3, "step": "done", "open": [], "count": 9, "pr": 7,
                    "reviewed": True, "config": cfg, "last": {"event": old, "step": "done", "actions": []}}
            self.patch_task("1", runner="tick", stage="pr-review", attempt=3, flow=flow, flowy_version="0.0.0")
            line = {"v": "1.1", "type": "decision", "id": f"decision-{old}", "feature": "feat", "task": "1",
                    "attempt": 3, "event": old, "step": "done", "actions": [], "ts": "2026-12-19T10:00:00"}
            with open(self.dir / "events.jsonl", "a") as log:
                log.write(json.dumps(line) + "\n")
            self.ok("flow-pr-round", "1", "--round", "1")
            self.assertEqual(self.task()["flowy_version"], "9.9.9")
        with self.subTest("attempt"):
            self.patch_task("2", runner="model", attempt=0, flowy_version="0.0.0")
            self.ok("attempt", "2")
            self.assertEqual(self.task("2")["flowy_version"], "9.9.9")
        with self.subTest("unreadable VERSION leaves the field"):
            (root / "VERSION").unlink()
            self.ok("attempt", "2")
            self.assertEqual(self.task("2")["attempt"], 2)
            self.assertEqual(self.task("2")["flowy_version"], "9.9.9")

    # pause (ADR 0059)

    def test_pause_refusals(self):
        self.patch_task("1", flow=None)
        with self.subTest("no flow"):
            self.assertRefused(("pause", "1"), "no active flow")
        self.start()
        base = deepcopy(self.task())
        action = self.action("branch")
        folder = flowy_actions.action_dir(self.dir, "1", action)
        stopped = dict(base["flow"], open=[])

        def reset(**fields):
            self.patch_task("1", **{**deepcopy(base), **fields})

        for step_, stage in (("waiting", "implementation"), ("blocked", "blocked"), ("failed", "failed"),
                             ("done", "pr-review")):
            with self.subTest(step_):
                reset(flow=dict(stopped, step=step_), stage=stage)
                self.assertRefused(("pause", "1"), step_)
        with self.subTest("already paused"):
            reset(flow=dict(stopped, step="blocked", paused=True), stage="blocked")
            self.assertRefused(("pause", "1"), "paused")
        for stage in ("merged", "released", "closed"):
            with self.subTest(stage):
                reset(stage=stage)
                self.assertRefused(("pause", "1"), stage)
        reset()
        with self.subTest("unknown task"):
            self.assertRefused(("pause", "9"), "")
        for name in ("accepted.json", "result.json"):
            with self.subTest(name):
                folder.mkdir(parents=True, exist_ok=True)
                (folder / name).write_text("{}")
                self.assertRefused(("pause", "1"), "the step has just ended: try again")
                (folder / name).unlink()
        with self.subTest("an event not yet decided"):
            self.accept(self.make("branch-ready", action))
            self.assertRefused(("pause", "1"), "the step has just ended: try again")

    def assertRefused(self, args, reason):
        before = self.snapshot()
        r = self.cmd(*args)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
        self.assertIn(reason, r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertEqual(self.snapshot(), before)

    def test_a_paused_flow_continues(self):
        self.to_checks()
        self.patch_task("1", pr=7, worktree="/wt/1")
        kept = {k: self.task()[k] for k in ("pr", "branch", "worktree")}
        attempt = self.task()["attempt"]
        r = self.cmd("pause", "1")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "ok"), r.stderr)
        self.assertTrue(self.flow()["paused"])
        self.patch_task("1", stage="implementation")
        r = self.cmd("request", "retry", '{"task": 1}')
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "r1"), r.stderr)
        self.ok("flow-continue", "1")
        task = self.task()
        self.assertEqual(task["attempt"], attempt + 1)
        self.assertEqual(task["flow"]["step"], "check")
        self.assertEqual([a["kind"] for a in task["flow"]["open"]], ["check", "check"])
        self.assertNotIn("paused", task["flow"])
        self.assertNotIn("paused", task["flow"].get("before", {}))
        self.assertEqual({k: task[k] for k in kept}, kept)
        self.ok("pause", "1")
        self.patch_task("1", stage="merged")
        r = self.cmd("request", "retry", '{"task": 1}')
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)


class FlowStateCliTest(EventCase):
    """The script itself, in a child process: the CLI wiring of flow-start, event and decide."""
    task = FlowStateTest.task
    make = FlowStateTest.make

    def setUp(self):
        super().setUp()
        self.patch_state(plan_approval={"need": "approve-plan", "answer": "reviewed x", "ts": "2026-01-01T00:00:00"})

    def test_flow_start_event_and_decide_through_the_script(self):
        r = self.cmd("flow-start", "1", "--config", json.dumps(CONFIG))
        self.assertEqual(r.returncode, 0, r.stderr)
        actions = json.loads(r.stdout)
        self.assertEqual([a["kind"] for a in actions], ["branch"])
        e = self.make("branch-ready", actions[0]["id"])
        r = self.cmd("event", json.dumps(e))
        self.assertEqual((r.returncode, r.stdout.splitlines()), (0, [f"ok {e['id']}"]), r.stderr)
        r = self.cmd("decide", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([a["kind"] for a in json.loads(r.stdout)], ["tests"])


if __name__ == "__main__":
    unittest.main()
