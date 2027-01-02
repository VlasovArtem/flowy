"""The board's close dialog and release confirmation (tui/screens). Needs textual; skipped without it."""
import contextlib
import json
import os
import pathlib
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from tests.board_case import BoardCase
from tests.helpers import write
from tests.test_board_screens import (EVIL, SPACED, agterm, board, board_need, choose, highlight, notes, open_feature,
                                      open_task, plan_need, rendered, screen_name, settle, state_result, until,
                                      workspaces)
from tests.state_helper import read_state, state_path, write_state

if board is not None:
    from rich.table import Table
    from textual.widgets import Button, DataTable, Input, RadioButton, SelectionList, Static, Switch, TextArea

LINES = ["gh pr close 5 -R owner/repo",
         'gh issue close 12 -R owner/repo --reason "not planned"',
         f"stop session {SPACED} {EVIL}"]
CHANGED = ["gh issue close 13 -R owner/repo", "state: tasks 2,3 -> closed, feature -> closed"]
DEFAULT_REASON = "closed from the flowy board"
ORCHESTRATOR = "orchestrator session"
NEW_SESSION = "a new flowy-feature session"

TASKS = {"1": {"stage": "merged", "title": "shipped thing"},
         "2": {"stage": "implementation", "title": "open thing"},
         "3": {"stage": "todo", "title": "waiting thing"}}
SPEC = {"alpha": {"feat": {"stage": "in-progress", "tasks": TASKS}}}
READY = {"alpha": {"feat": {"stage": "release-ready", "tasks": {
    "1": {"stage": "merged", "title": "first"},
    "2": {"stage": "released", "title": "second"},
    "3": {"stage": "closed", "title": "third"}}}}}


def dry(lines=LINES, digest="abc"):
    return state_result("\n".join([*lines, f"expect {digest}"]) + "\n")


@contextlib.contextmanager
def actions(dries=(), runs=(), has=True):
    """Patch flowy-state and send_if_live. `dries` answer the dry-runs and `runs` the other calls, in order,
    the last one repeating; an exception in either list is raised. .calls holds each call's argv after the dir."""
    queues = {True: list(dries) or [dry()], False: list(runs) or [state_result("ok\n")]}
    calls, dirs, threads = [], [], []

    def run_state(fdir, *args, **kwargs):
        calls.append(args)
        dirs.append(pathlib.Path(fdir))
        threads.append(threading.current_thread())
        queue = queues["--dry-run" in args]
        result = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(result, BaseException):
            raise result
        return result

    with mock.patch.object(agterm, "has_agterm", return_value=has), \
            mock.patch.object(agterm, "run_flowy_state", side_effect=run_state), \
            mock.patch.object(agterm, "send_if_live") as send:
        yield mock.Mock(calls=calls, dirs=dirs, threads=threads, send=send)


def dialog_text(app):
    """Everything the screen on top shows in statics and tables."""
    parts = []
    for w in app.screen.query(Static):
        if isinstance(w.content, Table):  # one line per row
            parts += [" ".join(c.plain for c in row) for row in zip(*(col.cells for col in w.content.columns))]
        else:
            parts.append(w.render().plain)
    for t in app.screen.query(DataTable):
        parts += [" ".join(rendered(c).plain for c in t.get_row_at(i)) for i in range(t.row_count)]
    return "\n".join(parts)


def radio(app, prefix):
    """The radio button whose label starts with prefix."""
    found = [b for b in app.screen.query(RadioButton) if b.label.plain.startswith(prefix)]
    assert found, [b.label.plain for b in app.screen.query(RadioButton)]
    return found[0]


async def choose_writer(pilot, prefix):
    choose(pilot.app, radio(pilot.app, prefix).label.plain)
    await settle(pilot)


def shown_statics(app):
    return " ".join(w.render().plain for w in app.screen.query(Static)
                    if all(a.display for a in w.ancestors_with_self))


def session_info(sid):
    return {sid: {"id": sid, "status": "active", "window": None, "foreground": ["claude"], "commandWait": False}}


def button(app, prefix):
    found = [b for b in app.screen.query(Button) if b.label.plain.startswith(prefix)]
    assert found, [b.label.plain for b in app.screen.query(Button)]
    return found[0]


def confirm_button(app):
    found = [b for b in app.screen.query(Button) if b.label.plain != "Cancel Esc"]
    assert len(found) == 1, [b.label.plain for b in app.screen.query(Button)]
    return found[0]


async def press(pilot, *key):
    await pilot.press(*key)
    await settle(pilot)


async def tap(pilot, *key):
    """Keys that start no worker (navigation, opening a dialog): one pause is enough."""
    await pilot.press(*key)
    await pilot.pause()


async def click_close(pilot, reason=""):
    pilot.app.screen.query_one(Input).value = reason
    button(pilot.app, "Close").press()
    await settle(pilot)


PLAN_TASKS = {**TASKS, "4": {"stage": "failed", "title": "broken thing"}}
PLAN_SPEC = {"alpha": {"feat": {"stage": "in-progress", "tasks": PLAN_TASKS}}}
RETRY_REFUSED = "retry: only failed, blocked or stalled tasks"


@contextlib.contextmanager
def requests(results=None, delivered=True, has=True, spawned=("SID-FIX", ""), planner=("SID-PLAN", ""),
             live=None):
    """Patch what the request and fixer actions reach: flowy-state, deliver, the snapshot and the fixer spawn."""
    results = list(results or [state_result("r1\n")])

    def run_state(fdir, *args, **kwargs):
        result = results.pop(0) if len(results) > 1 else results[0]
        if isinstance(result, BaseException):
            raise result
        return result

    with mock.patch.object(agterm, "has_agterm", return_value=has), \
            mock.patch.object(agterm, "run_flowy_state", side_effect=run_state) as state, \
            mock.patch.object(agterm, "live_snapshot", return_value=(live or {}, True)), \
            mock.patch.object(agterm, "deliver", return_value=delivered) as deliver, \
            mock.patch.object(agterm, "plan_request", return_value=planner) as plan, \
            mock.patch.object(agterm, "spawn_pr_fixer", return_value=spawned) as spawn:
        yield mock.Mock(state=state, deliver=deliver, plan=plan, spawn=spawn)


def depends_list(app):
    """The depends-on list and its options as (task number, label)."""
    box = app.screen.query_one(SelectionList)
    options = [box.get_option_at_index(i) for i in range(box.option_count)]
    return box, [(option.value, option.prompt.plain) for option in options]


async def fill_add(pilot, title="Show linked", what="…", depends=()):
    assert screen_name(pilot.app) == "ChangePlanDialog", screen_name(pilot.app)
    pilot.app.screen.query_one("#title", Input).value = title
    pilot.app.screen.query_one("#what", TextArea).text = what
    for n in depends:
        box, options = depends_list(pilot.app)
        assert n in [value for value, _ in options], options
        box.select(n)
    await settle(pilot)


async def fill_revise(pilot, text="split task 3"):
    assert screen_name(pilot.app) == "ChangePlanDialog", screen_name(pilot.app)
    pilot.app.screen.query_one("#text", TextArea).text = text
    await settle(pilot)


