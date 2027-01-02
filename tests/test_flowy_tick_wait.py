"""Wait completion and timeout decisions with a controlled clock and mocked tick boundary."""
import contextlib
import importlib.machinery
import importlib.util
import io
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.fakes import FakeClock, FakeCommandAdapter
from tests.helpers import BIN

sys.path.insert(0, str(BIN))


def load_tick():
    loader = importlib.machinery.SourceFileLoader("flowy_tick_wait_script", str(BIN / "flowy-tick"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class FeatureWaitTest(unittest.TestCase):
    def setUp(self):
        self.tick = load_tick()
        self.feature = Path("feature")
        self.state = {"engine": "tick", "tasks": {"1": {"stage": "merged", "runner": "tick"}}}

    def run_wait(self, clock, rows=()):
        out = io.StringIO()
        err = io.StringIO()
        with (mock.patch.dict(os.environ, {"FLOWY_WAIT": "2", "FLOWY_TEST": "1"}),
              mock.patch.object(self.tick.time, "monotonic", side_effect=clock),
              mock.patch.object(self.tick.time, "sleep") as sleep,
              mock.patch.object(self.tick, "test_env", autospec=True, return_value=None),
              mock.patch.object(self.tick, "read_state", autospec=True, return_value=self.state),
              mock.patch.object(self.tick, "tick", autospec=True) as run_tick,
              mock.patch.object(self.tick.flowy_schedule_inputs, "runner", autospec=True, return_value="tick"),
              mock.patch.object(self.tick.flowy_events, "read_events", autospec=True, return_value=[]),
              mock.patch.object(self.tick.flowy_events, "final_rows", autospec=True, return_value=rows),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(err)):
            code = self.tick.wait_feature(self.feature)
        return code, out.getvalue(), err.getvalue(), run_tick, sleep

    def test_feature_wait_reports_completion_without_sleeping(self):
        code, output, _, run_tick, sleep = self.run_wait([0, 0, 0])
        self.assertEqual((code, output.strip()), (0, "nothing to wait for"))
        run_tick.assert_called_once_with(self.feature, set(), sync=True, sync_timeout=2)
        sleep.assert_not_called()

    def test_feature_wait_times_out_after_last_pass(self):
        self.state = {"engine": "tick", "tasks": {"1": {"stage": "todo"}}}
        code, output, _, run_tick, sleep = self.run_wait([0, 0, 0, 0, 2])
        self.assertEqual((code, output), (124, ""))
        run_tick.assert_called_once()
        sleep.assert_called_once_with(2)

    def test_feature_wait_shrinks_sync_budget_and_stops_passing_at_deadline(self):
        clock = FakeClock()

        def finish_pass(_feature, _failed, **_kwargs):
            clock.advance(0.75 if clock.now == 0 else 0.8)

        tick = FakeCommandAdapter(finish_pass, finish_pass)
        self.state = {"engine": "tick", "tasks": {"1": {"stage": "todo"}}}
        with (mock.patch.dict(os.environ, {"FLOWY_WAIT": "2", "FLOWY_TEST": "1"}),
              mock.patch.object(self.tick.time, "monotonic", side_effect=clock.monotonic),
              mock.patch.object(self.tick.time, "sleep", side_effect=clock.sleep),
              mock.patch.object(self.tick, "test_env", autospec=True, return_value="0.5"),
              mock.patch.object(self.tick, "read_state", autospec=True, return_value=self.state),
              mock.patch.object(self.tick, "tick", autospec=True, side_effect=tick),
              mock.patch.object(self.tick.flowy_schedule_inputs, "runner", autospec=True, return_value="tick"),
              mock.patch.object(self.tick.flowy_events, "read_events", autospec=True, return_value=[]),
              mock.patch.object(self.tick.flowy_events, "final_rows", autospec=True, return_value=[]),
              contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())):
            code = self.tick.wait_feature(self.feature)

        self.assertEqual(code, 124)
        self.assertEqual(len(tick.calls), 2)  # the second pass ends beyond the deadline; there is no third pass
        self.assertEqual([call[1]["sync_timeout"] for call in tick.calls], [2, 0.75])
        self.assertGreater(clock.now, 2)

    def test_waiting_flow_has_no_report_line_before_timeout(self):
        self.state = {"engine": "tick", "tasks": {"1": {"stage": "implementation", "runner": "tick", "attempt": 1,
                                       "flow": {"step": "waiting"}}}}
        code, output, _, run_tick, sleep = self.run_wait([0, 0, 0, 0, 2])
        self.assertEqual((code, output), (124, ""))
        run_tick.assert_called_once()
        sleep.assert_called_once_with(2)

    def test_unhandled_flow_event_is_reported(self):
        self.state = {"engine": "tick", "tasks": {"1": {"stage": "blocked", "runner": "tick", "attempt": 1}}}
        row = {"id": "flow-1-1", "task": "1", "type": "blocked",
               "data": {"text": "needs input", "pr": 7}}
        code, output, _, run_tick, sleep = self.run_wait([0, 0, 0], rows=[row])
        self.assertEqual((code, output.strip()), (0, "flow-1-1 task 1: step: blocked, reason: needs input, pr: 7"))
        run_tick.assert_called_once()
        sleep.assert_not_called()

    def test_handled_flow_event_is_not_reported(self):
        self.state = {"engine": "tick", "tasks": {"1": {"stage": "todo", "runner": "tick", "handled": ["flow-1-1"]}}}
        row = {"id": "flow-1-1", "task": "1", "type": "blocked", "data": {"text": "needs input"}}
        code, output, _, run_tick, sleep = self.run_wait([0, 0, 0, 0, 2], rows=[row])
        self.assertEqual((code, output), (124, ""))
        run_tick.assert_called_once()
        sleep.assert_called_once_with(2)

    def test_feature_wait_reports_failed_advance(self):
        self.state = {"engine": "tick", "tasks": {"1": {"stage": "todo"}, "2": {"stage": "todo"}}}

        def fail(_feature, failed, **_kwargs):
            self.state["tasks"]["2"]["attempt"] = 1
            failed.add("1")

        out = io.StringIO()
        with (mock.patch.dict(os.environ, {"FLOWY_WAIT": "2", "FLOWY_TEST": "1"}),
              mock.patch.object(self.tick.time, "monotonic", side_effect=[0, 0, 0]),
              mock.patch.object(self.tick, "test_env", autospec=True, return_value=None),
              mock.patch.object(self.tick, "read_state", autospec=True, return_value=self.state),
              mock.patch.object(self.tick, "tick", autospec=True, side_effect=fail),
              mock.patch.object(self.tick.flowy_schedule_inputs, "runner", autospec=True, return_value="tick"),
              mock.patch.object(self.tick.flowy_events, "read_events", autospec=True, return_value=[]),
              mock.patch.object(self.tick.flowy_events, "final_rows", autospec=True, return_value=[]),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(out)):
            code = self.tick.wait_feature(self.feature)
        output = out.getvalue()
        self.assertEqual(code, 1)
        self.assertLess(output.index("task 2: started"), output.index("could not advance task(s) 1"), output)

    def test_a_refused_start_is_reported_once_until_it_is_handled(self):
        self.state = {"engine": "tick", "tasks": {"1": {"stage": "todo", "runner": "tick", "attempt": 0}}}
        row = {"id": "start-1-1-9", "task": "1", "type": "refused", "data": {"text": "no plan"}}
        code, output, _, _, _ = self.run_wait([0, 0, 0], rows=[row])
        self.assertEqual((code, output.strip()), (0, "start-1-1-9 task 1: start refused: no plan"))

    def test_a_start_and_a_merge_since_the_last_pass_are_reported_in_task_order(self):
        before = {"1": {"stage": "pr-review", "runner": "tick"}, "2": {"stage": "todo", "runner": "tick"}}
        after = {"1": {"stage": "merged", "runner": "tick"}, "2": {"stage": "todo", "runner": "tick", "attempt": 1}}
        states = [{"engine": "tick", "tasks": before}] * 2 + [{"engine": "tick", "tasks": after}]  # the runner read, the read before the first pass, and the one after it
        out = io.StringIO()
        with (mock.patch.dict(os.environ, {"FLOWY_WAIT": "60", "FLOWY_TEST": "1"}),
              mock.patch.object(self.tick.time, "monotonic", return_value=0),
              mock.patch.object(self.tick.time, "sleep", side_effect=AssertionError("must not wait")),
              mock.patch.object(self.tick, "test_env", autospec=True, return_value=None),
              mock.patch.object(self.tick, "read_state", autospec=True, side_effect=states),
              mock.patch.object(self.tick, "tick", autospec=True),
              mock.patch.object(self.tick.flowy_schedule_inputs, "runner", autospec=True, return_value="tick"),
              mock.patch.object(self.tick.flowy_events, "read_events", autospec=True, return_value=[]),
              mock.patch.object(self.tick.flowy_events, "final_rows", autospec=True, return_value=[]),
              contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO())):
            code = self.tick.wait_feature(self.feature)
        self.assertEqual((code, out.getvalue().splitlines()), (0, ["task 1: merged", "task 2: started"]))

    def test_an_unreadable_state_and_a_bad_limit_are_refused_without_a_pass(self):
        with mock.patch.object(self.tick.flowy_schedule_inputs, "runner", autospec=True, return_value="tick"):
            for text, error in (("{not json", "feature state cannot be read"),):
                with self.subTest(text):
                    with (mock.patch.object(self.tick, "read_state", autospec=True,
                                            side_effect=ValueError("Expecting property name")),
                          mock.patch.object(self.tick, "tick", autospec=True) as run_tick,
                          mock.patch.dict(os.environ, {"FLOWY_WAIT": "5"}),
                          self.assertRaisesRegex(self.tick.TickError, error)):
                        self.tick.wait_feature(self.feature)
                    run_tick.assert_not_called()
            with mock.patch.dict(os.environ, {"FLOWY_WAIT": "x"}):
                with self.assertRaises(self.tick.TickError) as raised:
                    self.tick.wait_feature(self.feature)
            self.assertEqual((raised.exception.code, "FLOWY_WAIT" in str(raised.exception)), (2, True))

    def test_every_finished_stage_completes_the_wait_and_a_model_task_does_not_count(self):
        decide = self.tick.wait_feature_decision
        for stage in ("merged", "released", "closed"):
            self.assertTrue(decide({"1": {"stage": stage, "runner": "tick"}}, "tick"), stage)
        self.assertFalse(decide({"1": {"stage": "merged", "runner": "tick"}, "2": {"stage": "blocked", "runner": "tick"}},
                                    "tick"))
        self.assertTrue(decide({"1": {"stage": "merged", "runner": "tick"}, "2": {"stage": "blocked", "runner": "model"}},
                               "tick"))

    def test_no_tick_tasks_are_already_complete(self):
        self.assertTrue(self.tick.wait_feature_decision({"x": {"stage": "implementation", "runner": "model"}},
                                                        "tick"))

    def test_active_tick_task_is_not_complete(self):
        self.assertFalse(self.tick.wait_feature_decision({"1": {"stage": "todo"}}, "tick"))


