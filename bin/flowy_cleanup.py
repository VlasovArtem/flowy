#!/usr/bin/env python3
"""Cleanup of merged tasks: settings, safety rules, the dry-run plan and its execution.

A branch is `delete` only when every check passes; anything that cannot be checked is `blocked`."""

from __future__ import annotations

import contextlib
import datetime
import fcntl
import fnmatch
import functools
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import time
import urllib.parse
from dataclasses import asdict, dataclass, field

from flowy_github import GITHUB_COM, TokenError, _clean_git_env, _remote_host, token_env
import flowy_config
from flowy_config import ConfigError, feature_workspace
import flowy_statefile  # noqa: E402
import flowy_paths  # noqa: E402

DISPOSABLE = ("__pycache__", "*.pyc", ".pytest_cache", ".ruff_cache", ".mypy_cache", "node_modules", ".venv",
              "build", "dist", "target")
FLAGS = ("delete_worktree", "delete_local_branch", "delete_remote_branch", "auto")
BRANCH_KINDS = (("local_branch", "delete_local_branch"), ("remote_branch", "delete_remote_branch"))
CLEANED_STAGES = ("merged", "released")
FINISHED_STAGES = (*CLEANED_STAGES, "closed")
REPO_RE = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
OID_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
STACKED_LATE = "stacked PR merged after its base"
READ_AGAIN_AFTER = 24 * 3600  # seconds a rule block is reused for
# GitHub deletes a ref given the zero afterOid, and only while it still points at beforeOid
UPDATE_REFS = "mutation($input: UpdateRefsInput!) { updateRefs(input: $input) { clientMutationId } }"
AGENT_VARS = ("FLOWY_AGENT_SESSION", "CLAUDECODE", "CODEX_SANDBOX", "CODEX_THREAD_ID")
GITHUB_TOKEN_RE = re.compile(r"\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]+")


class Refused(Exception):
    """The whole plan is refused (AC-24); the text is safe to print."""


class Blocked(Exception):
    """One item cannot be deleted; the text is the reason."""


class Failed(Blocked):
    """Blocked because a call or a read failed, not because a rule refused."""


class Local(Blocked):
    """A local condition: it needs no GitHub read, so it is checked again on every pass."""


@dataclass
class Settings:
    delete_worktree: bool = False
    delete_local_branch: bool = False
    delete_remote_branch: bool = False
    auto: bool = False
    interval_minutes: int = 10
    disposable: list = field(default_factory=lambda: list(DISPOSABLE))
    warnings: list = field(default_factory=list)

    def public(self):
        values = asdict(self)
        del values["warnings"]
        return values


@dataclass
class Item:
    task: str | None
    kind: str
    target: str
    sha: str | None
    action: str
    reason: str = ""
    ignored: list = field(default_factory=list)


@dataclass
class Plan:
    items: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    hash: str = ""
    failed: bool = False  # a git or GitHub call failed (AC-16)
    errors: list = field(default_factory=list)  # one sanitized reason per failed call
    disposable: list = field(default_factory=list)  # ignored files the automatic pass may delete
    sessions: dict = field(default_factory=dict)  # {task: the recorded session at plan time}
    repo: str = ""  # OWNER/NAME on GitHub
    feature_pr: str = ""  # the state of the feature PR, "" when not read
    blocks: dict = field(default_factory=dict)  # {(task, kind): {tip, pr, blocked_by}} of the blocked items
    settings_hash: str = ""  # what a reused block depends on: settings and git names


@dataclass
class Result:
    item: Item
    result: str  # deleted, gone, skipped or failed
    error: str = ""


@dataclass
class Deps:
    gh: object  # gh(argv, body=None) -> (ok, out, err)
    git: object  # git(argv) -> (rc, out, err), in the service repo
    live_sessions: object = None  # () -> the live sessions, None when unknown; read again at each recheck
    update_state: object = None


# workspace config

def _workspace_config(fdir):
    """The owning workspace's flowy.yaml as a dict, None when fdir is not in a workspace's features folder."""
    path = fdir.parent.parent / "flowy.yaml"
    if fdir.parent.name != "features" or not path.is_file():
        return None
    try:
        r = subprocess.run(["yq", "-o=json", ".", str(path)], capture_output=True, text=True, timeout=30)
        config = json.loads(r.stdout or "null") if r.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        config = None
    if not isinstance(config, dict):
        raise ValueError(f"cannot read {path}")
    return config


def load_settings(fdir):
    """Settings from the table keys (workspace > global > default) and the workspace's `disposable`.

    A broken workspace value warns and falls back; an unreadable global file raises flowy_config.ConfigError."""
    import flowy_config
    settings = Settings()
    fdir = pathlib.Path(fdir)
    try:
        config = _workspace_config(fdir)
    except ValueError as e:
        settings.warnings.append(f"cleanup: {e}")
        # the safe fallback still reads the global file, so a malformed one is reported
        flowy_config.effective(None, keys=["cleanup.auto"])
        return settings
    section = (config or {}).get("cleanup")
    ws_cfg = {}
    safe = {f"{k}": False for k in FLAGS}
    safe["interval_minutes"] = 10
    if section is not None and not isinstance(section, dict):
        settings.warnings.append("cleanup: not a mapping, using the defaults")
        ws_cfg = {"cleanup": dict(safe)}
    elif section is not None:
        clean = {}
        for key in FLAGS:
            if key in section:
                if isinstance(section[key], bool):
                    clean[key] = section[key]
                else:
                    clean[key] = False  # the invalid value blocks a global true
                    settings.warnings.append(f"cleanup.{key}: not a boolean, read as false")
        if "interval_minutes" in section:
            value = section["interval_minutes"]
            if type(value) is int and value > 0:
                clean["interval_minutes"] = value
            else:
                clean["interval_minutes"] = 10
                settings.warnings.append("cleanup.interval_minutes: not a positive integer, using 10")
        ws_cfg = {"cleanup": clean}
    keys = [f"cleanup.{k}" for k in FLAGS] + ["cleanup.interval_minutes"]
    ws_dir = fdir.parent.parent if config is not None else None
    values = flowy_config.effective(ws_dir, keys=keys, ws_config=ws_cfg)
    for key in FLAGS:
        setattr(settings, key, values[f"cleanup.{key}"][0])
    settings.interval_minutes = values["cleanup.interval_minutes"][0]
    if isinstance(section, dict) and "disposable" in section:
        value = section["disposable"]
        if isinstance(value, list) and all(isinstance(v, str) for v in value):
            settings.disposable = value
        else:
            settings.warnings.append("cleanup.disposable: not a list of strings, using the default")
    return settings


# GitHub access

