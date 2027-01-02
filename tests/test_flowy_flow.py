"""Portable examples for the offline coordinator contract."""
import json
import sys
import unittest
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import flowy_events
from flowy_events import MAX_TEXT
import flowy_flow
from flowy_flow import decide, resume

CASES = json.loads((ROOT / "tests/fixtures/flow/transitions.json").read_text())


class FlowTest(unittest.TestCase):
    def test_pure_replay(self):
        for case in CASES:
            with self.subTest(case["name"]), ExitStack() as stack:
                inputs = [case[key] for key in ("task", "event", "config")]
                original = deepcopy(inputs)
                for target in ("builtins.open", "io.open", "subprocess.Popen", "time.time",
                               "random.random", "socket.socket"):
                    stack.enter_context(patch(target, side_effect=AssertionError(target)))
                self.assertEqual(decide(*inputs), decide(*deepcopy(original)))
                self.assertEqual(inputs, original)
        for i in range(3):
            for bad in (None, [], {}):
                args = inputs.copy()
                args[i] = bad
                with self.assertRaises(ValueError):
                    decide(*args)

    def test_event_schema(self):
        schema = json.loads((ROOT / "docs/event-1.1.schema.json").read_text())
        old = json.loads((ROOT / "docs/event.schema.json").read_text())
        self.assertEqual(set(schema.get("required", [])), set(old["required"]) | {"action"})
        props = schema["properties"]
        types = set(props["type"]["enum"])
        self.assertEqual(types, {c["event"]["type"] for c in CASES})
        self.assertEqual(props["v"]["const"], "1.1")
        self.assertEqual(props["action"]["minLength"], 1)

        def valid(event):
            return (set(schema["required"]) <= event.keys()
                    and event["v"] == props["v"]["const"]
                    and event["type"] in types and bool(event["action"]))

        for case in CASES:
            self.assertTrue(valid(case["event"]))
        sample = CASES[0]["event"]
        self.assertFalse(valid({k: v for k, v in sample.items() if k != "action"}))
        for bad in (dict(v="1.0"), dict(type="unknown"), dict(action="")):
            self.assertFalse(valid(dict(sample, **bad)))
        rules = {r["if"]["properties"]["type"]["const"]: r["then"]["properties"]["data"]
                 for r in schema["allOf"]}
        for typ, key, kind in (("fixed", "unresolved", "array"),
                               ("checks-passed", "result", "string"),
                               ("checks-failed", "failed", "array"),
                               ("review-done", "findings", "array"),
                               ("verified", "verdicts", "array"),
                               ("decided", "decision", "string"),
                               ("answered", "answer", "string"),
                               ("final-checked", "ok", "boolean")):
            self.assertIn(key, rules[typ]["required"])
            self.assertEqual(rules[typ]["properties"][key]["type"], kind)
        sample = next(c["event"] for c in CASES if c["event"]["type"] == "checks-failed")
        with self.subTest("sig of checks-failed"):
            for data in ({"failed": ["lint"]}, {"failed": ["lint"], "sig": "x.py:N: bad"},
                         {"failed": ["lint"], "sig": "s" * 200}):
                flowy_events.check_schema(dict(sample, data=data), schema, schema, "")
            for sig in (["a"], 5, "", "s" * 201, "a\x01b", "abc\n"):
                with self.assertRaises(flowy_events.EventError, msg=repr(sig)) as caught:
                    flowy_events.check_schema(dict(sample, data={"failed": ["lint"], "sig": sig}),
                                              schema, schema, "")
                self.assertEqual(caught.exception.field, "data.sig")
        with self.subTest("sign-off events"):
            signed, changes, ask = ({"signed-off": {"answer": "accept", "note": "x"}},
                                    {"changes-requested": {"note": "too tall"}},
                                    {"k": 1, "kind": "visual-ok", "text": "sign off"})
            self.assertEqual(rules["signed-off"]["required"], ["answer", "note"])
            self.assertEqual(rules["signed-off"]["properties"]["answer"]["enum"], ["approve", "accept"])
            self.assertIn("note", rules["changes-requested"]["required"])
            self.assertEqual(rules["changes-requested"]["properties"]["note"]["minLength"], 1)
            check = lambda typ, data: flowy_events.check_schema(dict(sample, type=typ, data=data), schema, schema, "")
            for typ, data in (("signed-off", {"answer": "approve", "note": ""}),
                              ("signed-off", {"answer": "accept", "note": "hinting"}),
                              ("changes-requested", {"note": "too tall"}), ("question", ask)):
                check(typ, data)
            for typ, data, field in (("signed-off", {"answer": "maybe", "note": ""}, "data.answer"),
                                     ("signed-off", {"answer": "approve"}, "data.note"),
                                     ("changes-requested", {"note": ""}, "data.note"),
                                     ("question", dict(ask, kind="other"), "data.kind")):
                with self.assertRaises(flowy_events.EventError, msg=typ) as caught:
                    check(typ, data)
                self.assertEqual(caught.exception.field, field)

    def replay(self, group):
        cases = [c for c in CASES if c["group"] == group]
        self.assertTrue(cases)
        for case in cases:
            with self.subTest(case["name"]):
                task, actions = decide(case["task"], case["event"], case["config"])
                self.assertEqual(actions, case["actions"])
                expected = {k: v for k, v in {**case["task"], **case["changes"]}.items()
                            if k not in case.get("absent", ())}
                self.assertEqual(task, expected)
                self.assertEqual(len(task["open"]), len({a["id"] for a in task["open"]}))
                if len(task["open"]) > 1:
                    self.assertLessEqual({a["kind"] for a in task["open"]},
                                         {"check", "review", "decider"})

    def test_transition_cases(self):
        self.replay("transition")

    def test_parallel_and_gate(self):
        self.replay("parallel")

    def test_interrupts_and_blocks(self):
        self.replay("interrupt")

    def test_limits(self):
        self.replay("limits")

    def test_malformed_snapshot(self):
        for name in ("commit", "fix", "review fixed"):
            with self.subTest(name):
                c = deepcopy(next(c for c in CASES if c["name"] == name))
                if name == "commit":
                    c["task"]["reviewed"] = "false"
                elif name == "fix":
                    c["task"]["open"][0]["failures"] = []
                else:
                    c["event"]["data"] = {}
                with self.assertRaises(ValueError):
                    decide(c["task"], c["event"], c["config"])

    def test_heavy_handoff(self):
        c = next(c for c in CASES if c["name"] == "carry unresolved")
        task, actions = decide(c["task"], c["event"], c["config"])
        issue = c["task"]["open"][0]["issues"][0]
        for i, typ in enumerate(["checks-passed"] * 3 + ["committed"] + ["review-done"] * 2):
            event = dict(c["event"], type=typ, id=f"next{i}", action=task["open"][0]["id"],
                         data={"result": "GATE-OK", "findings": []})
            task, actions = decide(task, event, c["config"])
            if typ == "committed":
                self.assertEqual([a.get("prior") for a in actions], [[issue], [issue]])
        self.assertEqual(actions[0]["kind"], "verify")
        self.assertEqual(actions[0]["findings"], [issue])

    def test_minors_ride_along(self):
        major, minor = {"id": "m", "severity": "major"}, {"id": "n", "severity": "minor"}
        case = next(c for c in CASES if c["name"] == "verify batch")

        def step(task, typ, data, event_id):
            event = dict(case["event"], type=typ, id=event_id, action=task["open"][0]["id"], data=data)
            return decide(task, event, case["config"])

        start = dict(case["task"], findings=[minor], round=1)
        task, [ship] = step(start, "review-done", {"findings": []}, "alone")
        self.assertEqual((ship["kind"], task["reviewed"]), ("ship", True))

        task, [verify] = step(start, "review-done", {"findings": [major]}, "r")
        self.assertEqual((verify["kind"], verify["findings"], verify["minors"]), ("verify", [major], [minor]))
        refuted = {"verdicts": [{"id": "m", "verdict": "REFUTED", "path": "a:1"}]}
        self.assertEqual(step(task, "verified", refuted, "v")[1][0]["kind"], "ship")
        task, [fix] = step(task, "verified", {"verdicts": [{"id": "m", "verdict": "CONFIRMED", "path": "a:1"}]}, "v")
        self.assertEqual(([i["id"] for i in fix["issues"]], fix["minors"]), (["m"], [minor]))

        for name, data in (("left out", {"unresolved": []}),
                           ("reported open", {"unresolved": ["n"]}),
                           ("fixed", {"unresolved": [], "minors_fixed": ["n"]})):
            with self.subTest(name):
                after, actions = step(task, "fixed", data, "x")
                self.assertEqual({a["kind"] for a in actions}, {"check"}, after.get("reason"))
        after, _ = step(task, "fixed", {"unresolved": ["m", "n"]}, "x")
        self.assertEqual((after["step"], after["reason"]), ("blocked", "review limit"))

    def stopped(self):
        """A blocked flow and the flow as it was before the decision that blocked it."""
        config = {"timeout": 9, "max_actions": 4, "checks": ["lint"], "reviewers": ["a"], "max_fixes": 5}
        lint = {"kind": "check", "name": "lint", "id": "old.0", "status": "started", "timeout": 1}
        ask = {"kind": "decider", "question": "blocked", "text": "x", "id": "old.1", "status": "pending",
               "timeout": 1}
        before = {"feature": "f", "task": "1", "attempt": 2, "step": "decider", "open": [lint, ask], "count": 7,
                  "fixes": 2, "validation": 2, "round": 1, "retries": {"check": 1}, "reviewed": True, "pr": "p",
                  "findings": [{"id": "F1", "severity": "major"}], "failures": ["lint"], "unresolved": [],
                  "continuation": {"kind": "check", "name": "unit", "id": "keep.0"}, "question": "blocked",
                  "queued": [{"action": {"kind": "check", "id": "keep.1"}, "question": "question", "text": "q"}]}
        flow = dict(before, step="blocked", open=[], reason="developer required", count=9)
        return flow, before, config

    def test_resume(self):
        flow, before, config = self.stopped()
        for step in ("blocked", "failed"):
            with self.subTest(step):
                args = (dict(flow, step=step), before)
                original = deepcopy(args)
                task, actions = resume(*args, 3, "ev", config)
                self.assertEqual(args, original)
                opened = [dict(a, id=f"ev.{i}", status="pending") for i, a in enumerate(before["open"])]
                self.assertEqual(actions, opened)
                kept = {k: v for k, v in before.items() if k != "validation"}
                self.assertEqual(task, dict(kept, attempt=3, open=opened, count=2, fixes=0, round=0, retries={}))
                self.assertNotIn("validation", task)
                self.assertNotIn("max_fixes", task)
                self.assertEqual(config["max_fixes"], 5)
        with self.subTest("a flow that was not stopped continues from itself"):
            waiting = dict(before, step="waiting", open=[])
            task, actions = resume(waiting, None, 3, "ev", config)
            self.assertEqual(actions, [])
            kept = {k: v for k, v in waiting.items() if k != "validation"}
            self.assertEqual(task, dict(kept, attempt=3, count=0, fixes=0, round=0, retries={}))
        with self.subTest("an old `before` is ignored when nothing stopped the flow"):
            task, _ = resume(dict(before, step="implement"), dict(before, step="red"), 3, "ev", config)
            self.assertEqual(task["step"], "implement")

    CONFIG = {"timeout": 9, "max_actions": 50, "checks": ["lint"], "reviewers": ["a"]}

    def feed(self, task, typ, data, event_id):
        """One event for the first open action of the flow."""
        event = {"v": "1.1", "id": event_id, "feature": "f", "task": "1", "attempt": task["attempt"], "type": typ,
                 "producer": {}, "ts": "now", "action": task["open"][0]["id"], "data": data}
        return decide(task, event, self.CONFIG)

    def red_twice(self, first, second, between=()):
        """red (first) -> tests -> red (`between`, then second); returns (flow before, flow, actions)."""
        task = {"feature": "f", "task": "1", "attempt": 1, "step": "red", "count": 1,
                "open": [{"id": "a", "kind": "red", "status": "pending", "timeout": 9}]}
        events = [("red-invalid", first), ("tests-written", {}), *between, ("red-invalid", second)]
        for i, (typ, data) in enumerate(events):
            before = task
            task, actions = self.feed(task, typ, data, f"e{i}")
        return before, task, actions

    def test_budget_cap_stops_without_retry(self):
        def tests_task():
            return {"feature": "f", "task": "1", "attempt": 1, "step": "tests", "count": 1,
                    "open": [{"id": "a", "kind": "tests", "status": "pending", "timeout": 9}]}

        task, actions = self.feed(tests_task(), "agent-exited", {"code": 1, "budget_cap": True}, "e0")
        self.assertEqual(task["step"], "failed", task)
        self.assertEqual(task["reason"], "budget cap reached")
        self.assertEqual((task["open"], actions), ([], []))
        self.assertNotIn("retries", task)
        with self.subTest("without budget_cap the action is retried once"):
            task, actions = self.feed(tests_task(), "agent-exited", {"code": 1}, "e1")
            self.assertEqual(task["step"], "tests", task)
            self.assertEqual([a["kind"] for a in actions], ["tests"])
        with self.subTest("budget_cap false is an ordinary exit"):
            task, actions = self.feed(tests_task(), "agent-exited", {"code": 1, "budget_cap": False}, "e2")
            self.assertEqual([a["kind"] for a in actions], ["tests"])

    @staticmethod
    def invalid(*names, reason="missing tests"):
        return dict({"reason": reason}, **({"missing": list(names)} if names else {}))

    def assert_stopped(self, task, actions, named):
        self.assertEqual((task["step"], task["open"], actions), ("blocked", [], []), task)
        for expected in (*named, "Tests first"):
            self.assertIn(expected, task["reason"])

    def flow(self, step="implement", kind="implement", **extra):
        return {"feature": "f", "task": "1", "attempt": 1, "step": step, "count": 1,
                "open": [{"id": "a", "kind": kind, "status": "pending", "timeout": 9}], **extra}

    def test_scope_question_waits(self):
        start = self.flow()
        task, actions = self.feed(start, "question", {"k": 1, "kind": "scope", "text": "is x in scope?"}, "e1")
        self.assertEqual((task["step"], actions), ("waiting", []), task)
        self.assertEqual(task["continuation"]["id"], "a")
        for kind in ("test-change", None):
            with self.subTest(kind):
                data = {"k": 1, "text": "help", **({"kind": kind} if kind else {})}
                task, actions = self.feed(self.flow(), "question", data, "e2")
                self.assertEqual([a["kind"] for a in actions], ["decider"])
        with self.subTest("a second scope question while a continuation exists"):
            busy = self.flow(continuation={"id": "old", "kind": "review", "status": "pending", "timeout": 9})
            task, actions = self.feed(busy, "question", {"k": 1, "kind": "scope", "text": "again"}, "e3")
            self.assertEqual((task["step"], actions), ("blocked", []), task)
            self.assertIn("developer required", task["reason"])

    def test_allowed_tests_are_stored(self):
        names = ["t.C.test_b", "t.C.test_a"]
        data = {"k": 1, "kind": "test-change", "text": "help", "tests": names}

        def ask(task=None, **extra):
            return self.feed(task or self.flow("tests", "tests"), "question", {**data, **extra}, "e1")

        def answer(task, text):
            event = {"v": "1.1", "id": "e3", "feature": "f", "task": "1", "attempt": 1, "type": "answered",
                     "producer": {}, "ts": "now", "action": "a", "data": {"answer": text}}
            return decide(task, event, self.CONFIG)

        asked, actions = ask()
        self.assertEqual(actions[0]["tests"], names)
        with self.subTest("the decider allows"):
            task, actions = self.feed(asked, "decided", {"decision": "allow"}, "e2")
            self.assertEqual((task["approved_tests"], actions[0]["kind"]), (sorted(names), "tests"))
            again, _ = ask(task, tests=["t.C.test_c"])
            task, _ = self.feed(again, "decided", {"decision": "allow"}, "e4")
            self.assertEqual(task["approved_tests"], ["t.C.test_a", "t.C.test_b", "t.C.test_c"])
            resumed, _ = resume(task, None, 2, "e5", self.CONFIG)
            self.assertEqual(resumed["approved_tests"], task["approved_tests"])
        with self.subTest("the decider refuses"):
            self.assertNotIn("approved_tests", self.feed(asked, "decided", {"decision": "refuse"}, "e2")[0])
        for text, allowed in (("Allow, go on", True), ("no, do not allow it", False), ("refuse", False)):
            with self.subTest(f"the developer answers {text}"):
                waiting, _ = self.feed(asked, "decided", {"decision": "ask"}, "e2")
                task, _ = answer(waiting, text)
                self.assertEqual(task.get("approved_tests"), sorted(names) if allowed else None)
                self.assertNotIn("asked_tests", task)
        with self.subTest("only a test-change question approves"):
            task, actions = ask(kind="question")
            self.assertNotIn("tests", actions[0])

    def test_red_ok_text_commits_tests(self):
        red = self.flow(step="red", kind="red")
        task, actions = self.feed(red, "red-ok", {"text": "red not run: no json command for the workspace"}, "e1")
        self.assertEqual([a["kind"] for a in actions], ["commit-tests"], task)
        task, actions = self.feed(red, "red-unjudged", {"text": "no json command"}, "e2")
        self.assertEqual([a["kind"] for a in actions], ["decider"], task)

    def test_red_repeat_missing(self):
        with self.subTest("the same set in another order"):
            _, task, actions = self.red_twice(self.invalid("t.one", "t.two"), self.invalid("t.two", "t.one"))
            self.assert_stopped(task, actions, ("t.one", "t.two"))
        with self.subTest("12 names: 10 are named"):
            names = [f"t.test_{i:02d}" for i in range(12)]
            _, task, actions = self.red_twice(self.invalid(*names), self.invalid(*names))
            self.assert_stopped(task, actions, (*names[:10], "and 2 more"))
            for name in names[10:]:
                self.assertNotIn(name, task["reason"])
        hint = ('check "Tests first" rows: names are pkg.Class.test (Python), pkg.TestName (Go) or '
                'crate::mod::test (Rust); an #[ignore] test is not run')
        with self.subTest("the reason: names, the red log, the naming hint"):
            red = "missing a::t log /p/red-unit-1.log missing a::t"
            _, task, actions = self.red_twice(self.invalid("a::t", "b::t", reason=red),
                                              self.invalid("a::t", "b::t", reason=red))
            self.assert_stopped(task, actions, ("a::t", "b::t"))
            self.assertEqual(task["reason"], "red reports the same missing tests again: a::t, b::t; "
                                             "log /p/red-unit-1.log; " + hint)
        with self.subTest("no red run (present precheck): no log segment"):
            pre = self.invalid("a::t", "b::t", reason="missing tests: a::t, b::t")
            _, task, actions = self.red_twice(pre, pre)
            self.assert_stopped(task, actions, ("a::t", "b::t"))
            self.assertNotIn("; log ", task["reason"])
            self.assertNotIn("\n", task["reason"])
            self.assertEqual(task["reason"], "red reports the same missing tests again: a::t, b::t; " + hint)
        with self.subTest("the hint names the three forms"):
            _, task, _ = self.red_twice(self.invalid("a::t"), self.invalid("a::t"))
            for form in ("pkg.Class.test", "pkg.TestName", "crate::mod::test"):
                self.assertIn(form, task["reason"])
        with self.subTest("too long: names shrink first, the log path stays whole"):
            names = [f"{i:02d}" + "n" * 148 for i in range(50)]
            log = "/p/" + "d" * 290 + ".log"
            red = f"missing x log {log} missing x"
            _, task, actions = self.red_twice(self.invalid(*names, reason=red), self.invalid(*names, reason=red))
            self.assertEqual((task["step"], actions), ("blocked", []))
            self.assertLessEqual(len(task["reason"]), MAX_TEXT)
            self.assertIn(f"log {log}", task["reason"])
            self.assertIn("Tests first", task["reason"])
            self.assertIn("more", task["reason"])
            self.assertIn(names[0], task["reason"])
            self.assertNotIn(names[49], task["reason"])
            self.assertNotIn("\n", task["reason"])
        same = self.invalid("t.one", "t.two")
        other = [("red-invalid", self.invalid(reason="panic")), ("tests-written", {})]
        unjudged = [("red-unjudged", {"text": "no json"}),
                    ("decided", {"decision": "invalid", "reason": "still wrong"}), ("tests-written", {})]
        cases = {"fewer names": (same, self.invalid("t.one", reason="one left"), ()),
                 "another verdict between": (same, same, other),
                 "an unjudged run decided invalid between": (same, same, unjudged),
                 "no missing, the same reason": (self.invalid(reason="panic"), self.invalid(reason="panic"), ())}
        for name, (first, second, between) in cases.items():
            with self.subTest(name):
                _, task, actions = self.red_twice(first, second, between)
                self.assertEqual(task["step"], "tests", task.get("reason"))
                self.assertEqual([(a["kind"], a["reason"]) for a in actions], [("tests", second["reason"])])

    def test_resume_drops_missing_tests(self):
        same = self.invalid("t.one")
        before, flow, actions = self.red_twice(same, same)
        self.assert_stopped(flow, actions, ("t.one",))
        before = dict(before, red_signature="s1", last_unjudged=["p.B"], unjudged_invalid=["p.B"])
        task, actions = resume(flow, before, 2, "ev", self.CONFIG)
        self.assertNotIn("missing_tests", task)
        for key in ("red_signature", "last_unjudged", "unjudged_invalid"):
            self.assertNotIn(key, task)
        self.assertEqual([a["kind"] for a in task["open"]], ["red"])
        task, actions = self.feed(task, "red-invalid", dict(same, signature="s1"), "e9")
        self.assertEqual(task["step"], "tests", task.get("reason"))
        self.assertEqual([a["kind"] for a in actions], ["tests"])

    def test_resume_drops_fail_sigs(self):
        flow, before, config = self.stopped()
        extra = {"fail_sigs": {"lint": "x.py:N: bad"}, "repeats": ["lint"]}
        task, _ = resume(dict(flow, **extra), dict(before, **extra), 3, "ev", config)
        self.assertNotIn("fail_sigs", task)
        self.assertNotIn("repeats", task)
        task, _ = resume(dict(before, step="waiting", open=[], **extra), None, 3, "ev", config)
        self.assertNotIn("fail_sigs", task)
        extra = {"fail_details": {"lint": "FAIL a: b"}}
        task, _ = resume(dict(flow, **extra), dict(before, **extra), 3, "ev", config)
        self.assertNotIn("fail_details", task)
        task, _ = resume(dict(before, step="waiting", open=[], **extra), None, 3, "ev", config)
        self.assertNotIn("fail_details", task)
        with self.assertRaises(Exception):
            resume(dict(flow, fail_details={"lint": 5}), dict(before, fail_details={"lint": 5}), 3, "ev", config)

    def test_resume_drops_extra_checks(self):
        flow, before, config = self.stopped()
        extra = {"extra_checks": ["integration"]}
        task, _ = resume(dict(flow, **extra), dict(before, **extra), 3, "ev", config)
        self.assertNotIn("extra_checks", task)

    def test_resume_replaces_unconfigured_open_check(self):
        flow, before, config = self.stopped()
        before = dict(before, step="check", open=[{"id": "c0", "kind": "check", "name": "integration",
                                                  "status": "pending", "timeout": 9}])
        task, actions = resume(dict(flow, step="failed"), before, 3, "ev", config)
        self.assertEqual([a["name"] for a in actions], config["checks"])
        self.assertTrue(all(a["timeout"] == config["timeout"] for a in actions))
        self.assertEqual((task["step"], len(task["open"])), ("check", len(config["checks"])))

    def test_resume_fills_missing_timeout(self):
        flow, before, config = self.stopped()
        before = dict(before, step="check", open=[{"id": "c0", "kind": "check", "name": "lint", "status": "pending"}])
        task, actions = resume(dict(flow, step="failed"), before, 3, "ev", config)
        self.assertEqual([a["timeout"] for a in actions], [config["timeout"]])

    SIG = "x.py:N:N: bad"

    def check_task(self, names=("lint",), fixes=0, **extra):
        open_ = [{"id": f"c{i}", "kind": "check", "name": n, "status": "pending", "timeout": 9}
                 for i, n in enumerate(names)]
        return {"feature": "f", "task": "1", "attempt": 1, "step": "check", "open": open_, "count": 3,
                "fixes": fixes, **extra}

    def send(self, task, action_id, typ, data, event_id, **cfg):
        event = {"v": "1.1", "id": event_id, "feature": "f", "task": "1", "attempt": task["attempt"],
                 "type": typ, "producer": {}, "ts": "now", "action": action_id, "data": data}
        config = dict(self.CONFIG, **{"checks": ["lint", "unit"], **cfg})
        return decide(task, event, config)

    def fail_check(self, task, name, sig, event_id, action_id=None, detail=None, **cfg):
        action_id = action_id or next(a["id"] for a in task["open"] if a.get("name") == name)
        data = {"failed": [name]}
        if sig is not None:
            data["sig"] = sig
        if detail is not None:
            data["detail"] = detail
        return self.send(task, action_id, "checks-failed", data, event_id, **cfg)

    def fix_round(self, task, event_id, **cfg):
        """The open fix action answered: the checks run again."""
        fix = next(a for a in task["open"] if a["kind"] == "fix")
        return self.send(task, fix["id"], "fixed", {"unresolved": []}, event_id, **cfg)

    def assert_repeat_stop(self, task, actions, name, sig=SIG):
        self.assertEqual((task["step"], task["open"], actions), ("blocked", [], []), task)
        self.assertEqual(task["reason"], f"{name} fails the same after a fix: {sig}")

    def test_check_repeat_blocks(self):
        task, actions = self.fail_check(self.check_task(), "lint", self.SIG, "e1")
        self.assertEqual([a["kind"] for a in actions], ["fix"])
        self.assertEqual(task["fail_sigs"], {"lint": self.SIG})
        task, actions = self.fix_round(task, "e2")
        self.assertEqual([(a["kind"], a["name"]) for a in actions], [("check", "lint")])
        task, actions = self.fail_check(task, "lint", self.SIG, "e3")
        self.assert_repeat_stop(task, actions, "lint")
        self.assertLessEqual(len(task["reason"]), MAX_TEXT)

    def test_check_signature_rules(self):
        first, _ = self.fail_check(self.check_task(), "lint", self.SIG, "e1")
        again, _ = self.fix_round(first, "e2")
        with self.subTest("a different signature"):
            task, actions = self.fail_check(again, "lint", "other: N", "e3")
            self.assertEqual([a["kind"] for a in actions], ["fix"], task.get("reason"))
            self.assertEqual(task["fail_sigs"], {"lint": "other: N"})
        with self.subTest("no signature: the entry is removed"):
            task, actions = self.fail_check(again, "lint", None, "e3")
            self.assertEqual([a["kind"] for a in actions], ["fix"], task.get("reason"))
            self.assertNotIn("lint", task.get("fail_sigs", {}))
            task, _ = self.fix_round(task, "e4")
            task, actions = self.fail_check(task, "lint", self.SIG, "e5")
            self.assertEqual([a["kind"] for a in actions], ["fix"], task.get("reason"))
        with self.subTest("the stored signature is absent"):
            task, actions = self.fail_check(self.check_task(), "lint", self.SIG, "e3")
            self.assertEqual([a["kind"] for a in actions], ["fix"])
        with self.subTest("a pass between clears the entry"):
            task, actions = self.send(again, again["open"][0]["id"], "checks-passed", {"result": "ok"}, "e3")
            self.assertNotIn("lint", task.get("fail_sigs", {}))
            self.assertEqual([a["kind"] for a in actions], ["gate"])
            task, actions = self.send(task, task["open"][0]["id"], "checks-failed", {"failed": ["lint"]}, "e4")
            self.assertEqual([a["kind"] for a in actions], ["fix"], task.get("reason"))
            task, _ = self.fix_round(task, "e5")
            task, actions = self.fail_check(task, "lint", self.SIG, "e6")
            self.assertEqual([a["kind"] for a in actions], ["fix"], task.get("reason"))
        with self.subTest("a repeat on the last round stops, not the fixes limit"):
            last = dict(again, fixes=3)
            task, actions = self.fail_check(last, "lint", self.SIG, "e3")
            self.assert_repeat_stop(task, actions, "lint")
            first = dict(again, fixes=0)
            task, actions = self.fail_check(first, "lint", self.SIG, "e3")
            self.assert_repeat_stop(task, actions, "lint")
            task, actions = self.fail_check(last, "lint", "other: N", "e4")
            self.assertEqual((task["step"], task["reason"]), ("failed", "validation limit: lint"))
        with self.subTest("a stored flow without signatures behaves as before"):
            old = self.check_task()
            self.assertNotIn("fail_sigs", old)
            task, actions = self.fail_check(old, "lint", None, "e1")
            self.assertEqual([a["kind"] for a in actions], ["fix"])
            task, actions = self.fail_check(self.check_task(fixes=3), "lint", None, "e1")
            self.assertEqual((task["step"], task["reason"]), ("failed", "validation limit: lint"))
        with self.subTest("a gate failure never stops early"):
            gate = {"feature": "f", "task": "1", "attempt": 1, "step": "gate", "count": 3, "fixes": 2,
                    "fail_sigs": {"lint": self.SIG},
                    "open": [{"id": "g0", "kind": "gate", "status": "pending", "timeout": 9}]}
            task, actions = self.send(gate, "g0", "checks-failed", {"failed": ["lint"], "sig": self.SIG}, "e1")
            self.assertEqual([a["kind"] for a in actions], ["fix"], task.get("reason"))
        with self.subTest("parallel checks: only the repeating one stops, after both reported"):
            for order in (("lint", "unit"), ("unit", "lint")):
                for repeat_first in (False, True):
                    with self.subTest(order=order, repeat_first=repeat_first):
                        task = self.check_task(("lint", "unit"))
                        task, _ = self.fail_check(task, order[0], f"{order[0]}: N", "p1")
                        task, actions = self.fail_check(task, order[1], f"{order[1]}: N", "p2")
                        self.assertEqual([a["kind"] for a in actions], ["fix"], task.get("reason"))
                        task, actions = self.fix_round(task, "p3")
                        self.assertEqual(sorted(a["name"] for a in actions), ["lint", "unit"])
                        repeated, changed = order if repeat_first else order[::-1]
                        task, actions = self.fail_check(task, repeated, f"{repeated}: N", "p4")
                        self.assertEqual((task["step"], actions), ("check", []), task.get("reason"))
                        task, actions = self.fail_check(task, changed, "changed: N", "p5")
                        self.assert_repeat_stop(task, actions, repeated, f"{repeated}: N")
        with self.subTest("a repeat survives an early return until the sibling passes"):
            task = self.check_task(("lint", "unit"))
            task, _ = self.fail_check(task, "lint", "lint: N", "q1")
            task, _ = self.fail_check(task, "unit", "unit: N", "q2")
            task, _ = self.fix_round(task, "q3")
            task, actions = self.fail_check(task, "lint", "lint: N", "q4")
            self.assertEqual((task["step"], actions), ("check", []))
            unit = next(a["id"] for a in task["open"] if a.get("name") == "unit")
            task, actions = self.send(task, unit, "checks-passed", {"result": "ok"}, "q5")
            self.assert_repeat_stop(task, actions, "lint", "lint: N")
        with self.subTest("a long signature still fits the reason"):
            long = "s" * 200
            task, _ = self.fail_check(self.check_task(), "lint", long, "e1")
            task, _ = self.fix_round(task, "e2")
            task, actions = self.fail_check(task, "lint", long, "e3")
            self.assert_repeat_stop(task, actions, "lint", long)
            self.assertLessEqual(len(task["reason"]), MAX_TEXT)

    def test_max_fixes_limit(self):
        kinds = lambda actions: [a["kind"] for a in actions]
        with self.subTest("the third fix is emitted, no fourth"):
            task, actions = self.fail_check(self.check_task(fixes=2), "lint", None, "e1")
            self.assertEqual(kinds(actions), ["fix"], task.get("reason"))
            self.assertEqual(task["fixes"], 3)
            task, actions = self.fix_round(task, "e2")
            self.assertEqual([(a["kind"], a["name"]) for a in actions], [("check", "lint")])
            self.assertEqual(task["fixes"], 3)
            task, actions = self.fail_check(task, "lint", None, "e3")
            self.assertEqual((task["step"], task["reason"], task["open"], actions),
                             ("failed", "validation limit: lint", [], []))
            self.assertEqual(task["fixes"], 3)
        with self.subTest("a configured limit of 5 allows five fixes"):
            task = self.check_task(fixes=0)
            for n in range(1, 6):
                task, actions = self.fail_check(task, "lint", None, f"a{n}", max_fixes=5)
                self.assertEqual((kinds(actions), task["fixes"]), (["fix"], n), task.get("reason"))
                task, actions = self.fix_round(task, f"b{n}", max_fixes=5)
            task, actions = self.fail_check(task, "lint", None, "z", max_fixes=5)
            self.assertEqual((task["step"], task["reason"], actions), ("failed", "validation limit: lint", []))
            task, actions = self.fail_check(self.check_task(fixes=1), "lint", None, "y", max_fixes=1)
            self.assertEqual((task["step"], task["reason"], actions), ("failed", "validation limit: lint", []))
        with self.subTest("the detail follows the check name"):
            task, actions = self.fail_check(self.check_task(fixes=3), "lint", None, "d1",
                                            detail="FAIL tests.test_x.T.test_y: AssertionError: 1 != 2")
            self.assertEqual((task["step"], task["reason"], actions),
                             ("failed", "validation limit: lint: FAIL tests.test_x.T.test_y: AssertionError: 1 != 2", []))
        with self.subTest("two failed checks, one with a detail"):
            task = self.check_task(names=("lint", "unit"), fixes=3)
            task, actions = self.fail_check(task, "lint", None, "d2", detail="FAIL a: b")
            self.assertEqual(actions, [])
            task, actions = self.fail_check(task, "unit", None, "d3")
            self.assertEqual((task["step"], task["reason"]), ("failed", "validation limit: lint: FAIL a: b; unit"))
        with self.subTest("two failed checks, both with a detail"):
            task = self.check_task(names=("lint", "unit"), fixes=3)
            task, _ = self.fail_check(task, "lint", None, "d4", detail="one")
            task, _ = self.fail_check(task, "unit", None, "d5", detail="two")
            self.assertEqual(task["reason"], "validation limit: lint: one; unit: two")
        with self.subTest("the reason fits the text limit"):
            task, _ = self.fail_check(self.check_task(fixes=3), "lint", None, "d6", detail="w" * 300)
            self.assertLessEqual(len(task["reason"]), MAX_TEXT)
            self.assertTrue(task["reason"].startswith("validation limit: lint: www"))
        with self.subTest("the detail is stored per check and dropped on a pass"):
            task, _ = self.fail_check(self.check_task(), "lint", None, "d7", detail="FAIL a: b")
            self.assertEqual(task.get("fail_details"), {"lint": "FAIL a: b"})
            task, _ = self.fix_round(task, "d8")
            task, _ = self.send(task, task["open"][0]["id"], "checks-passed", {"result": "ok"}, "d9")
            self.assertNotIn("lint", task.get("fail_details", {}))
        with self.subTest("a later failure without a detail drops the stored one"):
            task, _ = self.fail_check(self.check_task(), "lint", None, "d10", detail="FAIL a: b")
            task, _ = self.fix_round(task, "d11")
            task, _ = self.fail_check(task, "lint", None, "d12")
            self.assertNotIn("lint", task.get("fail_details", {}))
        with self.subTest("a detail that is not text is refused"):
            with self.assertRaises(Exception):
                self.fail_check(self.check_task(), "lint", None, "d13", detail=5)

    def test_max_fixes_recheck_and_gate(self):
        kinds = lambda actions: [a["kind"] for a in actions]
        task, _ = self.fail_check(self.check_task(), "lint", None, "g1")
        self.assertEqual(task["fixes"], 1)
        task, actions = self.fix_round(task, "g2")
        task, actions = self.send(task, task["open"][0]["id"], "checks-passed", {"result": "ok"}, "g3")
        self.assertEqual((kinds(actions), task["fixes"]), (["gate"], 1))
        gate_id = task["open"][0]["id"]
        task, actions = self.send(task, gate_id, "checks-passed", {"result": "GATE-OK"}, "g4")
        self.assertEqual((kinds(actions), task["fixes"]), (["commit"], 1))
        gate = {"feature": "f", "task": "1", "attempt": 1, "step": "gate", "count": 3, "fixes": 1,
                "open": [{"id": "g0", "kind": "gate", "status": "pending", "timeout": 9}]}
        task, actions = self.send(gate, "g0", "checks-failed", {"failed": ["lint"]}, "g5")
        self.assertEqual((kinds(actions), task["fixes"]), (["fix"], 2), task.get("reason"))
        task, actions = self.send(dict(gate, fixes=3), "g0", "checks-failed", {"failed": ["lint"]}, "g6")
        self.assertEqual((task["step"], task["reason"], task["open"], actions),
                         ("failed", "validation limit: lint", [], []))
        self.assertEqual(task["fixes"], 3)
        with self.subTest("gate failure of a check the config lacks is fixed and rechecked"):
            gate = dict(gate, fixes=0)
            task, actions = self.send(gate, "g0", "checks-failed", {"failed": ["integration"]}, "g10")
            self.assertEqual((kinds(actions), task.get("extra_checks")), (["fix"], ["integration"]), task.get("reason"))
            task, actions = self.fix_round(task, "g11")
            self.assertIn("integration", [a.get("name") for a in actions])
        with self.subTest("an extra check that fails as a check action goes to fix"):
            chk = {"feature": "f", "task": "1", "attempt": 1, "step": "check", "count": 3, "fixes": 0,
                   "extra_checks": ["integration"],
                   "open": [{"id": "c0", "kind": "check", "name": "integration", "status": "pending", "timeout": 9}]}
            task, actions = self.send(chk, "c0", "checks-failed", {"failed": ["integration"]}, "g13")
            self.assertEqual(kinds(actions), ["fix"], task.get("reason"))
        with self.subTest("a check action failing a name that is not an extra check still stops"):
            task, actions = self.send(dict(chk, extra_checks=[]), "c0", "checks-failed", {"failed": ["integration"]}, "g14")
            self.assertEqual((task["step"], actions), ("blocked", []))
        with self.subTest("a gate failure of an unknown check still stops"):
            task, actions = self.send(dict(gate, fixes=0), "g0", "checks-failed", {"failed": ["bogus"]}, "g12")
            self.assertEqual((task["step"], actions), ("blocked", []))
        task, _ = self.fail_check(self.check_task(), "lint", "a: N", "g7")
        task, _ = self.fix_round(task, "g8")
        task, actions = self.fail_check(task, "lint", "b: N", "g9")
        self.assertEqual((kinds(actions), task["fixes"]), (["fix"], 2), task.get("reason"))
        with self.subTest("a gate stop names the failed checks, no detail"):
            task, actions = self.send(dict(gate, fixes=3), "g0", "checks-failed", {"failed": ["a", "b"]}, "g20",
                                      checks=["a", "b"])
            self.assertEqual((task["step"], task["reason"], actions), ("failed", "validation limit: a; b", []))
        with self.subTest("a ci stop names ci, no detail"):
            ci = {"feature": "f", "task": "1", "attempt": 1, "step": "ci", "count": 3, "fixes": 3, "reviewed": True,
                  "open": [{"id": "ci0", "kind": "ci", "status": "pending", "timeout": 9}]}
            task, actions = self.send(ci, "ci0", "ci-failed", {"text": "boom"}, "g21")
            self.assertEqual((task["step"], task["reason"], task["open"], actions),
                             ("failed", "validation limit: ci", [], []))
        late = self.check_task(fixes=3, targeted=True)
        late["open"][0]["targeted"] = True
        task, actions = self.fail_check(late, "lint", "b: N", "g10")
        self.assertEqual((task["step"], task["reason"], actions), ("failed", "validation limit: lint", []))

    def test_max_fixes_stored_flow(self):
        kinds = lambda actions: [a["kind"] for a in actions]
        old = self.check_task()
        del old["fixes"]
        old["validation"] = 3
        self.assertNotIn("max_fixes", self.CONFIG)
        task, actions = self.fail_check(old, "lint", None, "s1")
        self.assertEqual((kinds(actions), task["fixes"], task["validation"]), (["fix"], 1, 3), task.get("reason"))
        pending = self.check_task(validation=2)
        del pending["fixes"]
        pending["open"][0]["targeted"] = True
        task, actions = self.send(pending, "c0", "checks-passed", {"result": "ok"}, "s2")
        self.assertEqual(kinds(actions), ["gate"])
        self.assertEqual(task.get("fixes", 0), 0)
        self.assertEqual(task["validation"], 2)

    def test_max_fixes_review_and_ci_fix(self):
        kinds = lambda actions: [a["kind"] for a in actions]
        review = {"feature": "f", "task": "1", "attempt": 1, "step": "fix", "count": 3, "fixes": 3, "round": 1,
                  "open": [{"id": "r0", "kind": "fix", "status": "pending", "timeout": 9,
                            "issues": [{"id": "m", "severity": "major"}]}]}
        task, actions = self.send(review, "r0", "fixed", {"unresolved": []}, "r1")
        self.assertEqual((kinds(actions), task["fixes"]), (["check", "check"], 3), task.get("reason"))
        unit = next(a["id"] for a in task["open"] if a["name"] == "unit")
        task, _ = self.send(task, unit, "checks-passed", {"result": "ok"}, "r2")
        task, actions = self.fail_check(task, "lint", None, "r3")
        self.assertEqual((task["step"], task["reason"], actions), ("failed", "validation limit: lint", []))
        self.assertEqual(task["fixes"], 3)
        ci = {"feature": "f", "task": "1", "attempt": 1, "step": "ci", "count": 3, "fixes": 2, "reviewed": True,
              "open": [{"id": "ci0", "kind": "ci", "status": "pending", "timeout": 9}]}
        task, actions = self.send(ci, "ci0", "ci-failed", {"text": "boom"}, "ci1")
        self.assertEqual(kinds(actions), ["fix"], task.get("reason"))
        self.assertEqual((actions[0]["source"], task["fixes"]), ("ci", 3))
        task, actions = self.send(task, actions[0]["id"], "fixed", {"unresolved": ["x"]}, "ci2")
        self.assertEqual((task["step"], task["reason"], task["fixes"]), ("blocked", "unresolved fix", 3))
        task, actions = self.send(dict(ci, fixes=3), "ci0", "ci-failed", {"text": "boom"}, "ci3")
        self.assertEqual((task["step"], task["reason"], task["open"], actions),
                         ("failed", "validation limit: ci", [], []))
        self.assertEqual(task["fixes"], 3)
        task, actions = self.send(dict(ci, fixes=1), "ci0", "ci-failed", {"text": "boom"}, "ci4", max_fixes=1)
        self.assertEqual((task["step"], task["reason"], actions), ("failed", "validation limit: ci", []))
        # a CI fix that leaves the head unchanged: the rerun passes and the fix count stays
        passed = {"head": "a" * 40, "rerun_runs": ["123"]}
        task, actions = self.send(dict(ci, fixes=1), "ci0", "ci-passed", passed, "ci5")
        self.assertEqual((task["step"], task["fixes"], kinds(actions)), ("final", 1, ["final"]), task.get("reason"))

    # -- a task PR that conflicts with its base (ADR 0080)

    CONFLICT = {"base": "main", "pr": 3}

    def ci_task(self, **extra):
        return {"feature": "f", "task": "1", "attempt": 1, "step": "ci", "count": 3, "fixes": 0, "pr": 3,
                "open": [{"id": "ci0", "kind": "ci", "status": "pending", "timeout": 9}], **extra}

    def merge_task(self, **extra):
        return {"feature": "f", "task": "1", "attempt": 1, "step": "merge-base", "count": 4, "fixes": 1, "pr": 3,
                "reviewed": True, "conflict": dict(self.CONFLICT), "merges": 1,
                "open": [{"id": "m0", "kind": "merge-base", "status": "pending", "timeout": 9}], **extra}

    def test_conflict_clean_merge_validates_before_ship(self):
        kinds = lambda actions: [a["kind"] for a in actions]
        conflict = {"pr": 3, "base": "main", "text": "PR 3 conflicts with main"}
        task, actions = self.send(self.ci_task(), "ci0", "ci-conflict", conflict, "c1", checks=["lint"])
        self.assertEqual((kinds(actions), task["step"]), (["merge-base"], "merge-base"), task.get("reason"))
        self.assertEqual(task["merges"], 1)
        self.assertEqual(task["fixes"], 0)
        task, actions = self.send(task, actions[0]["id"], "base-merged", {"text": "conflict: main merged cleanly"},
                                  "c2", checks=["lint"])
        self.assertEqual(kinds(actions), ["generate"], task.get("reason"))
        seen = []
        for typ, data in (("generated", {}), ("checks-passed", {"result": "ok"}), ("checks-passed", {"result": "GATE-OK"}),
                          ("committed", {}), ("shipped", {"pr": 3})):
            task, actions = self.send(task, actions[0]["id"], typ, data, f"c{len(seen) + 3}", checks=["lint"])
            seen.append(kinds(actions))
        self.assertEqual(seen, [["check"], ["gate"], ["commit"], ["ship"], ["ci"]], task.get("reason"))  # no review

    def test_conflict_fix_returns_to_merge(self):
        files = ["a.txt", "docs/b.md"]
        data = {"files": files, "text": "conflict: main: agent to resolve a.txt, docs/b.md"}
        task, actions = self.send(self.merge_task(), "m0", "merge-conflicted", data, "f1")
        self.assertEqual(len(actions), 1, task.get("reason"))
        fix = actions[0]
        self.assertEqual((fix["kind"], fix.get("source"), fix.get("failures"), fix.get("files")),
                         ("fix", "conflict", ["conflict"], files))
        self.assertEqual(task["fixes"], 1)  # a conflict is no failed check: the fix limit is not used
        task, actions = self.send(task, fix["id"], "fixed", {"unresolved": []}, "f2")
        self.assertEqual(len(actions), 1, task.get("reason"))
        self.assertEqual((actions[0]["kind"], actions[0].get("conclude")), ("merge-base", True))
        self.assertEqual(task["fixes"], 1)

    def test_conflict_stop_names_base_and_retries(self):
        before = self.merge_task()
        blocked = {"text": "conflict: main: git fetch failed", "cause": "conflict"}
        task, actions = self.send(before, "m0", "blocked", blocked, "b1")
        self.assertEqual((task["step"], task["open"], actions), ("blocked", [], []), task)  # no decider asked
        for part in ("conflict", "main", "PR 3", "git fetch failed"):
            self.assertIn(part, task["reason"])
        self.assertNotIn("continuation", task)
        resumed, actions = flowy_flow.resume(task, before, 2, "r1", dict(self.CONFIG))
        self.assertEqual([a["kind"] for a in actions], ["merge-base"])
        self.assertEqual(resumed["merges"], 0)
        self.assertEqual(resumed["attempt"], 2)
        with self.subTest("another cause still asks the decider"):
            task, actions = self.send(self.merge_task(), "m0", "blocked", {"text": "boom", "cause": "other"}, "b2")
            self.assertEqual([a["kind"] for a in actions], ["decider"], task.get("reason"))

    def test_resumed_recovery_is_charged_to_the_new_attempt(self):
        before = self.merge_task()
        task, _ = self.send(before, "m0", "blocked", {"text": "conflict: main: x", "cause": "conflict"}, "b1")
        resumed, actions = flowy_flow.resume(task, before, 2, "r1", dict(self.CONFIG))
        task, actions = self.send(resumed, actions[0]["id"], "base-merged", {"text": "conflict: main merged cleanly"}, "r2")
        self.assertEqual(task["merges"], 1)
        conflict = {"pr": 3, "base": "main", "text": "PR 3 conflicts with main"}
        task["open"], task["step"] = [{"id": "ci0", "kind": "ci", "status": "pending", "timeout": 9}], "ci"
        task, actions = self.send(task, "ci0", "ci-conflict", conflict, "r3")
        self.assertEqual(task["merges"], 2)
        task["open"], task["step"] = [{"id": "ci1", "kind": "ci", "status": "pending", "timeout": 9}], "ci"
        task, actions = self.send(task, "ci1", "ci-conflict", conflict, "r4")
        self.assertEqual((task["step"], actions), ("blocked", []), task)

    def test_flow_raised_stop_names_conflict(self):
        prefix = "merge conflict with main (PR 3): "
        fix = {"id": "x0", "kind": "fix", "status": "pending", "timeout": 9, "source": "conflict",
               "failures": ["conflict"], "files": ["a.txt"]}
        with self.subTest("unresolved after the agent"):
            task, actions = self.send(self.merge_task(step="fix", open=[fix]), "x0", "fixed", {"unresolved": ["a.txt"]}, "s1")
            self.assertEqual((task["step"], actions), ("blocked", []), task)
            self.assertTrue(task["reason"].startswith(prefix), task["reason"])
            self.assertIn("unresolved fix", task["reason"])
        with self.subTest("the commit needs a developer"):
            commit = self.merge_task(step="commit", open=[{"id": "k0", "kind": "commit", "status": "pending", "timeout": 9}])
            task, actions = self.send(commit, "k0", "blocked", {"text": "x", "cause": "metadata"}, "s2")
            self.assertTrue(task["reason"].startswith(prefix), task["reason"])
            self.assertIn("developer required", task["reason"])
        with self.subTest("the action limit"):
            full = self.merge_task(count=self.CONFIG["max_actions"])
            task, actions = self.send(full, "m0", "base-merged", {"text": "conflict: main merged cleanly"}, "s3")
            self.assertEqual((task["step"], task["open"], actions), ("blocked", [], []), task)
            self.assertTrue(task["reason"].startswith(prefix), task["reason"])
            self.assertIn("action limit", task["reason"])
        with self.subTest("after ci passes a later stop has no prefix"):
            ci = self.ci_task(conflict=dict(self.CONFLICT), merges=1, reviewed=True)
            task, actions = self.send(ci, "ci0", "ci-passed", {}, "s4")
            self.assertNotIn("conflict", task)
            task, actions = self.send(task, actions[0]["id"], "final-checked", {"ok": False}, "s5")
            self.assertEqual(task["reason"], "final checks failed")

    def test_third_conflict_stops(self):
        conflict = {"pr": 3, "base": "main", "text": "PR 3 conflicts with main"}
        with self.subTest("the second recovery runs"):
            task, actions = self.send(self.ci_task(merges=1), "ci0", "ci-conflict", conflict, "t1")
            self.assertEqual(([a["kind"] for a in actions], task["merges"]), (["merge-base"], 2), task.get("reason"))
        with self.subTest("the third stops"):
            task, actions = self.send(self.ci_task(merges=2), "ci0", "ci-conflict", conflict, "t2")
            self.assertEqual((task["step"], task["open"], actions), ("blocked", [], []), task)
            for part in ("limit", "2", "main", "PR 3"):
                self.assertIn(part, task["reason"])
            self.assertNotEqual(task["step"], "merge-base")

    def test_visual_step_after_every_commit(self):
        kinds = lambda actions: [a["kind"] for a in actions]
        screen = {"name": "work", "score": 0.01, "max_score": 0.05,
                  "side_by_side": "f/tasks/1/visual/r1/work/side-by-side.png",
                  "diff": "f/tasks/1/visual/r1/work/diff.png"}
        bad = dict(screen, score=0.12)
        send = lambda task, aid, typ, data, eid: self.send(task, aid, typ, data, eid, visual=True)

        def validated(task, eid):
            """Both checks and the gate pass; the commit is the next action."""
            for i, a in enumerate([a for a in task["open"] if a["kind"] == "check"]):
                task, actions = send(task, a["id"], "checks-passed", {"result": "ok"}, f"{eid}c{i}")
            self.assertEqual(kinds(actions), ["gate"], task.get("reason"))
            task, actions = send(task, actions[0]["id"], "checks-passed", {"result": "GATE-OK"}, f"{eid}g")
            self.assertEqual(kinds(actions), ["commit"], task.get("reason"))
            return task, actions

        start = {"feature": "f", "task": "1", "attempt": 1, "step": "commit", "count": 3, "fixes": 0,
                 "open": [{"id": "c0", "kind": "commit", "status": "pending", "timeout": 9}]}
        task, actions = send(start, "c0", "committed", {}, "e1")
        self.assertEqual((kinds(actions), task["step"]), (["visual"], "visual"), task.get("reason"))
        self.assertNotIn("round", task)
        task, actions = send(task, actions[0]["id"], "visual-failed", {"screens": [bad], "round": 1}, "e2")
        self.assertEqual(kinds(actions), ["fix"], task.get("reason"))
        self.assertEqual((actions[0]["source"], actions[0]["failures"], task["fixes"]), ("visual", ["visual"], 1))
        self.assertEqual(task["visual"], {"round": 1, "screens": [bad]})
        self.assertNotIn("reviewed", task)
        task, actions = send(task, actions[0]["id"], "fixed", {"unresolved": []}, "e3")
        self.assertEqual(kinds(actions), ["check", "check"], task.get("reason"))
        self.assertFalse(any(a.get("targeted") for a in actions))
        task, actions = validated(task, "e4")
        task, actions = send(task, actions[0]["id"], "committed", {}, "e5")
        self.assertEqual(kinds(actions), ["visual"], task.get("reason"))
        task, actions = send(task, actions[0]["id"], "visual-done", {"screens": [screen], "round": 2}, "e6")
        self.assertEqual((kinds(actions), task["round"], task["fixes"]), (["review", "review"], 1, 1), task.get("reason"))
        self.assertEqual(task["visual"], {"round": 2, "screens": [screen]})
        # a CI fix: checks, gate, commit, then the visual step, and only then the ship
        ci = {"feature": "f", "task": "1", "attempt": 1, "step": "fix", "count": 3, "fixes": 1, "reviewed": True,
              "open": [{"id": "f0", "kind": "fix", "status": "pending", "timeout": 9, "source": "ci",
                        "failures": ["ci"]}]}
        task, actions = send(ci, "f0", "fixed", {"unresolved": []}, "i1")
        task, actions = validated(task, "i2")
        task, actions = send(task, actions[0]["id"], "committed", {}, "i3")
        self.assertEqual(kinds(actions), ["visual"], task.get("reason"))
        task, actions = send(task, actions[0]["id"], "visual-done", {"screens": [screen], "round": 1}, "i4")
        self.assertEqual(kinds(actions), ["ship"], task.get("reason"))
        # a capture error is a step-failed of the flow: a decider, not a fix
        waiting = {"feature": "f", "task": "1", "attempt": 1, "step": "visual", "count": 3, "fixes": 1,
                   "open": [{"id": "v0", "kind": "visual", "status": "pending", "timeout": 9}]}
        task, actions = send(waiting, "v0", "step-failed", {"text": "capture"}, "s1")
        self.assertEqual(kinds(actions), ["decider"], task.get("reason"))
        self.assertEqual((actions[0]["question"], task["fixes"]), ("step-failed", 1))
        # the config key is checked
        config = {"timeout": 9, "max_actions": 50, "checks": ["lint"], "reviewers": ["a"]}
        flowy_flow.check(waiting, dict(config, visual=True))
        with self.assertRaises(ValueError) as caught:
            flowy_flow.check(waiting, dict(config, visual="yes"))
        self.assertIn("config.visual", str(caught.exception))
        with self.assertRaises(ValueError):
            self.send(start, "c0", "committed", {}, "x1", visual="yes")
        flowy_flow.check(waiting, dict(config, ci=False))
        with self.assertRaises(ValueError) as caught:
            flowy_flow.check(waiting, dict(config, ci="no"))
        self.assertIn("config.ci", str(caught.exception))
        with self.assertRaises(ValueError):
            self.send(start, "c0", "committed", {}, "x2", ci="no")

    def test_design_reviewer(self):
        screen = {"name": "work", "score": 0.01, "max_score": 0.05,
                  "side_by_side": "f/tasks/1/visual/r1/work/side-by-side.png",
                  "diff": "f/tasks/1/visual/r1/work/diff.png"}
        waiting = {"feature": "f", "task": "1", "attempt": 1, "step": "visual", "count": 3, "fixes": 0,
                   "open": [{"id": "v0", "kind": "visual", "status": "pending", "timeout": 9}]}
        send = lambda task, aid, typ, data, eid: self.send(task, aid, typ, data, eid, visual=True)
        names = lambda actions: [a["name"] for a in actions if a["kind"] == "review"]

        with self.subTest("without screens"):
            task, actions = send(waiting, "v0", "visual-done", {"round": 1, "screens": []}, "e0")
            self.assertEqual(names(actions), ["a"], task.get("reason"))

        with self.subTest("with screens"):
            task, actions = send(waiting, "v0", "visual-done", {"round": 1, "screens": [screen]}, "e1")
            self.assertEqual(names(actions), ["a", "design"], task.get("reason"))
            ids = {a["name"]: a["id"] for a in actions}
            task, actions = send(task, ids["a"], "review-done", {"findings": []}, "e2")
            self.assertEqual(actions, [])
            design = {"id": "design-1", "severity": "major"}
            task, actions = send(task, ids["design"], "review-done", {"findings": [design]}, "e3")
            self.assertEqual([a["kind"] for a in actions], ["verify"], task.get("reason"))
            self.assertEqual([f["id"] for f in actions[0]["findings"]], ["design-1"])

        with self.subTest("second round"):
            prior = [{"id": "p1", "severity": "major"}]
            again = dict(waiting, round=1, prior=prior)
            task, actions = self.send(again, "v0", "visual-done", {"round": 2, "screens": [screen]}, "e4",
                                      visual=True, level="heavy")
            reviews = [a for a in actions if a["kind"] == "review"]
            self.assertEqual(names(actions), ["a", "design"], task.get("reason"))
            for a in reviews:
                self.assertEqual((a.get("delta"), a.get("prior")), (True, prior))

    SCREEN = {"name": "work", "score": 0.0, "max_score": 0.05,
              "side_by_side": "f/tasks/1/visual/r1/work/side-by-side.png",
              "diff": "f/tasks/1/visual/r1/work/diff.png"}

    def signoff_flow(self, answer=None, **extra):
        action = {"id": "s", "kind": "signoff", "status": "pending", "timeout": 9}
        if answer:
            action["signoff_answer"] = answer
        return {"feature": "f", "task": "1", "attempt": 1, "step": "signoff", "count": 4, "open": [action],
                "visual": {"round": 1, "screens": [self.SCREEN]}, **extra}

    def answer_event(self, task, text, event_id="e9"):
        event = {"v": "1.1", "id": event_id, "feature": "f", "task": "1", "attempt": 1, "type": "answered",
                 "producer": {}, "ts": "now", "action": task["continuation"]["id"], "data": {"answer": text}}
        return decide(task, event, self.CONFIG)

    def test_signoff_answer_only_from_its_wait(self):
        ask = {"k": 1, "kind": "visual-ok", "text": "sign off"}
        for had in (None, "Accept as is"):
            with self.subTest(f"signoff_answer={had}"):
                start = self.signoff_flow(had)
                with self.subTest("(a) a visual-ok question and its answer"):
                    waiting, actions = self.feed(start, "question", ask, "e1")
                    self.assertEqual((waiting["step"], actions, waiting["open"]), ("waiting", [], []), waiting)
                    self.assertEqual(waiting["question"], "visual-ok")
                    task, actions = self.answer_event(waiting, "Approve")
                    self.assertEqual([a["kind"] for a in actions], ["signoff"], task.get("reason"))
                    self.assertEqual(actions[0].get("signoff_answer"), "Approve")
                    self.assertNotIn("answer", actions[0])
                    self.assertEqual((task["continuation"], task["question"]), (None, None))
                with self.subTest("(b) a step-failed, then the decider plans a retry"):
                    task, actions = self.feed(start, "step-failed", {"text": "boom"}, "e2")
                    self.assertEqual([a["kind"] for a in actions], ["decider"])
                    self.assertNotEqual(task["question"], "visual-ok")
                    task, actions = self.feed(task, "decided", {"decision": "plan", "answer": "retry"}, "e3")
                    self.assertEqual([a["kind"] for a in actions], ["signoff"], task.get("reason"))
                    self.assertEqual(actions[0].get("answer"), "retry")
                    self.assertNotIn("signoff_answer", actions[0])
                with self.subTest("(c) a step-failed, the decider asks, the developer answers Approve"):
                    task, actions = self.feed(start, "step-failed", {"text": "boom"}, "e4")
                    task, actions = self.feed(task, "decided", {"decision": "ask"}, "e5")
                    self.assertEqual((task["step"], actions), ("waiting", []))
                    task, actions = self.answer_event(task, "Approve")
                    self.assertEqual([a["kind"] for a in actions], ["signoff"], task.get("reason"))
                    self.assertEqual(actions[0].get("answer"), "Approve")
                    self.assertNotIn("signoff_answer", actions[0])
        with self.subTest("(d) a second visual-ok question after an answer without a note"):
            task, actions = self.feed(self.signoff_flow("Accept as is"), "question", ask, "e6")
            self.assertEqual((task["step"], actions, task["question"]), ("waiting", [], "visual-ok"))
            task, actions = self.answer_event(task, "Accept as is \u2014 ok")
            self.assertEqual([a["kind"] for a in actions], ["signoff"], task.get("reason"))
            self.assertEqual(actions[0].get("signoff_answer"), "Accept as is \u2014 ok")
        config = dict(self.CONFIG)
        with self.subTest("(e) resume of a waiting flow"):
            waiting, _ = self.feed(self.signoff_flow(), "question", ask, "e7")
            task, actions = resume(waiting, None, 2, "ev", config)
            self.assertEqual((task["step"], actions), ("waiting", []))
        with self.subTest("(f) resume of a blocked flow drops the stored answer"):
            before = self.signoff_flow("Approve")
            blocked = dict(before, step="blocked", open=[], reason="developer required")
            task, actions = resume(blocked, before, 2, "ev", config)
            self.assertEqual([a["kind"] for a in actions], ["signoff"])
            self.assertNotIn("signoff_answer", actions[0])
            self.assertNotIn("signoff_answer", task["open"][0])
            self.assertEqual(before["open"][0]["signoff_answer"], "Approve")
        with self.subTest("(g) malformed results"):
            for typ, data in (("signed-off", {"answer": "accept", "note": ""}),
                              ("signed-off", {"answer": "maybe", "note": "x"}),
                              ("changes-requested", {"note": ""})):
                with self.subTest(f"{typ} {data}"), self.assertRaises(ValueError):
                    self.feed(self.signoff_flow(), typ, data, "e8")

    def test_resume_refusals(self):
        flow, before, config = self.stopped()
        cases = {"done": (dict(before, step="done", open=[]), None, config),
                 "over the action limit": (flow, before, dict(config, max_actions=1)),
                 "blocked without before": (flow, None, config),
                 "failed without before": (dict(flow, step="failed"), None, config),
                 "empty before": (flow, {}, config),
                 "before without a list of actions": (flow, dict(before, open=None), config),
                 "before with a bad action": (flow, dict(before, open=[1]), config)}
        for name, (current, earlier, cfg) in cases.items():
            with self.subTest(name), self.assertRaises(ValueError):
                resume(current, earlier, 3, "ev", cfg)

    # flowy-guard: forbid=flowy_flow in=bin/*,adapters/*,tui/*,skills/* except=bin/flowy_flow.py,bin/flowy_events.py,bin/flowy_step.py,bin/flowy-state,bin/flowy-action,bin/flowy_actions.py,bin/flowy-exec,bin/flowy-coordinator,bin/flowy_commands.py,bin/flowy_tick_spec.py,bin/flowy_tick_report.py,bin/flowy-tick-step
    # flowy-guard: forbid=flowy-action in=bin/*,adapters/*,tui/*,skills/* except=bin/flowy-action,bin/flowy_actions.py,bin/flowy-exec,bin/flowy-coordinator,bin/flowy_commands.py,bin/flowy_tick_spec.py,bin/flowy_tick_report.py,bin/flowy-tick-step
    # flowy-guard: forbid=flowy_actions in=bin/*,adapters/*,tui/*,skills/* except=bin/flowy-action,bin/flowy_actions.py,bin/flowy-exec,bin/flowy-coordinator,bin/flowy_commands.py,bin/flowy_tick_spec.py,bin/flowy_tick_report.py,bin/flowy-tick-step,bin/flowy-state,bin/flowy_pr_round.py,tui/headless.py,bin/flowy-task-view,bin/flowy_engine.py,bin/flowy_lead_loop.py
    def test_not_wired(self):
        launcher = {ROOT / "bin" / name for name in ("flowy-action", "flowy_actions.py", "flowy-exec", "flowy-coordinator",
                                                       "flowy_commands.py")}
        tick = {ROOT / "bin" / name for name in ("flowy_tick_spec.py", "flowy_tick_report.py", "flowy-tick-step")}
        self.assertFalse((ROOT / "bin" / "flowy-tick").exists())
        allowed = {ROOT / "bin" / name for name in ("flowy_flow.py", "flowy_events.py", "flowy_step.py", "flowy-state")} | launcher
        # they ask flowy_actions what is still alive: state before a new flow, the board before a tick start
        askers = {ROOT / "bin" / "flowy-state", ROOT / "bin" / "flowy_pr_round.py", ROOT / "tui" / "headless.py",
                  ROOT / "bin" / "flowy-task-view", ROOT / "bin" / "flowy_engine.py",
                  ROOT / "bin" / "flowy_lead_loop.py"}
        callers = [ROOT / "bin" / name for name in
                   ("flowy-task-step", "flowy-spawn", "flowy-automation", "flowy-state-hook.py")]
        for path in [*callers, *launcher]:
            self.assertTrue(path.is_file(), str(path))
        for folder in ("bin", "adapters", "tui", "skills"):
            for path in (ROOT / folder).rglob("*"):
                if not path.is_file() or path.suffix == ".pyc":
                    continue
                text = path.read_bytes()
                if path not in allowed | tick:
                    self.assertNotIn(b"flowy_flow", text, str(path))
                if path not in launcher | tick:
                    self.assertNotIn(b"flowy-action", text, str(path))
                    if path not in askers:
                        self.assertNotIn(b"flowy_actions", text, str(path))
                if folder != "bin" or path in callers:
                    self.assertNotIn(b"flow-start", text, str(path))
                    self.assertNotIn(b"flow-continue", text, str(path))


