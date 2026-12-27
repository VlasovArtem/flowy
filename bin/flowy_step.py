"""The life of one task as a pure function (ADR 0057, docs/coordinator.md).

step(state, input, now) -> (state', commands)

No file, clock, network or process: `now` is an ISO time string given by the caller, the input and the state are
plain decoded JSON, and neither is changed. A rejected input raises ValueError (the loop moves it to
inbox/rejected/ and blocks only that task). An input that is stale or unexpected is not an error: it adds its id to
`coordinator.seen`, bumps `coordinator.seq`, sets the feature `updated`, and records `flow.last.event` and
`flow.last.refused` (an ignored answer also gets an `outcome` command); the flow itself is unchanged. An input
already in `seen` changes nothing at all and returns no commands (AC-2).

`flowy_flow.decide` stays the only decider of a task flow. Feature level rules (the cap, dependencies between
tasks, request order, PR state, timers) are not here.

The flow of a task is stored as `state["tasks"][n]["flow"]`, with `config` (the flow config), `last` and, for a
blocked or failed flow, `before` next to it, as `flowy-state flow-start` and `decide` store it today.
"""
import re
from copy import deepcopy

import flowy_flow

ID_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")  # same as flowy_events.ID_RE
VERSION = "coord-1"
SEEN_MAX = 500
TYPES = ("result", "answer", "request", "pr-state", "state-change", "timer")
ENDED = ("done", "blocked", "failed")
TASK_KEYS = ("stage", "title", "issue", "pr", "branch", "base", "session", "note", "worktree", "depends",
             "run_in", "runner", "plan_hash")
TASK_STAGES = ("todo", "implementation", "ai-review", "pr-review", "testing", "release-ready", "merged",
               "released", "failed", "blocked", "stalled", "closed")
STOP_STAGES = ("blocked", "failed", "closed")  # a board stage that ends the running flow
FEATURE_STAGES = ("todo", "planning", "decomposition", "in-progress", "release-ready", "released", "closed")
PHASES = ("specs", "plan", "approved", "running", "waiting-review", "fixing", "merged", "synced", "done")
FLOW_ONLY = ("config", "last", "before")


def _reject(why):
    raise ValueError(why)


def _text(value):
    return isinstance(value, str) and bool(value)


def _flow_of(stored):
    return {k: v for k, v in stored.items() if k not in FLOW_ONLY}


def _active(task):
    """The stored flow when it belongs to the task's attempt and the task is not closed, else None."""
    flow = task.get("flow")
    if isinstance(flow, dict) and flow.get("attempt") == task.get("attempt", 0) and task.get("stage") != "closed":
        return flow
    return None


