"""The board App (tui/board.py): untrusted text renders literally, hidden stages. Needs textual; skipped without it."""
import pathlib
import sys
import unittest
from unittest import mock

from tests.helpers import ROOT

sys.path.insert(0, str(ROOT / "tui"))

try:
    import textual  # noqa: F401
    from textual.widgets import DataTable, Static
except ImportError:
    board = None
else:
    import board

EVIL = "[ @click=app.quit]x[/] [ link=file:///etc]y [ WIP ] cost [$5] :smile:"


def feature(name, stage, needs=(), tasks=None, **extra):
    return {"feature": name, "stage": stage, "needs": list(needs), "tasks": tasks or {}, "_ws": "w",
            "_dir": pathlib.Path("/nonexistent") / name, "_cost": 0.0, **extra}


@unittest.skipIf(board is None, "textual is not installed")
class BoardAppTest(unittest.IsolatedAsyncioTestCase):
    def patches(self, features):
        return (mock.patch.object(board, "load_features", return_value=features),
                mock.patch.object(board.agterm, "live_snapshot", return_value=({}, False)))

    async def test_untrusted_text_renders_literally(self):
        st = feature("f", "in-progress", needs=[{"id": "n", "text": EVIL, "task": None}], ticket=EVIL)
        loads, snap = self.patches([st])
        with loads, snap:
            app = board.Board()
            async with app.run_test() as pilot:
                await pilot.pause()
                content = app.query_one("#detail", Static).render()
                self.assertEqual(content.plain.count(EVIL), 2)
                for span in content.spans:
                    style = str(span.style)
                    self.assertNotIn("click", style)
                    self.assertNotIn("file://", style)
                app.jump(None, EVIL)
                await pilot.pause()
                note = list(app._notifications)[-1]
                self.assertFalse(note.markup)
                self.assertEqual(note.message, f"{EVIL} has no session yet")

    async def test_hidden_stages_and_merged_tasks(self):
        tasks = {"1": {"stage": "merged"}, "2": {"stage": "released"}, "3": {"stage": "todo"}}
        closed_need = {"id": "n", "text": "q", "task": "1"}
        features = [feature("live", "in-progress", tasks=tasks),
                    feature("done", "closed"), feature("out", "released"),
                    feature("quiet", "in-progress", needs=[closed_need], tasks={"1": {"stage": "closed"}})]
        loads, snap = self.patches(features)
        with loads, snap:
            app = board.Board()
            async with app.run_test() as pilot:
                await pilot.pause()
                t = app.query_one(DataTable)
                self.assertEqual(set(app.rows), {"f:live", "f:quiet"})
                self.assertEqual(t.get_row("f:live")[3], "2/3 tasks")
                self.assertEqual(t.get_row("f:quiet")[0], " ")
                self.assertEqual(t.get_row("f:quiet")[6], "")
                self.assertIn("0 need you", app.sub_title)
                app.action_toggle_released()
                self.assertEqual(set(app.rows), {"f:live", "f:quiet", "f:done", "f:out"})


if __name__ == "__main__":
    unittest.main()
