"""The board's auto-sync worker: one PR list per repo, fed to flowy-state sync. No Textual."""
from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import threading
import time

import agterm
import board_links
from board_model import HIDDEN_STAGES

sys.path.insert(0, str(agterm.ROOT / "bin"))

import flowy_cleanup  # noqa: E402
import flowy_config  # noqa: E402
import flowy_schedule  # noqa: E402
import flowy_step  # noqa: E402
import flowy_store  # noqa: E402
import flowy_wake  # noqa: E402
from flowy_github import TokenError, token_env  # noqa: E402

PR_LIMIT = 500
SYNC_EVERY = 60  # seconds between two auto-syncs of one coordinator feature
COORDINATOR_WAIT = "2"  # seconds the sync thread waits for the outcome of a coordinator feature (the input stays queued)
# seconds; the budget only stops new deletions: planning and one long removal can still reach the timeout
CLEANUP_BUDGET, CLEANUP_TIMEOUT = 240, 300
GH_LIST = ["--state", "all", "--json", "number,state,mergedAt,isDraft", "--limit", str(PR_LIMIT)]


@dataclasses.dataclass
class TickResult:
    changes: list[str] = dataclasses.field(default_factory=list)
    failures: list[str] = dataclasses.field(default_factory=list)
    warnings: list[str] = dataclasses.field(default_factory=list)
    by_feature: dict = dataclasses.field(default_factory=dict)  # feature dir -> its last change
    drafts: set[tuple[str, int]] = dataclasses.field(default_factory=set)  # (repo, PR number) of open drafts
    listed: set[str] = dataclasses.field(default_factory=set)  # repos whose PRs were listed
    code_toast: bool = False  # the loaded code differs from the disk, and this tick is the first to see it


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
    no_repo = plan.pop(None, [])
    result.failures += [f"{st['_dir'].name}: no repo" for st in no_repo]
    for st in no_repo:  # a local coordinator feature still wakes: it needs no repo
        if agterm.coordinator_feature(st):
            _trigger_pass(st, result)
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
                _probe(group, result)
                continue
            try:
                out, prs = _list_prs(key, env, run, timeout)
                path = os.path.join(tmpdir, f"{n}.json")
                agterm.write_private(path, out)
            except subprocess.TimeoutExpired:
                result.failures.append(f"{repo}: timeout")
                _probe(group, result)
                continue
            except (OSError, ValueError, TypeError) as e:
                result.failures.append(f"{repo}: {e}")
                _probe(group, result)
                continue
            result.listed.add(repo)
            result.drafts.update((repo, pr.get("number")) for pr in prs
                                 if isinstance(pr, dict) and pr.get("isDraft") and pr.get("state") == "OPEN")
            if len(prs) >= PR_LIMIT:
                result.warnings.append(f"PR list truncated at {PR_LIMIT} ({repo})")
            for st in group:
                _sync_feature(st, path, timeout, result)
                _trigger_pass(st, result)
    finally:
        agterm.remove_tmpdir(tmpdir)
    return result


def _probe(group: list[dict], result: TickResult) -> None:
    """The dry run reads local state only: a failed PR listing does not skip it (a merge may be recorded already)."""
    for st in group:
        _trigger_pass(st, result)


def _has_tick_work(st: dict) -> bool:
    """Whether a pass could have work: a tick task, or a new task that the workspace's runner may make one."""
    return any(flowy_schedule.is_tick_task(t, "tick") for t in (st.get("tasks") or {}).values() if isinstance(t, dict))


def _trigger_pass(st: dict, result: TickResult) -> None:
    """After the sync: start a detached pass when the dry run of `claim-next` has work (picks, requests, needs).

    Runs in the sync worker thread. The pass starts tasks, never the board."""
    if st.get("stage") in HIDDEN_STAGES or st.get("_foreign"):
        return
    name = st["_dir"].name
    if agterm.coordinator_feature(st):  # no dry run, no tick: a stopped coordinator with work starts (ADR 0079)
        try:
            flowy_wake.wake(st["_dir"], state=_current(st), every=flowy_wake.EVERY, start=_starter(st))
        except Exception as e:
            result.failures.append(f"{name}: coordinator not started: {e}")
        return
    if not _has_tick_work(st):
        return
    try:
        done = agterm.run_flowy_state(st["_dir"], "claim-next", "--dry-run", timeout=20)
        if done.returncode != 0:
            result.failures.append(f"{name}: claim-next: {_reason(done)}")
            return
        work = json.loads(done.stdout)
        if not any(work.get(key) for key in ("picks", "requests", "needs")):
            return
    except subprocess.TimeoutExpired:
        result.failures.append(f"{name}: claim-next: timeout")
        return
    except (OSError, ValueError, AttributeError) as e:
        result.failures.append(f"{name}: claim-next: {e}")
        return
    if error := agterm.trigger_tick(st):
        result.failures.append(f"{name}: tick not started: {error}")


