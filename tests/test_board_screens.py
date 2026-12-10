"""The board's Workspaces and Workspace screens (tui/screens). Needs textual; skipped without it."""
import contextlib
import json
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest import mock

from tests.helpers import ROOT, write

sys.path.insert(0, str(ROOT / "tui"))
import agterm  # noqa: E402
import board_model  # noqa: E402
import board_sync  # noqa: E402

try:
    import textual  # noqa: F401
    from textual.widgets import DataTable, Static
    from textual.widgets._data_table import default_cell_formatter
except ImportError:
    board = None
else:
    import board

EVIL = "[red]x[/] [link=file:///etc] :smile:"
# tags rich's escape leaves alone but Textual's own markup parser would read
SPACED = "[ @click=app.quit]x[/] [ link=file:///etc]y [ WIP ] cost [$5]"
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


def header(app):
    return app.screen.query_one("#header", Static)


def header_text(app):
    return header(app).render().plain


async def until(pilot, condition):
    for _ in range(200):
        if condition():
            return True
        await pilot.pause(0.02)
    return False


@unittest.skipIf(board is None, "textual is not installed")
class SyncHeaderTest(unittest.IsolatedAsyncioTestCase):
    async def test_result_shown_literally_and_cleared(self):
        with workspaces({"alpha": {"a": {"stage": "todo"}}}):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                app = pilot.app
                self.assertIn("not synced yet", header_text(app))
                app.on_sync_result(board_sync.TickResult(changes=["a: " + EVIL], failures=["o/r: " + SPACED],
                                                         warnings=["warn " + EVIL]))
                await settle(pilot)
                for screen in ("WorkspacesScreen", "WorkspaceScreen"):
                    self.assertEqual(screen_name(app), screen)
                    text = header_text(app)
                    self.assertIn("last change: a: " + EVIL, text)
                    self.assertIn("sync failed: o/r: " + SPACED, text)
                    self.assertIn("warn " + EVIL, text)
                    if screen == "WorkspacesScreen":
                        await pilot.press("enter")
                        await settle(pilot)
                app.on_sync_result(board_sync.TickResult())
                await settle(pilot)
                text = header_text(app)
                self.assertNotIn("sync failed", text)
                self.assertNotIn("warn ", text)
                self.assertIn("last change: a: " + EVIL, text)

    async def test_several_warnings_and_failures_stay_visible(self):
        with workspaces({"alpha": {"a": {"stage": "todo"}}}):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                app = pilot.app
                warnings = [f"PR list truncated at 500 (owner/repository-{n})" for n in range(4)]
                app.on_sync_result(board_sync.TickResult(changes=["a: task 1: merged"], warnings=warnings,
                                                         failures=["o/r: timeout", "o/s: timeout"]))
                await settle(pilot)
                head = header(app)
                shown = "".join("".join(s.text for s in head.render_line(y)) for y in range(head.content_size.height))
                for text in ("o/r: timeout", "o/s: timeout", "repository-0", "repository-3"):
                    self.assertIn(text, " ".join(shown.split()))
                self.assertLessEqual(head.size.height, 10)

    async def test_busy_indicator(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def run_tick(features, **kwargs):
            entered.set()
            release.wait(10)
            return board_sync.TickResult()

        with workspaces({"alpha": {"a": {"stage": "todo"}}}), mock.patch.object(board_sync, "run_tick", run_tick):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                app = pilot.app
                self.assertNotIn("syncing", header_text(app))
                app.start_sync()
                self.assertTrue(await until(pilot, lambda: "syncing…" in header_text(app)), header_text(app))
                skipped = app.start_sync()
                self.assertTrue(await until(pilot, lambda: skipped.is_finished))
                self.assertIn("syncing…", header_text(app))
                release.set()
                self.assertTrue(await until(pilot, lambda: "syncing…" not in header_text(app)), header_text(app))
                self.assertIn("synced 0s ago", header_text(app))

    async def test_tick_error_keeps_board_running(self):
        boom = mock.patch.object(agterm, "private_tmpdir", side_effect=OSError("no space left"))
        with workspaces({"alpha": {"a": {"stage": "todo", "github_repo": "owner/repo"}}}), boom, \
                mock.patch.object(board_sync, "token_env", lambda ws, timeout=None: {}):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                app = pilot.app
                app.start_sync()
                self.assertTrue(await until(pilot, lambda: "sync failed: sync: no space left" in header_text(app)),
                                header_text(app))
                self.assertTrue(app.is_running)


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
        for payload in (EVIL, SPACED):
            with self.subTest(payload=payload):
                spec = {"alpha": {"evil": {"stage": "in-progress", "title": payload, "note": "[/]",
                                           "needs": [need("[/] " + payload)]}}}
                with workspaces(spec):
                    async with board.Board().run_test() as pilot:
                        await settle(pilot)
                        app = pilot.app
                        side = app.screen.query_one("#side", Static).render()
                        self.assertIn("[/] " + payload, side.plain)
                        await pilot.press("enter")
                        await settle(pilot)
                        self.assertEqual(screen_name(app), "WorkspaceScreen")
                        title = cell(app, "f:evil", FEATURE)
                        self.assertEqual(title.plain, payload)
                        await highlight(pilot, "f:evil")
                        detail = app.screen.query_one("#detail", Static).render()
                        self.assertIn("[/] " + payload, detail.plain)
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

    async def test_refresh_while_pushed_screen_composes(self):
        with workspaces({"alpha": {"a-feat": {}}}):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                app = pilot.app
                app.screen.action_open()
                app.refresh_screens()  # a load that lands before the pushed screen has composed
                await settle(pilot)
                self.assertEqual(screen_name(app), "WorkspaceScreen")
                self.assertIn("f:a-feat", keys(app))

    async def test_needs_filter_counts_failed_blocked_and_stalled_tasks(self):
        spec = {"alpha": {"quiet": {}}}
        for stage in ("failed", "blocked", "stalled"):
            spec[f"ws-{stage}"] = {f"{stage}-feat": {"stage": "in-progress", "tasks": {"3": {"stage": stage}}}}
        with workspaces(spec):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                app = pilot.app
                await pilot.press("exclamation_mark")
                await settle(pilot)
                self.assertEqual(first_column(app), ["ws-blocked", "ws-failed", "ws-stalled"])
                for stage in ("blocked", "failed", "stalled"):
                    await highlight(pilot, f"ws-{stage}")
                    side = app.screen.query_one("#side", Static).render().plain
                    self.assertIn(f"{stage}-feat (task 3)", side)
                    self.assertNotIn("nothing", side)

    async def test_released_toggle_leaves_inbox_unchanged(self):
        spec = {"alpha": {"shipped": {"stage": "released", "needs": [need("old question")],
                                      "tasks": {"1": {"stage": "failed"}}}}}
        with workspaces(spec):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                app = pilot.app
                await pilot.press("h")
                await settle(pilot)
                self.assertIn("inbox 0", app.screen.query_one("#header", Static).render().plain)
                side = app.screen.query_one("#side", Static).render().plain
                self.assertNotIn("old question", side)
                self.assertNotIn("shipped", side)
                await pilot.press("exclamation_mark")
                await settle(pilot)
                self.assertEqual(first_column(app), [])

    async def test_jump_without_agterm(self):
        spec = {"alpha": {"f": {"orchestrator": {"session": "abc"}}}}
        with workspaces(spec), mock.patch.object(agterm, "has_agterm", return_value=False), \
                mock.patch.object(agterm, "jump") as jump:
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                await pilot.press("enter")
                await settle(pilot)
                for key in ("j", "f"):
                    pilot.app.clear_notifications()
                    await pilot.press(key)
                    await settle(pilot)
                    self.assertEqual([n.message for n in pilot.app._notifications], ["needs agterm"])
                jump.assert_not_called()

    async def test_detail_shows_live_orchestrator_status(self):
        def running(*args):
            if args[:2] == ("window", "list"):
                return {"result": {"windows": []}}
            session = {"id": "abc", "status": "active", "foreground": ["claude"]}
            return {"result": {"tree": {"workspaces": [{"sessions": [session]}]}}}

        spec = {"alpha": {"f": {"orchestrator": {"session": "abc", "pane": "1"}}}}
        with workspaces(spec, agterm_fn=running):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                await pilot.press("enter")
                await settle(pilot)
                detail = pilot.app.screen.query_one("#detail", Static).render().plain
                self.assertIn("orchestrator: \u25b6 running", detail)

    async def test_exited_session_in_partial_snapshot_is_closed(self):
        def partial(*args):
            if args[:2] == ("window", "list"):
                return {"result": {"windows": [{"id": "w1", "open": True}, {"id": "w2", "open": True}]}}
            if "w2" in args:
                return None
            session = {"id": "abc", "commandWait": True, "foreground": []}
            return {"result": {"tree": {"workspaces": [{"sessions": [session]}]}}}

        spec = {"alpha": {"gone": {"orchestrator": {"session": "abc"}},
                          "unseen": {"orchestrator": {"session": "def"}}}}
        with workspaces(spec, agterm_fn=partial):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                await pilot.press("enter")
                await settle(pilot)
                self.assertIn("closed", cell(pilot.app, "f:gone", SESSION).plain)
                self.assertEqual(cell(pilot.app, "f:unseen", SESSION).plain, "-")

    async def test_group_headings_are_not_selectable(self):
        spec = {"alpha": {"stuck": {"stage": "in-progress", "needs": [need()]},
                          "proc": {"stage": "in-progress"}}}
        with workspaces(spec):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                app = pilot.app
                await pilot.press("enter")
                await settle(pilot)

                def selected():
                    return app.screen.current_key()

                self.assertEqual(selected(), "f:stuck")
                for key, expected in (("up", "f:stuck"), ("down", "f:proc"), ("down", "f:proc"),
                                      ("up", "f:stuck"), ("pagedown", "f:proc"), ("pageup", "f:stuck"),
                                      ("ctrl+end", "f:proc"), ("ctrl+home", "f:stuck")):
                    await pilot.press(key)
                    self.assertEqual(selected(), expected, key)
                app.clear_notifications()
                # y 0 is the column header, y 3 the PROCESSING heading, y 4 its feature
                for _ in range(2):
                    await pilot.click(DataTable, offset=(2, 3))
                    await settle(pilot)
                    self.assertEqual(selected(), "f:stuck")
                self.assertEqual(list(app._notifications), [])
                await pilot.click(DataTable, offset=(2, 4))
                await settle(pilot)
                self.assertEqual(selected(), "f:proc")
                await pilot.press("g")
                await settle(pilot)
                self.assertEqual(selected(), "f:proc")


if __name__ == "__main__":
    unittest.main()
