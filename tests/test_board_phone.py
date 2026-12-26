"""The board on a phone: keys only on a narrow terminal (no mouse). Needs textual; skipped without it."""
import re
import threading
import unittest
from unittest import mock

from tests.board_case import BoardCase, write_workspaces
from tests.helpers import ROOT, write
from tests.test_board_activation import ACTIONS, calls, mocked_actions
from tests.test_board_screens import (board, board_need, edit_state, forms, highlight, input_value, keys, need, notes, open_inbox,
                                      open_task, refresh, region_text, screen_name, sending, settle, state_result,
                                      table, until, workspaces)

if board is not None:
    from textual import events
    from textual.widgets import Button, Input, OptionList, RadioSet

    import agterm
    from screens.base import BoardScreen, FeatureScreenBase
    from screens.footer import MoreButton, MoreMenu

SIZES = ((45, 35), (40, 20))
NOTHING_CHOSEN = "choose an option or type an answer"
QUESTION = {"alpha": {"feat": {"needs": [board_need(options=["Soft", "Hard"])]}}}
SEND = "Send answer ⏎ ⌃s"
# the asker of board_need is a running session, so Jump would really jump
LIVE = {"ASKER-1": {"id": "ASKER-1", "status": None, "window": None, "foreground": ["claude"], "commandWait": False}}


async def press(pilot, *pressed):
    await pilot.press(*pressed)
    await settle(pilot)


async def tab_to(test, pilot, selector, key="tab"):
    target = pilot.app.screen.query_one(selector)
    for _ in range(20):
        if pilot.app.focused is target:
            await settle(pilot)
            return
        await pilot.press(key)
    test.fail(f"{key} never reaches {selector}; focus is on {pilot.app.focused}")


async def open_question(test, pilot):
    """Workspaces -> Inbox -> the question's form, by keys."""
    await open_inbox(pilot)
    await press(pilot, "enter")
    test.assertEqual(len(forms(pilot.app)), 1)


async def fresh(pilot, root, state):
    """Rewrite the workspaces under root, go back to the workspaces screen and reload it with no notification left over."""
    pilot.app.clear_notifications()
    write_workspaces(root, state, replace=True)
    while len(pilot.app.screen_stack) > 2:  # the base screen is Textual's default; the board's first is the workspaces
        await pilot.app.pop_screen()
    await pilot.press("g")
    await settle(pilot)


def shown(app, selector):
    widget = app.screen.query_one(selector)
    return widget.region.area > 0 and app.screen.region.contains_region(widget.region)


def radio_index(app):
    return app.screen.query_one(RadioSet).pressed_index


def focused_id(app):
    return app.focused.id if app.focused is not None else None


def menus(app):
    return sum(isinstance(s, MoreMenu) for s in app.screen_stack)