class _Run:
    """One call: the copied state, the input, the commands so far."""

    def __init__(self, state, inp, now):
        self.state, self.inp, self.now = state, inp, now
        self.commands = []

    def command(self, type_, task, **fields):
        self.commands.append(dict(id=f"{self.inp['id']}.c{len(self.commands)}", type=type_, task=task, **fields))

    def outcome(self, ok, reason=None):
        extra = {"reason": reason} if reason else {}
        self.command("outcome", self.inp.get("task"), input=self.inp["id"], ok=ok, **extra)

    def task(self, n):
        task = (self.state.get("tasks") or {}).get(n)
        if not isinstance(task, dict):
            _reject(f"task {n} is not registered")
        return task

    def need(self, n, need):
        self.state["needs"] = [x for x in self.state.get("needs") or [] if x.get("id") != need["id"]] + [need]
        self.command("notify", n, need=need)

    def drop_needs(self, keep):
        self.state["needs"] = [x for x in self.state.get("needs") or [] if keep(x.get("id", ""))]

    def commit(self, n, task, old, new, actions, skip=None):
        """Store the new flow, and derive stage, stops, launches and needs from the change."""
        old = old or {}
        kept = {a["id"] for a in new["open"]}
        for a in old.get("open", []):
            if a["id"] != skip and a["id"] not in kept:
                self.command("stop", n, action=a["id"])
        task.update(flow=new, updated=self.now)
        attempt = task.get("attempt", 0)
        for a in actions:
            fields = {k: v for k, v in a.items() if k not in ("id", "status")}
            self.commands.append(dict(id=a["id"], type="launch", task=n, attempt=attempt, action=a["id"], **fields))
        if new.get("pr"):
            task["pr"] = new["pr"]
        step = new["step"]
        task["stage"] = {"done": "pr-review", "blocked": "blocked", "failed": "failed"}.get(step, "implementation")
        old_wait = _waiting(old)
        new_wait = _waiting(new)
        if old_wait and old_wait != new_wait:
            self.drop_needs(lambda i: i != old_wait)
        if new_wait and new_wait != old_wait:
            text = (self.inp.get("data") or {}).get("data", {}).get("text") if self.inp["type"] == "result" else None
            kind = new["continuation"].get("kind")
            self.need(n, {"id": new_wait, "text": text if _text(text) else f"{new.get('question')} on {kind}",
                          "task": n, "since": self.now, "kind": "question", "reply": "board"})
        if step in ("blocked", "failed"):
            if self.inp["type"] != "state-change" and (old.get("step") != step or old.get("reason") != new.get("reason")):
                self.need(n, {"id": f"stop-{n}-a{attempt}", "task": n, "since": self.now,
                              "text": f"task {n} {step}: {new.get('reason', 'stopped')}"})
        else:
            self.drop_needs(lambda i: not i.startswith(f"stop-{n}-"))


def _waiting(flow):
    cont = flow.get("continuation")
    return cont["id"] if flow.get("step") == "waiting" and isinstance(cont, dict) else None


def _decide(run, n, task, event):
    """Apply one flow event to the stored flow of the task, as `flowy-state decide` does."""
    stored = task["flow"]
    flow, config = _flow_of(stored), stored.get("config")
    try:
        flowy_flow.check(flow, config)
    except ValueError as exc:
        _reject(f"stored flow of task {n}: {exc}")
    try:
        new, actions = flowy_flow.decide(flow, event, config)
    except (ValueError, RecursionError):
        new, actions = dict(flow, step="blocked", reason="invalid event data", open=[]), []
    new["config"] = config
    if new["step"] in ("blocked", "failed"):
        new["before"] = flow
    new["last"] = {"event": event["id"], "step": new["step"], "actions": [a["id"] for a in actions]}
    run.commit(n, task, stored, new, actions, skip=event["action"])


def _flow_event(run, n, typ, action, data):
    return {"v": "1.1", "id": run.inp["id"], "feature": run.state.get("feature") or run.inp.get("feature"),
            "task": n, "attempt": run.task(n).get("attempt", 0), "type": typ,
            "producer": {"role": "coordinator"}, "ts": run.now, "action": action, "data": data}


def _ignore(run, n, task, why, reply=False):
    """Leave the flow as it is; record `flow.last.event` and `flow.last.refused`, and with `reply` an outcome."""
    flow = task.get("flow")
    if isinstance(flow, dict):
        flow["last"] = dict(flow.get("last") or {}, event=run.inp["id"], refused=why)
    if reply:
        run.outcome(False, why)


def _on_result(run):
    n, inp = run.inp["task"], run.inp
    task = run.task(n)
    data = inp["data"]
    if not (_text(data.get("action")) and _text(data.get("type")) and isinstance(data.get("data", {}), dict)):
        _reject("result needs data.action, data.type and data.data")
    if inp.get("attempt") != task.get("attempt", 0) or _active(task) is None:
        return _ignore(run, n, task, "the flow is not active for this attempt")
    if not any(a.get("id") == data["action"] for a in task["flow"].get("open", [])):
        return _ignore(run, n, task, "the action is not open")
    _decide(run, n, task, _flow_event(run, n, data["type"], data["action"], data.get("data", {})))


