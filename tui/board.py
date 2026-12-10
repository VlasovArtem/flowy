"""flowy board: a board of the features of every flowy workspace; it writes state only through flowy-state.

Reads features/*/state.json (written by the agents through ~/git/flowy/bin/flowy-state),
the cost snapshots, and the live agterm tree, again every 5 s. The Workspaces screen counts
features per workspace; Enter opens a Workspace screen with its features grouped Blocked /
Processing / Open / Ready, where f (or j) jumps to a feature's orchestrator session. File
views open as agterm overlays on this session. Every 10 s a background worker syncs each
active feature's stages with its repo's pull requests.
"""
from __future__ import annotations

import pathlib
import sys
import time
from datetime import datetime

from textual import work
from textual.app import App
from textual.binding import Binding

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import agterm  # noqa: E402
import board_model  # noqa: E402
import board_sync  # noqa: E402
from screens import WorkspacesScreen  # noqa: E402


class Board(App):
    TITLE = "flowy board"
    CSS = """
    #header { height: auto; max-height: 10; padding: 0 1; text-style: bold; }
    DataTable { width: 1fr; height: 1fr; }
    #panel { width: 40; padding: 0 1; border-left: solid $panel; }
    #detail { height: auto; max-height: 8; padding: 0 1; color: $text-muted; border-top: solid $panel; }
    """
    BINDINGS = [
        Binding("g", "refresh", "Refresh"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.workspaces: list[dict] = []
        self.features: list[dict] = []
        self.live: dict[str, dict] = {}
        self.live_complete = False
        self.synced = "-"
        self.only_needs = False
        self.show_released = False
        self._loading = False
        self.ticker = board_sync.Ticker()
        self.syncing = False
        self.last_sync: float | None = None  # time.monotonic() of the last finished tick
        self.last_change = ""
        self.feature_changes: dict[pathlib.Path, str] = {}  # feature dir -> its last auto-sync change
        self.failures: list[str] = []
        self.warnings: list[str] = []

    def on_mount(self) -> None:
        self.push_screen(WorkspacesScreen())
        self.action_refresh()
        self.set_interval(5, self.action_refresh)
        self.set_interval(10, self.start_sync)

    def action_refresh(self) -> None:
        if not self._loading:  # a slow load is not piled up on
            self._loading = True
            self.load()

    @work(thread=True)
    def load(self) -> None:
        workspaces = board_model.load_workspaces()
        for ws in workspaces:
            features = ws["features"]
            ws["stale_after"] = features[0]["_stale_after"] if features else board_model.stale_after(ws["dir"])
            agterm.has_agterm(ws["name"])  # cached here, so jumping runs no subprocess on the UI thread
        self.call_from_thread(self.apply, workspaces, *agterm.live_snapshot())

    def apply(self, workspaces: list[dict], live: dict[str, dict], complete: bool) -> None:
        self.workspaces = workspaces
        self.features = [st for ws in workspaces for st in ws["features"]]
        self.live, self.live_complete = live, complete
        self.synced = datetime.now().strftime("%H:%M:%S")
        self._loading = False
        self.refresh_screens()

    @work(thread=True)
    def start_sync(self) -> None:
        result = self.ticker.try_tick(self.features,
                                      on_start=lambda: self.call_from_thread(self.on_sync_start))
        if result != "skipped":
            self.call_from_thread(self.on_sync_result, result)

    def on_sync_start(self) -> None:
        self.syncing = True
        self.refresh_screens()

    def on_sync_result(self, result: board_sync.TickResult) -> None:
        self.syncing = False
        self.last_sync = time.monotonic()
        if result.changes:
            self.last_change = result.changes[-1]
        self.feature_changes.update(result.by_feature)
        self.failures, self.warnings = result.failures, result.warnings
        self.refresh_screens()
        self.action_refresh()

    def sync_status(self) -> str:
        """The header's auto-sync lines: plain text, never parsed as markup."""
        age = "not synced yet" if self.last_sync is None else f"synced {int(time.monotonic() - self.last_sync)}s ago"
        lines = [f"⟳ auto-sync 10s · {age}" + (" · syncing…" if self.syncing else "")]
        if self.last_change:
            lines.append(f"last change: {self.last_change}")
        if self.failures:
            lines.append(f"sync failed: {'; '.join(self.failures)}")
        if self.warnings:
            lines.append("; ".join(self.warnings))
        return "\n".join(lines)

    def refresh_screens(self) -> None:
        """Rebuild the active screen; the others rebuild when they resume."""
        # a pushed screen has no widgets until it mounts; it renders on its first resume
        refresh = getattr(self.screen, "refresh_data", None)
        if refresh and self.screen.is_mounted:
            refresh()


if __name__ == "__main__":
    Board().run()
