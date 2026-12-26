"""Request preflight and plan writes with scripted liveness and state boundaries."""
import contextlib
import importlib.machinery
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.fakes import FakeSessionAdapter
from tests.helpers import BIN

sys.path.insert(0, str(BIN))


def load_tick():
    loader = importlib.machinery.SourceFileLoader("flowy_tick_request_unit_script", str(BIN / "flowy-tick"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class TickRequestTest(unittest.TestCase):
    def setUp(self):
        self.tick = load_tick()
        self.tmp = tempfile.TemporaryDirectory(prefix="flowy-tick-request-unit-")
        self.addCleanup(self.tmp.cleanup)
        self.feature = Path(self.tmp.name)
        self.task_dir = self.feature / "tasks" / "1"
        self.task_dir.mkdir(parents=True)

    def current(self, payload=None, worktree=None):
        task = {"runner": "tick"}
        if worktree is not None:
            task["worktree"] = str(worktree)
        return {"tasks": {"1": task}, "requests": [{"id": "r1", "payload": payload or {}}]}

    def test_request_preflight_uses_scripted_session_checks(self):
        tick = self.tick
        pick = {"request": "r1"}
        with self.subTest("worktree false is refused before probing liveness"):
            with mock.patch.object(tick, "state_lock", autospec=True,
                                   return_value=contextlib.nullcontext()) as state_lock:
                with self.assertRaisesRegex(tick.TickError, "always uses a worktree"):
                    tick.check_pick(self.feature, self.current({"worktree": False}), "1", pick)
            state_lock.assert_not_called()

        missing = self.feature / "missing-worktree"
        with self.subTest("missing recorded worktree is refused"):
            with self.assertRaisesRegex(tick.TickError, "worktree is missing"):
                tick.check_pick(self.feature, self.current(worktree=missing), "1", pick)

        worktree = self.feature / "worktree"
        worktree.mkdir()
        current = self.current({"text": "  start it  "}, worktree=worktree)
        with (mock.patch.object(tick, "state_lock", autospec=True,
                                return_value=contextlib.nullcontext()),
              mock.patch.object(tick, "action_folders", autospec=True,
                                return_value=[self.task_dir / ".run" / "actions" / "old"]),
              mock.patch.object(tick, "launcher_alive", autospec=True,
                                side_effect=FakeSessionAdapter(True)) as launcher_alive):
            with self.assertRaisesRegex(tick.TickError, "already running"):
                tick.check_pick(self.feature, current, "1", pick)
            launcher_alive.assert_called_once()

        sessions = FakeSessionAdapter(False)
        with (mock.patch.object(tick, "state_lock", autospec=True,
                                return_value=contextlib.nullcontext()),
              mock.patch.object(tick, "action_folders", autospec=True,
                                return_value=[self.task_dir / ".run" / "actions" / "old"]),
              mock.patch.object(tick, "launcher_alive", autospec=True, side_effect=sessions)):
            self.assertEqual(tick.check_pick(self.feature, current, "1", pick), "start it")
        self.assertEqual(len(sessions.calls), 1)

    def test_unencodable_request_text_leaves_plan_unchanged(self):
        tick = self.tick
        plan = self.task_dir / "0_plan.md"
        plan.write_bytes(b"# Plan\n\n## Tasks\n")
        before = plan.read_bytes()
        config = {"timeout": 30, "max_actions": 60, "checks": ["unit"], "reviewers": ["reviewer"]}
        with (mock.patch.object(tick, "flow_config", autospec=True, return_value=config),
              mock.patch.object(tick, "must_state", autospec=True) as must_state):
            with self.assertRaisesRegex(tick.TickError, "request text not written to the plan"):
                tick.begin_flow(self.feature, "1", None, "bad \ud800 text")
        self.assertEqual(plan.read_bytes(), before)
        must_state.assert_not_called()


if __name__ == "__main__":
    unittest.main()
