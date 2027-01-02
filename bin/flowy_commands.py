"""Run the commands that `flowy_step.step` returns (docs/coordinator.md section 4).

The loop of bin/flowy-coordinator saves the state first and calls `run_all` afterwards. Every command is safe to
repeat, because the outbox is run again after a crash. No command waits for an agent, a check, git or the network:
every external start is "Popen and forget" through a `Runner` (the wrapper `bin/flowy-exec` detaches itself and
reports through the inbox). Tests pass a fake runner.

  launch    write <task>/.run/specs/<action>.launch.json (the command plus `argv` and `cwd`: the shim
            `flowy-coordinator agent`, which builds the spec inside the wrapper) and start
            `flowy-exec run <feature dir> <that file>`. The wrapper claims the action exclusively, so a second launch of
            the same action does nothing. A spec that the shim cannot build ends in `agent-exited` from the wrapper. When
            the launch file cannot be written or the wrapper cannot be started, the loop writes the `result` input itself
            (`step-failed`; `agent-exited` for a decider, which has no `step-failed`) with the id the wrapper would have
            used, and does not stop.
  stop      start `flowy-exec stop <feature dir> <task> <action>`.
  outcome   write outcome/<input>.json by rename; the same content twice is fine.
  notify    the need is already in state.json: one line in the log, then start
            `python -I flowy_commands.py notify <feature dir> <title> <body>` and forget it (one desktop or agterm
            notification through `flowy_notify.send`, as `flowy-state` sends for a new need; `FLOWY_NOTIFY=off`
            starts nothing); the log line stays.
  poll-pr   start `python -I flowy_commands.py poll-pr <feature dir> <task> <pr>` and forget it. The helper runs
            `gh` with a time limit and writes one `pr-state` input; on any failure it writes nothing, logs one line and
            exits 1, and the next poll retries (docs/coordinator.md section 4).
  merge-pr  start `python -I flowy_commands.py merge-pr <feature dir> <task> <pr> <head> <base>` (bin/flowy_merge.py)
            and forget it: it re-checks the PR live, marks it ready and squash-merges it (`coordinator.merge_task_prs`,
            ADR 0084); a failure is one notification, and the merged state arrives as a `pr-state` input.
  need-session   start `python -I flowy_commands.py need-session <feature dir> <task> <need> <since> <timeout>` and
            forget it: one read-only orchestrator session for one stop raise (bin/flowy_need.py); it writes one
            `need-result` input.
  feature-pr   the same for `flowy_commands.py feature-pr <feature dir>`, which runs bin/flowy-feature-pr.
  cleanup   `what: session`: inside agterm, start `python -I flowy_commands.py close-session <feature dir> <task>` and
            forget it; the helper closes the companions of wrappers that are gone and the task session once none of
            its actions is alive (a failed close is a line in the task's tick.log; a session that is gone is a no-op).
            Outside agterm it does nothing. `what: worktree` is not implemented yet (task 10): one line in the log.
            `what: merged`: with `cleanup.auto` true, run `flowy-state <feature> cleanup --auto` in a background helper
            (`flowy_commands.py cleanup <feature dir>`, whose child has no agent-session variables) once no
            `close-session` or `cleanup` helper runs; with `cleanup.auto` false nothing starts. It never raises and
            never blocks.
  wrapup    `flowy_commands.py wrapup <feature dir> <signature> <attempt>` (bin/flowy_wrapup.py): the model-free
            end of a feature whose tasks are all merged; it waits for the `feature-pr`, `cleanup` and `close-session`
            helpers and writes one `wrapup` state-change input.

An unknown command type is logged and dropped as well. A command that raises is logged and counts as run. Standard library only."""
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import re
import signal
import subprocess
import sys
import threading
import time

BIN = pathlib.Path(__file__).resolve().parent
if str(BIN) not in sys.path:  # `python -I flowy_commands.py ...` (the background helpers) has no script folder on it
    sys.path.insert(0, str(BIN))

import flowy_events  # noqa: E402
import flowy_inbox  # noqa: E402
import flowy_store  # noqa: E402
import flowy_statefile  # noqa: E402

NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")  # the names flowy-exec accepts for a task and an action
EXEC = BIN / "flowy-exec"
HEAD_RE = re.compile(r"[0-9a-f]{7,64}")
BASE_RE = re.compile(r"[^\s]{1,200}")


def helper_of(argv):
    """`poll-pr`, `merge-pr`, `feature-pr`, `close-session`, `need-session`, `cleanup`, `wrapup` or `notify` when argv starts a helper of this file (`python -I flowy_commands.py <name> ...`)."""
    argv = [str(a) for a in argv]
    return argv[3] if len(argv) > 3 and argv[2].endswith("flowy_commands.py") else None


class Runner:
    """Starts a process and does not wait for it. Finished children are reaped by `reap`, never waited for."""

    def __init__(self):
        self.children = []
        self.helpers = []  # (Popen, helper name) of the processes of flowy_commands.py

    def start(self, argv, cwd=None, log=None):
        """Start `argv` in its own session, stdin closed, output appended to `log`. Returns the pid."""
        out = open(log, "ab") if log else subprocess.DEVNULL
        try:
            child = subprocess.Popen([str(a) for a in argv], stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                     cwd=cwd, start_new_session=True)
        finally:
            if log:
                out.close()
        self.children.append(child)
        if helper_of(argv) not in (None, "notify"):  # a notification gives no inbox result: it never keeps the loop busy
            self.helpers.append((child, helper_of(argv)))
        return child.pid

    def reap(self):
        self.children = [c for c in self.children if c.poll() is None]
        self.helpers = [(c, name) for c, name in self.helpers if c.poll() is None]

    def in_flight(self, name=None):
        """How many background helpers (`poll-pr`, `feature-pr`; just `name` when given) have not exited yet. The
        loop stays busy while one runs: its result arrives through the inbox (bounded by the gh time limits)."""
        return sum(1 for c, helper in self.helpers if name in (None, helper) and c.poll() is None)


