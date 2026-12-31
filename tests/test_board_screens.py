"""The board's Workspaces and Workspace screens (tui/screens). Needs textual; skipped without it."""
import contextlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from rich.cells import cell_len

from tests.board_case import BoardCase, write_workspaces
from tests.helpers import ROOT, write
from tests.state_helper import read_state, write_state

sys.path.insert(0, str(ROOT / "tui"))
import agterm  # noqa: E402
import board_links  # noqa: E402
import board_model  # noqa: E402
import board_sync  # noqa: E402

try:
    import textual  # noqa: F401
    from rich.style import Style
    from textual.widgets import Button, DataTable, Footer, Input, RadioButton, Static, Switch
    from textual.widgets._data_table import default_cell_formatter
    from textual.widgets._footer import FooterKey
    from textual.errors import NoWidget
except ImportError:
    board = None
else:
    import board
    from screens.answer import AnswerForm
    from screens.inbox import ITEM_WIDTH
    from task_header import TaskHeader

EVIL = "[red]x[/] [link=file:///etc] :smile:"
# tags rich's escape leaves alone but Textual's own markup parser would read
SPACED = "[ @click=app.quit]x[/] [ link=file:///etc]y [ WIP ] cost [$5]"
# column indexes of the Workspace screen
FEATURE, STAGE, TASKS, LINK, SESSION, COST = range(1, 7)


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
    with tempfile.TemporaryDirectory() as tmp, \
            mock.patch.dict(os.environ, {"HOME": tempfile.mkdtemp(prefix="flowy-home-")}):  # one device for fixture and reader
        root = pathlib.Path(tmp)
        write_workspaces(root, spec)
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


def workspace_names(app):
    return keys(app)  # the drawn name is shortened on a narrow terminal


def cell(app, key, column):
    return rendered(table(app).get_row(key)[column])


async def highlight(pilot, key):
    t = table(pilot.app)
    t.move_cursor(row=t.get_row_index(key))
    await pilot.pause()


def screen_name(app):
    return type(app.screen).__name__


def header(app):
    return app.screen.query_one("#header")


def header_statics(app):
    return [w for w in header(app).walk_children(with_self=True) if isinstance(w, Static) and w.display]


def header_text(app):
    return "\n".join(w.render().plain for w in header_statics(app))


def region_text(app, region):
    """What the terminal shows in the screen rows of the region."""
    strips = app.screen._compositor.render_strips()
    return "\n".join(strips[y].crop(region.x, region.right).text for y in range(region.y, region.bottom))


def screen_text(app):
    """What the terminal shows."""
    return region_text(app, app.screen.region)


def statics_saying(app, text):
    return [w for w in app.screen.query(Static) if w.render().plain.strip() == text]


async def until(pilot, condition):
    for _ in range(800):
        if condition():
            return True
        await pilot.pause(0.005)
    return False


def row_texts(app):
    t = table(app)
    return [" ".join(rendered(c).plain for c in t.get_row_at(i)) for i in range(t.row_count)]


def static_text(app):
    return "\n".join(w.render().plain for w in app.screen.query(Static))


def notes(app):
    return [n.message for n in app._notifications]


async def open_feature(pilot, name="feat"):
    """Workspaces -> the first workspace -> the feature's screen."""
    await settle(pilot)
    await pilot.press("enter")
    await pilot.pause()
    await highlight(pilot, f"f:{name}")
    await pilot.press("enter")
    await pilot.pause()


async def open_task(pilot, n="1"):
    await open_feature(pilot)
    await highlight(pilot, f"t:{n}")
    await pilot.press("enter")
    await pilot.pause()


ADDR = "ASKER-1:left"


def board_need(nid="q1", text="keep deleted rows?", **extra):
    return {"id": nid, "text": text, "task": None, "reply": "board", "to": ADDR,
            "since": "2026-01-02T10:00:00", **extra}


def plan_need():
    return board_need("approve-plan", "approve the plan", kind="plan-review")


