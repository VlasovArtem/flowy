#!/usr/bin/env python3
"""Cleanup of merged tasks: settings, safety rules, the dry-run plan and its execution.

A branch is `delete` only when every check passes; anything that cannot be checked is `blocked`."""

from __future__ import annotations

import contextlib
import datetime
import fcntl
import functools
import hashlib
import json
import os
import pathlib
import re
import subprocess
import sys
import time
import urllib.parse
from dataclasses import asdict, dataclass, field

from flowy_github import GITHUB_COM, TokenError, _remote_host, token_env

DISPOSABLE = ("__pycache__", "*.pyc", ".pytest_cache", ".ruff_cache", ".mypy_cache", "node_modules", ".venv",
              "build", "dist", "target")
FLAGS = ("delete_worktree", "delete_local_branch", "delete_remote_branch", "auto")
BRANCH_KINDS = (("local_branch", "delete_local_branch"), ("remote_branch", "delete_remote_branch"))
CLEANED_STAGES = ("merged", "released")
FINISHED_STAGES = (*CLEANED_STAGES, "closed")
REPO_RE = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
OID_RE = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
STACKED_LATE = "stacked PR merged after its base"
AGENT_VARS = ("FLOWY_AGENT_SESSION", "CLAUDECODE", "CODEX_SANDBOX", "CODEX_THREAD_ID")
GITHUB_TOKEN_RE = re.compile(r"\b(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]+")


class Refused(Exception):
    """The whole plan is refused (AC-24); the text is safe to print."""


class Blocked(Exception):
    """One item cannot be deleted; the text is the reason."""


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


@dataclass
class Result:
    item: Item
    result: str  # deleted, gone, skipped or failed
    error: str = ""


@dataclass
class Deps:
    gh: object  # gh(argv, body=None) -> (ok, out, err)
    git: object  # git(argv) -> (rc, out, err), in the service repo
    live_sessions: object = None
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
    settings = Settings()
    try:
        config = _workspace_config(pathlib.Path(fdir))
    except ValueError as e:
        settings.warnings.append(f"cleanup: {e}")
        return settings
    section = (config or {}).get("cleanup")
    if section is None:
        return settings
    if not isinstance(section, dict):
        settings.warnings.append("cleanup: not a mapping, using the defaults")
        return settings
    for key in FLAGS:
        if key in section:
            if isinstance(section[key], bool):
                setattr(settings, key, section[key])
            else:
                settings.warnings.append(f"cleanup.{key}: not a boolean, read as false")
    if "interval_minutes" in section:
        value = section["interval_minutes"]
        if type(value) is int and value > 0:
            settings.interval_minutes = value
        else:
            settings.warnings.append("cleanup.interval_minutes: not a positive integer, using 10")
    if "disposable" in section:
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
            return dict(token_env(fdir.parent.parent.name, timeout=timeout), GH_HOST=GITHUB_COM), ""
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
        raise Blocked(reason)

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
            self.fail(f"git {argv[0]}", err)
        return out

    def probe(self, *argv):
        """(rc, out, err) of a git call whose non-zero exit is an answer; a timeout or a kill is a failed call."""
        rc, out, err = self.deps.git(list(argv))
        if rc < 0:
            self.fail(f"git {argv[0]}", err or f"killed by signal {-rc}")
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

    def checked_out(self):
        def read():
            out = self.git("worktree", "list", "--porcelain")
            prefix = "branch refs/heads/"
            listed = {line.removeprefix(prefix) for line in out.splitlines() if line.startswith(prefix)}
            return {branch.casefold() for branch in listed | self._in_operation()}
        return self._cached("worktrees", read)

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
        rc, _, err = self.probe("merge-base", "--is-ancestor", commit, head)
        if rc not in (0, 1):
            self.fail("git merge-base", err)
        return rc == 0


# task worktrees

def process_cwds() -> list[tuple[int, str]] | None:
    """(pid, working directory) of the running processes, None when they cannot be listed."""
    return None


def live_state(fdir, n, task, live_sessions):
    """'live', 'idle' or 'unknown': whether an agent of task `n` is running."""
    return "unknown"


def ignored_files(path) -> list[str]:
    """The git-ignored files of the worktree at `path`."""
    return []


# safety rules

def _task_order(n):
    return (0, int(n), "") if n.isdigit() else (1, 0, n)


