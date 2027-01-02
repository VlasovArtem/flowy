#!/usr/bin/env python3
"""flowy lead: the pure step function that decides a run from facts (docs/leader.md, #873).

`step(state, event, now, plan) -> (state, commands, decisions)`: no I/O, no clock, no environment, no mutation of
its inputs (ADR 0057). `now` is an ISO text. The plan is read, never written.

Events:
  {"type": "facts", "facts": {...}}
  {"type": "result", "id": <command id>, "ok": bool, "reason": text, "session": <start result>}

Facts (task 4 builds exactly this; a session's words are never a fact, only these keys are read):
  checkout   {on_base: bool, clean: bool}
  base_ci    "passed" | "failed" | "pending" | "none"
  cost       float, the run's recorded cost
  features   {"<issue>": {folder, stage, planner_live (True|False|None), branch (or None),
                          all_tasks_merged (bool), partial_plan (bool),
                          tasks: {"<t>": {stage, flow_done (True|False|None), open_action,
                                          deps_merged, waits_base_merge}},
                          base_prs: [{pr, state, head, draft, ci, run, attempt, conflict, behind}]}}
              a missing issue has no feature yet.

Commands: {id: "<type>-<issue>-<k>", type: ff|start|rerun|report, issue, ...}; each is appended to
state["outbox"] and recorded as the issue's `intent` before `step` returns.
"""
import copy

FINISHED = ("done", "skipped")
STARTED = ("starting", "planning", "running")
TASK_DONE = ("merged", "released", "closed")
LATER_STAGES = ("release-ready", "released", "closed")
REVIVABLE = ("checkout", "ci")  # waits that end when a fact changes; they do not stop the run
REMAINING = ("todo", "starting", "planning", "running", "ready-for-merge")


def new_state(plan, now):
    return {"run": plan.get("run"), "status": "running", "started": now,
            "issues": {str(i["number"]): {"status": "todo"} for i in plan["issues"]},
            "outbox": [], "seq": {}, "reruns": {}, "stopped": None}


def active_work(feature):
    """True while the feature has work that is not waiting for the developer (AC-3); unknown = active."""
    stage = feature.get("stage")
    if stage == "in-progress":
        for t in (feature.get("tasks") or {}).values():
            if t.get("stage") in TASK_DONE:
                continue
            if t.get("open_action") or t.get("flow_done") is False:
                return True
            if t.get("stage") == "todo" and t.get("deps_merged") and not t.get("waits_base_merge"):
                return True
        return False
    if stage in LATER_STAGES:
        return False
    return feature.get("planner_live") is not False


def _feature_done(feature):
    if feature.get("partial_plan"):
        return False
    prs = feature.get("base_prs") or []
    if feature.get("branch"):
        return any(p.get("state") == "merged" for p in prs) and not any(p.get("state") == "open" for p in prs)
    tasks = [t for t in (feature.get("tasks") or {}).values() if t.get("stage") != "closed"]
    return bool(tasks) and all(t.get("stage") in TASK_DONE for t in tasks)


def issue_ready(state, plan, n):
    """True when issue n is todo (or waits on the checkout) and every dependency is done."""
    iss = state["issues"][str(n)]
    if not (iss["status"] == "todo" or (iss["status"] == "waiting" and iss.get("wait") == "checkout")):
        return False
    entry = next(i for i in plan["issues"] if i["number"] == n)
    return all(state["issues"][str(d)]["status"] == "done" for d in entry.get("depends") or [])