def plan_files(fdir):
    """(mtime, bytes) of 1_plan.md and of everything under tasks/."""
    paths = [fdir / "1_plan.md", *(p for p in (fdir / "tasks").rglob("*"))]
    return {str(p.relative_to(fdir)): (p.stat().st_mtime_ns, p.read_bytes() if p.is_file() else None)
            for p in paths}


@unittest.skipIf(board is None, "textual is not installed")
class ActionsTest(BoardCase):
    def assert_note(self, app, text, severity=None):
        found = [n for n in app._notifications if text in n.message]
        self.assertTrue(found, f"{text!r} not in {notes(app)}")
        self.assertFalse(found[0].markup, "notifications with dynamic text must not parse markup")
        if severity:
            self.assertEqual(found[0].severity, severity)

    async def test_close_dialog_lists_dry_run(self):
        with workspaces(SPEC) as root, actions([dry(), dry([*LINES, "delete branch b2 (remote owner/repo)"],
                                                            "def")]) as flowy:
            async with board.Board().run_test(size=(200, 60)) as pilot:
                await open_feature(pilot)
                await press(pilot, "X")
                app = pilot.app
                self.assertEqual(screen_name(app), "CloseDialog")
                self.assertEqual(flowy.calls, [("close", "--dry-run")])
                self.assertEqual(flowy.dirs, [root / "alpha/features/feat"])
                self.assertIsNot(flowy.threads[0], threading.main_thread())
                text = dialog_text(app)
                for line in LINES:
                    self.assertIn(line, text)
                self.assertNotIn("expect abc", text)
                for part in ("KEPT", "task 1"):
                    self.assertIn(part, text)
                self.assertEqual(button(app, "Close").label.plain, "Close feature and 2 tasks ⌃s")
                self.assertFalse(app.screen.query_one(Switch).value)
                self.assertEqual(app.screen.query_one(Input).placeholder, DEFAULT_REASON)

                app.screen.query_one(Switch).value = True
                await settle(pilot)
                self.assertEqual(flowy.calls[1:], [("close", "--delete-branch", "--dry-run")])
                self.assertIn("delete branch b2 (remote owner/repo)", dialog_text(app))
                await click_close(pilot, "dup")
                self.assertEqual(flowy.calls[2:],
                                 [("close", "--delete-branch", "--reason", "dup", "--expect", "def")])

    async def test_close_table_and_kept(self):
        rows = [("gh pr close 5 -R owner/repo", "PR closed"),
                (f'gh issue close 12 -R owner/repo --reason "not planned" {EVIL}', "issue closed"),
                ("gh issue comment 12 -R owner/repo", "comment posted"),
                ("delete branch b2 (remote owner/repo)", "branch deleted"),
                ("skip sessions: not in agterm", "sessions left running"),
                (f"stop session {SPACED}", "session closed"),
                ("mystery action " + "x" * 150, "-"),
                ("state: tasks 2,3 -> closed, feature -> closed", "always")]
        with workspaces(SPEC), actions([dry([line for line, _ in rows])]):
            async with board.Board().run_test(size=(143, 50)) as pilot:
                await open_feature(pilot)
                await press(pilot, "X")
                app = pilot.app
                table = app.screen.query_one("#actions", Static).content
                self.assertIsInstance(table, Table)
                self.assertEqual([str(c.header) for c in table.columns], ["ACTION", "RESULT"])
                action, result = ([c.plain for c in col.cells] for col in table.columns)
                self.assertEqual(action, [line for line, _ in rows])
                self.assertEqual(result, [shown for _, shown in rows])
                kept = app.screen.query_one("#kept", Static).render().plain
                for part in ("KEPT", "task 1", "shipped thing"):
                    self.assertIn(part, kept)
                self.assertNotIn("task 2", kept)
                self.assertIn("Jira tickets are not touched.", dialog_text(app))
                self.assertNotIn("expect abc", dialog_text(app))
                field = app.screen.query_one(Input)
                siblings = [w for w in field.parent.children if w.display]
                label = siblings[siblings.index(field) - 1]
                self.assertIsInstance(label, Static)
                self.assertIn("Reason", label.render().plain)

    async def test_close_keys_pick_feature_or_task(self):
        empty = {"alpha": {"feat": {"stage": "planning", "tasks": {}}}}
        cases = (("x on a task row", SPEC, "x", ("close", "--task", "2", "--dry-run")),
                 ("X on a task row", SPEC, "X", ("close", "--dry-run")),
                 ("x without a task row", empty, "x", ("close", "--dry-run")))
        for name, spec, key, argv in cases:
            with self.subTest(name), workspaces(spec), actions() as flowy:
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await open_feature(pilot)
                    self.assertIn("x close task · X close feature",
                                  pilot.app.screen.query_one("#hint", Static).render().plain)
                    await press(pilot, key)
                    self.assertEqual(screen_name(pilot.app), "CloseDialog")
                    self.assertEqual(flowy.calls, [argv])

    async def test_close_dialog_escape_runs_nothing(self):
        for name, opener, key, below in (("feature", open_feature, "X", "FeatureScreen"),
                                         ("task row", open_feature, "x", "FeatureScreen"),
                                         ("task screen", lambda p: open_task(p, "2"), "x", "TaskScreen")):
            with self.subTest(name), workspaces(SPEC), actions() as flowy:
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await opener(pilot)
                    await press(pilot, key)
                    self.assertEqual(screen_name(pilot.app), "CloseDialog")
                    await tap(pilot, "escape")
                    self.assertEqual(screen_name(pilot.app), below)
                    self.assertEqual(len(flowy.calls), 1)
                    self.assertIn("--dry-run", flowy.calls[0])
                    await settle(pilot)  # a wrong send would run in a thread worker
                    flowy.send.assert_not_called()

    async def test_close_dialog_runs_with_expect(self):
        cases = (("feature", open_feature, "X", "dup", ("close", "--reason", "dup", "--expect", "abc"),
                  "FeatureScreen"),
                 ("task", open_feature, "x", "dup", ("close", "--task", "2", "--reason", "dup", "--expect", "abc"),
                  "FeatureScreen"),
                 ("task screen, default reason", lambda p: open_task(p, "2"), "x", "",
                  ("close", "--task", "2", "--reason", DEFAULT_REASON, "--expect", "abc"), "TaskScreen"))
        for name, opener, key, reason, argv, below in cases:
            with self.subTest(name), workspaces(SPEC) as root, actions() as flowy:
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await opener(pilot)
                    await press(pilot, key)
                    app = pilot.app
                    if "--task" in argv:
                        self.assertEqual(button(app, "Close").label.plain, "Close task 2 ⌃s")
                        self.assertNotIn("KEPT", dialog_text(app))
                    if reason:
                        await click_close(pilot, reason)
                    else:
                        await press(pilot, "ctrl+s")
                    self.assertEqual(flowy.calls[1:], [argv])
                    self.assertEqual(flowy.dirs[-1], root / "alpha/features/feat")
                    self.assertIsNot(flowy.threads[-1], threading.main_thread())
                    self.assertEqual(screen_name(app), below)
                    self.assertTrue(notes(app), "a successful close is notified")

    async def test_close_dialog_failure_lines(self):
        failed = f"FAILED gh issue close 12 -R owner/repo: HTTP 403 {SPACED} {EVIL}"
        cases = (("gh failure", state_result(failed + "\n", code=1), failed),
                 ("usage error", state_result(code=2, stderr=f"github_repo invalid: {EVIL}\n"),
                  f"github_repo invalid: {EVIL}"),
                 ("timeout", subprocess.TimeoutExpired("flowy-state", 60), "tim"))
        for name, result, shown in cases:
            with self.subTest(name), workspaces(SPEC), actions(runs=[result]) as flowy:
                async with board.Board().run_test(size=(200, 60)) as pilot:
                    await open_feature(pilot)
                    await press(pilot, "x")
                    await click_close(pilot, "dup")
                    self.assertEqual(screen_name(pilot.app), "CloseDialog")
                    self.assertIn(shown, dialog_text(pilot.app))
                    self.assertEqual(len(flowy.calls), 2)
                    flowy.send.assert_not_called()

    async def test_close_dialog_dry_run_failure(self):
        merged = f"task 2: PR #5 is merged, run sync {EVIL}"
        view = f"FAILED gh pr view 5: HTTP 403 {SPACED}"
        cases = (("merged PR", state_result(code=1, stderr=merged + "\n"), merged),
                 ("gh view failure", state_result(view + "\n", code=1), view),
                 ("cannot run", OSError("no such file"), "no such file"))
        for name, result, shown in cases:
            with self.subTest(name), workspaces(SPEC), actions([result]) as flowy:
                async with board.Board().run_test(size=(200, 60)) as pilot:
                    await open_feature(pilot)
                    await press(pilot, "x")
                    self.assertIn(shown, dialog_text(pilot.app))
                    await press(pilot, "ctrl+s")
                    self.assertEqual(screen_name(pilot.app), "CloseDialog")
                    self.assertEqual(len(flowy.calls), 1, "nothing runs without a hash")

    async def test_close_dialog_loading_runs_nothing(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        calls = []

        def slow(fdir, *args, **kwargs):
            calls.append(args)
            entered.set()
            release.wait(10)
            return dry()

        with workspaces(SPEC), mock.patch.object(agterm, "has_agterm", return_value=True), \
                mock.patch.object(agterm, "run_flowy_state", side_effect=slow):
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_feature(pilot)
                await pilot.press("x")
                self.assertTrue(await until(pilot, entered.is_set))
                self.assertIn("loading…", dialog_text(pilot.app))
                await pilot.press("ctrl+s")
                await pilot.pause()
                self.assertEqual(len(calls), 1)
                release.set()
                await settle(pilot)
                self.assertNotIn("loading…", dialog_text(pilot.app))
                self.assertIn(LINES[0], dialog_text(pilot.app))
                self.assertEqual(len(calls), 1)

    async def test_close_dialog_actions_changed(self):
        runs = [state_result(code=3, stderr="actions changed since dry-run\n"), state_result("ok\n")]
        with workspaces(SPEC), actions([dry(), dry(CHANGED, "def")], runs) as flowy:
            async with board.Board().run_test(size=(200, 60)) as pilot:
                await open_feature(pilot)
                await press(pilot, "X")
                await click_close(pilot, "dup")
                app = pilot.app
                self.assertEqual(screen_name(app), "CloseDialog")
                self.assertIn("actions changed since dry-run", "\n".join([*notes(app), dialog_text(app)]))
                self.assertEqual(flowy.calls[2:], [("close", "--dry-run")])
                text = dialog_text(app)
                for line in CHANGED:
                    self.assertIn(line, text)
                self.assertNotIn(LINES[0], text)
                await click_close(pilot, "dup")
                self.assertEqual(flowy.calls[3:], [("close", "--reason", "dup", "--expect", "def")])

    async def test_close_task_sends_closed(self):
        for name, key, result, sent in (("task closed", "x", state_result("ok\n"), True),
                                        ("task close failed", "x", state_result(code=1), False),
                                        ("feature closed", "X", state_result("ok\n"), False)):
            with self.subTest(name), workspaces(SPEC), actions(runs=[result]) as flowy:
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await open_feature(pilot)
                    await press(pilot, key)
                    await click_close(pilot)
                    if not sent:
                        flowy.send.assert_not_called()
                        continue
                    flowy.send.assert_called_once()
                    st, text = flowy.send.call_args.args
                    self.assertEqual((st["feature"], text), ("feat", "CLOSED 2"))

    async def test_close_task_warns_when_closed_is_not_delivered(self):
        warning = "orchestrator not told: CLOSED 2 not delivered"
        for name, sent, warned in (("send failed", False, True), ("sent", True, False), ("no orchestrator", None, False)):
            with self.subTest(name), workspaces(SPEC), actions() as flowy:
                flowy.send.return_value = sent
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await open_feature(pilot)
                    await press(pilot, "x")
                    await click_close(pilot, "dup")
                    self.assertEqual(screen_name(pilot.app), "FeatureScreen")
                    if warned:
                        self.assert_note(pilot.app, warning, "warning")
                    else:
                        self.assertNotIn(warning, "\n".join(notes(pilot.app)))

    async def test_close_dialog_reload_refreshes_count_and_kept(self):
        runs = [state_result(code=3, stderr="actions changed since dry-run\n")]
        with workspaces(SPEC) as root, actions([dry(), dry(CHANGED, "def")], runs):
            async with board.Board().run_test(size=(200, 60)) as pilot:
                await open_feature(pilot)
                await press(pilot, "X")
                app = pilot.app
                self.assertEqual(button(app, "Close").label.plain, "Close feature and 2 tasks ⌃s")
                self.assertNotIn("task 2 · open thing", dialog_text(app))
                path = root / "alpha/features/feat/state.json"
                state = read_state(root / "alpha/features/feat")
                state["tasks"]["2"]["stage"] = "merged"
                write_state(root / "alpha/features/feat", state)
                await click_close(pilot, "dup")
                self.assertEqual(button(app, "Close").label.plain, "Close feature and 1 tasks ⌃s")
                self.assertIn("task 2 · open thing (merged)", dialog_text(app))

    async def test_close_run_held_open(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def held(fdir, *args, **kwargs):
            if "--dry-run" in args:
                return dry()
            entered.set()
            release.wait(10)
            return state_result("WARN stop session S1: boom\nok\n")

        with workspaces(SPEC), mock.patch.object(agterm, "has_agterm", return_value=True), \
                mock.patch.object(agterm, "send_if_live", return_value=None), \
                mock.patch.object(agterm, "run_flowy_state", side_effect=held):
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_feature(pilot)
                await press(pilot, "x")
                app = pilot.app
                self.assertNotIn("closing…", dialog_text(app))
                button(app, "Close").press()
                self.assertTrue(await until(pilot, entered.is_set))
                self.assertIn("closing…", dialog_text(app))
                self.assertNotIn("closing…", app.screen.query_one("#error", Static).render().plain)
                await pilot.press("escape")
                await pilot.pause()
                self.assertEqual(screen_name(app), "CloseDialog")
                self.assert_note(app, "closing: wait for the result", "warning")
                release.set()
                await settle(pilot)
                self.assertEqual(screen_name(app), "FeatureScreen")
                self.assert_note(app, "WARN stop session S1: boom", "warning")

    async def test_close_dialog_older_dry_run_is_ignored(self):
        first, release, answered = threading.Event(), threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def run_state(fdir, *args, **kwargs):
            if "--delete-branch" in args:
                return dry(CHANGED, "def")
            first.set()
            release.wait(10)
            answered.set()
            return dry()

        with workspaces(SPEC), mock.patch.object(agterm, "has_agterm", return_value=True), \
                mock.patch.object(agterm, "run_flowy_state", side_effect=run_state):
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_feature(pilot)
                await pilot.press("x")
                self.assertTrue(await until(pilot, first.is_set))
                pilot.app.screen.query_one(Switch).value = True
                self.assertTrue(await until(pilot, lambda: CHANGED[0] in dialog_text(pilot.app)))
                release.set()
                self.assertTrue(await until(pilot, answered.is_set))
                await settle(pilot)
                text = dialog_text(pilot.app)
                self.assertIn(CHANGED[0], text)
                self.assertNotIn(LINES[0], text)

    async def test_release_key_confirms_and_runs(self):
        with workspaces(READY) as root, actions() as flowy:
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                await tap(pilot, "R")
                self.assertEqual(screen_name(app), "ConfirmDialog")
                text = dialog_text(app)
                self.assertIn("Release feat?", text)
                self.assertIn("task 1", text)
                for kept in ("task 2", "task 3"):
                    self.assertNotIn(kept, text)
                await tap(pilot, "escape")
                self.assertEqual(screen_name(app), "FeatureScreen")
                self.assertEqual(flowy.calls, [])

                await tap(pilot, "R")
                confirm_button(app).press()
                await settle(pilot)
                self.assertEqual(flowy.calls, [("release",)])
                self.assertEqual(flowy.dirs, [root / "alpha/features/feat"])
                self.assertIsNot(flowy.threads[0], threading.main_thread())
                self.assertEqual(screen_name(app), "FeatureScreen")
                self.assertTrue(app._notifications, "a successful release is notified")
                self.assertEqual([n.severity for n in app._notifications], ["information"])

    async def test_release_failure_is_notified(self):
        error = f"not release-ready: task 2 is {EVIL}"
        for name, result, shown in (("refused by flowy-state", state_result(code=1, stderr=error + "\n"), error),
                                    ("cannot run", OSError("no such file"), "no such file")):
            with self.subTest(name), workspaces(READY), actions(runs=[result]):
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await open_feature(pilot)
                    await tap(pilot, "R")
                    confirm_button(pilot.app).press()
                    await settle(pilot)
                    self.assert_note(pilot.app, shown, "error")

    async def test_release_key_refused(self):
        with workspaces(SPEC), actions() as flowy:
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_feature(pilot)
                await tap(pilot, "R")
                self.assertEqual(screen_name(pilot.app), "FeatureScreen")
                self.assert_note(pilot.app, "not release-ready")
                self.assertEqual(flowy.calls, [])

    async def test_close_release_without_agterm(self):
        skip = "skip sessions: not in agterm"
        with workspaces(SPEC), actions([dry([LINES[0], skip])], has=False) as flowy:
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_feature(pilot)
                await press(pilot, "x")
                self.assertIn(skip, dialog_text(pilot.app))
                await click_close(pilot, "dup")
                self.assertEqual(flowy.calls[1:], [("close", "--task", "2", "--reason", "dup", "--expect", "abc")])
                self.assertEqual(screen_name(pilot.app), "FeatureScreen")
        with workspaces(READY), actions(has=False) as flowy:
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_feature(pilot)
                await tap(pilot, "R")
                confirm_button(pilot.app).press()
                await settle(pilot)
                self.assertEqual(flowy.calls, [("release",)])


    def assert_request(self, flowy, root, kind, payload, message, live={}):
        flowy.state.assert_called_once()
        fdir, cmd, got_kind, got_payload = flowy.state.call_args.args
        self.assertEqual((pathlib.Path(fdir), cmd, got_kind), (root / "alpha/features/feat", "request", kind))
        self.assertEqual(json.loads(got_payload), payload)
        flowy.deliver.assert_called_once()
        st, text = flowy.deliver.call_args.args
        self.assertEqual((st["feature"], text), ("feat", message))
        kwargs = flowy.deliver.call_args.kwargs
        self.assertEqual((kwargs["brief_kind"], kwargs["brief_ref"], kwargs["live"], kwargs["complete"]),
                         ("request", "r1", live, True))
        self.assertIsNone(kwargs.get("need_id"))

    async def test_add_task_payload(self):
        with workspaces(PLAN_SPEC) as root, requests() as flowy:
            async with board.Board().run_test(size=(200, 70)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                await tap(pilot, "a")
                self.assertEqual(screen_name(app), "ChangePlanDialog")
                text = dialog_text(app)
                self.assertIn("Who writes the task plan", text)
                self.assertIn("WHAT HAPPENS", text)
                self.assertIn("The board writes nothing itself", text)
                await choose_writer(pilot, ORCHESTRATOR)
                await fill_add(pilot, depends=(4, 2))  # sent sorted, whatever the order of selection
                await press(pilot, "ctrl+s")
                self.assert_request(flowy, root, "add-task",
                                    {"title": "Show linked", "what": "…", "depends_on": [2, 4]}, "ADD-TASK r1")
                self.assertEqual(screen_name(app), "FeatureScreen")
                self.assert_note(app, "r1", "information")

    async def test_revise_plan_message(self):
        with workspaces(PLAN_SPEC) as root, requests() as flowy:
            async with board.Board().run_test(size=(200, 70)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                await tap(pilot, "e")
                self.assertEqual(screen_name(app), "ChangePlanDialog")
                await fill_revise(pilot, " ")
                await press(pilot, "ctrl+s")
                self.assert_note(app, "text is required", "warning")
                flowy.state.assert_not_called()
                await fill_revise(pilot)
                await press(pilot, "ctrl+s")
                self.assert_request(flowy, root, "revise-plan", {"text": "split task 3"}, "REVISE-PLAN r1")
                self.assertEqual(screen_name(app), "FeatureScreen")

    async def test_change_plan_escape_records_nothing(self):
        for key in ("a", "e"):
            with self.subTest(key), workspaces(PLAN_SPEC), requests() as flowy:
                async with board.Board().run_test(size=(200, 70)) as pilot:
                    await open_feature(pilot)
                    await press(pilot, key)
                    self.assertEqual(screen_name(pilot.app), "ChangePlanDialog")
                    await tap(pilot, "escape")
                    self.assertEqual(screen_name(pilot.app), "FeatureScreen")
                    await settle(pilot)  # a wrong request would run in a thread worker
                    flowy.state.assert_not_called()
                    flowy.deliver.assert_not_called()

    async def test_change_plan_request_failure(self):
        cases = (("refused", state_result(code=2, stderr=f"add-task: bad {EVIL}\n"), f"add-task: bad {EVIL}"),
                 ("cannot run", OSError("no such file"), "no such file"),
                 ("timeout", subprocess.TimeoutExpired("flowy-state", 60), "timeout"),
                 ("not an id", state_result("ADD-TASK now\n"), "request"))
        for name, result, shown in cases:
            with self.subTest(name), workspaces(PLAN_SPEC), requests([result]) as flowy:
                async with board.Board().run_test(size=(200, 70)) as pilot:
                    await open_feature(pilot)
                    await tap(pilot, "a")
                    await fill_add(pilot)
                    await press(pilot, "ctrl+s")
                    self.assert_note(pilot.app, shown, "error")
                    flowy.deliver.assert_not_called()
                    flowy.plan.assert_not_called()
                    self.assertEqual(screen_name(pilot.app), "ChangePlanDialog")
                    self.assertEqual(pilot.app.screen.query_one("#title", Input).value, "Show linked")

    async def test_add_task_writer_choice(self):
        orch = {"alpha": {"feat": {"stage": "in-progress", "tasks": PLAN_TASKS, "orchestrator": {"session": "ORCH-1"}}}}
        payload = {"title": "Show linked", "what": "…", "depends_on": []}
        cases = (("live orchestrator", session_info("ORCH-1"), None, True),
                 ("dead orchestrator", {}, None, False),
                 ("choose new", session_info("ORCH-1"), NEW_SESSION, False))
        for name, live, pick, to_orchestrator in cases:
            with self.subTest(name), workspaces(orch) as root, requests(live=live) as flowy:
                async with board.Board().run_test(size=(200, 70)) as pilot:
                    await open_feature(pilot)
                    app = pilot.app
                    await tap(pilot, "a")
                    default_orchestrator = bool(live)
                    self.assertEqual(radio(app, ORCHESTRATOR).value, default_orchestrator)
                    self.assertEqual(radio(app, NEW_SESSION).value, not default_orchestrator)
                    if not live:
                        self.assertIn("closed", radio(app, ORCHESTRATOR).label.plain)
                    if pick:
                        await choose_writer(pilot, pick)
                    label = "Send to orchestrator ⌃s" if to_orchestrator else "Send to a new session ⌃s"
                    self.assertEqual(app.screen.query_one("#send", Button).label.plain, label)
                    self.assertIn("writes tasks/<n>/0_plan.md", shown_statics(app))
                    await fill_add(pilot)
                    await press(pilot, "ctrl+s")
                    if to_orchestrator:
                        self.assert_request(flowy, root, "add-task", payload, "ADD-TASK r1", live=live)
                        flowy.plan.assert_not_called()
                    else:
                        flowy.deliver.assert_not_called()
                        flowy.state.assert_called_once()
                        self.assertEqual(json.loads(flowy.state.call_args.args[3]), payload)
                        flowy.plan.assert_called_once()
                        st, rid = flowy.plan.call_args.args[:2]
                        self.assertEqual((st["feature"], rid), ("feat", "r1"))
                    self.assertEqual(screen_name(app), "FeatureScreen")
                    self.assert_note(app, "r1", "information")

        with self.subTest("coordinator feature"):
            spec = {"alpha": {"feat": {"stage": "in-progress", "tasks": PLAN_TASKS, "engine": "coordinator",
                                       "orchestrator": {"session": "ORCH-1"}}}}
            with workspaces(spec), requests(live=session_info("ORCH-1")) as flowy, \
                    mock.patch.object(agterm, "start_coordinator", return_value="") as coordinator:
                async with board.Board().run_test(size=(200, 70)) as pilot:
                    await open_feature(pilot)
                    app = pilot.app
                    await tap(pilot, "a")
                    orchestrator = radio(app, ORCHESTRATOR)
                    self.assertTrue(orchestrator.disabled)
                    self.assertFalse(orchestrator.value)
                    self.assertTrue(radio(app, NEW_SESSION).value)
                    self.assertEqual(app.screen.query_one("#send", Button).label.plain, "Send to a new session ⌃s")
                    await fill_add(pilot)
                    await press(pilot, "ctrl+s")
                    flowy.deliver.assert_not_called()
                    flowy.plan.assert_called_once()
                    coordinator.assert_called_once()
                    self.assertEqual(screen_name(app), "FeatureScreen")
                    flowy.plan.reset_mock()
                    await tap(pilot, "e")
                    self.assertEqual(screen_name(app), "ChangePlanDialog")
                    self.assertEqual(app.screen.query_one("#send", Button).label.plain, "Send to a new session ⌃s")
                    await fill_revise(pilot)
                    await press(pilot, "ctrl+s")
                    flowy.deliver.assert_not_called()
                    flowy.plan.assert_called_once()
                    self.assertEqual(flowy.plan.call_args.args[1], "r1")
                    self.assertEqual(flowy.plan.call_args.kwargs.get("kind"), "revise-plan")
                    self.assertEqual(screen_name(app), "FeatureScreen")

    async def test_request_dialog(self):
        request = {"id": "r3", "kind": "add-task", "status": "open", "since": "2026-05-01T10:00:00",
                   "payload": {"title": "Show linked", "what": "what [b]x[/b] to do", "depends_on": [2]}}
        spec = {"alpha": {"feat": {"stage": "in-progress", "tasks": PLAN_TASKS, "requests": [request]}}}
        with workspaces(spec), requests() as flowy:
            async with board.Board().run_test(size=(200, 60)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                await highlight(pilot, "r:r3")
                await tap(pilot, "enter")
                self.assertEqual(screen_name(app), "RequestDialog")
                shown = dialog_text(app)
                for text in ("r3", "Show linked", "what [b]x[/b] to do", "#2", "not planned"):
                    self.assertIn(text, shown)
                button(app, "Withdraw")
                button(app, "Start planning").press()
                await settle(pilot)
                self.assertEqual(screen_name(app), "FeatureScreen")
                flowy.plan.assert_called_once()
                self.assertEqual(flowy.plan.call_args.args[1], "r3")
                flowy.state.assert_not_called()
                self.assert_note(app, "r3: planning started", "information")
                await highlight(pilot, "r:r3")
                await tap(pilot, "enter")
                self.assertEqual(screen_name(app), "RequestDialog")
                button(app, "Withdraw").press()
                await settle(pilot)
                self.assertEqual(screen_name(app), "FeatureScreen")
                flowy.state.assert_called_once()
                self.assertEqual(flowy.state.call_args.args[1:3], ("request-done", "r3"))
                flowy.plan.assert_called_once()
                self.assert_note(app, "r3 withdrawn", "information")

    async def test_add_task_writer_follows_choice(self):
        with workspaces(PLAN_SPEC), requests():
            async with board.Board().run_test(size=(200, 70)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                await tap(pilot, "a")
                new = shown_statics(app)
                await choose_writer(pilot, ORCHESTRATOR)
                self.assertNotEqual(shown_statics(app), new, "WHAT HAPPENS follows the choice")
                self.assertEqual(app.screen.query_one("#send", Button).label.plain, "Send to orchestrator ⌃s")
                await tap(pilot, "escape", "e")  # revising keeps today's routing: no choice of writer
                self.assertFalse([b for b in app.screen.query(RadioButton)
                                  if all(a.display for a in b.ancestors_with_self)])

    async def test_add_task_planner_not_started(self):
        with workspaces(PLAN_SPEC), requests(planner=(None, f"spawn boom {EVIL}")) as flowy:
            async with board.Board().run_test(size=(200, 70)) as pilot:
                await open_feature(pilot)
                await tap(pilot, "a")
                await fill_add(pilot)
                await press(pilot, "ctrl+s")
                self.assert_note(pilot.app, f"r1 recorded, planner not started: spawn boom {EVIL}", "error")
                flowy.state.assert_called_once()
                flowy.deliver.assert_not_called()
                self.assertEqual(screen_name(pilot.app), "FeatureScreen")  # no second record by resending

    async def test_change_plan_not_delivered(self):
        with workspaces(PLAN_SPEC), requests(delivered=False) as flowy:
            async with board.Board().run_test(size=(200, 70)) as pilot:
                await open_feature(pilot)
                await tap(pilot, "e")
                await fill_revise(pilot)
                await press(pilot, "ctrl+s")
                self.assert_note(pilot.app, "r1 recorded but not delivered", "error")
                flowy.state.assert_called_once()
                self.assertEqual(screen_name(pilot.app), "FeatureScreen")  # no second record by resending

    async def test_requested_task_row(self):
        request = {"id": "r3", "kind": "add-task", "status": "open", "since": "2026-05-01T10:00:00",
                   "payload": {"title": "Show {EVIL}", "what": "what [b]x[/b] {EVIL}", "depends_on": [2]}}
        spec = {"alpha": {"feat": {"stage": "in-progress", "tasks": PLAN_TASKS, "requests": [request]}}}
        with workspaces(spec), requests() as flowy:
            async with board.Board().run_test(size=(200, 60)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                data = app.screen.query_one(DataTable)
                row_keys = [row.key.value for row in data.ordered_rows]
                self.assertIn("g:requested", row_keys)
                self.assertIn("r:r3", row_keys)
                self.assertIn("REQUESTED (1)", rendered(data.get_row("g:requested")[2]))
                cells = [rendered(c) for c in data.get_row("r:r3")]
                self.assertIn("r3", [c.plain for c in cells])
                self.assertTrue(any("Show {EVIL}" in c for c in cells), cells)
                self.assertTrue(any("not planned" in c for c in cells), cells)
                self.assertTrue(any("#2" in c for c in cells), cells)
                await highlight(pilot, "r:r3")
                panel = app.screen.query_one("#detail", Static).render().plain
                for text in ("r3", "what [b]x[/b] {EVIL}", "#2", "2026-05-01 10:00:00"):
                    self.assertIn(text, panel)
                for key in ("d", "u", "t", "v", "x"):
                    await press(pilot, key)
                    self.assertEqual(screen_name(app), "FeatureScreen", key)
                flowy.state.assert_not_called()
                self.assert_note(app, "r3 is not a task yet", "warning")

    async def test_change_plan_refused_on_ended_feature(self):
        for stage in ("released", "closed"):
            for key in ("a", "e"):
                spec = {"alpha": {"feat": {"stage": stage, "tasks": PLAN_TASKS}}}
                with self.subTest(stage=stage, key=key), workspaces(spec), requests() as flowy:
                    async with board.Board().run_test(size=(200, 60)) as pilot:
                        await settle(pilot)
                        await pilot.press("enter", "h")
                        await pilot.pause()
                        await highlight(pilot, "f:feat")
                        await pilot.press("enter")
                        await pilot.pause()
                        await press(pilot, key)
                        self.assertEqual(screen_name(pilot.app), "FeatureScreen")
                        self.assert_note(pilot.app, f"feature is {stage}: its plan cannot change", "warning")
                        flowy.state.assert_not_called()

    async def test_send_refused_when_feature_closed_meanwhile(self):
        with workspaces(PLAN_SPEC) as root, requests() as flowy:
            async with board.Board().run_test(size=(200, 70)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                await tap(pilot, "a")
                await choose_writer(pilot, ORCHESTRATOR)
                await fill_add(pilot)
                path = root / "alpha/features/feat/state.json"
                data = read_state(root / "alpha/features/feat")
                data["stage"] = "closed"
                write_state(root / "alpha/features/feat", data)
                await press(pilot, "ctrl+s")
                self.assertEqual(screen_name(app), "ChangePlanDialog")
                self.assert_note(app, "feature is closed: its plan cannot change", "warning")
                flowy.state.assert_not_called()

    async def test_board_writes_no_plan_files(self):
        with workspaces(PLAN_SPEC) as root, mock.patch.object(agterm, "has_agterm", return_value=True), \
                mock.patch.object(agterm, "spawn_orchestrator", return_value=("ORCH-1", "")), \
                mock.patch.dict(agterm._spawned, {}, clear=True), \
                mock.patch.object(agterm, "send_msg", return_value=True):
            fdir = root / "alpha/features/feat"
            write(fdir, "1_plan.md", "# plan\n")
            write(fdir, "tasks/2/0_plan.md", "# task 2\n")
            before = plan_files(fdir)
            async with board.Board().run_test(size=(200, 70)) as pilot:
                await open_feature(pilot)
                await tap(pilot, "a")
                await choose_writer(pilot, ORCHESTRATOR)
                await fill_add(pilot, depends=(2,))
                await press(pilot, "ctrl+s")
                await tap(pilot, "e")
                await fill_revise(pilot)
                await press(pilot, "ctrl+s")
            self.assertEqual(plan_files(fdir), before)
            state = read_state(fdir)
            self.assertEqual([(r["id"], r["kind"]) for r in state.get("requests", [])],
                             [("r1", "add-task"), ("r2", "revise-plan")])
            self.assertNotIn("Show linked", (fdir / ".run/request-r1.md").read_text(encoding="utf-8"))

    async def test_retry_message(self):
        with workspaces(PLAN_SPEC) as root, requests() as flowy:
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_feature(pilot)
                await highlight(pilot, "t:4")
                await press(pilot, "t")
                self.assert_request(flowy, root, "retry", {"task": 4}, "RETRY r1")
                self.assert_note(pilot.app, "r1", "information")

    async def test_retry_wrong_group(self):
        with workspaces(PLAN_SPEC), requests() as flowy:
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_feature(pilot)
                for key in ("t:1", "t:2"):
                    with self.subTest(key):
                        pilot.app.clear_notifications()
                        await highlight(pilot, key)
                        await press(pilot, "t")
                        self.assert_note(pilot.app, RETRY_REFUSED, "warning")
                flowy.state.assert_not_called()
                flowy.deliver.assert_not_called()

    async def test_retry_failures(self):
        refused = state_result(code=2, stderr="retry: no\n")
        for name, kwargs, shown, sent in (("refused", {"results": [refused]}, "retry: no", False),
                                          ("not delivered", {"delivered": False},
                                           "r1 recorded but not delivered", True)):
            with self.subTest(name), workspaces(PLAN_SPEC), requests(**kwargs) as flowy:
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await open_feature(pilot)
                    await highlight(pilot, "t:4")
                    await press(pilot, "t")
                    self.assert_note(pilot.app, shown, "error")
                    self.assertEqual(flowy.deliver.called, sent)

    async def test_suffixed_task_keys(self):
        tasks = {"1": {"stage": "merged"}, "2a": {"stage": "failed"}, "02": {"stage": "failed"}}
        with workspaces({"alpha": {"feat": {"tasks": tasks}}}), requests() as flowy:
            async with board.Board().run_test(size=(200, 70)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                for n in ("2a", "02"):
                    with self.subTest(retry=n):
                        app.clear_notifications()
                        await highlight(pilot, f"t:{n}")
                        await press(pilot, "t")
                        self.assert_note(app, f"retry: task {n} has no number", "warning")
                flowy.state.assert_not_called()
                await tap(pilot, "a")
                self.assertEqual([value for value, _ in depends_list(app)[1]], [1])

    async def test_what_happens_by_mode(self):
        def shown(app):
            return " ".join(w.render().plain for w in app.screen.query(Static)
                            if all(a.display for a in w.ancestors_with_self))

        with workspaces(PLAN_SPEC), requests():
            async with board.Board().run_test(size=(200, 70)) as pilot:
                await open_feature(pilot)
                await tap(pilot, "a")
                self.assertIn("writes tasks/<n>/0_plan.md", shown(pilot.app))
                self.assertNotIn("revises 1_plan.md", shown(pilot.app))
                await tap(pilot, "escape", "e")
                self.assertIn("revises 1_plan.md and asks you to approve it", shown(pilot.app))
                self.assertIn("The board writes nothing itself", shown(pilot.app))
                self.assertNotIn("0_plan.md", shown(pilot.app))

    async def test_retry_busy(self):
        with workspaces(PLAN_SPEC), requests() as flowy:
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_feature(pilot)
                await highlight(pilot, "t:4")
                await press(pilot, "t")
                self.assert_note(pilot.app, "retrying task 4…", "information")
                flowy.state.reset_mock()
                pilot.app.screen._retrying = True
                await press(pilot, "t")
                self.assert_note(pilot.app, "retry already running", "warning")
                flowy.state.assert_not_called()

    async def test_pr_fixer_busy(self):
        spec = {"alpha": {"feat": {"tasks": {"2": {"stage": "pr-review", "pr": 70}}}}}
        with workspaces(spec), requests() as flowy:
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_task(pilot, "2")
                await press(pilot, "F")
                self.assert_note(pilot.app, "starting PR fixer…", "information")
                flowy.spawn.reset_mock()
                pilot.app.screen._spawning = True
                await press(pilot, "F")
                self.assert_note(pilot.app, "PR fixer already starting", "warning")
                flowy.spawn.assert_not_called()

    async def test_retry_already_requested(self):
        def request(rid, task, status, kind="retry"):
            return {"id": rid, "kind": kind, "payload": {"task": task}, "status": status}

        for name, found, sent in (("open", [request("r3", 4, "open")], False),
                                  ("done", [request("r3", 4, "done")], True),
                                  ("other task", [request("r3", 2, "open")], True)):
            spec = {"alpha": {"feat": {"tasks": PLAN_TASKS, "requests": found}}}
            with self.subTest(name), workspaces(spec), requests() as flowy:
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await open_feature(pilot)
                    await highlight(pilot, "t:4")
                    await press(pilot, "t")
                    self.assertEqual((flowy.state.called, flowy.deliver.called), (sent, sent))
                    if not sent:
                        self.assert_note(pilot.app, "retry already requested (r3)", "warning")

    def spawn_fixer(self, tmp, pr=70, repo="/r", result=None):
        """spawn_pr_fixer for task 2 of a temp feature: (its result, the run mock, the task dir)."""
        fdir = pathlib.Path(tmp)
        st = {"feature": "feat", "_dir": fdir, "_ws": "flowy", "repo": repo, "tasks": {"2": {"pr": pr}}}
        run = mock.Mock(return_value=result or state_result("SID-1\n"))
        return agterm.spawn_pr_fixer("flowy", st, "2", run=run), run, fdir / "tasks/2"

    def test_pr_fixer_spawn(self):
        with tempfile.TemporaryDirectory() as tmp:
            got, run, tdir = self.spawn_fixer(tmp)
            self.assertEqual(got, ("SID-1", ""))
            brief = tdir / ".run/pr-fixer.md"
            self.assertIn("run `/flowy-pr-fixer 70`", brief.read_text(encoding="utf-8").lower())
            self.assertEqual(brief.stat().st_mode & 0o777, 0o600)
            run.assert_called_once()
            self.assertEqual(run.call_args.args[0],
                             [str(agterm.ROOT / "bin" / "flowy-spawn"), "--top", "--role", "coordinator",
                              "--step", "pr-fixer", "--profile", "fixer", "--name", "feat#2-fix",
                              "--brief", str(brief)])
            kwargs = run.call_args.kwargs
            self.assertEqual((kwargs["cwd"], kwargs["env"]["FLOWY_WS"], kwargs["env"]["FLOWY_TASK_DIR"]),
                             ("/r", "flowy", str(tdir)))
            self.assertFalse(kwargs.get("shell"))

    def test_pr_fixer_spawn_failures(self):
        cases = (("pr is not a number", {"pr": "70; rm -rf /"}, "pr", False),
                 ("no repo", {"repo": None}, "repo", False),
                 ("spawn fails", {"result": state_result(code=1, stderr="boom\n")}, "boom", True),
                 ("no session id", {"result": state_result("\n")}, "session id", True))
        for name, kwargs, why, ran in cases:
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                (sid, error), run, _ = self.spawn_fixer(tmp, **kwargs)
                self.assertIsNone(sid)
                self.assertIn(why, error)
                self.assertEqual(run.call_count, int(ran))  # one attempt, no fallback role

    async def test_pr_fixer_key(self):
        spec = {"alpha": {"feat": {"tasks": {"2": {"stage": "pr-review", "pr": 70}}}}}
        for name, spawned, shown, severity in (("started", ("SID-FIX", ""), "SID-FIX", "information"),
                                               ("failed", (None, f"boom {EVIL}"), f"boom {EVIL}", "error")):
            with self.subTest(name), workspaces(spec), requests(spawned=spawned) as flowy:
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await open_task(pilot, "2")
                    await press(pilot, "F")
                    flowy.spawn.assert_called_once()
                    ws, st, n = flowy.spawn.call_args.args
                    self.assertEqual((ws, st["feature"], n), ("alpha", "feat", "2"))
                    self.assert_note(pilot.app, shown, severity)

    async def test_pr_fixer_no_pr(self):
        for has in (True, False):
            with self.subTest(has_agterm=has), workspaces(PLAN_SPEC), requests(has=has) as flowy:
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await open_task(pilot, "2")
                    await press(pilot, "F")
                    self.assert_note(pilot.app, "no PR yet", "warning")
                    flowy.spawn.assert_not_called()

    async def test_core_runtime_actions_need_agterm(self):
        tasks = {"4": {"stage": "failed", "pr": 70, "session": "S-4"}}
        needs = [board_need(), plan_need()]
        spec = {"alpha": {"feat": {"tasks": tasks, "needs": needs, "orchestrator": {"session": "O-1"}}}}
        with workspaces(spec), requests(has=False) as flowy, mock.patch.object(agterm, "jump") as jump, \
                mock.patch.object(agterm, "webrev") as webrev:
            async with board.Board().run_test(size=(200, 70)) as pilot:
                app = pilot.app

                async def refused(*keys):
                    for key in keys:
                        with self.subTest(screen=screen_name(app), key=key):
                            app.clear_notifications()
                            await press(pilot, key)
                            self.assert_note(app, "needs agterm", "warning")

                await open_feature(pilot)
                await tap(pilot, "escape")
                await refused("f", "j")  # Workspace
                await tap(pilot, "enter")
                await highlight(pilot, "t:4")
                await refused("a", "e", "t", "f", "j")
                self.assertEqual(screen_name(app), "FeatureScreen")
                await tap(pilot, "enter")
                await refused("F", "j")
                await tap(pilot, "escape", "i")
                await highlight(pilot, "n:feat:q1")
                await refused("j")
                await tap(pilot, "enter")
                await refused("ctrl+s")  # Inbox answer
                await tap(pilot, "escape")
                await highlight(pilot, "n:feat:approve-plan")
                await refused("enter")
            flowy.state.assert_not_called()
            flowy.deliver.assert_not_called()
            flowy.spawn.assert_not_called()
            jump.assert_not_called()
            webrev.assert_not_called()


class ForeignSpawnTest(unittest.TestCase):
    """spawn_orchestrator, plan_request and spawn_pr_fixer start nothing in a foreign feature (AC-8 a)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fdir = pathlib.Path(self.tmp.name) / "feat"
        self.fdir.mkdir()
        state_path(self.fdir).write_text("{}")
        self.st = {"feature": "feat", "_dir": self.fdir, "_ws": "ws", "repo": self.tmp.name,
                   "tasks": {"1": {"pr": 5}}}

    def foreign(self, value):
        p = mock.patch.object(agterm.flowy_statefile, "is_foreign", autospec=True, return_value=value)
        p.start()
        self.addCleanup(p.stop)

    def test_spawn_orchestrator_refuses_foreign_feature(self):
        self.foreign(True)
        run = mock.Mock(return_value=subprocess.CompletedProcess([], 1, "", "spawned"))
        got = agterm.spawn_orchestrator("ws", self.st, self.fdir / "brief.md", run=run)
        self.assertEqual(got, (None, agterm.flowy_statefile.adopt_line(self.fdir)))
        run.assert_not_called()

    def test_plan_request_and_pr_fixer_refuse_foreign_feature(self):
        self.foreign(True)
        line = agterm.flowy_statefile.adopt_line(self.fdir)
        run = mock.Mock(return_value=subprocess.CompletedProcess([], 1, "", "spawned"))
        self.assertEqual(agterm.plan_request(self.st, "r1", run=run), (None, line))
        self.assertEqual(agterm.spawn_pr_fixer("ws", self.st, "1", run=run), (None, line))
        run.assert_not_called()
        self.assertEqual(sorted(p.name for p in self.fdir.rglob("*")), ["state.json"])

    def test_adopted_feature_still_spawns(self):
        self.foreign(False)
        run = mock.Mock(return_value=subprocess.CompletedProcess([], 0, "", ""))
        agterm.spawn_orchestrator("ws", self.st, self.fdir / "brief.md", run=run)
        run.assert_called()


class SendIfLiveTest(unittest.TestCase):
    """agterm.send_if_live: the orchestrator state.json records, only while it is live, and never a new one."""

    def setUp(self):
        home = mock.patch.dict(os.environ, {"HOME": tempfile.mkdtemp(prefix="flowy-home-")})  # one device for the fixture and the reader
        home.start()
        self.addCleanup(home.stop)

    def send(self, orchestrator, live, complete=True, delivered=True):
        with tempfile.TemporaryDirectory() as tmp:
            fdir = pathlib.Path(tmp)
            write_state(fdir, {"feature": "feat", "orchestrator": orchestrator})
            st = {"feature": "feat", "_dir": fdir, "_ws": "alpha",
                  "orchestrator": {"session": "OLD-1", "pane": None}}
            found = {sid: {"id": sid, "status": "active", "window": None, "foreground": fg, "commandWait": wait}
                     for sid, fg, wait in live}
            with mock.patch.object(agterm, "live_snapshot", return_value=(found, complete)), \
                    mock.patch.object(agterm, "send_msg", return_value=delivered) as send, \
                    mock.patch.object(agterm, "spawn_orchestrator") as spawn:
                self.sent = agterm.send_if_live(st, "CLOSED 2")
            spawn.assert_not_called()
            return send

    def test_live_orchestrator_gets_the_text(self):
        for pane, address in ((None, "ORCH-1:left"), ("right", "ORCH-1:right")):
            with self.subTest(pane=pane):
                send = self.send({"session": "ORCH-1", "pane": pane},
                                 [("ORCH-1", ["claude"], False), ("OLD-1", ["claude"], False)])
                send.assert_called_once()
                self.assertEqual(send.call_args.args[:2], (address, "CLOSED 2"))
                self.assertEqual(send.call_args.kwargs["ws"], "alpha")

    def test_partial_snapshot_unseen_is_sent_to(self):
        send = self.send({"session": "ORCH-1"}, [("OTHER", ["claude"], False)], complete=False)
        send.assert_called_once()
        self.assertEqual(send.call_args.args[:2], ("ORCH-1:left", "CLOSED 2"))

    def test_partial_snapshot_observed_exited_is_not_sent_to(self):
        self.send({"session": "ORCH-1"}, [("ORCH-1", [], True)], complete=False).assert_not_called()
        self.assertIsNone(self.sent)

    def test_returns_whether_the_text_was_delivered(self):
        for delivered in (True, False):
            with self.subTest(delivered=delivered):
                self.send({"session": "ORCH-1"}, [("ORCH-1", ["claude"], False)], delivered=delivered)
                self.assertIs(self.sent, delivered)

    def test_nothing_without_a_live_orchestrator(self):
        cases = (("exited", {"session": "ORCH-1"}, [("ORCH-1", [], True)]),
                 ("gone", {"session": "ORCH-1"}, [("OTHER", ["claude"], False)]),
                 ("none recorded", None, [("OLD-1", ["claude"], False)]))
        for name, orchestrator, live in cases:
            with self.subTest(name):
                self.send(orchestrator, live).assert_not_called()
                self.assertIsNone(self.sent)
