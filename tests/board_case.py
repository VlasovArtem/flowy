"""Shared base class for the Textual board tests: a faster, hermetic event loop and startup."""
import asyncio
import sys
import unittest
from unittest import mock

from tests.helpers import ROOT

sys.path.insert(0, str(ROOT / "tui"))
try:
    import agterm  # noqa: E402
    import board  # noqa: E402
    import headless  # noqa: E402
    from screens.feature import FeatureScreen  # noqa: E402
except ImportError:
    agterm = board = headless = FeatureScreen = None


class BoardCase(unittest.IsolatedAsyncioTestCase):
    """No asyncio debug mode, no startup subprocesses, no refresh/sync timers.

    Tests that need the real `agterm.live_snapshot` call `real_live_snapshot()`; the start gate passes
    unless a test calls `real_start_gate()`. The feature page runs no cleanup status refresh unless a test calls
    `real_cleanup_status()`.
    """

    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        if board is None:
            return
        self._live_snapshot = mock.patch.object(agterm, "live_snapshot", return_value=({}, True))
        self._start_gate = mock.patch.object(headless, "start_gate", return_value="")
        self._cleanup_status = mock.patch.object(FeatureScreen, "refresh_cleanup_status")
        patchers = [self._cleanup_status, self._start_gate, mock.patch.object(agterm, "has_agterm", return_value=False), self._live_snapshot,
                    mock.patch.object(board.Board, "REFRESH_EVERY", 0), mock.patch.object(board.Board, "SYNC_EVERY", 0),
                    mock.patch.object(board.Board, "CLEANUP_EVERY", 0)]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def real_live_snapshot(self) -> None:
        """Use the real `agterm.live_snapshot` (for tests that fake `agterm.agterm`)."""
        self._live_snapshot.stop()  # safe to repeat

    def real_start_gate(self) -> None:
        """Use the real `headless.start_gate` (runs `flowy-task-step start-gate`)."""
        self._start_gate.stop()  # safe to repeat

    def real_cleanup_status(self) -> None:
        """Use the real `FeatureScreen.refresh_cleanup_status` (for tests that fake `agterm.run_flowy_state`)."""
        self._cleanup_status.stop()  # safe to repeat