class TaskWaitTest(unittest.TestCase):
    """`--wait <n>`: the end states, the deadline and the failed pass of one task, with a controlled clock."""

    def setUp(self):
        self.tick = load_tick()
        self.feature = Path("feature")

    def flow(self, step, stage="implementation", pr=None, reason=None, attempt=1):
        flow = {"attempt": attempt, "step": step, "reason": reason, "pr": pr, "continuation": {"id": "act"}}
        return {"stage": stage, "attempt": attempt, "runner": "tick", "flow": flow}

    def wait(self, states, seconds=5, passes=(), question=False):
        """`wait_task` for task 3; `states` are what each read of the state shows (the last one repeats).

        `passes`: what each `tick` call does to the failed set (a function), `question`: the need is raised.
        Returns (exit status, output, tick calls, clock)."""
        clock, out, shown = FakeClock(), io.StringIO(), list(states)
        ticks = FakeCommandAdapter(*(passes or [lambda *a: None] * 20))

        def read_state(_feature):
            task = shown.pop(0) if len(shown) > 1 else shown[0]
            return {"engine": "tick", "tasks": {"3": task}, "needs": [{"id": "tq-3-1"}] if question else []}

        with (mock.patch.dict(os.environ, {"FLOWY_WAIT": str(seconds)}),
              mock.patch.object(self.tick.time, "monotonic", side_effect=clock.monotonic),
              mock.patch.object(self.tick.time, "sleep", side_effect=clock.sleep),
              mock.patch.object(self.tick, "read_state", autospec=True, side_effect=read_state),
              mock.patch.object(self.tick, "tick", autospec=True, side_effect=ticks),
              mock.patch.object(self.tick.flowy_events, "read_events", autospec=True, return_value=[]),
              contextlib.redirect_stdout(out)):
            code = self.tick.wait_task(self.feature, "3")
        return code, out.getvalue().strip(), ticks.calls, clock

    def test_a_running_flow_times_out_after_the_wait_with_its_step(self):
        code, out, calls, clock = self.wait([self.flow("branch")], seconds=2)
        self.assertEqual((code, out), (124, "task 3: step: branch, reason: -, pr: -"))
        self.assertGreaterEqual(clock.now, 2)
        self.assertLessEqual(clock.now, 3)
        self.assertEqual(len(calls), 2)  # the first pass, and the last one that writes what the deadline cut off

    def test_a_finished_flow_ends_the_wait_with_its_reason_and_pr(self):
        cases = (("done", 0, "task 3: step: done, reason: -, pr: 7"),
                 ("blocked", 0, "task 3: step: blocked, reason: developer required, pr: 7"),
                 ("failed", 0, "task 3: step: failed, reason: validation limit, pr: 7"))
        for step, status, line in cases:
            with self.subTest(step):
                reason = {"blocked": "developer required", "failed": "validation limit"}.get(step)
                running, ended = self.flow("branch", pr=7), self.flow(step, pr=7, reason=reason)
                code, out, calls, clock = self.wait([running, running, ended], seconds=60)
                self.assertEqual((code, out), (status, line))
                self.assertLess(clock.now, 60)
                self.assertEqual(len(calls), 2)  # one pass at the start, one when the flow ended

    def test_a_waiting_flow_ends_the_wait_only_when_its_need_exists(self):
        waiting = self.flow("waiting")
        with self.subTest("the need is there"):
            code, out, _, _ = self.wait([waiting], question=True)
            self.assertEqual((code, out), (0, "task 3: step: waiting, reason: -, pr: -"))
        with self.subTest("the step is written before the need: the wait goes on until the deadline"):
            code, out, calls, clock = self.wait([waiting], seconds=3)
            self.assertEqual((code, out.split(",")[0]), (124, "task 3: step: waiting"))
            self.assertGreaterEqual(clock.now, 3)
            self.assertGreater(len(calls), 2)  # every second another pass writes the need

    def test_a_failed_pass_ends_the_wait_with_status_1(self):
        def fail(_feature, failed, **_kwargs):
            failed.add("3")

        code, out, calls, _ = self.wait([self.flow("branch")], passes=[fail])
        self.assertEqual((code, out, len(calls)), (1, "task 3: step: branch, reason: -, pr: -", 1))
        with self.subTest("a flow that ended is a success whatever the pass said"):
            code, _, _, _ = self.wait([self.flow("done")], passes=[fail])
            self.assertEqual(code, 0)

    def test_a_task_without_a_flow_is_refused(self):
        cases = (("never started", {"stage": "todo"}), ("closed", {**self.flow("done"), "stage": "closed"}),
                 ("a flow of an old attempt", {**self.flow("branch"), "attempt": 2}))
        for name, task in cases:
            with self.subTest(name):
                with self.assertRaisesRegex(self.tick.TickError, "task 3 has no flow"):
                    self.wait([task])
        with self.subTest("a wait that is not a number"):
            with mock.patch.dict(os.environ, {"FLOWY_WAIT": "soon"}):
                with self.assertRaises(self.tick.TickError) as raised:
                    self.tick.wait_task(self.feature, "3")
            self.assertEqual(raised.exception.code, 2)


