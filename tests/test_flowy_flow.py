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

    def replay(self, group):
        cases = [c for c in CASES if c["group"] == group]
        self.assertTrue(cases)
        for case in cases:
            with self.subTest(case["name"]):
                task, actions = decide(case["task"], case["event"], case["config"])
                self.assertEqual(actions, case["actions"])
                self.assertEqual(task, {**case["task"], **case["changes"]})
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

    def stopped(self):
        """A blocked flow and the flow as it was before the decision that blocked it."""
        config = {"timeout": 9, "max_actions": 4, "checks": ["lint"], "reviewers": ["a"]}
        lint = {"kind": "check", "name": "lint", "id": "old.0", "status": "started", "timeout": 1}
        ask = {"kind": "decider", "question": "blocked", "text": "x", "id": "old.1", "status": "pending",
               "timeout": 1}
        before = {"feature": "f", "task": "1", "attempt": 2, "step": "decider", "open": [lint, ask], "count": 7,
                  "validation": 2, "round": 1, "retries": {"check": 1}, "reviewed": True, "pr": "p",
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
                self.assertEqual(task, dict(before, attempt=3, open=opened, count=2, validation=0, round=0,
                                            retries={}))
        with self.subTest("a flow that was not stopped continues from itself"):
            waiting = dict(before, step="waiting", open=[])
            task, actions = resume(waiting, None, 3, "ev", config)
            self.assertEqual(actions, [])
            self.assertEqual(task, dict(waiting, attempt=3, count=0, validation=0, round=0, retries={}))
        with self.subTest("an old `before` is ignored when nothing stopped the flow"):
            task, _ = resume(dict(before, step="implement"), dict(before, step="red"), 3, "ev", config)
            self.assertEqual(task["step"], "implement")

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

    def test_not_wired(self):
        launcher = {ROOT / "bin" / name for name in ("flowy-action", "flowy_actions.py")}
        tick = {ROOT / "bin" / name for name in ("flowy-tick", "flowy_tick_spec.py", "flowy_tick_report.py",
                                                 "flowy-tick-step")}
        allowed = {ROOT / "bin" / name for name in ("flowy_flow.py", "flowy_events.py", "flowy-state")} | launcher
        # they ask flowy_actions what is still alive: state before a new flow, the board before a tick start
        askers = {ROOT / "bin" / "flowy-state", ROOT / "tui" / "headless.py"}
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
