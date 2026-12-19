"""The Actions menu of the feature actions, for the layouts without chips."""
from __future__ import annotations

from rich.text import Text
from textual import events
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
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, items: list[tuple[str, str, str]]) -> None:
        super().__init__()
        self.items = items  # (key, label, action)

    def compose(self) -> ComposeResult:
        options = [Option(Text.assemble((key, "bold"), f"  {label}"), id=action) for key, label, action in self.items]
        with Vertical(classes="dialog"):
            yield OptionList(*options, Option(Text.assemble(("Esc", "bold"), "  Cancel"), id=CANCEL))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        self.choose(None if event.option.id == CANCEL else event.option.id)

    def on_key(self, event: events.Key) -> None:
        """The key listed beside an action runs it: the modal cuts off the Feature screen's bindings."""
        action = next((action for key, _label, action in self.items if key == event.character), None)
        if action:
            event.stop()
            self.choose(action)

    def action_cancel(self) -> None:
        self.choose(None)

    def choose(self, action: str | None) -> None:
        # a second queued selection or Esc must not pop whatever is below the dismissed menu
        if self.app.screen is self:
            self.dismiss(action)
