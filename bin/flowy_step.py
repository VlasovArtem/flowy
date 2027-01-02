"""A feature as a pure function (ADR 0057, docs/coordinator.md).

step(state, input, now) -> (state', commands)

No file, clock, network or process: `now` is an ISO time string given by the caller, the input and the state are
plain decoded JSON, and neither is changed.

One input, one call. `step` is the only owner of `coordinator.seen` and `coordinator.seq`: it adds the id and bumps
the number once per input, and an input already in `seen` changes nothing and returns no commands (AC-2). `seen`
is a list of ids; it cannot tell "the same id with another payload", so a replay is a no-op whatever its payload.

Commands are stored in `coordinator.outbox` by `step` itself, in the same value as the state: the loop saves the
state (one write) and then runs the outbox, so a crash between save and run loses nothing and a replay adds
nothing. The returned list is the new commands of this call. `outbox_done` removes the commands that ran.

What happens after a handled input, in this order: the needs of closed dependencies and the budget
(`flowy_schedule.needs`), the starts that the rules of `flowy_schedule.plan` allow (the cap `coordinator.cap`, 2 when
not set or bad; dependencies that are merged or released; the open plan approval; open start and retry requests in
order; the budget `budget_usd` against `coordinator.cost`, for automatic picks only), a PR round that a stored PR
observation still wants, and the timers (`coordinator.timers`: an `action-timeout` per open action, due = now +
the action's timeout; a `wake` is consumed when it fires; a recurring `pr-poll` while a task PR is open, every
`coordinator.pr_poll` seconds (a fact the loop hands over and never saves), one `poll-pr` per open task PR; its firings
are not kept in `seen`, the `due` of the input must match the stored timer). `due_inputs` turns due timers into `timer` inputs (id `timer-<timer id>-<digits of its due time>`, so a re-added timer fires again).

Merge of task PRs (ADR 0084). With the fact `coordinator.merge_task_prs` (true; the loop hands it over, never saved)
every input ends by emitting one `merge-pr` command per task that qualifies: the stored PR observation is open, its
base is the feature `branch`, it is not `changes requested`, CI passed, no unresolved thread; the flow is `done`
at stage `pr-review` with no open finding recorded at its end (`task.finished`, of this attempt) and no review
limit stop (`task.review_limit`); no request or need of the task is open, and the task is not held by a close
(`coordinator.closing`). A missing or mistyped fact means no merge. `task.merge.head` is the last head tried and
`task.merge_tried` every head tried: one attempt per head commit. The rule runs in `_after` before `_schedule` (the
plan said after): an open request the scheduler would close must still refuse the merge of this input.

Errors. A rejected input raises ValueError (the loop moves it to inbox/rejected/): garbage, an unknown task, a
request that is malformed or does not apply. A *task level* fault does not raise, it blocks that one task (AC-4):
a stored flow that does not pass `flowy_flow.check` (`TaskError`), and any ValueError while a scheduled start or
PR round of one task is applied. The task gets stage `blocked`, the reason as its note, a need `stop-<n>-a<attempt>`
and a `notify`; its open actions are stopped, the flow is kept so that a retry continues; the other tasks go on
and the input counts as handled. A scheduled start that fails also closes its request.

Cost and budget: the loop must keep `coordinator.cost` (`{"total": usd}` or `{"error": why}`) up to date. When
`budget_usd` is set and there is no readable cost, automatic starts stop and a `budget` need is raised (the rule of
`flowy_schedule.budget_stop`); requests still start. Without `budget_usd` the cost is not looked at. `budget_usd`
changes through the state-change op `budget`; the loop refreshes `coordinator.cost` with `flowy_route.feature_cost`
before `recover` and before each step while a budget is set or the input sets one.

Clocks and ids: `now` must be a naive ISO time (no offset); a time with an offset raises ValueError in `step`,
`due_inputs` and `recover`, and a stored `due` that is not naive or not readable counts as due. Ids built from
another id (`timer-<timer id>`, `recover-<action>`) are cut to `<prefix>-<32 hex of sha256>` when they would pass
the 100 characters of ID_RE; the full id stays in the data.

Recovery is `recovery` and `recover`: process facts in, decisions or commands and state changes out.

Input types: result, answer, request (start-task, retry, add-task, revise-plan), pr-state, state-change and timer.
A start-task request is recorded as `r<seq>` and started by the scheduler (it may wait: `waiting` says why); a
start with `pr_round` (a round starts only on such a request, never on a `pr-state`), a start of a task that is not fresh and a retry of a flow that has not stopped are applied at
once (they take no new slot or are rejected). The flow ids of a start the input did not name are `<input id>-s<n>`.

`flowy_flow.decide` stays the only decider of a task flow. The flow of a task is stored as
`state["tasks"][n]["flow"]`, with `config` (the flow config), `last` and, for a blocked or failed flow, `before`
next to it, as `flowy-state flow-start` and `decide` store it today. An input that is stale or unexpected is not an
error: it adds its id to `seen`, bumps `seq`, sets the feature `updated`, and records `flow.last.event` and
`flow.last.refused` (an ignored answer also gets an `outcome` command).
"""
import hashlib
import re
from copy import deepcopy
from datetime import datetime, timedelta, timezone

import flowy_feature_pr_state
import flowy_flow
import flowy_schedule

ID_RE = re.compile(r"[A-Za-z0-9._-]{1,100}")  # same as flowy_events.ID_RE
VERSION = "coord-1"
SEEN_MAX = 500
MAX_TEXT = 2000  # same as flowy_events.MAX_TEXT
TYPES = ("result", "answer", "request", "pr-state", "state-change", "timer", "need-result")
ENDED = ("done", "blocked", "failed")
PAUSE_REASON = "paused by the developer"  # same as PAUSE_REASON (this module imports no I/O)
TASK_KEYS = ("stage", "title", "issue", "pr", "branch", "base", "session", "note", "worktree", "depends",
             "run_in", "runner", "plan_hash", "flowy_version")
TASK_STAGES = ("todo", "implementation", "ai-review", "pr-review", "testing", "release-ready", "merged",
               "released", "failed", "blocked", "stalled", "closed")
STOP_STAGES = ("blocked", "failed", "closed")  # a board stage that ends the running flow
FEATURE_STAGES = ("todo", "planning", "decomposition", "in-progress", "release-ready", "released", "closed")
PHASES = ("specs", "plan", "approved", "running", "waiting-review", "fixing", "merged", "synced", "done")
FLOW_ONLY = ("config", "last", "before")
TERMINAL = flowy_schedule.TERMINAL  # merged, released, closed
PR_STATES = ("open", "merged", "closed")
PR_CIS = ("pending", "passed", "failed", "none")
TIMER_KINDS = ("action-timeout", "wake", "pr-poll", "need-session", "wrapup")
WRAPUP_TIMEOUT = 1200  # seconds the wrap-up helper has to send its result (above the sum of its own step limits)
WRAPUP_RETRY = 300  # seconds before a failed wrap-up runs again
WRAPUP_MAX = 5  # attempts of one wrap-up
PR_POLL_ID = "pr-poll"
DEFAULT_PR_POLL = 120  # seconds between the polls of the open task PRs (coordinator.pr_poll_seconds)
NEED_KEYS = ("id", "text", "task", "options", "reply", "to", "poll", "kind")
FEATURE_KEYS = ("branch", "pr", "pr_issues")
REPO_RE = re.compile(r"[A-Za-z0-9._-]+/[A-Za-z0-9._-]+")
REQUEST_ID_RE = re.compile(r"r[0-9]+")
DEFAULT_CAP = 2
RETRY_OPTION, LEAVE_OPTION = "retry", "leave it"
NEED_SESSION_CAP = 2  # need sessions per task
STOP_RE = re.compile(r"stop-([0-9]+)-a([0-9]+)")


def _reject(why):
    raise ValueError(why)


class TaskError(ValueError):
    """A fault of one task's stored data: `step` blocks that task instead of rejecting the input."""

    def __init__(self, n, why):
        super().__init__(why)
        self.task = n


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


def _pause_refusal(task, needs=None, n=None):
    """The reason why the task is not Running, or "" (same rule as flowy_events.pause_refusal)."""
    if task.get("stage") in TERMINAL:
        return f"task is {task['stage']}"
    flow = _active(task)
    if flow is None:
        return "the task has no active flow"
    if flow.get("paused"):
        return "the task is already paused"
    if flow.get("step") in ENDED or flow.get("step") == "waiting":
        return f"the flow is {flow.get('step')}"
    if n is not None and any(isinstance(x, dict) and str(x.get("task")) == str(n) and "answer" not in x
                             for x in needs or []):
        return "the task waits for a response"
    return ""


class _Run:
    """One call: the copied state, the input, the commands so far."""

    def __init__(self, state, inp, now):
        self.state, self.inp, self.now = state, inp, now
        self.commands = []
        self.reply = None  # (ok, reason) of the outcome command, emitted last
        self.value = None  # what the caller prints when the input is accepted (the id of a new request)
        self.no_schedule = False  # a close release: the next input schedules, not this one
        self.events = []  # the flow events of the accepted results and answers, for events.jsonl

    def eid(self, n):
        """The id the flow events of task n get: the input id, or `<input id>-s<n>` for a task it did not name."""
        return self.inp["id"] if str(self.inp.get("task")) == str(n) else f"{self.inp['id']}-s{n}"

    def command(self, type_, task, **fields):
        self.commands.append(dict(id=f"{self.inp['id']}.c{len(self.commands)}", type=type_, task=task, **fields))

    def outcome(self, ok, reason=None):
        self.reply = (ok, reason)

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
        if old.get("paused") and not new.get("paused") and task.get("note") == PAUSE_REASON:
            task["note"] = ""
        task["stage"] = {"done": "pr-review", "blocked": "blocked", "failed": "failed"}.get(step, "implementation")
        old_wait = _waiting(old)
        new_wait = _waiting(new)
        if old_wait and old_wait != new_wait:
            self.drop_needs(lambda i: i != old_wait)
        if new_wait and new_wait != old_wait:
            text = (self.inp.get("data") or {}).get("data", {}).get("text") if self.inp["type"] == "result" else None
            kind = new["continuation"].get("kind")
            need = {"id": new_wait, "text": text if _text(text) else f"{new.get('question')} on {kind}",
                    "task": n, "since": self.now, "kind": "question", "reply": "board"}
            if new.get("question") == "visual-ok":  # the need kind comes from the flow, never from the event's data
                need.update(kind="visual-ok", poll=True, options=list(flowy_flow.VISUAL_OK_OPTIONS))
            self.need(n, need)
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
    valid = True  # False: the event data was invalid, so the event is not a normal flow event and is not logged
    try:
        flowy_flow.check(flow, config)
    except ValueError as exc:
        raise TaskError(n, f"stored flow of task {n}: {exc}") from None
    try:
        new, actions = flowy_flow.decide(flow, event, config)
    except (ValueError, RecursionError):
        new, actions = dict(flow, step="blocked", reason="invalid event data", open=[]), []
        valid = False
    new["config"] = config
    if new["step"] in ("blocked", "failed"):
        new["before"] = flow
    _record_end(task, event, new)
    new["last"] = {"event": event["id"], "step": new["step"], "actions": [a["id"] for a in actions]}
    run.commit(n, task, stored, new, actions, skip=event["action"])
    return valid


