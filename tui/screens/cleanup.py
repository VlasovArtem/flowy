"""The cleanup dialog of a feature: what `flowy-state cleanup --dry-run` lists, then that very run."""
from __future__ import annotations

from textual.screen import ModalScreen


class CleanupDialog(ModalScreen[bool]):
    """Dismisses with True after a cleanup ran, False when cancelled."""

    def __init__(self, st: dict) -> None:
        super().__init__()
        self.st = st
