"""The board's footer: when it overflows, ". More" lists every footer action (tui/screens/footer.py).

Needs textual; skipped without it. The menu is driven only by what the terminal shows: clicks on its text, and keys."""
import contextlib
import re
import unittest
from unittest import mock

from rich.cells import cell_len

from tests.board_case import BoardCase
from tests.helpers import write
from tests.test_board_screens import (highlight, open_feature, open_task, region_text, screen_name, settle, table,
                                      workspaces)

try:
    from textual import events
    from textual.screen import ModalScreen
    from textual.widgets import Footer
except ImportError:
    ModalScreen = None
else:
    import agterm
    from screens import stats
    from screens.footer import MoreButton, MoreMenu
    from screens.workspace import WorkspaceScreen

SIZES = ((40, 20), (80, 24), (120, 40))
MORE = ". More"
PREVIOUS, NEXT, CANCEL = "PgUp Previous", "PgDn Next", "Cancel Esc"
TASKS = {"1": {"stage": "todo", "title": "first"}, "2": {"stage": "todo", "title": "second"}}
SPEC = {"alpha": {"feat": {"tasks": TASKS}, "other": {"tasks": TASKS}}}


async def press_on(pilot, *keys):
    await pilot.press(*keys)
    await settle(pilot)


async def open_workspace(pilot):
    await settle(pilot)
    await press_on(pilot, "enter")


async def open_inbox(pilot):
    await settle(pilot)
    await press_on(pilot, "i")


async def open_deps(pilot):
    await open_feature(pilot)
    await press_on(pilot, "D")


async def open_stats(pilot):
    await open_workspace(pilot)
    await press_on(pilot, "t")


SCREENS = (("WorkspacesScreen", settle), ("WorkspaceScreen", open_workspace), ("FeatureScreen", open_feature),
           ("TaskScreen", open_task), ("InboxScreen", open_inbox), ("DepsScreen", open_deps),
           ("StatsScreen", open_stats))


def footer_entries(app):
    """(key, label, action) of what the footer of the current screen shows and can run."""
    return [(app.get_key_display(binding), binding.description, binding.action)
            for _node, binding, enabled, _tooltip in app.screen.active_bindings.values() if binding.show and enabled]


def menu_lines(app):
    """(x, y, text) of every row of the current screen's own widgets: what a modal covers is left out."""
    for widget in app.screen.children:
        region = widget.region
        if region.area:
            for y, line in enumerate(region_text(app, region).split("\n"), region.y):
                yield region.x, y, line


def menu_text(app):
    return "\n".join(line for _x, _y, line in menu_lines(app))


def find(app, pattern):
    """The screen offset of the first match in the current screen's widgets, or None."""
    for x, y, line in menu_lines(app):
        match = re.search(pattern, line)
        if match:
            return x + cell_len(line[:match.start()]), y
    return None


def label_pattern(label):
    return re.escape(label) + r"(?! ?\w)"  # "Open" is not "Open link"


def lists(text, key, label):
    """Whether one row of text shows the key and its label."""
    return any(re.search(rf"(?<!\S){re.escape(key)}(?!\S)", line) and re.search(label_pattern(label), line)
               for line in text.split("\n"))


def last_row(app):
    region = app.screen.region
    return region_text(app, region).split("\n")[-1]


