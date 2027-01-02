"""The merge helper of a task PR (docs/coordinator.md section 4, ADR 0084).

`run(fdir, n, pr, head, base, gh)` re-reads the PR live and merges it only when every condition still holds: the
PR is open, its head is `head` and the head the flow finished with (`tasks/<n>/.run/final-a<attempt>.head`), its
base is `base`, the recorded feature branch and not `git.base`; CI passed, no unresolved review thread, a review
decision that is not `CHANGES_REQUESTED`; the ship gate of the review rounds says `ship`. Then it marks a draft
ready and squash-merges with `--match-head-commit`. A refusal prints one line and returns 0 (it is not a failure);
a failed ready or merge sends one notification and returns 1. Right before each write the saved state, the setting
and the review evidence are checked again under the feature's `.close.lock`, held through the write; the CLI claims
the head (`merge-<pr>-<head>.claim`) before its first write, so a head is tried once on every entry path. It never writes `state.json`: the merged state comes
back as a `pr-state` input (`flowy_commands.poll`). No branch is deleted here (cleanup owns that). Every `gh` call
goes through the `gh` runner it is given (`flowy_commands.make_gh`). Standard library plus flowy modules."""
import fcntl
import json
import os
import pathlib
import re
import subprocess
import sys
import time

BIN = pathlib.Path(__file__).resolve().parent
if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))

import flowy_commands  # noqa: E402
import flowy_events  # noqa: E402
import flowy_review_ship  # noqa: E402
import flowy_statefile  # noqa: E402
import flowy_step  # noqa: E402

PollError = flowy_commands.PollError
LEVELS = ("fast", "standard", "heavy")
OUTCOMES = ("ok", "degraded", "paused", "failed")
LOCK_WAIT = 60.0  # seconds the final check waits for a running close (`.close.lock`) before it refuses


class Refused(Exception):
    """The PR is not merged now: the reason is one line."""


def default_git_base(fdir):
    """`git.base` of the feature's workspace through `flowy ws git.base`; any failure raises."""
    import flowy_config
    import flowy_github
    name, _ = flowy_config.feature_workspace(fdir)
    if not name:
        raise ValueError("the feature is in no workspace")
    r = flowy_github.run_flowy_ws(name, "git.base", timeout=20)
    value = (r.stdout or "").strip()
    if r.returncode != 0 or not value:
        raise ValueError("git.base is not readable")
    return value


def default_setting(fdir):
    """`coordinator.merge_task_prs` of the feature's workspace, read now; anything but a true bool raises."""
    import flowy_config
    fdir = pathlib.Path(fdir)
    ws = fdir.parent.parent if fdir.parent.name == "features" and (fdir.parent.parent / "flowy.yaml").is_file() else None
    value = flowy_config.get("coordinator.merge_task_prs", ws)
    if type(value) is not bool:
        raise ValueError("coordinator.merge_task_prs is not a bool")
    return value


def plan_level(fdir, n):
    """`review:` of the plan's front matter; an unreadable plan or a missing level raises Refused."""
    try:
        text = (pathlib.Path(fdir) / "tasks" / str(n) / "0_plan.md").read_text(encoding="utf-8")
    except OSError:
        raise Refused("the plan is not readable, so the review level is unknown") from None
    block = text.split("---", 2) if text.startswith("---") else []
    found = re.search(r"^review:\s*(\S+)\s*$", block[1] if len(block) > 2 else "", re.M)
    if not found or found.group(1) not in LEVELS:
        raise Refused("the plan names no known review level")
    return found.group(1)


def review_attempts(run_dir):
    """The newest attempt of each review round ({round: (path, summary)}, the order of
    `flowy_review_ship.newest_attempts`). Every summary file of every round must be readable and name a known
    outcome, so a truncated newer retry never lets an older summary stand in for it; else Refused."""
    try:
        names = sorted(os.listdir(run_dir))
    except OSError:
        raise Refused("the review evidence is not readable") from None
    best = {}
    for name in names:
        m = flowy_review_ship.ROUND.match(name)
        if not m:
            continue
        path = pathlib.Path(run_dir) / name
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            key = (path.stat().st_mtime, len(name))
        except (OSError, ValueError):
            raise Refused(f"the review summary {name} is unreadable") from None
        if not (isinstance(data, dict) and data.get("outcome") in OUTCOMES):
            raise Refused(f"the review summary {name} is malformed")
        if m.group(1) not in best or key > best[m.group(1)][0]:
            best[m.group(1)] = (key, path, data)
    return {r: (p, d) for r, (_, p, d) in best.items()}


