"""The shortcuts on dialog and Inbox form buttons: labels, and click / key / focused Enter parity."""
import contextlib
import tempfile
import threading
import unittest
from unittest import mock

from tests import test_board_task_worktree as worktree
from tests.board_case import BoardCase
from tests.test_board_actions import actions, requests, session_info
from tests.test_board_cleanup import dry as cleanup_dry, finished, flowy_state, item
from tests.test_board_screens import (ADDR, agterm, board, board_need, fully_visible, open_feature, open_inbox, open_row,
                                      open_task, region_text, screen_name, screen_text, sending, settle, state_result, until,
                                      workspaces)

if board is not None:
    from textual.widgets import Button, Input, Static, TextArea

    from screens.answer import AnswerForm
    from screens.change_plan import ChangePlanDialog
    from screens.cleanup import CleanupDialog
    from screens.close import CloseDialog
    from screens.confirm import ConfirmDialog
    from screens.start import StartDialog

HINT = "⏎ focused button"
TASKS = {"1": {"stage": "todo", "title": "first"},
         "2": {"stage": "todo", "title": "second", "depends": [1]}}
SPEC = {"alpha": {"feat": {"stage": "in-progress", "tasks": TASKS,
                           "needs": [board_need(options=["Soft", "Hard"])]}}}
SIZES = ((40, 20), (80, 24), (120, 40))


def dialogs():
    """name -> (the dialog of the feature's state, the expected button labels by id)."""
    return {
        "confirm": (lambda st: ConfirmDialog("Release feat?", ["task 1"], "Release"),
                    {"cancel": "Cancel Esc", "confirm": "Release ⌃s"}),
        "start": (lambda st: StartDialog(st, 2), {"cancel": "Cancel Esc", "confirm": "Start anyway ⌃s"}),
        "close task": (lambda st: CloseDialog(st, "2"), {"cancel": "Cancel Esc", "close": "Close task 2 ⌃s"}),
        "close feature": (lambda st: CloseDialog(st),
                          {"cancel": "Cancel Esc", "close": "Close feature and 2 tasks ⌃s"}),
        "cleanup": (lambda st: CleanupDialog(st), {"cancel": "Cancel Esc", "confirm": "Clean up ⌃s"}),
        "add": (lambda st: ChangePlanDialog(st, "add"),
                {"add-mode": "a · Add task", "revise-mode": "e · Revise plan", "cancel": "Cancel Esc",
                 "send": "Send to a new session ⌃s"}),
        "revise": (lambda st: ChangePlanDialog(st, "revise"),
                   {"add-mode": "a · Add task", "revise-mode": "e · Revise plan", "cancel": "Cancel Esc",
                    "send": "Send to orchestrator ⌃s"}),
    }


@contextlib.contextmanager
def effects():
    """Every effect the dialogs reach: the dry-runs of close and cleanup answer, nothing else runs."""
    def run_state(fdir, *args, **kwargs):
        if args[0] == "cleanup" and "--dry-run" in args:
            return cleanup_dry([item("branch", "b1")])
        if "--dry-run" in args:
            return state_result("gh issue close 1 -R owner/repo\nexpect abc\n")
        return state_result("r1\n")

    with mock.patch.object(agterm, "has_agterm", return_value=True), \
            mock.patch.object(agterm, "run_flowy_state", side_effect=run_state) as state, \
            mock.patch.object(agterm, "deliver", return_value=True) as deliver, \
            mock.patch.object(agterm, "send_if_live", return_value=True), \
            mock.patch.object(agterm, "plan_request", return_value=("SID-PLAN", "")) as plan, \
            mock.patch.object(agterm, "jump", return_value=True) as jump:
        yield mock.Mock(state=state, deliver=deliver, plan=plan, jump=jump)


async def push(pilot, make, results=None):
    """Open the dialog over the feature page; its dismissal values are appended to results."""
    app = pilot.app
    feature = app.screen
    app.push_screen(make(feature.st), None if results is None else results.append)
    await settle(pilot)
    return app.screen


async def dismiss(pilot):
    """Back to the feature page."""
    pilot.app.screen.dismiss()
    await settle(pilot)


