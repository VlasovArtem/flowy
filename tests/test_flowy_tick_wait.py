"""Wait completion and timeout decisions with a controlled clock and mocked tick boundary."""
import contextlib
import importlib.machinery
import importlib.util
import io
import os
import sys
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
        self.state = {"tasks": {"1": {"stage": "merged", "runner": "tick"}}}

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
        self.state = {"tasks": {"1": {"stage": "todo"}}}
        code, output, _, run_tick, sleep = self.run_wait([0, 0, 0, 0, 2])
        self.assertEqual((code, output), (124, ""))
        run_tick.assert_called_once()
        sleep.assert_called_once_with(2)

    def test_feature_wait_shrinks_sync_budget_and_stops_passing_at_deadline(self):
        clock = FakeClock()

        def finish_pass(_feature, _failed, **_kwargs):
            clock.advance(0.75 if clock.now == 0 else 0.8)

        tick = FakeCommandAdapter(finish_pass, finish_pass)
        self.state = {"tasks": {"1": {"stage": "todo"}}}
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
        self.state = {"tasks": {"1": {"stage": "implementation", "runner": "tick", "attempt": 1,
                                       "flow": {"step": "waiting"}}}}
        code, output, _, run_tick, sleep = self.run_wait([0, 0, 0, 0, 2])
        self.assertEqual((code, output), (124, ""))
        run_tick.assert_called_once()
        sleep.assert_called_once_with(2)

    def test_unhandled_flow_event_is_reported(self):
        self.state = {"tasks": {"1": {"stage": "blocked", "runner": "tick", "attempt": 1}}}
        row = {"id": "flow-1-1", "task": "1", "type": "blocked",
               "data": {"text": "needs input", "pr": 7}}
        code, output, _, run_tick, sleep = self.run_wait([0, 0, 0], rows=[row])
        self.assertEqual((code, output.strip()), (0, "flow-1-1 task 1: step: blocked, reason: needs input, pr: 7"))
        run_tick.assert_called_once()
        sleep.assert_not_called()

    def test_handled_flow_event_is_not_reported(self):
        self.state = {"tasks": {"1": {"stage": "todo", "runner": "tick", "handled": ["flow-1-1"]}}}
        row = {"id": "flow-1-1", "task": "1", "type": "blocked", "data": {"text": "needs input"}}
        code, output, _, run_tick, sleep = self.run_wait([0, 0, 0, 0, 2], rows=[row])
        self.assertEqual((code, output), (124, ""))
        run_tick.assert_called_once()
        sleep.assert_called_once_with(2)

    def test_feature_wait_reports_failed_advance(self):
        self.state = {"tasks": {"1": {"stage": "todo"}, "2": {"stage": "todo"}}}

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

    def test_no_tick_tasks_are_already_complete(self):
        self.assertTrue(self.tick.wait_feature_decision({"x": {"stage": "implementation", "runner": "model"}},
                                                        "tick"))

    def test_active_tick_task_is_not_complete(self):
        self.assertFalse(self.tick.wait_feature_decision({"1": {"stage": "todo"}}, "tick"))


if __name__ == "__main__":
    unittest.main()