def _redact_token_error(error):
    """A TokenError without the command's stderr, which may hold secrets."""
    return re.sub(r"(\(exit -?\d+\)):.*", r"\1", str(error), flags=re.S)


def make_gh(fdir, run_gh, timeout=None, secrets=None):
    """gh(argv, body=None) under the owning workspace's token; a token failure is a failed call, redacted.

    The token is added to the set `secrets`, for the log to redact."""
    @functools.cache
    def env():
        try:
            # the origin was checked against github.com: an exported GH_HOST must not redirect the calls
            name = feature_workspace(fdir)[0]
            if name is None:
                # an unregistered copy: `flowy` refuses its folder name as an unknown workspace, so no token comes
                # from it; a folder named like a registered workspace must never reach that workspace's token command
                name = flowy_config.name_or_folder(pathlib.Path(fdir).resolve().parent.parent)  # workspace-name-ok
                if name in flowy_config.workspace_names() or flowy_config.owner_problem_name(name):
                    return None, (f"the feature is not in the registered workspace {name!r}: "
                                  "credentials of another workspace are not used")
            return dict(token_env(name, timeout=timeout), GH_HOST=GITHUB_COM), ""
        except ConfigError as e:
            return None, str(e)
        except TokenError as e:
            return None, _redact_token_error(e)

    def gh(argv, body=None):
        values, error = env()
        if values is None:
            return False, "", error
        ok, out, err = run_gh(argv, values, body)
        token = values.get("GH_TOKEN")
        if token:
            if secrets is not None:
                secrets.add(token)
            out, err = out.replace(token, "***"), err.replace(token, "***")
        return ok, out, err
    return gh