async def activate(pilot, way, button_id, key):
    """Use the button by a click, its key, or Enter while it has the focus."""
    app = pilot.app
    if way == "key":
        await pilot.press(key)
    else:
        target = app.screen.query_one(f"#{button_id}", Button)
        target.scroll_visible(animate=False, immediate=True)
        await pilot.pause()
        if way == "click":
            await pilot.click(f"#{button_id}")
        else:
            target.focus()
            await pilot.pause()
            await pilot.press("enter")
    await settle(pilot)


def fill(app, name):
    if name == "add":
        app.screen.query_one("#title", Input).value = "Show linked"
        app.screen.query_one("#what", TextArea).text = "what"
    elif name == "revise":
        app.screen.query_one("#text", TextArea).text = "split task 2"


@unittest.skipIf(board is None, "textual is not installed")
class ShortcutTest(BoardCase):
    async def assert_shown(self, pilot, button, label):
        button.scroll_visible(animate=False, immediate=True)
        await pilot.pause()
        self.assertEqual(button.label.plain, label)
        self.assertTrue(fully_visible(pilot.app, button), f"{label}: {button.region}")
        self.assertIn(label, region_text(pilot.app, button.region), f"{label} is cut")

    async def assert_hint(self, pilot, text):
        found = [w for w in pilot.app.screen.query(Static) if text in str(w.render())]
        self.assertEqual(len(found), 1, f"{text!r}")
        found[0].scroll_visible(animate=False, immediate=True)
        await pilot.pause()
        self.assertIn(text, screen_text(pilot.app))

    async def test_dialog_shortcut_labels(self):
        for size in SIZES:
            with workspaces(SPEC), effects():
                async with board.Board().run_test(size=size) as pilot:
                    await open_feature(pilot)
                    for name, (make, labels) in dialogs().items():
                        with self.subTest(size=size, dialog=name):
                            screen = await push(pilot, make)
                            self.assertEqual({b.id for b in screen.query(Button)}, set(labels))
                            for button_id, label in labels.items():
                                await self.assert_shown(pilot, screen.query_one(f"#{button_id}", Button), label)
                            await self.assert_hint(pilot, HINT)
                        await dismiss(pilot)
            with self.subTest(size=size, dialog="answer"), workspaces(SPEC), effects():
                async with board.Board().run_test(size=size) as pilot:
                    await open_inbox(pilot)
                    await open_row(pilot, "n:feat:q1")
                    form = pilot.app.screen.query_one(AnswerForm)
                    self.assertEqual({b.id for b in form.query(Button)}, {"jump", "send"})
                    await self.assert_shown(pilot, form.query_one("#jump", Button), "Jump to session j")
                    await self.assert_shown(pilot, form.query_one("#send", Button), "Send answer ⏎ ⌃s")
                    await self.assert_hint(pilot, HINT)
                    await self.assert_hint(pilot, "Esc list")

    async def test_force_remove_needs_its_own_key(self):
        """A held ctrl+s from "Clear the worktree?" must not reach --force; ctrl+f, click and Enter run it once."""
        with tempfile.TemporaryDirectory() as tree, \
                workspaces(worktree.spec({"stage": "merged", "worktree": tree})):
            calls = worktree.ClearActionTest.fake_script(self)
            async with board.Board().run_test(size=(120, 40)) as pilot:
                await open_task(pilot)
                await settle(pilot)
                for way in ("click", "key", "enter"):
                    with self.subTest(way=way):
                        calls.clear()
                        pilot.app.clear_notifications()  # a toast would take the click
                        await pilot.press("w")
                        await settle(pilot)
                        await pilot.press("ctrl+s")
                        await settle(pilot)
                        force = pilot.app.screen
                        self.assertIsInstance(force, ConfirmDialog)
                        await pilot.press("ctrl+s", "ctrl+s")
                        await settle(pilot)
                        self.assertIs(pilot.app.screen, force)
                        self.assertEqual(len(calls), 1, calls)
                        await self.assert_shown(pilot, force.query_one("#confirm", Button), "Force remove ⌃f")
                        await activate(pilot, way, "confirm", "ctrl+f")
                        self.assertEqual(screen_name(pilot.app), "TaskScreen")
                        self.assertEqual(["--force" in c for c in calls], [False, True], calls)

    async def test_buttons_stay_in_a_row_when_they_fit(self):
        """A narrow dialog lowers the buttons' min width: the labels alone decide whether they stack."""
        with workspaces(SPEC), effects():
            async with board.Board().run_test(size=(48, 30)) as pilot:
                await open_feature(pilot)
                screen = await push(pilot, dialogs()["close feature"][0])
                cancel, close = screen.query_one("#cancel"), screen.query_one("#close")
                self.assertEqual(cancel.region.y, close.region.y, (cancel.region, close.region))

    async def test_dialog_activation_parity(self):
        for name, (make, labels) in dialogs().items():
            submit = next(i for i in ("confirm", "close", "send") if i in labels)
            with workspaces(SPEC), effects() as fx:
                async with board.Board().run_test(size=(120, 40)) as pilot:
                    await open_feature(pilot)
                    app = pilot.app
                    for way in ("click", "key", "enter"):
                        for button_id, key in ((submit, "ctrl+s"), ("cancel", "escape")):
                            with self.subTest(dialog=name, way=way, button=button_id):
                                app.clear_notifications()  # a toast would take the click
                                results = []
                                await push(pilot, make, results)
                                fill(app, name)
                                await pilot.pause()
                                fx.state.reset_mock()
                                fx.deliver.reset_mock()
                                await activate(pilot, way, button_id, key)
                                self.assertEqual(screen_name(app), "FeatureScreen")
                                self.assertEqual(len(results), 1, results)
                                runs = [c.args[1] for c in fx.state.call_args_list if "--dry-run" not in c.args]
                                submitted = button_id == submit
                                if not submitted:
                                    self.assertNotIn(True, results)
                                    fx.state.assert_not_called()
                                    fx.deliver.assert_not_called()
                                if name in ("confirm", "start"):
                                    self.assertEqual(results, [submitted])
                                    self.assertEqual(runs, [])
                                else:
                                    command = {"close task": "close", "close feature": "close",
                                               "cleanup": "cleanup", "add": "request", "revise": "request"}[name]
                                    self.assertEqual(runs, [command] if submitted else [])
        await self.check_answer_parity()

    async def test_mode_button_parity(self):
        """a / e, a click and a focused Enter switch the mode of the open change-plan dialog."""
        with workspaces(SPEC), effects() as fx:
            async with board.Board().run_test(size=(120, 40)) as pilot:
                await open_feature(pilot)
                screen = await push(pilot, dialogs()["add"][0])
                fx.state.reset_mock()
                for way in ("click", "key", "enter"):
                    for mode, key, field in (("revise", "e", "text"), ("add", "a", "title")):
                        with self.subTest(way=way, mode=mode):
                            screen.query_one("#cancel", Button).focus()  # a text field would take the key
                            await pilot.pause()
                            await activate(pilot, way, f"{mode}-mode", key)
                            self.assertIs(pilot.app.screen, screen)
                            self.assertEqual(screen.mode, mode)
                            self.assertEqual(screen.focused.id, field)
                            self.assertEqual({n: screen.query_one(f"#{n}").display for n in ("add", "revise")},
                                             {"add": mode == "add", "revise": mode == "revise"})
                fx.state.assert_not_called()
                fx.deliver.assert_not_called()

    async def check_answer_parity(self):
        for way in ("click", "key", "enter"):
            with self.subTest(dialog="answer", way=way), workspaces(SPEC), \
                    sending(state_result("Soft\n")) as sent:
                async with board.Board().run_test(size=(120, 40)) as pilot:
                    await open_inbox(pilot)
                    await open_row(pilot, "n:feat:q1")
                    pilot.app.screen.query_one("#other", Input).value = "x"
                    await pilot.press("space")  # the focused radio set: the first option
                    await settle(pilot)
                    await activate(pilot, way, "send", "ctrl+s")
                    sent.state.assert_called_once()
                    sent.deliver.assert_called_once()
        with workspaces(SPEC), effects() as fx, \
                mock.patch.object(agterm, "live_snapshot", return_value=(session_info(ADDR.split(":")[0]), True)):
            async with board.Board().run_test(size=(120, 40)) as pilot:
                await open_inbox(pilot)
                await open_row(pilot, "n:feat:q1")
                for way in ("click", "key", "enter"):
                    with self.subTest(button="jump", way=way):
                        fx.jump.reset_mock()
                        await activate(pilot, way, "jump", "j")
                        fx.jump.assert_called_once()
                        fx.state.assert_not_called()

    async def test_disabled_and_typing(self):
        await self.check_pending_dry_run()
        await self.check_sending()
        await self.check_typing()

    async def check_pending_dry_run(self):
        for name in ("close task", "close feature", "cleanup"):
            release = threading.Event()
            calls = []

            def run_state(fdir, *args, **kwargs):
                calls.append(args)
                release.wait(10)
                return finished(code=2, stderr="stopped")

            with self.subTest(pending=name), workspaces(SPEC), \
                    mock.patch.object(agterm, "run_flowy_state", side_effect=run_state):
                async with board.Board().run_test(size=(120, 40)) as pilot:
                    await open_feature(pilot)
                    pilot.app.push_screen(dialogs()[name][0](pilot.app.screen.st))
                    self.assertTrue(await until(pilot, lambda: calls))
                    screen = pilot.app.screen
                    await pilot.press("ctrl+s")
                    await pilot.pause()
                    self.assertIs(pilot.app.screen, screen)
                    release.set()
                    await settle(pilot)
                    self.assertEqual([c for c in calls if "--dry-run" not in c], [])

    async def check_sending(self):
        """A second ctrl+s while the first is still being sent does nothing."""
        for name in ("close task", "cleanup", "revise", "answer"):
            release = threading.Event()
            calls = []

            def run_state(fdir, *args, **kwargs):
                if "--dry-run" in args:
                    if args[0] == "cleanup":
                        return cleanup_dry([item("branch", "b1")])
                    return state_result("gh issue close 1 -R owner/repo\nexpect abc\n")
                calls.append(args)
                release.wait(10)
                return state_result("r1\n", code=2, stderr="stopped")

            with self.subTest(sending=name), workspaces(SPEC), \
                    mock.patch.object(agterm, "has_agterm", return_value=True), \
                    mock.patch.object(agterm, "run_flowy_state", side_effect=run_state), \
                    mock.patch.object(agterm, "deliver", return_value=True):
                async with board.Board().run_test(size=(120, 40)) as pilot:
                    app = pilot.app
                    if name == "answer":
                        await open_inbox(pilot)
                        await open_row(pilot, "n:feat:q1")
                        await pilot.press("space")
                    else:
                        await open_feature(pilot)
                        await push(pilot, dialogs()[name][0])
                        fill(app, name)
                    await pilot.pause()
                    screen = app.screen
                    await pilot.press("ctrl+s")
                    self.assertTrue(await until(pilot, lambda: calls))
                    await pilot.press("ctrl+s")
                    await pilot.pause()
                    self.assertIs(app.screen, screen)
                    release.set()
                    await settle(pilot)
                    self.assertEqual(len(calls), 1, calls)

    async def type_into(self, pilot, selector):
        field = pilot.app.screen.query_one(selector)
        field.focus()
        await pilot.pause()
        await pilot.press("a", "e", "j")
        await pilot.pause()
        self.assertEqual(field.text if isinstance(field, TextArea) else field.value, "aej", selector)

    async def check_typing(self):
        with workspaces(SPEC), effects() as fx:
            async with board.Board().run_test(size=(120, 40)) as pilot:
                await open_feature(pilot)
                for name, selectors in (("start", ("#text",)), ("close task", ("Input",)), ("add", ("#title", "#what")),
                                        ("revise", ("#text",))):
                    with self.subTest(typing=name):
                        screen = await push(pilot, dialogs()[name][0])
                        fx.state.reset_mock()
                        for selector in selectors:
                            await self.type_into(pilot, selector)
                        self.assertIs(pilot.app.screen, screen)
                        if name in ("add", "revise"):
                            self.assertEqual(screen.mode, name)
                        fx.state.assert_not_called()
                    await dismiss(pilot)
        with self.subTest(typing="answer"), workspaces(SPEC), effects() as fx, \
                mock.patch.object(agterm, "live_snapshot", return_value=(session_info(ADDR.split(":")[0]), True)):
            async with board.Board().run_test(size=(120, 40)) as pilot:
                await open_inbox(pilot)
                await open_row(pilot, "n:feat:q1")
                for selector in ("#other", "#note"):
                    await self.type_into(pilot, selector)
                self.assertEqual(screen_name(pilot.app), "InboxScreen")
                fx.jump.assert_not_called()
                fx.state.assert_not_called()