def read_facts(fdir, n, pr, head, setting):
    """(task, repo, feature branch, finished head) from `state.json` and the head file; any problem raises Refused.
    The step rule is applied again to the saved state with the setting read now (the command may be a replay of an
    older one): opt-in, task PR, flow, stage, requests, needs, close hold, findings and the head `step` emitted
    the command for (`task.merge.head`) must all still hold."""
    try:
        state = flowy_statefile.load(fdir)
        task = state["tasks"][str(n)]
        if task.get("pr") != int(pr) or not isinstance(task.get("merge"), dict) or task["merge"].get("head") != head \
                or not isinstance(task.get("pr_state"), dict) or task["pr_state"].get("head") != head:
            raise Refused("the command is not the one the coordinator emitted for this PR and head")
        try:
            on = setting(fdir)
        except Exception as exc:  # noqa: BLE001  (an unreadable setting is no permission)
            raise Refused(f"coordinator.merge_task_prs is not readable: {flowy_events.one_line(exc)}") from None
        fresh = dict(task)
        fresh.pop("merge", None)
        fresh.pop("merge_tried", None)
        check_state = dict(state, tasks=dict(state["tasks"], **{str(n): fresh}),
                           coordinator=dict(state.get("coordinator") or {}, merge_task_prs=on))
        why = flowy_step._merge_refusal(check_state, str(n))
        if why:
            raise Refused(why)
        attempt = task.get("attempt", 0)
        head = (pathlib.Path(fdir) / "tasks" / str(n) / ".run" / f"final-a{attempt}.head").read_text(
            encoding="utf-8").strip()
        repo, branch = state.get("repo"), state.get("branch")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise Refused("the task, its state or the finished head is not readable") from None
    if not (isinstance(repo, str) and os.path.isdir(repo) and isinstance(branch, str) and branch and head):
        raise Refused("no repo, feature branch or finished head")
    return task, repo, branch, head


def accepted_digest(run_dir):
    try:
        value = json.loads((pathlib.Path(run_dir) / "review-accepted.json").read_text(encoding="utf-8")).get("digest")
    except (OSError, ValueError, AttributeError):
        return None
    return value if isinstance(value, str) and value else None


def local_facts(fdir, n, pr, head, base, setting, gate=True):
    """(repo, feature branch) when the saved state, the setting read now, the finished head and the review evidence
    all still allow the merge; raises Refused. No network: it runs again right before each write."""
    _, repo, branch, finished = read_facts(fdir, n, pr, head, setting)
    if not (head == finished and base == branch):
        raise Refused("the command no longer matches the finished head or the feature branch")
    if gate:
        ship_gate(fdir, n)
    return repo, branch


def ship_gate(fdir, n):
    run_dir = pathlib.Path(fdir) / "tasks" / str(n) / ".run"
    decision, message = flowy_review_ship.gate(plan_level(fdir, n), review_attempts(run_dir),
                                               accepted_digest(run_dir), False)
    if decision != "ship":
        raise Refused(f"the ship gate says {decision}" + (f": {message}" if message else ""))


def check(fdir, n, pr, head, base, gh, git_base, setting):
    """The live observation when every condition holds; raises Refused (or returns None for a merged PR)."""
    repo, _ = local_facts(fdir, n, pr, head, base, setting, gate=False)
    timeout = flowy_commands.gh_timeout()
    try:
        view = flowy_commands.ask(gh, ["pr", "view", str(pr), "--json", flowy_commands.VIEW_FIELDS], repo, timeout,
                                  f"gh pr view {pr}")
        obs = flowy_commands.observe(view, 0)
        if obs["state"] == "merged":
            return None
        if obs["state"] != "open":
            raise Refused(f"the PR is {obs['state']}")
        bases = []
        obs["unresolved"] = flowy_commands.unresolved_of(gh, view, repo, timeout, pr, bases)
    except PollError as exc:
        raise Refused(f"cannot read the PR: {flowy_events.one_line(exc)}") from None
    if any(b is not None and b != base for b in bases):
        raise Refused("the PR base changed during the last read")
    try:
        main = git_base(fdir)
    except Exception as exc:  # noqa: BLE001  (an unreadable git.base is a refusal)
        raise Refused(f"git.base is not readable: {flowy_events.one_line(exc)}") from None
    if not (isinstance(main, str) and main.strip()):
        raise Refused("git.base is not readable")
    if obs["head"] != head:
        raise Refused("the PR head moved")
    if obs.get("base") != base or base == main.strip():
        raise Refused("the PR base is not the feature branch, or it is git.base")
    if obs["ci"] != "passed" or obs["unresolved"] != 0:
        raise Refused(f"checks are {obs['ci']} or {obs['unresolved']} review thread(s) are open")
    if not isinstance(obs.get("review"), str) or obs["review"] == "CHANGES_REQUESTED":
        raise Refused("the review decision is missing or asks for changes")
    if "draft" not in obs:
        raise Refused("the draft flag is missing")
    ship_gate(fdir, n)
    return obs