def redact(text, secrets=()):
    """`text` without URL credentials, GitHub tokens and the values of `secrets`."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "***")
    return GITHUB_TOKEN_RE.sub("***", re.sub(r"://[^/@\s]+@", "://***@", text))


def _first_line(text):
    return redact((text.strip().splitlines() or ["no error text"])[0])


def _repo_of_url(url):
    """OWNER/NAME of a github.com remote URL (ssh host aliases resolved), else None."""
    url = url.strip()
    if _remote_host(url) != "github.com":
        return None
    path = urllib.parse.urlsplit(url).path if "://" in url else url.split(":", 1)[-1]
    path = path.strip("/").removesuffix(".git")
    return path if REPO_RE.fullmatch(path) else None


def _github_repo(config, st, git):
    """The repo to work on; refuses when the workspace, the state and `origin` do not agree."""
    github = config.get("github")
    configured = github.get("repo") if isinstance(github, dict) else None
    repo = configured or st.get("github_repo")
    if not isinstance(repo, str) or not REPO_RE.fullmatch(repo):
        raise Refused("no usable github.repo for this workspace")
    if st.get("github_repo") and str(st["github_repo"]).casefold() != repo.casefold():
        raise Refused("state.json github_repo differs from the workspace github.repo")
    for argv in (["config", "--get", "remote.origin.url"], ["remote", "get-url", "origin"]):
        rc, out, err = git(argv)
        if rc < 0:
            raise Refused(f"git {argv[0]} failed: {_first_line(err)}")
        found = _repo_of_url(out) if rc == 0 else None
        if found:
            break
    if not found or found.casefold() != repo.casefold():
        raise Refused(f"the origin remote of the repo does not match {repo}")
    return repo


def _subcommand(argv):
    """The git command of `argv`, after `-C <path>` and `--no-replace-objects`."""
    rest = list(argv)
    while rest and rest[0] in ("-C", "--no-replace-objects"):
        del rest[:2 if rest[0] == "-C" else 1]
    return rest[0] if rest else "git"


class Facts:
    """Read-only git and GitHub facts for one plan; a failed call raises Blocked and marks the plan failed."""

    def __init__(self, repo, deps):
        self.repo = repo
        self.deps = deps
        self.failed = False
        self.errors = []
        self._cache = {}

    def fail(self, what, error):
        self.failed = True
        reason = f"{what} failed: {_first_line(error)}"
        self.errors.append(reason)
        raise Failed(reason)

    def _cached(self, key, read):
        if key not in self._cache:
            try:
                self._cache[key] = (read(), None)
            except Blocked as e:
                self._cache[key] = (None, e)
        value, error = self._cache[key]
        if error:
            raise error
        return value

    def git(self, *argv):
        rc, out, err = self.deps.git(list(argv))
        if rc != 0:
            self.fail(f"git {_subcommand(argv)}", err)
        return out

    def probe(self, *argv):
        """(rc, out, err) of a git call whose non-zero exit is an answer; a timeout or a kill is a failed call."""
        rc, out, err = self.deps.git(list(argv))
        if rc < 0:
            self.fail(f"git {_subcommand(argv)}", err or f"killed by signal {-rc}")
        return rc, out, err

    def _json(self, what, argv, kind):
        ok, out, err = self.deps.gh(argv)
        if not ok:
            self.fail(what, err)
        try:
            data = json.loads(out)
        except ValueError:
            data = None
        if not isinstance(data, kind):
            self.fail(what, "unexpected output")
        return data

    def local_heads(self):
        """{branch: tip}, by exact name (a case-insensitive disk would resolve `Main` to `main`)."""
        def read():
            out = self.git("for-each-ref", "--format=%(objectname) %(refname)", "refs/heads/")
            return {ref.removeprefix("refs/heads/"): sha
                    for sha, ref in (line.split(" ", 1) for line in out.splitlines())}
        return self._cached("heads", read)

    def worktrees(self):
        """{resolved path: {"branch": ref or None, "head": sha, "locked": bool}} of `git worktree list`."""
        def read():
            found, entry = {}, None
            for line in self.git("worktree", "list", "--porcelain").splitlines():
                key, _, value = line.partition(" ")
                if key == "worktree":
                    entry = found[pathlib.Path(value).resolve()] = {"branch": None, "head": None, "locked": False}
                elif entry and key == "HEAD":
                    entry["head"] = value
                elif entry and key == "branch":
                    entry["branch"] = value
                elif entry and key == "locked":
                    entry["locked"] = True
            return found
        return self._cached("worktrees", read)

    def checked_out(self, released=frozenset()):
        """Casefolded branches in use by a worktree other than those of the paths `released`."""
        listed = {entry["branch"].removeprefix("refs/heads/") for path, entry in self.worktrees().items()
                  if entry["branch"] and path not in released}
        in_operation = self._cached("operations", self._in_operation)
        return {branch.casefold() for branch in listed | in_operation}

    def _in_operation(self):
        """Branches under a rebase or bisect in any worktree: listed as `detached`, but still in use."""
        common = pathlib.Path(self.git("rev-parse", "--path-format=absolute", "--git-common-dir").rstrip("\n"))
        found = set()
        for gitdir in (common, *common.glob("worktrees/*")):
            for name in ("rebase-merge/head-name", "rebase-apply/head-name", "BISECT_START"):
                try:
                    value = (gitdir / name).read_text(encoding="utf-8").strip()
                except FileNotFoundError:
                    continue
                except (OSError, UnicodeError) as e:
                    self.fail("rebase and bisect state read", str(e))
                found.add(value.removeprefix("refs/heads/"))
        return found

    def default_branch(self):
        def read():
            name = self._json("repo read", ["api", f"repos/{self.repo}"], dict).get("default_branch")
            if not isinstance(name, str) or not name:
                self.fail("repo read", "no default branch")
            return name
        return self._cached("default", read)

    def remote_branch(self, branch):
        """(tip, protected) on GitHub, None when the branch does not exist."""
        def read():
            ref = urllib.parse.quote(branch, safe="/")
            ok, out, err = self.deps.gh(["api", f"repos/{self.repo}/branches/{ref}"])
            if not ok:
                # a repo the token cannot see answers `Not Found (HTTP 404)`: that proves nothing
                if "Branch not found" in err and "HTTP 404" in err:
                    return None
                self.fail("branch protection read", err)
            try:
                data = json.loads(out)
                name, sha, protected = data["name"], data["commit"]["sha"], data["protected"]
            except (ValueError, KeyError, TypeError):
                self.fail("branch protection read", "unexpected output")
            if name != branch or not isinstance(protected, bool) or not OID_RE.fullmatch(str(sha)):
                self.fail("branch protection read", "unexpected output")
            return sha, protected
        return self._cached(("remote", branch), read)

    def node_id(self):
        ok, out, err = self.deps.gh(["api", f"repos/{self.repo}", "--jq", ".node_id"])
        if not ok or not out.strip():
            self.fail("repo id read", err)
        return out.strip()

    def has_open_pr(self, branch):
        def read():
            return any(self._json("open PR list", ["pr", "list", "-R", self.repo, "--state", "open", side, branch,
                                                   "--json", "number"], list)
                       for side in ("--head", "--base"))
        return self._cached(("open", branch), read)

    def pr(self, number):
        def read():
            fields = "state,headRefName,headRefOid,baseRefName,mergeCommit,isCrossRepository,url"
            return self._json(f"PR #{number} read", ["pr", "view", number, "-R", self.repo, "--json", fields], dict)
        return self._cached(("pr", number), read)

    def has_commit(self, oid):
        return self.probe("cat-file", "-e", f"{oid}^{{commit}}")[0] == 0

    def contains(self, head, number, commit):
        """True when `commit` is `head` of PR `number` or an ancestor of it."""
        if commit == head:
            return True
        if not self.has_commit(head):
            self.git("fetch", "--no-tags", "origin", f"refs/pull/{number}/head")
            if not self.has_commit(head):
                self.fail(f"fetch of PR #{number}", "its head commit is still missing")
        if not self.has_commit(commit):
            return False  # every ancestor of `head` is here
        # a `git replace` ref must not make an unmerged commit pass
        rc, _, err = self.probe("--no-replace-objects", "merge-base", "--is-ancestor", commit, head)
        if rc not in (0, 1):
            self.fail("git merge-base", err)
        return rc == 0


# task worktrees

def process_cwds() -> list[tuple[int, str]] | None:
    """(pid, working directory) of the running processes, None when they cannot be listed."""
    if sys.platform.startswith("linux"):
        try:
            pids = [name for name in os.listdir("/proc") if name.isdigit()]
        except OSError:
            return None
        found = []
        for pid in pids:
            with contextlib.suppress(OSError):  # gone, or another user's process
                found.append((int(pid), os.readlink(f"/proc/{pid}/cwd")))
        return found or None
    lsof = shutil.which("lsof") or "/usr/sbin/lsof"
    try:
        r = subprocess.run([lsof, "-a", "-d", "cwd", "-Fpn"], capture_output=True, timeout=30,
                           env=dict(os.environ, LC_ALL="en_US.UTF-8"))
    except (OSError, subprocess.TimeoutExpired):
        return None
    if r.returncode != 0:
        return None
    found, pid = [], None
    for line in os.fsdecode(r.stdout).split("\n"):
        if line.startswith("p") and line[1:].isdigit():
            pid = int(line[1:])
        elif line.startswith("n") and pid is not None:
            found.append((pid, line[1:]))
    return found or None


def _session(task):
    return str(task.get("session") or "").upper()


def live_state(fdir, n, task, live_sessions):
    """'live', 'idle' or 'unknown': whether an agent of task `n` is running.

    `live_sessions` is what `fetch_live_sessions` of flowy-state returns, None when that is unknown."""
    try:
        text = (pathlib.Path(fdir) / "tasks" / str(n) / ".run" / "coordinator.pid").read_text(encoding="utf-8")
        pid = int(text.strip())
        if pid <= 0:
            return "unknown"
        os.kill(pid, 0)
        return "live"
    except (FileNotFoundError, ProcessLookupError):
        pass
    except PermissionError:
        return "live"
    except (OSError, ValueError, OverflowError):
        return "unknown"
    session = _session(task)
    if not session:
        return "idle"
    if live_sessions is None:
        return "unknown"
    return "live" if session in {str(s).upper() for s in live_sessions} else "idle"


def _live(deps):
    return deps.live_sessions() if deps.live_sessions else None


def _agent_reason(state):
    return {"live": "an agent of the task is running", "unknown": "liveness unknown"}.get(state, "")


def _in_use(fdir, n, task, live_sessions, path):
    """Why the worktree at `path` may be in use, "" when it is idle."""
    reason = _agent_reason(live_state(fdir, n, task, live_sessions))
    if reason:
        return reason
    cwds = process_cwds()
    if cwds is None:
        return "liveness unknown"
    if any(pathlib.Path(cwd).resolve().is_relative_to(path) for _, cwd in cwds):
        return "a process is working in the worktree"
    return ""


def ignored_files(path, git) -> list[str]:
    """The git-ignored files of the worktree at `path`, sorted; Blocked when they cannot be listed."""
    rc, out, err = git(["-C", str(path), "ls-files", "--others", "--ignored", "--exclude-standard", "-z"])
    if rc != 0:
        raise Failed(f"git ls-files failed: {_first_line(err)}")
    return sorted(name for name in out.split("\0") if name)


def is_disposable(name, patterns):
    """True when a component of the path `name` matches one of the glob `patterns`."""
    return any(fnmatch.fnmatchcase(part, pattern)
               for part in name.rstrip("/").split("/") for pattern in patterns)


def _clean_status(facts, path):
    if facts.git("-C", str(path), "status", "--porcelain", "--untracked-files=normal").strip():
        raise Local("dirty worktree")


def _ignored(facts, path):
    """`ignored_files` through `facts`, so a failed call marks the plan failed."""
    return ignored_files(path, lambda argv: (0, facts.git(*argv), ""))


def _expected_path(fdir, n, recorded=None):
    """Where `flowy-task-step worktree` puts the worktree of task `n`: the recorded path when it sits in the same
    `.worktrees` folder and ends `-<feature>-<n>` (made under an older name of the workspace), else under the
    registered name."""
    ws_dir = fdir.parent.parent
    try:
        ws_name = feature_workspace(fdir)[0]
    except ConfigError as err:
        raise Blocked(str(err)) from None
    ws_name = ws_name or flowy_config.name_or_folder(ws_dir)
    feature = _front_matter(fdir / "tasks" / n / "0_plan.md", "feature") or fdir.name
    feature = re.sub(r"[^A-Za-z0-9._-]", "_", feature)
    standard = (flowy_config.worktree_parent(ws_dir) / f"{ws_name}-{feature}-{n}").resolve()
    if isinstance(recorded, str) and recorded:
        old = pathlib.Path(recorded).resolve()
        parents = [q.resolve() for q in flowy_config.worktree_parents(ws_dir)]
        if old.name.endswith(f"-{feature}-{n}") and old.parent in parents:
            return old
    return standard


def _digest_of(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def fingerprint(settings, feature_pr):
    """What a status depends on: the settings and the state of the feature PR."""
    return _digest_of([settings.public(), feature_pr])


def _previous(state, task, kind=None):
    """The recorded cleanup of `task` (None: the feature), or of one of its items; {} without one."""
    try:
        record = state if task is None else state["tasks"][task]
        record = record["cleanup"] if kind is None else record["cleanup"]["items"][kind]
    except (KeyError, TypeError):
        return {}
    return record if isinstance(record, dict) else {}


def _fresh(record):
    at = record.get("at")
    return isinstance(at, (int, float)) and time.time() - at < READ_AGAIN_AFTER


def _local_tip(facts, branch):
    try:
        return facts.local_heads().get(branch)
    except Blocked:
        return None


def _recorded(ctx, item, blocked_by, pr, tip):
    """The fresh record of a `blocked_by` block of `item` at the same tip, PR and settings, else None."""
    old = _previous(ctx["previous"], item.task, item.kind)
    same = (old.get("tip"), old.get("pr"), old.get("settings_hash")) == (tip, pr, ctx["settings_hash"])
    return old if old.get("blocked_by") == blocked_by and same and _fresh(old) else None


def _reuse(ctx, item, pr, tip):
    """Block `item` as before, without a GitHub read, while a rule refused the same tip, PR and settings."""
    old = _recorded(ctx, item, "rule", pr, tip)
    if old:
        raise Blocked(str(old.get("reason")))


def _local_reason(ctx, branch, busy):
    """The local condition that keeps `branch`, found without a GitHub read; "" without one."""
    try:
        if ctx["git_error"]:
            return ctx["git_error"]
        if branch.casefold() in ctx["facts"].checked_out(ctx["released"]):
            return "checked out in a worktree"
        _check_unfinished_tasks(ctx["fdir"], ctx["tasks"], branch)
    except Failed:
        return ""  # the full checks report it
    except Local as e:
        return str(e)
    return busy


def _still_local(ctx, n, branch, kind, pr, busy=""):
    """`branch`'s item blocked again without a GitHub read, when a local condition holds now and held at the
    last read; None when GitHub has to be asked."""
    reason = _local_reason(ctx, branch, busy)
    if not reason:
        return None
    item = Item(n, kind, branch, None, "blocked")
    tip = _local_tip(ctx["facts"], branch)
    old = _recorded(ctx, item, "local", pr, tip)
    if not old:
        return None
    _block(ctx, item, pr, tip, Local(reason))
    ctx["blocks"][n, kind]["at"] = old["at"]  # the time of the last read
    return item


def _block(ctx, item, pr, tip, error):
    item.reason = str(error)
    ctx["blocks"][item.task, item.kind] = {
        "tip": tip, "pr": pr,
        "blocked_by": "error" if isinstance(error, Failed) else "local" if isinstance(error, Local) else "rule"}


def _worktree_item(ctx, n, task):
    facts, fdir, live = ctx["facts"], ctx["fdir"], ctx["live"]
    pr, tip = str(task.get("pr") or ""), _local_tip(facts, str(task.get("branch")))
    path = pathlib.Path(str(task["worktree"])).resolve()
    item = Item(n, "worktree", str(path), None, "blocked")
    try:
        if not path.exists():
            reason = _agent_reason(live_state(fdir, n, task, live))
            if reason:
                raise Local(reason)
            item.action = "gone"
            return item
        if path != _expected_path(fdir, n, str(path)):
            raise Local("not at the expected path")
        entry = facts.worktrees().get(path)
        if entry is None:
            raise Local("not a worktree of the repo")
        item.sha = entry["head"]
        branch = str(task.get("branch"))
        if entry["branch"] != f"refs/heads/{branch}":
            raise Local("detached HEAD or another branch in the worktree")
        if entry["locked"]:
            raise Local("the worktree is locked")
        reason = _in_use(fdir, n, task, live, path)
        if reason:
            raise Local(reason)
        _clean_status(facts, path)
        if ctx["auto"] and not all(is_disposable(name, ctx["disposable"]) for name in _ignored(facts, path)):
            raise Local("ignored files not in cleanup.disposable")
        if ctx["git_error"]:
            raise Local(ctx["git_error"])
        _check_name(facts, branch)
        _reuse(ctx, item, pr, tip)
        number, data = _merged_pr(facts, branch, task.get("pr"))
        _check_base_chain(ctx, number, data)
        if not OID_RE.fullmatch(str(item.sha)) or not facts.contains(data["headRefOid"], number, item.sha):
            raise Blocked(f"the worktree HEAD is not contained in the head of PR #{number}")
        item.ignored = _ignored(facts, path)
        item.action = "delete"
    except Blocked as e:
        _block(ctx, item, pr, tip, e)
    return item


# safety rules

def _task_order(n):
    return (0, int(n), "") if n.isdigit() else (1, 0, n)


def _front_matter(path, name):
    """`<name>:` of a task plan's front matter, None without a plan; an unreadable plan blocks."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        raise Local(f"cannot read the plan of task {path.parent.name}")
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, sep, value = line.partition(":")
        if sep and key == name:
            return value.split(" #")[0].strip().strip("\"'")
    return None


