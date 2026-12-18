"""The Task screen's worktree fact and the "clear worktree" action (tui/screens/task.py)."""
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests.board_case import BoardCase
from tests.helpers import ROOT
from tests.test_board_screens import notes, open_task, settle, workspaces

sys.path.insert(0, str(ROOT / "tui"))

try:
    import textual  # noqa: F401
except ImportError:
    board = None
else:
    import board
    from textual.widgets import Static
    from screens.confirm import ConfirmDialog
    from screens.task import TaskScreen


def spec(task):
    return {"alpha": {"feat": {"tasks": {"1": {"title": "first task", **task}}}}}


def worktree_row(app):
    """The facts box from the "worktree" label on (a long path wraps onto further lines)."""
    text = app.screen.query_one("#facts", Static).render().plain
    lines = text.splitlines()
    start = next((i for i, line in enumerate(lines) if line.startswith("worktree")), None)
    assert start is not None, f"no worktree row in:\n{text}"
    return "\n".join(lines[start:])


@unittest.skipIf(board is None, "textual is not installed")
class WorktreeFactsTest(BoardCase):
    async def test_shows_path_and_exists(self):
        with tempfile.TemporaryDirectory() as tree, workspaces(spec({"stage": "merged", "worktree": tree})):
            async with board.Board().run_test(size=(200, 50)) as pilot:
                await open_task(pilot)
                await settle(pilot)
                row = worktree_row(pilot.app).replace("\n", "")  # undo wrapping
                self.assertIn(tree, row)
                self.assertIn("exists", row)
                self.assertNotIn("missing", row)

    async def test_none_recorded_shows_dash(self):
        with workspaces(spec({"stage": "merged"})):
            async with board.Board().run_test(size=(140, 50)) as pilot:
                await open_task(pilot)
                await settle(pilot)
                self.assertEqual(worktree_row(pilot.app).split()[:2], ["worktree", "-"])


@unittest.skipIf(board is None, "textual is not installed")
class ClearActionTest(BoardCase):
    def fake_script(self):
        """Fail every clear-worktree run as dirty, recording its argv; other commands run for real."""
        calls, real = [], subprocess.run

        def run(cmd, *args, **kwargs):
            if "clear-worktree" not in cmd:
                return real(cmd, *args, **kwargs)
            calls.append([str(c) for c in cmd])
            return subprocess.CompletedProcess(cmd, 1, "CLEAR-BLOCKED dirty worktree\n", "")

        patcher = mock.patch.object(subprocess, "run", run)
        patcher.start()
        self.addCleanup(patcher.stop)
        return calls

    async def test_declined_force_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tree, workspaces(spec({"stage": "merged", "worktree": tree})) as root:
            state = root / "alpha" / "features" / "feat" / "state.json"
            before = state.read_text()
            calls = self.fake_script()
            async with board.Board().run_test(size=(140, 50)) as pilot:
                await open_task(pilot)
                await settle(pilot)
                await pilot.press("w")
                await pilot.pause()
                self.assertIsInstance(pilot.app.screen, ConfirmDialog)
                self.assertEqual(calls, [])
                await pilot.click("#confirm")
                await settle(pilot)
                self.assertIsInstance(pilot.app.screen, ConfirmDialog)  # "force remove?"
                await pilot.click("#cancel")
                await settle(pilot)
                self.assertIsInstance(pilot.app.screen, TaskScreen)
            self.assertEqual(len(calls), 1, calls)
            self.assertIn("--task-dir", calls[0])
            self.assertNotIn("--force", calls[0])
            self.assertEqual(state.read_text(), before)

    async def test_action_refused_for_running_stage(self):
        with tempfile.TemporaryDirectory() as tree, \
                workspaces(spec({"stage": "implementation", "worktree": tree})):
            calls = self.fake_script()
            async with board.Board().run_test(size=(140, 50)) as pilot:
                await open_task(pilot)
                await settle(pilot)
                await pilot.press("w")
                await settle(pilot)
                self.assertIsInstance(pilot.app.screen, TaskScreen)
                self.assertTrue(any("implementation" in n for n in notes(pilot.app)), notes(pilot.app))
            self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
