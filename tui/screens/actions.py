"""The Actions menu of the feature actions, for the layouts without chips."""
from __future__ import annotations

from textual.screen import ModalScreen


class ActionsDialog(ModalScreen[str | None]):
    """Returns the action to run, or None when cancelled."""
