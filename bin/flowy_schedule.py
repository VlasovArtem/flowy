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
BUDGET_FACTOR = 1.5  # automatic picks stop only above this multiple of the budget


def canonical(key):
    """A task key that is a canonical whole number (`2`, not `02` or `3a`): the only keys plan ever picks."""
    return str(key).isdigit() and str(int(key)) == str(key)


def approval_open(state):
    return any(n.get("id") in APPROVAL_NEEDS for n in state.get("needs") or [])


def auto_open(state):
    """Automatic picks are allowed by the feature: in progress and no plan approval waits."""
    return state.get("stage") == "in-progress" and not approval_open(state)


def tick_owned(task, runner):
    """The task belongs to the tick: `tasks.<n>.runner` is tick, or it has none, no attempt and planning.runner
    is tick (flow-start records runner=tick, so a started tick task has it; a started one without is a model's)."""
    own = task.get("runner")
    return own == "tick" if own else runner == "tick" and not task.get("attempt")


def is_tick_task(task, runner):
    """`tasks.<n>.runner` is tick; or no runner, no attempt, stage todo and planning.runner is tick."""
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
             if canonical(k) and is_tick_task(t, runner)}  # `01` is never picked
    if not ticks:
        return out
    approval = approval_open(state)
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

    if auto and auto_open(state):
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
