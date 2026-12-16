"""Shared base class for the Textual board tests: a faster, hermetic event loop and startup."""
import sys
import unittest

from tests.helpers import ROOT

sys.path.insert(0, str(ROOT / "tui"))
try:
    import agterm  # noqa: E402
    import board  # noqa: E402
except ImportError:
    agterm = board = None


class BoardCase(unittest.IsolatedAsyncioTestCase):
    def real_live_snapshot(self) -> None:
        pass
