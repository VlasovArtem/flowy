"""The Task screen's dependency lists: blocked-by and blocks, clickable, Esc back (tui/screens/task.py)."""
import sys
import unittest

from tests.board_case import BoardCase
from tests.helpers import ROOT
from tests.test_board_screens import open_task, screen_text, settle, workspaces

sys.path.insert(0, str(ROOT / "tui"))

try:
    import textual  # noqa: F401
except ImportError:
    board = None
else:
    import board
    from textual.widgets import OptionList, Static
    from screens.task import TaskScreen


def spec(tasks):
    return {"alpha": {"feat": {"tasks": tasks}}}


CHAIN = {"1": {"stage": "merged", "title": "first task"},
         "2": {"stage": "implementation", "title": "second task", "depends": [1]},
         "3": {"stage": "todo", "title": "third task", "depends": [2]}}


def task_screen(app):
    screen = app.screen
    assert isinstance(screen, TaskScreen), type(screen).__name__
    return screen


def prompts(app):
    deps = app.screen.query_one("#deps", OptionList)
    return [str(deps.get_option_at_index(i).prompt) for i in range(deps.option_count)]


def deps_text(app):
    return app.screen.query_one("#deps_text", Static).render().plain


@unittest.skipIf(board is None, "textual is not installed")
class TaskDepsTest(BoardCase):
    async def test_lists_blocked_by_and_blocks(self):
        with workspaces(spec(CHAIN)):
            async with board.Board().run_test(size=(140, 50)) as pilot:
                await open_task(pilot, "2")
                await settle(pilot)
                text = screen_text(pilot.app)
                for expected in ("Blocked by", "#1", "first task", "Merged", "Blocks", "#3"):
                    self.assertIn(expected, text)
                self.assertEqual(len(prompts(pilot.app)), 2)
                self.assertIn("Blocked by #1 first task Merged", prompts(pilot.app)[0])
                self.assertIn("Blocks #3 third task To Do", prompts(pilot.app)[1])

    async def test_enter_opens_other_task_and_escape_returns(self):
        with workspaces(spec(CHAIN)):
            async with board.Board().run_test(size=(140, 50)) as pilot:
                await open_task(pilot, "2")
                await settle(pilot)
                self.assertEqual(task_screen(pilot.app).n, "2")
                deps = pilot.app.screen.query_one("#deps", OptionList)
                deps.focus()
                deps.highlighted = 0
                await pilot.pause()
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(task_screen(pilot.app).n, "1")
                await pilot.press("escape")
                await pilot.pause()
                self.assertEqual(task_screen(pilot.app).n, "2")

    async def test_click_opens_other_task(self):
        with workspaces(spec(CHAIN)):
            async with board.Board().run_test(size=(140, 50)) as pilot:
                await open_task(pilot, "2")
                await settle(pilot)
                await pilot.click("#deps", offset=(3, 1))
                await pilot.pause()
                self.assertEqual(task_screen(pilot.app).n, "1")

    async def test_no_dependencies_shows_none(self):
        with workspaces(spec({"1": {"stage": "todo", "title": "alone"}})):
            async with board.Board().run_test(size=(140, 50)) as pilot:
                await open_task(pilot, "1")
                await settle(pilot)
                text = deps_text(pilot.app)
                self.assertIn("Blocked by: none", text)
                self.assertIn("Blocks: none", text)
                self.assertEqual(pilot.app.screen.query_one("#deps", OptionList).option_count, 0)

    async def test_unresolved_entry_not_clickable(self):
        tasks = {"2": {"stage": "todo", "title": "orphan", "depends": [9]}}
        with workspaces(spec(tasks)):
            async with board.Board().run_test(size=(140, 50)) as pilot:
                await open_task(pilot, "2")
                await settle(pilot)
                self.assertIn("9 (unresolved)", deps_text(pilot.app))
                self.assertEqual(prompts(pilot.app), [])
                deps = pilot.app.screen.query_one("#deps", OptionList)
                deps.focus()
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(task_screen(pilot.app).n, "2")

    async def test_highlight_survives_refresh(self):
        with workspaces(spec(CHAIN)):
            async with board.Board().run_test(size=(140, 50)) as pilot:
                await open_task(pilot, "2")
                await settle(pilot)
                deps = pilot.app.screen.query_one("#deps", OptionList)
                deps.focus()
                deps.highlighted = 1
                await pilot.pause()
                pilot.app.refresh_screens()
                await settle(pilot)
                self.assertEqual(pilot.app.screen.query_one("#deps", OptionList).highlighted, 1)
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(task_screen(pilot.app).n, "3")
