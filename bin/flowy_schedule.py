"""Scheduling rules of a feature's tick tasks (ADR 0040): decisions from plain data, no I/O.

`plan` returns what `flowy-state claim-next` must do; it writes nothing and runs nothing.
"""
import re

from flowy_events import ENDED_STEPS, active_flow

TERMINAL = ("merged", "released", "closed")
REQUEST_KINDS = ("start-task", "retry")
APPROVAL_NEEDS = ("approve-plan", "plan-ok")
CLOSED_NOTE_RE = re.compile(r"PR #\S+ closed unmerged")  # the note `flowy-state sync` writes
CAP_KEY = "planning.max_parallel_tasks"


def is_tick_task(task, runner):
    """`tasks.<n>.runner` is tick; or no runner, no attempt, stage todo and planning.runner is tick."""
    own = task.get("runner")
    if own:
        return own == "tick"
    return runner == "tick" and not task.get("attempt") and task.get("stage") == "todo"


def open_claim(task, runner):
    """The task's `run` while it is an open claim (attempt above the task's, not refused), else None."""
    run = task.get("run")
    if (not is_tick_task(task, runner) or task.get("stage") in TERMINAL or not isinstance(run, dict)
            or run.get("refused")):
        return None
    attempt = run.get("attempt")
    if type(attempt) is int and attempt > (task.get("attempt") or 0):
        return run
    return None


def running(tasks, runner, live):
    """Numbers of the running tasks: a tick flow that has not ended, an open claim, a live model coordinator.

    A key that is not a whole number (`3a`) stays a string, after the numbers; `live` may hold it as such.
    """
    out = []
    for key in sorted(tasks, key=lambda k: (not str(k).isdigit(), int(k) if str(k).isdigit() else 0, str(k))):
        task, n = tasks[key], (int(key) if str(key).isdigit() else key)
        if task.get("stage") in TERMINAL:
            continue
        if is_tick_task(task, runner):
            flow = active_flow(task)
            if open_claim(task, runner) or (flow and flow.get("step") not in ENDED_STEPS):
                out.append(n)
        elif n in live:
            out.append(n)
    return out


def parse_cap(value, runtime):
    """The cap: 1 unless the runtime is agterm, else planning.max_parallel_tasks (2 when not set)."""
    if value is not None and (type(value) is not int or value < 1):
        raise ValueError(f"{CAP_KEY} must be a whole number from 1 up, got {value!r}")
    if runtime != "agterm":
        return 1
    return 2 if value is None else value


def stopped(task):
    """The task's active flow is blocked or failed: a retry continues it."""
    flow = active_flow(task)
    return bool(flow) and flow.get("step") in ("blocked", "failed")


def _saw_stop(request, task):
    seen = request["payload"].get("seen")
    if isinstance(seen, dict):
        return seen.get("stopped") is True and seen.get("attempt") == (task.get("attempt") or 0)
    return request["kind"] == "retry"  # recorded before `seen` existed: a retry checked the stage


def plan(state, order, deps, runner, cap, live, auto=True):
    """{picks: [{task, mode, request, attempt}], close: [request ids], refuse: [...], waiting: {request: why}}.

    Input contract: `order` (plan order), the keys and values of `deps` ({n: [n]}) and `live` hold int task
    numbers, while `state["tasks"]` is keyed by strings. A task missing from `deps` has no dependencies, so a
    string-keyed `deps` silently means none. Tasks with a key that is not a canonical whole number (`3a`, `01`) are never picked; they only count
    toward the cap (a model task by its string key in `live`). `auto=False` picks only requested tasks and
    open claims.
    """
    out = {"picks": [], "close": [], "refuse": [], "waiting": {}}
    tasks = state.get("tasks") or {}
    if state.get("stage") in ("closed", "released"):
        return out
    ticks = {int(k): t for k, t in tasks.items()
             if str(k).isdigit() and str(int(k)) == str(k) and is_tick_task(t, runner)}  # `01` is never picked
    if not ticks:
        return out
    approval = any(n.get("id") in APPROVAL_NEEDS for n in state.get("needs") or [])
    used = len(running(tasks, runner, live))
    picked = set()

    def unmet(n):
        for dep in deps.get(n) or []:
            if (tasks.get(str(dep)) or {}).get("stage") not in ("merged", "released"):
                return dep
        return None

    def pick(n, mode, request, attempt):
        out["picks"].append({"task": n, "mode": mode, "request": request, "attempt": attempt})
        picked.add(n)

    for n in sorted(ticks):  # open claims count already
        claim = open_claim(ticks[n], runner)
        if claim and not (approval and ticks[n].get("stage") == "todo"):
            pick(n, "continue" if stopped(ticks[n]) else "start", claim.get("request"), claim["attempt"])

    requested = set()
    for request in state.get("requests") or []:
        payload = request.get("payload") or {}
        n = payload.get("task")
        if (request.get("status") != "open" or request.get("kind") not in REQUEST_KINDS
                or n not in ticks):  # a model task: left open
            continue
        requested.add(n)
        task, rid = ticks[n], request["id"]
        attempt = task.get("attempt") or 0
        claim = open_claim(task, runner)
        flow = active_flow(task)
        stage = task.get("stage")
        queued = f"queued: {used} of {cap} running"

        if stage == "todo" and not attempt and not claim and n not in picked:
            if approval:
                out["waiting"][request["id"]] = "waits for the plan approval"
            elif not payload.get("force") and (dep := unmet(n)) is not None:
                out["waiting"][rid] = f"waits for task {dep}"
            elif used >= cap:
                out["waiting"][rid] = queued
            else:
                pick(n, "start", rid, attempt + 1)
                used += 1
            continue
        if claim and claim.get("request") == rid:
            continue
        refuse = None
        if stage in TERMINAL:
            refuse = (f"the task is {stage}", False)
        elif stage == "failed" and CLOSED_NOTE_RE.fullmatch(str(task.get("note") or "")):
            refuse = (task["note"], True)  # before the done flow: sync's note must stay
        elif flow and flow.get("step") == "done":
            refuse = ("the flow is done", False)
        if refuse:
            out["refuse"].append({"request": rid, "task": n, "reason": refuse[0], "keep_note": refuse[1]})
        elif stopped(task) and not claim and n not in picked and _saw_stop(request, task):
            if approval and stage == "todo":
                out["waiting"][rid] = "waits for the plan approval"
            elif used >= cap:
                out["waiting"][rid] = queued
            else:
                pick(n, "continue", rid, attempt + 1)
                used += 1
        else:
            out["close"].append(rid)

    if auto and state.get("stage") == "in-progress" and not approval:
        for n in order:
            task = ticks.get(n)
            if (task is None or used >= cap or n in picked or n in requested or task.get("stage") != "todo"
                    or task.get("attempt") or unmet(n) is not None):
                continue
            run = task.get("run")
            if isinstance(run, dict) and run.get("refused"):
                continue
            pick(n, "start", None, 1)
            used += 1
    return out
