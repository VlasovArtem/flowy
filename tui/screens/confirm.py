"""A yes / no dialog."""
from __future__ import annotations

from rich.cells import cell_len
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static


HINT = "⏎ focused button"


class ButtonRow(Horizontal):
    """A row of buttons that stacks them when their labels do not fit side by side."""

    DEFAULT_CSS = "ButtonRow.-stack { layout: vertical; }"

    def fit(self) -> None:
        """Call after a label changes; a resize calls it by itself."""
        # a button is its label plus padding, at least its min-width wide (narrow dialogs lower it)
        needed = sum(max(cell_len(b.label.plain) + 2, int(b.styles.min_width.value) if b.styles.min_width else 0)
                     for b in self.query(Button))
        self.set_class(needed > self.size.width > 0, "-stack")

    def on_resize(self) -> None:
        self.fit()


class ConfirmDialog(ModalScreen[bool]):
    """Dismisses with True when confirmed: by the button, or by its ctrl key."""

    DEFAULT_CSS = """
    ConfirmDialog { align: center middle; }
    ConfirmDialog > VerticalScroll { width: 90; max-width: 95%; height: auto; max-height: 90%; padding: 1 2;
        background: $surface; border: solid $primary; }
    ConfirmDialog Horizontal { height: auto; align-horizontal: right; }
    ConfirmDialog .hint { width: 100%; text-align: right; color: $text-muted; }
    """
    CONFIRM_KEYS = ("ctrl+s", "ctrl+f")  # check_action leaves only the dialog's own one active
    BINDINGS = [Binding("escape", "cancel", "Cancel"),
                *(Binding(key, f"confirm_key('{key}')", "Confirm") for key in CONFIRM_KEYS)]

    def __init__(self, title: str, lines: list[str], label: str, confirm_key: str = "ctrl+s") -> None:
        super().__init__()
        self.heading, self.lines, self.label = title, lines, label
        self.confirm_key = confirm_key

    def compose(self) -> ComposeResult:
        # every dynamic value goes in as rich Text: Textual would parse a str as its own markup
        with VerticalScroll():
            yield Static(Text(self.heading + "\n"))
            yield Static(Text("\n".join(self.lines) + "\n"))
            yield from self.compose_buttons()

    def compose_buttons(self) -> ComposeResult:
        yield Static(HINT, classes="hint")
        with ButtonRow():
            yield Button("Cancel Esc", id="cancel")
            yield Button(Text(f"{self.label} ⌃{self.confirm_key.removeprefix('ctrl+')}"), id="confirm", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        self.dismiss(event.button.id == "confirm")

    def check_action(self, action: str, parameters: tuple) -> bool:
        return action != "confirm_key" or parameters == (self.confirm_key,)

    def action_confirm_key(self, key: str) -> None:
        self.action_confirm()

    def action_confirm(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)
