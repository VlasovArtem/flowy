"""flowy board: a read-only board of the features of every flowy workspace.

Reads features/*/state.json (written by the agents through ~/git/flowy/bin/flowy-state),
the cost snapshots, and the live agterm tree, again every 5 s. The Workspaces screen counts
features per workspace; Enter opens a Workspace screen with its features grouped Blocked /
Processing / Open / Ready, where f (or j) jumps to a feature's orchestrator session. File
views open as agterm overlays on this session.
"""
from __future__ import annotations

import pathlib
import sys
from datetime import datetime

from textual import work
from textual.app import App
from textual.binding import Binding

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import agterm  # noqa: E402
import board_model  # noqa: E402
from screens import WorkspacesScreen  # noqa: E402


class Board(App):
    TITLE = "flowy board"
    CSS = """
    #header { height: 1; padding: 0 1; text-style: bold; }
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

    def on_mount(self) -> None:
        self.push_screen(WorkspacesScreen())
        self.action_refresh()
        self.set_interval(5, self.action_refresh)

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
        self.call_from_thread(self.apply, workspaces, *agterm.live_snapshot())

    def apply(self, workspaces: list[dict], live: dict[str, dict], complete: bool) -> None:
        self.workspaces = workspaces
        self.features = [st for ws in workspaces for st in ws["features"]]
        self.live, self.live_complete = live, complete
        self.synced = datetime.now().strftime("%H:%M:%S")
        self._loading = False
        self.refresh_screens()

    def refresh_screens(self) -> None:
        """Rebuild the active screen; the others rebuild when they resume."""
        # a pushed screen has no widgets until it mounts; it renders on its first resume
        refresh = getattr(self.screen, "refresh_data", None)
        if refresh and self.screen.is_mounted:
            refresh()


if __name__ == "__main__":
    Board().run()
