"""The Dependencies screen: the open tasks in waves, and the blocked ones. Read-only."""
from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.widgets import Footer

from .base import FeatureScreenBase, HeaderBar


class DepsScreen(FeatureScreenBase):
    BINDINGS = [Binding("escape", "app.pop_screen", "Back")]

    def compose(self) -> ComposeResult:
        yield HeaderBar()
        yield VerticalScroll()
        yield Footer()

    def refresh_data(self) -> None:
        self.reload()
