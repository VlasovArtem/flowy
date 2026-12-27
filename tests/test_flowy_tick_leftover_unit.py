"""`flowy-tick` pass over a task whose flow ended: only its leftover sessions are recovered (AC-37).

Was test_flowy_tick_sessions_close.test_closed_task_leftover_is_closed, through a real tick, a real `flowy-state close`
and an agtermctl stub; `recover_actions` and the state are scripted here. The real close stays in
test_flowy_tick_sessions (test_pass_closes_leftover)."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.test_flowy_tick_views_unit import TICK


class LeftoverPassTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="flowy-tick-leftover-")
        self.addCleanup(tmp.cleanup)
        self.feature = Path(tmp.name)

    def session(self, aid, closed):
        folder = self.feature / "tasks" / "3" / ".run" / "actions" / aid
        folder.mkdir(parents=True)
        (folder / "session.json").write_text(json.dumps({"name": aid, "id": "S-" + aid, "closed": closed}))

    def run_pass(self, task, recovered=True):
        failed = set()
        with mock.patch.object(TICK, "recover_actions", autospec=True, return_value=recovered) as recover, \
                mock.patch.object(TICK, "drop_needs", autospec=True), \
                mock.patch.object(TICK, "advance", autospec=True, return_value=(False, True)) as advance:
            TICK.pass_over(self.feature, {"needs": []}, "3", task, mock.Mock(), failed)
        return recover, advance, failed

    FLOW = {"attempt": 1, "step": "done"}

    def test_closed_task_with_an_open_session_is_recovered(self):
        self.session("a1", closed=False)
        recover, advance, failed = self.run_pass({"stage": "closed", "flow": self.FLOW})
        recover.assert_called_once_with(self.feature, "3")
        advance.assert_not_called()
        self.assertEqual(failed, set())

    def test_failed_recover_marks_the_task_failed(self):
        self.session("a1", closed=False)
        _, _, failed = self.run_pass({"stage": "closed", "flow": self.FLOW}, recovered=False)
        self.assertEqual(failed, {"3"})

    def test_nothing_to_recover(self):
        self.session("a1", closed=True)
        for case, task in {"all closed": {"stage": "closed", "flow": self.FLOW},
                           "no flow": {"stage": "closed"}}.items():
            with self.subTest(case):
                recover, advance, failed = self.run_pass(task)
                recover.assert_not_called()
                advance.assert_not_called()
                self.assertEqual(failed, set())

    def test_unreadable_session_file_is_skipped(self):
        self.session("a1", closed=True)
        self.session("a2", closed=True)
        (self.feature / "tasks" / "3" / ".run" / "actions" / "a2" / "session.json").write_text("{")
        recover, _, _ = self.run_pass({"stage": "closed", "flow": self.FLOW})
        recover.assert_not_called()