def now_iso():
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def load_action():
    """bin/flowy-action as a module (it has no .py name)."""
    loader = importlib.machinery.SourceFileLoader("flowy_action_script", str(BIN / "flowy-action"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def build_launch(fdir, n, action, flow, log=None):
    """{argv, cwd} for the wrapper to run for one open action. The loop builds nothing and runs no process here.

    The argv is always the shim `flowy-coordinator agent <feature dir> <task> <action>`: inside the wrapper (so the
    loop never waits for config reads, yq or git) it builds the spec with flowy_tick_spec and replaces itself with the
    script argv or the agent. A spec that cannot be built makes the shim exit non-zero with a message in the action's
    output.log, and the wrapper reports `agent-exited` with that code.
    Tests only: FLOWY_TEST=1 and FLOWY_COORDINATOR_AGENT=<script> run `<script> <kind> <task> <action>` instead,
    and only for a script inside the feature folder (else it is ignored and logged)."""
    fake = os.environ.get("FLOWY_COORDINATOR_AGENT") if os.environ.get("FLOWY_TEST") == "1" else None
    if fake:
        try:
            inside = pathlib.Path(fake).resolve().is_relative_to(pathlib.Path(fdir).resolve())
        except (OSError, ValueError):
            inside = False
        if inside:
            return {"argv": [sys.executable, fake, action["kind"], str(n), action["id"]], "cwd": str(fdir)}
        if log:
            log(f"FLOWY_COORDINATOR_AGENT {fake} is not inside the feature folder: ignored")
    return {"argv": [sys.executable, "-I", str(BIN / "flowy-coordinator"), "agent", str(fdir), str(n), action["id"]],
            "cwd": str(fdir)}


EXIT_SPEC = 3


def prepare_agent(fdir, n, action_id):
    """Inside the wrapper: build the spec of the open action and return (argv, env, cwd) of what to run. A script kind
    runs its own argv; an agent kind gets its brief written and its launch line built (headless; a terminal session is
    task 8). Raises when the action is not open or the spec cannot be built. Also here: the worktree of a retried
    shipped task is brought to the branch head once per attempt, and a `pr-fix` round is prepared once per round
    (flowy_pr_round.prepare_round); a preparation failure or an agy fixer inside agterm is a RoundError."""
    fdir = pathlib.Path(fdir)
    state = flowy_statefile.load(fdir)
    flow = state["tasks"][n]["flow"]
    entry = next(a for a in flow["open"] if a["id"] == action_id)
    import flowy_tick_spec  # heavy: only inside the wrapper
    path = state["tasks"][n].get("worktree")
    if entry.get("kind") != "branch" and flowy_statefile.adopted(fdir) \
            and not (path and os.path.isdir(os.path.expanduser(path))):
        flowy_tick_spec.ensure_worktree(fdir, n)  # ValueError: exec_agent ends with the line
        state = flowy_statefile.load(fdir)
        flow = state["tasks"][n]["flow"]
        entry = next(a for a in flow["open"] if a["id"] == action_id)
    import flowy_actions
    import flowy_pr_round
    task = state["tasks"][n]
    marker = fdir / "tasks" / n / ".run" / f"continue-a{flow.get('attempt')}"
    if (flow.get("pr") and not flow.get("pr_round") and (flow.get("attempt") or 0) >= 2
            and entry.get("kind") != "branch" and not marker.exists()):
        try:
            _, note = flowy_tick_spec.ensure_worktree(fdir, n)
            if note:  # a failed fetch keeps the stale checkout: not synchronized
                raise ValueError(note)
            marker.parent.mkdir(parents=True, exist_ok=True)
            marker.write_text("", encoding="utf-8")
        except (ValueError, OSError) as exc:
            raise flowy_pr_round.RoundError(f"the worktree is not at the branch head: {exc}") from None
        state = flowy_statefile.load(fdir)
        task = state["tasks"][n]
        flow = task["flow"]
        entry = next(a for a in flow["open"] if a["id"] == action_id)
    if entry.get("kind") == "pr-fix":
        flowy_pr_round.prepare_round(fdir, n, task, flow)
    try:
        spec = flowy_tick_spec.build_spec(fdir, n, entry, flow, agterm=flowy_actions.agterm_inside())
    except ValueError as exc:
        if entry.get("kind") == "pr-fix":
            raise flowy_pr_round.RoundError(str(exc)) from None
        raise
    if entry.get("kind") == "final":
        record_head(fdir, n, flow.get("attempt"), task.get("worktree") or spec.get("cwd"))
    if "argv" in spec:
        return spec["argv"], dict(os.environ), spec["cwd"]
    action = load_action()
    spec = action.load_spec(fdir / "tasks" / n / ".run" / "specs" / f"{action_id}.json")
    folder = pathlib.Path(os.environ["FLOWY_RESULT"]).parent
    spawn = json.loads((folder / "claim.json").read_text())["spawn"]
    held = {"folder": folder, "action": {"kind": spec["kind"], "id": action_id}, "spawn": spawn}
    env = action.prepare(fdir, n, held, spec)
    argv, session = action.launch_line(held, spec, env, True)
    action.ledger(fdir, n, held, spec, session, False)
    return argv, env, spec["cwd"]


def worktree_head(path):
    """The commit sha at HEAD of the worktree `path`, or None (any error)."""
    try:
        r = subprocess.run(["git", "-C", os.path.expanduser(str(path)), "rev-parse", "--verify", "HEAD"],
                           capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    sha = r.stdout.strip()
    return sha if r.returncode == 0 and re.fullmatch(r"[0-9a-f]{7,64}", sha) else None


def record_head(fdir, n, attempt, path):
    """Write `tasks/<n>/.run/final-a<attempt>.head`: the head the flow finishes with (the final step commits nothing).
    Without a readable head a stale file is removed. Never raises."""
    target = pathlib.Path(fdir) / "tasks" / n / ".run" / f"final-a{attempt}.head"
    try:
        sha = worktree_head(path) if path else None
        if sha is None:
            target.unlink(missing_ok=True)
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        tmp.write_text(sha + "\n", encoding="utf-8")
        os.replace(tmp, target)
    except OSError:
        pass


def exec_agent(fdir, n, action_id):
    """Replace this process with the action's command. Does not return; exits EXIT_SPEC with a message on failure."""
    import flowy_pr_round
    try:
        argv, env, cwd = prepare_agent(fdir, n, action_id)
        os.chdir(cwd)
        os.execvpe(argv[0], argv, env)
    except flowy_pr_round.RoundError as exc:  # the round cannot start: the task is blocked with the reason
        line = flowy_events.one_line(exc)
        try:
            with open(os.environ["FLOWY_RESULT"], "w", encoding="utf-8") as f:
                json.dump({"type": "blocked", "data": {"text": line, "cause": "prepare"}}, f)
        except (KeyError, OSError):
            pass
        print(f"flowy-coordinator: cannot start action {action_id}: RoundError: {line}", file=sys.stderr)
        sys.exit(EXIT_SPEC)
    except Exception as exc:  # whatever fails, the wrapper must see a clear non-zero end
        print(f"flowy-coordinator: cannot start action {action_id}: {type(exc).__name__}: "
              f"{flowy_events.one_line(exc)}", file=sys.stderr)
        sys.exit(EXIT_SPEC)


class Context:
    """What the commands need: the feature folder, a runner, a spec builder, a clock and a log."""

    def __init__(self, fdir, runner=None, build=None, now=None, log=None):
        self.fdir = pathlib.Path(fdir)
        self.runner = runner or Runner()
        self.build = build or (lambda fdir, n, action, flow: build_launch(fdir, n, action, flow, log=self.log))
        self.now = now or now_iso
        self._log = log
        self.pr_signature = None
        self.pr_pending = None
        self.deferred = {}  # helper name -> (log, argv tail): started by `start_pending_helpers` once nothing blocks it
        self.wrapup = True

    def log(self, text):
        line = f"{self.now()} flowy-coordinator: {flowy_events.one_line(text)}"
        if self._log is not None:
            self._log(line)
            return
        try:
            with open(self.fdir / "coordinator.log", "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError:
            pass


def run_dir(ctx, n):
    return ctx.fdir / "tasks" / str(n) / ".run"


def start_exec(ctx, n, *args):
    run_dir(ctx, n).mkdir(parents=True, exist_ok=True)
    ctx.runner.start([sys.executable, "-I", EXEC, *args], cwd=str(ctx.fdir), log=str(run_dir(ctx, n) / "exec.log"))


def report_failure(cmd, ctx, why):
    """Hand the loop's own `result` input over for an action that cannot be started, under the id the wrapper uses.
    Never raises: when even that cannot be written the failure is only logged (the action's timeout ends it)."""
    text = flowy_events.one_line(why) or "the action could not be started"
    try:
        if cmd.get("kind") == "decider":  # a decider has no step-failed
            type_, data = "agent-exited", {"code": -1, "rejected": text}
        else:
            type_, data = "step-failed", {"text": text}
        task, attempt, action = cmd["task"], cmd["attempt"], cmd["action"]
        event = {"v": flowy_inbox.VERSION, "id": flowy_events.action_event_id(task, attempt, action, "result"),
                 "type": "result", "feature": ctx.fdir.name, "task": task, "attempt": attempt, "ts": ctx.now(),
                 "data": {"action": action, "type": type_, "data": data}}
        try:
            flowy_inbox.write(ctx.fdir / "inbox", event)
        except flowy_inbox.InboxError:  # the same id is there already (the same failure on a repeat), or it is invalid
            inbox = ctx.fdir / "inbox"
            if not any(flowy_inbox.id_of(name) == event["id"] for name in os.listdir(inbox)):
                raise
    except (flowy_inbox.InboxError, OSError, KeyError, TypeError, AttributeError) as exc:
        ctx.log(f"launch {cmd.get('action') if isinstance(cmd, dict) else cmd}: {text} (not reported: {exc})")
        return
    ctx.log(f"launch {action}: {text}")


def launch(cmd, ctx, state):
    n, action_id = str(cmd["task"]), cmd["action"]
    task = (state.get("tasks") or {}).get(n) or {}
    flow = task.get("flow") or {}
    entry = next((a for a in flow.get("open") or [] if isinstance(a, dict) and a.get("id") == action_id), None)
    if entry is None:  # closed since the command was saved: nothing to start
        ctx.log(f"launch {action_id}: not open, skipped")
        return
    try:
        if not (NAME_RE.fullmatch(n) and NAME_RE.fullmatch(action_id)):
            raise ValueError("task or action is not a valid name")
        built = ctx.build(ctx.fdir, n, entry, flow)
        argv = built.get("argv")
        if not (isinstance(argv, list) and argv and all(isinstance(a, str) and a for a in argv)):
            raise ValueError("the launch has no argv")
        body = dict(cmd, argv=argv)
        if built.get("cwd"):
            body["cwd"] = built["cwd"]
        path = run_dir(ctx, n) / "specs" / f"{action_id}.launch.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        flowy_store.write_durable(path, (json.dumps(body, ensure_ascii=False, indent=2) + "\n").encode())
        start_exec(ctx, n, "run", str(ctx.fdir), str(path))
    except (ValueError, OSError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        report_failure(cmd, ctx, exc)


def stop(cmd, ctx, state):
    n, action_id = str(cmd["task"]), cmd["action"]
    if not (NAME_RE.fullmatch(n) and NAME_RE.fullmatch(action_id)):
        ctx.log(f"stop {action_id}: not a valid name, skipped")
        return
    try:
        start_exec(ctx, n, "stop", str(ctx.fdir), n, action_id)
    except OSError as exc:
        ctx.log(f"stop {action_id}: cannot start flowy-exec: {exc}")


def outcome(cmd, ctx, state):
    name = cmd.get("input")
    if not (isinstance(name, str) and flowy_events.ID_RE.fullmatch(name)):
        ctx.log("outcome: the input id is not valid, skipped")
        return
    body = {"ok": bool(cmd.get("ok"))}
    if not body["ok"]:
        body["reason"] = flowy_events.one_line(cmd.get("reason") or "refused")
    elif isinstance(cmd.get("value"), str):
        body["value"] = flowy_events.one_line(cmd["value"])  # what the caller prints (a new request id)
    folder = ctx.fdir / "outcome"
    folder.mkdir(exist_ok=True)
    flowy_store.write_durable(folder / f"{name}.json", (json.dumps(body, sort_keys=True) + "\n").encode())


def notify(cmd, ctx, state):
    need = cmd.get("need")
    need = need if isinstance(need, dict) else {}
    ctx.log(f"notify {need.get('id')}: {need.get('text')}")
    if isinstance(need.get("id"), str) and os.environ.get("FLOWY_NOTIFY") != "off":
        title = cmd.get("title") or f"{state.get('feature')} needs you"
        body = str(need.get("text") or need["id"])[:200]
        # a wrap-up notice carries a delivery key: the detached sender sends it once, also when a replayed outbox
        # (after a crash) starts the helper again
        key = [delivery_key(cmd)] if str(need["id"]).startswith("wrapup-") else []
        try:
            start_helper(ctx, ctx.fdir / "notify.log", "notify", str(ctx.fdir), title, body, *key)
        except OSError as exc:
            ctx.log(f"notify {cmd.get('id')}: cannot start the helper: {exc}")


def delivery_key(cmd):
    """The stable key of one notification: the same for a command replayed from the saved outbox."""
    return hashlib.sha1(str(cmd.get("id")).encode()).hexdigest()[:16]


def send_once(fdir, title, body, key):
    """The notify helper with a delivery key: send unless `.run/notified-<key>` says it was sent, and write that
    marker only after the notifier confirmed the send (a failed or interrupted send is sent again by a replay).
    The check, the send and the marker are done under an flock on `.run/notified-<key>.lock`, so two helpers of
    one key (a replayed outbox while the first still runs) never both send."""
    import fcntl
    import flowy_notify
    fdir = pathlib.Path(fdir)
    run_dir = fdir / ".run"
    marker = run_dir / f"notified-{key}"
    run_dir.mkdir(parents=True, exist_ok=True)
    fd = os.open(run_dir / f"notified-{key}.lock", os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        if marker.exists():
            return "already sent"
        if os.environ.get("FLOWY_NOTIFY") == "off":
            return "not sent: FLOWY_NOTIFY is off"
        deliver = flowy_notify._agterm if flowy_notify.runtime(fdir) == "agterm" else flowy_notify._desktop
        why = deliver(title, body)
        if why:
            return f"not sent: {flowy_events.one_line(why)}"
        try:
            marker.touch()
        except OSError as exc:
            return f"sent (marker not written: {flowy_events.one_line(exc)})"
        return "sent"
    finally:
        os.close(fd)  # releases the lock


class PollError(Exception):
    """A gh read or the feature PR run failed: nothing is written, the next poll retries."""


# --- the PR state (pure): gh JSON -> observation -> input

PR_STATES = {"OPEN": "open", "MERGED": "merged", "CLOSED": "closed"}
OK_CONCLUSIONS = ("SUCCESS", "NEUTRAL", "SKIPPED")
RUN_RE = re.compile(r"/actions/runs/([0-9]+)")
PR_URL_RE = re.compile(r"https://([^/\s]+)/([^/\s]+)/([^/\s]+)/pull/([0-9]+)")
VIEW_FIELDS = "state,mergedAt,headRefOid,updatedAt,url,statusCheckRollup,baseRefName,isDraft,reviewDecision"
THREADS_QUERY = ("query($o:String!,$n:String!,$p:Int!,$c:String){repository(owner:$o,name:$n){pullRequest(number:$p){"
                 "baseRefName reviewThreads(first:100,after:$c){pageInfo{hasNextPage endCursor} nodes{isResolved}}}}}")


def ci_of(rollup):
    """(ci, run) of a `statusCheckRollup`: ci is pending, passed, failed or none (any pending check wins, then any
    check that did not succeed); run names the latest check run (its Actions run id and start time), so a rerun on
    the same head is a different observation."""
    if not isinstance(rollup, list) or not all(isinstance(c, dict) for c in rollup):
        raise PollError("statusCheckRollup is not a list of checks")
    if not rollup:
        return "none", ""
    pending = failed = False
    latest = None
    for check in rollup:
        if check.get("__typename") == "StatusContext" or "context" in check:
            state = check.get("state")
            pending |= state in ("PENDING", "EXPECTED")
            failed |= state not in ("PENDING", "EXPECTED", "SUCCESS")
            continue
        if check.get("status") != "COMPLETED":
            pending = True
        elif check.get("conclusion") not in OK_CONCLUSIONS:
            failed = True
        if latest is None or str(check.get("startedAt") or "") >= str(latest.get("startedAt") or ""):
            latest = check
    run = ""
    if latest is not None:
        found = RUN_RE.search(str(latest.get("detailsUrl") or ""))
        run = f"{found.group(1) if found else latest.get('name')}@{latest.get('startedAt')}"
    return ("pending" if pending else "failed" if failed else "passed"), run


def observe(view, unresolved):
    """What one `gh pr view --json` answer says: {state, head, ci, unresolved} (the input's data, without `pr`) plus
    `updated` and `run`, which only go into the id."""
    if not isinstance(view, dict):
        raise PollError("gh pr view did not answer with an object")
    state = "merged" if view.get("mergedAt") or view.get("state") == "MERGED" else PR_STATES.get(view.get("state"))
    head = view.get("headRefOid")
    if state is None or not (isinstance(head, str) and head):
        raise PollError("gh pr view: no usable state or head")
    ci, run = ci_of(view.get("statusCheckRollup", []))
    obs = {"state": state, "head": head, "ci": ci, "unresolved": unresolved,
           "updated": str(view.get("updatedAt") or ""), "run": run}
    if isinstance(view.get("baseRefName"), str) and view["baseRefName"]:
        obs["base"] = view["baseRefName"]
    if type(view.get("isDraft")) is bool:
        obs["draft"] = view["isDraft"]
    if isinstance(view.get("reviewDecision"), str):
        obs["review"] = view["reviewDecision"]
    return obs


def obs_id(task, pr, obs):
    """`pr-<task>-<pr>-<obs>` of docs/coordinator.md section 2."""
    parts = [obs["head"], obs["state"], obs["ci"], obs["unresolved"], obs["updated"], obs["run"]]
    parts += [obs[k] for k in ("base", "draft", "review") if k in obs]  # an old observation keeps its id
    digest = hashlib.sha256(json.dumps(parts, separators=(",", ":")).encode()).hexdigest()[:16]
    return f"pr-{task}-{pr}-{digest}"


def pr_input(feature, task, attempt, pr, obs, ts):
    data = {"pr": pr, **{k: obs[k] for k in ("state", "head", "ci", "unresolved", "base", "draft", "review") if k in obs}}
    return {"v": flowy_inbox.VERSION, "id": obs_id(task, pr, obs), "type": "pr-state", "feature": feature,
            "task": str(task), "attempt": attempt, "ts": ts, "data": data}


MAX_PAGES = 10


def threads_page(answer):
    """(unresolved count of this page, the cursor of the next page or None) of an answer to THREADS_QUERY."""
    try:
        if answer.get("errors"):
            raise PollError("graphql: " + flowy_events.one_line(answer["errors"]))
        box = answer["data"]["repository"]["pullRequest"]["reviewThreads"]
        count = sum(1 for t in box["nodes"] if not t["isResolved"])
        more, cursor = box["pageInfo"]["hasNextPage"], box["pageInfo"].get("endCursor")
    except (KeyError, TypeError, AttributeError):
        raise PollError("graphql: the review threads are not in the answer") from None
    if more and not (isinstance(cursor, str) and cursor):
        raise PollError("graphql: a next page without a cursor")
    return count, (cursor if more else None)


def count_unresolved(fetch, max_pages=MAX_PAGES):
    """The unresolved review threads over the pages: `fetch(cursor)` returns the answer for the page after `cursor`
    (None for the first). More than `max_pages` pages is a failure, not a guess."""
    total, cursor = 0, None
    for _ in range(max_pages):
        count, cursor = threads_page(fetch(cursor))
        total += count
        if cursor is None:
            return total
    raise PollError(f"more than {max_pages} pages of review threads")


# --- the background actions (they run in their own process, `python -I flowy_commands.py <name> ...`)

def gh_timeout():
    try:
        value = float(os.environ.get("FLOWY_GH_TIMEOUT", "20"))
    except ValueError:
        return 20.0
    return value if 0 < value < float("inf") else 20.0


def make_gh(fdir):
    """The real gh runner: (args, cwd, timeout) -> (code, stdout, stderr), through the shared runner of
    flowy_github (the credential of the feature's workspace)."""
    def gh(args, cwd, timeout):
        import flowy_github  # only in the helper process
        try:
            r = flowy_github.run_gh(args, cwd=cwd, feature_dir=str(fdir), allow_standalone=True, timeout=timeout)
        except flowy_github.GitHubTimeout:
            raise subprocess.TimeoutExpired("gh", timeout) from None
        except flowy_github.GitHubError as exc:
            raise PollError(f"gh: {flowy_events.one_line(exc)}") from None
        return r.returncode, r.stdout, r.stderr
    return gh


def ask(gh, args, cwd, timeout, what):
    try:
        code, out, err = gh(args, cwd, timeout)
    except subprocess.TimeoutExpired:
        raise PollError(f"{what}: timed out after {timeout:g}s") from None
    except OSError as exc:
        raise PollError(f"{what}: cannot run gh: {exc}") from None
    if code != 0:
        raise PollError(f"{what}: " + (flowy_events.one_line((err or "").strip().splitlines()[:1]) or f"exit {code}"))
    try:
        return json.loads(out)
    except ValueError:
        raise PollError(f"{what}: the answer is not JSON") from None


def unresolved_of(gh, view, repo, timeout, pr, bases=None):
    """The unresolved review threads of an open PR view (0 for one that is not open). `bases`, a list, gets the
    `baseRefName` of each answered page (None when an answer has none), so a caller can check the base last."""
    if not (isinstance(view, dict) and view.get("state") == "OPEN" and not view.get("mergedAt")):
        return 0
    found = PR_URL_RE.fullmatch(str(view.get("url") or ""))
    if not found:
        raise PollError(f"gh pr view {pr}: no url")
    host, owner, name, number = found.groups()

    def page(cursor):
        args = ["api", "graphql", "--hostname", host, "-f", f"query={THREADS_QUERY}", "-f", f"o={owner}",
                "-f", f"n={name}", "-F", f"p={number}"] + (["-f", f"c={cursor}"] if cursor else [])
        answer = ask(gh, args, repo, timeout, f"gh api graphql {pr}")
        if bases is not None:
            try:
                bases.append(answer["data"]["repository"]["pullRequest"].get("baseRefName"))
            except (KeyError, TypeError, AttributeError):
                bases.append(None)
        return answer
    return count_unresolved(page)


def poll(fdir, n, pr, gh, now=None):
    """Read the pull request with gh and write one `pr-state` input. Returns the input id. Raises PollError, and
    writes nothing, when gh fails, times out or answers with something that is not understood; the state file is
    only read."""
    fdir = pathlib.Path(fdir)
    try:
        state = flowy_statefile.load(fdir)
        task = state["tasks"][str(n)]
        attempt = task.get("attempt", 0)
        repo = state.get("repo")
        if not (isinstance(task, dict) and type(attempt) is int and attempt >= 0):
            raise ValueError("bad task")
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise PollError(f"task {n} is not in state.json") from None
    if not (isinstance(repo, str) and os.path.isdir(repo)):
        raise PollError(f"repo {repo!r} is not an existing directory")
    timeout = gh_timeout()
    view = ask(gh, ["pr", "view", str(pr), "--json", VIEW_FIELDS], repo, timeout, f"gh pr view {pr}")
    unresolved = unresolved_of(gh, view, repo, timeout, pr)
    event = pr_input(state.get("feature") or fdir.name, str(n), attempt, int(pr), observe(view, unresolved),
                     now or now_iso())
    inbox = fdir / "inbox"
    try:
        flowy_inbox.write(inbox, event)
    except (flowy_inbox.InboxError, OSError) as exc:
        # the same observation waits in the inbox already (the same id): nothing to add
        if not (inbox.is_dir() and any(flowy_inbox.id_of(f) == event["id"] for f in os.listdir(inbox))):
            raise PollError(f"cannot write the input: {exc}") from None
    return event["id"]


def run_group(argv, timeout, env=None, cwd=None):
    """(code, stdout, stderr) of argv, in its own process group that is killed on a timeout (gh holds the pipes)."""
    with subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          start_new_session=True, env=env, cwd=cwd) as p:
        try:
            out, err = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.communicate()
            raise
        return p.returncode, out, err


FEATURE_PR_LOCK_WAIT = 600  # seconds a feature-pr run waits for another one of the same feature


def feature_pr(fdir, run=None, wait=None):
    """Run bin/flowy-feature-pr for the feature when the tasks call for it (flowy_feature_pr_state.needs_run).
    Returns its last output line; raises PollError on a failure or a timeout. The script is the one that
    `flowy-state sync` runs; this helper only adds the process, the time limit and the log line.
    Runs of one feature never overlap, also across coordinator lifetimes (a helper outlives its coordinator): each
    holds an flock on `feature_pr_lock(fdir)` and reads the state only once it has the lock."""
    import fcntl
    fdir = pathlib.Path(fdir)
    try:
        fd = os.open(feature_pr_lock(fdir), os.O_CREAT | os.O_RDWR, 0o600)
    except OSError as exc:
        raise PollError(f"the feature-pr lock cannot be opened: {exc}") from None
    try:
        deadline = time.monotonic() + (FEATURE_PR_LOCK_WAIT if wait is None else wait)
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise PollError("another feature-pr run of this feature still holds its lock") from None
                threading.Event().wait(0.2)  # pause between lock tries
        return _feature_pr_locked(fdir, run)
    finally:
        os.close(fd)  # releases the lock


def feature_pr_lock(fdir):
    """The lock file of the feature-pr runs of one feature: in the temp folder (the feature folder holds only what
    the state owns), named by the resolved feature path."""
    import tempfile
    key = hashlib.sha1(str(pathlib.Path(fdir).resolve()).encode()).hexdigest()[:16]
    return pathlib.Path(tempfile.gettempdir()) / f"flowy-feature-pr-{key}.lock"


def _feature_pr_locked(fdir, run):
    import flowy_feature_pr_state
    try:
        state = flowy_statefile.load(fdir)
        wanted = flowy_feature_pr_state.needs_run(state)
    except (OSError, ValueError, AttributeError, TypeError):
        raise PollError("state.json cannot be read") from None
    if not wanted:
        return "skip: the feature PR has nothing to do"
    try:
        timeout = float(os.environ.get("FLOWY_FEATURE_PR_TIMEOUT", "120"))
    except ValueError:
        timeout = 120.0
    try:
        code, out, err = (run or run_group)([sys.executable, str(BIN / "flowy-feature-pr"), str(fdir)], timeout)
    except subprocess.TimeoutExpired:
        raise PollError(f"flowy-feature-pr timed out after {timeout:g}s") from None
    except OSError as exc:
        raise PollError(f"flowy-feature-pr cannot run: {exc}") from None
    lines = [line for line in (out or "").splitlines() if line.strip()]
    if code != 0:
        failed = [line for line in lines if line.startswith("FEATURE-PR-FAILED")]
        last = (err or "").strip().splitlines()[-1:] or [f"exit {code}"]
        raise PollError(failed[0] if failed else last[0])
    return lines[-1] if lines else "FEATURE-PR-OK"


def cleanup_helper(fdir):
    """`flowy-state <feature> cleanup --auto` as a child without the agent-session variables (only this child loses them)."""
    import flowy_cleanup
    env = {k: v for k, v in os.environ.items() if k not in flowy_cleanup.AGENT_VARS}
    try:
        code, out, err = run_group([sys.executable, str(BIN / "flowy-state"), str(fdir), "cleanup", "--auto", "--budget", "300"],
                                   600, env=env)
    except subprocess.TimeoutExpired:
        raise PollError("cleanup timed out after 600s") from None
    except OSError as exc:
        raise PollError(f"cleanup cannot run: {exc}") from None
    if code != 0:
        last = ((err or "").strip().splitlines() or (out or "").strip().splitlines() or [f"exit {code}"])[-1]
        raise PollError(f"cleanup failed: {last}")
    return "cleaned"


def main(argv):
    """`poll-pr <feature dir> <task> <pr>`, `feature-pr <feature dir>` or `notify <feature dir> <title> <body>`. Exit 0 done, 1 failed (one line on stderr;
    the state is unchanged and the next poll retries), 2 bad arguments."""
    try:
        if len(argv) == 4 and argv[0] == "poll-pr" and NAME_RE.fullmatch(argv[2]) and argv[3].isdigit():
            what = poll(argv[1], argv[2], int(argv[3]), make_gh(argv[1]))
        elif (len(argv) == 6 and argv[0] == "merge-pr" and NAME_RE.fullmatch(argv[2]) and argv[3].isdigit()
              and int(argv[3]) > 0 and HEAD_RE.fullmatch(argv[4]) and BASE_RE.fullmatch(argv[5])):
            import flowy_merge
            pr = int(argv[3])  # one canonical number, so `07` and `7` share one claim
            code = flowy_merge.run(argv[1], argv[2], pr, argv[4], argv[5], make_gh(argv[1]),
                                   claim=flowy_merge.claim_head(argv[1], argv[2], pr, argv[4]))
            if code:
                return code
            what = "done"
        elif len(argv) == 2 and argv[0] == "feature-pr":
            what = feature_pr(argv[1])
        elif len(argv) == 2 and argv[0] == "cleanup":
            what = cleanup_helper(argv[1])
        elif len(argv) == 4 and argv[0] == "wrapup" and re.fullmatch(r"[0-9a-f]{16}", argv[2]) and argv[3].isdigit():
            import flowy_wrapup
            return flowy_wrapup.main(argv[1:])
        elif len(argv) == 3 and argv[0] == "close-session" and NAME_RE.fullmatch(argv[2]):
            try:
                close_session_helper(argv[1], argv[2])
                what = "done"
            except Exception as exc:  # noqa: BLE001  (a close never fails the helper)
                what = f"not closed: {type(exc).__name__}: {flowy_events.one_line(exc)}"
        elif (len(argv) == 6 and argv[0] == "need-session" and NAME_RE.fullmatch(argv[2])
              and re.fullmatch(r"stop-\d+-a\d+", argv[3]) and argv[5].isdigit()):
            import flowy_need
            try:
                what = flowy_need.run(argv[1], argv[2], argv[3], argv[4], int(argv[5]), run=run_group)
            except Exception as exc:  # noqa: BLE001  (the helper never raises into the runner)
                what = f"not run: {type(exc).__name__}: {flowy_events.one_line(exc)}"
        elif len(argv) in (4, 5) and argv[0] == "notify" and (len(argv) == 4 or re.fullmatch(r"[0-9a-f]{16}", argv[4])):
            import flowy_notify
            try:
                if len(argv) == 5:
                    what = send_once(argv[1], argv[2], argv[3], argv[4])
                else:
                    flowy_notify.send(pathlib.Path(argv[1]), [(argv[2], argv[3])])
                    what = "sent"
            except (Exception, SystemExit) as exc:  # noqa: BLE001  (a bad workspace config exits; never fail the helper)
                what = f"not sent: {type(exc).__name__}: {flowy_events.one_line(exc)}"
        else:
            print("usage: flowy_commands.py poll-pr <feature dir> <task> <pr> | merge-pr <feature dir> <task> <pr> <head> <base> | feature-pr <feature dir> | close-session <feature dir> <task> | cleanup <feature dir> | wrapup <feature dir> <signature> <attempt> | need-session <feature dir> <task> <need> <since> <timeout> | notify <feature dir> <title> <body> [<key>]",
                  file=sys.stderr)
            return 2
    except PollError as exc:
        print(f"{now_iso()} {argv[0]}: {flowy_events.one_line(exc)}", file=sys.stderr)
        return 1
    print(f"{now_iso()} {argv[0]}: {what}")
    return 0


def start_helper(ctx, log, *args):
    log.parent.mkdir(parents=True, exist_ok=True)
    ctx.runner.start([sys.executable, "-I", BIN / "flowy_commands.py", *args], cwd=str(ctx.fdir), log=str(log))


def need_session(cmd, ctx, state):
    n, need, since = str(cmd.get("task")), str(cmd.get("need")), str(cmd.get("since"))
    timeout = cmd.get("timeout", 900)
    if not (NAME_RE.fullmatch(n) and re.fullmatch(rf"stop-{re.escape(n)}-a\d+", need)
            and re.fullmatch(r"[0-9T:.+Z-]{1,40}", since) and type(timeout) is int and 1 <= timeout <= 86400):
        ctx.log(f"need-session {cmd.get('id')}: needs a valid task, stop need, since and timeout, skipped")
        return
    try:
        rdir = run_dir(ctx, n)
        rdir.mkdir(parents=True, exist_ok=True)
        marker = rdir / f"need-{hashlib.sha1((need + since).encode()).hexdigest()[:16]}.launch"
        try:  # one start per raise: a replayed outbox meets its marker
            os.close(os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
        except FileExistsError:
            ctx.log(f"need-session {cmd.get('id')}: already started for {need} since {since}, skipped")
            return
        start_helper(ctx, rdir / "need.log", "need-session", str(ctx.fdir), n, need, since, str(timeout))
    except OSError as exc:
        ctx.log(f"need-session {cmd.get('id')}: cannot start the helper: {exc}")


def poll_pr(cmd, ctx, state):
    n, pr = str(cmd.get("task")), cmd.get("pr")
    if not (NAME_RE.fullmatch(n) and type(pr) is int and pr > 0):
        ctx.log(f"poll-pr {cmd.get('id')}: needs a valid task and a pr number, skipped")
        return
    try:
        start_helper(ctx, run_dir(ctx, n) / "poll.log", "poll-pr", str(ctx.fdir), n, str(pr))
    except OSError as exc:
        ctx.log(f"poll-pr {cmd.get('id')}: cannot start the helper: {exc}")


def merge_pr(cmd, ctx, state):
    n, pr, head, base = str(cmd.get("task")), cmd.get("pr"), cmd.get("head"), cmd.get("base")
    if not (NAME_RE.fullmatch(n) and type(pr) is int and pr > 0 and isinstance(head, str) and HEAD_RE.fullmatch(head)
            and isinstance(base, str) and BASE_RE.fullmatch(base)):
        ctx.log(f"merge-pr {cmd.get('id')}: needs a valid task, pr number, head and base, skipped")
        return
    try:
        rdir = run_dir(ctx, n)
        rdir.mkdir(parents=True, exist_ok=True)
        marker = rdir / f"merge-{pr}-{head}.launch"
        try:  # one helper per task PR and head: a replayed outbox or a restart meets the marker (ADR 0084)
            os.close(os.open(marker, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
        except FileExistsError:
            ctx.log(f"merge-pr {cmd.get('id')}: already started for PR {pr} at {head}, skipped")
            return
        try:
            start_helper(ctx, rdir / "merge.log", "merge-pr", str(ctx.fdir), n, str(pr), head, base)
        except OSError:
            marker.unlink(missing_ok=True)  # not started: a replay may start it (the helper's claim still holds)
            raise
    except OSError as exc:
        ctx.log(f"merge-pr {cmd.get('id')}: cannot start the helper: {exc}")


def in_flight(ctx, name):
    count = getattr(ctx.runner, "in_flight", None)
    return count(name) if callable(count) else 0


def wrapup_busy(ctx):
    return bool(in_flight(ctx, "wrapup") or "wrapup" in ctx.deferred)


def start_feature_pr(ctx, signature, label):
    ctx.pr_signature = signature
    try:
        start_helper(ctx, ctx.fdir / "feature-pr.log", "feature-pr", str(ctx.fdir))
    except OSError as exc:
        ctx.log(f"feature-pr {label}: cannot start the helper: {exc}")


def feature_pr_command(cmd, ctx, state):
    import flowy_feature_pr_state
    sig = flowy_feature_pr_state.signature(state)
    if in_flight(ctx, "feature-pr"):  # one at a time; a changed task state runs one more helper after it
        if sig != ctx.pr_signature:
            ctx.pr_pending = sig  # a duplicate never cancels a request that is already owed
        return
    if wrapup_busy(ctx):  # the wrap-up makes the feature PR itself: this run waits for it
        ctx.pr_pending = sig
        return
    ctx.pr_pending = None
    start_feature_pr(ctx, sig, cmd.get("id"))


def start_pending_feature_pr(ctx, state=None):
    """Start the feature-pr request that waited for the running helper; the signature is the state at launch."""
    if ctx.pr_pending is None or in_flight(ctx, "feature-pr") or wrapup_busy(ctx):
        return
    sig, ctx.pr_pending = ctx.pr_pending, None
    if state is not None:
        import flowy_feature_pr_state
        sig = flowy_feature_pr_state.signature(state)
    start_feature_pr(ctx, sig, "pending")


def cleanup(cmd, ctx, state):
    """`what: session`: close the task's agterm sessions in a background helper (Popen and forget; nothing waits for
    agtermctl). Outside agterm there is nothing to close. `merged` (with `cleanup.auto`) runs `flowy-state cleanup
    --auto` in a helper. `worktree` is only logged: worktrees are removed by that pass, not by this command."""
    n = str(cmd.get("task"))
    if cmd.get("what") == "worktree":
        ctx.log(f"cleanup {cmd.get('id')}: worktrees are removed by `flowy-state <feature> cleanup` "
                "(the board's pass, or the coordinator's helper with cleanup.auto)")
        return
    if cmd.get("what") == "merged":
        import flowy_cleanup
        import flowy_config
        try:
            settings = flowy_cleanup.load_settings(ctx.fdir)
        except flowy_config.ConfigError as exc:
            ctx.log(f"cleanup {cmd.get('id')}: settings cannot be read, skipped: {exc}")
            return
        if settings.auto:
            defer(ctx, "cleanup", ctx.fdir / "cleanup-helper.log", "cleanup", str(ctx.fdir))
        return
    if cmd.get("what") != "session":
        ctx.log(f"cleanup {cmd.get('id')}: {cmd.get('what')} is not implemented yet, dropped")
        return
    if not NAME_RE.fullmatch(n):
        ctx.log(f"cleanup {cmd.get('id')}: not a valid task, skipped")
        return
    import flowy_actions
    if not flowy_actions.agterm_inside():
        return
    try:
        start_helper(ctx, run_dir(ctx, n) / "cleanup.log", "close-session", str(ctx.fdir), n)
    except OSError as exc:
        ctx.log(f"cleanup {cmd.get('id')}: cannot start the helper: {exc}")


def close_session_helper(fdir, n):
    """The background helper of `cleanup`: close the sessions of the task. A failure is a line in tick.log; nothing
    that is gone or cannot be closed stops anything."""
    import flowy_actions
    fdir = pathlib.Path(fdir)
    if flowy_actions.agterm_inside():
        flowy_actions.task_close_wait(fdir, n, fdir / "tasks" / n, flowy_actions.session_log(fdir, n, "flowy-coordinator"))


BLOCKERS = {"cleanup": ("cleanup", "close-session", "wrapup"), "wrapup": ("wrapup", "feature-pr", "close-session", "cleanup")}


def wrapup_current(state, sig, attempt):
    """True while the state still wants this wrap-up attempt: its record is running for that signature and attempt,
    every live task is merged with that signature and the plan approval is not missing. A state with no record
    (none was stored yet) does not stop it."""
    import flowy_step
    coord = state.get("coordinator") if isinstance(state.get("coordinator"), dict) else {}
    record = coord.get("wrapup")
    if record is None:
        return True
    return (isinstance(record, dict) and record.get("signature") == sig and str(record.get("attempts")) == str(attempt)
            and record.get("status") == "running" and flowy_step._wrapup_signature(state) == sig
            and not flowy_step.held(state))


def defer(ctx, name, log, *args):
    """Store a helper to start later: a `close-session` started later in the same outbox run is then always seen."""
    ctx.deferred[name] = (log, args)


def start_pending_helpers(ctx, state=None):
    """Start each deferred helper none of whose blockers is in flight, and forget it. A deferred wrap-up is dropped
    while the plan approval is missing (the step starts a new one after the approval)."""
    if state is not None and "wrapup" in ctx.deferred and not wrapup_current(state, *ctx.deferred["wrapup"][1][2:4]):
        del ctx.deferred["wrapup"]
    for name in list(ctx.deferred):
        if any(in_flight(ctx, blocker) for blocker in BLOCKERS[name]):
            continue
        log, args = ctx.deferred.pop(name)
        try:
            start_helper(ctx, log, *args)
        except OSError as exc:
            ctx.log(f"{name}: cannot start the helper: {exc}")


def wrapup(cmd, ctx, state):
    sig, attempt = cmd.get("signature"), cmd.get("attempt")
    if not (isinstance(sig, str) and re.fullmatch(r"[0-9a-f]{16}", sig) and type(attempt) is int and attempt >= 1):
        ctx.log(f"wrapup {cmd.get('id')}: needs a signature and an attempt, skipped")
        return
    if not ctx.wrapup:  # loop tests and FLOWY_WRAPUP=off: no helper, no git
        import flowy_wrapup
        flowy_wrapup.result_input(ctx.fdir, sig, attempt, True, "", "")
        return
    defer(ctx, "wrapup", ctx.fdir / "wrapup.log", "wrapup", str(ctx.fdir), sig, str(attempt))


def not_yet(what):
    def handler(cmd, ctx, state):
        ctx.log(f"{what} {cmd.get('id')}: not implemented yet, dropped")
    return handler


HANDLERS = {"merge-pr": merge_pr, "launch": launch, "stop": stop, "outcome": outcome, "notify": notify,
            "poll-pr": poll_pr, "need-session": need_session, "feature-pr": feature_pr_command, "cleanup": cleanup,
            "wrapup": wrapup}


def run(cmd, ctx, state):
    """Run one command. Whatever it raises is logged and the command counts as run: one bad command must not stop
    the loop, and a restart must not meet it again."""
    try:
        handler = HANDLERS.get(cmd.get("type"))
        if handler is None:
            ctx.log(f"command {cmd.get('id')}: unknown type {cmd.get('type')!r}, dropped")
            return
        handler(cmd, ctx, state)
    except Exception as exc:  # noqa: BLE001 (AC-4)
        ctx.log(f"command {cmd.get('id') if isinstance(cmd, dict) else cmd!r} failed, dropped: "
                f"{type(exc).__name__}: {exc}")


def run_all(commands, ctx, state):
    """Run the commands in order; returns their ids (every command counts as run, whatever it found to do)."""
    for cmd in commands:
        run(cmd, ctx, state)
    return [c["id"] for c in commands if isinstance(c, dict) and "id" in c]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
