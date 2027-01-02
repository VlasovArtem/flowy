"""Scheduling rules of a feature's tick tasks (ADR 0040): decisions from plain data, no I/O.

`plan` returns what `flowy-state claim-next` must do; it writes nothing and runs nothing.
"""
import re

import flowy_events
from flowy_events import ENDED_STEPS, active_flow

TERMINAL = ("merged", "released", "closed")
REQUEST_KINDS = ("start-task", "retry")
APPROVAL_NEEDS = ("approve-plan", "plan-ok")
CLOSED_NOTE_RE = re.compile(r"PR #\S+ closed unmerged")  # the note `flowy-state sync` writes
CAP_KEY = "planning.max_parallel_tasks"
BUDGET_FACTOR = 1.5  # automatic picks stop only above this multiple of the budget


def canonical(key):
    """A task key that is a canonical whole number (`2`, not `02` or `3a`): the only keys plan ever picks."""
    return str(key).isdigit() and str(int(key)) == str(key)


def approval_open(state):
    return (any(n.get("id") in APPROVAL_NEEDS for n in state.get("needs") or [])
            or bool((state.get("away_review") or {}).get("open")))


def auto_open(state):
    """Automatic picks are allowed by the feature: in progress and no plan approval waits."""
    return state.get("stage") == "in-progress" and not approval_open(state)


def tick_owned(task, runner):
    """The task belongs to the tick: `tasks.<n>.runner` is tick, or it has none, no attempt and engine
    is tick (flow-start records runner=tick, so a started tick task has it; a started one without is a model's)."""
    own = task.get("runner")
    return own == "tick" if own else runner == "tick" and not task.get("attempt")


def is_tick_task(task, runner):
    """`tasks.<n>.runner` is tick; or no runner, no attempt, stage todo and engine is tick."""
    if task.get("runner"):
        return tick_owned(task, runner)
    return tick_owned(task, runner) and not task.get("attempt") and task.get("stage") == "todo"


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


def cap_value(value):
    """The task cap: `value` validated, 2 when None."""
    if value is not None and (type(value) is not int or value < 1):
        raise ValueError(f"{CAP_KEY} must be a whole number from 1 up, got {value!r}")
    return 2 if value is None else value


def parse_cap(value, runtime):
    """The cap: 1 unless the runtime is agterm, else planning.max_parallel_tasks (2 when not set)."""
    cap = cap_value(value)
    return cap if runtime == "agterm" else 1


def stopped(task):
    """The task's active flow is blocked or failed: a retry continues it."""
    flow = active_flow(task)
    return bool(flow) and flow.get("step") in ("blocked", "failed")


def branch_stop(task):
    """Stopped (not paused) in the `branch` step: worktree and branch are not ready, so no other task starts."""
    flow = active_flow(task)
    return (stopped(task) and not flow.get("paused") and task.get("stage") not in TERMINAL
            and (flow.get("before") or {}).get("step") == "branch")


def end_request(request, **fields):
    """End a request in place: `done`, no `waiting`, and the fields that are not None (`closed`, `refused`...)."""
    request["status"] = "done"
    request.pop("waiting", None)
    for key, value in fields.items():
        if value is not None:
            request[key] = value
    return request


def _open_ids(flow):
    return [a.get("id") if isinstance(a, dict) else a for a in (flow or {}).get("open") or []]


BUDGET_CAP_REASON = "budget cap reached"  # the reason the flow stops with on a capped agent


def _saw_stop(request, task, n):
    """The request saw the stop it finds: a stop of its attempt, or (start-task) the stop that the death of an
    agent it saw has caused (the flow's last event is the one of a dead action, no pause) (ADR 0064)."""
    seen = request["payload"].get("seen")
    if not isinstance(seen, dict):
        return request["kind"] == "retry"  # recorded before `seen` existed: a retry checked the stage
    attempt = task.get("attempt") or 0
    if seen.get("attempt") != attempt:
        return False
    if seen.get("stopped") is True:
        return True
    flow = active_flow(task) or {}
    last = flow.get("last")
    event = last.get("event") if isinstance(last, dict) else None
    dead = seen.get("dead")
    return (request["kind"] == "start-task" and isinstance(dead, list) and bool(event) and not flow.get("paused")
            and flow.get("reason") != BUDGET_CAP_REASON  # the cap stop stays (ADR 0054)
            and any(event == flowy_events.action_event_id(str(n), attempt, a) for a in dead))


