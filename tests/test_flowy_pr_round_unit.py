"""PR round eligibility against structured state, with process and lock boundaries mocked."""
import contextlib
import copy
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.fakes import FakeSessionAdapter
from tests.helpers import BIN

sys.path.insert(0, str(BIN))


def load_tick():
    loader = importlib.machinery.SourceFileLoader("flowy_pr_round_unit_script", str(BIN / "flowy-tick"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def comments(path, items=None, **over):
    (path / "pr").mkdir(parents=True, exist_ok=True)
    data = {"complete": True, "reason": None, "pr": 7,
            "items": items if items is not None else [{"id": "thread-1"}, {"id": "review-2"}], "withheld": []}
    data.update(over)
    (path / "pr" / "comments.json").write_text(json.dumps(data))
    return path / "pr" / "comments.json"


def touch(path, when):
    os.utime(path, (when, when))


class PrRoundEligibilityTest(unittest.TestCase):
    def setUp(self):
        self.tick = load_tick()
        self.tmp = tempfile.TemporaryDirectory(prefix="flowy-pr-round-unit-")
        self.addCleanup(self.tmp.cleanup)
        self.feature = Path(self.tmp.name)

    @staticmethod
    def task(stage="pr-review", runner="tick", step="done", pr=17, note=None):
        task = {"stage": stage, "runner": runner, "attempt": 1,
                "flow": {"attempt": 1, "step": step, "pr": pr}}
        if note is not None:
            task["note"] = note
        return task

    def check(self, task):
        state = {"tasks": {"1": task}}
        before = copy.deepcopy(state)
        lock = mock.patch.object(self.tick, "state_lock", autospec=True,
                                 return_value=contextlib.nullcontext())
        with (mock.patch.dict(os.environ, {"FLOWY_RESULT": ""}),
              mock.patch.object(self.tick, "read_state", autospec=True, return_value=state),
              lock as state_lock,
              mock.patch.object(self.tick, "alive", autospec=True, return_value=None) as alive):
            try:
                result = self.tick.check_round(self.feature, "1")
            except self.tick.TickError as exc:
                result = exc
        self.assertEqual(state, before)
        return result, state_lock, alive

    def test_refusal_reasons_leave_task_state_unchanged(self):
        closed_pr = "PR #17 closed unmerged"
        cases = (
            (None, "task 1 is not registered"),
            (self.task(stage="merged"), "task 1 is merged"),
            (self.task(stage="released"), "task 1 is released"),
            (self.task(stage="closed"), "task 1 is closed"),
            (self.task(stage="failed", note=closed_pr), "task 1 is closed: its pull request was closed unmerged"),
            (self.task(runner="model"), "task 1 is not a tick task"),
            ({"stage": "pr-review", "runner": "tick", "attempt": 1}, "task 1 has no active flow"),
            (self.task(step="red"), "the flow of task 1 is red, not done"),
            (self.task(pr=None), "the flow of task 1 has no pull request"),
        )
        for task, reason in cases:
            with self.subTest(task=task):
                result, state_lock, alive = self.check(task)
                self.assertIsInstance(result, self.tick.TickError)
                self.assertIn(reason, str(result))
                state_lock.assert_not_called()
                alive.assert_not_called()

    def test_done_tick_task_returns_replies_when_no_action_is_live(self):
        task = self.task()
        replies = [{"id": "thread-1", "approved": True}]
        path = self.feature / "tasks" / "1" / "pr" / "replies.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(replies))
        result, state_lock, alive = self.check(task)
        self.assertEqual(result, (task, replies))
        state_lock.assert_called_once_with(self.feature)
        alive.assert_called_once_with(self.feature / "tasks" / "1")

    def test_live_action_refuses_before_changing_task_or_replies(self):
        task = self.task()
        state = {"tasks": {"1": task}}
        before = copy.deepcopy(state)
        path = self.feature / "tasks" / "1" / "pr" / "replies.json"
        path.parent.mkdir(parents=True)
        path.write_text("[]")
        sessions = FakeSessionAdapter("branch")
        with (mock.patch.dict(os.environ, {"FLOWY_RESULT": ""}),
              mock.patch.object(self.tick, "read_state", autospec=True, return_value=state),
              mock.patch.object(self.tick, "state_lock", autospec=True,
                                return_value=contextlib.nullcontext()),
              mock.patch.object(self.tick, "alive", autospec=True, side_effect=sessions)):
            with self.assertRaisesRegex(self.tick.TickError, "live launcher or process"):
                self.tick.check_round(self.feature, "1")
        self.assertEqual(state, before)
        self.assertEqual(path.read_text(), "[]")
        self.assertEqual(sessions.calls[0][0], (self.feature / "tasks" / "1",))

    def test_worktree_refusal_keeps_plan_and_replies_unchanged(self):
        task = self.task()
        task["worktree"] = str(self.feature / "tasks" / "1" / "worktree")
        task["branch"] = "flowy/1"
        state = {"tasks": {"1": task}}
        before = copy.deepcopy(state)
        folder = self.feature / "tasks" / "1"
        folder.mkdir(parents=True)
        plan = folder / "0_plan.md"
        plan.write_text("# Plan\n")
        path = comments(folder, pr=task["flow"]["pr"])
        replies = folder / "pr" / "replies.json"
        replies.write_text(json.dumps([{"id": "thread-1", "approved": True}]))
        files_before = (plan.read_bytes(), path.read_bytes(), replies.read_bytes())
        tick = self.tick
        refusal = tick.TickError("worktree has a local change: stray.txt")
        with (mock.patch.dict(os.environ, {"FLOWY_RESULT": ""}),
              mock.patch.object(tick, "sync_feature", autospec=True),
              mock.patch.object(tick, "read_state", autospec=True, return_value=state),
              mock.patch.object(tick, "state_lock", autospec=True,
                                return_value=contextlib.nullcontext()),
              mock.patch.object(tick, "alive", autospec=True, return_value=None),
              mock.patch.object(tick, "update_worktree", autospec=True, side_effect=refusal) as update_worktree,
              mock.patch.object(tick, "must_state", autospec=True) as must_state):
            with self.assertRaisesRegex(tick.TickError, "stray.txt"):
                tick.take_round(self.feature, "1", None, False)
        update_worktree.assert_called_once_with(task["worktree"], task["branch"])
        must_state.assert_not_called()
        self.assertEqual(state, before)
        self.assertEqual((plan.read_bytes(), path.read_bytes(), replies.read_bytes()), files_before)

    def test_worktree_refusal_keeps_plan_and_replies_unchanged(self):
        task = self.task()
        task["worktree"] = str(self.feature / "tasks" / "1" / "worktree")
        task["branch"] = "flowy/1"
        state = {"tasks": {"1": task}}
        before = copy.deepcopy(state)
        folder = self.feature / "tasks" / "1"
        folder.mkdir(parents=True)
        plan = folder / "0_plan.md"
        plan.write_text("# Plan\n")
        path = comments(folder, pr=task["flow"]["pr"])
        replies = folder / "pr" / "replies.json"
        replies.write_text(json.dumps([{"id": "thread-1", "approved": True}]))
        files_before = (plan.read_bytes(), path.read_bytes(), replies.read_bytes())
        tick = self.tick
        refusal = tick.TickError("worktree has a local change: stray.txt")
        with (mock.patch.dict(os.environ, {"FLOWY_RESULT": ""}),
              mock.patch.object(tick, "sync_feature", autospec=True),
              mock.patch.object(tick, "read_state", autospec=True, return_value=state),
              mock.patch.object(tick, "state_lock", autospec=True,
                                return_value=contextlib.nullcontext()),
              mock.patch.object(tick, "alive", autospec=True, return_value=None),
              mock.patch.object(tick, "update_worktree", autospec=True, side_effect=refusal) as update_worktree,
              mock.patch.object(tick, "must_state", autospec=True) as must_state):
            with self.assertRaisesRegex(tick.TickError, "stray.txt"):
                tick.take_round(self.feature, "1", None, False)
        update_worktree.assert_called_once_with(task["worktree"], task["branch"])
        must_state.assert_not_called()
        self.assertEqual(state, before)
        self.assertEqual((plan.read_bytes(), path.read_bytes(), replies.read_bytes()), files_before)


class RoundItemsTest(unittest.TestCase):
    def test_round_items(self):
        tick = load_tick()
        with tempfile.TemporaryDirectory(prefix="flowy-round-items-") as tmp:
            task = Path(tmp)
            path = comments(task)
            for only, expected in ((None, (1, ["C1", "C2"])), ("C1", (1, ["C1"])),
                                   ("C2,C1", (1, ["C2", "C1"]))):
                with self.subTest(f"accepted: {only}, no round yet"):
                    self.assertEqual(tick.round_items(task, only), expected)
            (task / "pr" / "round-1.md").write_text("round 1")
            (task / "pr" / "round-2.md").write_text("round 2")
            (task / "pr" / "notes.md").write_text("not a round file")
            touch(task / "pr" / "round-1.md", 100)
            touch(task / "pr" / "round-2.md", 200)
            touch(path, 300)
            for only, expected in (("C1", (3, ["C1"])), (None, (3, ["C1", "C2"])),
                                   ("C1,C2", (3, ["C1", "C2"]))):
                with self.subTest(f"accepted: {only}, two round files"):
                    self.assertEqual(tick.round_items(task, only), expected)
            refused = (("an id that is not an item", "C1,C9", "C9"),
                       ("a command", "C1; rm", "--only"), ("an id of the wrong shape", "c1", "--only"),
                       ("empty", "", "--only"), ("a trailing comma", "C1,", "--only"))
            for name, only, reason in refused:
                with self.subTest(name):
                    with self.assertRaises(tick.TickError) as caught:
                        tick.round_items(task, only)
                    self.assertIn(reason, str(caught.exception))
            with self.subTest("comments.json of another pull request"):
                self.assertEqual(tick.round_items(task, "C1", 7), (3, ["C1"]))
                with self.assertRaises(tick.TickError) as caught:
                    tick.round_items(task, "C1", 8)
                self.assertIn("PR 7", str(caught.exception))
                self.assertIn("flowy-pr-comments", str(caught.exception))
            with self.subTest("comments.json older than the last round file"):
                touch(path, 50)
                with self.assertRaises(tick.TickError) as caught:
                    tick.round_items(task, "C1")
                self.assertIn("flowy-pr-comments", str(caught.exception))
            with self.subTest("an incomplete read"):
                touch(path, 300)
                comments(task, items=[], complete=False, reason="request-failed")
                touch(path, 300)
                with self.assertRaises(tick.TickError) as caught:
                    tick.round_items(task, None)
                self.assertIn("incomplete", str(caught.exception))
            with self.subTest("no items"):
                comments(task, items=[])
                touch(path, 300)
                with self.assertRaises(tick.TickError):
                    tick.round_items(task, None)
            with self.subTest("no comments.json"):
                path.unlink()
                with self.assertRaises(tick.TickError) as caught:
                    tick.round_items(task, "C1")
                self.assertIn("comments.json", str(caught.exception))
            with self.subTest("an unreadable comments.json"):
                path.write_text("{not json")
                with self.assertRaises(tick.TickError):
                    tick.round_items(task, None)


if __name__ == "__main__":
    unittest.main()