def state_result(stdout="", code=0, stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


async def open_inbox(pilot):
    """Workspaces -> the first workspace's inbox."""
    await settle(pilot)
    await pilot.press("i")
    await pilot.pause()


async def open_row(pilot, key):
    await highlight(pilot, key)
    await pilot.press("enter")
    await pilot.pause()


def forms(app):
    return list(app.screen.query(AnswerForm))


def form_has_focus(app):
    return app.focused is not None and any(isinstance(w, AnswerForm) for w in app.focused.ancestors_with_self)


def radio_labels(app):
    return [b.label.plain for b in app.screen.query(RadioButton)]


def pressed_label(app):
    return next((b.label.plain for b in app.screen.query(RadioButton) if b.value), None)


def row_lines(app, key):
    """The text lines of an Inbox row, all its cells joined."""
    return "\n".join(rendered(c).plain for c in table(app).get_row(key)).split("\n")


def input_value(app, selector):
    return app.screen.query_one(selector, Input).value


def edit_state(fdir, change):
    path = pathlib.Path(fdir) / "state.json"
    state = read_state(pathlib.Path(fdir))
    change(state)
    write_state(pathlib.Path(fdir), state)


async def refresh(pilot):
    pilot.app.action_refresh()
    await settle(pilot)


def choose(app, label):
    """Select the dialog's radio button with this label."""
    button = next((b for b in app.screen.query(RadioButton) if b.label.plain == label), None)
    assert button is not None, [b.label.plain for b in app.screen.query(RadioButton)]
    button.value = True


@contextlib.contextmanager
def sending(state=None, delivered=True, has=True):
    """Patch flowy-state and delivery; yields the mocks, which record their order and threads in .log."""
    log = []

    def run_state(fdir, *args, **kwargs):
        log.append(("state", threading.current_thread()))
        return state or state_result("ok\n")

    def deliver(st, text, **kwargs):
        log.append(("deliver", threading.current_thread()))
        return delivered

    with mock.patch.object(agterm, "has_agterm", return_value=has), \
            mock.patch.object(agterm, "run_flowy_state", side_effect=run_state) as flowy_state, \
            mock.patch.object(agterm, "deliver", side_effect=deliver) as send:
        yield mock.Mock(state=flowy_state, deliver=send, log=log)


@unittest.skipIf(board is None, "textual is not installed")
class InboxTest(BoardCase):
    async def assert_note(self, pilot, text, severity=None):
        found = [n for n in pilot.app._notifications if text in n.message]
        self.assertTrue(found, f"{text!r} not in {notes(pilot.app)}")
        self.assertFalse(found[0].markup, "notifications with dynamic text must not parse markup")
        if severity:
            self.assertEqual(found[0].severity, severity)

    async def test_inbox_opens_from_every_screen(self):
        with workspaces({"alpha": {"feat": {"needs": [board_need()]}}}):
            async with board.Board().run_test(size=(160, 40)) as pilot:
                app = pilot.app
                for opener, name in ((None, "WorkspacesScreen"), ("enter", "WorkspaceScreen"),
                                     ("enter", "FeatureScreen")):
                    await settle(pilot)
                    if opener:
                        await pilot.press(opener)
                        await settle(pilot)
                    self.assertEqual(screen_name(app), name)
                    await pilot.press("i")
                    await pilot.pause()
                    self.assertEqual(screen_name(app), "InboxScreen", name)
                    self.assertIn("n:feat:q1", keys(app))
                    await pilot.press("escape")
                    await pilot.pause()
                    self.assertEqual(screen_name(app), name)

    async def test_inbox_lists_groups_and_header(self):
        tasks = {"1": {"stage": "failed", "title": EVIL, "updated": "2026-01-03T00:00:00"}}
        spec = {"alpha": {"feat": {"tasks": tasks, "needs": [board_need(text=EVIL, options=[SPACED]), plan_need()]}},
                "beta": {"other": {"needs": [board_need("q9", "from beta")]}}}
        with workspaces(spec):
            async with board.Board().run_test(size=(200, 50)) as pilot:
                await open_inbox(pilot)
                app = pilot.app
                self.assertEqual(keys(app), ["g:plan-review", "n:feat:approve-plan", "g:question", "n:feat:q1",
                                             "g:failed", "t:feat:1"])
                text = " ".join(row_texts(app))
                for part in ("▣ PLAN REVIEWS", "? QUESTIONS", "✕ FAILED TASKS", EVIL):
                    self.assertIn(part, text)
                self.assertNotIn("from beta", text)
                head = header_text(app)
                for part in ("flowy board › alpha › Inbox", "3 items", "oldest "):
                    self.assertIn(part, head)
                await highlight(pilot, "n:feat:q1")
                shown = static_text(app)
                for part in ("feat", EVIL, SPACED):
                    self.assertIn(part, shown)

    async def test_inbox_answered_sent_marker(self):
        needs = [board_need("q1", answer="Soft", delivery="sent"),
                 board_need("q2", answer="Hard", delivery="failed", delivery_error=EVIL),
                 board_need("q3"), board_need("q4", answer="Soft")]
        with workspaces({"alpha": {"feat": {"needs": needs}}}):
            async with board.Board().run_test(size=(200, 50)) as pilot:
                await open_inbox(pilot)
                rows = {k: " ".join(rendered(c).plain for c in table(pilot.app).get_row(k))
                        for k in ("n:feat:q1", "n:feat:q2", "n:feat:q3", "n:feat:q4")}
                self.assertIn("sent", rows["n:feat:q1"])
                self.assertNotIn("not delivered", rows["n:feat:q1"])
                self.assertIn("not delivered: [red]x", rows["n:feat:q2"])  # shortened to the list, still literal
                for marker in ("sent", "not delivered"):
                    self.assertNotIn(marker, rows["n:feat:q3"])
                self.assertIn("not delivered", rows["n:feat:q4"])
                table(pilot.app).move_cursor(row=table(pilot.app).get_row_index("n:feat:q2"))
                await settle(pilot)
                self.assertIn(f"not delivered: {EVIL}", static_text(pilot.app))

    async def test_inbox_board_need_without_to_is_recorded_not_sent(self):
        open_need = {k: v for k, v in board_need("q1", options=["Soft", "Hard"]).items() if k != "to"}
        done = {k: v for k, v in board_need("q2", answer="Hard").items() if k != "to"}
        with workspaces({"alpha": {"feat": {"needs": [open_need, done]}}}) as root, sending(has=False) as sent, \
                mock.patch.object(agterm, "revive", return_value=(False, "")) as revive:
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_inbox(pilot)
                app = pilot.app
                await open_row(pilot, "n:feat:q1")
                await settle(pilot)
                self.assertNotIn("answer in session", static_text(app))
                choose(app, "Soft")
                await pilot.pause()
                await pilot.press("ctrl+s")
                await settle(pilot)
                self.assertEqual([c.args for c in sent.state.call_args_list],
                                 [(root / "alpha/features/feat", "answer", "q1", "--", "Soft")])
                sent.deliver.assert_not_called()
                revive.assert_called_once()
                await pilot.press("escape")
                await highlight(pilot, "n:feat:q2")
                await settle(pilot)
                shown = static_text(app)
                self.assertIn("answered: Hard", shown)
                self.assertNotIn("answer in session", shown)
                app.clear_notifications()
                await pilot.press("enter")
                await settle(pilot)
                await self.assert_note(pilot, "already answered")
                sent.deliver.assert_not_called()

    async def test_inbox_non_board_need_display_only(self):
        legacy = {"id": "q1", "text": "legacy question", "task": None}
        plan = {"id": "approve-plan", "text": "approve in session", "task": None, "kind": "plan-review"}
        with workspaces({"alpha": {"feat": {"needs": [legacy, plan]}}}), sending() as sent, \
                mock.patch.object(agterm, "webrev") as webrev:
            async with board.Board().run_test() as pilot:
                await open_inbox(pilot)
                for key in ("n:feat:q1", "n:feat:approve-plan"):
                    pilot.app.clear_notifications()
                    await open_row(pilot, key)
                    await self.assert_note(pilot, "answer in session")
                    self.assertEqual(screen_name(pilot.app), "InboxScreen")
                await settle(pilot)  # a wrong webrev or send would run in a thread worker
                webrev.assert_not_called()
                sent.state.assert_not_called()
                sent.deliver.assert_not_called()

    async def test_inbox_failed_task_opens_feature(self):
        tasks = {"1": {"stage": "todo"}, "2": {"stage": "blocked"}}
        with workspaces({"alpha": {"feat": {"tasks": tasks}}}):
            async with board.Board().run_test() as pilot:
                await open_inbox(pilot)
                await open_row(pilot, "t:feat:2")
                self.assertEqual(screen_name(pilot.app), "FeatureScreen")
                self.assertEqual(table(pilot.app).coordinate_to_cell_key(
                    table(pilot.app).cursor_coordinate).row_key.value, "t:2")

    async def test_inbox_jump_to_asker(self):
        with workspaces({"alpha": {"feat": {"needs": [board_need()]}}}), \
                mock.patch.object(agterm, "has_agterm", return_value=True), \
                mock.patch.object(agterm, "live_snapshot", return_value=(
                    {"ASKER-1": {"id": "ASKER-1", "status": "blocked", "window": None, "foreground": ["claude"],
                                 "commandWait": False}}, True)), \
                mock.patch.object(agterm, "jump", return_value=True) as jump:
            async with board.Board().run_test() as pilot:
                await open_inbox(pilot)
                await highlight(pilot, "n:feat:q1")
                await pilot.press("j")
                await pilot.pause()
                jump.assert_called_once()
                self.assertEqual(jump.call_args.args[0], "ASKER-1")  # the pane is not part of the session id

    async def test_inbox_jump_without_to(self):
        """A display-only need has no `to`: j goes to its task's session, else the feature orchestrator."""
        needs = [{"id": "q-task", "text": "from a task", "task": "2"},
                 {"id": "q-feature", "text": "from the orchestrator", "task": None},
                 {"id": "q-nosession", "text": "task without a session", "task": "3"}]
        fields = {"needs": needs, "orchestrator": {"session": "ORCH-1"},
                  "tasks": {"2": {"stage": "implementation", "session": "TASK-2"}, "3": {"stage": "todo"}}}
        live = {sid: {"id": sid, "status": "blocked", "window": None, "foreground": ["claude"], "commandWait": False}
                for sid in ("TASK-2", "ORCH-1")}
        with workspaces({"alpha": {"feat": fields}}), \
                mock.patch.object(agterm, "has_agterm", return_value=True), \
                mock.patch.object(agterm, "live_snapshot", return_value=(live, True)), \
                mock.patch.object(agterm, "jump", return_value=True) as jump:
            async with board.Board().run_test() as pilot:
                await open_inbox(pilot)
                for key, sid in (("n:feat:q-task", "TASK-2"), ("n:feat:q-feature", "ORCH-1"),
                                 ("n:feat:q-nosession", "ORCH-1")):
                    with self.subTest(key):
                        jump.reset_mock()
                        await highlight(pilot, key)
                        await pilot.press("j")
                        await pilot.pause()
                        jump.assert_called_once()
                        self.assertEqual(jump.call_args.args[0], sid)

    async def test_inbox_visual_ok_sign_off(self):
        answers = ["Approve", "Request changes", "Accept as is"]

        async def run(label, notes_typed, has=True):
            """Open the visual-ok need, choose `label`, press ctrl+s once per note; what the screen showed."""
            need_ = board_need("tq-1-1", "Sign off the design?", kind="visual-ok", task=1, poll=True)
            with workspaces({"alpha": {"feat": {"needs": [need_], "tasks": {"1": {"stage": "implementation"}}}}}) \
                    as root, sending(has=has) as sent, mock.patch.object(agterm, "ME", "%1"), \
                    mock.patch.object(agterm, "overlay", return_value=True) as overlay:
                task_dir = root / "alpha/features/feat/tasks/1"
                write(task_dir, "visual/r1/work/side-by-side.png", "png")
                write(task_dir, "visual.md",
                      "# Visual check\n\n## work\n![work side-by-side](visual/r1/work/side-by-side.png)\n\n"
                      "## list\n![list side-by-side](visual/r1/list/side-by-side.png)\n"
                      "missing: visual/r1/list/side-by-side.png\n")
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await open_inbox(pilot)
                    app = pilot.app
                    await open_row(pilot, "n:feat:tq-1-1")
                    await settle(pilot)
                    seen = {"radios": radio_labels(app), "other": len(app.screen.query("#other")),
                            "text": static_text(app), "overlay": list(overlay.call_args_list),
                            "work": f"work: {task_dir / 'visual/r1/work/side-by-side.png'}",
                            "list": f"list: missing {task_dir / 'visual/r1/list/side-by-side.png'}",
                            "calls": []}
                    choose(app, label)
                    for note in notes_typed:
                        app.screen.query_one("#note", Input).value = note
                        await settle(pilot)
                        await pilot.press("ctrl+s")
                        await settle(pilot)
                        seen["calls"].append([c.args for c in sent.state.call_args_list])
                    seen["notes"] = notes(app)
                    seen["fdir"] = root / "alpha/features/feat"
                    return seen

        seen = await run("Request changes", ["", "tighten the header"])
        self.assertEqual(seen["radios"], answers)
        self.assertEqual(seen["other"], 0)
        self.assertIn(seen["work"], seen["text"])
        self.assertIn(seen["list"], seen["text"])
        self.assertEqual(len(seen["overlay"]), 1)
        self.assertEqual(seen["overlay"][0].args[1], "markdown")
        self.assertEqual(seen["calls"][0], [], "no record without a note")
        self.assertIn("Request changes needs a note", seen["notes"])
        self.assertEqual(seen["calls"][1],
                         [(seen["fdir"], "answer", "tq-1-1", "--", "Request changes — tighten the header")])
        with self.subTest("Accept as is without a note"):
            seen = await run("Accept as is", [""])
            self.assertEqual(seen["calls"], [[]])
            self.assertIn("Accept as is needs a note", seen["notes"])
        with self.subTest("Approve without a note"):
            seen = await run("Approve", [""])
            self.assertEqual(seen["calls"], [[(seen["fdir"], "answer", "tq-1-1", "--", "Approve")]])
        with self.subTest("without agterm"):
            seen = await run("Approve", [""], has=False)
            self.assertEqual(seen["overlay"], [])
            self.assertIn(seen["work"], seen["text"])
            self.assertIn(seen["list"], seen["text"])
            self.assertEqual(seen["calls"], [[(seen["fdir"], "answer", "tq-1-1", "--", "Approve")]])

    async def test_inbox_header_shows_sync_status(self):
        with workspaces({"alpha": {"feat": {"needs": [board_need()]}}}), \
                mock.patch.object(board.Board, "sync_status", return_value=f"sync failed: {EVIL}"):
            async with board.Board().run_test(size=(200, 50)) as pilot:
                await open_inbox(pilot)
                self.assertIn(f"sync failed: {EVIL}", header_text(pilot.app))

    async def test_inbox_inline_form_sends(self):
        need_ = board_need(options=["Soft", "Hard"])
        # composed text, option chosen, note, and what flowy-state prints as stored
        for composed, label, note, stored in (("Soft — 30 days", "Soft", "30 days", "Soft — 30 days"),
                                              ("Hard", "Hard", "", "Hard (as stored)")):
            with self.subTest(composed=composed), \
                    workspaces({"alpha": {"feat": {"needs": [need_]}}}) as root, \
                    sending(state_result(stored + "\n")) as sent:
                fdir = root / "alpha/features/feat"

                def deliver(st, text, **kwargs):
                    sent.log.append(("deliver", threading.current_thread()))
                    edit_state(fdir, lambda state: state["needs"][0].update(answer=stored, delivery="sent"))
                    return True

                sent.deliver.side_effect = deliver
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await open_inbox(pilot)
                    app = pilot.app
                    screens = len(app.screen_stack)
                    self.assertIs(app.focused, table(app), "the list keeps the focus until enter")
                    await open_row(pilot, "n:feat:q1")
                    self.assertEqual(screen_name(app), "InboxScreen")
                    self.assertEqual(len(app.screen_stack), screens, "no modal")
                    self.assertTrue(form_has_focus(app))
                    form = app.screen.query_one(AnswerForm)
                    self.assertGreaterEqual(form.region.x, table(app).region.right, "the form is beside the list")
                    self.assertLessEqual(table(app).region.width, 52)
                    shown = static_text(app)
                    for part in ("keep deleted rows?",
                                 "Session gone? The board starts a new session and passes the answer in its brief."):
                        self.assertIn(part, shown)
                    self.assertEqual([b.label.plain for b in form.query(Button)],
                                     ["Jump to session j", "Send answer ⏎ ⌃s"])
                    choose(app, label)
                    app.screen.query_one("#note", Input).value = note
                    await settle(pilot)
                    preview = app.screen.query_one("#preview", Static).render().plain
                    self.assertIn(f'SENDS flowy-msg send {ADDR} "ANSWER q1: {composed}', preview)
                    sent.state.assert_not_called()
                    await pilot.press("ctrl+s")
                    await settle(pilot)
                    self.assertEqual(screen_name(app), "InboxScreen")
                    sent.state.assert_called_once()
                    self.assertEqual(sent.state.call_args.args, (fdir, "answer", "q1", "--", composed))
                    sent.deliver.assert_called_once()
                    st, text = sent.deliver.call_args.args
                    self.assertEqual((st["feature"], text), ("feat", f"ANSWER q1: {stored}"))
                    kwargs = sent.deliver.call_args.kwargs
                    self.assertEqual({k: kwargs[k] for k in ("need_id", "to", "brief_kind", "brief_ref", "live",
                                                             "complete")},
                                     {"need_id": "q1", "to": ADDR, "brief_kind": "answer", "brief_ref": "q1",
                                      "live": {}, "complete": True})
                    self.assertEqual([entry[0] for entry in sent.log], ["state", "deliver"])
                    for entry in sent.log:
                        self.assertIsNot(entry[1], threading.main_thread())
                    self.assertEqual(table(app).ordered_rows[table(app).get_row_index("n:feat:q1")].height, 2)
                    lines = row_lines(app, "n:feat:q1")
                    self.assertEqual(len(lines), 2, lines)
                    self.assertIn("· q1", lines[0])
                    self.assertRegex(lines[1], r"^keep deleted rows\? · \d+[smhd] · sent$")

    async def test_inbox_list_marker_is_never_cut(self):
        text = "should the archived segments of every workspace be soft deleted or hard deleted " * 3
        failed = board_need("q1", text, answer="Soft", delivery="failed", delivery_error="boom")
        sent_ = board_need("q2", text, answer="Soft", delivery="sent")
        for has, needs, markers in ((True, [failed, sent_], ("not delivered: boom", "· sent")),
                                    (False, [plan_need() | {"text": text}], ("needs agterm",))):
            with self.subTest(markers=markers), workspaces({"alpha": {"feat": {"needs": needs}}}), \
                    mock.patch.object(agterm, "has_agterm", return_value=has):
                async with board.Board().run_test(size=(143, 34)) as pilot:
                    await open_inbox(pilot)
                    shown = region_text(pilot.app, table(pilot.app).region)
                    for marker in markers:
                        self.assertIn(marker, shown)

    async def test_inbox_row_never_exceeds_the_list(self):
        error = "flowy-spawn printed no session id"
        long_id = "q-" + "segments" * 6
        needs = [board_need(long_id, "keep deleted rows? " * 5, answer="Soft", delivery="failed",
                            delivery_error=error)]
        with workspaces({"alpha": {"a-feature-with-quite-a-long-name": {"needs": needs}}}), \
                mock.patch.object(agterm, "has_agterm", return_value=True):
            async with board.Board().run_test(size=(143, 34)) as pilot:
                await open_inbox(pilot)
                lines = row_lines(pilot.app, f"n:a-feature-with-quite-a-long-name:{long_id}")
                self.assertEqual(len(lines), 2, lines)
                for line in lines:
                    self.assertLessEqual(cell_len(line), ITEM_WIDTH, line)
                self.assertTrue(lines[1].startswith("keep deleted"), lines)
                self.assertRegex(lines[1], r" · \d+[smhd] · not delivered: ")
                detail = static_text(pilot.app)
                self.assertIn(long_id, detail)
                self.assertIn(f"not delivered: {error}", detail)

    async def test_inbox_reload_keeps_input(self):
        needs = [board_need("q1", options=["Soft", "Hard"]), board_need("q2", "second?", options=["Yes", "No"])]
        with workspaces({"alpha": {"feat": {"needs": needs}}}) as root, sending() as sent:
            fdir = root / "alpha/features/feat"
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_inbox(pilot)
                app = pilot.app
                await open_row(pilot, "n:feat:q1")
                choose(app, "Hard")
                app.screen.query_one("#other", Input).value = "something else"
                app.screen.query_one("#note", Input).value = "my note"
                app.screen.query_one("#note", Input).focus()
                await settle(pilot)
                focused = app.focused
                await refresh(pilot)
                self.assertEqual(pressed_label(app), "Hard")
                self.assertEqual((input_value(app, "#other"), input_value(app, "#note")), ("something else", "my note"))
                self.assertIs(app.focused, focused)

                for key in ("n:feat:q2", "n:feat:q1"):  # another need, and back, starts empty
                    await highlight(pilot, key)
                    await settle(pilot)
                    self.assertEqual(len(forms(app)), 1)
                    self.assertIsNone(pressed_label(app), key)
                    self.assertEqual((input_value(app, "#other"), input_value(app, "#note")), ("", ""), key)

                app.screen.query_one("#note", Input).value = "stale"
                edit_state(fdir, lambda state: state["needs"][0].update(
                    since="2026-01-03T10:00:00", options=["Archive", "Purge"]))  # the same id, asked again
                await refresh(pilot)
                self.assertEqual(radio_labels(app), ["Archive", "Purge", "Other"])
                self.assertEqual(input_value(app, "#note"), "")

                choose(app, "Purge")
                app.screen.query_one("#note", Input).value = "for q1 only"
                edit_state(fdir, lambda state: state["needs"].pop(0))
                await refresh(pilot)
                self.assertEqual(radio_labels(app), ["Yes", "No", "Other"])
                self.assertEqual(input_value(app, "#note"), "")
                edit_state(fdir, lambda state: state["needs"].clear())
                await refresh(pilot)
                self.assertEqual(forms(app), [])
                sent.state.assert_not_called()
                sent.deliver.assert_not_called()

    async def test_inbox_focus_and_escape(self):
        legacy = {"id": "legacy", "text": "legacy question", "task": None}
        tasks = {"1": {"stage": "failed", "title": "broken", "note": f"tests fail {EVIL}"}}
        needs = [board_need(options=["Soft"]), plan_need(), legacy]
        with workspaces({"alpha": {"feat": {"tasks": tasks, "needs": needs}}}), sending(), \
                mock.patch.object(agterm, "jump") as jump:
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_inbox(pilot)
                app = pilot.app
                await open_row(pilot, "n:feat:q1")
                self.assertTrue(form_has_focus(app))
                app.screen.query_one("#note", Input).focus()
                await pilot.press("j")
                await pilot.pause()
                self.assertEqual(input_value(app, "#note"), "j")
                await settle(pilot)  # a wrong jump would run in a thread worker
                jump.assert_not_called()
                self.assertFalse(app._notifications)

                await pilot.press("escape")
                await pilot.pause()
                self.assertEqual(screen_name(app), "InboxScreen")
                self.assertIs(app.focused, table(app))

                await highlight(pilot, "n:feat:approve-plan")
                await settle(pilot)
                self.assertEqual(forms(app), [])
                for part in ("approve the plan", "⏎ opens the review"):
                    self.assertIn(part, static_text(app))
                await highlight(pilot, "t:feat:1")
                await settle(pilot)
                self.assertEqual(forms(app), [])
                self.assertIn(f"tests fail {EVIL}", static_text(app))
                await highlight(pilot, "n:feat:legacy")
                await settle(pilot)
                self.assertEqual(forms(app), [])
                for part in ("legacy question", "answer in session"):
                    self.assertIn(part, static_text(app))

                await pilot.press("escape")
                await pilot.pause()
                self.assertEqual(screen_name(app), "WorkspacesScreen")

    async def test_inbox_inline_other_and_leave(self):
        with workspaces({"alpha": {"feat": {"needs": [board_need(options=["Soft"])]}}}), \
                sending(state_result(EVIL + "\n")) as sent:
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_inbox(pilot)
                app = pilot.app
                await open_row(pilot, "n:feat:q1")
                await pilot.press("escape")
                await pilot.pause()
                self.assertEqual(screen_name(app), "InboxScreen")
                await settle(pilot)  # a wrong send would run in a thread worker
                sent.state.assert_not_called()
                sent.deliver.assert_not_called()

                await open_row(pilot, "n:feat:q1")
                await pilot.press("ctrl+s")  # nothing chosen yet
                await settle(pilot)
                self.assertEqual(len(forms(app)), 1)
                sent.state.assert_not_called()
                choose(app, "Other")
                app.screen.query_one("#other", Input).value = "  "
                await pilot.press("ctrl+s")  # blank text
                await settle(pilot)
                sent.state.assert_not_called()
                app.screen.query_one("#other", Input).value = EVIL
                await settle(pilot)
                self.assertIn(EVIL, app.screen.query_one("#preview", Static).render().plain)
                app.clear_notifications()
                await pilot.click("#send")
                await settle(pilot)
                self.assertEqual(sent.state.call_args.args[-1], EVIL)
                self.assertEqual(sent.deliver.call_args.args[1], f"ANSWER q1: {EVIL}")
                self.assertTrue(notes(app))
                self.assertFalse([n for n in app._notifications if n.markup and EVIL in n.message])

    async def test_inbox_inline_failures(self):
        spec = {"alpha": {"feat": {"needs": [board_need(options=["Soft"])]}}}
        cases = (("record fails", {"state": state_result("", 1, f"no need {EVIL}\n")}, f"no need {EVIL}", False),
                 ("not delivered", {"delivered": False}, "not delivered", True),
                 ("no agterm", {"has": False}, "needs agterm", False))
        for name, patches, message, delivers in cases:
            with self.subTest(name), workspaces(spec), sending(**patches) as sent:
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await open_inbox(pilot)
                    await open_row(pilot, "n:feat:q1")
                    self.assertTrue(form_has_focus(pilot.app))
                    choose(pilot.app, "Soft")
                    pilot.app.screen.query_one("#note", Input).value = "keep me"
                    pilot.app.clear_notifications()
                    await pilot.press("ctrl+s")
                    await settle(pilot)
                    await self.assert_note(pilot, message)
                    self.assertEqual(sent.deliver.called, delivers)
                    if name == "no agterm":
                        sent.state.assert_not_called()
                    if name == "record fails":  # it can be sent again, with what was typed
                        self.assertEqual(input_value(pilot.app, "#note"), "keep me")
                        self.assertFalse(pilot.app.screen.query_one("#send", Button).disabled)

    async def test_inbox_inline_send_is_not_repeated(self):
        needs = [board_need("q1", options=["Soft"]), board_need("q2", "second?", options=["Yes"])]
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        with workspaces({"alpha": {"feat": {"needs": needs}}}), sending() as sent:
            def deliver(st, text, **kwargs):
                entered.set()
                release.wait(10)
                return True

            sent.deliver.side_effect = deliver
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_inbox(pilot)
                app = pilot.app
                await open_row(pilot, "n:feat:q1")
                choose(app, "Soft")
                await pilot.pause()
                await pilot.press("ctrl+s")
                self.assertTrue(await until(pilot, entered.is_set))
                self.assertTrue(app.screen.query_one("#send", Button).disabled)
                await pilot.press("ctrl+s", "escape")
                await highlight(pilot, "n:feat:q2")
                await highlight(pilot, "n:feat:q1")
                await pilot.press("enter")
                await pilot.pause()
                choose(app, "Soft")  # the form was rebuilt
                await pilot.pause()
                await pilot.press("ctrl+s")
                await pilot.pause()
                release.set()
                await settle(pilot)
                sent.state.assert_called_once()
                sent.deliver.assert_called_once()

    # ---------- plan review ----------
    @contextlib.contextmanager
    def plan_feature(self, results, has=True, need=None):
        """A feature with a plan and an ADR draft; webrev answers per file name from `results`."""
        calls = []

        def webrev(path, title):
            name = pathlib.Path(path).name
            calls.append((name, threading.current_thread()))
            return results[name]

        spec = {"alpha": {"feat": {"needs": [need or plan_need()]}}}
        with workspaces(spec) as root, sending(has=has) as sent, mock.patch.object(agterm, "webrev", webrev):
            write(root, "alpha/features/feat/1_plan.md", "plan")
            write(root, "alpha/features/feat/adr/0016-x.md", "adr")
            yield root / "alpha/features/feat", sent, calls

    async def test_plan_review_saves_and_sends(self):
        note = "## adr/0016-x.md (file-level)\nrename"
        with self.plan_feature({"1_plan.md": (0, ""), "0016-x.md": (0, note)}) as (fdir, sent, calls):
            async with board.Board().run_test() as pilot:
                await open_inbox(pilot)
                for k in (1, 2):
                    calls.clear()
                    sent.state.reset_mock()
                    sent.deliver.reset_mock()
                    await open_row(pilot, "n:feat:approve-plan")
                    await settle(pilot)
                    self.assertEqual([c[0] for c in calls], ["1_plan.md", "0016-x.md"])
                    for call in calls:
                        self.assertIsNot(call[1], threading.main_thread())
                    path = fdir / f"reviews/plan-{k}.json"
                    data = json.loads(path.read_text())
                    self.assertEqual(data["files"], [{"file": "1_plan.md", "annotations": ""},
                                                     {"file": "adr/0016-x.md", "annotations": note}])
                    self.assertTrue(data["submitted"])
                    self.assertEqual((path.stat().st_mode & 0o777, path.parent.stat().st_mode & 0o777),
                                     (0o600, 0o700))
                    sent.state.assert_called_once()
                    self.assertEqual(sent.state.call_args.args,
                                     (fdir, "answer", "approve-plan", "--", f"reviewed reviews/plan-{k}.json"))
                    sent.deliver.assert_called_once()
                    self.assertEqual(sent.deliver.call_args.args[1], f"REVIEW approve-plan reviews/plan-{k}.json")
                    kwargs = sent.deliver.call_args.kwargs
                    self.assertEqual((kwargs["to"], kwargs["need_id"], kwargs["brief_kind"], str(kwargs["brief_ref"]),
                                      kwargs["live"], kwargs["complete"]),
                                     (ADDR, "approve-plan", "review", str(k), {}, True))
                self.assertEqual([entry[0] for entry in sent.log], ["state", "deliver"] * 2)

    async def test_plan_review_cancel_sends_nothing(self):
        cases = (("cancel first", {"1_plan.md": (2, "")}, 1, None),
                 ("cancel second", {"1_plan.md": (0, "note"), "0016-x.md": (2, "")}, 2, None),
                 ("webrev error", {"1_plan.md": (1, f"annotate-document not installed {EVIL}")}, 1,
                  f"annotate-document not installed {EVIL}"))
        for name, results, files, message in cases:
            with self.subTest(name), self.plan_feature(results) as (fdir, sent, calls):
                async with board.Board().run_test() as pilot:
                    await open_inbox(pilot)
                    pilot.app.clear_notifications()
                    await open_row(pilot, "n:feat:approve-plan")
                    await settle(pilot)
                    self.assertEqual(len(calls), files)
                    self.assertFalse((fdir / "reviews").exists())
                    sent.state.assert_not_called()
                    sent.deliver.assert_not_called()
                    if message:
                        await self.assert_note(pilot, message, "error")

    async def test_plan_review_record_failure_and_no_agterm(self):
        results = {"1_plan.md": (0, ""), "0016-x.md": (0, "")}
        with self.plan_feature(results) as (fdir, sent, calls):
            sent.state.side_effect = lambda *a, **k: state_result("", 1, "state is locked\n")
            async with board.Board().run_test() as pilot:
                await open_inbox(pilot)
                await open_row(pilot, "n:feat:approve-plan")
                await settle(pilot)
                await self.assert_note(pilot, "state is locked", "error")
                sent.deliver.assert_not_called()
        with self.plan_feature(results, has=False) as (fdir, sent, calls):
            async with board.Board().run_test() as pilot:
                await open_inbox(pilot)
                await open_row(pilot, "n:feat:approve-plan")
                await settle(pilot)
                await self.assert_note(pilot, "needs agterm")
                self.assertEqual(calls, [])
                sent.state.assert_not_called()


    async def test_plan_review_without_to_is_recorded_without_agterm(self):
        """A foreign approve-plan need (no `to`, no poll) is reviewed and recorded on any runtime; nothing is sent."""
        results = {"1_plan.md": (0, ""), "0016-x.md": (0, "")}
        need = {k: v for k, v in plan_need().items() if k != "to"}
        with self.plan_feature(results, has=False, need=need) as (fdir, sent, calls), \
                mock.patch.object(agterm, "revive", return_value=(False, "")):
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_inbox(pilot)
                self.assertNotIn("needs agterm", region_text(pilot.app, table(pilot.app).region))
                pilot.app.clear_notifications()
                await open_row(pilot, "n:feat:approve-plan")
                await settle(pilot)
                self.assertNotIn("needs agterm", notes(pilot.app))
                self.assertEqual([c[0] for c in calls], ["1_plan.md", "0016-x.md"])
                self.assertTrue((fdir / "reviews/plan-1.json").exists())
                self.assertEqual(sent.state.call_args.args,
                                 (fdir, "answer", "approve-plan", "--", "reviewed reviews/plan-1.json"))
                sent.deliver.assert_not_called()


@unittest.skipIf(board is None, "textual is not installed")
class SyncHeaderTest(BoardCase):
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
                        await pilot.pause()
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
                shown = region_text(app, head.region)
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
class ScreensTest(BoardCase):
    async def test_workspaces_screen_enter_opens_workspace(self):
        spec = {"alpha": {"a-feat": {"stage": "planning"}}, "beta": {"b-feat": {"stage": "todo"}}}
        with workspaces(spec):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                app = pilot.app
                self.assertEqual(screen_name(app), "WorkspacesScreen")
                self.assertEqual(workspace_names(app), ["alpha", "beta"])
                # Blocked, Processing, Open, Ready
                self.assertEqual([rendered(c).plain for c in table(app).get_row_at(0)[2:6]],
                                 ["◆ 0", "▶ 1", "○ 0", "✓ 0"])
                await pilot.press("enter")
                await pilot.pause()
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
                self.assertEqual(workspace_names(app), ["alpha", "beta"])
                await pilot.press("exclamation_mark")
                await pilot.pause()
                self.assertEqual(workspace_names(app), ["beta"])
                self.assertIn("pick a database", app.screen.query_one("#side", Static).render().plain)
                await pilot.press("exclamation_mark")
                await pilot.pause()
                self.assertEqual(workspace_names(app), ["alpha", "beta"])

    async def test_workspace_screen_list_and_hidden(self):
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
                await pilot.pause()
                self.assertEqual(keys(app), ["g:todo", "f:open", "g:in-progress", "f:proc", "f:stuck",
                                             "g:release-ready", "f:ready"])  # undated: by name
                self.assertEqual(cell(app, "f:proc", TASKS).plain, "2/4")
                await pilot.press("h")
                await pilot.pause()
                self.assertLessEqual({"f:shipped", "f:dropped"}, set(keys(app)))
                await pilot.press("h")
                await pilot.pause()
                self.assertFalse({"f:shipped", "f:dropped"} & set(keys(app)))
                await pilot.press("escape")
                await pilot.pause()
                self.assertEqual(screen_name(app), "WorkspacesScreen")

    async def test_workspace_stage_sections(self):
        spec = {"alpha": {"a": {"stage": "todo"}, "b": {"stage": "in-progress"}, "c": {"stage": "in-progress"},
                          "r": {"stage": "released"}}}
        with workspaces(spec) as root:
            async with board.Board().run_test(size=(160, 40)) as pilot:
                await settle(pilot)
                app = pilot.app
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(keys(app), ["g:todo", "f:a", "g:in-progress", "f:b", "f:c"])
                self.assertEqual(heading_text(app, "g:in-progress").plain, "▶ IN PROGRESS (2)")
                self.assertEqual(app.screen.current_key(), "f:a")
                await pilot.press("up")
                await pilot.pause()
                self.assertEqual(app.screen.current_key(), "f:a")
                await pilot.press("down")
                await pilot.pause()
                self.assertEqual(app.screen.current_key(), "f:b")
                for name in ("a", "b", "c"):  # only the released feature is left
                    shutil.rmtree(root / "alpha" / "features" / name)
                await pilot.press("g")
                await settle(pilot)
                self.assertEqual(keys(app), [])

    async def test_stale_marker_kept(self):
        def task(stage):
            return {"1": {"stage": stage, "session": "dead-session", "updated": "2020-01-01T00:00:00"}}

        spec = {"alpha": {"old": {"stage": "in-progress", "tasks": task("implementation")},
                          "fine": {"stage": "in-progress", "tasks": task("pr-review")}}}
        with workspaces(spec):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                await pilot.press("enter")
                await pilot.pause()
                self.assertIn("stale?", cell(pilot.app, "f:old", STAGE).plain)
                self.assertNotIn("stale?", cell(pilot.app, "f:fine", STAGE).plain)

    async def test_screens_render_hostile_title(self):
        for payload in (EVIL, SPACED):
            with self.subTest(payload=payload):
                spec = {"alpha": {"evil": {"stage": "in-progress", "title": payload, "note": "[/]",
                                           "needs": [need("[/] " + payload)]}}}
                with workspaces(spec):
                    async with board.Board().run_test(size=(200, 40)) as pilot:
                        await settle(pilot)
                        app = pilot.app
                        side = app.screen.query_one("#side", Static).render()
                        self.assertIn("[/] " + payload, side.plain)
                        await pilot.press("enter")
                        await pilot.pause()
                        self.assertEqual(screen_name(app), "WorkspaceScreen")
                        title = cell(app, "f:evil", FEATURE)
                        self.assertEqual(title.plain, f"evil {payload}")  # no ticket: the feature name leads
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
                await pilot.pause()
                await highlight(pilot, f"f:{EVIL}")
                await pilot.press("j")
                await pilot.pause()
                note = list(app._notifications)[-1]
                self.assertFalse(note.markup)
                self.assertIn(EVIL, note.message)
                self.assertIn("closed", note.message)

    async def test_screens_without_agterm(self):
        self.real_live_snapshot()
        spec = {"alpha": {"f": {"stage": "in-progress", "orchestrator": {"session": "abc", "status": "active"},
                                "tasks": {"1": {"stage": "implementation", "session": "abc",
                                                "updated": "2020-01-01T00:00:00"}}}}}
        with workspaces(spec, agterm_fn=lambda *args: None):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                app = pilot.app
                self.assertEqual(screen_name(app), "WorkspacesScreen")
                self.assertEqual(workspace_names(app), ["alpha"])
                await pilot.press("enter")
                await pilot.pause()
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
                await pilot.pause()
                self.assertEqual(workspace_names(app), ["ws-blocked", "ws-failed", "ws-stalled"])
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
                await pilot.pause()
                self.assertIn("inbox 0", header_text(app))
                side = app.screen.query_one("#side", Static).render().plain
                self.assertNotIn("old question", side)
                self.assertNotIn("shipped", side)
                await pilot.press("exclamation_mark")
                await pilot.pause()
                self.assertEqual(workspace_names(app), [])

    async def test_jump_without_agterm(self):
        spec = {"alpha": {"f": {"orchestrator": {"session": "abc"}}}}
        with workspaces(spec), mock.patch.object(agterm, "has_agterm", return_value=False), \
                mock.patch.object(agterm, "jump") as jump:
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                await pilot.press("enter")
                await pilot.pause()
                for key in ("j", "f"):
                    pilot.app.clear_notifications()
                    await pilot.press(key)
                    await settle(pilot)
                    self.assertEqual([n.message for n in pilot.app._notifications], ["needs agterm"])
                jump.assert_not_called()

    async def test_detail_shows_live_orchestrator_status(self):
        self.real_live_snapshot()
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
                await pilot.pause()
                detail = pilot.app.screen.query_one("#detail", Static).render().plain
                self.assertIn("orchestrator: \u25b6 running", detail)

    async def test_exited_session_in_partial_snapshot_is_closed(self):
        self.real_live_snapshot()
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
                await pilot.pause()
                self.assertIn("closed", cell(pilot.app, "f:gone", SESSION).plain)
                self.assertEqual(cell(pilot.app, "f:unseen", SESSION).plain, "-")

    async def test_group_headings_are_not_selectable(self):
        with workspaces({"alpha": {"feat": {"tasks": {"1": {"stage": "failed"}, "2": {"stage": "todo"}}}}}):
            async with board.Board().run_test() as pilot:
                await open_feature(pilot)
                await pilot.pause()
                app = pilot.app

                def selected():
                    return app.screen.current_key()

                self.assertEqual(len([k for k in keys(app) if k.startswith("g:") and not k.startswith("g:hint:")]), 2)
                self.assertEqual(selected(), "t:1")
                for key, expected in (("up", "t:1"), ("down", "t:2"), ("down", "t:2"),
                                      ("up", "t:1"), ("pagedown", "t:2"), ("pageup", "t:1"),
                                      ("ctrl+end", "t:2"), ("ctrl+home", "t:1")):
                    await pilot.press(key)
                    self.assertEqual(selected(), expected, key)
                app.clear_notifications()
                t = table(app)
                above = sum(row.height for row in t.ordered_rows[:t.get_row_index("t:2")])
                await pilot.click(DataTable, offset=(2, t.header_height + above))
                await settle(pilot)
                self.assertEqual(screen_name(app), "TaskScreen")
                self.assertEqual(app.screen.n, "2")
                await pilot.press("escape")
                await settle(pilot)
                self.assertEqual(selected(), "t:2")
                await pilot.press("g")
                await settle(pilot)
                self.assertEqual(selected(), "t:2")

    async def test_group_heading_click_is_ignored(self):
        with workspaces({"alpha": {"feat": {"tasks": {"1": {"stage": "failed"}}}}}):
            async with board.Board().run_test() as pilot:
                await open_inbox(pilot)
                app = pilot.app
                self.assertEqual(keys(app), ["g:failed", "t:feat:1"])
                app.clear_notifications()
                for _ in range(2):  # the Inbox shows no column header: y 0 is the heading
                    await pilot.click(DataTable, offset=(2, 0))
                    await settle(pilot)
                    self.assertEqual(screen_name(app), "InboxScreen")
                    self.assertEqual(app.screen.current_key(), "t:feat:1")
                self.assertEqual(list(app._notifications), [])

    # ---------- Feature screen ----------
    async def test_feature_screen_header_and_groups(self):
        tasks = {"1": {"stage": "merged", "title": "first"},
                 "2": {"stage": "released", "title": "second"},
                 "3": {"stage": "failed", "title": "broken", "pr": 7, "issue": 8},
                 "4": {"stage": "todo", "title": "later"},
                 "5": {"stage": "closed", "title": "dropped"}}
        spec = {"alpha": {"feat": {"stage": "in-progress", "phase": "waiting-review", "title": "Board redesign",
                                   "issue": 12, "github_repo": "owner/repo", "budget_usd": 20,
                                   "updated": "2026-01-02T03:04:05", "tasks": tasks}}}
        with workspaces(spec) as root:
            write(root, "alpha/features/feat/cost/a.json", json.dumps({"usd": 3.5}))
            async with board.Board().run_test(size=(160, 40)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                self.assertEqual(screen_name(app), "FeatureScreen")
                for text in ("Board redesign", "#12", "waiting-review", "2026-01-02"):
                    self.assertIn(text, screen_text(app))
                self.assertRegex(screen_text(app), r"tasks\s+2 merged · 1 failed · 1 open")
                self.assertRegex(screen_text(app), r"cost\s+\$3\.50 of \$20")
                self.assertIn("not synced yet", header_text(app))
                rows = row_texts(app)
                headings = [next((i for i, r in enumerate(rows) if title in r), None)
                            for title in ("✕ FAILED / ◆ BLOCKED / ⧖ STALLED (1)", "ACTIVE (1)", "MERGED (2)")]
                self.assertNotIn(None, headings, rows)
                self.assertEqual(headings, sorted(headings), rows)
                at = {key: i for i, key in enumerate(keys(app))}
                self.assertLess(headings[0], at["t:3"])
                self.assertLess(at["t:3"], headings[1])
                self.assertLess(headings[1], at["t:4"])
                self.assertLess(at["t:4"], headings[2])
                self.assertLess(headings[2], min(at["t:1"], at["t:2"]))
                self.assertNotIn("t:5", at)
                # the failed row is followed by its hint row
                self.assertIn("t retry · x close (closes PR #7 and issue #8)", rows[at["t:3"] + 1])
                failed = rows[at["t:3"]]
                for text in ("broken", "Failed", "#7", "#8"):
                    self.assertIn(text, failed)
                await pilot.press("h")
                await pilot.pause()
                self.assertIn("t:5", keys(app))
                await pilot.press("h")
                await pilot.pause()
                self.assertNotIn("t:5", keys(app))

    async def test_feature_screen_headings_and_hint_not_selectable(self):
        spec = {"alpha": {"feat": {"tasks": {"1": {"stage": "failed"}, "2": {"stage": "todo"}}}}}
        with workspaces(spec):
            async with board.Board().run_test() as pilot:
                await open_feature(pilot)
                app = pilot.app
                for key, expected in ((None, "t:1"), ("down", "t:2"), ("down", "t:2"), ("up", "t:1"), ("up", "t:1")):
                    if key:
                        await pilot.press(key)
                    self.assertEqual(app.screen.current_key(), expected, key)

    async def test_feature_keys(self):
        spec = {"alpha": {"feat": {"tasks": {"1": {"stage": "todo"}}}}}
        overlay = mock.Mock(return_value=True)
        with workspaces(spec) as root, mock.patch.object(agterm, "overlay", overlay):
            fdir = root / "alpha/features/feat"
            write(root, "alpha/features/feat/1_plan.md", "plan")
            write(root, "alpha/features/feat/0_specs.md", "specs")
            async with board.Board().run_test() as pilot:
                await open_feature(pilot)
                app = pilot.app
                for key, name in (("p", "1_plan.md"), ("s", "0_specs.md")):
                    overlay.reset_mock()
                    await pilot.press(key)
                    await settle(pilot)
                    overlay.assert_called_once()
                    self.assertEqual(overlay.call_args.args[:2], (fdir / name, "markdown"))
                await highlight(pilot, "t:1")
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(screen_name(app), "TaskScreen")
                await pilot.press("escape")
                await pilot.pause()
                self.assertEqual(screen_name(app), "FeatureScreen")
                await pilot.press("escape")
                await pilot.pause()
                self.assertEqual(screen_name(app), "WorkspaceScreen")

    async def test_feature_keys_failures_and_placeholders(self):
        spec = {"alpha": {"feat": {"orchestrator": {"session": "abc"}, "tasks": {"1": {"stage": "todo"}}}}}
        overlay = mock.Mock(return_value=False)
        with workspaces(spec) as root, mock.patch.object(agterm, "overlay", overlay), \
                mock.patch.object(agterm, "has_agterm", return_value=False), \
                mock.patch.object(agterm, "jump") as jump:
            async with board.Board().run_test() as pilot:
                await open_feature(pilot)
                app = pilot.app
                await self.assert_notifies(pilot, "p", "1_plan.md not written yet")
                await self.assert_notifies(pilot, "s", "0_specs.md not written yet")
                overlay.assert_not_called()
                write(root, "alpha/features/feat/1_plan.md", "plan")
                await self.assert_notifies(pilot, "p", "agterm refused")
                for key, text in (("f", "needs agterm"), ("a", "needs agterm"), ("e", "needs agterm")):
                    await self.assert_notifies(pilot, key, text)
                jump.assert_not_called()
                self.assertEqual(screen_name(app), "FeatureScreen")

    async def test_feature_sync_now_key(self):
        spec = {"alpha": {"feat": {"tasks": {"1": {"stage": "pr-review"}}}, "other": {}}}
        done = subprocess.CompletedProcess([], 0, f"task 1: merged {EVIL}\n", "")
        with workspaces(spec), mock.patch.object(board_sync, "sync_now", return_value=done) as sync_now:
            async with board.Board().run_test() as pilot:
                await open_feature(pilot, "feat")
                app = pilot.app
                app.clear_notifications()
                await pilot.press("S")
                await settle(pilot)
                sync_now.assert_called_once()
                self.assertEqual(sync_now.call_args.args[0]["feature"], "feat")
                shown = [n for n in app._notifications if f"task 1: merged {EVIL}" in n.message]
                self.assertTrue(shown, notes(app))
                self.assertFalse(shown[0].markup)

    async def test_feature_sync_now_updates_header(self):
        done = subprocess.CompletedProcess(
            [], 0, f"task 1: pr-review -> merged\nfeature: todo -> done {EVIL}\nok\n", "")
        with workspaces({"alpha": {"feat": {"tasks": {"1": {"stage": "pr-review"}}}}}), \
                mock.patch.object(board_sync, "sync_now", return_value=done):
            async with board.Board().run_test(size=(160, 40)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                self.assertIn("not synced yet", header_text(app))
                await pilot.press("S")
                await settle(pilot)
                self.assertIn("synced 0s ago", header_text(app))
                self.assertIn(f"last change: feat: feature: todo -> done {EVIL}", header_text(app))

    async def test_feature_sync_now_stderr_warning(self):
        done = subprocess.CompletedProcess([], 0, "task 2: pr-review -> merged\n", f"gh pr view failed {EVIL}\n")
        with workspaces({"alpha": {"feat": {}}}), mock.patch.object(board_sync, "sync_now", return_value=done):
            async with board.Board().run_test() as pilot:
                await open_feature(pilot)
                app = pilot.app
                app.clear_notifications()
                await pilot.press("S")
                await settle(pilot)
                warned = [n for n in app._notifications if f"gh pr view failed {EVIL}" in n.message]
                self.assertTrue(warned, notes(app))
                self.assertEqual((warned[0].severity, warned[0].markup), ("warning", False))
                self.assertTrue([n for n in app._notifications if "task 2: pr-review -> merged" in n.message],
                                notes(app))

    async def test_feature_footer_keeps_own_change(self):
        spec = {"alpha": {"feat": {}, "other": {}}, "beta": {"feat": {}}}
        with workspaces(spec) as root:
            def tick(*changed):
                result = board_sync.TickResult()
                for ws, name, line in changed:
                    done = subprocess.CompletedProcess([], 0, line + "\n", "")
                    with mock.patch.object(agterm, "run_flowy_state", return_value=done):
                        board_sync._sync_feature({"_dir": root / ws / "features" / name}, "prs.json", 5, result)
                return result

            async with board.Board().run_test() as pilot:
                await open_feature(pilot)
                app = pilot.app

                def footer():
                    return app.screen.query_one("#change", Static).render().plain

                app.on_sync_result(tick(("alpha", "feat", f"task 1: {EVIL}"), ("alpha", "other", "task 2: x")))
                await settle(pilot)
                self.assertRegex(footer(), rf"^⟳ auto-sync · \d\d:\d\d:\d\d · task 1: {re.escape(EVIL)}$")
                app.on_sync_result(tick(("alpha", "other", "task 3: y"), ("beta", "feat", "task 4: z")))
                await settle(pilot)
                self.assertRegex(footer(), rf"^⟳ auto-sync · \d\d:\d\d:\d\d · task 1: {re.escape(EVIL)}$")

    async def test_failed_group_hint_rows(self):
        stages = ("failed", "blocked", "stalled", "todo")
        tasks = {str(n): {"stage": stage} for n, stage in enumerate(stages, 1)}
        with workspaces({"alpha": {"feat": {"tasks": tasks}}}), \
                mock.patch.object(agterm, "has_agterm", return_value=False):
            async with board.Board().run_test() as pilot:
                await open_feature(pilot)
                app = pilot.app
                self.assertEqual([k for k in keys(app) if k.startswith("g:hint:")],
                                 ["g:hint:1", "g:hint:2", "g:hint:3"])
                await self.assert_notifies(pilot, "t", "needs agterm")

    async def test_u_opens_only_the_pr(self):
        spec = {"alpha": {"feat": {"github_repo": "owner/repo", "tasks": {"1": {"stage": "todo", "issue": 8}}}},
                "bad": {"feat": {"github_repo": "not a repo", "_github_repo": None,
                                 "tasks": {"1": {"stage": "pr-review", "pr": 7, "issue": 8}}}}}
        for ws, text in (("alpha", "no PR yet"), ("bad", "cannot open PR")):
            with self.subTest(ws=ws), workspaces({ws: spec[ws]}), \
                    mock.patch.object(board_links, "open_url") as open_url:
                async with board.Board().run_test() as pilot:
                    await open_feature(pilot)
                    app = pilot.app
                    await highlight(pilot, "t:1")
                    for screen in ("FeatureScreen", "TaskScreen"):
                        self.assertEqual(screen_name(app), screen)
                        app.clear_notifications()
                        await self.assert_notifies(pilot, "u", text)
                        if text != "no PR yet":
                            self.assertNotIn("no PR yet", " ".join(notes(app)))
                        await pilot.press("enter")
                        await pilot.pause()
                    open_url.assert_not_called()

    async def test_release_ready_next_hint(self):
        with workspaces({"alpha": {"feat": {"tasks": {"1": {"stage": "release-ready", "pr": 7}}}}}):
            async with board.Board().run_test(size=(160, 40)) as pilot:
                await open_task(pilot)
                self.assertIn("merge the PR (u), then release the feature", static_text(pilot.app))

    async def test_feature_sync_now_failure(self):
        failures = ((subprocess.CompletedProcess([], 1, "", "gh: not logged in\n"), "gh: not logged in"),
                    (subprocess.TimeoutExpired("flowy-state", 60), "timed out"),
                    (OSError("no such script"), "no such script"))
        for result, text in failures:
            with self.subTest(text=text):
                kwargs = {"side_effect": result} if isinstance(result, Exception) else {"return_value": result}
                with workspaces({"alpha": {"feat": {}}}), mock.patch.object(board_sync, "sync_now", **kwargs):
                    async with board.Board().run_test() as pilot:
                        await open_feature(pilot)
                        app = pilot.app
                        app.clear_notifications()
                        await pilot.press("S")
                        await settle(pilot)
                        self.assertTrue(app.is_running)
                        errors = [n for n in app._notifications if text in n.message]
                        self.assertTrue(errors, notes(app))
                        self.assertEqual(errors[0].severity, "error")

    async def test_feature_and_task_screens_refresh(self):
        spec = {"alpha": {"feat": {"tasks": {"1": {"stage": "pr-review"}}}}}
        with workspaces(spec) as root:
            state = root / "alpha/features/feat/state.json"

            def set_stage(stage):
                st = read_state(root / "alpha/features/feat")
                st["tasks"]["1"]["stage"] = stage
                write_state(root / "alpha/features/feat", st)

            async with board.Board().run_test(size=(160, 40)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                app.on_sync_result(board_sync.TickResult(changes=["feat: task 1: testing"]))
                set_stage("testing")
                app.action_refresh()
                await settle(pilot)
                self.assertIn("synced 0s ago", header_text(app))
                self.assertIn("feat: task 1: testing", static_text(app))
                self.assertIn("Testing", " ".join(row_texts(app)))
                await highlight(pilot, "t:1")
                await pilot.press("enter")
                await pilot.pause()
                self.assertIn("last change: feat: task 1: testing", header_text(app))
                set_stage("merged")
                await pilot.press("g")
                await settle(pilot)
                self.assertIn("✓ Testing", static_text(app))
                await pilot.press("escape")
                await pilot.pause()
                self.assertIn("MERGED (1)", " ".join(row_texts(app)))

    # ---------- Task screen ----------
    async def test_task_screen_facts(self):
        task = {"stage": "ai-review", "title": "screens", "pr": 7, "issue": 8, "branch": "feature/x",
                "base": "main-base", "session": "dead-session", "note": "waiting on reviewer",
                "updated": "2026-01-02T03:04:05", "attempt": 2}
        with workspaces({"alpha": {"feat": {"github_repo": "owner/repo", "tasks": {"1": task}}}}) as root:
            write(root, "alpha/features/feat/tasks/1/cost/s.json", json.dumps({"usd": 1.25}))
            write(root, "alpha/features/feat/tasks/1/0_plan.md", "---\ntask: 1\nreview: heavy\n---\n# Task 1\n")
            async with board.Board().run_test(size=(160, 40)) as pilot:
                await open_task(pilot)
                text = static_text(pilot.app)
                for part in ("✓ To Do", "✓ Implementation", "AI review", "PR review", "Released", "#7", "#8",
                             "feature/x", "main-base", "dead-ses", "closed", "2026-01-02", "$1.25",
                             "waiting on reviewer"):
                    self.assertIn(part, text)
                header = pilot.app.screen.query_one("#task-header", TaskHeader)
                self.assertEqual((header.fields["stage"], header.fields["pr"], header.fields["cost"]),
                                 ("ai-review", "#7", "$1.25"))
                for part in ("ai-review", "#7", "$1.25"):
                    self.assertIn(part, header.render().plain)
                # the shared details block (task 8, AC-35): issue, PR, branch, base, review level, attempts
                details = pilot.app.screen.query_one("#facts").render().plain
                for part in ("#7", "#8", "feature/x", "main-base", "heavy", "$1.25"):
                    self.assertIn(part, details)
                self.assertRegex(details.lower(), r"attempts?\s+2")

    async def test_task_screen_missing_targets(self):
        spec = {"alpha": {"feat": {"tasks": {"1": {"stage": "todo"}}}}}
        with workspaces(spec), mock.patch.object(agterm, "overlay") as overlay, \
                mock.patch.object(agterm, "jump") as jump, \
                mock.patch.object(agterm, "has_agterm", return_value=True), \
                mock.patch.object(board_links, "open_url") as open_url:
            async with board.Board().run_test() as pilot:
                await open_task(pilot)
                for key, text in (("u", "no PR yet"), ("j", "no live session"), ("r", "review.md not written yet"),
                                  ("p", "0_plan.md not written yet"), ("o", "result.md not written yet"),
                                  ("l", "log.md not written yet"), ("d", "no branch"), ("F", "no PR yet")):
                    await self.assert_notifies(pilot, key, text)
                overlay.assert_not_called()
                jump.assert_not_called()
                open_url.assert_not_called()

    async def test_task_screen_files(self):
        task = {"stage": "pr-review", "branch": "feature/x", "base": "main", "pr": 7}
        spec = {"alpha": {"feat": {"repo": "/src/repo", "github_repo": "owner/repo", "tasks": {"1": task}}}}
        seen, diffs = [], []
        real_run = subprocess.run

        def overlay(path, kind, size=95):
            seen.append((path, kind, path.read_text(), path.stat().st_mode & 0o777,
                         path.parent.stat().st_mode & 0o777))
            return True

        def run(args, *rest, **kwargs):
            if args[0] != "git":
                return real_run(args, *rest, **kwargs)
            diffs.append((args, threading.current_thread()))
            return subprocess.CompletedProcess(args, 0, "+added line\n", "")

        with workspaces(spec) as root, mock.patch.object(agterm, "overlay", overlay), \
                mock.patch.object(subprocess, "run", run), \
                mock.patch.object(board_links, "open_url", return_value=True) as open_url:
            tdir = root / "alpha/features/feat/tasks/1"
            for name in ("0_plan.md", "review.md", "result.md", "log.md"):
                write(root, f"alpha/features/feat/tasks/1/{name}", name)
            async with board.Board().run_test() as pilot:
                await open_task(pilot)
                for key, name, kind in (("p", "0_plan.md", "markdown"), ("r", "review.md", "markdown"),
                                        ("o", "result.md", "markdown"), ("l", "log.md", "text")):
                    seen.clear()
                    await pilot.press(key)
                    await settle(pilot)
                    self.assertEqual([s[:2] for s in seen], [(tdir / name, kind)], key)
                seen.clear()
                await pilot.press("d")
                await settle(pilot)
                self.assertEqual([d[0] for d in diffs],
                                 [["git", "-C", "/src/repo", "diff", "--no-color", "origin/main...feature/x"]])
                self.assertIsNot(diffs[0][1], threading.main_thread())
                self.assertEqual(len(seen), 1)
                path, kind, content, mode, dir_mode = seen[0]
                self.assertEqual((path.suffix, kind, content, mode, dir_mode),
                                 (".diff", "text", "+added line\n", 0o600, 0o700))
                await pilot.press("u")
                await pilot.pause()
                open_url.assert_called_once_with("https://github.com/owner/repo/pull/7")

    async def test_open_page_key(self):
        spec = {"alpha": {"feat": {"tasks": {"1": {"stage": "pr-review", "pr": 7}}}}}
        calls = []

        def record(args, *rest, **kwargs):
            if isinstance(args, (list, tuple)) and args and pathlib.Path(str(args[0])).name == "flowy-task-view":
                calls.append([str(a) for a in args])
                return subprocess.CompletedProcess(args, 0, "", "")
            return real_run(args, *rest, **kwargs)

        class FakePopen:
            def __init__(self, args, *rest, **kwargs):
                calls.append([str(a) for a in args])

            def wait(self, *a, **k):
                return 0

            def communicate(self, *a, **k):
                return "", ""

            def poll(self):
                return 0

        real_run, real_popen = subprocess.run, subprocess.Popen

        def popen(args, *rest, **kwargs):
            if isinstance(args, (list, tuple)) and args and pathlib.Path(str(args[0])).name == "flowy-task-view":
                return FakePopen(args, *rest, **kwargs)
            return real_popen(args, *rest, **kwargs)

        with workspaces(spec) as root, mock.patch.object(subprocess, "run", record), \
                mock.patch.object(subprocess, "Popen", popen):
            fdir = root / "alpha/features/feat"
            async with board.Board().run_test() as pilot:
                await open_task(pilot)
                await pilot.press("v")
                await settle(pilot)
        self.assertEqual(len(calls), 1, calls)
        args = calls[0]
        self.assertEqual(pathlib.Path(args[0]).name, "flowy-task-view")
        self.assertEqual([str(pathlib.Path(args[1]).resolve()), *args[2:]], [str(fdir.resolve()), "1", "--open"])

    async def test_feature_screen_opens_page(self):
        spec = {"alpha": {"feat": {"tasks": {"1": {"stage": "pr-review", "pr": 7}}}, "empty": {"tasks": {}}}}
        calls, real_run = [], subprocess.run

        def record(args, *rest, **kwargs):
            if isinstance(args, (list, tuple)) and args and pathlib.Path(str(args[0])).name == "flowy-task-view":
                calls.append(([str(a) for a in args], dict(kwargs.get("env") or {})))
                return subprocess.CompletedProcess(args, 0, "", "")
            return real_run(args, *rest, **kwargs)

        class FakePopen:
            def __init__(self, args, *rest, **kwargs):
                calls.append(([str(a) for a in args], dict(kwargs.get("env") or {})))

            def wait(self, *a, **k):
                return 0

            def communicate(self, *a, **k):
                return "", ""

            def poll(self):
                return 0

        real_popen = subprocess.Popen

        def popen(args, *rest, **kwargs):
            if isinstance(args, (list, tuple)) and args and pathlib.Path(str(args[0])).name == "flowy-task-view":
                return FakePopen(args, *rest, **kwargs)
            return real_popen(args, *rest, **kwargs)

        with workspaces(spec) as root, mock.patch.object(subprocess, "run", record), \
                mock.patch.object(subprocess, "Popen", popen):
            fdir = root / "alpha/features/feat"
            async with board.Board().run_test() as pilot:
                await open_feature(pilot)
                await highlight(pilot, "t:1")
                await pilot.press("v")
                await settle(pilot)
                self.assertEqual(len(calls), 1, calls)
                args, env = calls[0]
                self.assertEqual(pathlib.Path(args[0]).name, "flowy-task-view")
                self.assertEqual([str(pathlib.Path(args[1]).resolve()), *args[2:]],
                                 [str(fdir.resolve()), "1", "--open"])
                self.assertEqual(env.get("FLOWY_WS"), "alpha")
                calls.clear()
                await pilot.press("escape")
                await pilot.pause()
                await pilot.press("escape")
                await pilot.pause()
                await open_feature(pilot, "empty")
                pilot.app.clear_notifications()
                await pilot.press("v")
                await settle(pilot)
                self.assertEqual(calls, [])
                self.assertIn("no task selected", notes(pilot.app))

    async def test_task_screen_diff_failure(self):
        task = {"stage": "pr-review", "branch": "feature/x"}
        spec = {"alpha": {"feat": {"repo": "/src/repo", "tasks": {"1": task}}}}
        real_run, commands = subprocess.run, []

        def run(args, *rest, **kwargs):
            if args[0] != "git":
                return real_run(args, *rest, **kwargs)
            commands.append(args)
            return subprocess.CompletedProcess(args, 128, "", f"fatal: bad revision {EVIL}\n")

        with workspaces(spec), mock.patch.object(agterm, "overlay") as overlay, \
                mock.patch.object(subprocess, "run", run):
            async with board.Board().run_test() as pilot:
                await open_task(pilot)
                app = pilot.app
                app.clear_notifications()
                await pilot.press("d")
                await settle(pilot)
                self.assertEqual(commands[0][-1], "origin/master...feature/x")
                errors = [n for n in app._notifications if f"fatal: bad revision {EVIL}" in n.message]
                self.assertTrue(errors, notes(app))
                self.assertEqual((errors[0].severity, errors[0].markup), ("error", False))
                overlay.assert_not_called()

    async def test_feature_and_task_screens_render_hostile_text(self):
        for payload in (EVIL, SPACED):
            with self.subTest(payload=payload):
                task = {"stage": "implementation", "title": payload, "branch": payload, "base": payload,
                        "note": payload, "session": payload, "updated": payload}
                spec = {"alpha": {"evil": {"stage": "in-progress", "title": payload, "ticket": payload,
                                           "phase": payload, "updated": payload, "needs": [need(payload)],
                                           "tasks": {"1": task}}}}
                with workspaces(spec):
                    async with board.Board().run_test(size=(200, 50)) as pilot:
                        await open_feature(pilot, "evil")
                        app = pilot.app
                        self.assertIn(payload, static_text(app))
                        self.assertIn(payload, " ".join(row_texts(app)))
                        shown = [w.render() for w in app.screen.query(Static)]
                        shown += [rendered(c) for c in table(app).get_row("t:1")]
                        await highlight(pilot, "t:1")
                        await pilot.press("enter")
                        await pilot.pause()
                        self.assertEqual(screen_name(app), "TaskScreen")
                        self.assertIn(payload, static_text(app))
                        shown += [w.render() for w in app.screen.query(Static)]
                        for content in shown:
                            for span in getattr(content, "spans", ()):
                                self.assertNotIn("file://", str(span.style))
                                self.assertNotIn("app.quit", str(span.style))

    # ---------- task 15: the screens as drawn ----------
    async def test_workspaces_panel_and_legend(self):
        def yq(path, expr):
            return "other" if "linked_workspaces" in expr else fake_yq(path, expr)

        with workspaces({"ws": {"feat": {"stage": "in-progress", "budget_usd": 10}}}), \
                mock.patch.object(board_model, "_yq", yq):
            async with board.Board().run_test(size=(143, 34)) as pilot:
                await settle(pilot)
                app = pilot.app
                self.assertEqual(rendered(table(app).get_row_at(0)[1]).plain, "ws · github")
                legend = app.screen.query_one("#legend", Static)
                for word in ("Blocked", "Processing", "Open", "Ready"):
                    self.assertIn(word, legend.render().plain)
                self.assertGreaterEqual(legend.region.y, table(app).region.bottom)  # under the table
                side = app.screen.query_one("#side", Static).render().plain
                for word in ("linked", "other", "BUDGET", "$0.00 of $10 across 1 open features"):
                    self.assertIn(word, side)

    async def test_workspaces_slash_filter(self):
        spec = {"alpha": {"asks": {"needs": [need()]}}, "beta": {"quiet": {}}}
        with workspaces(spec):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                app = pilot.app
                self.assertEqual(len(app.screen.query(Input)), 1, "no filter input")
                box = app.screen.query_one(Input)
                self.assertFalse(box.display)
                await pilot.press("slash")
                await pilot.pause()
                self.assertTrue(box.display)
                self.assertTrue(box.has_focus)
                await pilot.press("E", "T")
                app.action_refresh()  # a reload keeps the filter, its text and the focus
                await settle(pilot)
                self.assertTrue(box.display and box.has_focus)
                self.assertEqual(box.value, "ET")
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(screen_name(app), "WorkspacesScreen")
                self.assertEqual(workspace_names(app), ["beta"])
                self.assertTrue(table(app).has_focus)
                await pilot.press("exclamation_mark")  # only alpha needs you, and the filter excludes it
                await settle(pilot)
                self.assertEqual(workspace_names(app), [])
                await pilot.press("exclamation_mark")
                await pilot.pause()
                self.assertEqual(workspace_names(app), ["beta"])
                await pilot.press("slash")
                await pilot.pause()
                await pilot.press("escape")
                await pilot.pause()
                self.assertEqual(workspace_names(app), ["alpha", "beta"])
                self.assertFalse(box.display)
                self.assertTrue(table(app).has_focus)

    async def test_workspace_summary_and_dots(self):
        sid = "35E3E633-1111-2222-3333-444455556666"
        spec = {"alpha": {
            "stuck": {"stage": "in-progress", "orchestrator": {"session": sid}, "tasks": {"2": {"stage": "todo"}},
                      "needs": [need("approve the task plan", task="2"), need("soft or hard delete")]},
            "shipped": {"stage": "released"}}}
        with workspaces(spec) as root:
            async with board.Board().run_test(size=(160, 40)) as pilot:
                await settle(pilot)
                app = pilot.app
                await pilot.press("enter", "h")
                await pilot.pause()
                self.assertIn("●", cell(app, "f:stuck", 0).plain)
                self.assertNotIn("●", cell(app, "f:shipped", 0).plain)
                self.assertIn("1 open features · inbox 2", header_text(app))
                await highlight(pilot, "f:stuck")
                detail = app.screen.query_one("#detail", Static).render().plain
                for part in ("orchestrator", "approve the task plan", "(task 2)", "soft or hard delete"):
                    self.assertIn(part, detail)
                self.assertNotIn(str(root), detail)
                self.assertNotIn(sid, detail)

    async def test_workspace_release_and_close_keys(self):
        spec = {"alpha": {"ship": {"stage": "release-ready", "tasks": {"1": {"stage": "merged"}}},
                          "other": {"stage": "todo"}}}
        with workspaces(spec) as root, sending(state=state_result("expect abc\n")) as flowy:
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await settle(pilot)
                app = pilot.app
                await pilot.press("enter")
                await pilot.pause()
                await highlight(pilot, "f:ship")
                await pilot.press("R")
                await settle(pilot)
                self.assertEqual(screen_name(app), "ConfirmDialog")
                self.assertIn("Release ship?", static_text(app))
                flowy.state.assert_not_called()
                next(b for b in app.screen.query(Button) if b.label.plain == "Release ⌃s").press()
                await settle(pilot)
                self.assertEqual(screen_name(app), "WorkspaceScreen")
                self.assertEqual([c.args for c in flowy.state.call_args_list],
                                 [(root / "alpha/features/ship", "release")])

                await highlight(pilot, "f:other")
                await self.assert_notifies(pilot, "R", "not release-ready")
                self.assertEqual(screen_name(app), "WorkspaceScreen")
                self.assertEqual(flowy.state.call_count, 1)

                await pilot.press("x")
                await settle(pilot)
                self.assertEqual(screen_name(app), "CloseDialog")
                self.assertEqual(flowy.state.call_args.args,
                                 (root / "alpha/features/other", "close", "--dry-run"))

    async def test_workspaces_many_keep_legend_and_filter_on_screen(self):
        spec = {f"ws-{n:02}": {"feat": {}} for n in range(40)}
        with workspaces(spec):
            async with board.Board().run_test(size=(143, 34)) as pilot:
                await settle(pilot)
                app = pilot.app
                legend = app.screen.query_one("#legend")
                self.assertTrue(fully_visible(app, legend), legend.region)
                await pilot.press("slash")
                await pilot.pause()
                for selector in ("#legend", "#filter"):
                    widget = app.screen.query_one(selector)
                    self.assertTrue(fully_visible(app, widget), f"{selector}: {widget.region}")
                self.assertGreater(table(app).max_scroll_y, 0)

    async def test_workspaces_long_name_no_sideways_scroll(self):
        name = "a-very-long-workspace-name-" + "x" * 37
        with workspaces({name: {"feat": {}}, "short": {"feat": {}}}):
            async with board.Board().run_test(size=(143, 34)) as pilot:
                await settle(pilot)
                app = pilot.app
                self.assertEqual(table(app).max_scroll_x, 0)
                self.assertTrue(cell(app, name, 1).plain.endswith("…"), cell(app, name, 1).plain)
                self.assertIn("$0.00", region_text(app, table(app).region))

    async def test_feature_inbox_is_one_line(self):
        needs = [need("first question " + "word " * 60, task="2"), need("second question"), need("third question")]
        spec = {"alpha": {"feat": {"tasks": {"2": {"stage": "todo"}}, "needs": needs}}}
        with workspaces(spec):
            async with board.Board().run_test(size=(143, 34)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                panel = app.screen.query_one("#detail", Static)
                shown = region_text(app, panel.region)
                lines = [line.strip() for line in shown.splitlines() if line.strip().strip("─")]
                self.assertEqual(len(lines), 2, lines)
                self.assertEqual(lines[0], "#2 · Created at - · Updated at -")
                self.assertRegex(lines[1], r"^● INBOX 3  task 2 asks: first question .*… · i answer$")
                self.assertNotIn("second question", screen_text(app))

    async def test_feature_short_screen_hint(self):
        tasks = {"1": {"stage": "todo", "title": "visible row"}}
        with workspaces({"alpha": {"feat": {"tasks": tasks}}}):
            async with board.Board().run_test(size=(143, 24)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                self.assertFalse(app.screen.query_one("#chips").display)
                hint = app.screen.query_one("#hint")
                self.assertTrue(fully_visible(app, hint), hint.region)
                self.assertEqual(hint.region.height, 1)
                self.assertIn("X close feature", region_text(app, hint.region))
                self.assertIn("visible row", region_text(app, table(app).region))

    async def test_feature_card_chips_inbox_line(self):
        tasks = {"1": {"stage": "merged"}, "2": {"stage": "implementation"}, "3": {"stage": "todo"},
                 "4": {"stage": "failed"}}
        fields = {"stage": "in-progress", "issue": 65, "github_repo": "owner/repo", "budget_usd": 150,
                  "phase": "running", "updated": "2026-12-09T18:12:00", "tasks": tasks,
                  "orchestrator": {"session": "abc"}}
        for needs in ([need("should linked features show twice?", task="2")], []):
            with self.subTest(needs=len(needs)), workspaces({"alpha": {"feat": {**fields, "needs": needs}}}) as root:
                write(root, "alpha/features/feat/cost/a.json", json.dumps({"usd": 41}))
                async with board.Board().run_test(size=(143, 34)) as pilot:
                    await open_feature(pilot)
                    app = pilot.app
                    shown = screen_text(app)
                    self.assertIn("abc", app.screen.query_one("#card-orchestrator", Static).render().plain)
                    for pattern in (r"issue\s+#65", r"tasks\s+1 merged · 1 failed · 2 open",
                                    r"cost\s+\$41\.00 of \$150", r"phase\s+running", r"updated\s+2026-12-09"):
                        self.assertRegex(shown, pattern)
                    for chip in ("x close task", "X close feature"):
                        self.assertIn(chip, shown)
                        found = statics_saying(app, chip)
                        self.assertEqual(len(found), 1, chip)
                        self.assertTrue(found[0].styles.border_top[0], f"{chip} is not bordered")
                    if needs:
                        for part in ("● INBOX 1", "should linked features show twice?", "i answer"):
                            self.assertIn(part, shown)
                    else:
                        self.assertNotIn("INBOX", shown)

    async def test_feature_screen_timeline(self):
        spec = {"alpha": {"feat": {"stage": "in-progress", "tasks": {"1": {"stage": "todo", "title": "task 1"}}}}}
        with workspaces(spec):
            async with board.Board().run_test(size=(143, 34)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                steps = list(app.screen.query(".step"))
                self.assertEqual(len(steps), 6)
                texts = [s.render().plain for s in steps]
                for text in texts[:3]:
                    self.assertTrue(text.startswith("✓ "), texts)
                self.assertEqual(texts[3:], ["In progress", "Release Ready", "Released"])
                self.assertEqual([s.has_class("-now") for s in steps], [False] * 3 + [True] + [False] * 2)
                self.assertIs(app.focused, table(app))

    async def test_feature_screen_timeline_closed(self):
        with workspaces({"alpha": {"feat": {"stage": "closed"}}}):
            async with board.Board().run_test(size=(143, 34)) as pilot:
                await settle(pilot)
                await pilot.press("enter")
                await pilot.pause()
                await pilot.press("h")  # closed features are hidden until asked for
                await settle(pilot)
                await highlight(pilot, "f:feat")
                await pilot.press("enter")
                await pilot.pause()
                app = pilot.app
                self.assertEqual(screen_name(app), "FeatureScreen")
                steps = list(app.screen.query(".step"))
                self.assertEqual(len(steps), 6)
                self.assertEqual(steps[3].render().plain, "Closed")
                self.assertEqual([s.has_class("-now") for s in steps], [False] * 3 + [True] + [False] * 2)

    async def test_feature_timeline_refresh(self):
        with workspaces({"alpha": {"feat": {"stage": "planning"}}}) as root:
            async with board.Board().run_test(size=(143, 34)) as pilot:
                await open_feature(pilot)
                app = pilot.app

                def current():
                    return [s.render().plain for s in app.screen.query(".step") if s.has_class("-now")]

                self.assertEqual(current(), ["Planning"])
                edit_state(root / "alpha/features/feat", lambda s: s.update(stage="release-ready"))
                await refresh(pilot)
                self.assertEqual(current(), ["Release Ready"])
                self.assertEqual(next(iter(app.screen.query(".step"))).render().plain, "✓ To Do")

    async def test_feature_failed_hint(self):
        tasks = {"1": {"stage": "failed", "pr": 72, "issue": 69, "title": "migrate", "note": "tests fail"},
                 "2": {"stage": "failed", "issue": 69},
                 "3": {"stage": "failed"}}
        with workspaces({"alpha": {"feat": {"github_repo": "owner/repo", "tasks": tasks}}}):
            async with board.Board().run_test(size=(160, 40)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                for n, hint in (("1", "t retry · x close (closes PR #72 and issue #69)"),
                                ("2", "t retry · x close (closes issue #69)"),
                                ("3", "t retry · x close")):
                    self.assertEqual(heading_text(app, f"g:hint:{n}").plain.strip(), hint)
                self.assertTrue(any("migrate" in r and "tests fail" in r for r in row_texts(app)), row_texts(app))

    async def test_feature_sync_box(self):
        done = state_result("task 2: todo -> implementation\nok\n")
        with workspaces({"alpha": {"feat": {"tasks": {"1": {"stage": "pr-review"}}}}}) as root, \
                mock.patch.object(board_sync, "sync_now", return_value=done):
            async with board.Board().run_test(size=(160, 40)) as pilot:
                await open_feature(pilot)
                app = pilot.app

                def box():
                    return app.screen.query_one("#change", Static)

                self.assertFalse(box().display)
                line = "feat: task 1: pr-review -> merged"
                app.on_sync_result(board_sync.TickResult(
                    changes=[line], by_feature={root / "alpha/features/feat": line}))
                await settle(pilot)
                self.assertTrue(box().display)
                self.assertRegex(box().render().plain,
                                 r"^⟳ auto-sync · \d\d:\d\d:\d\d · task 1: pr-review -> merged$")
                await pilot.press("S")  # a sync of this feature shows in the box too
                await settle(pilot)
                self.assertRegex(box().render().plain,
                                 r"^⟳ auto-sync · \d\d:\d\d:\d\d · task 2: todo -> implementation$")

    async def test_task_boxes_and_footer(self):
        noted = {"stage": "pr-review", "title": "screens", "pr": 149, "note": "waiting for review"}
        for task in (noted, {k: v for k, v in noted.items() if k != "note"}):
            with self.subTest(note="note" in task), \
                    workspaces({"alpha": {"feat": {"github_repo": "owner/repo", "tasks": {"1": task}}}}):
                async with board.Board().run_test(size=(143, 34)) as pilot:
                    await open_task(pilot)
                    app = pilot.app
                    self.assertIn("#1 screens", header_text(app))
                    shown = screen_text(app)
                    self.assertIn("FILES", shown)
                    self.assertIn("NEXT", shown)
                    self.assertIn("/flowy-pr-fixer 149", shown)
                    boxes = ["#files", "#next"]
                    if "note" in task:
                        boxes.append("#note")
                        self.assertIn("NOTE", shown)
                        self.assertIn("waiting for review", shown)
                    else:
                        self.assertNotIn("NOTE", shown)
                    for selector in boxes:
                        self.assertTrue(app.screen.query_one(selector).styles.border_top[0], selector)
                    now, later = statics_saying(app, "PR review"), statics_saying(app, "Testing")
                    self.assertEqual((len(now), len(later)), (1, 1))
                    self.assertTrue(now[0].styles.border_top[0])
                    self.assertNotEqual(now[0].styles.background, later[0].styles.background)
                    footer = [key for key, _ in shown_bindings(app)]
                    self.assertIn("F", footer)
                    self.assertIn("x", footer)

    async def test_pr_draft_marker(self):
        spec = {"alpha": {"feat": {"github_repo": "owner/repo", "tasks": {
            "1": {"stage": "pr-review", "pr": 149}, "2": {"stage": "merged", "pr": 149}}}}}
        with workspaces(spec):
            async with board.Board().run_test(size=(143, 34)) as pilot:
                await open_task(pilot)
                app = pilot.app

                async def show(drafts):
                    app.drafts = drafts
                    app.refresh_screens()
                    await settle(pilot)
                    return screen_text(app)

                self.assertIn("#149 open · draft", await show({("owner/repo", 149)}))
                shown = await show(set())
                self.assertIn("#149 open", shown)
                self.assertNotIn("draft", shown)
                self.assertNotIn("(open)", shown)
                self.assertNotIn("draft", await show({("other/repo", 149)}))
                await pilot.press("escape")
                await pilot.pause()
                await open_row(pilot, "t:2")
                shown = await show({("owner/repo", 149)})
                self.assertIn("merged", shown)
                self.assertNotIn("draft", shown)

    async def test_pr_draft_marker_older_pr_values(self):
        for pr in ("149", "https://github.com/owner/repo/pull/149"):
            spec = {"alpha": {"feat": {"github_repo": "owner/repo",
                                       "tasks": {"1": {"stage": "pr-review", "pr": pr}}}}}
            with self.subTest(pr=pr), workspaces(spec):
                async with board.Board().run_test(size=(143, 34)) as pilot:
                    await open_task(pilot)
                    app = pilot.app
                    app.drafts = {("owner/repo", 149)}
                    app.refresh_screens()
                    await settle(pilot)
                    self.assertIn("#149 open · draft", screen_text(app))

    async def test_drafts_replaced_per_repo(self):
        spec = {"alpha": {"feat": {"github_repo": "owner/repo", "tasks": {"1": {"stage": "pr-review", "pr": 149}}}}}
        draft = {("owner/repo", 149)}
        with workspaces(spec):
            async with board.Board().run_test(size=(143, 34)) as pilot:
                await open_task(pilot)
                app = pilot.app

                async def tick(**result):
                    app.on_sync_result(board_sync.TickResult(**result))
                    await settle(pilot)
                    return screen_text(app)

                self.assertIn("#149 open · draft", await tick(drafts=set(draft), listed={"owner/repo"}))
                # a tick of another repo keeps this one's entries
                self.assertIn("#149 open · draft", await tick(drafts={("o/s", 1)}, listed={"o/s"}))
                shown = await tick(listed={"owner/repo"})  # the PR is ready now
                self.assertIn("#149 open", shown)
                self.assertNotIn("draft", shown)
                self.assertEqual(app.drafts, {("o/s", 1)})
                await tick(drafts=set(draft), listed={"owner/repo"})
                self.assertIn("#149 open · draft", await tick(failures=["owner/repo: timeout"]))
                self.assertLessEqual(draft, app.drafts)

    async def assert_notifies(self, pilot, key, text):
        pilot.app.clear_notifications()
        await pilot.press(key)
        await settle(pilot)
        self.assertTrue(any(text in m for m in notes(pilot.app)), f"{key}: {text!r} not in {notes(pilot.app)}")


def heading_text(app, key):
    """The heading row's text: the cells that are not empty, as the table draws them."""
    cells = [rendered(c) for c in table(app).get_row(key)]
    found = [c for c in cells if c.plain.strip()]
    assert len(found) == 1, [c.plain for c in cells]
    return found[0]


def colours(text):
    """The foreground colours the Text uses, as #rrggbb."""
    styles = [Style.parse(str(s)) for s in (text.style, *(span.style for span in text.spans)) if str(s)]
    return {s.color.triplet.hex for s in styles if s.color}


def shown_bindings(app):
    """(key, description) of the footer, left to right."""
    return [(k.key_display, k.description.lower()) for k in app.screen.query_one(Footer).query(FooterKey)]


def fully_visible(app, widget):
    """Whether the whole widget is on screen: not clipped by a scroll area or pushed off the dialog."""
    region = widget.region
    if not region.area or not app.screen.region.contains_region(region):
        return False
    try:
        return app.screen.find_widget(widget).visible_region == region
    except NoWidget:
        return False


@unittest.skipIf(board is None, "textual is not installed")
class DesignTest(BoardCase):
    async def test_theme_and_no_palette(self):
        with workspaces({"alpha": {"feat": {}}}):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                app = pilot.app
                self.assertEqual(app.theme, "flowy")
                self.assertEqual(app.current_theme.background, "#0f1115")
                self.assertFalse(app.ENABLE_COMMAND_PALETTE)

    def assert_header_bar(self, app):
        statics = header_statics(app)
        top = min(w.region.y for w in statics)
        row = sorted((w for w in statics if w.region.y == top), key=lambda w: w.region.x)
        self.assertGreaterEqual(len(row), 2, header_text(app))
        left, right = row[0], row[1:]
        self.assertTrue(left.render().plain.startswith("flowy board › "), left.render().plain)
        self.assertIn("auto-sync 10s", " ".join(w.render().plain for w in right))
        self.assertNotIn("auto-sync", left.render().plain)
        self.assertIn("auto-sync 10s", region_text(app, header(app).region))

    async def test_header_bar(self):
        with workspaces({"alpha": {"feat": {}}}):
            async with board.Board().run_test(size=(143, 34)) as pilot:
                await settle(pilot)
                app = pilot.app
                for name in ("WorkspacesScreen", "FeatureScreen"):
                    if name == "FeatureScreen":
                        await open_feature(pilot)
                    with self.subTest(name):
                        self.assertEqual(screen_name(app), name)
                        app.failures = []
                        app.refresh_screens()
                        await settle(pilot)
                        self.assert_header_bar(app)
                        self.assertEqual(header(app).region.height, 1)
                        self.assertNotIn("sync failed", header_text(app))

                        app.failures = ["o/r: timeout"]
                        app.refresh_screens()
                        await settle(pilot)
                        self.assert_header_bar(app)
                        self.assertEqual(header(app).region.height, 2)
                        self.assertIn("sync failed: o/r: timeout", region_text(app, header(app).region))

    async def test_footer_key_order(self):
        expected = {
            "WorkspacesScreen": [("⏎", "open"), ("i", "inbox"), ("!", "needs you only"), ("h", "released"),
                                 ("/", "filter"), ("g", "refresh"), ("q", "quit")],
            "WorkspaceScreen": [("⏎", "open feature"), ("esc", "back"), ("f", "orchestrator session"),
                                ("p", "plan"), ("s", "specs"), ("c", "cost"), ("i", "inbox"), ("t", "statistics"), ("R", "release"),
                                ("x", "close"), ("u", "open link"), ("h", "released")],
            "FeatureScreen": [("⏎", "open task"), ("esc", "back"), ("j", "task session"), ("d", "diff"),
                              ("u", "open link"), ("v", "task page"), ("g", "refresh")],
            "TaskScreen": [("esc", "back"), ("j", "jump to session"), ("u", "open pr"), ("s", "start"), ("F", "fix pr comments"),
                           ("x", "close task"), ("w", "clear worktree"), ("v", "task page"), ("g", "refresh")],
            "InboxScreen": [("⏎", "answer / open review"), ("j", "jump to session"), ("esc", "back")],
        }
        spec = {"alpha": {"feat": {"tasks": {"1": {"stage": "todo"}}, "needs": [board_need()]}}}
        with workspaces(spec):
            async with board.Board().run_test(size=(200, 40)) as pilot:
                await settle(pilot)
                app = pilot.app

                async def check(name):
                    with self.subTest(name):
                        self.assertEqual(screen_name(app), name)
                        self.assertEqual(shown_bindings(app), expected[name])

                await check("WorkspacesScreen")
                await pilot.press("enter")
                await pilot.pause()
                await check("WorkspaceScreen")
                await pilot.press("enter")
                await pilot.pause()
                await check("FeatureScreen")
                await pilot.press("enter")
                await pilot.pause()
                await check("TaskScreen")
                await pilot.press("escape", "i")
                await pilot.pause()
                await check("InboxScreen")

    async def test_hidden_bindings_still_work(self):
        spec = {"alpha": {"feat": {"tasks": {"1": {"stage": "todo"}}}}}
        overlay = mock.Mock(return_value=True)
        with workspaces(spec) as root, mock.patch.object(agterm, "overlay", overlay):
            write(root, "alpha/features/feat/1_plan.md", "plan")
            async with board.Board().run_test() as pilot:
                await open_feature(pilot)
                await pilot.press("p")  # not in the Feature footer
                await settle(pilot)
                overlay.assert_called_once()
                await pilot.press("i")
                await pilot.pause()
                self.assertEqual(screen_name(pilot.app), "InboxScreen")
                await pilot.press("q")  # not in the Inbox footer
                await pilot.pause()
                self.assertFalse(pilot.app.is_running)

    async def test_group_headings_glyph_count(self):
        tasks = {"1": {"stage": "failed"}, "2": {"stage": "todo"}, "3": {"stage": "merged"}}
        # a failed task makes its feature blocked
        features = {"stuck": {"stage": "in-progress", "tasks": tasks}}
        red, green, yellow = "#ff7b72", "#7ee787", "#e3b341"
        with workspaces({"alpha": features}):
            async with board.Board().run_test(size=(143, 34)) as pilot:
                await settle(pilot)
                app = pilot.app
                await pilot.press("enter")
                await pilot.pause()
                await highlight(pilot, "f:stuck")
                await pilot.press("enter")
                await pilot.pause()
                self.assert_headings(app, {"g:failed": ("✕ FAILED / ◆ BLOCKED / ⧖ STALLED (1)", red),
                                           "g:active": ("▶ ACTIVE (1)", green),
                                           "g:merged": ("✓ MERGED (1)", yellow)})

    def assert_headings(self, app, expected):
        self.assertEqual([k for k in keys(app) if k.startswith("g:") and not k.startswith("g:hint:")],
                         list(expected))
        shown = region_text(app, table(app).region)
        for key, (title, colour) in expected.items():
            with self.subTest(key):
                text = heading_text(app, key)
                self.assertEqual(text.plain.strip(), title)
                self.assertIn(title, shown)  # nothing is cut off
                self.assertEqual(colours(text), {colour})

    async def test_money_and_titles_fit(self):
        long = "word " * 40
        features = {"cheap": {"stage": "in-progress", "budget_usd": 15, "title": "short"},
                    "dear": {"stage": "in-progress", "budget_usd": 300, "title": long,
                             "tasks": {"1": {"stage": "failed", "title": long}}}}
        with workspaces({"alpha": features}) as root:
            write(root, "alpha/features/dear/cost/a.json", json.dumps({"usd": 54.6}))
            async with board.Board().run_test(size=(143, 34)) as pilot:
                await settle(pilot)
                app = pilot.app
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(table(app).max_scroll_x, 0)
                shown = region_text(app, table(app).region)
                for key, money in (("f:cheap", "$0.00 / $15"), ("f:dear", "$54.60 / $300")):
                    self.assertIn(money, [rendered(c).plain for c in table(app).get_row(key)])
                    self.assertIn(money, shown)
                self.assert_shortened(app, "f:dear", shown)

                await highlight(pilot, "f:dear")
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(table(app).max_scroll_x, 0)
                self.assert_shortened(app, "t:1", region_text(app, table(app).region))

                await pilot.press("i")
                await pilot.pause()
                self.assertEqual(table(app).max_scroll_x, 0)
                shown = region_text(app, table(app).region)
                first, second = row_lines(app, "t:dear:1")
                self.assertIn("word ", first)
                self.assertTrue(first.endswith("…"), first)
                self.assertIn(first, shown)
                self.assertTrue(second.endswith("Failed"), second)
                self.assertIn(second, shown)

    def assert_shortened(self, app, key, shown):
        """The row's long title ends with … on screen, and the row's last cell is not cut."""
        cells = [rendered(c).plain for c in table(app).get_row(key)]
        title = [c for c in cells if "word " in c]
        self.assertEqual(len(title), 1, cells)
        self.assertTrue(title[0].endswith("…"), title[0])
        self.assertIn(title[0], shown)

    def assert_dialog(self, app):
        buttons = list(app.screen.query(Button))
        self.assertGreaterEqual(len(buttons), 2)
        for button in buttons:
            self.assertTrue(fully_visible(app, button), f"{button.label.plain}: {button.region} on {app.screen.region}")
        for field in app.screen.query("Input, TextArea"):
            if not all(w.display for w in field.ancestors_with_self):
                continue
            siblings = [w for w in field.parent.children if w.display]
            at = siblings.index(field)
            label = siblings[at - 1] if at else None
            self.assertIsInstance(label, Static, f"no label above {field}")
            self.assertTrue(label.render().plain.strip(), f"empty label above {field}")
            self.assertLessEqual(label.region.bottom, field.region.y, f"label of {field} is not above it")

    async def assert_scrolls(self, pilot):
        """The body overflows and scrolling it brings its last child into view."""
        app = pilot.app
        body = app.screen.query_one(".body")
        self.assertGreater(body.max_scroll_y, 0, f"body {body.region} never scrolls")
        body.scroll_end(animate=False, immediate=True)
        await pilot.pause()
        last = [w for w in body.query(Static) if w.region.area or w.virtual_region.area][-1]
        self.assertTrue(body.region.overlaps(last.region), f"last body child {last} at {last.region}")
        self.assertGreater(app.screen.find_widget(last).visible_region.area, 0)

    async def test_dialog_buttons_visible(self):
        tasks = {str(n): {"stage": "todo", "title": f"task {n}"} for n in range(1, 14)}
        spec = {"alpha": {"feat": {"stage": "in-progress", "tasks": tasks,
                                   "needs": [board_need(text="line\n" * 40, options=["Soft", "Hard"])]}}}
        dry = state_result("".join(f"gh issue close {n} -R owner/repo\n" for n in range(40)) + "expect abc\n")
        for size in ((143, 34), (100, 30)):
            with self.subTest(size=size), workspaces(spec), \
                    mock.patch.object(agterm, "has_agterm", return_value=True), \
                    mock.patch.object(agterm, "run_flowy_state", return_value=dry):
                async with board.Board().run_test(size=size) as pilot:
                    await open_feature(pilot)
                    app = pilot.app
                    for key, name, mode in (("a", "ChangePlanDialog", "add"), ("e", "ChangePlanDialog", "revise"),
                                            ("X", "CloseDialog", "close")):
                        await pilot.press(key)
                        await settle(pilot)
                        with self.subTest(mode):
                            self.assertEqual(screen_name(app), name)
                            self.assert_dialog(app)
                            self.assertLessEqual(app.screen.query_one(".body").region.bottom,
                                                 app.screen.query_one(".fixed").region.y)
                            if mode != "revise":  # revise is short enough to fit
                                await self.assert_scrolls(pilot)
                                self.assert_dialog(app)
                            if name == "ChangePlanDialog":
                                tabs = [app.screen.query_one(f"#{m}-mode").region for m in ("add", "revise")]
                                self.assertFalse(tabs[0].intersection(tabs[1]), tabs)
                            else:  # outside the scroll area
                                for widget in (app.screen.query_one(Switch), app.screen.query_one(Input)):
                                    self.assertTrue(fully_visible(app, widget), widget)
                        await pilot.press("escape")
                        await pilot.pause()
                    with self.subTest("answer"):
                        await pilot.press("i")
                        await pilot.pause()
                        await open_row(pilot, "n:feat:q1")
                        self.assertEqual(screen_name(app), "InboxScreen")
                        form = app.screen.query_one(AnswerForm)
                        self.assert_dialog(app)
                        self.assertLessEqual(form.query_one(".body").region.bottom,
                                             form.query_one(".fixed").region.y)
                        await self.assert_scrolls(pilot)

    async def test_short_dialog_fits_its_content(self):
        spec = {"alpha": {"feat": {"needs": [board_need(options=["Soft", "Hard"])]}}}
        with workspaces(spec), mock.patch.object(agterm, "has_agterm", return_value=True):
            async with board.Board().run_test(size=(143, 50)) as pilot:
                await open_inbox(pilot)
                await open_row(pilot, "n:feat:q1")
                body = pilot.app.screen.query_one(".body")
                self.assertEqual(body.max_scroll_y, 0)
                preview = pilot.app.screen.query_one("#preview")
                self.assertTrue(fully_visible(pilot.app, preview), preview.region)

    async def test_close_busy_and_failure_visible(self):
        spec = {"alpha": {"feat": {"stage": "in-progress", "tasks": {"1": {"stage": "todo"}}}}}
        dry = state_result("".join(f"gh issue close {n} -R owner/repo\n" for n in range(40)) + "expect abc\n")
        failed = state_result("".join(f"FAILED gh issue close {n}\n" for n in range(20)), code=1)
        for size in ((143, 34), (100, 30), (40, 20)):
            release = threading.Event()

            def run_state(fdir, *args, **kwargs):
                if "--dry-run" in args:
                    return dry
                release.wait(5)
                return failed

            with self.subTest(size=size), workspaces(spec), \
                    mock.patch.object(agterm, "run_flowy_state", side_effect=run_state):
                async with board.Board().run_test(size=size) as pilot:
                    await open_feature(pilot)
                    await pilot.press("X")
                    await settle(pilot)
                    app = pilot.app
                    for selector in ("#busy", "#error-box"):  # no blank rows while there is nothing to show
                        self.assertEqual(app.screen.query_one(selector).region.height, 0, selector)
                    preview = app.screen.query_one(".body")
                    self.assertGreaterEqual(preview.region.height, 5, "the preview of the actions")
                    await pilot.press("ctrl+s")
                    await pilot.pause()
                    try:
                        busy = app.screen.query_one("#busy")
                        self.assertTrue(fully_visible(app, busy), f"closing… at {busy.region}")
                        self.assertIn("closing…", region_text(app, busy.region))
                    finally:
                        release.set()
                    await settle(pilot)
                    error = app.screen.query_one("#error")
                    self.assertIn("FAILED gh issue close 0", region_text(app, app.screen.region))
                    box = error.parent
                    self.assertTrue(fully_visible(app, box), f"failure at {box.region}")
                    self.assertGreaterEqual(preview.region.height, 3, "the preview under the error")
                    box.scroll_end(animate=False, immediate=True)
                    await pilot.pause()
                    self.assertIn("FAILED gh issue close 19", region_text(app, box.region))
                    for button in app.screen.query(Button):
                        self.assertTrue(fully_visible(app, button), button.region)

    async def test_dialog_border_and_width(self):
        spec = {"alpha": {"feat": {"stage": "in-progress", "needs": [board_need(options=["Soft", "Hard"])]}}}
        with workspaces(spec), mock.patch.object(agterm, "has_agterm", return_value=True), \
                mock.patch.object(agterm, "run_flowy_state", return_value=state_result("expect abc\n")):
            async with board.Board().run_test(size=(143, 34)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                for key, colour in (("a", "primary"), ("X", "error")):
                    await pilot.press(key)
                    await settle(pilot)
                    with self.subTest(key=key):
                        dialog = app.screen.query_one(".dialog")
                        self.assertEqual(dialog.styles.border_top[1].hex, app.get_css_variables()[colour])
                        self.assertEqual(dialog.region.width, 100)
                    await pilot.press("escape")
                    await pilot.pause()

    async def test_header_long_crumbs_keep_status(self):
        ws, name = "customer-service-" + "w" * 40, "adr-0005-headless-coordinator-" + "f" * 40
        with workspaces({ws: {name: {}}}):
            async with board.Board().run_test(size=(100, 30)) as pilot:
                await open_feature(pilot, name)
                app = pilot.app
                self.assertEqual(screen_name(app), "FeatureScreen")
                status = app.screen.query_one("#status").render().plain
                shown = region_text(app, header(app).region)
                self.assertIn("auto-sync 10s", status)
                self.assertIn(status, shown)
                self.assertIn("flowy board › ", shown)
                self.assertIn("…", shown)


NARROW_SIZES = ((45, 30), (79, 30), (80, 30), (45, 24), (40, 20), (30, 15))


def layout_overflow(app, width, height=None):
    """The widgets of the screen that reach past the terminal's width (and height)."""
    bad = []
    for w in app.screen.walk_children():
        r = w.region
        # the footer and the task's timeline scroll sideways on purpose
        if any(isinstance(a, Footer) or a.id == "timeline" for a in w.ancestors_with_self):
            continue
        if r.area and (r.right > width or (height is not None and r.bottom > height)):
            bad.append((w, r))
    return bad


@unittest.skipIf(board is None, "textual is not installed")
class NarrowLayoutTest(BoardCase):
    """Below theme.NARROW_COLS columns the panes stack; at and above it the wide layout stays."""

    FEATURE_SPEC = {"alpha": {"feat": {"stage": "in-progress", "tasks": {"1": {"stage": "todo", "title": "task 1"}},
                                       "needs": [board_need()]}}}

    def test_narrow_threshold(self):
        import theme
        self.assertEqual(theme.NARROW_COLS, 80)

    async def test_workspaces_narrow_stacks_panel(self):
        with workspaces({"alpha": {"feat": {}}}):
            async with board.Board().run_test(size=(45, 24)) as pilot:
                await settle(pilot)
                app = pilot.app
                t, panel = table(app), app.screen.query_one("#panel")
                self.assertTrue(app.has_class("-narrow"))
                self.assertGreaterEqual(panel.region.y, t.region.bottom)
                self.assertGreaterEqual(panel.region.height, 3)
                self.assertLessEqual(panel.region.bottom, 24)
                self.assertGreaterEqual(app.screen.query_one("#main").region.height, 5)
                self.assertIs(app.focused, t)
                await pilot.press("tab")
                await pilot.pause()
                self.assertIsNot(app.focused, t)
                self.assertTrue(panel in app.focused.ancestors_with_self or app.focused is panel)

    async def test_inbox_narrow_stacks_detail(self):
        with workspaces({"alpha": {"feat": {"needs": [board_need(options=["Soft", "Hard"])]}}}):
            async with board.Board().run_test(size=(45, 24)) as pilot:
                await open_inbox(pilot)
                app = pilot.app
                self.assertEqual(screen_name(app), "InboxScreen")
                left, right = app.screen.query_one("#inbox-list"), app.screen.query_one("#inbox-right")
                self.assertGreaterEqual(right.region.y, left.region.bottom)
                self.assertEqual(left.region.width, 45)
                await open_row(pilot, "n:feat:q1")
                self.assertEqual(len(forms(app)), 1)
                self.assertEqual(layout_overflow(app, 45), [])

    async def test_task_feature_narrow(self):
        with workspaces(self.FEATURE_SPEC):
            async with board.Board().run_test(size=(45, 24)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                self.assertEqual(screen_name(app), "FeatureScreen")
                card = app.screen.query_one("#card")
                self.assertEqual(len({c.region.x for c in card.children}), 1)
                self.assertGreaterEqual(table(app).region.height - 1, 3)
                self.assertEqual(layout_overflow(app, 45), [])
                await open_row(pilot, "t:1")
                self.assertEqual(screen_name(app), "TaskScreen")
                boxes = app.screen.query_one("#boxes")
                self.assertEqual(len({c.region.x for c in boxes.children}), 1)
                self.assertGreater(app.screen.query_one("#files").region.y, app.screen.query_one("#facts").region.y)
                self.assertEqual(layout_overflow(app, 45), [])

    async def test_feature_timeline_narrow(self):
        for size in ((45, 24), (90, 40)):
            with self.subTest(size=size), workspaces(self.FEATURE_SPEC):
                async with board.Board().run_test(size=size) as pilot:
                    await open_feature(pilot)
                    app = pilot.app
                    steps = list(app.screen.query(".step"))
                    self.assertEqual(len(steps), 6)
                    for step in steps:
                        self.assertTrue(step.region.area, step)
                        self.assertGreaterEqual(step.region.x, 0, step)
                        self.assertLessEqual(step.region.right, size[0], step)
                    if size == (45, 24):
                        # the header row of the table plus at least one task row
                        self.assertGreaterEqual(table(app).region.height, 2)
                        self.assertLessEqual(table(app).region.bottom, size[1])
                        self.assertIn("task 1", region_text(app, table(app).region))

    async def test_feature_timeline_short_keeps_task_rows(self):
        """At 30 rows the timeline must not push the task rows off the screen."""
        with workspaces(self.FEATURE_SPEC):
            async with board.Board().run_test(size=(100, 30)) as pilot:
                await open_feature(pilot)
                self.assertIn("task 1", region_text(pilot.app, table(pilot.app).region))

    async def test_feature_timeline_narrow_sync_keeps_task_rows(self):
        """A wrapped title and an auto-sync change still leave a task row at 45x24."""
        spec = {"alpha": {"feat": {"stage": "release-ready", "title": "Finish the staged migration for the service",
                                   "tasks": {"1": {"stage": "todo", "title": "task 1"}}}}}
        with workspaces(spec) as root:
            async with board.Board().run_test(size=(45, 24)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                line = "feat: task 1: ai-review -> pr-review"
                app.on_sync_result(board_sync.TickResult(
                    changes=[line], by_feature={root / "alpha/features/feat": line}))
                await settle(pilot)
                self.assertTrue(app.screen.query_one("#change").display)
                self.assertIn("task 1", region_text(app, table(app).region))

    async def test_feature_timeline_wide_and_compact_on_resize(self):
        with workspaces({"alpha": {"feat": {"stage": "released"}}}):
            async with board.Board().run_test(size=(107, 40)) as pilot:
                await settle(pilot)
                await pilot.press("enter")
                await pilot.pause()
                await pilot.press("h")  # released features are hidden until asked for
                await settle(pilot)
                await highlight(pilot, "f:feat")
                await pilot.press("enter")
                await pilot.pause()
                app = pilot.app
                self.assertEqual(screen_name(app), "FeatureScreen")

                def regions():
                    return [s.region for s in app.screen.query(".step")]

                for width, one_row in ((107, True), (106, False), (107, True)):
                    with self.subTest(width=width, one_row=one_row):
                        await pilot.resize_terminal(width, 40)
                        await settle(pilot)
                        self.assertEqual(len({r.y for r in regions()}) == 1, one_row, regions())
                        for region in regions():
                            self.assertTrue(region.area, regions())
                            self.assertLessEqual(region.right, width, regions())

    async def test_dialogs_fit_narrow(self):
        spec = {"alpha": {"feat": {"stage": "release-ready", "tasks": {"1": {"stage": "merged"}}}}}
        with workspaces(spec), mock.patch.object(agterm, "has_agterm", return_value=True), \
                mock.patch.object(agterm, "run_flowy_state", return_value=state_result("expect abc\n")):
            async with board.Board().run_test(size=(40, 20)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                for key, name in (("R", "ConfirmDialog"), ("X", "CloseDialog"), ("a", "ChangePlanDialog")):
                    await pilot.press(key)
                    await settle(pilot)
                    with self.subTest(name):
                        self.assertEqual(screen_name(app), name)
                        self.assertEqual(layout_overflow(app, 40), [])
                        for button in app.screen.query(Button):
                            self.assertLessEqual(button.region.bottom, 20, button)
                    await pilot.press("escape")
                    await pilot.pause()

    async def test_wide_layout_unchanged(self):
        spec = {"alpha": {"feat": {"stage": "in-progress", "tasks": {"1": {"stage": "todo", "title": "task 1"}},
                                   "needs": [board_need()]}}}
        for size in ((80, 30), (160, 40)):
            with self.subTest(size=size), workspaces(spec):
                async with board.Board().run_test(size=size) as pilot:
                    await settle(pilot)
                    app = pilot.app
                    self.assertFalse(app.has_class("-narrow"))
                    self.assertEqual(app.screen.query_one("#panel").region.width, 40)
                    self.assertEqual(app.screen.query_one("#main").region.y, app.screen.query_one("#panel").region.y)
                    await pilot.press("i")
                    await pilot.pause()
                    left, right = app.screen.query_one("#inbox-list"), app.screen.query_one("#inbox-right")
                    self.assertEqual(left.region.width, 52)
                    self.assertEqual(left.region.y, right.region.y)
                    await open_row(pilot, "n:feat:q1")
                    self.assertEqual(len(forms(app)), 1)
                    await pilot.press("escape")
                    await pilot.pause()
                    await pilot.press("escape")
                    await pilot.pause()
                    await pilot.press("enter")
                    await pilot.pause()
                    await highlight(pilot, "f:feat")
                    await pilot.press("enter")
                    await pilot.pause()
                    self.assertEqual(screen_name(app), "FeatureScreen")
                    columns = {c.region.x for c in app.screen.query_one("#card").children}
                    self.assertEqual(len(columns), 4)
                    await open_row(pilot, "t:1")
                    self.assertEqual(screen_name(app), "TaskScreen")
                    self.assertEqual(app.screen.query_one("#files").region.width, 42)
                    self.assertEqual(app.screen.query_one("#files").region.y,
                                     app.screen.query_one("#facts").region.y)

    @staticmethod
    def title_width(app):
        t = table(app)
        return t.columns[list(t.columns)[1]].get_render_width(t)

    def assert_title_fits(self, app):
        t = table(app)
        self.assertLessEqual(self.title_width(app), t.size.width)

    async def test_resize_switches_layout_keeps_state(self):
        spec = {"alpha": {"feat": {}, "other": {}}, "beta": {"feat": {}}}
        with workspaces(spec):
            async with board.Board().run_test(size=(79, 30)) as pilot:
                await settle(pilot)
                app = pilot.app
                await highlight(pilot, "beta")
                self.assertTrue(app.has_class("-narrow"))
                self.assertGreaterEqual(app.screen.query_one("#panel").region.y, table(app).region.bottom)
                self.assert_title_fits(app)
                narrow_title = self.title_width(app)
                await pilot.resize_terminal(80, 30)
                await settle(pilot)
                self.assertFalse(app.has_class("-narrow"))
                self.assertEqual(app.screen.query_one("#panel").region.width, 40)
                self.assertEqual(table(app).cursor_row, table(app).get_row_index("beta"))
                self.assert_title_fits(app)
                self.assertNotEqual(self.title_width(app), narrow_title)  # refilled for the new width
                await pilot.resize_terminal(79, 30)
                await settle(pilot)
                self.assertTrue(app.has_class("-narrow"))
                self.assertEqual(table(app).cursor_row, table(app).get_row_index("beta"))
                self.assert_title_fits(app)
                self.assertEqual(self.title_width(app), narrow_title)
        with workspaces({"alpha": {"feat": {"needs": [board_need(options=["Soft", "Hard"])]}}}):
            async with board.Board().run_test(size=(79, 30)) as pilot:
                await open_inbox(pilot)
                app = pilot.app
                await open_row(pilot, "n:feat:q1")
                note = app.screen.query_one(AnswerForm).query(Input).first()
                note.value = "kept text"
                await pilot.resize_terminal(80, 30)
                await settle(pilot)
                self.assertFalse(app.has_class("-narrow"))
                self.assertEqual(len(forms(app)), 1)
                self.assertEqual(app.screen.query_one(AnswerForm).query(Input).first().value, "kept text")
                await pilot.resize_terminal(79, 30)
                await settle(pilot)
                self.assertEqual(app.screen.query_one(AnswerForm).query(Input).first().value, "kept text")

    async def test_min_and_below_min(self):
        with workspaces(self.FEATURE_SPEC):
            async with board.Board().run_test(size=(40, 20)) as pilot:
                await open_feature(pilot)
                self.assertEqual(layout_overflow(pilot.app, 40), [])
                await open_row(pilot, "t:1")
                self.assertEqual(layout_overflow(pilot.app, 40), [])
                await pilot.press("escape")
                await pilot.press("i")
                await pilot.pause()
                self.assertEqual(layout_overflow(pilot.app, 40), [])
        with workspaces(self.FEATURE_SPEC):
            async with board.Board().run_test(size=(30, 15)) as pilot:
                await open_feature(pilot)
                await open_row(pilot, "t:1")
                await pilot.press("q")

    async def test_narrow_long_and_empty_content(self):
        long = "long-" * 24
        spec = {"alpha": {long: {"stage": "in-progress", "needs": [board_need(text=long)],
                                 "tasks": {"1": {"stage": "todo", "title": long}}}}}
        with workspaces(spec):
            async with board.Board().run_test(size=(45, 24)) as pilot:
                await settle(pilot)
                app = pilot.app
                self.assertEqual(layout_overflow(app, 45), [])
                await pilot.press("i")
                await pilot.pause()
                self.assertEqual(layout_overflow(app, 45), [])
                await pilot.press("escape")
                await pilot.press("enter")
                await pilot.pause()
                await highlight(pilot, f"f:{long}")
                await pilot.press("enter")
                await pilot.pause()
                self.assertEqual(layout_overflow(app, 45), [])
                await open_row(pilot, "t:1")
                self.assertEqual(screen_name(app), "TaskScreen")
                self.assertEqual(layout_overflow(app, 45), [])
        with workspaces({}):  # zero workspaces
            async with board.Board().run_test(size=(45, 24)) as pilot:
                await settle(pilot)
                self.assertEqual(layout_overflow(pilot.app, 45), [])
                await pilot.press("i")
                await pilot.pause()
        with workspaces({"alpha": {"feat": {}}}):  # zero items, zero tasks and files
            async with board.Board().run_test(size=(45, 24)) as pilot:
                await open_inbox(pilot)
                self.assertEqual(layout_overflow(pilot.app, 45), [])
                await pilot.press("escape")
                await open_feature(pilot)
                self.assertEqual(screen_name(pilot.app), "FeatureScreen")
                self.assertEqual(layout_overflow(pilot.app, 45), [])

    # ---------- review round 1 ----------
    async def test_feature_narrow_keeps_task_rows(self):
        """AC-12: the card and the key chips leave the task table at least 3 rows, also at 30+ rows and with an open need."""
        for size in ((45, 30), (79, 30), (40, 20)):
            with self.subTest(size=size), workspaces(self.FEATURE_SPEC):
                async with board.Board().run_test(size=size) as pilot:
                    await open_feature(pilot)
                    app = pilot.app
                    self.assertEqual(screen_name(app), "FeatureScreen")
                    self.assertGreaterEqual(table(app).region.height - 1, 3)
                    self.assertFalse(app.screen.query_one("#chips").display)
                    self.assertTrue(app.screen.query_one("#hint").display)
                    self.assertEqual(len({c.region.x for c in app.screen.query_one("#card").children}), 1)
        with workspaces(self.FEATURE_SPEC):  # wide and tall: the chips stay; a resize on the screen switches them
            async with board.Board().run_test(size=(120, 40)) as pilot:
                await open_feature(pilot)
                self.assertTrue(pilot.app.screen.query_one("#chips").display)
                await pilot.resize_terminal(79, 40)
                await settle(pilot)
                self.assertFalse(pilot.app.screen.query_one("#chips").display)
                self.assertGreaterEqual(table(pilot.app).region.height - 1, 3)
                await pilot.resize_terminal(120, 40)
                await settle(pilot)
                self.assertTrue(pilot.app.screen.query_one("#chips").display)

    async def test_workspaces_narrow_table_rows(self):
        """AC-1/AC-7: the table itself (not #main) shows at least 5 rows; the legend does not take them."""
        spec = {f"ws{i}": {"feat": {}} for i in range(6)}
        for size in ((45, 24), (40, 20)):
            with self.subTest(size=size), workspaces(spec):
                async with board.Board().run_test(size=size) as pilot:
                    await settle(pilot)
                    app = pilot.app
                    t = table(app)
                    self.assertGreaterEqual(t.region.height - 1, 5)
                    self.assertGreaterEqual(app.screen.query_one("#panel").region.height, 3)
                    self.assertLessEqual(app.screen.query_one("#panel").region.bottom, size[1])
                    self.assertFalse(app.screen.query_one("#legend").display)
        with workspaces(spec):  # wide: the legend stays
            async with board.Board().run_test(size=(120, 40)) as pilot:
                await settle(pilot)
                self.assertTrue(pilot.app.screen.query_one("#legend").display)

    async def test_resize_under_pushed_screen_restyles_screens_below(self):
        """A resize while a screen is pushed must not leave the screens below in the old layout after esc."""
        spec = {"alpha": {"feat": {"needs": [board_need(options=["Soft", "Hard"])]}}}
        for first, second, stacked_after in (((80, 30), (60, 30), True), ((60, 30), (80, 30), False)):
            with self.subTest(first=first), workspaces(spec):
                async with board.Board().run_test(size=first) as pilot:
                    await open_inbox(pilot)
                    app = pilot.app
                    await pilot.resize_terminal(*second)
                    await settle(pilot)
                    await pilot.press("escape")
                    await settle(pilot)
                    self.assertEqual(screen_name(app), "WorkspacesScreen")
                    panel, t = app.screen.query_one("#panel"), table(app)
                    if stacked_after:
                        self.assertGreaterEqual(panel.region.y, t.region.bottom)
                    else:
                        self.assertEqual(panel.region.width, 40)
                        self.assertEqual(panel.region.y, app.screen.query_one("#main").region.y)

    async def test_status_does_not_starve_crumbs(self):
        with workspaces({"alpha": {"feat": {}}}):
            async with board.Board().run_test(size=(45, 24)) as pilot:
                await settle(pilot)
                crumbs, status = header(pilot.app).query_one("#crumbs"), header(pilot.app).query_one("#status")
                self.assertGreaterEqual(crumbs.region.width, status.region.width)

    async def test_inbox_rows_fit_narrow_list(self):
        """The item's two lines are cut to the list's width, so the age and marker are not clipped."""
        need = board_need(text="a rather long question about deleting the rows of the table?")
        with workspaces({"alpha": {"a-long-feature-name": {"needs": [need]}}}):
            async with board.Board().run_test(size=(45, 24)) as pilot:
                await open_inbox(pilot)
                app = pilot.app
                t = table(app)
                key = next(k for k in keys(app) if k.startswith("n:"))
                lines = rendered(t.get_row(key)[0]).plain.split("\n")
                self.assertLessEqual(max(cell_len(line) for line in lines), t.size.width - 2)
                self.assertRegex(lines[1], r"\d+[smhd]")

    def test_readme_documents_narrow(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("Narrow terminals", text)
        section = text.split("Narrow terminals", 1)[1]
        self.assertIn("80", section[:1500])


if __name__ == "__main__":
    unittest.main()
