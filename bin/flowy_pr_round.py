"""PR round checks and preparation shared by the tick and the coordinator (ADR 0041, ADR 0026)."""
import json
import os
import pathlib
import re
import subprocess
import uuid

import flowy_events
import flowy_schedule
import flowy_statefile
from flowy_actions import ActionError, alive, state_lock, write_atomic
from flowy_events import one_line


class RoundError(Exception):
    def __init__(self, message, code=1):
        super().__init__(message)
        self.code = code


read_state = flowy_statefile.load


ONLY_RE = re.compile(r"C[0-9]+(,C[0-9]+)*")
ROUND_FILE = re.compile(r"round-[0-9]+\.md")
GIT_TIMEOUT = 120


def round_items(task_dir, only, pr=None, ci=False):
    """(round number, item ids) of the next PR round of the task folder; raises RoundError to refuse.

    The ids are those of `--only` (checked against the items of pr/comments.json: `C<k>` is the k-th item, as
    `flowy-pr-comments` numbers them), else all of them. The round is 1 + the round files. pr/comments.json must be a
    complete read of the pull request `pr` (when given) that is not older than the last round file."""
    folder = pathlib.Path(task_dir) / "pr"
    path = folder / "comments.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        modified = path.stat().st_mtime
    except FileNotFoundError:
        raise RoundError(f"no pr/comments.json in {task_dir}: run flowy-pr-comments first") from None
    except (OSError, ValueError) as exc:
        raise RoundError(f"pr/comments.json is not readable ({exc}): run flowy-pr-comments again") from None
    items = data.get("items") if isinstance(data, dict) else None
    if not isinstance(data, dict) or data.get("complete") is not True or not isinstance(items, list):
        raise RoundError("pr/comments.json is an incomplete read: run flowy-pr-comments again")
    if pr is not None and str(data.get("pr")) != str(pr):
        raise RoundError(f"pr/comments.json is of PR {data.get('pr')}, the task has PR {pr}: "
                        "run flowy-pr-comments again")
    if not items:
        raise RoundError("pr/comments.json has no open items: nothing to fix")
    rounds = [p for p in folder.iterdir() if ROUND_FILE.fullmatch(p.name) and p.is_file()]
    try:
        if rounds and max(p.stat().st_mtime for p in rounds) > modified:
            raise RoundError("pr/comments.json is older than the last round file: run flowy-pr-comments again")
    except OSError as exc:
        raise RoundError(f"pr/ cannot be read: {exc}") from None
    if only is None:
        ids = [f"C{k}" for k in range(1, len(items) + 1)]
    else:
        if not ONLY_RE.fullmatch(only):
            raise RoundError("--only must be comma separated ids like C1,C3")
        ids = only.split(",")
        missing = [i for i in ids if not 1 <= int(i[1:]) <= len(items)]
        if missing:
            raise RoundError(f"--only: no such item {', '.join(missing)} (pr/comments.json has {len(items)})")
    return 1 + len(rounds), ids


def git_in(worktree, *args):
    try:
        return subprocess.run(["git", "-C", str(worktree), *args], capture_output=True, text=True,
                              timeout=GIT_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RoundError(f"git {args[0]} in {worktree}: {exc}") from None


def update_worktree(worktree, branch):
    """Fast-forward the clean worktree to origin/<branch>; raises RoundError to refuse, with HEAD unchanged."""
    if not worktree or not os.path.isdir(worktree):
        raise RoundError(f"the worktree is missing: {worktree}")
    if not branch or branch.startswith("-"):
        raise RoundError(f"the branch of the task is not usable: {branch!r}")
    head = git_in(worktree, "rev-parse", "--abbrev-ref", "HEAD")
    if head.returncode or head.stdout.strip() != branch:
        raise RoundError(f"the worktree {worktree} is not on branch {branch}")
    dirty = git_in(worktree, "status", "--porcelain", "-uall")
    if dirty.returncode:
        raise RoundError(f"git status in {worktree}: {one_line(dirty.stderr)}")
    if dirty.stdout.strip():
        files = ", ".join(line[3:] for line in dirty.stdout.splitlines()[:5])
        raise RoundError(f"the worktree {worktree} has uncommitted changes: {files}")
    fetch = git_in(worktree, "fetch", "origin")  # the base too: the checks of the round read it
    if fetch.returncode:
        raise RoundError(f"git fetch origin failed: {one_line(fetch.stderr)}")
    merge = git_in(worktree, "merge", "--ff-only", "--no-overwrite-ignore", f"refs/remotes/origin/{branch}")
    if merge.returncode:
        raise RoundError(f"the worktree {worktree} cannot fast-forward to origin/{branch}: {one_line(merge.stderr)}")


def check_agent():
    if os.environ.get("FLOWY_RESULT"):
        raise RoundError("FLOWY_RESULT is set: a PR round is started by the developer, not by an agent")


def check_round(fdir, n, engine="tick"):
    """Refuse a PR round that must not run; returns (task, the replies of pr/replies.json or None). Reads only."""
    check_agent()
    task = read_state(fdir).get("tasks", {}).get(n)
    if task is None:
        raise RoundError(f"task {n} is not registered")
    if task.get("stage") in ("merged", "released"):
        raise RoundError(f"task {n} is {task['stage']}: a round would push to a merged branch; "
                        f"run /flowy-pr-fixer {task.get('pr') or '<pr>'} to plan a follow-up task")
    if task.get("stage") == "closed":
        raise RoundError(f"task {n} is closed")
    if task.get("stage") == "failed" and flowy_schedule.CLOSED_NOTE_RE.fullmatch(str(task.get("note") or "")):
        raise RoundError(f"task {n} is closed: its pull request was closed unmerged")
    if not flowy_schedule.is_tick_task(task, "model"):
        raise RoundError(f"task {n} is not a tick task: a PR round runs on the tick")
    flow = flowy_events.active_flow(task)
    if flow is None:
        raise RoundError(f"task {n} has no active flow")
    if flow.get("step") != "done":
        raise RoundError(f"the flow of task {n} is {flow.get('step')}, not done")
    if not flow.get("pr"):
        raise RoundError(f"the flow of task {n} has no pull request")
    try:
        with state_lock(fdir):  # claims are made under this lock
            busy = alive(fdir / "tasks" / n)
    except ActionError as exc:
        raise RoundError(f"the state lock: {exc}") from None
    if busy:
        raise RoundError(f"action {busy} still has a live launcher or process: run recover first")
    replies = fdir / "tasks" / n / "pr" / "replies.json"
    try:
        rows = json.loads(replies.read_text(encoding="utf-8"))
        if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows):
            raise ValueError("not a list of replies")
    except FileNotFoundError:
        rows = None
    except (OSError, ValueError) as exc:
        raise RoundError(f"pr/replies.json is not readable: {exc}") from None
    return task, rows


def failed_checks(pr, repo=None, cwd=None):
    """Names of the failed checks of the pull request (stub)."""
    return []


def round_request(fdir, state, n, raw, gh=None):
    """The completed pr_round of a request (stub)."""
    return {}


def prepare_round(fdir, n, task, flow):
    """Prepare the worktree and the replies of a round (stub)."""
    return None
