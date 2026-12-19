"""The Actions menu of the feature actions, for the layouts without chips."""
from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical
from textual.screen import ModalScreen
from textual.widgets import OptionList
from textual.widgets.option_list import Option

CANCEL = "cancel"


class ActionsDialog(ModalScreen[str | None]):
    """Returns the action to run, or None when cancelled."""

    DEFAULT_CSS = """
    ActionsDialog { align: center middle; }
    ActionsDialog OptionList { height: auto; max-height: 1fr; }
    """
    BINDINGS = [Binding("escape", "dismiss(None)", "Cancel")]

    def __init__(self, items: list[tuple[str, str, str]]) -> None:
        super().__init__()
        self.items = items  # (key, label, action)

    def compose(self) -> ComposeResult:
        options = [Option(Text.assemble((key, "bold"), f"  {label}"), id=action) for key, label, action in self.items]
        with Vertical(classes="dialog"):
            yield OptionList(*options, Option(Text.assemble(("Esc", "bold"), "  Cancel"), id=CANCEL))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.dismiss(None if event.option.id == CANCEL else event.option.id)