@unittest.skipIf(ModalScreen is None, "textual is not installed")
class FooterTest(BoardCase):
    @contextlib.contextmanager
    def board(self, spec=SPEC):
        with workspaces(spec) as root, mock.patch.object(stats, "read_stats", return_value=(None, "no stats")):
            yield root

    def app(self):
        import board
        return board.Board()

    async def click_text(self, pilot, pattern):
        offset = find(pilot.app, pattern)
        self.assertIsNotNone(offset, f"{pattern!r} is not shown in:\n{menu_text(pilot.app)}")
        self.assertTrue(await pilot.click(offset=offset))
        await settle(pilot)

    async def open_more(self, pilot):
        """Click ". More" on the footer row."""
        app = pilot.app
        row = last_row(app)
        self.assertIn(MORE, row)
        await pilot.click(offset=(cell_len(row[:row.index(MORE)]), app.screen.region.bottom - 1))
        await settle(pilot)
        self.assertIsInstance(app.screen, ModalScreen)

    async def page_until(self, pilot, label):
        """Click "PgDn Next" until the label is shown."""
        for _ in range(20):
            if find(pilot.app, label_pattern(label)):
                return
            await self.click_text(pilot, NEXT)
        self.fail(f"{label!r} is on no page:\n{menu_text(pilot.app)}")

    async def all_pages(self, pilot):
        pages = [menu_text(pilot.app)]
        for _ in range(20):
            await press_on(pilot, "pagedown")
            if menu_text(pilot.app) == pages[-1]:
                return "\n".join(pages)
            pages.append(menu_text(pilot.app))
        self.fail("PgDn never reaches a last page")

    async def test_page_key_in_footer(self):
        with self.board():
            async with self.app().run_test(size=(120, 40)) as pilot:
                await open_feature(pilot)
                await settle(pilot)
                self.assertEqual(screen_name(pilot.app), "FeatureScreen")
                self.assertIn(("v", "Task page"), [e[:2] for e in footer_entries(pilot.app)])
                await highlight(pilot, "t:1")
                await press_on(pilot, "enter")
                self.assertEqual(screen_name(pilot.app), "TaskScreen")
                self.assertIn(("v", "Task page"), [e[:2] for e in footer_entries(pilot.app)])

    async def test_footer_more_keys(self):
        seen = set()
        for size in SIZES:
            for name, opener in SCREENS:
                with self.subTest(screen=name, size=size), self.board():
                    async with self.app().run_test(size=size) as pilot:
                        await opener(pilot)
                        await settle(pilot)
                        app = pilot.app
                        self.assertEqual(screen_name(app), name)
                        footer = app.screen.query_one(Footer)
                        overflows = footer.virtual_size.width > app.screen.size.width
                        seen.add(overflows)
                        if not overflows:
                            self.assertNotIn(MORE, last_row(app))
                            continue
                        entries = footer_entries(app)
                        self.assertTrue(entries)
                        await self.open_more(pilot)
                        for shown in ("⏎ selected", CANCEL):
                            self.assertIn(shown, menu_text(app))
                        text = await self.all_pages(pilot)
                        for key, label, _action in entries:
                            self.assertTrue(lists(text, key, label), f"{key} {label} not listed in:\n{text}")
                        await press_on(pilot, "escape")
                        self.assertEqual(screen_name(app), name)
        self.assertEqual(seen, {True, False}, "both an overflowing and a fitting footer must be covered")

    async def test_footer_last_action_by_tap(self):
        with self.board():
            async with self.app().run_test(size=(40, 20)) as pilot:
                await open_workspace(pilot)
                app = pilot.app
                screen, focused, depth = app.screen, app.focused, len(app.screen_stack)
                _key, label, action = footer_entries(app)[-1]
                calls = []
                with mock.patch.object(WorkspaceScreen, f"action_{action}", autospec=True,
                                       side_effect=lambda s: calls.append((s, app.screen, app.focused))):
                    await self.open_more(pilot)
                    await self.page_until(pilot, label)
                    await self.click_text(pilot, label_pattern(label))
                    self.assertEqual(calls, [(screen, screen, focused)])
                    self.assertIs(app.screen, screen)
                    self.assertIs(app.focused, focused)

                    for close in ("escape", None):  # None: the clickable "Cancel Esc"
                        await press_on(pilot, "f2")
                        self.assertIsInstance(app.screen, ModalScreen)
                        if close:
                            await press_on(pilot, close)
                        else:
                            await self.click_text(pilot, CANCEL)
                        self.assertIs(app.screen, screen)
                        self.assertIs(app.focused, focused)
                        self.assertEqual(len(app.screen_stack), depth)
                    self.assertEqual(len(calls), 1, "closing the menu ran an action")

                # the first entry has the focus: Enter runs it, here the table's own "Open"
                self.assertEqual(footer_entries(app)[0][2], "select_cursor")
                await press_on(pilot, "f2")
                await press_on(pilot, "enter")
                self.assertEqual(screen_name(app), "FeatureScreen")
                self.assertEqual(len(app.screen_stack), depth + 1)

        with self.subTest("paging"), self.board():
            async with self.app().run_test(size=(40, 10)) as pilot:  # too short for one page
                await open_workspace(pilot)
                app = pilot.app
                _key, label, _action = footer_entries(app)[-1]
                await press_on(pilot, "f2")
                first = menu_text(app)
                self.assertIsNone(find(app, label_pattern(label)))
                await self.click_text(pilot, NEXT)
                second = menu_text(app)
                self.assertNotEqual(second, first)
                await self.click_text(pilot, PREVIOUS)
                self.assertEqual(menu_text(app), first)
                await press_on(pilot, "pagedown")
                self.assertEqual(menu_text(app), second)
                await press_on(pilot, "pageup")
                self.assertEqual(menu_text(app), first)
                await press_on(pilot, "pageup")  # no page before the first
                self.assertEqual(menu_text(app), first)
                self.assertIsInstance(app.screen, ModalScreen)
                await press_on(pilot, "escape")
                self.assertEqual(screen_name(app), "WorkspaceScreen")

                # an entry of the second page runs its own action, by tap and by Enter
                screen, entries = app.screen, footer_entries(app)
                for index in (-1, 10 - MoreMenu.CHROME):  # the last entry; the first of page 2
                    _key, label, action = entries[index]
                    with mock.patch.object(WorkspaceScreen, f"action_{action}", autospec=True) as run:
                        await press_on(pilot, "f2")
                        if index < 0:
                            await self.click_text(pilot, NEXT)
                            await self.click_text(pilot, label_pattern(label))
                        else:
                            await press_on(pilot, "pagedown", "enter")
                        run.assert_called_once_with(screen)
                    self.assertIs(app.screen, screen)

    async def test_footer_more_follows_resize(self):
        with self.board():
            async with self.app().run_test(size=(200, 40)) as pilot:
                await open_workspace(pilot)
                for size, shown in (((200, 40), False), ((40, 20), True), ((200, 40), False)):
                    await pilot.resize_terminal(*size)
                    await settle(pilot)
                    self.assertEqual(MORE in last_row(pilot.app), shown, f"at {size}")

    async def test_footer_menu_resize_keeps_focus(self):
        with self.board():
            async with self.app().run_test(size=(40, 20)) as pilot:
                await open_workspace(pilot)
                app = pilot.app
                await press_on(pilot, "f2")
                for tabs in (8, None):  # an entry far down the list, then "Cancel Esc"
                    if tabs:
                        await press_on(pilot, *["tab"] * tabs)
                    else:
                        app.screen.query_one("#cancel").focus()
                        await settle(pilot)
                    focused = app.focused
                    for size in ((40, 10), (40, 20)):
                        await pilot.resize_terminal(*size)
                        await settle(pilot)
                        self.assertIs(app.focused, focused, f"at {size}")
                        self.assertIn(str(focused.label), menu_text(app))

    async def test_footer_queued_presses(self):
        with self.board():
            async with self.app().run_test(size=(40, 20)) as pilot:
                await open_workspace(pilot)
                app = pilot.app
                screen, depth = app.screen, len(app.screen_stack)

                async def queued(key):
                    """Two presses that both arrive before the first is handled."""
                    for _ in range(2):
                        app.post_message(events.Key(key, None))
                    await settle(pilot)

                await press_on(pilot, "f2")
                await queued("escape")
                self.assertIs(app.screen, screen)
                self.assertEqual(len(app.screen_stack), depth)

                for key in ("enter", "p"):
                    with mock.patch.object(agterm, "overlay", return_value=True):
                        await press_on(pilot, "f2")
                        if key == "enter":
                            app.screen.query_one("#cancel").focus()
                            await settle(pilot)
                        await queued(key)
                    self.assertIs(app.screen, screen)
                    self.assertEqual(len(app.screen_stack), depth)

                await queued("f2")
                self.assertEqual(len(app.screen_stack), depth + 1, "F2 twice stacked two menus")
                await press_on(pilot, "escape")

                more = screen.query_one(MoreButton)  # a double tap
                more.on_click()
                more.on_click()
                await settle(pilot)
                self.assertEqual(len(app.screen_stack), depth + 1, "a double tap stacked two menus")

    async def test_footer_selection(self):
        with self.board() as root:
            for name in ("feat", "other"):
                write(root, f"alpha/features/{name}/1_plan.md", "# plan\n")
            async with self.app().run_test(size=(40, 20)) as pilot:
                await open_workspace(pilot)
                app = pilot.app
                await highlight(pilot, "f:other")
                self.assertEqual(table(app).cursor_row, 2)  # stage heading, feat, other
                with mock.patch.object(agterm, "overlay", return_value=True) as overlay:
                    await self.open_more(pilot)
                    await self.page_until(pilot, "Plan")
                    await self.click_text(pilot, label_pattern("Plan"))
                overlay.assert_called_once_with(root / "alpha/features/other/1_plan.md", "markdown")
                self.assertEqual(screen_name(app), "WorkspaceScreen")

                with mock.patch.object(agterm, "overlay", return_value=True) as overlay:  # the listed key
                    await self.open_more(pilot)
                    await press_on(pilot, "p")
                overlay.assert_called_once_with(root / "alpha/features/other/1_plan.md", "markdown")
                self.assertEqual(screen_name(app), "WorkspaceScreen")

                await self.open_more(pilot)
                await self.page_until(pilot, "Open feature")
                await self.click_text(pilot, label_pattern("Open feature"))
                self.assertEqual(screen_name(app), "FeatureScreen")
                self.assertEqual(app.screen.st["feature"], "other")


if __name__ == "__main__":
    unittest.main()
