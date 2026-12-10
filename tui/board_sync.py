"""The board's auto-sync worker: one PR list per repo, fed to flowy-state sync. No Textual."""
from __future__ import annotations

import dataclasses
import pathlib
import subprocess


@dataclasses.dataclass
class TickResult:
    changes: list[str] = dataclasses.field(default_factory=list)
    failures: list[str] = dataclasses.field(default_factory=list)
    warnings: list[str] = dataclasses.field(default_factory=list)


def repo_of(st: dict) -> tuple[str, str] | None:
    """("-R", owner/name), ("cwd", repo dir), or None when the feature has no repo."""
    raise NotImplementedError("not implemented")


def plan_tick(features: list[dict]) -> dict[tuple[str, str], list[dict]]:
    """Active features grouped by repo."""
    raise NotImplementedError("not implemented")


def run_tick(features: list[dict], run=subprocess.run, timeout: int = 60) -> TickResult:
    raise NotImplementedError("not implemented")


class Ticker:
    def try_tick(self, features: list[dict], run=subprocess.run, timeout: int = 60) -> TickResult | str:
        """The tick's result, or "skipped" when a tick is already running."""
        raise NotImplementedError("not implemented")


def sync_now(st: dict) -> subprocess.CompletedProcess:
    raise NotImplementedError("not implemented")