def _record_end(task, event, new):
    """What the merge rule needs of the end of a flow (ADR 0084): the open findings and a stop at the review limit."""
    if event.get("type") == "final-checked" and new.get("step") == "done":
        found = [f.get("id") for f in new.get("unresolved") or []
                 if isinstance(f, dict) and f.get("severity") in ("critical", "major")]
        task["finished"] = {"attempt": task.get("attempt", 0), "open": sorted(str(i) for i in found)}
    elif new.get("step") in ("blocked", "failed") and str(new.get("reason", "")).startswith("review limit"):
        task["review_limit"] = True


def _flow_event(run, n, typ, action, data):
    return {"v": "1.1", "id": run.eid(n), "feature": run.state.get("feature") or run.inp.get("feature"),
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
    event = _flow_event(run, n, data["type"], data["action"], data.get("data", {}))
    if _decide(run, n, task, event):
        run.events.append(event)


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
    event = _flow_event(run, n, "answered", data["action"], {"answer": data["text"]})
    if _decide(run, n, task, event):
        run.events.append(event)
        fact = _plan_fact(run, n)
        if fact is not None and fact.get("scope") == data["action"]:
            _store_hash(task, fact)
    run.outcome(True)


def _plan_fact(run, n):
    """`coordinator.plans` (task -> `{hash, config}` or `{hash, error}`, optional `scope`) are facts the coordinator
    reads from each `0_plan.md` before the step; the coordinator never saves them."""
    fact = ((run.state.get("coordinator") or {}).get("plans") or {}).get(str(n))
    return fact if isinstance(fact, dict) else None


def _plan_config(run, n):
    """The config of the task's plan, or None when there is no plan fact; an error in the plan rejects."""
    fact = _plan_fact(run, n)
    if fact is None:
        return None
    if fact.get("error"):
        _reject(f"task {n}: {fact['error']}")
    return fact["config"] if isinstance(fact.get("config"), dict) else None


def _store_hash(task, fact):
    if isinstance(fact, dict) and isinstance(fact.get("hash"), str) and fact["hash"]:
        task["plan_hash"] = fact["hash"]


def _config_for(run, payload, n=None):
    config = payload.get("config")
    if not isinstance(config, dict) and n is not None:
        config = _plan_config(run, n)
    if not isinstance(config, dict):
        config = payload.get("config", (run.state.get("coordinator") or {}).get("config"))
    if not isinstance(config, dict):
        _reject("no flow config: give payload.config or coordinator.config")
    return config


def _first_start(run, task):
    """Record the task's first start once: a stored non-empty run.started is never changed."""
    stored = task.get("run")
    if not isinstance(stored, dict):
        stored = {}
    if not stored.get("started"):
        task["run"] = {**stored, "started": run.now}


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
        if task.get("stage") in ("merged", "released", "closed") or (
                task.get("stage") == "failed" and flowy_schedule.CLOSED_NOTE_RE.fullmatch(str(task.get("note") or ""))):
            _reject(f"task {n} is {task.get('stage')}: no round")
        if "attempt" in rnd and rnd["attempt"] != stored.get("attempt"):
            _reject(f"task {n} moved on since the round was checked: attempt {stored.get('attempt')}")
        if "pr" in rnd and str(rnd["pr"]) != str(stored["pr"]):
            _reject(f"task {n} has another pull request than the one checked")
        config = _plan_config(run, n) or stored.get("config")
        extra = {}
        if "ci" in rnd:
            if type(rnd["ci"]) is not bool:
                _reject("pr_round.ci must be true or false")
            extra["ci"] = rnd["ci"]
        if "id" in rnd:
            if not (isinstance(rnd["id"], str) and ID_RE.fullmatch(rnd["id"])):
                _reject("pr_round.id is not a usable name")
            extra["id"] = rnd["id"]
        if "checks" in rnd:
            ch = rnd["checks"]
            if not (isinstance(ch, list) and len(ch) <= 20 and all(_text(c) for c in ch)):
                _reject("pr_round.checks must be a list of at most 20 names")
            extra["checks"] = ch
        flow.update(pr=stored["pr"], reviewed=True,
                    pr_round={"round": rnd["round"], "only": rnd.get("only", []), **extra})
        event = _flow_event(run, n, "pr-round", "pr-round",
                            {"round": rnd["round"], "only": rnd.get("only", []),
                             "escalate": bool(rnd.get("escalate", False))})
    else:
        config = _config_for(run, payload, n)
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
    _first_start(run, task)
    _store_hash(task, _plan_fact(run, n))
    run.commit(n, task, None, new, actions)
    run.drop_needs(lambda i: not i.startswith(f"stop-{n}-"))


def _reviews_again(new, actions, config, old_config, event_id):
    """A resumed flow copies its open review actions; with another reviewer list (the plan changed) the review round
    starts again with the new reviewers, so that no reviewer is skipped before ship. Returns the actions to launch."""
    reviews = [a for a in new.get("open", []) if a.get("kind") == "review"]
    if not reviews:
        return actions
    names = [*config.get("reviewers", []), *(["design"] if (new.get("visual") or {}).get("screens") else [])]
    if (old_config or {}).get("reviewers") == config.get("reviewers"):
        return actions
    if new.get("continuation"):
        raise ValueError("the reviewers changed while a review question is open: answer it first")
    template = {k: v for k, v in reviews[0].items() if k not in ("id", "name", "status")}
    others = [a for a in new["open"] if a.get("kind") != "review"]
    opened = [dict(template, name=name, id=f"{event_id}.{i}", status="pending") for i, name in enumerate(names)]
    for i, a in enumerate(others):
        opened.append(dict(a, id=f"{event_id}.{len(names) + i}"))
    new["open"] = opened
    new["count"] = len(opened)
    new.pop("findings", None)
    return [dict(a) for a in opened]


def _retry(run, n, task):
    stored = _active(task)
    if stored is None:
        _reject(f"task {n} has no active flow")
    flow, config = _flow_of(stored), _plan_config(run, n) or stored.get("config")
    attempt = task.get("attempt", 0) + 1
    try:
        flowy_flow.check(flow, config)
        new, actions = flowy_flow.resume(flow, stored.get("before"), attempt, run.eid(n), config)
        actions = _reviews_again(new, actions, config, stored.get("config"), run.eid(n))
        flowy_flow.check(new, config)
    except ValueError as exc:
        _reject(f"task {n}: {exc}")
    new["config"] = config
    new["last"] = {"event": run.eid(n), "step": new["step"], "actions": [a["id"] for a in actions]}
    task["attempt"] = attempt
    _first_start(run, task)
    _store_hash(task, _plan_fact(run, n))
    run.commit(n, task, stored, new, actions)


def _next_rid(state):
    """The id of the next request: `r<k>`, k above the sequence number and every stored request number."""
    numbers = [(state.get("coordinator") or {}).get("seq", 0)]
    numbers += [int(r["id"][1:]) for r in state.get("requests") or []
                if isinstance(r, dict) and isinstance(r.get("id"), str) and REQUEST_ID_RE.fullmatch(r["id"])]
    return f"r{max(numbers) + 1}"


def _add_request(run, kind, payload):
    """Append an open request with the next id; `run.value` stays as it is. Returns the id."""
    rid = _next_rid(run.state)
    run.state.setdefault("requests", []).append(
        {"id": rid, "kind": kind, "payload": payload, "status": "open", "since": run.now})
    return rid


def _record(run, kind, payload):
    run.value = _add_request(run, kind, payload)


def _check_add_task(run, payload):
    for key in ("title", "what"):
        if not (isinstance(payload.get(key), str) and payload[key].strip()):
            _reject(f"add-task: {key} must be a non-empty string")
    deps = payload.get("depends_on")
    tasks = run.state.get("tasks") or {}
    if not (isinstance(deps, list) and all(type(d) is int and str(d) in tasks for d in deps)
            and len(set(deps)) == len(deps)):
        _reject("add-task: depends_on must be a list of existing task numbers without duplicates")


def _check_start(run, n, payload):
    """The request is valid now, so that a scheduled start later has no reason to refuse it."""
    config = _config_for(run, payload, n)
    try:
        flowy_flow.check({"feature": run.state.get("feature"), "task": n, "attempt": 1, "step": "start",
                          "open": [], "count": 0}, config)
    except ValueError as exc:
        _reject(f"task {n}: {exc}")


def _on_request(run):
    data = run.inp["data"]
    kind, payload = data.get("kind"), data.get("payload")
    if not isinstance(payload, dict):
        _reject("request needs data.payload")
    if kind in ("add-task", "revise-plan"):  # for the orchestrator to act on: recorded, left open
        if kind == "add-task":
            _check_add_task(run, payload)
        elif not (isinstance(payload.get("text"), str) and payload["text"].strip()):
            _reject("revise-plan: text must be a non-empty string")
        _record(run, kind, payload)
        return run.outcome(True)
    if kind not in ("start-task", "retry"):
        _reject(f"request kind {kind!r} is not known")
    n = str(payload.get("task"))
    task = run.task(n)
    run.inp["task"] = n
    if kind == "start-task" and payload.get("worktree") is False:
        _reject("a coordinator task always uses a worktree")
    if n in _closing(run.state):  # a close is under way: nothing starts, retries or gets a PR round
        return run.outcome(False, f"task {n} is being closed")
    if kind == "retry":
        seen = payload.get("seen")
        if isinstance(seen, dict) and seen.get("stopped") is True and not (
                flowy_schedule.stopped(task) and seen.get("attempt") == (task.get("attempt") or 0)):
            _reject(f"task {n} was continued or changed: look again")
        if flowy_schedule.stopped(task):  # it takes a slot again: the scheduler continues it
            _record(run, kind, payload)
        else:
            _retry(run, n, task)
    elif payload.get("pr_round") is None and task.get("stage") == "todo" and not task.get("attempt"):
        _check_start(run, n, payload)
        _record(run, kind, payload)
    else:  # a PR round takes no new slot; the others are refused by _start
        _start(run, n, task, payload)
    run.outcome(True)


def _stop_flow(run, n, task, stage, reason=None, paused=False):
    """The board (or a fault) ended the task: stop what runs, keep the flow so that a retry continues from it."""
    stored = task.get("flow")
    if isinstance(stored, dict) and stored.get("step") not in ENDED and _active(task) is not None:
        flow = _flow_of(stored)
        new = dict(flow, step="blocked", reason=reason or f"stage set to {stage}", open=[])
        if paused:
            new.update(paused=True, reason=PAUSE_REASON)
        new.update(config=stored.get("config"), before=flow,
                   last={"event": run.inp["id"], "step": "blocked", "actions": []})
        run.commit(n, task, stored, new, [])
    elif isinstance(stored, dict):
        for a in stored.get("open", []):
            run.command("stop", n, action=a["id"])


def _dep_list(value):
    """A list of task numbers (ints or digit strings) as ints, or None when `value` is not one."""
    if not isinstance(value, list):
        return None
    out = []
    for d in value:
        if (type(d) is int and d >= 0) or (isinstance(d, str) and d.isdigit()):
            out.append(int(d))
        else:
            return None
    return out


def _check_task_values(values):
    """Check the value of every key; returns the values with `depends` as a list of ints."""
    values = dict(values)
    for key, value in values.items():
        if key == "stage" and value not in TASK_STAGES:
            _reject(f"unknown task stage {value!r}")
        elif key in ("issue", "pr") and value != "" and not (type(value) is int and value > 0):
            _reject(f"{key} must be a whole number from 1 up")
        elif key == "depends":
            if _dep_list(value) is None:
                _reject("depends must be a list of task numbers")
            values[key] = _dep_list(value)
        elif key == "runner" and value not in ("model", "tick"):
            _reject("runner must be model or tick")
        elif key == "run_in" and value not in ("worktree", "checkout"):
            _reject("run_in must be worktree or checkout")
        elif key not in ("stage", "issue", "pr", "depends", "runner", "run_in") and not (
                isinstance(value, str) and len(value) <= MAX_TEXT and "\n" not in value and "\r" not in value):
            _reject(f"{key} must be one line of text of at most {MAX_TEXT} characters")
    return values


def _task_set(run, n, task, values):
    if not (isinstance(values, dict) and values and set(values) <= set(TASK_KEYS)):
        _reject(f"task set needs keys of {', '.join(TASK_KEYS)}")
    values = _check_task_values(values)
    if values.get("stage") in STOP_STAGES:
        _stop_flow(run, n, task, values["stage"])
    for key in ("issue", "pr"):  # "" clears them
        if values.get(key) == "":
            del values[key]
            task.pop(key, None)
    task.update(values, updated=run.now)


def _find_need(run, nid):
    return next((x for x in run.state.get("needs") or [] if x.get("id") == nid), None)


def _op_task(run, data):
    n = str(data.get("task"))
    tasks = run.state.setdefault("tasks", {})
    if n not in tasks:  # `flowy-state task <new n> ...` registers the task, as it does today
        if not re.fullmatch(r"[0-9]{1,9}", n):
            _reject(f"task {n!r} is not a task number")
        tasks[n] = {"stage": "todo", "created": run.now}
    task = run.task(n)
    run.inp["task"] = n
    _task_set(run, n, task, data.get("set"))


def _op_stage(run, data):
    if data.get("stage") not in FEATURE_STAGES:
        _reject(f"unknown feature stage {data.get('stage')!r}")
    run.state["stage"] = data["stage"]


def _op_phase(run, data):
    if data.get("phase") not in PHASES:
        _reject(f"unknown phase {data.get('phase')!r}")
    run.state["phase"] = data["phase"]


def _op_event_done(run, data):
    n, event = str(data.get("task")), data.get("event")
    if n not in run.state.get("tasks", {}):
        _reject(f"task {n} is not registered")
    if not (isinstance(event, str) and event):
        _reject("event-done needs an event id")
    handled = run.task(n).setdefault("handled", [])
    if event not in handled:
        handled.append(event)


def _op_need(run, data):
    need = data.get("need")
    if not (isinstance(need, dict) and set(need) <= set(NEED_KEYS) and isinstance(need.get("id"), str)
            and ID_RE.fullmatch(need["id"]) and _text(need.get("text"))):
        _reject("need needs an id and a text, and only keys of " + ", ".join(NEED_KEYS))
    if need.get("kind", "question") not in ("question", "plan-review", "visual-ok") or need.get("reply", "board") != "board":
        _reject("need kind is question, plan-review or visual-ok, reply is board")
    need = dict({"task": None}, **need, since=run.now)
    run.need(need["task"], need)


def _op_answer(run, data):
    nid, delivery = data.get("id"), data.get("delivery")
    if not _text(nid):
        _reject("answer needs an id")
    if delivery is None and not _text(data.get("text")):
        _reject("answer needs text, or a delivery")
    if delivery not in (None, "sent", "failed") or (delivery == "failed" and not _text(data.get("reason"))):
        _reject("delivery is sent, or failed with a reason")
    need = _find_need(run, nid)
    if need is None:
        return run.outcome(False, f"no need {nid}")
    if delivery == "sent":
        need["delivery"] = "sent"
        need.pop("delivery_error", None)
    elif delivery == "failed":
        need.update(delivery="failed", delivery_error=" ".join(data["reason"].split()))
    elif need.get("poll") is True and "answer" in need:  # a polled need keeps its first answer
        return run.outcome(False, f"need {nid} is already answered")
    else:
        need.update(answer=" ".join(data["text"].split()), answered=run.now)
        need.pop("delivery", None)
        need.pop("delivery_error", None)


def _op_done(run, data):
    if not _text(data.get("id")):
        _reject("done needs an id")
    for need in run.state.get("needs") or []:
        answer = need.get("answer")
        if (need.get("id") == data["id"] and isinstance(answer, str)
                and ((data["id"] == "approve-plan" and answer.startswith("reviewed "))
                     or (data["id"] == "plan-ok" and answer == "Approve"))):
            run.state["plan_approval"] = {"need": data["id"], "answer": answer, "ts": run.now, "approver": "developer"}
    run.drop_needs(lambda i: i != data["id"])


def _op_request_done(run, data):
    rid = data.get("rid")
    if not (isinstance(rid, str) and REQUEST_ID_RE.fullmatch(rid)):
        _reject("request-done needs rid r<k>")
    request = next((r for r in run.state.get("requests") or [] if r.get("id") == rid), None)
    if request is None:
        return run.outcome(False, f"no request {rid}")
    flowy_schedule.end_request(request)


def _op_release(run, data):
    tasks = run.state.get("tasks") or {}
    stages = {n: t.get("stage") or "todo" for n, t in tasks.items()}
    if run.state.get("stage") == "closed":
        return run.outcome(False, "feature is closed")
    if all(s == "closed" for s in stages.values()):
        return run.outcome(False, "nothing to release")
    for n in _numbers(tasks):
        if stages[n] not in TERMINAL:
            return run.outcome(False, f"not release-ready: task {n} is {stages[n]}")
    for n, task in tasks.items():
        if stages[n] == "merged":
            task.update(stage="released", updated=run.now)
    run.state["stage"] = "released"


def _feature_pr_wanted(state):
    """The feature PR has work to do. A state the rule cannot read (a task issue that is not a number) is no work."""
    try:
        return bool(flowy_feature_pr_state.needs_run(state))
    except (ValueError, TypeError, AttributeError):
        return False


def _feature_pr(run, n=None):
    """The feature PR opens or changes: a background command. The helper checks again, so a repeat is harmless."""
    if _feature_pr_wanted(run.state):
        run.command("feature-pr", n if n is not None else _feature_pr_task(run.state))


def _feature_pr_task(state):
    tasks = state.get("tasks") or {}
    shipped = [n for n in _numbers(tasks) if isinstance(tasks[n], dict) and tasks[n].get("stage") in ("merged", "released")]
    return (shipped or _numbers(tasks) or [""])[0]


def _pollable(task):
    """A task whose pull request can still change: it has one and has not ended."""
    return bool(task.get("pr")) and task.get("stage") not in TERMINAL


def _timer_pollable(task):
    """A task the timer polls: `_pollable`, and not known to be closed (an explicit sync still detects a reopen)."""
    return _pollable(task) and (task.get("pr_state") or {}).get("state") != "closed"


def _poll_open(run, timer=False):
    """One `poll-pr` per task whose pull request is still open (`timer`: leave out the known closed ones)."""
    for n in _numbers(run.state.get("tasks") or {}):
        task = run.task(n)
        if (_timer_pollable if timer else _pollable)(task):
            run.command("poll-pr", n, pr=task["pr"])


def _pr_poll_seconds(state):
    """The interval fact the loop hands over (`coordinator.pr_poll`); None when it is missing (no poll timer)."""
    coord = state.get("coordinator") or {}
    if "pr_poll" not in coord:
        return None
    value = coord["pr_poll"]
    return value if type(value) is int and value >= 1 else DEFAULT_PR_POLL


def _sync_pr_poll(state, now):
    """Keep one recurring `pr-poll` timer while a task PR is open; take it away when none is."""
    coord = state.setdefault("coordinator", {})
    seconds = _pr_poll_seconds(state)
    timers = [t for t in coord.get("timers") or [] if t.get("kind") != "pr-poll"]
    stored = [t for t in coord.get("timers") or [] if t.get("kind") == "pr-poll"]
    tasks = state.get("tasks") or {}
    if seconds is not None and any(isinstance(t, dict) and _timer_pollable(t) for t in tasks.values()):
        timers += stored or [{"id": PR_POLL_ID, "kind": "pr-poll", "due": _stamp(_parse(now) + timedelta(seconds=seconds))}]
    if timers or "timers" in coord:
        coord["timers"] = timers


def _op_sync(run, data):
    """The merged pull requests come back as `pr-state` inputs: poll the ones that are still open."""
    _poll_open(run)
    _feature_pr(run)  # a failed or timed out update is tried again


def sync_wanted(state):
    """A sync has work: a task with a PR to poll, or a feature PR to open or update."""
    tasks = state.get("tasks") or {}
    return (any(isinstance(t, dict) and _pollable(t) for t in tasks.values())
            or _feature_pr_wanted(state))


def _op_feature(run, data):
    values = data.get("set")
    if not (isinstance(values, dict) and values and set(values) <= set(FEATURE_KEYS)):
        _reject(f"feature set needs keys of {', '.join(FEATURE_KEYS)}")
    if values.get("branch", "") != "" and not _text(values["branch"]):
        _reject("branch must be text")
    if values.get("pr", "") != "" and not (type(values["pr"]) is int and values["pr"] > 0):
        _reject("pr must be a number")
    if values.get("pr_issues", "") != "" and not (isinstance(values["pr_issues"], str)
                                                  and re.fullmatch(r"[0-9]+(,[0-9]+)*", values["pr_issues"])):
        _reject("pr_issues must be numbers joined by commas")
    if run.state.get("stage") == "closed":
        return run.outcome(False, "feature is closed")
    state = run.state
    if "pr" in values and "pr_issues" not in values and state.get("pr") != values["pr"]:
        state.pop("pr_issues", None)  # it belongs to the previous PR
    for key, value in values.items():
        if value == "":
            state.pop(key, None)
        else:
            state[key] = value


def _op_link(run, data):
    issue, repo, force = data.get("issue"), data.get("repo"), data.get("force", False)
    if (issue is None and repo is None) or type(force) is not bool:
        _reject("link needs an issue or a repo, and force is true or false")
    if issue is not None and not (type(issue) is int and issue > 0):
        _reject("issue must be a number")
    if repo is not None and not (isinstance(repo, str) and REPO_RE.fullmatch(repo)):
        _reject("repo must look like owner/name")
    state = run.state
    if issue is not None and state.get("issue") not in (None, issue) and not force:
        return run.outcome(False, f"issue already linked to {state['issue']}; use force to change")
    if repo is not None and state.get("github_repo") not in (None, repo) and not force:
        return run.outcome(False, f"github_repo already {state['github_repo']}; use force to change")
    if issue is not None:
        state["issue"] = issue
    if repo is not None:
        state["github_repo"] = repo


def _op_orchestrator(run, data):
    if not _text(data.get("session")) or data.get("pane") is not None and not _text(data.get("pane")):
        _reject("orchestrator needs a session, and a pane that is text when given")
    run.state["orchestrator"] = {"session": data["session"], "pane": data.get("pane")}
    run.state["orchestrator_since"] = run.now


def _op_pause(run, data):
    n = str(data.get("task"))
    task = run.task(n)
    run.inp["task"] = n
    why = _pause_refusal(task, run.state.get("needs"), n)
    if why:
        run.outcome(False, why)
        return
    _stop_flow(run, n, task, "blocked", paused=True)
    task["note"] = PAUSE_REASON


def _op_config(run, data):
    """ADR 0061: replace the flow config of the coordinator while no task has a flow (a flow keeps its own copy)."""
    config = data.get("config")
    if not isinstance(config, dict):
        _reject("config needs the flow config as an object")
    try:
        flowy_flow.check({"feature": "f", "task": "0", "attempt": 0, "step": "start", "open": []}, config)
    except ValueError as exc:
        _reject(f"config: {exc}")
    for n, task in (run.state.get("tasks") or {}).items():
        if isinstance(task, dict) and isinstance(task.get("flow"), dict):
            run.outcome(False, f"task {n} has a flow; the config changes only while no task has one")
            return
    run.state.setdefault("coordinator", {})["config"] = config


def _op_budget(run, data):
    """Set `budget_usd` (a finite number) or clear it (null)."""
    value = data.get("budget")
    if "budget" not in data or not (value is None or (type(value) in (int, float) and abs(value) < float("inf"))):
        _reject("budget needs a number or null")
    run.state["budget_usd"] = None if value is None else float(value)


def _op_init(run, data):
    """`init --budget` and a config refresh in one transition: the config first (it may be refused), then the budget."""
    if "config" in data:
        _op_config(run, data)
        if run.reply is not None:
            return
    if "budget" in data:
        _op_budget(run, data)


def _closing(state):
    """`coordinator.closing` as {task: {"since", "stopped"}} ({} when missing or bad)."""
    value = (state.get("coordinator") or {}).get("closing")
    return {k: v for k, v in value.items() if isinstance(v, dict)} if isinstance(value, dict) else {}


def _set_closing(run, closing):
    coord = run.state.setdefault("coordinator", {})
    if closing:
        coord["closing"] = closing
    else:
        coord.pop("closing", None)


def _close_tasks(run, data):
    """The registered task keys of `data["tasks"]`, or None (the outcome is set) when the call is refused."""
    tasks, feature = data.get("tasks"), data.get("feature", False)
    if not (isinstance(tasks, list) and all(isinstance(k, str) for k in tasks) and type(feature) is bool):
        _reject("close needs tasks (a list of task numbers) and feature (true or false)")
    if not tasks and not feature:
        run.outcome(False, "close names no task")
        return None
    known = run.state.get("tasks") or {}
    for k in tasks:
        if not isinstance(known.get(k), dict):
            run.outcome(False, f"task {k} is not registered")
            return None
    return list(dict.fromkeys(tasks))


def _close_reason(data):
    reason = data.get("reason")
    if not (isinstance(reason, str) and reason and len(reason) <= MAX_TEXT and "\n" not in reason and "\r" not in reason):
        _reject(f"reason must be one line of text of at most {MAX_TEXT} characters")
    return reason


def _op_close_hold(run, data):
    """Stop the open actions of the tasks and hold their scheduling; no stage changes (the caller closes next)."""
    if run.state.get("stage") == "closed":
        return run.outcome(False, "feature is closed")
    tasks = _close_tasks(run, data)
    if tasks is None:
        return
    prs = data.get("prs")
    if prs is not None:  # the caller planned with these PRs: a task that got another one is a changed plan
        if not (isinstance(prs, dict) and all(isinstance(k, str) for k in prs)):
            _reject("close-hold prs must be an object of task -> PR number or null")
        for n in tasks:
            if run.task(n).get("pr") != prs.get(n):
                return run.outcome(False, f"task {n} changed since the plan: its PR is not the planned one")
    need = data.get("need")
    if need is not None:  # the answer `close task <m>`: the same dependency need must still be open
        if not (isinstance(need, str) and any(x.get("id") == need and "answer" not in x
                                              for x in run.state.get("needs") or [])):
            return run.outcome(False, f"need {need} is no longer open")
    closing = _closing(run.state)
    for n in tasks:
        task, stopped = run.task(n), False
        stored = _active(task)
        if isinstance(stored, dict) and stored.get("step") not in ENDED:
            for a in stored.get("open", []):
                run.command("stop", n, action=a["id"])
            flow = _flow_of(stored)
            stored.update(step="blocked", reason="closing", open=[], before=flow,
                          last={"event": run.inp["id"], "step": "blocked", "actions": []})
            stopped = True
        old = closing.get(n) or {}
        closing[n] = {"since": old.get("since", run.now), "stopped": stopped or old.get("stopped") is True}
        if old.get("observed") is True:
            closing[n]["observed"] = True
    _set_closing(run, closing)


def _feature_stage(tasks, current):
    """Feature stage implied by the task stages (same rule as `derive_feature_stage` of flowy-state)."""
    if current in ("released", "closed"):
        return current
    stages = {t.get("stage") or "todo" for t in tasks.values() if isinstance(t, dict)} - {"closed"}
    if not stages:
        return "closed"  # every task is closed
    if stages <= {"merged", "released"}:
        return "release-ready"
    if stages == {"todo"}:
        return current
    return "in-progress"


def _op_close(run, data):
    tasks = _close_tasks(run, data)
    if tasks is None:
        return
    reason = _close_reason(data)
    closing = _closing(run.state)
    for n in tasks:
        closing.pop(n, None)
        task = run.task(n)
        _task_set(run, n, task, {"stage": "closed"})
        run.drop_needs(lambda i, n=n: not i.startswith(f"stop-{n}-"))
    _set_closing(run, closing)
    if data["feature"]:
        run.state["stage"] = "closed"
        run.state["close_reason"] = reason
    else:
        task = run.task(str(data.get("task"))) if str(data.get("task")) in tasks else None
        if task is not None:
            task["close_reason"] = reason
        run.state["stage"] = _feature_stage(run.state.get("tasks") or {}, run.state.get("stage"))


def _op_close_release(run, data):
    tasks = _close_tasks(run, data)
    if tasks is None:
        return
    reason = _close_reason(data)
    closing = _closing(run.state)
    for n in tasks:
        hold = closing.pop(n, None)
        task = run.task(n)
        if hold is None:
            continue
        stored = _active(task)
        if hold.get("stopped") and isinstance(stored, dict):
            stored["reason"] = reason
            task.update(stage="blocked", note=reason, updated=run.now)
        pr = task.get("pr_state")
        if (hold.get("observed") is True and isinstance(pr, dict) and pr.get("state") in ("merged", "closed")
                and task.get("pr") is not None):  # only an observation that arrived during the hold
            _apply_pr_state(run, n, task, task["pr"])
    _set_closing(run, closing)


def _op_cleanup(run, data):
    feature, tasks, worktrees = data.get("feature"), data.get("tasks"), data.get("worktrees")
    if not (isinstance(feature, dict) and isinstance(tasks, dict)
            and all(isinstance(v, dict) for v in tasks.values())
            and isinstance(worktrees, dict) and all(isinstance(v, str) for v in worktrees.values())):
        _reject("cleanup needs feature (a status), tasks (statuses) and worktrees (paths)")
    known = run.state.get("tasks") or {}
    run.state["cleanup"] = feature
    for n, task in known.items():
        if not isinstance(task, dict):
            continue
        if task.get("stage") not in ("merged", "released"):
            task.pop("cleanup", None)
        elif n in tasks:
            task["cleanup"] = tasks[n]
        if n in worktrees and task.get("worktree") == worktrees[n]:
            task["worktree"] = ""


def _wrapup_signature(state):
    """The id of the set of merged tasks a wrap-up is for; None while a task is live or the feature is over."""
    if state.get("stage") in ("released", "closed"):
        return None
    tasks = state.get("tasks") or {}
    live = [n for n in _numbers(tasks) if isinstance(tasks[n], dict) and tasks[n].get("stage") != "closed"]
    if not live or any(tasks[n].get("stage") not in ("merged", "released") for n in live):
        return None
    return hashlib.sha256(repr([[n, tasks[n].get("pr")] for n in live]).encode()).hexdigest()[:16]


def _wrapup_timer(run, timer):
    coord = run.state.setdefault("coordinator", {})
    coord["timers"] = [t for t in coord.get("timers") or [] if t.get("kind") != "wrapup"] + ([timer] if timer else [])


def _wrapup_start(run, sig, attempt):
    t = _feature_pr_task(run.state)
    run.state.setdefault("coordinator", {})["wrapup"] = {"signature": sig, "attempts": attempt, "status": "running"}
    _wrapup_save(run)
    run.command("wrapup", t, signature=sig, attempt=attempt)
    _wrapup_timer(run, {"id": f"wrapup-{sig}-{attempt}", "kind": "wrapup", "task": t,
                        "due": _stamp(_parse(run.now) + timedelta(seconds=WRAPUP_TIMEOUT))})


def _wrapup_failed(run, reason):
    record = run.state["coordinator"]["wrapup"]
    sig, attempt = record["signature"], record["attempts"]
    record["reason"] = " ".join(str(reason).split())[:MAX_TEXT]
    t = _feature_pr_task(run.state)
    if attempt < WRAPUP_MAX:
        record["status"] = "waiting"
        _wrapup_timer(run, {"id": f"wrapup-{sig}-{attempt}-retry", "kind": "wrapup", "task": t,
                            "due": _stamp(_parse(run.now) + timedelta(seconds=WRAPUP_RETRY))})
        _wrapup_save(run)
        return
    record["status"] = "failed"
    _wrapup_timer(run, None)
    _wrapup_save(run)
    run.command("notify", t, title=f"{run.state.get('feature')}: wrap-up failed",
                need={"id": f"wrapup-{sig}", "text": f"wrap-up failed after {WRAPUP_MAX} attempts: {record['reason']}"[:MAX_TEXT]})


def _wrapup_save(run):
    """Copy the stored record's outcome into `coordinator.wrapup_history` (signature -> attempts, status, reason).
    It keeps every signature (no eviction): a set that comes back goes on with its attempt numbers and retry
    budget, and a `done` or `failed` set is never launched again."""
    coord = run.state.setdefault("coordinator", {})
    record = coord.get("wrapup")
    if not (isinstance(record, dict) and _text(record.get("signature")) and type(record.get("attempts")) is int):
        return
    history = coord.get("wrapup_history") if isinstance(coord.get("wrapup_history"), dict) else {}
    entry = {"attempts": record["attempts"], "status": record.get("status")}
    if record.get("reason"):
        entry["reason"] = record["reason"]
    history[record["signature"]] = entry
    coord["wrapup_history"] = history


def _wrapup_drop(run):
    """Stop a wrap-up record that is still running or waiting (it is obsolete or held): its status becomes `dropped`
    (a helper that is still deferred or running sees it and stops) and its timer goes."""
    record = run.state.setdefault("coordinator", {}).get("wrapup")
    if isinstance(record, dict):
        record["status"] = "dropped"
    _wrapup_timer(run, None)
    _wrapup_save(run)


def _wrapup_resume(run, sig):
    """Start or resume the wrap-up of `sig`. A signature that ended (`done`, `failed`) gets its record back and
    nothing runs; one that used its `WRAPUP_MAX` attempts fails (one notification); else the next attempt number
    starts, so the result id `wrapup-<sig>-<attempt>` of each launch is new."""
    coord = run.state.setdefault("coordinator", {})
    history = coord.get("wrapup_history") if isinstance(coord.get("wrapup_history"), dict) else {}
    record = coord.get("wrapup") if isinstance(coord.get("wrapup"), dict) else {}
    past = history.get(sig) if isinstance(history.get(sig), dict) else {}
    last = past.get("attempts") if type(past.get("attempts")) is int else 0
    if record.get("signature") == sig and type(record.get("attempts")) is int:
        last = max(last, record["attempts"])
    if past.get("status") in ("done", "failed"):
        coord["wrapup"] = {"signature": sig, "attempts": last, "status": past["status"]}
        if past.get("reason"):
            coord["wrapup"]["reason"] = past["reason"]
        _wrapup_timer(run, None)
        return
    if last >= WRAPUP_MAX:
        reason = past.get("reason") or record.get("reason") or "the last attempt was interrupted"
        coord["wrapup"] = {"signature": sig, "attempts": last, "status": "running", "reason": reason}
        _wrapup_failed(run, reason)
        return
    _wrapup_start(run, sig, last + 1)


def _wrapup(run):
    """All tasks merged and no wrap-up for this set yet: start one (a record of the same set is never restarted).
    A running or waiting record whose set is gone (a task was added, the feature ended) is dropped with its timer."""
    sig = _wrapup_signature(run.state)
    record = (run.state.get("coordinator") or {}).get("wrapup")
    if record and record.get("status") in ("running", "waiting") and record.get("signature") != sig:
        _wrapup_drop(run)
        record = None
    if sig is not None and held(run.state):
        if record and record.get("status") in ("running", "waiting"):
            _wrapup_drop(run)  # the plan approval is missing again: it starts anew after the approval
        return
    if sig is not None and (sig != (record or {}).get("signature") or record.get("status") == "dropped"):
        _wrapup_resume(run, sig)


def _cleanup_owed(state):
    """The first merged or released task whose cleanup is not done or off (a missing status is owed)."""
    tasks = state.get("tasks") or {}
    for n in _numbers(tasks):
        task = tasks[n]
        if isinstance(task, dict) and task.get("stage") in ("merged", "released") \
                and (task.get("cleanup") or {}).get("status") not in ("done", "off"):
            return n
    return None


def _op_wrapup(run, data):
    sig, attempt, ok = data.get("signature"), data.get("attempt"), data.get("ok")
    if not (_text(sig) and type(attempt) is int and attempt >= 1 and type(ok) is bool):
        _reject("wrapup needs signature, attempt (a number from 1) and ok")
    for key in ("reason", "report"):
        if key in data and not (isinstance(data[key], str) and len(data[key]) <= MAX_TEXT and "\n" not in data[key]):
            _reject(f"{key} must be one line of text of at most {MAX_TEXT} characters")
    record = (run.state.get("coordinator") or {}).get("wrapup") or {}
    if not (record.get("signature") == sig and record.get("attempts") == attempt and record.get("status") == "running"):
        return
    if _wrapup_signature(run.state) != sig:  # the set of merged tasks changed meanwhile: the result is obsolete
        _wrapup_drop(run)
        return
    if not ok:
        _wrapup_failed(run, data.get("reason") or "the wrap-up failed")
        return
    record["status"] = "done"
    record.pop("reason", None)
    _wrapup_timer(run, None)
    _wrapup_save(run)
    run.command("notify", _feature_pr_task(run.state), title=f"{run.state.get('feature')}: wrap-up done",
                need={"id": f"wrapup-{sig}",
                      "text": f"{run.state.get('feature')}: all tasks merged, wrap-up done ({data.get('report', '')})"})


OPS = {"wrapup": _op_wrapup, "close-hold": _op_close_hold, "close": _op_close, "close-release": _op_close_release,
       "cleanup": _op_cleanup, "init": _op_init, "budget": _op_budget, "config": _op_config, "pause": _op_pause, "task": _op_task, "stage": _op_stage, "phase": _op_phase, "event-done": _op_event_done, "need": _op_need, "answer": _op_answer,
       "done": _op_done, "request-done": _op_request_done, "release": _op_release, "sync": _op_sync,
       "feature": _op_feature, "link": _op_link, "orchestrator": _op_orchestrator}


def _on_state_change(run):
    data = run.inp["data"]
    op = OPS.get(data.get("op"))
    if op is None:
        _reject(f"state-change op {data.get('op')!r} is not known")
    op(run, data)
    if run.reply is None:
        run.outcome(True)


def _numbers(tasks):
    """Task keys in number order, the ones that are not whole numbers after them."""
    return sorted(tasks, key=lambda k: (not str(k).isdigit(), int(k) if str(k).isdigit() else 0, str(k)))


def _parse(now):
    try:
        moment = datetime.fromisoformat(now)
    except (TypeError, ValueError):
        _reject(f"{now!r} is not an ISO time")
    if moment.tzinfo is not None:
        _reject(f"{now!r} has a time zone offset: times are naive")
    return moment


def _short(prefix, text):
    """`prefix + text`, or a hash of the text when that passes the id length."""
    full = prefix + text
    return full if len(full) <= 100 else prefix + hashlib.sha256(text.encode()).hexdigest()[:32]


def _stamp(moment):
    return moment.isoformat(timespec="seconds") if moment.microsecond == 0 else moment.isoformat()


def _end_flow(run, n, task):
    """The pull request is gone (merged or closed): stop what runs and close the flow."""
    stored = task.get("flow")
    if isinstance(stored, dict):
        for a in stored.get("open", []):
            run.command("stop", n, action=a["id"])
        if stored.get("step") not in ENDED:
            stored.update(step="done", open=[])
            stored["last"] = dict(stored.get("last") or {}, event=run.inp["id"], step="done", actions=[])
    run.drop_needs(lambda i: not i.startswith(f"stop-{n}-"))


def _on_pr_state(run):
    inp, data = run.inp, run.inp["data"]
    if not _text(inp.get("task")):
        _reject("pr-state needs a task")
    if not (type(data.get("pr")) is int and data["pr"] > 0 and data.get("state") in PR_STATES
            and _text(data.get("head")) and data.get("ci") in PR_CIS
            and type(data.get("unresolved")) is int and data["unresolved"] >= 0):
        _reject("pr-state needs pr, state, head, ci and unresolved")
    if "attempt" in inp and not (type(inp["attempt"]) is int and inp["attempt"] >= 0):
        _reject("attempt must be 0 or more")
    n = inp["task"]
    task = run.task(n)
    obs = {k: data[k] for k in ("head", "state", "ci", "unresolved")}
    for key, ok in (("base", _text), ("draft", lambda v: type(v) is bool),
                    ("review", lambda v: isinstance(v, str) and len(v) <= 40)):
        if key in data:
            if not ok(data[key]):
                _reject(f"pr-state {key} is not usable")
            obs[key] = data[key]
    if (task.get("pr") != data["pr"] or task.get("stage") in TERMINAL or task.get("pr_state") == obs
            or inp.get("attempt", task.get("attempt", 0)) != task.get("attempt", 0)):
        return  # another PR, a task that ended, an attempt that is not the task's, or nothing new
    was_closed = isinstance((task.get("pr_state") or {}), dict) and (task.get("pr_state") or {}).get("state") == "closed"
    task.update(pr_state=obs, updated=run.now)
    task.pop("pr_open", None)
    closing = _closing(run.state)
    if n in closing:  # a close is under way: the observation is applied when the hold is released
        closing[n]["observed"] = True
        _set_closing(run, closing)
        return
    if obs["state"] == "closed" and was_closed and task.get("stage") == "failed":
        return  # still closed (only CI or comments changed): the stop was raised on entry
    _apply_pr_state(run, n, task, data["pr"])


def _apply_pr_state(run, n, task, pr):
    obs = task["pr_state"]
    if obs["state"] == "merged":
        _end_flow(run, n, task)
        task["stage"] = "merged"
        _feature_pr(run, n)
    elif obs["state"] == "closed":  # the note that `flowy-state sync` writes and the scheduler refuses
        _end_flow(run, n, task)
        task.update(stage="failed", note=f"PR #{pr} closed unmerged")
        run.need(n, {"id": f"stop-{n}-a{task.get('attempt', 0)}", "task": n, "since": run.now,
                     "text": f"task {n} failed: PR #{pr} closed unmerged"})


def _merge_refusal(state, n):
    """Why task n's PR is not merged now, or None when every condition holds (ADR 0084; a missing fact refuses)."""
    coord = state.get("coordinator")
    task = (state.get("tasks") or {}).get(n)
    if not (isinstance(coord, dict) and coord.get("merge_task_prs") is True and isinstance(task, dict)):
        return "merging is off"
    branch, obs = state.get("branch"), task.get("pr_state")
    if not (_text(branch) and isinstance(obs, dict)):
        return "no feature branch or no PR observation"
    if not (obs.get("state") == "open" and obs.get("base") == branch and type(obs.get("draft")) is bool
            and isinstance(obs.get("review"), str) and obs["review"] != "CHANGES_REQUESTED"
            and obs.get("ci") == "passed" and obs.get("unresolved") == 0 and _text(obs.get("head"))):
        return "the PR is not ready to merge"
    if str(n) in _closing(state):
        return "the task is being closed"
    flow = _active(task)
    attempt = task.get("attempt")
    if not (flow is not None and flow.get("step") == "done" and flow.get("open") == [] and task.get("stage") == "pr-review"
            and type(task.get("pr")) is int and type(attempt) is int and type(flow.get("attempt")) is int):
        return "the flow is not done"
    if any(r.get("status") == "open" and isinstance(r.get("payload"), dict) and str(r["payload"].get("task")) == str(n)
           for r in state.get("requests") or [] if isinstance(r, dict)):
        return "a request of the task is open"
    if any(isinstance(x, dict) and str(x.get("task")) == str(n) for x in state.get("needs") or []):
        return "a need of the task is open"
    fin = task.get("finished")
    if not (isinstance(fin, dict) and type(fin.get("attempt")) is int and fin["attempt"] == attempt
            and fin.get("open") == []):
        return "the review left open findings or is not recorded"
    if task.get("review_limit"):
        return "the review stopped at its round limit"
    tried, heads = task.get("merge"), task.get("merge_tried")
    if (isinstance(tried, dict) and tried.get("head") == obs["head"]) or (
            isinstance(heads, list) and obs["head"] in heads):
        return "a merge of this head was tried"
    return None


def _merge_ready_tasks(run):
    for n in _numbers(run.state.get("tasks") or {}):
        if _merge_refusal(run.state, n) is None:
            task = run.task(n)
            head = task["pr_state"]["head"]
            run.command("merge-pr", n, pr=task["pr"], head=head, base=run.state["branch"])
            task["merge"] = {"head": head, "ts": run.now}
            tried = task.get("merge_tried")  # every head ever tried: a return to an older head is not tried again
            task["merge_tried"] = (tried if isinstance(tried, list) else []) + [head]


def _on_timer(run):
    data = run.inp["data"]
    tid, kind = data.get("timer"), data.get("kind")
    if not (_text(tid) and kind in TIMER_KINDS):
        _reject("timer needs data.timer and a data.kind of " + " or ".join(TIMER_KINDS))
    coord = run.state.setdefault("coordinator", {})
    timer = next((t for t in coord.get("timers") or [] if t.get("id") == tid and t.get("kind") == kind), None)
    if timer is None:  # it fired already, or its action closed and took it away
        return
    if kind == "pr-poll":
        if not _text(data.get("due")):
            _reject("a pr-poll timer needs data.due")
        if timer.get("due") != data["due"]:
            return  # a replay of an earlier firing
        coord["timers"] = [t for t in coord["timers"] if t is not timer]
        _poll_open(run, timer=True)
        owed = _cleanup_owed(run.state)
        if owed is not None:
            run.command("cleanup", owed, what="merged")
        return
    coord["timers"] = [t for t in coord["timers"] if t is not timer]
    if kind == "wrapup":
        record = coord.get("wrapup") or {}
        if record.get("status") in ("running", "waiting") and (_wrapup_signature(run.state) != record.get("signature")
                                                               or held(run.state)):
            _wrapup_drop(run)  # obsolete or held: `_wrapup` starts a fresh one when it is due
        elif record.get("status") == "running":
            _wrapup_failed(run, f"no wrap-up result within {WRAPUP_TIMEOUT} s")
        elif record.get("status") == "waiting":
            _wrapup_start(run, record["signature"], record["attempts"] + 1)
        return
    if kind == "need-session":
        need = _live_need(run, timer.get("need"), timer.get("since"))
        if need is not None:
            _to_developer(run, str(timer.get("task")), need, f"need session timed out after {need['owner']['timeout']} s")
        return
    task = (run.state.get("tasks") or {}).get(str(timer.get("task")))
    if kind == "wake" or not isinstance(task, dict) or _active(task) is None:
        return  # a wake only lets the scheduler run
    action, n = timer.get("action"), str(timer["task"])
    if any(a.get("id") == action for a in task["flow"].get("open", [])):
        run.command("stop", n, action=action)
        _decide(run, n, task, _flow_event(run, n, "agent-exited", action, {"timeout": True}))


# --- the feature level: errors of one task, the rules of flowy_schedule, PR rounds, timers

def _block(run, n, why):
    """A fault of one task: it blocks, the others go on."""
    why = " ".join(str(why).split())[:500]
    task = run.task(n)
    stored = task.get("flow")
    if isinstance(stored, dict) and stored.get("step") not in ENDED and _active(task) is not None:
        _stop_flow(run, n, task, "blocked", why)
    task.update(stage="blocked", note=why, updated=run.now)
    nid = f"stop-{n}-a{task.get('attempt', 0)}"
    if _find_need(run, nid) is None:
        run.need(n, {"id": nid, "task": n, "since": run.now, "text": f"task {n} blocked: {why}"})
    if run.inp["type"] in ("request", "answer", "state-change") and str(run.inp.get("task")) == str(n):
        run.outcome(False, why)  # only the task the input names; another task's block is told by its own need


def _guarded(run, n, work):
    """Run `work`; on a ValueError undo what it did and block task n."""
    saved, count = deepcopy(run.state), len(run.commands)
    try:
        work()
    except ValueError as exc:
        run.state.clear()
        run.state.update(saved)
        del run.commands[count:]
        _block(run, n, exc)


def _cap(state):
    """`coordinator.cap`: a whole number from 1 up, DEFAULT_CAP when not set, 1 when it is bad (the safe cap)."""
    value = (state.get("coordinator") or {}).get("cap")
    if value is None:
        return DEFAULT_CAP
    return value if type(value) is int and value >= 1 else 1


def _cost(state):
    cost = (state.get("coordinator") or {}).get("cost")
    ok = isinstance(cost, dict) and ("error" in cost or type(cost.get("total")) in (int, float))
    return cost if ok else None


def _budget(state):
    value = state.get("budget_usd")
    return value if type(value) in (int, float) else None


def _view(state):
    """The state as `flowy_schedule` reads it: every task of the feature is the coordinator's (runner tick)."""
    tasks = {k: dict(t, runner="tick") for k, t in (state.get("tasks") or {}).items() if isinstance(t, dict)}
    requests = []
    for r in state.get("requests") or []:
        payload = dict(r.get("payload") or {})
        if str(payload.get("task")).isdigit():
            payload["task"] = int(payload["task"])
        requests.append(dict(r, payload=payload))
    return dict(state, tasks=tasks, requests=requests)


def _deps(tasks):
    """{n: [dependencies]}; a stored value that is not a list of numbers counts as none (`_block_bad_deps` blocks)."""
    return {int(k): _dep_list(t.get("depends") if t.get("depends") is not None else []) or []
            for k, t in tasks.items() if str(k).isdigit() and isinstance(t, dict)}


def _block_bad_deps(run):
    for n in _numbers(run.state.get("tasks") or {}):
        task = run.task(n)
        if (_dep_list(task["depends"] if task.get("depends") is not None else []) is None
                and task.get("stage") not in TERMINAL + ("blocked", "failed")):
            _block(run, n, "depends is not a list of task numbers")


def _apply_needs(run):
    state = run.state
    view = _view(state)
    for item in flowy_schedule.needs(view, _deps(view["tasks"]), "tick", _cost(state)):
        nid, do = item["id"], item["do"]
        if do in ("raise", "again"):
            task = str(item["task"]) if item.get("task") is not None else None
            run.need(task, {"id": nid, "text": item["text"], "task": task, "options": item["options"],
                            "since": run.now, "reply": "board"})
        elif do == "close":
            run.drop_needs(lambda i, nid=nid: i != nid)
        elif item["act"] == "drop":
            run.task(str(item["task"]))["depends"] = item["depends"]
            run.drop_needs(lambda i, nid=nid: i != nid)
        elif item["act"] == "close":
            n = str(item["task"])  # closing is flowy-state's: it closes the PR and the issue first
            need = _find_need(run, nid)
            if need is not None:
                run.need(need.get("task"), {k: v for k, v in need.items() if k not in ("answer", "answered")})
            run.task(n)["note"] = f"close task {item['task']}: answer through flowy-state, which closes the PR and issue"
        else:  # budget
            if item["budget"] == "none":
                state.pop("budget_usd", None)
            else:
                state["budget_usd"] = float(item["budget"])
            run.drop_needs(lambda i, nid=nid: i != nid)


# --- need sessions and the developer's answers to stop needs (ADR 0083)

def _need_fact(state):
    """`coordinator.need_session` (`{on, timeout}` or `{on: False, why}`): a fact the loop hands over, never saved."""
    fact = (state.get("coordinator") or {}).get("need_session")
    if isinstance(fact, dict) and fact.get("on") is True and type(fact.get("timeout")) is int \
            and 1 <= fact["timeout"] <= 86400:
        return {"on": True, "timeout": fact["timeout"]}
    if isinstance(fact, dict) and fact.get("on") is False and _text(fact.get("why")):
        return {"on": False, "why": fact["why"]}
    return {"on": False, "why": "need sessions are not configured"}


def _stop_case(run, n, task):
    """`closed-pr` (the PR was closed unmerged), `flow` (a stopped flow that a retry continues) or `fresh`."""
    if task.get("stage") == "failed" and flowy_schedule.CLOSED_NOTE_RE.fullmatch(str(task.get("note") or "")):
        return "closed-pr"
    flow = _active(task)
    if flowy_schedule.stopped(task) and isinstance(flow, dict) and flow.get("before") is not None:
        return "flow"
    return "fresh"


def _startable(run, n, task):
    """The task never started and a start would be accepted now (never raises)."""
    if task.get("attempt") or _dep_list(task["depends"] if task.get("depends") is not None else []) is None:
        return False
    try:
        _check_start(run, n, {})
    except ValueError:
        return False
    return True


def _stop_options(run, n, task, case):
    close = [f"close task {n}", LEAVE_OPTION]
    if case == "flow" or (case == "fresh" and _startable(run, n, task)):
        return [RETRY_OPTION, *close]
    return close


def _session_timer_id(nid, since):
    return _short("ns-", f"{nid}-{re.sub(r'[^0-9]', '', str(since)) or 'x'}")


def _replace_need(run, need):
    needs = run.state.get("needs") or []
    run.state["needs"] = [need if x.get("id") == need["id"] else x for x in needs]


def _notify_index(run, nid):
    return next((i for i, c in enumerate(run.commands)
                 if c["type"] == "notify" and (c.get("need") or {}).get("id") == nid), None)


def _drop_session_timer(run, nid):
    coord = run.state.get("coordinator") or {}
    if "timers" in coord:
        coord["timers"] = [t for t in coord["timers"] if not (t.get("kind") == "need-session" and t.get("need") == nid)]


def _to_developer(run, n, need, why, direct=False):
    """The need goes to the developer: answerable on the board, with the options of its case and one `notify` (an
    earlier notify of this need in the same step is replaced in place, so no command id moves)."""
    task = run.task(n)
    new = {k: v for k, v in need.items() if k not in ("answer", "answered", "applied")}
    if isinstance(new.get("owner"), dict):
        new["owner"] = {k: v for k, v in new["owner"].items() if k != "decision"}
        new["owner"]["ended"] = why
    new.update(reply="board", options=_stop_options(run, n, task, _stop_case(run, n, task)))
    if direct:
        new["why"] = why
    else:
        suffix = f" ({why[:MAX_TEXT // 2]})"
        new["text"] = str(need.get("text", ""))[:max(0, MAX_TEXT - len(suffix))] + suffix
    _replace_need(run, new)
    _drop_session_timer(run, new["id"])
    i = _notify_index(run, new["id"])
    if i is None:
        run.command("notify", n, need=new)
    else:
        run.commands[i] = dict(run.commands[i], need=new)
    return new


def _no_session_reason(run, n, task, fact):
    """Why the stop need goes straight to the developer, or None when a need session may start."""
    state = run.state
    case = _stop_case(run, n, task)
    flow = _active(task) or {}
    if case == "closed-pr":
        return "the pull request was closed unmerged"
    if case != "flow":
        return "no stored flow to resume"
    if flow.get("reason") == "developer required":
        return "the stop needs a developer"
    reason = flowy_schedule.budget_stop(_budget(state), _cost(state))
    if any(x.get("id") == "budget" for x in state.get("needs") or []) or reason is not None:
        return f"budget: {reason}" if reason else "a budget need is open"
    if held(state):
        return "the plan approval is not recorded"
    if not fact["on"]:
        return fact["why"]
    if task.get("need_sessions", 0) >= NEED_SESSION_CAP:
        return f"the task already had {NEED_SESSION_CAP} need sessions"
    return None


def _need_sessions(run):
    """Each new stop raise starts one need session, or goes to the developer at once."""
    state, fact, closing = run.state, _need_fact(run.state), _closing(run.state)
    for need in list(state.get("needs") or []):
        m = STOP_RE.fullmatch(str(need.get("id")))
        if not m or "owner" in need or "reply" in need:
            continue
        n = m.group(1)
        task = (state.get("tasks") or {}).get(n)
        if not isinstance(task, dict) or task.get("stage") == "closed" or n in closing:
            continue
        why = _no_session_reason(run, n, task, fact)
        if why is not None:
            _to_developer(run, n, need, why, direct=True)
            continue
        nid, since, timeout = need["id"], str(need.get("since")), fact["timeout"]
        sid = _session_timer_id(nid, since)
        new = dict(need, owner={"since": since, "started": run.now, "timeout": timeout})
        _replace_need(run, new)
        task["need_sessions"] = task.get("need_sessions", 0) + 1
        cmd = {"id": sid, "type": "need-session", "task": n, "need": nid, "since": since, "timeout": timeout}
        i = _notify_index(run, nid)
        if i is None:
            run.commands.append(cmd)
        else:
            run.commands[i] = cmd
        coord = state.setdefault("coordinator", {})
        coord["timers"] = [*(coord.get("timers") or []),
                           {"id": sid, "due": _stamp(_parse(run.now) + timedelta(seconds=timeout)),
                            "kind": "need-session", "task": n, "need": nid, "since": since}]


def _session_open(state, timer):
    """The timer still belongs to a need session that runs: the need has the same `since` and no decision."""
    need = next((x for x in state.get("needs") or [] if x.get("id") == timer.get("need")), None)
    owner = need.get("owner") if isinstance(need, dict) else None
    return (isinstance(owner, dict) and need.get("since") == timer.get("since")
            and "ended" not in owner and "decision" not in owner)


def _live_need(run, nid, since):
    """The need whose session is owned, running and of this raise, or None."""
    need = _find_need(run, nid)
    if need is None or need.get("since") != since or "reply" in need:
        return None
    owner = need.get("owner")
    return need if isinstance(owner, dict) and "ended" not in owner and "decision" not in owner else None


def _finished_late(owner, ts):
    """The result was written after the saved deadline (a restart can apply it later than the timer is due)."""
    try:
        moment = datetime.fromisoformat(ts)
        if moment.tzinfo is not None:
            moment = moment.astimezone(timezone.utc).replace(tzinfo=None)
        deadline = _parse(owner["started"]) + timedelta(seconds=owner["timeout"])
    except (TypeError, ValueError, KeyError, OverflowError):
        return False
    return moment > deadline


def _on_need_result(run):
    """The decision of a need session: `retry` is queued as a request, `escalate` goes to the developer."""
    inp, data = run.inp, run.inp["data"]
    m = STOP_RE.fullmatch(str(data.get("need")))
    if not (_text(inp.get("task")) and m and m.group(1) == str(inp["task"]) and _text(data.get("since"))
            and data.get("decision") in ("retry", "escalate")):
        _reject("need-result needs a task, a stop need of it, since and a decision of retry or escalate")
    note, reason = data.get("note"), data.get("reason")
    for value in (note, reason):
        if value is not None and not (isinstance(value, str) and len(value) <= MAX_TEXT):
            _reject(f"note and reason are text of at most {MAX_TEXT} characters")
    n, nid = str(inp["task"]), data["need"]
    need = _live_need(run, nid, data["since"])
    if need is None:
        return  # gone, another raise, or already decided: resolved, nothing to do
    task = run.task(n)
    if _finished_late(need["owner"], inp.get("ts")):
        _to_developer(run, n, need, f"need session finished after its time limit of {need['owner'].get('timeout')} s")
        return
    if data["decision"] == "escalate":
        _to_developer(run, n, need, f"need session: {reason or 'no reason given'}")
        return
    stop = flowy_schedule.budget_stop(_budget(run.state), _cost(run.state))
    if stop is not None:
        _to_developer(run, n, need, f"retry not queued: {stop}")
    elif not flowy_schedule.stopped(task):
        _to_developer(run, n, need, "the task is no longer stopped")
    else:
        payload = {"task": int(n), "need": nid, "seen": {"stopped": True, "attempt": task.get("attempt", 0)}}
        if note:
            payload["note"] = note
        _add_request(run, "retry", payload)
        _replace_need(run, dict(need, owner=dict(need["owner"], decision="retry")))
        _drop_session_timer(run, nid)


def _apply_stop_answers(run):
    """The developer's board answer to a stop need, applied without a model."""
    state = run.state
    for need in list(state.get("needs") or []):
        m = STOP_RE.fullmatch(str(need.get("id")))
        answer = need.get("answer")
        task = (state.get("tasks") or {}).get(m.group(1)) if m else None
        if not (m and need.get("reply") == "board" and isinstance(answer, str) and "applied" not in need
                and isinstance(task, dict)):
            continue
        n, nid = m.group(1), need["id"]
        case = _stop_case(run, n, task)
        if answer == f"close task {n}":  # closing is flowy-state's: it closes the PR and the issue first
            run.need(need.get("task"), {k: v for k, v in need.items() if k not in ("answer", "answered")})
            task["note"] = f"close task {n}: answer through flowy-state, which closes the PR and issue"
        elif answer == LEAVE_OPTION:
            run.drop_needs(lambda i, nid=nid: i != nid)
        elif case == "flow":
            payload = {"task": int(n), "need": nid, "seen": {"stopped": True, "attempt": task.get("attempt", 0)}}
            if answer != RETRY_OPTION:
                payload["note"] = answer[:MAX_TEXT]
            rid = _add_request(run, "retry", payload)
            _replace_need(run, {k: v for k, v in dict(need, applied=rid).items() if k != "owner"})
            _drop_session_timer(run, nid)
        elif case == "fresh" and answer == RETRY_OPTION and _startable(run, n, task):
            task.update(stage="todo", note="", updated=run.now)
            _add_request(run, "start-task", {"task": int(n), "need": nid})
            run.drop_needs(lambda i, nid=nid: i != nid)
        else:
            _to_developer(run, n, need, f"the answer '{answer}' is not one of the options")


def _open_need_requests(state):
    return {r["id"] for r in state.get("requests") or []
            if r.get("status") == "open" and isinstance((r.get("payload") or {}).get("need"), str)}


def _refused_retries(run, before):
    """A retry or start that the developer's answer or a session asked for was refused or closed: back to the developer."""
    for r in list(run.state.get("requests") or []):
        if r["id"] not in before or r.get("status") != "done" or not (r.get("refused") or r.get("closed")):
            continue
        need = _find_need(run, r["payload"]["need"])
        n = str((r["payload"]).get("task"))
        if need is not None and isinstance(run.state.get("tasks", {}).get(n), dict):
            _to_developer(run, n, need, f"retry not started: {r.get('refused') or r.get('closed')}")


def _request(run, rid):
    return next(r for r in run.state["requests"] if r["id"] == rid)


def _schedule(run):
    state = run.state
    view = _view(state)
    tasks = view["tasks"]
    order = sorted(int(k) for k in tasks if flowy_schedule.canonical(k))
    auto = flowy_schedule.budget_stop(_budget(state), _cost(state)) is None
    plan = flowy_schedule.plan(view, order, _deps(tasks), "tick", _cap(state), [], auto)
    for item in plan["close"]:
        flowy_schedule.end_request(_request(run, item["request"]), closed=item["reason"])
    for refused in plan["refuse"]:
        flowy_schedule.end_request(_request(run, refused["request"]), refused=refused["reason"])
    for rid, why in plan["waiting"].items():
        _request(run, rid)["waiting"] = why
    unapproved = _approval_refusal(state)
    closing = _closing(state)
    for pick in plan["picks"]:
        n, rid = str(pick["task"]), pick["request"]
        if n in closing:  # a close is under way: the request waits
            if rid:
                _request(run, rid)["waiting"] = "closing"
            continue
        if unapproved:  # no run starts before the plan approval is recorded (as `flowy-state`)
            if rid:
                flowy_schedule.end_request(_request(run, rid), refused=unapproved)
            continue

        def start(n=n, rid=rid, mode=pick["mode"]):
            task = run.task(n)
            payload = _request(run, rid)["payload"] if rid else {}
            (_start if mode == "start" else _retry_pick)(run, n, task, payload)
            if rid:
                flowy_schedule.end_request(_request(run, rid))
        _guarded(run, n, start)
        if rid and _request(run, rid)["status"] != "done":  # the start failed: do not try again
            flowy_schedule.end_request(_request(run, rid), refused=run.task(n).get("note"))


def _approval_refusal(state):
    """Why a new feature may not start work yet, or None (as `approval_refusal` of flowy-state)."""
    if not state.get("approval_required") or state.get("plan_approval"):
        return None
    return "plan approval not recorded: answer the approve-plan need first"


HELD = ("launch", "feature-pr", "wrapup")  # outbox commands that wait for the plan approval (no agent starts, nothing is published)


def held(state):
    """True while the plan approval is missing: launches and feature-pr commands stay in the outbox and the action
    deadlines are suspended (they start again, in full, at the step that records the approval)."""
    return _approval_refusal(state) is not None


def _hold_timers(state):
    coord = state.get("coordinator")
    if held(state) and isinstance(coord, dict) and coord.get("timers"):
        coord["timers"] = [t for t in coord["timers"] if t.get("kind") != "action-timeout"]


def _retry_pick(run, n, task, payload):
    _retry(run, n, task)


def _sync_timers(run):
    coord = run.state.setdefault("coordinator", {})
    _sync_pr_poll(run.state, run.now)
    if "timers" in coord:
        coord["timers"] = [t for t in coord["timers"] if t.get("kind") != "need-session" or _session_open(run.state, t)]
    if held(run.state):  # no action runs before the approval: its deadline starts with the approval
        _hold_timers(run.state)
        return
    want = {}
    for n in _numbers(run.state.get("tasks") or {}):
        flow = _active(run.task(n))
        for a in (flow or {}).get("open", []):
            if isinstance(a, dict) and _text(a.get("id")) and type(a.get("timeout")) is int and a["timeout"] > 0:
                want[f"to-{a['id']}"] = (n, a)
    timers = [t for t in coord.get("timers") or [] if t.get("kind") != "action-timeout" or t.get("id") in want]
    have = {t.get("id") for t in timers}
    due = _parse(run.now)
    for tid, (n, a) in want.items():
        if tid not in have:
            timers.append({"id": tid, "due": _stamp(due + timedelta(seconds=a["timeout"])),
                           "kind": "action-timeout", "task": n, "action": a["id"]})
    coord["timers"] = timers


def due_inputs(state, now):
    """The `timer` inputs of the timers that are due at `now` (the loop writes them into the inbox)."""
    moment, out, wait = _parse(now), [], held(state)
    for t in (state.get("coordinator") or {}).get("timers") or []:
        if wait and t.get("kind") == "action-timeout":
            continue
        try:
            late = _parse(t["due"]) <= moment
        except (KeyError, ValueError):
            late = True  # a due that cannot be read must still fire, to be consumed
        if late:
            # the due time is in the id: a timer that is re-added for an action that stays open fires again
            stamp = re.sub(r"[^0-9]", "", str(t.get("due"))) or "x"
            item = {"v": VERSION, "id": _short("timer-", f"{t['id']}-{stamp}"), "type": "timer",
                    "feature": state.get("feature"), "task": str(t.get("task")), "ts": now,
                    "data": {"timer": t["id"], "kind": t["kind"]}}
            if t["kind"] == "pr-poll":
                item["data"]["due"] = t.get("due")
                if t.get("task") is None:
                    del item["task"]
            out.append(item)
    return out


def _outbox_add(state, commands):
    coord = state.setdefault("coordinator", {})
    box = list(coord.get("outbox") or [])
    have = {c["id"] for c in box}
    coord["outbox"] = box + [c for c in commands if c["id"] not in have and not have.add(c["id"])]


def outbox_done(state, ids):
    """The state with the commands that ran taken out of the outbox."""
    new = deepcopy(state)
    coord = new.setdefault("coordinator", {})
    coord["outbox"] = [c for c in coord.get("outbox") or [] if c["id"] not in set(ids)]
    return new


# --- recovery: process facts in, decisions out

FACT_FLAGS = ("claim", "alive", "unproven", "pending", "capped", "recorded")


def _check_facts(facts):
    if not isinstance(facts, dict):
        _reject("facts is not an object")
    for aid, f in facts.items():
        if not isinstance(f, dict):
            _reject(f"facts of {aid}: not an object")
        for key in FACT_FLAGS:
            if key in f and type(f[key]) is not bool:
                _reject(f"facts of {aid}: {key} is not true or false")
        if "age" in f and type(f["age"]) not in (int, float):
            _reject(f"facts of {aid}: age is not a number")
        if f.get("code") is not None and type(f["code"]) is not int:
            _reject(f"facts of {aid}: code is not a whole number or null")
        if f.get("refused") is not None and not _text(f["refused"]):
            _reject(f"facts of {aid}: refused is not text or null")
        result = f.get("result")
        if result is not None and not (isinstance(result, dict) and _text(result.get("type"))
                                       and isinstance(result.get("data", {}), dict)):
            _reject(f"facts of {aid}: result needs a type and an object as data")


def recovery(state, facts):
    """What to do with each open action, from what the loop found out about its process.

    `facts[action id]` is {claim, alive, unproven, pending, capped, recorded: bool; result: {type, data} or None;
    refused: the reason a result file was refused, or None; age: seconds; code: exit code or None; task: the task
    number, for the cleanup of a claim whose action is not open}. These are the facts of the action launcher's repair pass.
    An action with no entry has no claim; a malformed entry raises ValueError. Only the open actions of a flow that
    has not ended are looked at. Returns [{task, action, decision}] with decision one of
    - `relaunch`: no claim, so the launch never ran or was lost (the same command again; the claim makes it safe),
    - `leave`: the process runs and is in time; or it is `unproven` (a group that is not proven ours is never
      touched) or has a `pending` result (not yet checked), or its event is already `recorded` (`reason` says which),
    - `stop`: the process runs past the action's timeout,
    - `record`: the process is gone: `type` and `data` are its result, or `agent-exited` with the exit `code`, plus
      `rejected` when a result was refused, or `budget_cap` when `capped` (a capped ending replaces any result).
    A claim whose action is no longer open adds a row `leave` with `cleanup: True` (and its `task` when known).
    """
    _check_facts(facts)
    out, opened = [], set()
    for n in _numbers(state.get("tasks") or {}):
        flow = _active(state["tasks"][n])
        if flow is None or flow.get("step") in ENDED:
            continue
        for a in flow.get("open", []):
            opened.add(a["id"])
            f = facts.get(a["id"]) or {}
            row = {"task": n, "action": a["id"]}
            if not f.get("claim"):
                row["decision"] = "relaunch"
            elif f.get("unproven") or f.get("pending") or (f.get("recorded") and not f.get("alive")):
                row.update(decision="leave", reason="unproven" if f.get("unproven") else
                           "pending" if f.get("pending") else "recorded")
            elif f.get("alive"):
                late = type(a.get("timeout")) is int and f.get("age", 0) >= a["timeout"]
                row["decision"] = "stop" if late else "leave"
            else:
                result, code = f.get("result"), f.get("code")
                if result and not f.get("capped"):
                    row.update(decision="record", type=result["type"], data=result.get("data") or {})
                else:
                    data = {"code": code}
                    if f.get("capped"):
                        data["budget_cap"] = True
                    elif f.get("refused"):
                        data["rejected"] = f["refused"]
                    row.update(decision="record", type="agent-exited", data=data)
            out.append(row)
    for aid in sorted(facts):
        if aid not in opened and (facts[aid] or {}).get("claim"):
            out.append({"task": facts[aid].get("task"), "action": aid, "decision": "leave", "cleanup": True})
    return out


def _task_over(task):
    """True when the task has no flow that goes on: a terminal stage, no flow of its attempt, or an ended flow. A live
    task between two actions keeps its sessions."""
    if not isinstance(task, dict):
        return False
    flow = _active(task)
    return task.get("stage") in TERMINAL + ("failed",) or flow is None or flow.get("step") in ENDED


def recover(state, facts, now, events=None):
    """Apply `recovery`: the results found are recorded through `step` (one synthetic `result` input each, id
    `recover-<action>`; each action is tried once, so a flow that does not close its action cannot loop), the
    relaunches, stops and cleanups go to the outbox. Returns (state', new commands).
    `events`, when given, receives the flow events of an accepted result or answer (the coordinator logs them)."""
    _parse(now)
    state, commands, tried = deepcopy(state), [], set()
    while True:
        rows = recovery(state, facts)
        row = next((r for r in rows if r["decision"] == "record" and r["action"] not in tried), None)
        if row is None:
            break
        tried.add(row["action"])
        task = state["tasks"][row["task"]]
        event = {"v": VERSION, "id": _short("recover-", row["action"]), "type": "result",
                 "feature": state.get("feature"), "task": row["task"], "attempt": task.get("attempt", 0),
                 "ts": now, "data": {"action": row["action"], "type": row["type"],
                                     "data": dict(row["data"], recovered=True)}}
        state, made = step(state, event, now) if events is None else step(state, event, now, events=events)
        commands += made
    for row in rows:
        n, action = row["task"], row["action"]
        if row["decision"] == "relaunch":
            task = state["tasks"][n]
            entry = next(a for a in task["flow"]["open"] if a["id"] == action)
            fields = {k: v for k, v in entry.items() if k not in ("id", "status")}
            commands.append(dict(id=action, type="launch", task=n, attempt=task.get("attempt", 0), action=action,
                                 **fields))
        elif row["decision"] == "stop":
            commands.append({"id": _short("recover-", action) + ".c0", "type": "stop", "task": n, "action": action})
        elif row.get("cleanup") and _text(n) and _task_over((state.get("tasks") or {}).get(n)):
            commands.append({"id": _short("recover-", action) + ".c0", "type": "cleanup", "task": n,
                             "what": "session"})
    for n in _numbers(state.get("tasks") or {}):  # a restart reads the pull requests again (no state-change comes)
        task = state["tasks"][n]
        if isinstance(task, dict) and _pollable(task):
            commands.append({"id": f"recover-poll-{n}-{task['pr']}", "type": "poll-pr", "task": n, "pr": task["pr"]})
    if _feature_pr_wanted(state):
        commands.append({"id": "recover-feature-pr", "type": "feature-pr", "task": _feature_pr_task(state)})
    run = _Run(state, {"id": "recover-needs", "type": "state-change"}, now)  # the budget need follows the fresh cost
    _apply_needs(run)
    commands += run.commands
    _sync_pr_poll(state, now)
    seen = set()
    commands = [c for c in commands if c["id"] not in seen and not seen.add(c["id"])]
    _outbox_add(state, commands)
    _hold_timers(state)
    return state, commands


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


HANDLERS = {"result": _on_result, "answer": _on_answer, "request": _on_request, "pr-state": _on_pr_state,
            "state-change": _on_state_change, "timer": _on_timer, "need-result": _on_need_result}


def _after(run):
    """Everything the feature level adds after an input, in this order."""
    _block_bad_deps(run)
    _apply_needs(run)
    _apply_stop_answers(run)
    before = _open_need_requests(run.state)
    _merge_ready_tasks(run)  # before the scheduler closes a request of the task: an open request refuses
    if not run.no_schedule:
        _schedule(run)
    _refused_retries(run, before)
    _need_sessions(run)
    _sync_timers(run)
    if run.reply is not None:
        ok, reason = run.reply
        run.command("outcome", run.inp.get("task"), input=run.inp["id"], ok=ok, **({"reason": reason} if reason else {}),
                    **({"value": run.value} if ok and run.value else {}))


def _close_sessions(old, run):
    """A task that reaches merged, released, closed or failed (by any input) has its agterm sessions closed once."""
    for n, task in (run.state.get("tasks") or {}).items():
        before = ((old.get("tasks") or {}).get(n) or {}).get("stage")
        if before == "todo" and not ((old.get("tasks") or {}).get(n) or {}).get("attempt"):
            continue  # never started: it has no session
        if isinstance(task, dict) and task.get("stage") in TERMINAL + ("failed",) and before not in TERMINAL + ("failed",):
            run.commands.append({"id": _short("cleanup-", f"{n}-{run.inp['id']}"), "type": "cleanup", "task": str(n),
                                 "what": "session"})


def _stale_attempt(state, inp):
    """A `pr-state` of an earlier attempt is ignored and its id is not kept: the same observation may be true later."""
    if inp["type"] != "pr-state" or "attempt" not in inp:
        return False
    task = (state.get("tasks") or {}).get(str(inp.get("task")))
    return isinstance(task, dict) and inp["attempt"] != task.get("attempt", 0)


def step(state, input, now, events=None):  # noqa: A002 (the name of docs/coordinator.md)
    """Handle one input. Returns (new state, new commands); neither argument is changed.

    `events`, when given, receives the flow events of an accepted result or answer (the coordinator logs them)."""
    if not isinstance(state, dict):
        _reject("state is not an object")
    if not _text(now):
        _reject("now is not a time string")
    _parse(now)
    _check_envelope(input, state)
    seen = (state.get("coordinator") or {}).get("seen") or []
    if input["id"] in seen:
        return deepcopy(state), []  # a replay changes nothing (AC-2)
    if input["type"] == "timer" and (input["data"] or {}).get("kind") == "pr-poll" and _text(input["data"].get("timer")) \
            and _text(input["data"].get("due")):
        stored = [t for t in (state.get("coordinator") or {}).get("timers") or []
                  if t.get("id") == input["data"]["timer"] and t.get("kind") == "pr-poll"]
        if not any(t.get("due") == input["data"]["due"] for t in stored):
            return deepcopy(state), []  # a replay of an earlier firing, or the timer is gone: nothing changes
    handler = HANDLERS[input["type"]]
    run = _Run(deepcopy(state), deepcopy(input), now)
    try:
        handler(run)
    except TaskError as exc:  # the stored data of one task is broken: only that task blocks
        run = _Run(deepcopy(state), deepcopy(input), now)
        _block(run, exc.task, exc)
    _after(run)
    _close_sessions(state, run)
    _wrapup(run)
    coord = run.state.setdefault("coordinator", {})
    if not (input["type"] == "timer" and input["data"].get("kind") == "pr-poll") and not _stale_attempt(state, input):
        coord["seen"] = ((coord.get("seen") or []) + [input["id"]])[-SEEN_MAX:]
    coord["seq"] = coord.get("seq", 0) + 1
    run.state["updated"] = now
    _outbox_add(run.state, run.commands)
    if events is not None:
        events.extend(run.events)
    return run.state, run.commands
