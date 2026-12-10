"""The board's agtermctl and subprocess calls."""
from __future__ import annotations

import pathlib
import subprocess

ROOT = pathlib.Path(__file__).resolve().parent.parent
ALLOWED_STATE_CMDS: set[str] = set()


def agterm(*args: str) -> dict | None:
    raise NotImplementedError


def live_snapshot() -> tuple[dict[str, dict], bool]:
    raise NotImplementedError


def is_live(info: dict | None) -> bool:
    raise NotImplementedError


def overlay(path: pathlib.Path, kind: str, size: int = 95) -> bool:
    raise NotImplementedError


def jump(sid: str | None, live: dict[str, dict]) -> bool:
    raise NotImplementedError


def run_flowy_state(fdir: pathlib.Path, cmd: str, *args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    raise NotImplementedError


def has_agterm(ws: str) -> bool:
    raise NotImplementedError
