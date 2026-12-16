"""Starting a task's coordinator headless (detached) from the board outside agterm. No Textual here."""
from __future__ import annotations

import os  # noqa: F401
import pathlib
import signal  # noqa: F401
import subprocess  # noqa: F401

import agterm  # noqa: F401


def headless_alive(task_dir: pathlib.Path) -> int | None:
    """The coordinator's pid when it is alive, else None."""
    return None


def headless_status(task_dir: pathlib.Path) -> str | None:
    """The one-line status of a headless coordinator, or None when none was started."""
    return None


def start_headless(st: dict, n: int, rid: str) -> tuple[bool, str]:
    """Create the worktree, fill the brief, launch the coordinator, close the request: (ok, error)."""
    return False, "not implemented"
