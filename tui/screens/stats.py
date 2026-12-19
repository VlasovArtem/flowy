"""The Statistics screen of a workspace: counts, cost, disk and RAM, read by bin/flowy-stats."""
from __future__ import annotations

import pathlib

from .base import FlowyScreen


def read_stats(ws_dir: pathlib.Path, board_pid: int) -> tuple[dict | None, str]:
    """(statistics, "") of the workspace, or (None, why). Blocks: call from a worker."""
    return None, "not implemented"


class StatsScreen(FlowyScreen):
    def __init__(self, ws: str) -> None:
        super().__init__()
        self.ws = ws

    def refresh_data(self) -> None:
        pass
