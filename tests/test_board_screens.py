"""The board's Workspaces and Workspace screens (tui/screens). Needs textual; skipped without it."""
import contextlib
import json
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import ROOT, write

sys.path.insert(0, str(ROOT / "tui"))
import agterm  # noqa: E402
import board_model  # noqa: E402

try:
    import textual  # noqa: F401
    from textual.widgets import DataTable, Static
    from textual.widgets._data_table import default_cell_formatter
except ImportError:
    board = None
else:
    import board

EVIL = "[red]x[/] [link=file:///etc] :smile:"
# column indexes of the Workspace screen
FEATURE, STAGE, TASKS, LINK, SESSION, COST = range(6)


def fake_yq(path, expr):
    if "tracker" in expr:
        return "github"
    if "github" in expr:
        return "owner/repo"
    return "/src/repo" if expr.startswith(".repo") else ""


def empty_agterm(*args):
    """A complete snapshot with no sessions: every registered session is dead."""
    if args[:2] == ("window", "list"):
        return {"result": {"windows": []}}
    return {"result": {"tree": {"workspaces": []}}}


def need(text="a question", task=None):
    return {"id": "n", "text": text, "task": task}


@contextlib.contextmanager
def workspaces(spec, agterm_fn=empty_agterm):
    """spec: {workspace: {feature: state fields}}, written to a temp dir the model reads."""
    with tempfile.TemporaryDirectory() as tmp:
        root = pathlib.Path(tmp)
        for ws, features in spec.items():
            write(root, f"{ws}/flowy.yaml", "repo: /src/repo\n")
            for name, fields in features.items():
                state = {"feature": name, "stage": "todo", "tasks": {}, "needs": [], **fields}
                write(root, f"{ws}/features/{name}/state.json", json.dumps(state))
        with mock.patch.object(board_model, "WORKSPACES", root), \
                mock.patch.object(board_model, "_yq", fake_yq), \
                mock.patch.object(agterm, "agterm", agterm_fn):
            yield root


async def settle(pilot):
    await pilot.pause()
    await pilot.app.workers.wait_for_complete()
    await pilot.pause()


def rendered(cell):
    """The cell as the DataTable draws it."""
    return default_cell_formatter(cell)


def table(app):
    return app.screen.query_one(DataTable)


def keys(app):
    return [row.key.value for row in table(app).ordered_rows]


def first_column(app):
    t = table(app)
    return [rendered(t.get_row_at(i)[0]).plain for i in range(t.row_count)]


def cell(app, key, column):
    return rendered(table(app).get_row(key)[column])


async def highlight(pilot, key):
    t = table(pilot.app)
    t.move_cursor(row=t.get_row_index(key))
    await pilot.pause()


def screen_name(app):
    return type(app.screen).__name__