def _planned_base(path):
    """`base:` of a task plan's front matter, None without a plan; an unreadable plan blocks."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        raise Blocked(f"cannot read the plan of task {path.parent.name}")
    if not lines or lines[0].strip() != "---":
        return None
    for line in lines[1:]:
        if line.strip() == "---":
            break
        key, sep, value = line.partition(":")
        if sep and key == "base":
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
        raise Blocked("cannot read 1_plan.md")


def _check_unfinished_tasks(fdir, tasks, branch):
    table = _table_tasks(fdir)
    numbers = set(tasks) | set(table) | {p.parent.name for p in fdir.glob("tasks/*/0_plan.md")}
    for n in sorted(numbers, key=_task_order):
        task = tasks.get(n) or {}
        if task.get("stage") in FINISHED_STAGES:
            continue
        used = (task.get("base"), task.get("branch"), (table.get(n) or {}).get("base"),
                _planned_base(fdir / "tasks" / n / "0_plan.md"))
        if branch.casefold() in {str(u).casefold() for u in used if u}:
            raise Blocked(f"used by unfinished task {n}")


def _check_name(facts, branch):
    if branch.startswith("-") or "@{" in branch or facts.probe("check-ref-format", f"refs/heads/{branch}")[0]:
        raise Blocked("not a valid branch name")


def _check_not_protected(ctx, branch):
    facts = ctx["facts"]
    if ctx["git_error"]:
        raise Blocked(ctx["git_error"])
    if branch.casefold() in ctx["protected"]:
        raise Blocked("protected branch name")
    if branch.casefold() == facts.default_branch().casefold():
        raise Blocked("the repo default branch")
    remote = facts.remote_branch(branch)
    if remote and remote[1]:
        raise Blocked("protected on GitHub")
    if branch.casefold() in facts.checked_out():
        raise Blocked("checked out in a worktree")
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
    try:
        _check_name(facts, branch)
        item.sha = _tip(facts, kind, branch)
        if item.sha is None:
            item.action = "gone"
            return item
        _check_not_protected(ctx, branch)
        number, data = _merged_pr(facts, branch, task.get("pr"))
        _check_base_chain(ctx, number, data)
        if not facts.contains(data["headRefOid"], number, item.sha):
            raise Blocked(f"the branch tip is not contained in the head of PR #{number}")
        item.action = "delete"
    except Blocked as e:
        item.reason = str(e)
    return item


# the plan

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
           "protected": set(), "targets": {feature_branch}}
    try:
        base, integration = _git_names(fdir, facts)
    except Blocked as e:
        ctx["git_error"] = str(e)
        return ctx
    ctx["targets"].add(base)
    ctx["protected"] = {str(n).casefold() for n in (base, integration, "main", st.get("branch")) if n}
    return ctx


def _digest(items, settings):
    rows = sorted(json.dumps([i.task, i.kind, i.target, i.sha, i.action, i.ignored]) for i in items)
    payload = json.dumps({"items": rows, "settings": settings.public()}, sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def plan(fdir, st, settings, deps, previous=None):
    """What cleanup would do now. Reads only, apart from fetching a missing PR head. `previous` is not used yet."""
    fdir = pathlib.Path(fdir)
    try:
        config = _workspace_config(fdir)
    except ValueError as e:
        raise Refused(f"workspace config: {e}")
    if config is None:
        raise Refused(f"{fdir} is not in the features folder of a workspace")
    facts = Facts(_github_repo(config, st, deps.git), deps)
    ctx = _context(fdir, st, facts)
    kinds = [kind for kind, setting in BRANCH_KINDS if getattr(settings, setting)]
    items = [_branch_item(ctx, n, task, kind)
             for n, task in sorted(ctx["tasks"].items(), key=lambda kv: _task_order(kv[0]))
             if task.get("stage") in CLEANED_STAGES and task.get("branch")
             for kind in kinds]
    return Plan(items, list(settings.warnings), _digest(items, settings), facts.failed, list(facts.errors))


def _printable(text):
    return "".join(c if c.isprintable() else "?" for c in str(text))


def render(result):
    """The dry run as text; the last line is `hash <sha256>`."""
    lines = [f"warning: {_printable(w)}" for w in result.warnings]
    for i in result.items:
        owner = f"task {i.task}" if i.task is not None else "feature"
        parts = [i.action, owner, i.kind, i.target, (i.sha or "")[:12]]
        lines.append(_printable(" ".join(p for p in parts if p) + (f": {i.reason}" if i.reason else "")))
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


def open_log(fdir, secrets=(), auto=False):
    """log(item, result, error="") appends one line to <fdir>/cleanup.log with `secrets` redacted.

    A write failure is a warning: the deletion has happened and is still reported (AC-19)."""
    path = pathlib.Path(fdir) / "cleanup.log"

    def log(item, result, error=""):
        entry = {"ts": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                 "task": item.task, "kind": item.kind, "target": item.target, "result": result, "sha": item.sha,
                 "error": error, "auto": auto}
        entry = {k: redact(v, secrets) if isinstance(v, str) else v for k, v in entry.items()}
        try:
            with open(path, "a", encoding="utf-8") as f:
                f.write(json.dumps(entry) + "\n")
        except OSError as e:
            print(f"flowy-state: cannot write cleanup.log: {e}", file=sys.stderr)
    return log


def _delete_local_branch(item, deps):
    """(result, error) of one compare-and-delete; `update-ref` does not refuse a checked-out branch."""
    try:
        facts = Facts(None, deps)  # fresh: the plan's worktree list may be stale
        if item.target not in facts.local_heads():
            return "gone", ""
        if item.target.casefold() in facts.checked_out():
            return "skipped", "checked out in a worktree"
    except Blocked as e:
        return "failed", str(e)
    # --no-deref: a symbolic branch must not take its target with it
    rc, _, err = deps.git(["update-ref", "--no-deref", "-d", f"refs/heads/{item.target}", item.sha])
    if rc != 0:
        return "failed", f"git update-ref failed: {_first_line(err)}"
    return "deleted", ""


def execute(fdir, planned, deps, log, budget=None, auto=False):
    """Delete what `planned` allows, logging each action; returns one Result per item handled.

    `fdir` and `auto` are not used here: `log` carries both. `budget` (seconds) stops between items."""
    deadline = None if budget is None else time.monotonic() + budget
    results = []
    for item in planned.items:
        if deadline is not None and time.monotonic() >= deadline:
            break
        if item.action == "gone":
            results.append(Result(item, "gone"))
            continue
        if item.action != "delete":
            result, error = "skipped", item.reason
        elif item.kind == "local_branch":
            result, error = _delete_local_branch(item, deps)
        else:
            result, error = "skipped", f"deleting a {item.kind} is not supported yet"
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
