"""BoardCase: what the faster board tests rely on (AC-10)."""
import asyncio
import gc
import subprocess
import sys
import threading
import time
import unittest
from unittest import mock

from tests.board_case import BoardCase, install_patches
from tests.helpers import ROOT
from tests.test_board_screens import workspaces

sys.path.insert(0, str(ROOT / "tui"))
try:
    import textual  # noqa: F401
except ImportError:
    board = agterm = None
else:
    import textual.app
    import textual.pilot
    from textual.css.stylesheet import Stylesheet
    from textual.widgets import Button
    from textual.message import Message
    from textual.widget import Widget

    import agterm
    import board
    from tests import textual_idle

    ORIGINAL_WAITS = (textual.pilot.wait_for_idle, textual.app.wait_for_idle)

    class Ping(Message):
        def __init__(self, left: int) -> None:
            super().__init__()
            self.left = left

    class Relay(Widget):
        """Handles a chain of messages, each posting the next; the last one schedules `call_after_refresh`."""

        def __init__(self) -> None:
            super().__init__()
            self.handled = []
            self.refreshed = False

        async def on_ping(self, event: Ping) -> None:
            await asyncio.sleep(0.005)  # longer than one pass over the queues
            self.handled.append(event.left)
            if event.left:
                self.post_message(Ping(event.left - 1))
            else:
                self.call_after_refresh(setattr, self, "refreshed", True)

    class RelayApp(textual.app.App):
        HORIZONTAL_BREAKPOINTS = [(0, "-narrow"), (80, "-wide")]

        def compose(self):
            yield Relay()

    class BusyApp(textual.app.App):
        """Never idle: every callback schedules the next one."""

        busy = True
        ticks = 0

        async def tick(self) -> None:
            await asyncio.sleep(0)  # a callback that never yields would starve the event loop, not just keep the app busy
            self.ticks += 1
            if self.busy:
                self.call_later(self.tick)


