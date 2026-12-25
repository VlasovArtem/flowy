#!/usr/bin/env python3
"""Global and workspace settings: key table, merge, validated atomic writes, `flowy config` CLI (stub)."""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)

FLOWY_HOME = Path(_BIN_DIR).parent
WSROOT = FLOWY_HOME / "workspaces"


class ConfigError(Exception):
    """A settings file or value is unusable."""


@dataclass(frozen=True)
class Key:
    type: str
    allowed: object
    default: object


KEYS: dict[str, Key] = {
    "cleanup.delete_worktree": Key("bool", (True, False), False),
    "cleanup.delete_local_branch": Key("bool", (True, False), False),
    "cleanup.delete_remote_branch": Key("bool", (True, False), False),
    "cleanup.auto": Key("bool", (True, False), False),
    "cleanup.interval_minutes": Key("int", ">= 1", 10),
    "engine": Key("enum", ("model", "tick"), "model"),
    "planning.max_parallel_tasks": Key("int", ">= 1", 2),
    "runtime": Key("enum", ("auto", "agterm", "harness"), "auto"),
    "board.stale_after": Key("duration", r"^[0-9]+[smhd]$", "30m"),
    "tick.max_fixes": Key("int", "1..10", 3),
    "tick.companion_layout": Key("enum", ("standard", "tui"), "standard"),
}


def global_path(home: Path | None = None) -> Path:
    base = Path(os.environ.get("XDG_CONFIG_HOME") or (home or Path.home()) / ".config")
    return base / "flowy" / "config.yaml"


def workspace_path(name: str) -> Path:
    return WSROOT / name / "flowy.yaml"


def effective(ws_dir: Path | None, *, keys=None, ws_config: dict | None = None) -> dict[str, tuple[object, str]]:
    return {}


def get(key, ws_dir, *, ws_config=None) -> object:
    return None


def file_hash(path) -> str:
    return ""


def set_value(path, key, raw, *, expect_hash=None, lock_timeout=5.0) -> str:
    raise ConfigError("not implemented")


def unset_value(path, key, *, expect_hash=None, lock_timeout=5.0) -> str:
    raise ConfigError("not implemented")


def migrate_engine(path, *, dry_run=False) -> str:
    raise ConfigError("not implemented")


def main(argv) -> int:
    print("flowy config: not implemented", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
