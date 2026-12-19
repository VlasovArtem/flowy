"""The board's auto-sync worker: one PR list per repo, fed to flowy-state sync. No Textual."""
from __future__ import annotations

import dataclasses
import json
import os
import subprocess
import sys
import threading

import agterm
import board_links
from board_model import HIDDEN_STAGES

sys.path.insert(0, str(agterm.ROOT / "bin"))

from flowy_github import TokenError, token_env  # noqa: E402

PR_LIMIT = 500
GH_LIST = ["--state", "all", "--json", "number,state,mergedAt,isDraft", "--limit", str(PR_LIMIT)]


@dataclasses.dataclass
class TickResult:
    changes: list[str] = dataclasses.field(default_factory=list)
    failures: list[str] = dataclasses.field(default_factory=list)
    warnings: list[str] = dataclasses.field(default_factory=list)
    by_feature: dict = dataclasses.field(default_factory=dict)  # feature dir -> its last change
    drafts: set[tuple[str, int]] = dataclasses.field(default_factory=set)  # (repo, PR number) of open drafts
    listed: set[str] = dataclasses.field(default_factory=set)  # repos whose PRs were listed


def repo_of(st: dict) -> tuple[str, str] | None:
    """("-R", owner/name), ("cwd", repo dir), or None when the feature has no repo."""
    for name in (st.get("github_repo"), st.get("_github_repo")):  # the workspace's github.repo is the fallback
        if board_links.repo_ok(name):
            return "-R", name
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


def _by_account(group: list[dict], envs: dict, timeout: int) -> list[tuple[dict | None, str, list[dict]]]:
    """Split one repo's features by gh account: (gh env, token error, features), so no list is shared across
    accounts. `envs` caches one token lookup per workspace; a failed lookup has no env."""
    accounts: dict[tuple[str | None, str], tuple[dict | None, str, list[dict]]] = {}
    for st in group:
        ws = st.get("_ws") or ""
        if ws not in envs:
            try:
                envs[ws] = token_env(ws, timeout=timeout), ""
            except (TokenError, OSError, ValueError) as e:
                envs[ws] = None, " ".join(str(e).split())
        env, error = envs[ws]
        account = (env or {}).get("GH_TOKEN"), error
        accounts.setdefault(account, (env, error, []))[2].append(st)
    return list(accounts.values())


def _list_prs(key: tuple[str, str], env: dict, run, timeout: int) -> tuple[str, list]:
    """(gh's JSON output, the PRs in it); raises on any failure."""
    kind, repo = key
    by_repo = kind == "-R"
    done = run(["gh", "pr", "list", *(["-R", repo] if by_repo else []), *GH_LIST],
               cwd=None if by_repo else repo, env=env, capture_output=True, text=True, timeout=timeout)
    if done.returncode != 0:
        raise ValueError(_reason(done))
    prs = json.loads(done.stdout)
    if not isinstance(prs, list):
        raise ValueError("gh did not return a list")
    return done.stdout, prs


def run_tick(features: list[dict], run=subprocess.run, timeout: int = 60) -> TickResult:
    result = TickResult()
    plan = plan_tick(features)
    result.failures += [f"{st['_dir'].name}: no repo" for st in plan.pop(None, [])]
    if not plan:
        return result
    tmpdir = agterm.private_tmpdir()
    try:
        envs: dict = {}
        lists = [(key, env, error, group) for key, features_of in plan.items()
                 for env, error, group in _by_account(features_of, envs, timeout)]
        for n, (key, env, error, group) in enumerate(lists):
            repo = key[1]
            if error:
                result.failures.append(f"{repo}: {error}")
                continue
            try:
                out, prs = _list_prs(key, env, run, timeout)
                path = os.path.join(tmpdir, f"{n}.json")
                agterm.write_private(path, out)
            except subprocess.TimeoutExpired:
                result.failures.append(f"{repo}: timeout")
                continue
            except (OSError, ValueError, TypeError) as e:
                result.failures.append(f"{repo}: {e}")
                continue
            result.listed.add(repo)
            result.drafts.update((repo, pr.get("number")) for pr in prs
                                 if isinstance(pr, dict) and pr.get("isDraft") and pr.get("state") == "OPEN")
            if len(prs) >= PR_LIMIT:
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
    changes = [f"{name}: {line}" for line in done.stdout.splitlines() if line.strip() not in ("", "ok")]
    result.changes += changes
    if changes:
        result.by_feature[st["_dir"]] = changes[-1]


@dataclasses.dataclass
class CleanupResult:
    failures: list[str] = dataclasses.field(default_factory=list)


def run_cleanup_pass(features: list[dict], run, now: float, last: dict | None = None) -> CleanupResult:
    return CleanupResult()


class Cleaner:
    """The automatic cleanup pass, apart from the sync tick."""

    def try_pass(self, features: list[dict], run=subprocess.run, now: float | None = None):
        """CleanupResult, None when no workspace is due, or "skipped" while a pass is running."""
        return None


class Ticker:
    """Runs one tick at a time: a Textual worker cannot stop a running thread, so a lock does."""

    def __init__(self) -> None:
        self._busy = threading.Lock()

    def try_tick(self, features: list[dict], run=subprocess.run, timeout: int = 60,
                 on_start=None) -> TickResult | str:
        """The tick's result, or "skipped" when a tick is already running. `on_start` is called only for a tick
        that runs. An unexpected error is the tick's failure, so the next tick retries."""
        if not self._busy.acquire(blocking=False):
            return "skipped"
        try:
            if on_start:
                on_start()
            return run_tick(features, run=run, timeout=timeout)
        except Exception as e:
            return TickResult(failures=[f"sync: {e}"])
        finally:
            self._busy.release()


def sync_now(st: dict) -> subprocess.CompletedProcess:
    """A plain sync of one feature (flowy-state asks gh itself)."""
    return agterm.run_flowy_state(st["_dir"], "sync")