class PassSyncTest(unittest.TestCase):
    """`tick`: only a plain pass syncs with GitHub, not the pass of an action runner, and a refused sync is no failure."""

    def setUp(self):
        self.tick = load_tick()
        tmp = tempfile.TemporaryDirectory(prefix="flowy-tick-sync-unit-")
        self.addCleanup(tmp.cleanup)
        self.feature = Path(tmp.name)

    def run_pass(self, **kwargs):
        with (mock.patch.object(self.tick, "sync_feature", autospec=True) as sync,
              mock.patch.object(self.tick, "read_state", autospec=True, return_value={"engine": "tick", "tasks": {}}),
              mock.patch.object(self.tick, "apply_needs", autospec=True, return_value=False),
              mock.patch.object(self.tick, "start_picks", autospec=True, return_value=0),
              mock.patch.object(self.tick, "snapshot_pages", autospec=True),
              mock.patch.object(self.tick, "restart_views", autospec=True)):
            return self.tick.tick(self.feature, **kwargs), sync

    def test_only_a_plain_pass_syncs_and_it_syncs_once(self):
        status, sync = self.run_pass(sync=True, sync_timeout=7)
        self.assertEqual((status, sync.call_args_list), (0, [mock.call(self.feature, 7)]))
        for name, kwargs in (("an action runner's pass", {}), ("a `--task` pass", {"failed": set()})):
            with self.subTest(name):
                status, sync = self.run_pass(**kwargs)
                self.assertEqual(status, 0)
                sync.assert_not_called()

    def test_a_sync_that_fails_is_only_logged(self):
        tick = self.tick
        cases = (
            ("no time left", 0.5, None, "sync: no time left"),
            ("timeout", 2, subprocess.TimeoutExpired("x", 2), "sync: timed out after 2 s"),
            ("cannot run", 2, OSError("no gh"), "sync: no gh"),
            ("exit status", 2, subprocess.CompletedProcess([], 3, "", "boom\n"), "sync: exit 3: boom"),
            ("warning with exit 0", 2, subprocess.CompletedProcess([], 0, "", "gh down\n"), "sync: gh down"),
            ("clean", 2, subprocess.CompletedProcess([], 0, "", ""), None),
        )
        for name, timeout, result, line in cases:
            with self.subTest(name):
                log = []
                with (mock.patch.object(tick.subprocess, "run", autospec=True, side_effect=[result] if result else []) as run,
                      mock.patch.object(tick, "feature_log", autospec=True, side_effect=lambda f, t: log.append(t))):
                    tick.sync_feature(self.feature, timeout)
                self.assertEqual(log, [line] if line else [])
                self.assertEqual(run.call_count, int(result is not None))

    def test_the_run_of_an_action_ends_with_a_pass_that_does_not_sync(self):
        tick = self.tick
        ok = subprocess.CompletedProcess([], 0, "", "")
        with (mock.patch.object(tick, "subprocess", autospec=True) as sub,
              mock.patch.object(tick, "write_atomic", autospec=True),
              mock.patch.object(tick, "hook", autospec=True),
              mock.patch.object(tick, "tick", autospec=True, return_value=0) as run_tick):
            sub.run.return_value = ok
            self.assertEqual(tick.run_action(self.feature, "3", "act"), 0)
        run_tick.assert_called_once_with(self.feature)


if __name__ == "__main__":
    unittest.main()
