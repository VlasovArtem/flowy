"""Terminal tick outcomes through the real pure flow reducer and stage writer boundary."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.fakes import FakeCommandAdapter, ScriptedAdapter, event, task as task_state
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
             "failed", "validation limit: unit", "validation limit: unit"),
            ("verify", "fix", "fix", "fixed", {"unresolved": ["f1"]},
             {"round": 1, "issues": [{"id": "f1", "severity": "major"}]},
             "blocked", "review limit", "review limit"),
            ("ship", "ship", "ship", "blocked", {"text": "no PR URL", "cause": "metadata"}, {},
             "blocked", "developer required", "developer required: no PR URL"),
            ("ci", "ci", "ci", "ci-failed", {"text": "boom"}, {"fixes": 3},
             "failed", "validation limit: ci", "validation limit: ci: boom"),
        )
        for name, step, kind, event_type, data, fields, stage, reason, note in cases:
            with self.subTest(name=name):
                flow, event = self.transition(step, {"id": "action-1", "kind": kind}, kind, event_type, data,
                                              **fields)
                self.assertEqual((flow["step"], flow["reason"]), (stage, reason))
                task_flow = dict(flow, attempt=1)
                self.assert_stage_stop_note(name, task_flow, event, stage, note)


class TickStageTest(unittest.TestCase):
    """`write_stage`: the stage and note a flow step maps to, from state and the event log, with `flowy-state` scripted."""
    OK = subprocess.CompletedProcess([], 0, "ok\n", "")

    def setUp(self):
        self.tick = load_tick()

    def write(self, task, events=(), results=(OK,), feature=None):
        """Run `write_stage` for task 1 in `feature` (default a fresh folder); the `flowy-state` arguments called."""
        if feature is None:
            tmp = tempfile.TemporaryDirectory(prefix="flowy-tick-stage-")
            self.addCleanup(tmp.cleanup)
            feature = Path(tmp.name)
        self.feature = feature
        (feature / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
        state = FakeCommandAdapter(*results[:1] if len(results) == 1 else results)
        with (mock.patch.object(self.tick, "read_state", autospec=True, return_value={"tasks": {"1": task}}),
              mock.patch.object(self.tick, "state", autospec=True, side_effect=state)):
            self.tick.write_stage(feature, "1")
        return [args[1:] for args, _ in state.calls]

    def task(self, step, stage="implementation", pr=None, note=None, reason=None, attempt=1):
        out = task_state(stage=stage, attempt=attempt, runner="tick", step=step, note=note)
        if pr:
            out["pr"] = pr
        if reason:
            out["flow"]["reason"] = reason
        return out

    def stop(self, data, reason="developer required", attempt=1):
        stopper = {"id": "e1", "task": "1", "attempt": attempt, "type": "committed", "data": data}
        return [stopper, {"id": "d1", "task": "1", "attempt": attempt, "type": "decision", "event": "e1",
                          "reason": reason}]

    def test_stage_follows_the_flow_step(self):
        stage = lambda value, *more: [("task", "1", f"stage={value}", *more)]
        cases = (  # step, task stage, pr, task note -> the `flowy-state` calls
            ("review", "implementation", None, None, stage("ai-review")),
            ("verify", "ai-review", None, None, []),
            ("fix", "ai-review", None, None, stage("implementation")),
            ("check", "implementation", None, None, []),
            ("gate", "ai-review", None, None, stage("implementation")),
            ("fix", "pr-review", 7, None, []),  # once the PR exists the stage stays
            ("waiting", "implementation", None, None, []),
            ("implement", "blocked", None, "old", stage("implementation", "note=")),  # continued after a stop
            ("ci", "failed", 7, "old", stage("pr-review", "note=")),
            ("ci", "failed", 7, "", stage("pr-review")),
        )
        for step, current, pr, note, calls in cases:
            with self.subTest(step=step, stage=current, pr=pr, note=note):
                self.assertEqual(self.write(self.task(step, current, pr, note)), calls)
        for current in ("merged", "released", "closed"):
            with self.subTest(stage=current):
                self.assertEqual(self.write(self.task("blocked", current, reason="x")), [])
        with self.subTest("no active flow"):
            self.assertEqual(self.write({"stage": "todo", "attempt": 1}), [])

    def test_a_stop_is_written_once_per_attempt(self):
        events = self.stop({"text": "no access"})
        stopped = ("task", "1", "stage=blocked", "note=developer required: no access")
        self.assertEqual(self.write(self.task("blocked", reason="developer required"), events), [stopped])
        feature = self.feature
        self.assertEqual((feature / "tasks" / "1" / ".run" / "tick.stopped").read_text(), "1")
        with self.subTest("a killed tick's repeat and a stage the developer set afterwards write nothing"):
            self.assertEqual(self.write(self.task("blocked", "pr-review", reason="developer required"), events,
                                        feature=feature), [])
        with self.subTest("a new attempt writes again"):
            retry = self.write(self.task("blocked", reason="developer required", attempt=2), feature=feature,
                               events=self.stop({"text": "again"}, attempt=2))
            self.assertEqual(retry, [("task", "1", "stage=blocked", "note=developer required: again")])
        with self.subTest("an unchanged stage and note write nothing"):
            same = self.task("blocked", "blocked", reason="developer required", note=stopped[3][5:])
            self.assertEqual(self.write(same, events), [])
        with self.subTest("a failed write is an error and leaves no marker"):
            failed = subprocess.CompletedProcess([], 1, "", "locked\n")
            with self.assertRaisesRegex(self.tick.TickError, "stage not written: locked"):
                self.write(self.task("blocked", reason="x"), events, results=(failed,))
            self.assertFalse((self.feature / "tasks" / "1" / ".run" / "tick.stopped").exists())

    def test_the_note_names_the_event_that_stopped(self):
        cases = (
            ("left paths", {"left": ["foo.py", "bar.py"]}, "developer required: left foo.py, bar.py"),
            ("text wins over paths", {"text": "no access", "left": ["x"]}, "developer required: no access"),
            ("no data", {}, "developer required"),
        )
        for name, data, note in cases:
            with self.subTest(name):
                got = self.write(self.task("blocked", reason="developer required"), self.stop(data))
                self.assertEqual(got, [("task", "1", "stage=blocked", f"note={note}")])
        with self.subTest("a later accepted event does not change the note"):
            later = {"id": "e2", "task": "1", "attempt": 1, "type": "checks-passed", "data": {"text": "later"}}
            got = self.write(self.task("blocked", reason="developer required"),
                             self.stop({"text": "no access"}) + [later])
            self.assertEqual(got[0][-1], "note=developer required: no access")


class TickLaunchTest(unittest.TestCase):
    """An action that cannot be started ends the flow with an event; `launch` and `run_action` with the process boundary scripted."""
    OK = subprocess.CompletedProcess([], 0, "ok recorded\n", "")

    def setUp(self):
        self.tick = load_tick()
        tmp = tempfile.TemporaryDirectory(prefix="flowy-tick-launch-unit-")
        self.addCleanup(tmp.cleanup)
        self.feature = Path(tmp.name) / "demo"
        (self.feature / "tasks" / "1" / ".run" / "specs").mkdir(parents=True)

    def record(self, action, problem, result=OK):
        state = FakeCommandAdapter(result)
        with (mock.patch.object(self.tick, "state", autospec=True, side_effect=state),
              contextlib.redirect_stderr(io.StringIO())):
            out = self.tick.record_failure(self.feature, "1", 2, action, problem)
        (args, _), = state.calls
        self.assertEqual(args[1], "event")
        return out, json.loads(args[2])

    def test_a_failed_start_is_an_event_that_stops_the_flow(self):
        recorded, event = self.record({"id": "a1", "kind": "implement"}, ValueError("no 0_plan.md\nat all"))
        self.assertTrue(recorded)
        self.assertEqual((event["type"], event["data"], event["task"], event["attempt"], event["action"]),
                         ("blocked", {"text": "no 0_plan.md at all", "cause": "metadata"}, "1", 2, "a1"))
        self.assertEqual(event["id"], self.tick.flowy_events.action_event_id("1", 2, "a1"))
        with self.subTest("a decider accepts no `blocked`: it exits, and the flow retries once, then fails"):
            _, event = self.record({"id": "a2", "kind": "decider"}, "builder failed")
            self.assertEqual((event["type"], event["data"]), ("agent-exited", {"code": -1}))
        with self.subTest("an event that was already recorded is not a new stop"):
            self.assertFalse(self.record({"id": "a1", "kind": "implement"}, "x",
                                         subprocess.CompletedProcess([], 0, "known\n", ""))[0])
        with self.subTest("an event that cannot be recorded is an error"):
            with self.assertRaisesRegex(self.tick.TickError, "event not recorded: locked"):
                self.record({"id": "a1", "kind": "implement"}, "x", subprocess.CompletedProcess([], 1, "", "locked\n"))

    def launch(self, actions, launches=0, builder=None, alive=False):
        """`launch` for task 1 with open `actions`; (result, failures recorded, runners started)."""
        task = task_state(stage="implementation", attempt=2, runner="tick", step="check")
        task["flow"]["open"] = actions
        marker = self.feature / "tasks" / "1" / ".run" / "specs" / "a1.launched"
        if launches:
            marker.write_text(json.dumps({"launches": launches}))
        recorded, started = [], []
        with (mock.patch.object(self.tick, "read_state", autospec=True, return_value={"tasks": {"1": task}}),
              mock.patch.object(self.tick, "runner_alive", autospec=True, return_value=alive),
              mock.patch.object(self.tick, "prepare_spec", autospec=True, side_effect=builder),
              mock.patch.object(self.tick, "record_failure", autospec=True,
                                side_effect=lambda f, n, a, action, problem: recorded.append((a, action["id"], str(problem))) or True),
              mock.patch.object(self.tick, "start_time", autospec=True, return_value="t0"),
              mock.patch.object(self.tick.subprocess, "Popen", autospec=True,
                                side_effect=lambda argv, **kw: started.append(argv[-2:]) or mock.Mock(pid=42)),
              mock.patch.object(self.tick, "CHILDREN", [])):
            out = self.tick.launch(self.feature, "1")
        return out, recorded, started, json.loads(marker.read_text()) if marker.exists() else None

    def test_launch_starts_one_runner_per_open_action_without_a_claim(self):
        action = {"id": "a1", "kind": "implement"}
        out, recorded, started, marker = self.launch([action])
        self.assertEqual((out, recorded, started), (False, [], [["1", "a1"]]))
        self.assertEqual((marker["pid"], marker["launches"]), (42, 1))
        with self.subTest("a live runner or a claim keeps the action"):
            self.assertEqual(self.launch([action], alive=True)[2], [])
            claim = self.feature / "tasks" / "1" / ".run" / "actions" / "a1"
            claim.mkdir(parents=True)
            (claim / "claim.json").write_text("{}")
            self.assertEqual(self.launch([action])[2], [])
            (claim / "claim.json").unlink()
        with self.subTest("a runner that ended without a claim is started again, up to the limit"):
            self.assertEqual(self.launch([action], launches=2)[2], [["1", "a1"]])
            out, recorded, started, _ = self.launch([action], launches=3)
            self.assertEqual((out, started), (True, []))
            self.assertEqual(recorded[0][:2], (2, "a1"))
            self.assertIn("ended 3 times without claiming the action", recorded[0][2])

    def test_a_spec_that_cannot_be_built_stops_the_flow_instead_of_launching(self):
        def broken(*args):
            raise ValueError("no 0_plan.md")

        out, recorded, started, marker = self.launch([{"id": "a1", "kind": "implement"}], builder=broken)
        self.assertEqual((out, recorded, started, marker), (True, [(2, "a1", "no 0_plan.md")], [], None))

    def test_a_runner_whose_spec_is_refused_records_the_failure_once_its_pass_ends(self):
        tick = self.tick
        action = {"id": "a1", "kind": "implement"}
        task = task_state(stage="implementation", attempt=2, runner="tick", step="check")
        task["flow"]["open"] = [action]
        for code, recorded in ((2, [(2, "a1", "bad spec")]), (0, []), (1, [])):
            with self.subTest(exit=code):
                calls = []
                result = subprocess.CompletedProcess([], code, "", "flowy-action: bad spec\n")
                with (mock.patch.object(tick, "hook", autospec=True),
                      mock.patch.object(tick.subprocess, "run", autospec=True, return_value=result),
                      mock.patch.object(tick, "read_state", autospec=True, return_value={"tasks": {"1": task}}),
                      mock.patch.object(tick, "record_failure", autospec=True,
                                        side_effect=lambda f, n, a, act, problem: calls.append((a, act["id"], problem))),
                      mock.patch.object(tick, "tick", autospec=True, return_value=0) as run_tick,
                      mock.patch.dict("os.environ", {"FLOWY_RESULT": "x"}),
                      contextlib.redirect_stderr(io.StringIO())):
                    self.assertEqual(tick.run_action(self.feature, "1", "a1"), 0)
                    self.assertNotIn("FLOWY_RESULT", tick.os.environ)
                self.assertEqual(calls, recorded)
                run_tick.assert_called_once_with(self.feature)  # the runner's own pass: no sync
                self.assertEqual((self.feature / "tasks" / "1" / ".run" / "specs" / "a1.finished").read_text(),
                                 str(tick.os.getpid()))


if __name__ == "__main__":
    unittest.main()