def _table_tasks(fdir):
    """The Tasks table of 1_plan.md, {} without one; an unreadable plan blocks."""
    # imported here: flowy-state imports this module for every command, board_model is needed by cleanup only
    sys.path.append(str(pathlib.Path(__file__).resolve().parent.parent / "tui"))
    from board_model import plan_tasks  # the one parser of the plan's Tasks table

    try:
        return plan_tasks((fdir / "1_plan.md").read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, UnicodeError):
        raise Local("cannot read 1_plan.md")


def _check_unfinished_tasks(fdir, tasks, branch):
    table = _table_tasks(fdir)
    numbers = set(tasks) | set(table) | {p.parent.name for p in fdir.glob("tasks/*/0_plan.md")}
    for n in sorted(numbers, key=_task_order):
        task = tasks.get(n) or {}
        if task.get("stage") in FINISHED_STAGES:
            continue
        used = (task.get("base"), task.get("branch"), (table.get(n) or {}).get("base"),
                _front_matter(fdir / "tasks" / n / "0_plan.md", "base"))
        if branch.casefold() in {str(u).casefold() for u in used if u}:
            raise Local(f"used by unfinished task {n}")


def _check_name(facts, branch):
    if branch.startswith("-") or "@{" in branch or facts.probe("check-ref-format", f"refs/heads/{branch}")[0]:
        raise Blocked("not a valid branch name")


