"""The board's nudge of an idle session about its planning answer (ADR 0066; stub: not implemented)."""
from __future__ import annotations

import time
from typing import Callable


def decide(st: dict, need: dict, *, live: dict[str, dict], complete: bool, screen: Callable[..., str | None],
           now: float) -> tuple[bool, str]:
    """(type the line?, held reason)."""
    return False, ""


def prompt_empty(text: str) -> bool | None:
    """Whether the prompt box of the screen is empty; None when it cannot be recognised."""
    return None


def run(features: list[dict], live: dict[str, dict], complete: bool, *, now: Callable[[], float] = time.time) -> None:
    """Nudge where `decide` says so."""
    return None