def plan(state, order, deps, runner, cap, live, auto=True, hold=False):
    """{picks: [{task, mode, request, attempt}], close: [{request, reason}], refuse: [...], waiting: {request: why}}.

    A request that is not picked is closed with the first reason that holds: another start of the task, a dead
    action still open (it waits instead), the flow waits for an answer, the task stopped after the request, its
    agent had died, running, no flow (ADR 0064). Pure: it reads only its arguments, `seen.dead` included.

    Input contract: `order` (plan order), the keys and values of `deps` ({n: [n]}) and `live` hold int task
    numbers, while `state["tasks"]` is keyed by strings. A task missing from `deps` has no dependencies, so a
    string-keyed `deps` silently means none. Tasks with a key that is not a canonical whole number (`3a`, `01`) are never picked; they only count
    toward the cap (a model task by its string key in `live`). `auto=False` picks only requested tasks and
    open claims. No automatic pick while a tick task is stopped in its `branch` step; requests still start.
    """
    out = {"picks": [], "close": [], "refuse": [], "waiting": {}}
    tasks = state.get("tasks") or {}
    if state.get("stage") in ("closed", "released"):
        return out
    ticks = {int(k): t for k, t in tasks.items()
             if canonical(k) and is_tick_task(t, runner)}  # `01` is never picked
    if not ticks:
        return out
    approval = approval_open(state) or hold  # hold: an approval round without a recorded cost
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
        elif stopped(task) and not claim and n not in picked and _saw_stop(request, task, n):
            if approval and stage == "todo":
                out["waiting"][rid] = "waits for the plan approval"
            elif used >= cap:
                out["waiting"][rid] = queued
            else:
                pick(n, "continue", rid, attempt + 1)
                used += 1
        else:
            seen = payload.get("seen")
            dead = seen.get("dead") if isinstance(seen, dict) and isinstance(seen.get("dead"), list) else []
            step = (flow or {}).get("step")
            if claim or n in picked:
                why = "another start of the task is under way"
            elif dead and flow and seen.get("attempt") == attempt and any(a in _open_ids(flow) for a in dead):
                out["waiting"][rid] = "waits until the dead agent is recorded"
                continue
            elif step == "waiting":
                why = "it waits for an answer"
            elif stopped(task) or (dead and not flow and seen.get("attempt") != attempt):  # moved on since
                why = "the task stopped after this request: start it again"
            elif flow and dead:
                why = f"its agent had died: step {step} runs again"
            elif flow:
                why = f"already running (step {step})"
            else:
                why = "not started: the task has no flow to continue"
            out["close"].append({"request": rid, "reason": why})

    if auto and auto_open(state) and not hold and not any(branch_stop(t) for t in ticks.values()):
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


# --- needs: closed dependencies and the budget stop (ADR 0038, 0040)

DROP_OPTION, KEEP_OPTION, FREE_OPTION = "drop dependency", "keep it stopped", "start tasks without the budget check"
RAISE_RE = re.compile(r"raise the budget to \$(\d+)")
LIMITS = ("Limits: the cost counts only what the readers saw, so a running session may lag; "
          "a session without a known price is not in the total, so the stop can come late.")
_COST_SPLIT = re.compile(r" (?:Cost so far|Read error|Limits):")  # `Limits:` must stay a prefix of LIMITS


def need_key(text):
    """The need text without the cost and the limits: what tells that the reason or the budget changed."""
    return _COST_SPLIT.split(str(text or ""))[0]


def budget_stop(budget, cost):
    """Why automatic picks stop (a stable reason), or None. `cost` is {"total": usd} or {"error": why}; None when
    unread. The cost stops them only above BUDGET_FACTOR x the budget."""
    if budget is None:
        return None
    if not isinstance(cost, dict):
        return "the cost was not read"
    if "error" in cost:
        return "the cost is unreadable"
    return f"the cost is above {BUDGET_FACTOR:g} x the budget" if cost["total"] > budget * BUDGET_FACTOR else None


def _dep_wanted(state, deps, runner):
    """{n: [closed dependencies]} of the tick tasks that have not started."""
    tasks = state.get("tasks") or {}
    out = {}
    for key, task in tasks.items():
        if not canonical(key) or not is_tick_task(task, runner) or task.get("stage") != "todo":
            continue
        n = int(key)
        if task.get("attempt") or open_claim(task, runner):
            continue
        closed = [d for d in deps.get(n) or [] if (tasks.get(str(d)) or {}).get("stage") == "closed"]
        if closed:
            out[n] = closed
    return out


