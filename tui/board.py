"""flowy board: a board of the features of every flowy workspace; it writes state only through flowy-state.

Reads features/*/state.json (written by the agents through ~/git/flowy/bin/flowy-state),
the cost snapshots, and the live agterm tree, again every 5 s. The Workspaces screen counts
features per workspace; Enter opens a Workspace screen with its features in one list, newest
first, where f (or j) jumps to a feature's orchestrator session. File
views open as agterm overlays on this session. Every 10 s a background worker syncs each
active feature's stages with its repo's pull requests. Every `cleanup.interval_minutes` another
worker runs `flowy-state cleanup --auto` for the features with something left to clean.
"""
from __future__ import annotations

import os
import pathlib
import sys
import threading
import time

from textual import work
from textual.app import App
from textual.binding import Binding

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "bin"))

import agterm  # noqa: E402
import board_model  # noqa: E402
import board_sync  # noqa: E402
import nudge  # noqa: E402
from screens import WorkspacesScreen  # noqa: E402
from theme import FLOWY_THEME, NARROW_COLS, SHARED_CSS  # noqa: E402


class Board(App):
    TITLE = "flowy board"
    CSS = SHARED_CSS
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [
        Binding("g", "refresh", "Refresh"),
        Binding("q", "quit", "Quit"),
    ]
    REFRESH_EVERY = 5
    SYNC_EVERY = 10
    CLEANUP_EVERY = 60

    def __init__(self) -> None:
        super().__init__()
        self.workspaces: list[dict] = []
        self.features: list[dict] = []
        self.live: dict[str, dict] = {}
        self.live_complete = False
        self.only_needs = False
        self.show_released = False
        self._loading = False
        self.ticker = board_sync.Ticker()
        self.cleaner = board_sync.Cleaner()
        self.syncing = False
        self.last_sync: float | None = None  # time.monotonic() of the last finished tick
        self.last_change = ""
        self.feature_changes: dict[pathlib.Path, tuple[str, str]] = {}  # feature dir -> (time, last sync change)
        self.drafts: set[tuple[str, int]] = set()  # (repo, PR number) of the open draft PRs
        self.failures: list[str] = []
        self.warnings: list[str] = []
        self.cleanup_failures: list[str] = []
        self.cleanup_warnings: list[str] = []
        # inside agterm the Inbox shows as this session's status, else new items ring the bell
        self.in_agterm = (bool(agterm.ME) and os.environ.get("AGTERM_ENABLED") == "1"
                          and os.environ.get("FLOWY_RUNTIME") != "harness")
        self._status: str | None = None  # the last status agterm accepted
        self._status_closed = False  # not `_closing`: Textual's MessagePump owns that name
        self._status_lock = threading.Lock()
        self._inbox_keys: set[tuple[str, str]] | None = None

    def on_mount(self) -> None:
        self.register_theme(FLOWY_THEME)
        self.theme = FLOWY_THEME.name
        self.fit_layout(self.size.width)
        self.push_screen(WorkspacesScreen())
        self.action_refresh()
        if self.REFRESH_EVERY:
            self.set_interval(self.REFRESH_EVERY, self.action_refresh)
        if self.SYNC_EVERY:
            self.set_interval(self.SYNC_EVERY, self.start_sync)
        if self.CLEANUP_EVERY:
            self.set_interval(self.CLEANUP_EVERY, self.start_cleanup)

    def fit_layout(self, width: int) -> None:
        """Stack the panes below NARROW_COLS columns (the `-narrow` class; the CSS is in theme.py)."""
        self.set_class(width < NARROW_COLS, "-narrow")

    def signal_status(self, waiting: bool, live: dict[str, dict] | None = None) -> None:
        """Show on the board's session whether the Inbox is waiting; call it off the UI thread."""
        with self._status_lock:
            if self._status_closed:
                return
            state = "blocked" if waiting else "idle"
            # agterm may have reset the status (a keypress does), so the snapshot wins over the last write
            info = (live or {}).get((agterm.ME or "").upper())
            current = self._status if info is None else info["status"] or "idle"  # omitted when idle
            if state == current or agterm.set_status(state):
                self._status = state

    def on_unmount(self) -> None:
        self.cleaner.stop.set()  # no new feature is cleaned after quitting
        if not self.in_agterm:
            return
        with self._status_lock:
            self._status_closed = True
            if self._status == "blocked":
                agterm.set_status("idle")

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
        live, complete = agterm.live_snapshot()
        if self.in_agterm:
            waiting = bool(board_model.inbox_items([st for ws in workspaces for st in ws["features"]]))
            self.signal_status(waiting, live)
            try:
                nudge.run([st for ws in workspaces for st in ws["features"]], live, complete)
            except Exception:  # a failed nudge never keeps the board from refreshing
                pass
        self.call_from_thread(self.apply, workspaces, live, complete)

    def apply(self, workspaces: list[dict], live: dict[str, dict], complete: bool) -> None:
        self.workspaces = workspaces
        self.features = [st for ws in workspaces for st in ws["features"]]
        self.live, self.live_complete = live, complete
        self._loading = False
        keys = {(str(i["st"]["_dir"]), i["need"].get("id") if i["need"] else f"task:{i['task']}")
                for i in board_model.inbox_items(self.features)}
        if not self.in_agterm and self._inbox_keys is not None and keys - self._inbox_keys:
            self.bell()
        self._inbox_keys = keys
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
        for fdir, text in result.by_feature.items():
            self.note_change(fdir, text)
        # a repo whose list failed keeps what it had
        self.drafts = {d for d in self.drafts if d[0] not in result.listed} | result.drafts
        self.failures, self.warnings = result.failures, result.warnings
        if result.code_toast:
            self.notify(board_sync.CODE_WARNING, severity="warning", markup=False)
        self.refresh_screens()
        self.action_refresh()

    @work(thread=True)
    def start_cleanup(self) -> None:
        result = self.cleaner.try_pass(self.features)
        if result is not None and result != "skipped":
            self.call_from_thread(self.on_cleanup_result, result)

    def on_cleanup_result(self, result: board_sync.CleanupResult) -> None:
        self.cleanup_failures, self.cleanup_warnings = result.failures, result.warnings
        self.refresh_screens()

    def note_change(self, fdir: pathlib.Path, text: str) -> None:
        self.feature_changes[fdir] = time.strftime("%H:%M:%S"), text

    def sync_status(self) -> str:
        """The header's auto-sync lines: plain text, never parsed as markup."""
        age = "not synced yet" if self.last_sync is None else f"synced {int(time.monotonic() - self.last_sync)}s ago"
        lines = [f"⟳ auto-sync 10s · {age}" + (" · syncing…" if self.syncing else "")]
        if self.last_change:
            lines.append(f"last change: {self.last_change}")
        if self.failures:
            lines.append(f"sync failed: {'; '.join(self.failures)}")
        if self.cleanup_failures:
            lines.append(f"cleanup failed: {'; '.join(self.cleanup_failures)}")
        if self.cleanup_warnings:
            lines.append(f"cleanup warning: {'; '.join(self.cleanup_warnings)}")
        if self.warnings:
            lines.append("; ".join(self.warnings))
        return "\n".join(lines)

    def refresh_screens(self) -> None:
        """Rebuild the active screen; the others rebuild when they resume."""
        # a pushed screen has no widgets until it mounts; it renders on its first resume.
        # A worker can land during shutdown, when the screen's widgets are already being removed.
        refresh = getattr(self.screen, "refresh_data", None)
        if refresh and self.is_running and self.screen.is_mounted:
            refresh()


if __name__ == "__main__":
    Board().run()
