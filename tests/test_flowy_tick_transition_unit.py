"""Terminal tick outcomes through the real pure flow reducer and stage writer boundary."""
import importlib.machinery
import importlib.util
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.fakes import ScriptedAdapter
from tests.helpers import BIN

sys.path.insert(0, str(BIN))
import flowy_flow


def load_tick():
    loader = importlib.machinery.SourceFileLoader("flowy_tick_transition_unit_script", str(BIN / "flowy-tick"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class TickTransitionTest(unittest.TestCase):
    config = {"timeout": 30, "max_actions": 60, "checks": ["unit"], "reviewers": ["reviewer"]}

    def transition(self, step, action, kind, event_type, data, **fields):
        fields = dict(fields)
        for key in ("issues", "failures"):
            if key in fields:
                action[key] = fields.pop(key)
        flow = {"feature": "demo", "task": "1", "attempt": 1, "step": step, "count": 3,
                "open": [dict(action, id="action-1", kind=kind, status="pending", timeout=30)], **fields}
        event = {"v": "1.1", "id": "event-1", "feature": "demo", "task": "1", "attempt": 1,
                 "type": event_type, "producer": {"role": "agent"}, "ts": "now", "action": "action-1",
                 "data": data}
        scripted = ScriptedAdapter(event)
        result, actions = flowy_flow.decide(flow, scripted(), self.config)
        self.assertEqual(scripted.calls, [((), {})])
        self.assertEqual((result["open"], actions), ([], []))
        return result, event

    def assert_stage_stop_note(self, name, flow, event, stage, note):
        tick = load_tick()
        with tempfile.TemporaryDirectory(prefix="flowy-tick-transition-") as tmp:
            feature = Path(tmp)
            event_path = feature / "events.jsonl"
            decision = {"v": "1.1", "id": "decision-1", "feature": "demo", "task": "1", "attempt": 1,
                        "type": "decision", "producer": {"role": "flowy-state"}, "ts": "now",
                        "event": event["id"], "reason": flow["reason"], "data": {}}
            event_path.write_text(json.dumps(event) + "\n" + json.dumps(decision) + "\n")
            task = {"stage": "implementation", "runner": "tick", "attempt": 1, "flow": flow}
            with (mock.patch.object(tick, "read_state", autospec=True, return_value={"tasks": {"1": task}}),
                  mock.patch.object(tick, "state", autospec=True,
                                    return_value=subprocess.CompletedProcess([], 0, "ok\n", "")) as write_state):
                tick.write_stage(feature, "1")

        fields = write_state.call_args.args[3:]
        self.assertEqual(fields, (f"stage={stage}", f"note={note}"), name)

    def test_failures_reach_end(self):
        cases = (
            ("checks", "gate", "gate", "checks-failed", {"failed": ["unit"]}, {"fixes": 3},
             "failed", "validation limit", "validation limit"),
            ("verify", "fix", "fix", "fixed", {"unresolved": ["f1"]},
             {"round": 1, "issues": [{"id": "f1", "severity": "major"}]},
             "blocked", "review limit", "review limit"),
            ("ship", "ship", "ship", "blocked", {"text": "no PR URL", "cause": "metadata"}, {},
             "blocked", "developer required", "developer required: no PR URL"),
            ("ci", "ci", "ci", "ci-failed", {"text": "boom"}, {"fixes": 3},
             "failed", "validation limit", "validation limit: boom"),
        )
        for name, step, kind, event_type, data, fields, stage, reason, note in cases:
            with self.subTest(name=name):
                flow, event = self.transition(step, {"id": "action-1", "kind": kind}, kind, event_type, data,
                                              **fields)
                self.assertEqual((flow["step"], flow["reason"]), (stage, reason))
                task_flow = dict(flow, attempt=1)
                self.assert_stage_stop_note(name, task_flow, event, stage, note)


if __name__ == "__main__":
    unittest.main()