def _current(st: dict):
    """The state now, not the one read before the PR listing (a coordinator may have drained and exited since);
    the board's own dict only when the file cannot be read."""
    try:
        fresh = flowy_store.load(st["_dir"])
    except flowy_store.StoreError:
        fresh = None
    return fresh if isinstance(fresh, dict) else st


def _starter(st: dict):
    """The start of `wake` for the board: the explicit start of `agterm`, an error text becomes an OSError."""
    def start(_fdir):
        if error := agterm.start_coordinator(st):
            raise OSError(error)
    return start


def _sync_queued(fdir) -> bool:
    """Whether inbox/ holds a sync input that no coordinator has consumed: a new one adds nothing."""
    for path in (fdir / "inbox").glob("*.json"):
        try:
            body = json.loads(path.read_text(encoding="utf-8"))
            if body.get("type") == "state-change" and (body.get("data") or {}).get("op") == "sync":
                return True
        except (OSError, ValueError, AttributeError):
            continue
    return False


def _sync_feature(st: dict, path: str, timeout: int, result: TickResult) -> None:
    name = st["_dir"].name
    coordinator = agterm.coordinator_feature(st)
    if coordinator and st.get("_foreign"):  # the sync would be an input that no coordinator may run
        return
    if coordinator and _sync_queued(st["_dir"]):  # a dead coordinator would otherwise grow the inbox each pass
        return
    if coordinator:  # only with a PR to poll or a feature PR to open or update, at most once per SYNC_EVERY
        try:  # shared by every board and restart: a reservation file of the feature
            if not flowy_step.sync_wanted(st) or not flowy_wake.reserve(st["_dir"], "auto-sync", SYNC_EVERY):
                return
        except OSError as e:
            result.failures.append(f"{name}: {e}")
            return
    try:
        done = agterm.run_flowy_state(st["_dir"], "sync", "--pr-states", path, timeout=timeout,
                                      **({"env": {"FLOWY_STATE_WAIT": COORDINATOR_WAIT}} if coordinator else {}))
    except subprocess.TimeoutExpired:
        result.failures.append(f"{name}: timeout")
        return
    except (OSError, ValueError) as e:
        result.failures.append(f"{name}: {e}")
        return
    if coordinator and done.returncode == 124:  # queued: the coordinator answers later, the input stays
        return
    if done.returncode != 0:
        result.failures.append(f"{name}: {_reason(done)}")
        return
    result.warnings += [f"{name}: {line}" for line in (done.stderr or "").splitlines()
                        if line.startswith("FEATURE-PR-FAILED")]
    changes = [f"{name}: {line}" for line in done.stdout.splitlines() if line.strip() not in ("", "ok")]
    result.changes += changes
    if changes:
        result.by_feature[st["_dir"]] = changes[-1]


@dataclasses.dataclass
class CleanupResult:
    failures: list[str] = dataclasses.field(default_factory=list)
    warnings: list[str] = dataclasses.field(default_factory=list)


def _cleanup_feature(st: dict, run) -> tuple[str, list[str]]:
    """One feature's automatic cleanup: ("" or why it failed, the warnings of a successful run).
    A busy feature waits for the next pass."""
    try:
        done = agterm.run_flowy_state(st["_dir"], "cleanup", "--auto", "--budget", str(CLEANUP_BUDGET),
                                      timeout=CLEANUP_TIMEOUT, run=run)
    except subprocess.TimeoutExpired:
        return "timeout", []
    except (OSError, ValueError) as e:
        return str(e), []
    if done.returncode == 0:
        return "", [line for line in (done.stderr or "").splitlines() if line.strip()]
    if "feature is busy" in (done.stderr or ""):
        return "", []
    return _reason(done), []


