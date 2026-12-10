"""The board's close dialog and release confirmation (tui/screens). Needs textual; skipped without it."""
import contextlib
import json
import pathlib
import subprocess
import tempfile
import threading
import unittest
from unittest import mock

from tests.helpers import write
from tests.test_board_screens import (EVIL, SPACED, agterm, board, notes, open_feature, open_task, rendered,
                                      screen_name, settle, state_result, until, workspaces)

if board is not None:
    from textual.widgets import Button, DataTable, Input, Static, Switch

LINES = ["gh pr close 5 -R owner/repo",
         'gh issue close 12 -R owner/repo --reason "not planned"',
         f"stop session {SPACED} {EVIL}"]
CHANGED = ["gh issue close 13 -R owner/repo", "state: tasks 2,3 -> closed, feature -> closed"]
DEFAULT_REASON = "closed from the flowy board"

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
    parts = [w.render().plain for w in app.screen.query(Static)]
    for t in app.screen.query(DataTable):
        parts += [" ".join(rendered(c).plain for c in t.get_row_at(i)) for i in range(t.row_count)]
    return "\n".join(parts)


def button(app, prefix):
    found = [b for b in app.screen.query(Button) if b.label.plain.startswith(prefix)]
    assert found, [b.label.plain for b in app.screen.query(Button)]
    return found[0]


def confirm_button(app):
    found = [b for b in app.screen.query(Button) if b.label.plain != "Cancel"]
    assert len(found) == 1, [b.label.plain for b in app.screen.query(Button)]
    return found[0]


async def press(pilot, *key):
    await pilot.press(*key)
    await settle(pilot)


async def click_close(pilot, reason=""):
    pilot.app.screen.query_one(Input).value = reason
    button(pilot.app, "Close").press()
    await settle(pilot)


@unittest.skipIf(board is None, "textual is not installed")
class ActionsTest(unittest.IsolatedAsyncioTestCase):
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
                self.assertEqual(button(app, "Close").label.plain, "Close feature and 2 tasks")
                self.assertFalse(app.screen.query_one(Switch).value)
                self.assertEqual(app.screen.query_one(Input).placeholder, DEFAULT_REASON)

                app.screen.query_one(Switch).value = True
                await settle(pilot)
                self.assertEqual(flowy.calls[1:], [("close", "--delete-branch", "--dry-run")])
                self.assertIn("delete branch b2 (remote owner/repo)", dialog_text(app))
                await click_close(pilot, "dup")
                self.assertEqual(flowy.calls[2:],
                                 [("close", "--delete-branch", "--reason", "dup", "--expect", "def")])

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
                    await press(pilot, "escape")
                    self.assertEqual(screen_name(pilot.app), below)
                    self.assertEqual(len(flowy.calls), 1)
                    self.assertIn("--dry-run", flowy.calls[0])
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
                        self.assertEqual(button(app, "Close").label.plain, "Close task 2")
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
                self.assertEqual(button(app, "Close").label.plain, "Close feature and 2 tasks")
                self.assertNotIn("task 2 · open thing", dialog_text(app))
                path = root / "alpha/features/feat/state.json"
                state = json.loads(path.read_text(encoding="utf-8"))
                state["tasks"]["2"]["stage"] = "merged"
                path.write_text(json.dumps(state), encoding="utf-8")
                await click_close(pilot, "dup")
                self.assertEqual(button(app, "Close").label.plain, "Close feature and 1 tasks")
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
                await press(pilot, "R")
                self.assertEqual(screen_name(app), "ConfirmDialog")
                text = dialog_text(app)
                self.assertIn("Release feat?", text)
                self.assertIn("task 1", text)
                for kept in ("task 2", "task 3"):
                    self.assertNotIn(kept, text)
                await press(pilot, "escape")
                self.assertEqual(screen_name(app), "FeatureScreen")
                self.assertEqual(flowy.calls, [])

                await press(pilot, "R")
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
                    await press(pilot, "R")
                    confirm_button(pilot.app).press()
                    await settle(pilot)
                    self.assert_note(pilot.app, shown, "error")

    async def test_release_key_refused(self):
        with workspaces(SPEC), actions() as flowy:
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_feature(pilot)
                await press(pilot, "R")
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
                await press(pilot, "R")
                confirm_button(pilot.app).press()
                await settle(pilot)
                self.assertEqual(flowy.calls, [("release",)])


class SendIfLiveTest(unittest.TestCase):
    """agterm.send_if_live: the orchestrator state.json records, only while it is live, and never a new one."""

    def send(self, orchestrator, live, complete=True, delivered=True):
        with tempfile.TemporaryDirectory() as tmp:
            fdir = pathlib.Path(tmp)
            write(fdir, "state.json", json.dumps({"feature": "feat", "orchestrator": orchestrator}))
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