def _ready(state, deps, runner):
    """A tick task that an automatic pick would start (todo, no attempt, dependencies met), the feature allowing it."""
    if not auto_open(state):
        return False
    tasks = state.get("tasks") or {}
    for key, task in tasks.items():
        if (canonical(key) and is_tick_task(task, runner) and task.get("stage") == "todo"
                and not task.get("attempt") and not open_claim(task, runner)
                and not (isinstance(task.get("run"), dict) and task["run"].get("refused"))
                and all((tasks.get(str(d)) or {}).get("stage") in ("merged", "released")
                        for d in deps.get(int(key)) or [])):
            return True
    return False


def needs(state, deps, runner, cost):
    """The work on the needs `dep-<m>` and `budget`: [{id, do, ...}], do one of raise, again, apply, close.

    raise/again carry `text`, `options` (and `task`, `note`); apply carries `act` (drop, close, budget) and its
    arguments. The dry run prints the ids; the pass executes the items. A polled need keeps its first answer, so
    asking again is `done` and a new `need`."""
    out = []
    tasks = state.get("tasks") or {}
    if not any(tick_owned(t, runner) for t in tasks.values()):
        return out  # a feature of model tasks: every need is the orchestrator's
    have = {n.get("id"): n for n in state.get("needs") or [] if isinstance(n, dict)}
    wanted = _dep_wanted(state, deps, runner)
    for nid in sorted(have):
        if str(nid).startswith("dep-") and str(nid)[4:].isdigit() and int(str(nid)[4:]) not in wanted:
            owner = tasks.get(str(int(str(nid)[4:])))
            if owner is not None and tick_owned(owner, runner):  # a model or unknown task's need is left alone
                out.append({"id": nid, "do": "close"})
    for n in sorted(wanted):
        nid, closed = f"dep-{n}", wanted[n]
        names = ", ".join(f"task {d}" for d in closed)
        item = {"id": nid, "task": n, "options": [DROP_OPTION, f"close task {n}"],
                "text": f"Task {n} depends on {names}, which is closed. Drop the dependency or close task {n}."}
        need = have.get(nid)
        if need is None:
            out.append({**item, "do": "raise"})
            continue
        answer = need.get("answer")
        if answer is None:
            if need_key(need.get("text")) != item["text"]:
                out.append({**item, "do": "again"})
        elif need_key(need.get("text")) != item["text"]:
            out.append({**item, "do": "again"})
        elif answer == DROP_OPTION:
            keep = [d for d in deps.get(n) or [] if d not in closed]
            out.append({"id": nid, "do": "apply", "act": "drop", "task": n, "depends": keep})
        elif answer == f"close task {n}":
            out.append({"id": nid, "do": "apply", "act": "close", "task": n})
        else:
            out.append({**item, "do": "again", "note": f"{nid}: the answer {answer!r} is not one of the options; "
                                                       "asked again"})
    budget = state.get("budget_usd")
    reason = budget_stop(budget, cost)
    need = have.get("budget")
    if reason is None:
        if need is not None:
            out.append({"id": "budget", "do": "close"})
        return out
    total = cost.get("total") if isinstance(cost, dict) else None
    key = f"Task starts are stopped: {reason}. Budget ${budget:g}."  # the read error is display only
    options = [FREE_OPTION, KEEP_OPTION]
    if isinstance(total, (int, float)):
        options = [f"raise the budget to ${int(total) + 1}", KEEP_OPTION]
    detail = f" Read error: {cost['error']}." if isinstance(cost, dict) and "error" in cost else ""
    text = (key + detail + (f" Cost so far: ${total:.2f}." if isinstance(total, (int, float)) else "")
            + " " + LIMITS)
    item = {"id": "budget", "text": text, "options": options}
    if need is None:
        if _ready(state, deps, runner):
            out.append({**item, "do": "raise"})
        return out
    answer = need.get("answer")
    if need_key(need.get("text")) != key:
        out.append({**item, "do": "again"})
    elif answer is None or answer == KEEP_OPTION:
        pass
    elif answer == FREE_OPTION and answer in (need.get("options") or []):
        out.append({"id": "budget", "do": "apply", "act": "budget", "budget": "none"})
    elif RAISE_RE.fullmatch(str(answer)) and answer in (need.get("options") or []):
        out.append({"id": "budget", "do": "apply", "act": "budget", "budget": RAISE_RE.fullmatch(answer).group(1)})
    else:
        out.append({**item, "do": "again"})
    return out