@unittest.skipIf(board is None, "textual is not installed")
class PhoneInboxTest(BoardCase):
    async def test_group_by_size(self):
        for size in SIZES:
            with self.subTest(size=size), workspaces({}) as root:
                async with board.Board().run_test(size=size) as pilot:
                    await settle(pilot)
                    with self.case("test_return_gives_form_the_screen"):
                        await fresh(pilot, root, QUESTION)
                        await open_question(self, pilot)
                        app = pilot.app
                        self.assertFalse(app.screen.query_one("#inbox-list").display)
                        self.assertEqual(forms(app)[0].region.width, app.screen.region.width)
                        self.assertTrue(shown(app, "#send"), app.screen.query_one("#send").region)

                    with self.case("test_return_without_question_keeps_list"):
                        cases = (("empty", {}, "InboxScreen"),
                                 ("unanswerable", {"needs": [need()]}, "InboxScreen"),
                                 ("failed task", {"tasks": {"1": {"stage": "failed", "title": "t"}}}, "FeatureScreen"))
                        for name, fields, screen in cases:
                            with self.subTest(name):
                                await fresh(pilot, root, {"alpha": {"feat": fields}})
                                await open_inbox(pilot)
                                await press(pilot, "enter")
                                app = pilot.app
                                self.assertEqual(screen_name(app), screen)
                                self.assertEqual(forms(app), [])
                                if screen == "InboxScreen":
                                    self.assertTrue(app.screen.query_one("#inbox-list").display)
                                    self.assertTrue(shown(app, "#inbox-list"))

                    with self.case("test_esc_keeps_choice"):
                        needs = [board_need("q1", options=["Soft", "Hard"]), board_need("q2", "second?")]
                        with sending() as sent:
                            await fresh(pilot, root, {"alpha": {"feat": {"needs": needs}}})
                            await open_question(self, pilot)
                            app = pilot.app
                            row = table(app).cursor_row
                            await press(pilot, "down", "space")
                            await tab_to(self, pilot, "#note")
                            await press(pilot, "k", "e", "p", "t")
                            self.assertEqual((radio_index(app), input_value(app, "#note")), (1, "kept"))
                            await press(pilot, "escape")
                            self.assertEqual(screen_name(app), "InboxScreen")
                            self.assertTrue(app.screen.query_one("#inbox-list").display)
                            self.assertTrue(shown(app, "#inbox-list"))
                            self.assertIs(app.focused, table(app))
                            self.assertEqual(table(app).cursor_row, row)
                            sent.state.assert_not_called()
                            sent.deliver.assert_not_called()
                            await press(pilot, "enter")
                            self.assertFalse(app.screen.query_one("#inbox-list").display)
                            self.assertEqual((radio_index(app), input_value(app, "#note")), (1, "kept"))

                    with self.case("test_send_option_and_other_by_keys"):
                        with self.subTest("option"), sending(state_result("Hard\n")) as sent:
                            await fresh(pilot, root, QUESTION)
                            await open_question(self, pilot)
                            await press(pilot, "down", "space")
                            await tab_to(self, pilot, "#send")
                            await press(pilot, "enter")
                            sent.state.assert_called_once()
                            self.assertEqual(sent.state.call_args.args[1], "answer")
                            self.assertEqual(sent.state.call_args.args[-1], "Hard")
                        with self.subTest("other"), sending(state_result("abc\n")) as sent:
                            await fresh(pilot, root, QUESTION)
                            await open_question(self, pilot)
                            await press(pilot, "down", "down", "space")
                            await tab_to(self, pilot, "#other")
                            await press(pilot, "a", "b", "c", "enter")
                            sent.state.assert_not_called()
                            await press(pilot, "enter")
                            sent.state.assert_called_once()
                            self.assertEqual(sent.state.call_args.args[1], "answer")
                            self.assertEqual(sent.state.call_args.args[-1], "abc")

                    with self.case("test_empty_and_failed_send"):
                        for name, chosen in (("nothing chosen", ()), ("blank other", ("down", "down", "space"))):
                            with self.subTest(name), sending() as sent:
                                await fresh(pilot, root, QUESTION)
                                await open_question(self, pilot)
                                app = pilot.app
                                await press(pilot, *chosen)
                                if chosen:
                                    await tab_to(self, pilot, "#other")
                                    await press(pilot, "space", "space")
                                await tab_to(self, pilot, "#send")
                                app.clear_notifications()
                                await press(pilot, "enter")
                                sent.state.assert_not_called()
                                sent.deliver.assert_not_called()
                                warnings = [n for n in app._notifications if NOTHING_CHOSEN in n.message]
                                self.assertEqual([n.severity for n in warnings], ["warning"], notes(app))
                                self.assertEqual(len(forms(app)), 1)
                        with self.subTest("state fails"), sending(state_result("", 1, "boom\n")) as sent:
                            await fresh(pilot, root, QUESTION)
                            await open_question(self, pilot)
                            app = pilot.app
                            await press(pilot, "down", "space")
                            await tab_to(self, pilot, "#send")
                            app.clear_notifications()
                            await press(pilot, "enter")
                            sent.state.assert_called_once()
                            sent.deliver.assert_not_called()
                            self.assertEqual(len(forms(app)), 1)
                            self.assertFalse(app.screen.query_one("#inbox-list").display)
                            self.assertEqual(radio_index(app), 1)
                            self.assertFalse(app.screen.query_one("#send", Button).disabled)
                            errors = [n for n in app._notifications if "boom" in n.message]
                            self.assertEqual([n.severity for n in errors], ["error"], notes(app))

                    with self.case("test_return_in_field_focuses_send"):
                        cases = (("#other", ("down", "down", "space"), ("a", "b", "c"), "abc"),
                                 ("#note", ("space",), ("n",), "Soft — n"))
                        for field, chosen, typed, answer in cases:
                            with self.subTest(field), sending(state_result("ok\n")) as sent:
                                await fresh(pilot, root, QUESTION)
                                await open_question(self, pilot)
                                app = pilot.app
                                await press(pilot, *chosen)
                                await tab_to(self, pilot, field)
                                await press(pilot, *typed, "enter")
                                self.assertEqual(focused_id(app), "send")
                                sent.state.assert_not_called()
                                await press(pilot, "enter")
                                sent.state.assert_called_once()
                                sent.deliver.assert_called_once()
                                self.assertEqual(sent.state.call_args.args[-1], answer)

    async def test_group_small_screen(self):
        with workspaces({}) as root:
            async with board.Board().run_test(size=(40, 20)) as pilot:
                await settle(pilot)
                with self.case("test_wheel_reaches_form_bottom"):
                    long = " ".join(f"word{i}" for i in range(120))
                    await fresh(pilot, root, {"alpha": {"feat": {"needs": [board_need(text=long, options=["Soft", "Hard"])]}}})
                    await open_question(self, pilot)
                    app = pilot.app
                    body = forms(app)[0].query_one(".body")
                    self.assertTrue(shown(app, "#send"))
                    reached = set()
                    for _ in range(200):
                        before = body.scroll_y
                        body.post_message(events.MouseScrollDown(body, 1, 1, 0, 0, 0, False, False, False))
                        await pilot.wait_for_animation()
                        await settle(pilot)
                        for selector in ("#note", "#preview"):
                            region = app.screen.query_one(selector).region
                            if region.area and body.region.contains_region(region):
                                reached.add(selector)
                        if body.scroll_y == before:
                            break
                    self.assertGreater(body.scroll_y, 0, "the wheel does not scroll the form")
                    self.assertEqual(body.scroll_y, body.max_scroll_y)
                    self.assertEqual(reached, {"#note", "#preview"})
                    self.assertTrue(shown(app, "#preview"))
                    self.assertLessEqual(app.screen.query_one("#preview").region.bottom, body.region.bottom)
                    self.assertTrue(shown(app, "#send"))

                with self.case("test_focus_never_reaches_jump"):
                    cases = (("sent", state_result("ok\n")), ("state fails", state_result("", 1, "boom\n")))
                    for name, state in cases:
                        with self.subTest(name), sending(state) as sent, \
                                mock.patch.object(agterm, "live_snapshot", return_value=(LIVE, True)), \
                                mock.patch.object(agterm, "jump", return_value=True) as jump:
                            await fresh(pilot, root, QUESTION)
                            await open_question(self, pilot)
                            app = pilot.app
                            await press(pilot, "space")
                            await tab_to(self, pilot, "#send")
                            await press(pilot, "enter")
                            self.assertEqual(sent.state.call_count, 1)
                            self.assertEqual(focused_id(app), "send")
                            await press(pilot, "enter")
                            self.assertEqual(focused_id(app), "send")
                            jump.assert_not_called()

                    with self.subTest("return while sending"), sending() as sent, \
                            mock.patch.object(agterm, "live_snapshot", return_value=(LIVE, True)), \
                            mock.patch.object(agterm, "jump", return_value=True) as jump:
                        entered, release = threading.Event(), threading.Event()
                        self.addCleanup(release.set)

                        def deliver(st, text, **kwargs):
                            entered.set()
                            release.wait(10)
                            return True

                        sent.deliver.side_effect = deliver
                        await fresh(pilot, root, QUESTION)
                        await open_question(self, pilot)
                        app = pilot.app
                        await press(pilot, "space")
                        await tab_to(self, pilot, "#send")
                        await pilot.press("enter")  # no settle: the worker is held
                        self.assertTrue(await until(pilot, entered.is_set))
                        await pilot.press("enter")
                        await pilot.pause()
                        self.assertNotEqual(focused_id(app), "jump")
                        jump.assert_not_called()
                        release.set()
                        await settle(pilot)
                        self.assertEqual(focused_id(app), "send")
                        sent.deliver.assert_called_once()

    async def test_group_wide_screen(self):
        with workspaces({}) as root:
            async with board.Board().run_test(size=(120, 35)) as pilot:
                await settle(pilot)
                with self.case("test_wide_tab_back_to_list_clears_answering"):
                    await fresh(pilot, root, QUESTION)
                    await open_question(self, pilot)
                    app = pilot.app
                    await tab_to(self, pilot, "#inbox-list DataTable", key="shift+tab")
                    await pilot.resize_terminal(45, 35)
                    await settle(pilot)
                    self.assertTrue(app.screen.query_one("#inbox-list").display)
                    self.assertTrue(shown(app, "#inbox-list"))
                    await pilot.resize_terminal(120, 35)  # undo: the next case starts wide
                    await settle(pilot)

                with self.case("test_clicked_form_takes_screen_when_narrowed"):
                    await fresh(pilot, root, QUESTION)
                    await open_inbox(pilot)
                    await settle(pilot)
                    app = pilot.app
                    await pilot.click("#other")
                    await settle(pilot)
                    self.assertEqual(focused_id(app), "other")
                    await pilot.resize_terminal(45, 35)
                    await settle(pilot)
                    self.assertFalse(app.screen.query_one("#inbox-list").display)
                    await pilot.resize_terminal(120, 35)
                    await settle(pilot)

    async def test_tab_on_list_enters_form(self):
        for size in ((45, 35), (80, 35)):
            with self.subTest(size=size), workspaces({}) as root:
                async with board.Board().run_test(size=size) as pilot:
                    await settle(pilot)
                    for key in ("tab", "shift+tab"):
                        with self.subTest(key):
                            await fresh(pilot, root, QUESTION)
                            await open_inbox(pilot)
                            await settle(pilot)
                            app = pilot.app
                            self.assertIs(app.focused, table(app))
                            await press(pilot, key)
                            self.assertIs(app.focused, app.screen.query_one(RadioSet))
                            if size[0] == 45:
                                self.assertFalse(app.screen.query_one("#inbox-list").display)
                                self.assertTrue(shown(app, "#send"))

    async def test_answered_elsewhere_brings_list_back(self):
        with workspaces({}) as root:
            async with board.Board().run_test(size=(45, 35)) as pilot:
                await settle(pilot)
                for name, needs in (("another left", [board_need("q1"), board_need("q2", "second?")]),
                                    ("none left", [board_need("q1")])):
                    with self.subTest(name):
                        await fresh(pilot, root, {"alpha": {"feat": {"needs": needs}}})
                        await open_question(self, pilot)
                        app = pilot.app
                        edit_state(root / "alpha/features/feat", lambda state: state["needs"].pop(0))
                        await refresh(pilot)
                        self.assertTrue(app.screen.query_one("#inbox-list").display)
                        self.assertIs(app.focused, table(app))

    async def test_width_boundary(self):
        with workspaces(QUESTION):
            async with board.Board().run_test(size=(80, 35)) as pilot:
                await open_question(self, pilot)
                app = pilot.app
                left, right = app.screen.query_one("#inbox-list"), app.screen.query_one("#inbox-right")
                self.assertTrue(left.display)
                self.assertTrue(shown(app, "#inbox-list"))
                self.assertTrue(shown(app, "#inbox-right"))
                self.assertEqual(left.region.y, right.region.y)

        with workspaces(QUESTION):
            async with board.Board().run_test(size=(79, 35)) as pilot:
                await open_question(self, pilot)
                app = pilot.app
                self.assertFalse(app.screen.query_one("#inbox-list").display)
                await pilot.resize_terminal(80, 35)
                await settle(pilot)
                self.assertTrue(shown(app, "#inbox-list"))
                self.assertTrue(shown(app, "#inbox-right"))
                self.assertEqual(app.screen.query_one("#inbox-list").region.y,
                                 app.screen.query_one("#inbox-right").region.y)