class close_lock:
    """The feature's `.close.lock` (the one `flowy-state close` holds from its hold to its close), so a close and
    the final check plus write of a merge never interleave. Waiting longer than LOCK_WAIT is a refusal."""

    def __init__(self, fdir):
        self.path = pathlib.Path(fdir) / ".close.lock"

    def __enter__(self):
        try:
            self.file = open(self.path, "w")
        except OSError as exc:
            raise Refused(f"cannot open the close lock: {flowy_events.one_line(exc)}") from None
        deadline = time.monotonic() + LOCK_WAIT
        while True:
            try:
                fcntl.flock(self.file, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    self.file.close()
                    raise Refused("a close of the feature holds the close lock") from None
                time.sleep(0.05)
            except OSError as exc:
                self.file.close()
                raise Refused(f"cannot take the close lock: {flowy_events.one_line(exc)}") from None

    def __exit__(self, *exc):
        self.file.close()
        return False


def claim_path(fdir, n, pr, head):
    return pathlib.Path(fdir) / "tasks" / str(n) / ".run" / f"merge-{int(pr)}-{head}.claim"


def claim_head(fdir, n, pr, head):
    """Take the one write attempt of this PR head (`merge-<pr>-<head>.claim`, exclusive create); a claim that
    exists (an earlier ready or merge, even a failed one, or one running now) is a refusal."""
    def claim():
        try:
            os.close(os.open(claim_path(fdir, n, pr, head), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
        except FileExistsError:
            raise Refused(f"a ready or merge of PR #{pr} at {head} was already tried") from None
        except OSError as exc:
            raise Refused(f"cannot claim the merge of {head}: {flowy_events.one_line(exc)}") from None
    return claim


def fail_reason(gh, args, repo, timeout):
    """None when `gh args` worked, else the reason on one line."""
    try:
        code, _, err = gh(args, repo, timeout)
    except subprocess.TimeoutExpired:
        return f"timed out after {timeout:g}s"
    except (PollError, OSError) as exc:
        return flowy_events.one_line(exc) or type(exc).__name__
    if code == 0:
        return None
    return flowy_events.one_line((err or "").strip().splitlines()[:1]) or f"exit {code}"


def run(fdir, n, pr, head, base, gh, git_base=None, notify=None, setting=None, claim=None):
    """Re-check the PR live, mark it ready and squash-merge it. Returns the exit code (0 done or refused, 1 failed).
    Before each remote write the live PR is read again, then, under the feature's close lock, the saved state, the
    setting, the finished head and the review evidence are checked once more and the write runs while the lock is
    held, so a close, a need or the setting turned off during the slow reads wins. `claim` (the CLI passes
    `claim_head`) is called before the first write: one ready/merge attempt per head for every entry path.
    `--match-head-commit` guards the head; a base changed between the last read and the merge is the one race `gh`
    cannot close. A refusal after a `gh pr ready` that worked is notified (the PR is left ready, not merged)."""
    fdir, n = pathlib.Path(fdir), str(n)
    try:
        pr = int(pr)  # one canonical selector for gh, the claim and the state check
    except (TypeError, ValueError):
        print(f"merge-pr: task {n}: not merged: the PR number {pr!r} is not a number")
        return 0
    if pr <= 0:
        print(f"merge-pr: task {n}: not merged: the PR number {pr} is not valid")
        return 0
    args = (fdir, n, pr, head, base, gh, git_base or default_git_base, setting or default_setting)
    merge = ["pr", "merge", str(pr), "--squash", "--match-head-commit", head]

    def send(title, body):
        sender = notify
        if sender is None:
            import flowy_notify
            sender = flowy_notify.send
        sender(fdir, [(title, body)])

    readied = False
    claimed = False
    while True:
        try:
            obs = check(*args)
            if obs is None:
                print(f"merge-pr: task {n}: already merged")
                return 0
            what, cmd = ("ready", ["pr", "ready", str(pr)]) if obs["draft"] and not readied else ("merge", merge)
            with close_lock(fdir):
                repo, _ = local_facts(fdir, n, pr, head, base, args[-1])
                if not claimed and claim is not None:
                    claim()
                claimed = True
                why = fail_reason(gh, cmd, repo, flowy_commands.gh_timeout())
        except Refused as exc:
            reason = flowy_events.one_line(exc)
            print(f"merge-pr: task {n}: not merged: {reason}")
            if readied:
                send(f"task {n}: PR #{pr} is ready but not merged", reason)
            return 0
        if why is not None:
            send(f"task {n}: merge of PR #{pr} failed", f"gh pr {what}: {why}")
            print(f"merge-pr: task {n}: gh pr {what} failed: {why}", file=sys.stderr)
            return 1
        if what == "merge":
            break
        readied = True
    print(f"merge-pr: task {n}: PR #{pr} merged")
    try:
        flowy_commands.poll(fdir, n, pr, gh)
    except PollError as exc:
        print(f"merge-pr: task {n}: the merged state is left to the next poll: {flowy_events.one_line(exc)}")
    return 0