def _on_answer(run):
    n, inp = run.inp["task"], run.inp
    task = run.task(n)
    data = inp["data"]
    if not (_text(data.get("action")) and isinstance(data.get("text"), str)):
        _reject("answer needs data.action and data.text")
    if inp.get("attempt") != task.get("attempt", 0) or _active(task) is None:
        return _ignore(run, n, task, "the flow is not active for this attempt", reply=True)
    if _waiting(task["flow"]) != data["action"]:
        return _ignore(run, n, task, "no answer is expected", reply=True)
    _decide(run, n, task, _flow_event(run, n, "answered", data["action"], {"answer": data["text"]}))
    run.outcome(True)


def _config_for(run, payload):
    config = payload.get("config", (run.state.get("coordinator") or {}).get("config"))
    if not isinstance(config, dict):
        _reject("no flow config: give payload.config or coordinator.config")
    return config


def _start(run, n, task, payload):
    stored = task.get("flow")
    follows_up = payload.get("pr_round") is not None and isinstance(stored, dict) and stored.get("step") == "done"
    if _active(task) is not None and not follows_up:
        _reject(f"task {n} already has an active flow")
    old = task.get("attempt", 0)
    flow = {"feature": run.state.get("feature"), "task": n, "attempt": old + 1, "step": "start", "open": [],
            "count": 0}
    if payload.get("pr_round") is not None:  # a new attempt of a finished flow, beginning with pr-fix (ADR 0041)
        rnd = payload["pr_round"]
        if not (isinstance(stored, dict) and stored.get("step") == "done" and stored.get("pr")):
            _reject(f"the flow of task {n} is not done with a pull request")
        if not (isinstance(rnd, dict) and type(rnd.get("round")) is int and isinstance(rnd.get("only", []), list)):
            _reject("pr_round needs round and only")
        config = stored.get("config")
        flow.update(pr=stored["pr"], reviewed=True, pr_round={"round": rnd["round"], "only": rnd.get("only", [])})
        event = _flow_event(run, n, "pr-round", "pr-round",
                            {"round": rnd["round"], "only": rnd.get("only", []),
                             "escalate": bool(rnd.get("escalate", False))})
    else:
        config = _config_for(run, payload)
        event = _flow_event(run, n, "claim-next", "claim-next", {})
    event["attempt"] = old + 1
    try:
        flowy_flow.check(flow, config)
        new, actions = flowy_flow.decide(flow, event, config)
    except ValueError as exc:
        _reject(f"task {n}: {exc}")
    new["config"] = config
    new["last"] = {"event": event["id"], "step": new["step"], "actions": [a["id"] for a in actions]}
    task["attempt"] = old + 1
    run.commit(n, task, None, new, actions)
    run.drop_needs(lambda i: not i.startswith(f"stop-{n}-"))


def _retry(run, n, task):
    stored = _active(task)
    if stored is None:
        _reject(f"task {n} has no active flow")
    flow, config = _flow_of(stored), stored.get("config")
    attempt = task.get("attempt", 0) + 1
    try:
        flowy_flow.check(flow, config)
        new, actions = flowy_flow.resume(flow, stored.get("before"), attempt, run.inp["id"], config)
        flowy_flow.check(new, config)
    except ValueError as exc:
        _reject(f"task {n}: {exc}")
    new["config"] = config
    new["last"] = {"event": run.inp["id"], "step": new["step"], "actions": [a["id"] for a in actions]}
    task["attempt"] = attempt
    run.commit(n, task, stored, new, actions)


def _on_request(run):
    data = run.inp["data"]
    kind, payload = data.get("kind"), data.get("payload")
    if not isinstance(payload, dict):
        _reject("request needs data.payload")
    if kind not in ("start-task", "retry"):
        _reject(f"request kind {kind!r} is handled by the feature level rules")
    n = str(payload.get("task"))
    task = run.task(n)
    run.inp["task"] = n
    (_start(run, n, task, payload) if kind == "start-task" else _retry(run, n, task))
    run.outcome(True)