@unittest.skipIf(board is None, "textual is not installed")
class ScreensTest(unittest.IsolatedAsyncioTestCase):
    async def test_workspaces_screen_enter_opens_workspace(self):
        spec = {"alpha": {"a-feat": {"stage": "planning"}}, "beta": {"b-feat": {"stage": "todo"}}}
        with workspaces(spec):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                app = pilot.app
                self.assertEqual(screen_name(app), "WorkspacesScreen")
                self.assertEqual(first_column(app), ["alpha", "beta"])
                # Blocked, Processing, Open, Ready
                self.assertEqual([rendered(c).plain for c in table(app).get_row_at(0)[1:5]], ["0", "1", "0", "0"])
                await pilot.press("enter")
                await settle(pilot)
                self.assertEqual(screen_name(app), "WorkspaceScreen")
                self.assertIn("f:a-feat", keys(app))
                self.assertNotIn("f:b-feat", keys(app))

    async def test_workspaces_needs_filter(self):
        spec = {"alpha": {"quiet": {"stage": "todo"},
                          "done-need": {"needs": [need(task="1")], "tasks": {"1": {"stage": "closed"}}}},
                "beta": {"asks": {"stage": "in-progress", "needs": [need("pick a database")]}}}
        with workspaces(spec):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                app = pilot.app
                self.assertEqual(first_column(app), ["alpha", "beta"])
                await pilot.press("exclamation_mark")
                await settle(pilot)
                self.assertEqual(first_column(app), ["beta"])
                self.assertIn("pick a database", app.screen.query_one("#side", Static).render().plain)
                await pilot.press("exclamation_mark")
                await settle(pilot)
                self.assertEqual(first_column(app), ["alpha", "beta"])

    async def test_workspace_screen_groups_and_hidden(self):
        tasks = {"1": {"stage": "merged"}, "2": {"stage": "released"}, "3": {"stage": "todo"},
                 "4": {"stage": "release-ready"}}
        spec = {"alpha": {
            "ready": {"stage": "release-ready"},
            "open": {"stage": "todo", "needs": [need(task="1")], "tasks": {"1": {"stage": "closed"}}},
            "proc": {"stage": "in-progress", "tasks": tasks},
            "stuck": {"stage": "in-progress", "needs": [need()]},
            "shipped": {"stage": "released"},
            "dropped": {"stage": "closed"},
        }}
        with workspaces(spec):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                app = pilot.app
                await pilot.press("enter")
                await settle(pilot)
                self.assertEqual(keys(app), ["g:blocked", "f:stuck", "g:processing", "f:proc",
                                             "g:open", "f:open", "g:ready", "f:ready"])
                self.assertTrue(cell(app, "g:blocked", FEATURE).plain.startswith("BLOCKED (1)"))
                for group in ("processing", "open", "ready"):
                    self.assertTrue(cell(app, f"g:{group}", FEATURE).plain.startswith(group.upper()))
                self.assertEqual(cell(app, "f:proc", TASKS).plain, "2/4")
                await pilot.press("h")
                await settle(pilot)
                self.assertLessEqual({"f:shipped", "f:dropped"}, set(keys(app)))
                await pilot.press("h")
                await settle(pilot)
                self.assertFalse({"f:shipped", "f:dropped"} & set(keys(app)))
                await pilot.press("escape")
                await settle(pilot)
                self.assertEqual(screen_name(app), "WorkspacesScreen")

    async def test_stale_marker_kept(self):
        def task(stage):
            return {"1": {"stage": stage, "session": "dead-session", "updated": "2020-01-01T00:00:00"}}

        spec = {"alpha": {"old": {"stage": "in-progress", "tasks": task("implementation")},
                          "fine": {"stage": "in-progress", "tasks": task("pr-review")}}}
        with workspaces(spec):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                await pilot.press("enter")
                await settle(pilot)
                self.assertIn("stale?", cell(pilot.app, "f:old", STAGE).plain)
                self.assertNotIn("stale?", cell(pilot.app, "f:fine", STAGE).plain)

    async def test_screens_render_hostile_title(self):
        spec = {"alpha": {"evil": {"stage": "in-progress", "title": EVIL, "note": "[/]",
                                   "needs": [need("[/] " + EVIL)]}}}
        with workspaces(spec):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                app = pilot.app
                side = app.screen.query_one("#side", Static).render()
                self.assertIn("[/] " + EVIL, side.plain)
                await pilot.press("enter")
                await settle(pilot)
                self.assertEqual(screen_name(app), "WorkspaceScreen")
                title = cell(app, "f:evil", FEATURE)
                self.assertEqual(title.plain, EVIL)
                await highlight(pilot, "f:evil")
                detail = app.screen.query_one("#detail", Static).render()
                self.assertIn("[/] " + EVIL, detail.plain)
                for content in (side, title, detail):
                    for span in content.spans:
                        self.assertNotIn("file://", str(span.style))

    async def test_warning_renders_literally(self):
        spec = {"alpha": {"evil": {"feature": EVIL, "title": EVIL, "stage": "in-progress",
                                   "orchestrator": {"session": "dead-session"}}}}
        with workspaces(spec), mock.patch.object(agterm, "has_agterm", return_value=True):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                app = pilot.app
                await pilot.press("enter")
                await settle(pilot)
                await highlight(pilot, f"f:{EVIL}")
                await pilot.press("j")
                await settle(pilot)
                note = list(app._notifications)[-1]
                self.assertFalse(note.markup)
                self.assertIn(EVIL, note.message)
                self.assertIn("closed", note.message)

    async def test_screens_without_agterm(self):
        spec = {"alpha": {"f": {"stage": "in-progress", "orchestrator": {"session": "abc", "status": "active"},
                                "tasks": {"1": {"stage": "implementation", "session": "abc",
                                                "updated": "2020-01-01T00:00:00"}}}}}
        with workspaces(spec, agterm_fn=lambda *args: None):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                app = pilot.app
                self.assertEqual(screen_name(app), "WorkspacesScreen")
                self.assertEqual(first_column(app), ["alpha"])
                await pilot.press("enter")
                await settle(pilot)
                self.assertEqual(screen_name(app), "WorkspaceScreen")
                self.assertEqual(cell(app, "f:f", SESSION).plain, "-")
                self.assertNotIn("stale?", cell(app, "f:f", STAGE).plain)


if __name__ == "__main__":
    unittest.main()
