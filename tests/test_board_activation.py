"""One click activates rows, feature chips, the Actions menu and task file entries. Needs textual."""
import contextlib
import unittest
from unittest import mock

from tests.board_case import BoardCase
from tests.helpers import write
from tests.test_board_screens import (board, board_need, form_has_focus, fully_visible, highlight, keys, open_feature,
                                      open_inbox, open_task, region_text, screen_name, settle, statics_saying, table,
                                      workspaces)

if board is not None:
    import agterm
    from textual.actions import parse
    from textual.widgets import OptionList
    from screens.actions import ActionsDialog
    from screens.answer import AnswerForm
    from screens.base import FeatureScreenBase, GroupedTable
    from screens.feature import CHIPS, FeatureScreen
    from screens.inbox import InboxScreen
    from screens.task import TaskScreen
    from screens.workspace import WorkspaceScreen
    from screens.workspaces import WorkspacesScreen

# key: (the FeatureScreen method its binding runs, the method's arguments)
ACTIONS = {"p": ("action_view", ("1_plan.md",)), "s": ("action_view", ("0_specs.md",)),
           "S": ("action_sync_now", ()), "a": ("action_change_plan", ("add",)),
           "e": ("action_change_plan", ("revise",)), "f": ("action_orchestrator", ()),
           "R": ("action_release", ()), "D": ("action_deps", ()), "x": ("action_close", ()),
           "X": ("action_close_feature", ()), "c": ("action_cleanup", ()), "L": ("action_view_log", ())}
SIZES = ((40, 20), (80, 24), (120, 40))
FEATURE_SPEC = {"alpha": {"feat": {"stage": "in-progress", "tasks": {"1": {"stage": "todo", "title": "task 1"},
                                                                     "2": {"stage": "todo", "title": "task 2"},
                                                                     "3": {"stage": "todo", "title": "task 3"}}}}}


def words(text) -> str:
    return " ".join(str(text).split())


@contextlib.contextmanager
def mocked_actions():
    """Every feature action replaced by a mock: {method name: mock}."""
    patchers = {name: mock.patch.object(FeatureScreen, name) for name, _args in ACTIONS.values()}
    try:
        yield {name: patcher.start() for name, patcher in patchers.items()}
    finally:
        for patcher in patchers.values():
            patcher.stop()


def calls(mocks) -> list[tuple[str, tuple]]:
    return [(name, c.args) for name, m in mocks.items() for c in m.call_args_list]


async def click_widget(pilot, widget, dx=2, dy=1):
    await pilot.click(offset=(widget.region.x + dx, widget.region.y + dy))
    await settle(pilot)


async def open_menu(test, pilot):
    await pilot.press("m")
    await settle(pilot)
    test.assertEqual(screen_name(pilot.app), "ActionsDialog")
    return pilot.app.screen.query_one(OptionList)


def option_index(options, text: str) -> int:
    prompts = [words(options.get_option_at_index(i).prompt) for i in range(options.option_count)]
    return prompts.index(text)


async def show_option(pilot, options, index):
    """Scroll the menu to the option; its line within the list's content."""
    options.scroll_to(y=max(0, index - options.scrollable_content_region.height + 1), animate=False, force=True)
    await pilot.pause()
    return index - int(options.scroll_offset.y)


def row_y(t, key: str) -> int:
    """The row's first line, from the top of the table widget."""
    index = t.get_row_index(key)
    above = sum(row.height for row in t.ordered_rows[:index])
    return (t.header_height if t.show_header else 0) + above - int(t.scroll_offset.y)


def column_x(t, column: int) -> int:
    return sum(c.get_render_width(t) for c in t.ordered_columns[:column]) + 1