class _Ctx:
    def __init__(self, state, plan, now):
        self.st, self.plan, self.now = state, plan, now
        self.cmds, self.decs = [], []

    def decide(self, issue, what, reason):
        self.decs.append({"ts": self.now, "issue": issue, "what": what, "reason": reason, "by": "script"})

    def set(self, n, status, reason="", wait=None):
        iss = self.st["issues"][str(n)]
        changed = iss.get("status") != status or iss.get("reason", "") != reason
        iss["status"] = status
        for key, val in (("reason", reason), ("wait", wait)):
            if val:
                iss[key] = val
            else:
                iss.pop(key, None)
        if changed:
            self.decide(n, f"status {status}", reason)

    def emit(self, type_, issue, **kw):
        key = f"{type_}-{issue or 0}"
        k = self.st["seq"].get(key, 0) + 1
        self.st["seq"][key] = k
        cmd = {"id": f"{key}-{k}", "type": type_, "issue": issue, **kw}
        self.st["outbox"].append(cmd)
        if issue:
            self.st["issues"][str(issue)]["intent"] = {"id": cmd["id"]}
        self.cmds.append(cmd)
        self.decide(issue, f"command {type_}", cmd["id"])
        return cmd


def _pop_outbox(ctx, cid):
    for i, c in enumerate(ctx.st["outbox"]):
        if c["id"] == cid:
            return ctx.st["outbox"].pop(i)
    return None


def _on_ff(ctx, cmd, ev):
    n = cmd["issue"]
    if ev.get("ok"):
        ctx.emit("start", n)
    else:
        ctx.st["issues"][str(n)].pop("intent", None)
        ctx.set(n, "waiting", f"fast-forward refused: {ev.get('reason', '')}", wait="ff")


def _on_start(ctx, cmd, ev):
    n = cmd["issue"]
    iss = ctx.st["issues"][str(n)]
    iss.pop("intent", None)
    if ev.get("ok"):
        iss["session"] = ev.get("session")
        ctx.set(n, "planning")
    else:
        ctx.set(n, "waiting", f"start failed: {ev.get('reason', '')}", wait="start")


def _on_rerun(ctx, cmd, ev):
    ctx.st["issues"][str(cmd["issue"])].pop("intent", None)


def _on_report(ctx, cmd, ev):
    return None


RESULTS = {"ff": _on_ff, "start": _on_start, "rerun": _on_rerun, "report": _on_report}


def _apply_result(ctx, ev):
    cmd = _pop_outbox(ctx, ev.get("id"))
    if cmd is None:
        return
    RESULTS[cmd["type"]](ctx, cmd, ev)


def _open_prs(feat):
    return [p for p in feat.get("base_prs") or [] if p.get("state") == "open"]


def _ci_rule(ctx, n, feat):
    base = ctx.plan["base"]
    reruns = ctx.st["reruns"]
    verdict = None
    for p in _open_prs(feat):
        if p.get("conflict"):
            verdict = f"PR #{p['pr']} conflicts with {base}"
        elif p.get("behind"):
            verdict = f"PR #{p['pr']} is behind {base} and needs an update"
        elif p.get("ci") == "failed":
            rec = reruns.get(str(p["pr"]))
            if rec is None or rec["head"] != p["head"]:
                reruns[str(p["pr"])] = {"head": p["head"], "attempt": p.get("attempt", 1)}
                ctx.emit("rerun", n, pr=p["pr"], run=p.get("run"), head=p["head"])
            elif p.get("attempt", 1) > rec["attempt"]:
                verdict = f"CI red after a rerun on {p['head']}"
        if verdict:
            break
    if verdict:
        ctx.set(n, "waiting", verdict, wait="ci")
    elif ctx.st["issues"][str(n)]["status"] == "waiting":
        ctx.set(n, "ready-for-merge")


def _update_issues(ctx, features):
    for entry in ctx.plan["issues"]:
        n = entry["number"]
        iss = ctx.st["issues"][str(n)]
        feat = features.get(str(n))
        status = iss["status"]
        if feat is None or status not in ("planning", "running", "ready-for-merge") and not (
                status == "waiting" and iss.get("wait") == "ci"):
            continue
        if _feature_done(feat):
            ctx.set(n, "done")
            continue
        if status == "planning" and feat.get("stage") == "in-progress":
            ctx.set(n, "running")
            status = "running"
        if status in ("planning", "running", "waiting"):
            if status != "waiting" and not active_work(feat) and _open_prs(feat):
                ctx.set(n, "ready-for-merge")
        elif status == "ready-for-merge" and active_work(feat):
            ctx.set(n, "running")
        if ctx.st["issues"][str(n)]["status"] == "ready-for-merge" or (
                ctx.st["issues"][str(n)]["status"] == "waiting" and ctx.st["issues"][str(n)].get("wait") == "ci"):
            _ci_rule(ctx, n, feat)


