"""The board's auto-sync worker: one PR list per repo, fed to flowy-state sync. No Textual."""
from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import threading

import agterm
import board_links
from board_model import HIDDEN_STAGES

PR_LIMIT = 500
GH_LIST = ["--state", "all", "--json", "number,state,mergedAt", "--limit", str(PR_LIMIT)]


@dataclasses.dataclass
class TickResult:
    changes: list[str] = dataclasses.field(default_factory=list)
    failures: list[str] = dataclasses.field(default_factory=list)
    warnings: list[str] = dataclasses.field(default_factory=list)


def repo_of(st: dict) -> tuple[str, str] | None:
    """("-R", owner/name), ("cwd", repo dir), or None when the feature has no repo."""
    if board_links.repo_ok(st.get("github_repo")):
        return "-R", st["github_repo"]
    repo = st.get("repo")
    if isinstance(repo, str) and os.path.isdir(repo):
        return "cwd", repo
    return None


def plan_tick(features: list[dict]) -> dict[tuple[str, str] | None, list[dict]]:
    """Active features grouped by repo (None: no repo). Features with only a state.md have nothing to sync."""
    plan: dict[tuple[str, str] | None, list[dict]] = {}
    for st in features:
        if st.get("stage") not in HIDDEN_STAGES and not st.get("legacy"):
            plan.setdefault(repo_of(st), []).append(st)
    return plan


def _reason(done: subprocess.CompletedProcess) -> str:
    lines = (done.stderr or "").strip().splitlines()
    return lines[-1] if lines else f"exit {done.returncode}"


def _list_prs(key: tuple[str, str], run, timeout: int) -> tuple[str, int]:
    """(gh's JSON output, number of PRs in it); raises on any failure."""
    kind, repo = key
    by_repo = kind == "-R"
    done = run(["gh", "pr", "list", *(["-R", repo] if by_repo else []), *GH_LIST],
               cwd=None if by_repo else repo, capture_output=True, text=True, timeout=timeout)
    if done.returncode != 0:
        raise ValueError(_reason(done))
    return done.stdout, len(json.loads(done.stdout))


def run_tick(features: list[dict], run=subprocess.run, timeout: int = 60) -> TickResult:
    result = TickResult()
    plan = plan_tick(features)
    result.failures += [f"{st['_dir'].name}: no repo" for st in plan.pop(None, [])]
    if not plan:
        return result
    tmpdir = agterm.private_tmpdir()
    try:
        for n, (key, group) in enumerate(plan.items()):
            repo = key[1]
            try:
                out, count = _list_prs(key, run, timeout)
                path = os.path.join(tmpdir, f"{n}.json")
                agterm.write_private(path, out)
            except subprocess.TimeoutExpired:
                result.failures.append(f"{repo}: timeout")
                continue
            except (OSError, ValueError, TypeError) as e:
                result.failures.append(f"{repo}: {e}")
                continue
            if count >= PR_LIMIT:
                result.warnings.append(f"PR list truncated at {PR_LIMIT} ({repo})")
            for st in group:
                _sync_feature(st, path, timeout, result)
    finally:
        agterm.remove_tmpdir(tmpdir)
    return result


def _sync_feature(st: dict, path: str, timeout: int, result: TickResult) -> None:
    name = st["_dir"].name
    try:
        done = agterm.run_flowy_state(st["_dir"], "sync", "--pr-states", path, timeout=timeout)
    except subprocess.TimeoutExpired:
        result.failures.append(f"{name}: timeout")
        return
    except (OSError, ValueError) as e:
        result.failures.append(f"{name}: {e}")
        return
    if done.returncode != 0:
        result.failures.append(f"{name}: {_reason(done)}")
        return
    result.changes += [f"{name}: {line}" for line in done.stdout.splitlines() if line.strip() not in ("", "ok")]


class Ticker:
    """Runs one tick at a time: a Textual worker cannot stop a running thread, so a lock does."""

    def __init__(self) -> None:
        self._busy = threading.Lock()

    def try_tick(self, features: list[dict], run=subprocess.run, timeout: int = 60) -> TickResult | str:
        """The tick's result, or "skipped" when a tick is already running."""
        if not self._busy.acquire(blocking=False):
            return "skipped"
        try:
            return run_tick(features, run=run, timeout=timeout)
        finally:
            self._busy.release()


def sync_now(st: dict) -> subprocess.CompletedProcess:
    """A plain sync of one feature (flowy-state asks gh itself)."""
    return agterm.run_flowy_state(st["_dir"], "sync")
