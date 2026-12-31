"""The Workspace screen's order: newest creation first (AC-5)."""
import shutil
import unittest
from datetime import datetime, timedelta, timezone

from tests.board_case import BoardCase, board
from tests.helpers import write
from tests.test_board_screens import (STAGE, cell, highlight, keys, need, screen_name, settle, static_text,
                                      workspaces)
from tests.state_helper import write_state

# one instant, written naive (local time), with a foreign offset and as UTC "Z"
INSTANT = datetime(2026, 3, 10, 12, 0)
AWARE = INSTANT.astimezone()


def offset(moment, hours=5):
    return moment.astimezone(timezone(timedelta(hours=hours))).isoformat()


def zulu(moment):
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


SPEC = {
    # an old feature updated just now stays at its creation place
    "old-updated": {"stage": "in-progress", "created": "2025-01-01T00:00:00Z", "updated": "2026-12-19T00:00:00Z"},
    "newest": {"stage": "todo", "created": "2026-06-01T00:00:00Z"},
    # equal instants in three notations: ties go by name
    "tie-c": {"stage": "planning", "created": zulu(AWARE)},
    "tie-a": {"stage": "decomposition", "created": INSTANT.isoformat()},
    "tie-b": {"stage": "release-ready", "created": offset(AWARE)},
    # one minute either side of the instant, in the other notations
    "after-tie": {"stage": "in-progress", "created": offset(AWARE + timedelta(minutes=1), hours=-7),
                  "needs": [need()]},
    "before-tie": {"stage": "todo", "created": (INSTANT - timedelta(minutes=1)).isoformat()},
    "shipped": {"stage": "released", "created": "2026-07-01T00:00:00Z"},
    "dropped": {"stage": "closed", "created": "2025-06-01T00:00:00Z"},
    "undated-d": {"stage": "todo"},
    "undated-b": {"stage": "todo", "created": "yesterday"},
    "undated-c": {"stage": "todo", "created": 20260101},
    "undated-a": {"stage": "todo", "created": None},
}
# one section per stage in stage order, newest first inside each
VISIBLE = ["g:todo", "f:newest", "f:before-tie", "f:undated-a", "f:undated-b", "f:undated-c", "f:undated-d",
           "g:planning", "f:tie-c", "g:decomposition", "f:tie-a", "g:in-progress", "f:after-tie", "f:old-updated",
           "g:release-ready", "f:tie-b"]
ALL = [*VISIBLE, "g:released", "f:shipped", "g:closed", "f:dropped"]


def rows(names):
    return [f"f:{name}" for name in names]


@unittest.skipIf(board is None, "textual is not installed")
class OrderTest(BoardCase):
    async def test_workspace_creation_order(self):
        with workspaces({"alpha": SPEC}):
            async with board.Board().run_test(size=(160, 40)) as pilot:
                await settle(pilot)
                app = pilot.app
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(screen_name(app), "WorkspaceScreen")
                self.assertEqual(keys(app), VISIBLE)
                self.assertEqual(app.screen.current_key(), "f:newest")
                for name, stage in (("newest", "To Do"), ("after-tie", "In progress"), ("tie-b", "Release Ready")):
                    self.assertEqual(cell(app, f"f:{name}", STAGE).plain, stage, name)
                self.assertIn("●", cell(app, "f:after-tie", 0).plain)
                self.assertNotIn("●", cell(app, "f:newest", 0).plain)
                await pilot.press("h")
                await pilot.pause()
                self.assertEqual(keys(app), ALL)
                self.assertEqual(cell(app, "f:shipped", STAGE).plain, "Released")
                self.assertEqual(cell(app, "f:dropped", STAGE).plain, "Closed")
                # hiding the selected released feature selects the first visible one
                await highlight(pilot, "f:shipped")
                await pilot.press("h")
                await pilot.pause()
                self.assertEqual(keys(app), VISIBLE)
                self.assertEqual(app.screen.current_key(), "f:newest")

    async def test_workspace_refresh_selection(self):
        spec = {"alpha": {"first": {"created": "2026-01-01T00:00:00Z"},
                          "second": {"created": "2026-02-01T00:00:00Z"}}}
        with workspaces(spec) as root:
            async with board.Board().run_test(size=(160, 40)) as pilot:
                await settle(pilot)
                app = pilot.app
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(keys(app), ["g:todo", *rows(["second", "first"])])
                await highlight(pilot, "f:first")
                write_state(root / "alpha/features/third",
                            {"feature": "third", "stage": "todo", "created": "2026-03-01T00:00:00Z"})
                await pilot.press("g")
                await settle(pilot)
                self.assertEqual(keys(app), ["g:todo", *rows(["third", "second", "first"])])
                self.assertEqual(app.screen.current_key(), "f:first")
                self.assertNotIn("No features yet", static_text(app))
                # the selected feature moves to another section and stays selected
                write_state(root / "alpha/features/first",
                            {"feature": "first", "stage": "in-progress", "created": "2026-01-01T00:00:00Z"})
                await pilot.press("g")
                await settle(pilot)
                self.assertEqual(keys(app), ["g:todo", "f:third", "f:second", "g:in-progress", "f:first"])
                self.assertEqual(app.screen.current_key(), "f:first")
                shutil.rmtree(root / "alpha" / "features")
                await pilot.press("g")
                await settle(pilot)
                self.assertEqual(keys(app), [])
                self.assertIn("No features yet. flowy-feature creates them in workspaces/alpha/features",
                              static_text(app))


if __name__ == "__main__":
    unittest.main()