def _check_not_protected(ctx, branch):
    facts = ctx["facts"]
    if ctx["git_error"]:
        raise Local(ctx["git_error"])
    if branch.casefold() in ctx["protected"]:
        raise Blocked("protected branch name")
    if branch.casefold() == facts.default_branch().casefold():
        raise Blocked("the repo default branch")
    remote = facts.remote_branch(branch)
    if remote and remote[1]:
        raise Blocked("protected on GitHub")
    if branch.casefold() in facts.checked_out(ctx["released"]):
        raise Local("checked out in a worktree")
    _check_unfinished_tasks(ctx["fdir"], ctx["tasks"], branch)
    if facts.has_open_pr(branch):
        raise Blocked("head or base of an open PR")


def _pr_number(repo, raw):
    value = str(raw or "").strip()
    url = re.fullmatch(r"https://github\.com/([^/]+/[^/]+)/pull/(\d+)/?", value)
    if url and url[1].casefold() == repo.casefold():
        return url[2]
    if re.fullmatch(r"[1-9]\d*", value):
        return value
    raise Blocked("no PR recorded" if not value else "the recorded PR is not a PR of this repo")


def _merged_pr(facts, branch, raw):
    """(number, data) of the task's PR, checked to be the merged PR of `branch` in this repo."""
    number = _pr_number(facts.repo, raw)
    data = facts.pr(number)
    if data.get("state") != "MERGED":
        raise Blocked(f"PR #{number} is not merged")
    if data.get("headRefName") != branch:
        raise Blocked(f"PR #{number} has another head branch")
    url = f"https://github.com/{facts.repo}/pull/{number}"
    if data.get("isCrossRepository") is not False or str(data.get("url")).casefold() != url.casefold():
        raise Blocked(f"PR #{number} comes from a fork or another repo")
    if not OID_RE.fullmatch(str(data.get("headRefOid"))):
        raise Blocked(f"PR #{number} has no head commit")
    return number, data


def _check_base_chain(ctx, number, data):
    """The PR reaches epic/<feature> or git.base, directly or through merged task PRs (AC-7)."""
    facts, seen = ctx["facts"], set()
    while data.get("baseRefName") not in ctx["targets"]:
        base = data.get("baseRefName")
        parents = [t for t in ctx["tasks"].values() if t.get("branch") == base]
        if not base or base in seen or len(parents) != 1:
            raise Blocked(f"PR #{number} base {base} is not allowed")
        seen.add(base)
        parent_number, parent = _merged_pr(facts, base, parents[0].get("pr"))
        merge = (data.get("mergeCommit") or {}).get("oid")
        if not OID_RE.fullmatch(str(merge)):
            raise Blocked(f"PR #{number} has no merge commit")
        if not facts.contains(parent["headRefOid"], parent_number, merge):
            raise Blocked(STACKED_LATE)
        number, data = parent_number, parent


def _tip(facts, kind, branch):
    """The branch tip, None when it is already gone."""
    if kind == "local_branch":
        return facts.local_heads().get(branch)
    remote = facts.remote_branch(branch)
    return remote[0] if remote else None


def _branch_item(ctx, n, task, kind):
    facts, branch = ctx["facts"], str(task["branch"])
    item = Item(n, kind, branch, None, "blocked")
    pr, tip = str(task.get("pr") or ""), _local_tip(facts, branch)
    try:
        _check_name(facts, branch)
        _reuse(ctx, item, pr, tip)
        item.sha = _tip(facts, kind, branch)
        if item.sha is None:
            item.action = "gone"
            return item
        _check_not_protected(ctx, branch)
        number, data = _merged_pr(facts, branch, task.get("pr"))
        if n is not None:
            _check_base_chain(ctx, number, data)
        elif data.get("baseRefName") != ctx["base"]:
            raise Blocked(f"PR #{number} base {data.get('baseRefName')} is not {ctx['base']}")
        if not facts.contains(data["headRefOid"], number, item.sha):
            raise Blocked(f"the branch tip is not contained in the head of PR #{number}")
        item.action = "delete"
    except Blocked as e:
        _block(ctx, item, pr, tip, e)
    return item


# the plan

def _own_branch(st, name):
    """`epic/<feature>` when it has its own branch to clean: recorded as such, with a feature PR; else ""."""
    branch = f"epic/{st.get('feature') or name}"
    return branch if st.get("branch") == branch and st.get("pr") else ""


def _feature_items(ctx, st, kinds):
    """(feature PR state, items of the feature branch): none until that PR is merged (AC-9); a failed PR read
    blocks them."""
    branch, facts = _own_branch(st, ctx["fdir"].name), ctx["facts"]
    if not kinds or not branch:
        return "", []
    # the feature branch is protected from task cleanup only
    own = dict(ctx, protected=ctx["reserved"])
    if ctx["auto"]:  # a block record exists only once the PR was seen merged, or could not be read
        held = [_still_local(own, None, branch, kind, str(st["pr"])) for kind in kinds]
        if all(held):
            return "MERGED", held
    state = ""
    try:
        state = str(facts.pr(_pr_number(facts.repo, st["pr"])).get("state"))
        if state != "MERGED":
            return state, []
    except Failed as e:  # an item may be decided before it reads the PR: report the failure here
        items = [Item(None, kind, branch, None, "blocked") for kind in kinds]
        for item in items:
            _block(ctx, item, str(st["pr"]), None, e)
        return state, items
    except Blocked:
        pass  # an unusable recorded PR: each item reports it
    return state, [_branch_item(own, None, {"branch": branch, "pr": st["pr"]}, kind) for kind in kinds]


