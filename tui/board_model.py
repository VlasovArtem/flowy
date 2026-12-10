"""Pure board model for tui/board.py: loading, grouping, counting and cell markup. No Textual, no rich."""
from __future__ import annotations

import pathlib
from datetime import datetime, timedelta

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORKSPACES = ROOT / "workspaces"
FEATURE_STAGES: list[str] = []
TASK_STAGES: list[str] = []
LABEL: dict[str, str] = {}
DEFAULT_STALE_AFTER = timedelta(minutes=30)


def esc(s) -> str:
    raise NotImplementedError


def _yq(path: pathlib.Path, expr: str) -> str:
    """Stripped `yq -r <expr> <path>` output; '' on any error."""
    raise NotImplementedError


def parse_duration(text) -> timedelta | None:
    raise NotImplementedError


def stale_after(ws_dir: pathlib.Path) -> timedelta:
    raise NotImplementedError


def feature_cost(d: pathlib.Path) -> float:
    raise NotImplementedError


def load_workspaces() -> list[dict]:
    raise NotImplementedError


def load_features(ws_dir: pathlib.Path | None = None) -> list[dict]:
    raise NotImplementedError


def feature_group(st: dict) -> str:
    raise NotImplementedError


def workspace_counts(features: list[dict]) -> dict:
    raise NotImplementedError


def task_is_stale(task: dict, live: dict[str, dict], complete: bool, threshold: timedelta,
                  now: datetime | None = None) -> bool:
    raise NotImplementedError


def stage_cell(task: dict, live: dict[str, dict], complete: bool, threshold: timedelta,
               now: datetime | None = None) -> str:
    raise NotImplementedError


def task_order(k: str) -> tuple:
    raise NotImplementedError


def needs_for(st: dict, task: str | None) -> list[dict]:
    raise NotImplementedError
