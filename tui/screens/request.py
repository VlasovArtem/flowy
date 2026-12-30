"""A requested task's dialog: start a plan-only session for it or withdraw it."""
from __future__ import annotations

from textual.screen import ModalScreen


def start_planning(st: dict, rid: str) -> tuple[bool, str]:
    """Start a plan-only session for open request rid: (done, message). Blocks: call from a thread worker."""
    return False, "not implemented"


def withdraw(st: dict, rid: str) -> tuple[bool, str]:
    """Close open request rid without a task: (done, message). Blocks: call from a thread worker."""
    return False, "not implemented"


class RequestDialog(ModalScreen):
    """The request, with Start planning and Withdraw."""

    def __init__(self, st: dict, request: dict) -> None:
        super().__init__()
        self.st, self.request = st, request