def _stop_flow(run, n, task, stage):
    """The board ended the task: stop what runs, keep the flow so that a retry continues from it."""
    stored = task.get("flow")
    if isinstance(stored, dict) and stored.get("step") not in ENDED and _active(task) is not None:
        flow = _flow_of(stored)
        new = dict(flow, step="blocked", reason=f"stage set to {stage}", open=[])
        new.update(config=stored.get("config"), before=flow,
                   last={"event": run.inp["id"], "step": "blocked", "actions": []})
        run.commit(n, task, stored, new, [])
    elif isinstance(stored, dict):
        for a in stored.get("open", []):
            run.command("stop", n, action=a["id"])


def _on_state_change(run):
    data = run.inp["data"]
    op = data.get("op")
    if op == "task":
        n = str(data.get("task"))
        task = run.task(n)
        run.inp["task"] = n
        values = data.get("set")
        if not (isinstance(values, dict) and values and set(values) <= set(TASK_KEYS)):
            _reject(f"task set needs keys of {', '.join(TASK_KEYS)}")
        if "stage" in values and values["stage"] not in TASK_STAGES:
            _reject(f"unknown task stage {values['stage']!r}")
        stage = values.get("stage")
        if stage in STOP_STAGES:
            _stop_flow(run, n, task, stage)
        task.update(values, updated=run.now)
    elif op == "stage":
        if data.get("stage") not in FEATURE_STAGES:
            _reject(f"unknown feature stage {data.get('stage')!r}")
        run.state["stage"] = data["stage"]
    elif op == "phase":
        if data.get("phase") not in PHASES:
            _reject(f"unknown phase {data.get('phase')!r}")
        run.state["phase"] = data["phase"]
    else:
        _reject(f"state-change op {op!r} is not handled by step")
    run.outcome(True)


def _check_envelope(inp, state):
    if not isinstance(inp, dict) or inp.get("v") != VERSION:
        _reject(f"input is not a {VERSION} object")
    if not (isinstance(inp.get("id"), str) and ID_RE.fullmatch(inp["id"])):
        _reject("input id is not valid")
    if inp.get("type") not in TYPES:
        _reject(f"unknown input type {inp.get('type')!r}")
    if not isinstance(inp.get("data"), dict):
        _reject("input data is not an object")
    if inp.get("feature") and state.get("feature") and inp["feature"] != state["feature"]:
        _reject("input belongs to another feature")
    if inp["type"] in ("result", "answer"):
        if not _text(inp.get("task")):
            _reject(f"{inp['type']} needs a task")
        if type(inp.get("attempt")) is not int or inp["attempt"] < 0:
            _reject(f"{inp['type']} needs an attempt of 0 or more")


HANDLERS = {"result": _on_result, "answer": _on_answer, "request": _on_request, "state-change": _on_state_change}


def step(state, input, now):  # noqa: A002 (the name of docs/coordinator.md)
    """Handle one input. Returns (new state, commands); neither argument is changed."""
    if not isinstance(state, dict):
        _reject("state is not an object")
    if not _text(now):
        _reject("now is not a time string")
    _check_envelope(input, state)
    seen = (state.get("coordinator") or {}).get("seen") or []
    if input["id"] in seen:
        return deepcopy(state), []  # a replay changes nothing (AC-2)
    handler = HANDLERS.get(input["type"])
    if handler is None:
        _reject(f"input type {input['type']!r} is handled by the feature level rules")
    run = _Run(deepcopy(state), deepcopy(input), now)
    handler(run)
    coord = run.state.setdefault("coordinator", {})
    coord["seen"] = ((coord.get("seen") or []) + [input["id"]])[-SEEN_MAX:]
    coord["seq"] = coord.get("seq", 0) + 1
    run.state["updated"] = now
    return run.state, run.commands
