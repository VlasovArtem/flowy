"""Status of a planning answer on the board: recorded, picked up, or nobody waits (pure, no Textual)."""
from __future__ import annotations

import pathlib


def waiting(fdir: pathlib.Path, need: dict, st: dict) -> bool:
    """Whether a live waiter covers the need's answer. Not implemented yet."""
    return False


def status(st: dict, need: dict, *, live: dict[str, dict] | None, complete: bool, agterm: bool,
           fdir: pathlib.Path) -> str | None:
    """`recorded`, `picked up` or `recorded, nobody is waiting: <next>` for an answered planning need, else None.
    Not implemented yet."""
    return None


def message(feature: str, nid: str, status: str | None, revived: tuple[bool, str] = (False, ""),
            waited_before: bool = False) -> str:
    """The board message after a planning answer was recorded. Not implemented yet."""
    return ""