def run_cleanup_pass(features: list[dict], run, now: float, last: dict | None = None,
                     failures: dict | None = None, warnings: dict | None = None,
                     stop: threading.Event | None = None) -> CleanupResult | None:
    """Clean every feature with something left, released and closed ones too.

    With `last` ({workspace: time}) only the workspaces whose `cleanup.interval_minutes` elapsed run, None when
    none did. `failures` and `warnings` keep those of each workspace until its next run. A set `stop` ends the
    pass before the next feature."""
    groups: dict[str, list[dict]] = {}
    for st in features:
        if not st.get("legacy"):
            groups.setdefault(st.get("_ws") or "", []).append(st)
    failures = {} if failures is None else failures
    warnings = {} if warnings is None else warnings
    ran = False
    for ws, group in groups.items():
        if stop is not None and stop.is_set():
            break
        try:
            settings = flowy_cleanup.load_settings(group[0]["_dir"])
        except flowy_config.ConfigError as e:  # shown again after the default interval
            if last is not None:
                if ws in last and now - last[ws] < 600:
                    continue
                last[ws] = now
            ran = True
            failures[ws], warnings[ws] = [], [str(e)]
            continue
        if last is not None:
            if ws in last and now - last[ws] < settings.interval_minutes * 60:
                continue
            last[ws] = now
        ran = True
        failures[ws], warnings[ws] = [], list(settings.warnings)
        known = {f"warning: {w}" for w in settings.warnings}  # listed once for the workspace
        for st in group:
            if stop is not None and stop.is_set():
                break
            try:
                error, lines = ("", []) if flowy_cleanup.settled(st, settings) else _cleanup_feature(st, run)
            except Exception as e:  # one feature's bad state must not stop the others
                error, lines = str(e), []
            warnings[ws] += [f"{st['_dir'].name}: {line}" for line in lines if line not in known]
            if error:
                failures[ws].append(f"{st['_dir'].name}: {error}")
    if last is not None and not ran:
        return None
    return CleanupResult([text for texts in failures.values() for text in texts],
                         [text for texts in warnings.values() for text in texts])


class Cleaner:
    """The automatic cleanup pass, apart from the sync tick; one at a time."""

    def __init__(self) -> None:
        self._busy = threading.Lock()
        self._last: dict[str, float] = {}
        self._failures: dict[str, list[str]] = {}
        self._warnings: dict[str, list[str]] = {}
        self.stop = threading.Event()  # set when the board quits

    def try_pass(self, features: list[dict], run=subprocess.run, now: float | None = None):
        """CleanupResult, None when no workspace is due, or "skipped" while a pass is running."""
        if not self._busy.acquire(blocking=False):
            return "skipped"
        try:
            now = time.monotonic() if now is None else now
            return run_cleanup_pass(features, run, now, self._last, self._failures, self._warnings, self.stop)
        except Exception as e:
            return CleanupResult([f"cleanup: {e}"])
        finally:
            self._busy.release()


CODE_WARNING = "board code changed on disk: restart the board"


class CodeWatch:
    """Digests of the flowy files this process has loaded: tells when one now differs from the disk.

    Each file below `root` is digested the first time it is seen; every check rereads the stored files."""

    def __init__(self, root=agterm.ROOT, modules=None) -> None:
        self.root = pathlib.Path(root).resolve()
        self.modules = modules or (lambda: list(sys.modules.values()))
        self.digests: dict[str, str | None] = {}
        self.stale = False  # the last answer

    def _digest(self, path: str) -> str | None:
        try:
            with open(path, "rb") as f:
                return hashlib.sha256(f.read()).hexdigest()
        except (FileNotFoundError, NotADirectoryError):
            return None

    def check(self) -> bool:
        """True when a stored file has another digest now, or is gone."""
        for module in self.modules():
            name = getattr(module, "__file__", None)
            if not isinstance(name, str) or name in self.digests:
                continue
            try:
                path = pathlib.Path(name).resolve()
            except (OSError, RuntimeError):
                continue
            if "__pycache__" in path.parts or not path.is_relative_to(self.root) or not path.is_file():
                continue  # other roots, bytecode, zip or frozen modules
            self.digests[name] = self._digest(str(path))
        self.stale = any(self._digest(str(pathlib.Path(name).resolve())) != digest
                         for name, digest in self.digests.items())
        return self.stale


class Ticker:
    """Runs one tick at a time: a Textual worker cannot stop a running thread, so a lock does."""

    def __init__(self, watch=None) -> None:
        self._busy = threading.Lock()
        self.watch = watch or CodeWatch()

    def try_tick(self, features: list[dict], run=subprocess.run, timeout: int = 60,
                 on_start=None) -> TickResult | str:
        """The tick's result, or "skipped" when a tick is already running. `on_start` is called only for a tick
        that runs. An unexpected error is the tick's failure, so the next tick retries."""
        if not self._busy.acquire(blocking=False):
            return "skipped"
        try:
            try:
                if on_start:
                    on_start()
                result = run_tick(features, run=run, timeout=timeout)
            except Exception as e:
                result = TickResult(failures=[f"sync: {e}"])
            self._code(result)
            return result
        finally:
            self._busy.release()

    def _code(self, result: TickResult) -> None:
        """Warn when the loaded code differs from the disk; a toast only for the first tick that sees it."""
        was = self.watch.stale
        try:
            now = self.watch.check()
        except OSError:
            now = False
        if now:
            result.warnings.append(CODE_WARNING)
        result.code_toast = now and not was


def sync_now(st: dict) -> subprocess.CompletedProcess:
    """A plain sync of one feature (flowy-state asks gh itself)."""
    return agterm.run_flowy_state(st["_dir"], "sync")
