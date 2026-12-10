"""A yes / no dialog."""
from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static


class ConfirmDialog(ModalScreen[bool]):
    """Dismisses with True when confirmed."""

    DEFAULT_CSS = """
    ConfirmDialog { align: center middle; }
    ConfirmDialog > VerticalScroll { width: 90; max-width: 95%; height: auto; max-height: 90%; padding: 1 2;
        background: $surface; border: solid $primary; }
    ConfirmDialog Horizontal { height: auto; align-horizontal: right; }
    """
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str, lines: list[str], label: str) -> None:
        super().__init__()
        self.heading, self.lines, self.label = title, lines, label

    def compose(self) -> ComposeResult:
        # every dynamic value goes in as rich Text: Textual would parse a str as its own markup
        with VerticalScroll():
            yield Static(Text(self.heading + "\n"))
            yield Static(Text("\n".join(self.lines) + "\n"))
            with Horizontal():
                yield Button("Cancel", id="cancel")
                yield Button(Text(self.label), id="confirm", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "confirm")

    def action_cancel(self) -> None:
        self.dismiss(False)
