"""BoardCase: what the faster board tests rely on (AC-10)."""
import asyncio
import subprocess
import sys
import unittest
from unittest import mock

from tests.board_case import BoardCase
from tests.helpers import ROOT
from tests.test_board_screens import workspaces

sys.path.insert(0, str(ROOT / "tui"))
try:
    import textual  # noqa: F401
except ImportError:
    board = agterm = None
else:
    import agterm
    import board


@unittest.skipIf(board is None, "textual is not installed")
class BoardCaseTest(BoardCase):
    @classmethod
    def tearDownClass(cls):
        # every test's cleanups have run: the class defaults are back
        assert (board.Board.REFRESH_EVERY, board.Board.SYNC_EVERY) == (5, 10)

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