def _yq(path, *args):
    try:
        r = subprocess.run(["yq", *args, str(path)], capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        r = None
    if r is None or r.returncode != 0:
        raise Blocked("workspace config: yq failed")
    return r.stdout


def _git_names(fdir, facts):
    """(git.base, git.integration or None), read as `read_workspace_git` in flowy-task-step does; else Blocked."""
    path = fdir.parent.parent / "flowy.yaml"

    def unique(pairs):
        keys = [k for k, _ in pairs]
        for k in keys:
            if keys.count(k) > 1:
                raise Blocked(f"workspace config: duplicate key {k}")
        return dict(pairs)

    try:
        git = json.loads(_yq(path, "-o=json", "--expression=.git"), object_pairs_hook=unique)
    except ValueError:
        raise Blocked("workspace config: git not parsed")
    if not isinstance(git, dict) or git.get("base") in (None, ""):
        raise Blocked("workspace config: git.base is missing")
    names = {"base": None, "integration": None}
    for key in names:
        name = git.get(key)
        if name in (None, "") and key == "integration":
            continue
        if type(name) in (int, float):  # an unquoted 007 is a name: take the YAML text
            name = _yq(path, "-r", f"--expression=.git.{key}").removesuffix("\n")
        if (not isinstance(name, str) or name == "HEAD" or name.startswith(("refs/", "-"))
                or facts.probe("check-ref-format", "--branch", name)[1].removesuffix("\n") != name):
            raise Blocked(f"workspace config: git.{key} is not a branch name")
        names[key] = name
    return names["base"], names["integration"]


def _context(fdir, st, facts):
    feature_branch = f"epic/{st.get('feature') or fdir.name}"
    ctx = {"fdir": fdir, "tasks": st.get("tasks") or {}, "facts": facts, "git_error": "",
           "protected": set(), "reserved": set(), "targets": {feature_branch}, "released": set(),
           "feature_branch": feature_branch, "base": None, "integration": None, "live": _live(facts.deps)}
    try:
        base, integration = _git_names(fdir, facts)
    except Blocked as e:
        ctx["git_error"] = str(e)
        return ctx
    ctx["base"], ctx["integration"] = base, integration
    ctx["targets"].add(base)
    ctx["reserved"] = {str(n).casefold() for n in (base, integration, "main") if n}
    ctx["protected"] = ctx["reserved"] | {str(n).casefold() for n in (st.get("branch"),) if n}
    return ctx


def _digest(items, settings):
    rows = sorted(json.dumps([i.task, i.kind, i.target, i.sha, i.action, i.ignored]) for i in items)
    payload = json.dumps({"items": rows, "settings": settings.public()}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def plan(fdir, st, settings, deps, previous=None, auto=False):
    """What cleanup would do now. Reads only, apart from fetching a missing PR head.

    `previous` is the state whose recorded rule blocks are reused. `auto` blocks what the automatic pass would
    not delete before any GitHub read."""
    fdir = pathlib.Path(fdir)
    try:
        config = _workspace_config(fdir)
    except ValueError as e:
        raise Refused(f"workspace config: {e}")
    if config is None:
        raise Refused(f"{fdir} is not in the features folder of a workspace")
    facts = Facts(_github_repo(config, st, deps.git), deps)
    ctx = _context(fdir, st, facts)
    # what a reused block depends on besides its tip and PR
    settings_hash = _digest_of([settings.public(), ctx["base"], ctx["integration"]])
    ctx.update(previous=previous, auto=auto, disposable=settings.disposable,
               settings_hash=settings_hash, blocks={})
    tasks = [(n, task) for n, task in sorted(ctx["tasks"].items(), key=lambda kv: _task_order(kv[0]))
             if task.get("stage") in CLEANED_STAGES]
    worktrees = {n: _worktree_item(ctx, n, task) for n, task in tasks
                 if settings.delete_worktree and task.get("worktree")}
    ctx["released"] = {pathlib.Path(i.target) for i in worktrees.values() if i.action != "blocked"}
    # a blocked worktree keeps the branches of its task, whoever else records them
    kept = {str(task.get("branch")).casefold(): n for n, task in tasks
            if n in worktrees and worktrees[n].action == "blocked"}
    kinds = [kind for kind, setting in BRANCH_KINDS if getattr(settings, setting)]
    items = []
    for n, task in tasks:
        if n in worktrees:
            items.append(worktrees[n])
        if not task.get("branch"):
            continue
        busy = _agent_reason(live_state(fdir, n, task, ctx["live"]))
        keeper = kept.get(str(task["branch"]).casefold())
        for kind in kinds:
            if auto and keeper is not None:  # kept whatever GitHub says: do not ask
                item = Item(n, kind, str(task["branch"]), None, "blocked")
                _block(ctx, item, str(task.get("pr") or ""), None, Local(f"the worktree of task {keeper} is kept"))
                items.append(item)
                continue
            if auto:
                item = _still_local(ctx, n, str(task["branch"]), kind, str(task.get("pr") or ""), busy)
                if item:
                    items.append(item)
                    continue
            item = _branch_item(ctx, n, task, kind)
            if item.action == "delete" and (keeper is not None or busy):
                item.action = "blocked"
                _block(ctx, item, str(task.get("pr") or ""), _local_tip(facts, item.target),
                       Local(f"the worktree of task {keeper} is kept" if keeper is not None else busy))
            items.append(item)
    feature_pr, own = _feature_items(ctx, st, kinds)
    items.extend(own)  # after the task branches
    return Plan(items, list(settings.warnings), _digest(items, settings), facts.failed, list(facts.errors),
                list(settings.disposable), {n: _session(task) for n, task in tasks}, facts.repo, feature_pr,
                ctx["blocks"], settings_hash)


def off_plan(st, settings):
    """The plan when no delete target is enabled: nothing is read, every status is `off`."""
    sessions = {n: "" for n, task in (st.get("tasks") or {}).items() if task.get("stage") in CLEANED_STAGES}
    return Plan(warnings=list(settings.warnings), sessions=sessions)


# status

def has_targets(settings):
    return any(getattr(settings, name) for name in FLAGS if name.startswith("delete_"))


def status_of(planned, results, settings, previous):
    """({task: record}, feature record) of `planned` after `results`; `previous` is the state recorded before.

    A record is {status, reason, fingerprint, items}; `items` holds the blocked ones only."""
    done = {(r.item.task, r.item.kind): r for r in results}
    stamp = fingerprint(settings, planned.feature_pr)
    settings_hash = planned.settings_hash or _digest_of(settings.public())

    def state_of(item):
        """(status, reason, the record of a block or None)."""
        key = item.task, item.kind
        result = done.get(key)
        if result and result.result in ("deleted", "gone"):
            return ("pending" if result.error else "done"), "", None
        if result is None and item.action != "blocked":
            # a gone worktree still has its registration and record to clear
            return ("done" if item.action == "gone" and item.kind != "worktree" else "pending"), "", None
        reason = result.error if result else item.reason
        block = planned.blocks.get(key) or {"tip": item.sha, "pr": "", "blocked_by": "error"}
        record = dict(block, settings_hash=settings_hash, reason=reason)
        if item.action != "blocked":
            record["blocked_by"] = "error"  # refused at deletion time: always tried again
        if record["blocked_by"] in ("rule", "local") and "at" not in record:
            old = _previous(previous, *key)
            same = all(old.get(k) == v for k, v in record.items())
            record["at"] = old["at"] if same and _fresh(old) else time.time()
        return "blocked", reason, record

    def record_of(items, label=lambda item: ""):
        status, reason, blocked = "done", "", {}
        for item in items:
            state, why, block = state_of(item)
            if block:
                blocked[item.kind] = block
                if status != "blocked":
                    status, reason = "blocked", label(item) + why
            elif state == "pending" and status == "done":
                status = "pending"
        if not has_targets(settings):
            status, reason = "off", ""
        return {"status": status, "reason": reason, "fingerprint": stamp, "items": blocked}

    tasks = {n: record_of([i for i in planned.items if i.task == n]) for n in planned.sessions}
    feature = record_of(planned.items, lambda i: f"task {i.task}: " if i.task is not None else "")
    own = record_of([i for i in planned.items if i.task is None])
    feature["items"] = own["items"]  # the blocks of the feature branch; a task's are in its own record
    return tasks, feature


def settled(st, settings):
    """True when the recorded statuses of `st` show nothing to do under `settings`."""
    tasks = [t for t in (st.get("tasks") or {}).values() if t.get("stage") in CLEANED_STAGES]
    own = _own_branch(st, pathlib.Path(st.get("_dir") or "").name)
    if not tasks and not (st.get("stage") == "released" and own):
        return True
    # until the feature PR is seen merged, its branch may still become deletable
    branches = any(getattr(settings, flag) for _, flag in BRANCH_KINDS)
    stamp = fingerprint(settings, "MERGED" if branches and own else "")
    records = [t.get("cleanup") or {} for t in tasks] + [st.get("cleanup") or {}]
    return all(r.get("status") in ("done", "off") and r.get("fingerprint") == stamp for r in records)


def _printable(text):
    return "".join(c if c.isprintable() else "?" for c in str(text))


def render(result):
    """The dry run as text; the last line is `hash <sha256>`."""
    lines = [f"warning: {_printable(w)}" for w in result.warnings]
    for i in result.items:
        owner = f"task {i.task}" if i.task is not None else "feature"
        parts = [i.action, owner, i.kind, i.target, (i.sha or "")[:12]]
        lines.append(_printable(" ".join(p for p in parts if p) + (f": {i.reason}" if i.reason else "")))
        lines.extend(f"  ignored {_printable(name)}" for name in i.ignored)
    return "\n".join([*lines, f"hash {result.hash}"])


def as_json(result, settings):
    return json.dumps({"hash": result.hash, "settings": settings.public(), "warnings": result.warnings,
                       "items": [asdict(i) for i in result.items]})


# execution

def agent_session(env):
    """The variable of `env` that marks an agent session, else None."""
    return next((name for name in AGENT_VARS if env.get(name)), None)


@contextlib.contextmanager
def locked(fdir):
    """The feature's cleanup lock, never waited for; it is not .state.lock (AC-21, AC-26)."""
    run = pathlib.Path(fdir) / ".run"
    lock = None
    try:
        run.mkdir(exist_ok=True)
        lock = open(run / "cleanup.lock", "w")
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as e:
        if lock:
            lock.close()
        if isinstance(e, BlockingIOError):
            raise Refused("feature is busy: another cleanup is running")
        raise Refused(f"cannot lock: {e}")
    with lock:  # the body stays outside the try: its errors are not lock errors
        yield


def _logged_blocks(path):
    """{(task, kind, target): reason} of the items whose last line in the log is a skip or a failure."""
    found = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeError):
        return found
    for line in lines:
        try:
            e = json.loads(line)
            key = e["task"], e["kind"], e["target"]
            if e["result"] in ("skipped", "failed"):
                found[key] = e["error"]
            else:
                found.pop(key, None)
        except (ValueError, KeyError, TypeError):
            continue
    return found


def open_log(fdir, secrets=(), auto=False):
    """log(item, result, error="") appends one line to <fdir>/cleanup.log with `secrets` redacted.
    With `auto`, a block already in the log for the same reason is not appended again.

    A write failure is a warning: the deletion has happened and is still reported (AC-19)."""
    path = pathlib.Path(fdir) / "cleanup.log"
    blocked = _logged_blocks(path) if auto else {}
    try:
        state = flowy_statefile.load(fdir)
    except Exception:
        state = {}

    def log(item, result, error=""):
        entry = {"ts": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "task": item.task, "kind": item.kind, "target": item.target, "result": result, "sha": item.sha,
                 "error": error, "auto": auto}
        entry = {k: redact(v, secrets) if isinstance(v, str) else v for k, v in entry.items()}
        roots = flowy_paths.feature_roots(fdir, state, item.task)
        for k in ("target", "error"):
            entry[k] = flowy_paths.to_portable(entry[k], roots)
        if result in ("skipped", "failed") and blocked.get((item.task, item.kind, entry["target"])) == entry["error"]:
            return
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError as e:
            print(f"flowy-state: cannot write cleanup.log: {e}", file=sys.stderr)
    return log


def _task_record(fdir, n):
    try:
        task = flowy_statefile.load(fdir)["tasks"][n]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise Failed(f"cannot read the task in state.json: {e}")
    return task


def _busy_now(fdir, n, task, live_sessions, session):
    """Why the branch or the worktree record of `task` must be kept, "" when no agent has it.

    `session` is the one recorded at plan time: a change means the task was resumed since then."""
    if _session(task) != session:
        return "the recorded session changed since the plan"
    return _agent_reason(live_state(fdir, n, task, live_sessions))


def _branch_busy(fdir, item, deps, session):
    """`_busy_now` for a branch item; the feature branch belongs to no task."""
    if item.task is None:
        return ""
    return _busy_now(fdir, item.task, _task_record(fdir, item.task), _live(deps), session)


def _delete_local_branch(fdir, item, deps, session):
    """(result, error) of one compare-and-delete; `update-ref` does not refuse a checked-out branch."""
    try:
        facts = Facts(None, deps)  # fresh: the plan's worktree list may be stale
        if item.target not in facts.local_heads():
            return "gone", ""
        if item.target.casefold() in facts.checked_out():
            return "skipped", "checked out in a worktree"
        busy = _branch_busy(fdir, item, deps, session)
        if busy:
            return "skipped", busy
    except Blocked as e:
        return "failed", str(e)
    # --no-deref: a symbolic branch must not take its target with it
    rc, _, err = deps.git(["update-ref", "--no-deref", "-d", f"refs/heads/{item.target}", item.sha])
    if rc != 0:
        return "failed", f"git update-ref failed: {_first_line(err)}"
    return "deleted", ""


def delete_remote(repo_node_id, branch, sha, gh):
    """(result, error) of one compare-and-delete of `branch` on GitHub; a refusal is never retried."""
    update = {"repositoryId": repo_node_id,
              "refUpdates": [{"name": f"refs/heads/{branch}", "beforeOid": sha, "afterOid": "0" * len(sha)}]}
    body = json.dumps({"query": UPDATE_REFS, "variables": {"input": update}})
    ok, _, err = gh(["api", "graphql", "--input", "-"], body=body)
    return ("deleted", "") if ok else ("failed", f"updateRefs failed: {_first_line(err)}")


def _delete_remote_branch(fdir, item, repo, deps, session):
    """(result, error); the branch and the agent are checked again right before the delete."""
    try:
        facts = Facts(repo, deps)  # fresh: the plan's answer may be stale
        remote = facts.remote_branch(item.target)
        if remote is None:
            return "gone", ""
        if remote[1]:
            return "skipped", "protected on GitHub"
        if item.target.casefold() in facts.checked_out():
            return "skipped", "checked out in a worktree"
        busy = _branch_busy(fdir, item, deps, session)
        if busy:
            return "skipped", busy
        node_id = facts.node_id()
    except Blocked as e:
        return "failed", str(e)
    return delete_remote(node_id, item.target, item.sha, deps.gh)


def _clear_worktree(item, deps):
    """Empty `tasks.<n>.worktree` if it still names the removed path; "" or why it could not be done."""
    def clear(st):
        task = st["tasks"][item.task]
        if task.get("worktree") and str(pathlib.Path(task["worktree"]).resolve()) == item.target:
            task["worktree"] = ""
    try:
        deps.update_state(clear)
    except (OSError, ValueError, KeyError, TypeError) as e:
        return f"the worktree record was not cleared: {_first_line(str(e))}"
    except SystemExit:  # flowy-state exits when .state.lock stays busy
        return "the worktree record was not cleared: state.json is locked"
    return ""


def _remove_tree(facts, path):
    """`git worktree remove`, never forced; "" or what a half done removal left behind."""
    try:
        facts.git("worktree", "remove", str(path))
    except Failed as e:
        rc, out, _ = facts.deps.git(["worktree", "list", "--porcelain"])
        listed = {pathlib.Path(line.removeprefix("worktree ")).resolve()
                  for line in out.splitlines() if line.startswith("worktree ")}
        if rc == 0 and path.exists() and path not in listed:
            return f"worktree partially removed: git dropped its registration but files remain at {path} ({e})"
        raise
    return ""


def _remove_worktree(fdir, item, deps, auto, disposable, session):
    """(result, error) of one removal, never forced.

    Right before it the task record, the worktree entry, the live sessions, the agent and process checks,
    the dirty state and the ignored files are checked again."""
    path = pathlib.Path(item.target)
    try:
        facts = Facts(None, deps)
        task = _task_record(fdir, item.task)
        if task.get("stage") not in CLEANED_STAGES or str(pathlib.Path(str(task.get("worktree"))).resolve()) != item.target:
            return "skipped", "the task changed since the plan"
        if item.action == "gone":
            busy = _busy_now(fdir, item.task, task, _live(deps), session)
            if busy:
                return "skipped", busy
            if path.exists():
                return "skipped", "the worktree is back"
            facts.git("worktree", "prune")
            error = _clear_worktree(item, deps)
            return ("failed", error) if error else ("gone", "")
        entry = facts.worktrees().get(path)
        if entry is None or entry["branch"] != f"refs/heads/{task.get('branch')}" or entry["head"] != item.sha:
            return "skipped", "the worktree changed since the plan"
        live = _live(deps)
        busy = (_busy_now(fdir, item.task, task, live, session)
                or _in_use(fdir, item.task, task, live, path))
        if busy:
            return "skipped", busy
        _clean_status(facts, path)
        ignored = _ignored(facts, path)
        if ignored != item.ignored:
            return "skipped", "the ignored files changed since the plan"
        if auto and not all(is_disposable(name, disposable) for name in ignored):
            return "skipped", "ignored files not in cleanup.disposable"
        error = _remove_tree(facts, path)
        if error:
            return "failed", error
    except Blocked as e:
        return ("failed" if isinstance(e, Failed) else "skipped"), str(e)
    return "deleted", _clear_worktree(item, deps)


def execute(fdir, planned, deps, log, budget=None, auto=False):
    """Delete what `planned` allows, logging each action; returns one Result per item handled.

    `auto` also keeps a worktree with ignored files that are not disposable; `budget` (seconds) stops
    between items."""
    fdir = pathlib.Path(fdir)
    deadline = None if budget is None else time.monotonic() + budget
    results, kept = [], set()
    for item in planned.items:
        if item.action != "blocked" and deadline is not None and time.monotonic() >= deadline:
            continue
        if item.action == "gone" and item.kind != "worktree":
            results.append(Result(item, "gone"))
            continue
        if item.action == "blocked":
            result, error = "skipped", item.reason
        elif item.kind == "worktree":
            result, error = _remove_worktree(fdir, item, deps, auto, planned.disposable,
                                             planned.sessions.get(item.task, ""))
        elif item.task in kept:
            result, error = "skipped", "the worktree of the task is kept"
        elif item.kind == "local_branch":
            result, error = _delete_local_branch(fdir, item, deps, planned.sessions.get(item.task, ""))
        else:
            result, error = _delete_remote_branch(fdir, item, planned.repo, deps,
                                                  planned.sessions.get(item.task, ""))
        if item.kind == "worktree" and result not in ("deleted", "gone"):
            kept.add(item.task)
        if result != "gone" or error:
            log(item, result, error)
        results.append(Result(item, result, error))
    return results


def render_error(error, secrets=()):
    """A failure reason that is safe to print."""
    return _printable(redact(error, secrets))


def render_results(results, secrets=()):
    """What `execute` did, one line per item."""
    def line(r):
        i = r.item
        owner = f"task {i.task}" if i.task is not None else "feature"
        parts = [r.result, owner, i.kind, i.target, (i.sha or "")[:12]]
        return _printable(redact(" ".join(p for p in parts if p) + (f": {r.error}" if r.error else ""), secrets))
    return "\n".join(map(line, results)) or "nothing to clean up"
