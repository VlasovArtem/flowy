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
  notify    the need is already in state.json: one line in the log. The message to the developer is task 8.
  poll-pr, cleanup   not implemented yet (tasks 7, 8 and 10): one line in the log, then done. They never raise and
            never block; the commands are dropped from the outbox, so nothing happens until those tasks exist.

An unknown command type is logged and dropped as well. A command that raises is logged and counts as run. Standard library only."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import time

import flowy_events
import flowy_inbox
import flowy_store

BIN = pathlib.Path(__file__).resolve().parent
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")  # the names flowy-exec accepts for a task and an action
EXEC = BIN / "flowy-exec"


class Runner:
    """Starts a process and does not wait for it. Finished children are reaped by `reap`, never waited for."""

    def __init__(self):
        self.children = []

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
        return child.pid

    def reap(self):
        self.children = [c for c in self.children if c.poll() is None]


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
    task 8). Raises when the action is not open or the spec cannot be built."""
    fdir = pathlib.Path(fdir)
    state = json.loads((fdir / "state.json").read_text(encoding="utf-8"))
    flow = state["tasks"][n]["flow"]
    entry = next(a for a in flow["open"] if a["id"] == action_id)
    import flowy_tick_spec  # heavy: only inside the wrapper
    spec = flowy_tick_spec.build_spec(fdir, n, entry, flow)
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


def exec_agent(fdir, n, action_id):
    """Replace this process with the action's command. Does not return; exits EXIT_SPEC with a message on failure."""
    try:
        argv, env, cwd = prepare_agent(fdir, n, action_id)
        os.chdir(cwd)
        os.execvpe(argv[0], argv, env)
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
    folder = ctx.fdir / "outcome"
    folder.mkdir(exist_ok=True)
    flowy_store.write_durable(folder / f"{name}.json", (json.dumps(body, sort_keys=True) + "\n").encode())


def notify(cmd, ctx, state):
    need = cmd.get("need")
    need = need if isinstance(need, dict) else {}
    ctx.log(f"notify {need.get('id')}: {need.get('text')}")


def not_yet(what):
    def handler(cmd, ctx, state):
        ctx.log(f"{what} {cmd.get('id')}: not implemented yet, dropped")
    return handler


HANDLERS = {"launch": launch, "stop": stop, "outcome": outcome, "notify": notify,
            "poll-pr": not_yet("poll-pr"), "cleanup": not_yet("cleanup")}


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