@unittest.skipIf(board is None, "textual is not installed")
class BoardCaseTest(BoardCase):
    @classmethod
    def setUpClass(cls):
        cls.gc_threshold = gc.get_threshold()
        cls.parse_rules = Stylesheet._parse_rules
        cls.start_active_affect = Button._start_active_affect

    @classmethod
    def tearDownClass(cls):
        # every test's cleanups have run: the class defaults are back
        assert gc.get_threshold() == cls.gc_threshold and gc.get_freeze_count() == 0
        assert Stylesheet._parse_rules is cls.parse_rules
        assert Button._start_active_affect is cls.start_active_affect
        assert (board.Board.REFRESH_EVERY, board.Board.SYNC_EVERY) == (5, 10)
        assert (textual.pilot.wait_for_idle, textual.app.wait_for_idle) == ORIGINAL_WAITS

    async def test_css_cache_keys_theme_variables(self):
        css = "Foo { color: $c; }"
        sheet = Stylesheet()
        sheet.set_variables({"c": "red"})
        red = sheet._parse_rules(css, ("a", ""))
        sheet.set_variables({"c": "blue"})
        blue = sheet._parse_rules(css, ("a", ""))
        self.assertEqual(red[0].styles.color.rgb, (255, 0, 0))
        self.assertEqual(blue[0].styles.color.rgb, (0, 0, 255))
        sheet.set_variables({"c": "red"})
        again = sheet._parse_rules(css, ("a", ""))
        self.assertEqual(again[0].styles.color.rgb, (255, 0, 0))
        self.assertEqual(len(again), len(red))
        self.assertIsNot(again, red)  # a new list each call: entries are never shared mutably

    async def test_pressed_button_has_no_active_class(self):
        class ButtonApp(textual.app.App):
            def compose(self):
                yield Button("go", id="go")

        async with ButtonApp().run_test() as pilot:
            button = pilot.app.query_one("#go", Button)
            await pilot.click("#go")
            await pilot.pause()
            self.assertFalse(button.has_class("-active"))

    async def test_patches_raise_on_missing_private_name(self):
        class NoParse:
            pass

        class NoEffect:
            pass

        class Parse:
            def _parse_rules(self):
                pass

        class Effect:
            def _start_active_affect(self):
                pass

        with self.assertRaises(AttributeError):
            install_patches(NoParse, Effect)
        with self.assertRaises(AttributeError):
            install_patches(Parse, NoEffect)

    async def test_gc_restored_after_test(self):
        before = gc.get_threshold()

        class Failing(BoardCase):
            async def asyncSetUp(self):
                await super().asyncSetUp()
                raise RuntimeError("set-up fails part-way")

            async def test_never_runs(self):
                raise AssertionError("ran")

        result = unittest.TestResult()
        thread = threading.Thread(target=Failing("test_never_runs").run, args=(result,))  # its own event loop
        thread.start()
        thread.join()
        self.assertEqual(len(result.errors), 1)
        self.assertIn("set-up fails part-way", result.errors[0][1])
        self.assertEqual(gc.get_threshold(), before)
        self.assertEqual(gc.get_freeze_count(), 0)

    async def test_loop_debug_off(self):
        self.assertFalse(asyncio.get_running_loop().get_debug())

    async def test_agterm_startup_mocked(self):
        with mock.patch.object(subprocess, "run", side_effect=AssertionError("subprocess ran")):
            self.assertFalse(agterm.has_agterm("any"))
            self.assertEqual(agterm.live_snapshot(), ({}, True))
        self.assertIsInstance(agterm.has_agterm, mock.Mock)
        self.assertIsInstance(agterm.live_snapshot, mock.Mock)

    async def test_real_live_snapshot_opt_out(self):
        self.assertIsInstance(agterm.live_snapshot, mock.Mock)
        self.real_live_snapshot()
        self.real_live_snapshot()  # idempotent
        self.assertNotIsInstance(agterm.live_snapshot, mock.Mock)
        with mock.patch.object(agterm, "agterm", return_value=None):
            self.assertEqual(agterm.live_snapshot(), ({}, False))
        self.assertIsInstance(agterm.has_agterm, mock.Mock)  # only live_snapshot is real

    async def test_board_timers_off(self):
        self.assertEqual((board.Board.REFRESH_EVERY, board.Board.SYNC_EVERY), (0, 0))
        with workspaces({}), mock.patch.object(board.Board, "set_interval") as set_interval:
            async with board.Board().run_test():
                pass
        set_interval.assert_not_called()

    async def test_idle_wait_is_patched(self):
        self.assertIs(textual.pilot.wait_for_idle, textual_idle.wait_for_idle)
        self.assertIs(textual.app.wait_for_idle, textual_idle.wait_for_idle)

    async def test_wait_processes_posted_work(self):
        for name, wait in (("helper", lambda pilot: textual_idle.wait_for_idle(0)),
                           ("pause", lambda pilot: pilot.pause())):
            with self.subTest(name):
                async with RelayApp().run_test() as pilot:
                    relay = pilot.app.query_one(Relay)
                    relay.post_message(Ping(5))
                    await wait(pilot)
                    self.assertEqual(relay.handled, [5, 4, 3, 2, 1, 0])
                    self.assertTrue(relay.refreshed)

    async def test_wait_applies_terminal_resize(self):
        async with RelayApp().run_test() as pilot:
            for width, breakpoint in ((60, "-narrow"), (80, "-wide"), (60, "-narrow"), (80, "-wide")):
                await pilot.resize_terminal(width, 24)  # no other pause: Textual applies a resize from a timer
                self.assertTrue(pilot.app.screen.has_class(breakpoint), breakpoint)

    async def test_wait_is_bounded(self):
        async with BusyApp().run_test() as pilot:
            app = pilot.app
            app.call_later(app.tick)
            try:
                start = time.monotonic()
                await asyncio.wait_for(textual_idle.wait_for_idle(), 5)
                elapsed = time.monotonic() - start
            finally:
                app.busy = False
            self.assertGreaterEqual(elapsed, 0.9)  # it did wait: the app was never idle
            self.assertGreater(app.ticks, 1)