def _any_active(ctx, features):
    for n, iss in ctx.st["issues"].items():
        if iss["status"] in FINISHED or iss["status"] == "todo":
            continue
        feat = features.get(n)
        if feat is None:
            if iss["status"] in STARTED:
                return True
        elif active_work(feat):
            return True
    return False


def _skip_dependents(ctx):
    changed = True
    while changed:
        changed = False
        for entry in ctx.plan["issues"]:
            n = entry["number"]
            if ctx.st["issues"][str(n)]["status"] != "todo":
                continue
            for d in entry.get("depends") or []:
                if ctx.st["issues"][str(d)]["status"] == "skipped":
                    ctx.set(n, "skipped", f"depends on #{d}")
                    changed = True
                    break


def _blocked(ctx, n, seen=()):
    iss = ctx.st["issues"][str(n)]
    if iss["status"] != "todo":
        return False
    entry = next(i for i in ctx.plan["issues"] if i["number"] == n)
    for d in entry.get("depends") or []:
        di = ctx.st["issues"][str(d)]
        if di["status"] == "waiting" and di.get("wait") not in REVIVABLE:
            return True
        if d not in seen and _blocked(ctx, d, seen + (n,)):
            return True
    return False


def _stop(ctx, status):
    ctx.st["status"] = status
    ctx.st["stopped"] = None if status == "done" else status
    ctx.decide(None, f"run {status}", status)
    ctx.emit("report", None, status=status)


def _check_stop(ctx, facts, active):
    issues = ctx.st["issues"]
    if all(i["status"] in FINISHED for i in issues.values()):
        return _stop(ctx, "done")
    if facts.get("base_ci") == "failed":
        return _stop(ctx, "stopped: red base CI")
    if facts.get("cost", 0) >= ctx.plan["budget_usd"] and not active:
        return _stop(ctx, "stopped: run budget spent")
    for entry in ctx.plan["issues"]:
        i = issues[str(entry["number"])]
        if i["status"] in REMAINING[1:] or (i["status"] == "waiting" and i.get("wait") in REVIVABLE):
            return None
        if i["status"] == "todo" and not _blocked(ctx, entry["number"]):
            return None
    return _stop(ctx, "stopped: every remaining issue waiting or skipped")


def _maybe_start(ctx, facts, active):
    issues = ctx.st["issues"]
    if active or any(i["status"] == "starting" for i in issues.values()):
        return
    if facts.get("cost", 0) >= ctx.plan["budget_usd"]:
        return
    checkout = facts.get("checkout")
    if not checkout:
        return
    for entry in ctx.plan["issues"]:
        n = entry["number"]
        if not issue_ready(ctx.st, ctx.plan, n):
            continue
        base = ctx.plan["base"]
        if not checkout.get("on_base"):
            return ctx.set(n, "waiting", f"checkout not on {base}", wait="checkout")
        if not checkout.get("clean"):
            return ctx.set(n, "waiting", "checkout has changes", wait="checkout")
        ctx.set(n, "starting")
        return ctx.emit("ff", n, base=base)


def step(state, event, now, plan):
    ctx = _Ctx(copy.deepcopy(state), plan, now)
    if event.get("type") == "result":
        _apply_result(ctx, event)
    elif event.get("type") == "facts" and ctx.st["status"] == "running":
        facts = event.get("facts") or {}
        features = facts.get("features") or {}
        _update_issues(ctx, features)
        _skip_dependents(ctx)
        active = _any_active(ctx, features)
        _check_stop(ctx, facts, active)
        if ctx.st["status"] == "running":
            _maybe_start(ctx, facts, active)
    return ctx.st, ctx.cmds, ctx.decs