class RedTest(unittest.TestCase):
    """red-invalid with passing tests (ADR 0050); shares the flow helpers of FlowTest."""
    CONFIG = FlowTest.CONFIG
    feed = FlowTest.feed
    red_twice = FlowTest.red_twice
    invalid = staticmethod(FlowTest.invalid)

    @staticmethod
    def passing(*names, missing=(), reason="passes"):
        return {"reason": reason, "passing": list(names), **({"missing": list(missing)} if missing else {})}

    def test_red_repeat_passing(self):
        hint = "use a test that fails on the old behaviour, or set red: none with red_reason in the task plan"
        prefix = "red reports the same passing tests again:"
        with self.subTest("the same set in another order with duplicates"):
            _, task, actions = self.red_twice(self.passing("t.one", "t.two"),
                                              self.passing("t.two", "t.one", "t.two"))
            self.assertEqual((task["step"], task["open"], actions), ("blocked", [], []), task)
            self.assertTrue(task["reason"].startswith(prefix), task["reason"])
            self.assertTrue(task["reason"].endswith(hint), task["reason"])
            self.assertIn("t.one", task["reason"])
            self.assertIn("t.two", task["reason"])
            self.assertNotIn("\n", task["reason"])
        with self.subTest("12 names: 10 are named"):
            names = [f"t.test_{i:02d}" for i in range(12)]
            _, task, actions = self.red_twice(self.passing(*names), self.passing(*reversed(names)))
            self.assertEqual((task["step"], actions), ("blocked", []))
            self.assertTrue(task["reason"].startswith(prefix), task["reason"])
            self.assertTrue(task["reason"].endswith(hint), task["reason"])
            self.assertIn("and 2 more", task["reason"])
            self.assertEqual(sum(n in task["reason"] for n in names), 10)
        with self.subTest("50 long names: 10 named, within the event limit"):
            names = [f"{i:02d}" + "n" * 148 for i in range(50)]
            _, task, actions = self.red_twice(self.passing(*names), self.passing(*names))
            self.assertEqual((task["step"], actions), ("blocked", []))
            self.assertLessEqual(len(task["reason"]), MAX_TEXT)
            self.assertTrue(task["reason"].startswith(prefix), task["reason"])
        with self.subTest("duplicates are counted once"):
            _, task, actions = self.red_twice(self.passing(*["t.a"] * 10, "t.b"), self.passing("t.b", "t.a"))
            self.assertEqual(task["step"], "blocked")
            self.assertIn("t.b", task["reason"])
            self.assertNotIn("more", task["reason"])
        with self.subTest("a different set starts the writer"):
            _, task, actions = self.red_twice(self.passing("t.one"), self.passing("t.one", "t.two"))
            self.assertEqual(task["step"], "tests", task.get("reason"))
            self.assertEqual([a["kind"] for a in actions], ["tests"])
        with self.subTest("names are compared as given"):
            _, task, actions = self.red_twice(self.passing("t.one"), self.passing("T.one"))
            self.assertEqual(task["step"], "tests", task.get("reason"))

    def test_red_passing_reset(self):
        with self.subTest("stored, then replaced by a different set"):
            before, task, actions = self.red_twice(self.passing("t.one"), self.passing("t.two"))
            self.assertEqual(before.get("passing_tests"), ["t.one"])
            self.assertEqual(task["step"], "tests")
            self.assertEqual(set(task.get("passing_tests", [])), {"t.two"})
        with self.subTest("missing in between drops it"):
            between = [("red-invalid", self.invalid("t.m")), ("tests-written", {})]
            _, task, actions = self.red_twice(self.passing("t.one"), self.passing("t.one"), between)
            self.assertEqual(task["step"], "tests", task.get("reason"))
            self.assertEqual([a["kind"] for a in actions], ["tests"])
        with self.subTest("an invalid verdict without a list drops it"):
            between = [("red-invalid", self.invalid(reason="panic")), ("tests-written", {})]
            _, task, actions = self.red_twice(self.passing("t.one"), self.passing("t.one"), between)
            self.assertEqual(task["step"], "tests", task.get("reason"))
        with self.subTest("an unjudged run decided invalid between drops it"):
            between = [("red-unjudged", {"text": "no json"}),
                       ("decided", {"decision": "invalid", "reason": "still wrong"}), ("tests-written", {})]
            _, task, actions = self.red_twice(self.passing("t.one"), self.passing("t.one"), between)
            self.assertEqual(task["step"], "tests", task.get("reason"))
        with self.subTest("both lists: missing wins"):
            _, task, actions = self.red_twice(self.passing("t.one"), self.passing("t.one", missing=["t.m"]))
            self.assertEqual(task["step"], "tests", task.get("reason"))
            self.assertNotIn("passing_tests", task)
            self.assertEqual(set(task["missing_tests"]), {"t.m"})
        with self.subTest("both lists twice: the missing rule stops"):
            both = self.passing("t.one", missing=["t.m"])
            _, task, actions = self.red_twice(both, both)
            self.assertEqual(task["step"], "blocked")
            self.assertIn("red reports the same missing tests again", task["reason"])
        with self.subTest("an empty passing list is absent"):
            _, task, actions = self.red_twice(self.passing(), self.passing())
            self.assertEqual(task["step"], "tests", task.get("reason"))
            self.assertNotIn("passing_tests", task)
        with self.subTest("a continued flow starts with no list"):
            same = self.passing("t.one")
            before, flow, actions = self.red_twice(same, same)
            self.assertEqual(flow["step"], "blocked")
            task, _ = resume(flow, before, 2, "ev", self.CONFIG)
            self.assertNotIn("passing_tests", task)
            task, actions = self.feed(task, "red-invalid", same, "e9")
            self.assertEqual(task["step"], "tests", task.get("reason"))

    @staticmethod
    def sig(reason, signature="s1", **extra):
        return {"reason": reason, "signature": signature, "rows": [{"test": "t.a", "reason": "x"}], **extra}

    def test_red_repeat_signature(self):
        reasons = {"regress": "regress t.a: failed for another reason",
                   "build": "build failed in pkg",
                   "error": "error before tests ran",
                   "mixed": "regress t.a; passes t.b"}
        for name, text in reasons.items():
            with self.subTest(name):
                _, task, actions = self.red_twice(self.sig(text), self.sig(text))
                self.assertEqual((task["step"], task["open"], actions), ("blocked", [], []), task)
                self.assertTrue(task["reason"].startswith("red reports the same failure again"), task["reason"])
                self.assertIn(text, task["reason"])
                self.assertLessEqual(len(task["reason"]), MAX_TEXT)
                self.assertNotIn("\n", task["reason"])

    def test_red_signature_not_repeated(self):
        unjudged = [("red-unjudged", {"text": "no json"}),
                    ("decided", {"decision": "invalid", "reason": "still wrong"}), ("tests-written", {})]
        cases = {"different signatures": (self.sig("regress t.a", "s1"), self.sig("regress t.a", "s2"), ()),
                 "an unjudged run between": (self.sig("regress t.a"), self.sig("regress t.a"), unjudged),
                 "no signature in old events": ({"reason": "regress t.a"}, {"reason": "regress t.a"}, ())}
        for name, (first, second, between) in cases.items():
            with self.subTest(name):
                _, task, actions = self.red_twice(first, second, between)
                self.assertEqual(task["step"], "tests", task.get("reason"))
                self.assertEqual([a["kind"] for a in actions], ["tests"])
                # the latest red-invalid signature is what the next red result is compared with
                self.assertEqual(task.get("red_signature"), second.get("signature"))

    def test_decider_invalid_twice_for_same_unjudged(self):
        def run(second_rows):
            task = {"feature": "f", "task": "1", "attempt": 1, "step": "red", "count": 1,
                    "open": [{"id": "a", "kind": "red", "status": "pending", "timeout": 9}]}
            steps = [("red-unjudged", {"text": "t", "unjudged": ["p.B"]}),
                     ("decided", {"decision": "invalid", "reason": "no"}), ("tests-written", {})]
            for i, (typ, data) in enumerate(steps):
                task, actions = self.feed(task, typ, data, f"e{i}")
            self.assertEqual([a["kind"] for a in actions], ["red"])
            task, actions = self.feed(task, "red-unjudged", {"text": "t", "unjudged": second_rows}, "e3")
            return self.feed(task, "decided", {"decision": "invalid", "reason": "no"}, "e4")

        with self.subTest("same rows"):
            task, actions = run(["p.B"])
            self.assertEqual((task["step"], task["open"], actions), ("blocked", [], []), task)
            self.assertIn("p.B", task["reason"])
            self.assertIn("decider", task["reason"])
        with self.subTest("other rows"):
            task, actions = run(["p.C"])
            self.assertEqual(task["step"], "tests", task.get("reason"))
            self.assertEqual([a["kind"] for a in actions], ["tests"])

    def test_decider_invalid_alternating_unjudged_sets(self):
        task = {"feature": "f", "task": "1", "attempt": 1, "step": "red", "count": 1,
                "open": [{"id": "a", "kind": "red", "status": "pending", "timeout": 9}]}
        n = 0
        for rows in (["p.A"], ["p.B"], ["p.A"]):
            task, actions = self.feed(task, "red-unjudged", {"text": "t", "unjudged": rows}, f"e{n}")
            task, actions = self.feed(task, "decided", {"decision": "invalid", "reason": "no"}, f"e{n + 1}")
            if task["step"] == "blocked":
                break
            task, actions = self.feed(task, "tests-written", {}, f"e{n + 2}")
            n += 3
        self.assertEqual(task["step"], "blocked", task)
        self.assertIn("p.A", task["reason"])

    def test_resume_keeps_pending_unjudged_rows(self):
        task = {"feature": "f", "task": "1", "attempt": 1, "step": "red", "count": 1,
                "open": [{"id": "a", "kind": "red", "status": "pending", "timeout": 9}]}
        task, _ = self.feed(task, "red-unjudged", {"text": "t", "unjudged": ["p.B"]}, "e0")
        task, _ = resume(task, None, 2, "ev", self.CONFIG)
        self.assertEqual(task["last_unjudged"], ["p.B"])
        self.assertNotIn("unjudged_invalid", task)
        task, actions = self.feed(task, "decided", {"decision": "invalid", "reason": "no"}, "e1")
        self.assertEqual([a["kind"] for a in actions], ["tests"])
        task, _ = self.feed(task, "tests-written", {}, "e2")
        task, _ = self.feed(task, "red-unjudged", {"text": "t", "unjudged": ["p.B"]}, "e3")
        task, actions = self.feed(task, "decided", {"decision": "invalid", "reason": "no"}, "e4")
        self.assertEqual((task["step"], actions), ("blocked", []), task)