@unittest.skipIf(board is None, "textual is not installed")
class PhoneKeysTest(BoardCase):
    async def test_full_stop_opens_more(self):
        spec = {"alpha": {"feat": {"tasks": {"1": {"stage": "todo"}}}}}
        for size in ((40, 20), (160, 50)):
            with self.subTest(size=size), workspaces({}) as root:
                async with board.Board().run_test(size=size) as pilot:
                    await settle(pilot)
                    for name, path in (("WorkspacesScreen", ()), ("FeatureScreen", ("enter", "enter"))):
                        with self.subTest(screen=name):
                            await fresh(pilot, root, spec)
                            await press(pilot, *path)
                            app = pilot.app
                            self.assertEqual(screen_name(app), name)
                            await press(pilot, "full_stop")
                            self.assertEqual(screen_name(app), "MoreMenu")
                            self.assertEqual(menus(app), 1)
                            depth = len(app.screen_stack)
                            await press(pilot, "full_stop")
                            self.assertEqual((menus(app), len(app.screen_stack)), (1, depth))
                            await press(pilot, "escape")
                            self.assertEqual(screen_name(app), name)

                    with self.subTest("filter input"):  # last: it leaves the filter text behind; the app is dropped after
                        await fresh(pilot, root, spec)
                        await press(pilot, "slash", "full_stop")
                        app = pilot.app
                        self.assertIsInstance(app.focused, Input)
                        self.assertEqual(app.focused.value, ".")
                        self.assertEqual(menus(app), 0)

    async def test_phone_labels(self):
        with workspaces(QUESTION):
            async with board.Board().run_test(size=(40, 20)) as pilot:
                await settle(pilot)
                await press(pilot, "enter")
                app = pilot.app
                more = app.screen.query_one(MoreButton)
                self.assertTrue(more.display)
                self.assertEqual(region_text(app, more.region).strip(), ". More")
                await press(pilot, "i", "enter")
                self.assertEqual(str(app.screen.query_one("#send", Button).label), SEND)
                self.assertIn(SEND, region_text(app, app.screen.query_one("#send").region))

    async def test_every_click_has_a_key(self):
        size = (45, 35)
        tasks = {"1": {"stage": "todo", "title": "first"},
                 "2": {"stage": "todo", "title": "second", "depends": [1], "branch": "feature/x"}}
        spec = {"alpha": {"feat": {"stage": "release-ready", "repo": "/src/repo", "tasks": tasks,
                                   "needs": [board_need()]}}}

        with workspaces({}) as root:
            async with board.Board().run_test(size=size) as pilot:
                await settle(pilot)
                with self.subTest("rows"):
                    await fresh(pilot, root, spec)
                    app = pilot.app
                    for name in ("WorkspaceScreen", "FeatureScreen", "TaskScreen"):
                        await press(pilot, "enter")
                        self.assertEqual(screen_name(app), name)
                    await press(pilot, "escape")
                    await highlight(pilot, "t:2")
                    await press(pilot, "enter")
                    deps = app.screen.query_one("#deps", OptionList)
                    await tab_to(self, pilot, "#deps")
                    await press(pilot, "down" if deps.highlighted is None else "home", "enter")
                    self.assertEqual((screen_name(app), app.screen.n), ("TaskScreen", "1"))

                with self.subTest("inbox question"):
                    await fresh(pilot, root, spec)
                    await open_question(self, pilot)

                with self.subTest("inbox task"):
                    await fresh(pilot, root, {"alpha": {"feat": {"tasks": {"1": {"stage": "failed"}}}}})
                    await open_inbox(pilot)
                    await press(pilot, "enter")
                    self.assertEqual(screen_name(pilot.app), "FeatureScreen")
                    self.assertEqual(pilot.app.screen.first_task, "1")

                with self.subTest("chips"), mocked_actions() as mocks:
                    await fresh(pilot, root, spec)
                    await press(pilot, "enter", "enter")
                    app = pilot.app
                    self.assertEqual(screen_name(app), "FeatureScreen")
                    for key, (method, args) in ACTIONS.items():
                        with self.subTest(key=key):
                            for m in mocks.values():
                                m.reset_mock()
                            await press(pilot, key)
                            self.assertEqual(calls(mocks), [(method, args)])
                    await press(pilot, "m")
                    self.assertEqual(screen_name(app), "ActionsDialog")

                with self.subTest("task files"), \
                        mock.patch.object(agterm, "overlay", return_value=True) as overlay, \
                        mock.patch.object(FeatureScreenBase, "_diff") as diff:
                    files = {"p": "0_plan.md", "r": "review.md", "o": "result.md", "l": "log.md"}
                    await fresh(pilot, root, spec)
                    for name in files.values():
                        write(root, f"alpha/features/feat/tasks/2/{name}", "text\n")
                    await open_task(pilot, "2")
                    await settle(pilot)
                    for key, name in files.items():
                        with self.subTest(key=key):
                            overlay.reset_mock()
                            await press(pilot, key)
                            overlay.assert_called_once()
                            self.assertEqual(overlay.call_args.args[0].name, name)
                    await press(pilot, "d")
                    diff.assert_called_once()

                with self.subTest("confirm dialog"), mock.patch.object(BoardScreen, "_release") as release:
                    await fresh(pilot, root, spec)
                    await press(pilot, "enter")
                    app = pilot.app
                    self.assertIn("f:feat", keys(app))
                    await press(pilot, "R")
                    self.assertEqual(screen_name(app), "ConfirmDialog")
                    await tab_to(self, pilot, "#confirm")
                    await press(pilot, "enter")
                    release.assert_called_once()
                    self.assertEqual(screen_name(app), "WorkspaceScreen")

        with self.subTest("more menu"), workspaces(spec):
            async with board.Board().run_test(size=(45, 12)) as pilot:  # too short for one page
                await settle(pilot)
                await press(pilot, "enter")
                app = pilot.app
                await press(pilot, "full_stop")
                first = app.focused
                await press(pilot, "pagedown")
                self.assertIsNot(app.focused, first)
                await press(pilot, "pageup")
                self.assertIs(app.focused, first)
                await press(pilot, "escape")
                self.assertEqual(screen_name(app), "WorkspaceScreen")
                await press(pilot, "full_stop", "tab")
                chosen = app.focused
                self.assertIsInstance(chosen, Button)
                entry = app.screen.entries[int(chosen.id.removeprefix("entry-"))]
                with mock.patch.object(app, "run_action") as run:
                    await press(pilot, "enter")
                    run.assert_called_once_with(entry.action, entry.namespace)
                self.assertEqual(screen_name(app), "WorkspaceScreen")


class PhoneReadmeTest(unittest.TestCase):
    def test_readme_names_phone_keys(self):
        text = (ROOT / "README.md").read_text(encoding="utf-8")
        paragraph = next(p for p in text.split("\n\n") if p.startswith("**Narrow terminals.**"))
        for pattern in (r"\btap", "⏎", r"\btab\b", r"\besc\b", r"`\.`"):
            with self.subTest(pattern):
                self.assertRegex(paragraph, re.compile(pattern, re.IGNORECASE))


if __name__ == "__main__":
    unittest.main()