class ActivationTest(BoardCase):
    async def test_action_keys_at_all_sizes(self):
        self.assertEqual([key for key, _label in CHIPS], list(ACTIONS))
        for size in SIZES:
            short = size[1] < 30 or size[0] < 80
            with self.subTest(size=size), workspaces(FEATURE_SPEC):
                async with board.Board().run_test(size=size) as pilot:
                    await open_feature(pilot)
                    app = pilot.app
                    self.assertGreaterEqual(table(app).region.height - 1, 3 if size == (40, 20) else 1)
                    if not short:
                        for key, label in CHIPS:
                            found = statics_saying(app, f"{key} {label}")
                            self.assertEqual(len(found), 1, key)
                            self.assertTrue(fully_visible(app, found[0]), key)
                            self.assertIn(f"{key} {label}", words(region_text(app, found[0].region)))
                        continue
                    self.assertFalse(app.screen.query_one("#chips").display)
                    hint = app.screen.query_one("#hint")
                    self.assertTrue(fully_visible(app, hint), hint.region)
                    self.assertEqual(hint.region.height, 1)
                    self.assertTrue(region_text(app, hint.region).strip().startswith("m Actions · "))
                    await click_widget(pilot, hint, dx=2, dy=0)
                    self.assertEqual(screen_name(app), "ActionsDialog")
                    options = app.screen.query_one(OptionList)
                    self.assertTrue(fully_visible(app, options), options.region)
                    for text in [*(f"{key} {label}" for key, label in CHIPS), "Esc Cancel"]:
                        await show_option(pilot, options, option_index(options, text))
                        self.assertIn(text, words(region_text(app, options.region)))

    async def test_chip_activation_parity(self):
        """Boundary: the board app's mouse hit testing and key dispatch.

        Every chip and menu option is clicked; `a` (an action with an argument) also runs by key, menu Enter and
        menu key. ActivationDecisionTest maps those three ways for every chip."""
        for size, ways in (((120, 40), ("key", "chip")), ((80, 24), ("menu click", "menu enter", "menu key"))):
            with workspaces(FEATURE_SPEC), mocked_actions() as mocks:
                async with board.Board().run_test(size=size) as pilot:
                    await open_feature(pilot)
                    app = pilot.app
                    for key, label in CHIPS:
                        method, args = ACTIONS[key]
                        text = f"{key} {label}"
                        for way in ways:
                            if way not in ("chip", "menu click") and key != "a":
                                continue
                            with self.subTest(key=key, way=way):
                                for m in mocks.values():
                                    m.reset_mock()
                                if way == "key":
                                    await pilot.press(key)
                                elif way == "chip":
                                    found = statics_saying(app, text)
                                    self.assertEqual(len(found), 1)
                                    await click_widget(pilot, found[0])
                                else:
                                    options = await open_menu(self, pilot)
                                    index = option_index(options, text)
                                    if way == "menu click":
                                        line = await show_option(pilot, options, index)
                                        content = options.content_region
                                        await pilot.click(offset=(content.x + 2, content.y + line))
                                    elif way == "menu key":
                                        await pilot.press(key)
                                    else:
                                        self.assertIs(app.focused, options)
                                        options.highlighted = index
                                        await pilot.press("enter")
                                await settle(pilot)
                                self.assertEqual(calls(mocks), [(method, args)])
                                self.assertEqual(screen_name(app), "FeatureScreen")

    async def test_menu_cancel_and_repeated_input(self):
        with workspaces(FEATURE_SPEC), mocked_actions() as mocks:
            async with board.Board().run_test(size=(80, 24)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                for way in ("escape", "Esc Cancel"):
                    with self.subTest(way=way):
                        options = await open_menu(self, pilot)
                        if way == "escape":
                            await pilot.press("escape")
                        else:
                            options.highlighted = option_index(options, way)
                            await pilot.press("enter")
                        await settle(pilot)
                        self.assertEqual(screen_name(app), "FeatureScreen")
                        self.assertEqual(calls(mocks), [])
                for second in ("select", "escape"):
                    with self.subTest(queued=second):
                        mocks["action_sync_now"].reset_mock()
                        options = await open_menu(self, pilot)
                        dialog = app.screen
                        options.highlighted = option_index(options, "S sync now")
                        options.action_select()
                        if second == "select":
                            options.action_select()  # queued before the first one is handled
                        await settle(pilot)
                        if second == "escape":
                            dialog.action_cancel()  # an Esc that was already on its way to the menu
                            await settle(pilot)
                        self.assertEqual(screen_name(app), "FeatureScreen")
                        self.assertEqual(calls(mocks), [("action_sync_now", ())])

    async def test_only_a_single_primary_click_runs_a_chip(self):
        with workspaces(FEATURE_SPEC), mocked_actions() as mocks:
            async with board.Board().run_test(size=(120, 40)) as pilot:
                await open_feature(pilot)
                chip = statics_saying(pilot.app, "S sync now")[0]
                offset = (chip.region.x + 2, chip.region.y + 1)
                await pilot.click(offset=offset, button=3)
                await settle(pilot)
                self.assertEqual(calls(mocks), [])
                await pilot.click(offset=offset, times=2)
                await settle(pilot)
                self.assertEqual(calls(mocks), [("action_sync_now", ())])

    async def test_double_click_opens_one_level(self):
        with workspaces({"alpha": {"one": {}}}):
            async with board.Board().run_test(size=(160, 40)) as pilot:
                await settle(pilot)
                app = pilot.app
                depth = len(app.screen_stack)
                await pilot.click(table(app), offset=(2, row_y(table(app), "alpha")), times=2)
                await settle(pilot)
                self.assertEqual(len(app.screen_stack), depth + 1)

    async def test_stale_click_past_the_last_row(self):
        with workspaces(FEATURE_SPEC):
            async with board.Board().run_test(size=(120, 40)) as pilot:
                await open_feature(pilot)
                t = table(pilot.app)
                event = mock.Mock(button=1, chain=1)
                event.style.meta = {"row": t.row_count, "column": 0}
                GroupedTable._on_click(t, event)  # the row was there when the click was forwarded

    async def test_one_click_on_another_question_focuses_its_form(self):
        needs = [board_need("q1", "first question"), board_need("q2", "second question")]
        with workspaces({"alpha": {"feat": {"needs": needs}}}):
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_inbox(pilot)
                app = pilot.app
                await highlight(pilot, "n:feat:q1")
                await pilot.click(table(app), offset=(2, row_y(table(app), "n:feat:q2")))
                await settle(pilot)
                self.assertTrue(form_has_focus(app))
                self.assertEqual(app.screen.current_key(), "n:feat:q2")
                self.assertIn("second question", words(region_text(app, app.screen.query_one(AnswerForm).region)))

    async def check_table(self, pilot, cls, first, second, target, inert):
        """One click on `second` (a row, again, another cell) opens it once; a click on `inert` does nothing.

        `target` tells whether the opened screen is the one of `second`."""
        app = pilot.app
        source = app.screen
        depth = len(app.screen_stack)
        t = table(app)
        await highlight(pilot, first)
        other_cell = (column_x(t, 2), 0) if len(t.ordered_columns) > 2 else (2, 1)
        with mock.patch.object(cls, "action_open", autospec=True, side_effect=cls.action_open) as opened:
            for name, (x, dy) in (("other row", (2, 0)), ("same row", (2, 0)), ("other cell", other_cell)):
                with self.subTest(screen=cls.__name__, click=name):
                    opened.reset_mock()
                    await pilot.click(table(app), offset=(x, row_y(table(app), second) + dy))
                    await settle(pilot)
                    self.assertEqual(opened.call_count, 1)
                    self.assertEqual(len(app.screen_stack), depth + 1)
                    self.assertTrue(target(app.screen), screen_name(app))
                    await pilot.press("escape")
                    await settle(pilot)
                    self.assertIs(app.screen, source)
                    self.assertEqual(source.current_key(), second)
            await highlight(pilot, first)
            offsets = {key: (2, row_y(table(app), key)) for key in inert}
            if table(app).show_header:
                offsets["column header"] = (2, 0)
            t = table(app)
            below = row_y(t, keys(app)[-1]) + t.ordered_rows[-1].height
            if below < t.region.height:
                offsets["below the rows"] = (2, below)
            right = column_x(t, len(t.ordered_columns)) + 1
            if right < t.region.width:
                offsets["right of the columns"] = (right, row_y(t, second))
            if cls is not WorkspacesScreen:  # its table is exactly as large as its rows and columns
                self.assertTrue({"below the rows", "right of the columns"} & set(offsets), "no empty area to click")
            opened.reset_mock()
            for name, offset in offsets.items():
                with self.subTest(screen=cls.__name__, click=name):
                    await pilot.click(table(app), offset=offset)
                    await settle(pilot)
                    self.assertEqual(opened.call_count, 0)
                    self.assertIs(app.screen, source)
                    self.assertEqual(source.current_key(), first)
            with self.subTest(screen=cls.__name__, click="secondary button"):
                await pilot.click(table(app), offset=(2, row_y(table(app), second)), button=3)
                await settle(pilot)
                self.assertEqual(opened.call_count, 0)
                self.assertIs(app.screen, source)
                self.assertEqual(source.current_key(), first)

    async def test_single_click_navigation(self):
        size = (160, 40)
        with workspaces({"alpha": {"one": {}}, "beta": {"two": {}}}):
            async with board.Board().run_test(size=size) as pilot:
                await settle(pilot)
                await self.check_table(pilot, WorkspacesScreen, "alpha", "beta",
                                       lambda s: isinstance(s, WorkspaceScreen) and s.ws == "beta", [])
        with workspaces({"alpha": {"one": {"stage": "in-progress"}, "two": {"stage": "in-progress"}}}):
            async with board.Board().run_test(size=size) as pilot:
                await settle(pilot)
                await pilot.press("enter")
                await settle(pilot)
                inert = [k for k in keys(pilot.app) if k.startswith("g:")]
                self.assertEqual(inert, ["g:in-progress"])
                await self.check_table(pilot, WorkspaceScreen, "f:one", "f:two",
                                       lambda s: isinstance(s, FeatureScreen) and s.st["feature"] == "two", inert)
        tasks = {"1": {"stage": "todo"}, "2": {"stage": "todo"}, "3": {"stage": "failed"}}
        with workspaces({"alpha": {"feat": {"tasks": tasks}}}):
            async with board.Board().run_test(size=size) as pilot:
                await open_feature(pilot)
                inert = [k for k in keys(pilot.app) if k.startswith("g:")]
                self.assertIn("g:hint:3", inert)
                await self.check_table(pilot, FeatureScreen, "t:1", "t:2",
                                       lambda s: isinstance(s, TaskScreen) and s.n == "2", inert)
        tasks = {"1": {"stage": "failed", "updated": "2026-01-01T10:00:00"},
                 "2": {"stage": "failed", "updated": "2026-01-02T10:00:00"}}
        with workspaces({"alpha": {"feat": {"tasks": tasks}}}):
            async with board.Board().run_test(size=size) as pilot:
                await open_inbox(pilot)
                inert = [k for k in keys(pilot.app) if k.startswith("g:")]
                self.assertTrue(inert)
                await self.check_table(pilot, InboxScreen, "t:feat:1", "t:feat:2",
                                       lambda s: isinstance(s, FeatureScreen) and s.first_task == "2", inert)

    async def test_file_targets(self):
        files = {"p": "0_plan.md", "r": "review.md", "o": "result.md", "l": "log.md", "d": "diff"}
        spec = {"alpha": {"feat": {"repo": "/src/repo", "tasks": {"1": {"stage": "todo", "branch": "feature/x"}}}}}
        for size in ((40, 20), (120, 40)):
            with workspaces(spec) as root, mock.patch.object(agterm, "overlay", return_value=True) as overlay, \
                    mock.patch.object(FeatureScreenBase, "_diff") as diff:
                for name in ("0_plan.md", "review.md", "result.md", "log.md"):
                    write(root, f"alpha/features/feat/tasks/1/{name}", "text\n")
                async with board.Board().run_test(size=size) as pilot:
                    await open_task(pilot)
                    app = pilot.app
                    for key, name in files.items():
                        with self.subTest(size=size, key=key):
                            overlay.reset_mock()
                            diff.reset_mock()
                            await pilot.press(key)
                            await settle(pilot)
                            by_key = overlay.call_args_list, diff.call_args_list
                            self.assertEqual(len(by_key[0]) + len(by_key[1]), 1)
                            by_key = list(by_key[0]), list(by_key[1])
                            overlay.reset_mock()
                            diff.reset_mock()
                            box = app.screen.query_one("#files")
                            box.scroll_visible(animate=False, top=True, force=True)
                            await pilot.pause()
                            lines = region_text(app, box.region).splitlines()
                            y = next((i for i, line in enumerate(lines) if f"{key} {name}" in words(line)), None)
                            self.assertIsNotNone(y, lines)
                            await pilot.click(offset=(box.region.x + 3, box.region.y + y))
                            await settle(pilot)
                            self.assertEqual((overlay.call_args_list, diff.call_args_list), by_key)
                            self.assertEqual(screen_name(app), "TaskScreen")


class ActivationDecisionTest(unittest.TestCase):
    """Which action each key of CHIPS runs, without an app."""

    def test_every_chip_key_is_bound_to_its_action(self):
        bound = {b.key: parse(b.action)[1:] for b in FeatureScreen.BINDINGS}
        self.assertEqual([key for key, _label in CHIPS], list(ACTIONS))
        for key, _label in CHIPS:
            method, args = ACTIONS[key]
            with self.subTest(key=key):
                name, params = bound[key]
                self.assertEqual((f"action_{name}", params), (method, args))

    def test_every_menu_key_and_option_returns_its_action(self):
        actions = {b.key: b.action for b in FeatureScreen.BINDINGS}
        dialog = ActionsDialog([(key, label, actions[key]) for key, label in CHIPS])
        with mock.patch.object(ActionsDialog, "app", new_callable=mock.PropertyMock,
                               return_value=mock.Mock(screen=dialog)), \
                mock.patch.object(dialog, "dismiss") as dismiss:
            for key, _label in CHIPS:
                with self.subTest(key=key):
                    dismiss.reset_mock()
                    dialog.on_key(mock.Mock(character=key))
                    dismiss.assert_called_once_with(actions[key])
                    dismiss.reset_mock()
                    event = mock.Mock()
                    event.option.id = actions[key]
                    dialog.on_option_list_option_selected(event)
                    dismiss.assert_called_once_with(actions[key])
