#!/usr/bin/env python3
"""flowy lead: the pure step function that decides a run from facts (docs/leader.md, #873).

`step(state, event, now, plan) -> (state, commands, decisions)`: no I/O, no clock, no environment, no mutation of
its inputs (ADR 0057). `now` is an ISO text. The plan is read, never written.

Commands `baseline` (no intent) and `merge` (pr, head; the record in state["merges"] comes first) are
added by task 6 of 873.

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

  grant      {ok, reason} of the `merge` away grant
  live_sessions {"<session id>": {name, status, window}} of the live agterm sessions; None = unknown
  (per feature, too: session (the recorded orchestrator), sessions (recorded task sessions), coordinator_running)

Commands: {id: "<type>-<issue>-<k>", type: ff|start|rerun|close-session|notify|report, issue, ...}; each is appended
to state["outbox"]; ff, start and rerun are also recorded as the issue's `intent` before `step` returns.
A start result is `{ok, session, name}`; a failed one is retried (`start_attempts`, `next_try`: 60 s, then 300 s).
"""
FMT = "%Y-%m-%dT%H:%M:%SZ"
START_DELAYS = (60, 300)
PAUSE_AFTER = 600
INTENT_TYPES = ("ff", "start", "rerun")
MERGE_WAIT = "merge"  # the `wait` of an issue whose merge failed or was interrupted: a new head tries again
import copy
import datetime as dt

FINISHED = ("done", "skipped")
STARTED = ("starting", "planning", "running")
TASK_DONE = ("merged", "released", "closed")
LATER_STAGES = ("release-ready", "released", "closed")
REVIVABLE = ("checkout",)  # a waiting checkout ends when the developer fixes it; it does not stop the run
REMAINING = ("todo", "starting", "planning", "running", "ready-for-merge")


def _secs(iso):
    return dt.datetime.strptime(iso, FMT).replace(tzinfo=dt.timezone.utc).timestamp()


def _plus(iso, seconds):
    return (dt.datetime.strptime(iso, FMT) + dt.timedelta(seconds=seconds)).strftime(FMT)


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
    if any(p.get("state") == "unknown" for p in prs):  # a recorded PR whose facts could not be read is unfinished
        return False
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
        self.prev = {n: i.get("reason") for n, i in state["issues"].items()
                     if i.get("status") == "waiting" and i.get("wait") == "ci"}

    def decide(self, issue, what, reason, by="script"):
        self.decs.append({"ts": self.now, "issue": issue, "what": what, "reason": reason, "by": by})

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
        if issue and type_ in INTENT_TYPES:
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
    if ctx.st["status"] != "running":  # the run stopped while the fast-forward was out: no session starts
        ctx.st["issues"][str(n)].pop("intent", None)
        if ctx.st["issues"][str(n)]["status"] == "starting":
            ctx.set(n, "todo")
        return
    if ev.get("ok"):
        ctx.emit("start", n)
    else:
        ctx.st["issues"][str(n)].pop("intent", None)
        ctx.set(n, "waiting", f"fast-forward refused: {ev.get('reason', '')}", wait="ff")


def _on_start(ctx, cmd, ev):
    n = cmd["issue"]
    iss = ctx.st["issues"][str(n)]
    for key in ("intent", "start_result", "hold", "start_ambiguous"):
        iss.pop(key, None)
    if ev.get("ok"):
        iss["session"] = {"id": ev.get("session"), "name": ev.get("name"), "started_by": "lead"}
        for key in ("start_attempts", "next_try"):
            iss.pop(key, None)
        ctx.set(n, "planning")
        return
    iss["start_attempts"] = k = iss.get("start_attempts", 0) + 1
    if ev.get("ambiguous"):  # a timeout: the session may exist; the retry looks for it first
        iss["start_ambiguous"] = True
    reason = ev.get("reason", "")
    if k < len(START_DELAYS) + 1:
        iss["next_try"] = _plus(ctx.now, START_DELAYS[k - 1])
        ctx.decide(n, f"start failed ({k})", reason)
        return
    iss.pop("next_try", None)
    ctx.set(n, "waiting", f"session could not be started: {reason}", wait="start")
    ctx.emit("notify", n, title=f"flowy lead: #{n} not started", body=f"session could not be started: {reason}")


def _on_close(ctx, cmd, ev):
    if not ev.get("ok"):
        ctx.decide(cmd.get("issue"), "close-session failed", ev.get("reason", ""))
        sess = (ctx.st["issues"].get(str(cmd.get("issue"))) or {}).get("session")
        if isinstance(sess, dict) and sess.get("id") == cmd.get("session"):
            sess.pop("closing", None)  # the next poll asks again


def _on_notify(ctx, cmd, ev):
    return None


def _on_rerun(ctx, cmd, ev):
    n = cmd["issue"]
    ctx.st["issues"][str(n)].pop("intent", None)
    rec = ctx.st["reruns"].setdefault(str(cmd["pr"]), {}).setdefault(cmd["head"], {"attempt": 1})
    if ev.get("ok"):
        rec["done"] = True
        return
    rec["refused"] = f"rerun refused on {cmd['head']}: {ev.get('reason', '')}"
    if ctx.st["issues"][str(n)]["status"] in ("ready-for-merge", "waiting"):
        ctx.set(n, "waiting", rec["refused"], wait="ci")


def _on_report(ctx, cmd, ev):
    return None


def _on_baseline(ctx, cmd, ev):
    if ev.get("ok") and isinstance(ev.get("baseline"), dict) and ev["baseline"]:
        ctx.st["issues"][str(cmd["issue"])]["baseline"] = ev["baseline"]


def _tried(st, pr, head):
    """True when (PR, head) was ever tried: the latest record or the history of every head tried on the PR."""
    rec = (st.get("merges") or {}).get(str(pr)) or {}
    return bool(head) and (rec.get("head") == head or head in (st.get("merge_heads") or {}).get(str(pr), []))


def _mark_tried(st, pr, head):
    st.setdefault("merges", {})[str(pr)] = {"head": head, "tried": True}
    heads = st.setdefault("merge_heads", {}).setdefault(str(pr), [])
    if head not in heads:
        heads.append(head)


def _clear_tried(st, pr, head):
    """Forget only the refused (PR, head); the other heads tried on the PR stay tried."""
    pr = str(pr)
    heads = [h for h in (st.get("merge_heads") or {}).get(pr, []) if h != head]
    if heads:
        st["merge_heads"][pr] = heads
    else:
        (st.get("merge_heads") or {}).pop(pr, None)
    rec = (st.get("merges") or {}).get(pr)
    if isinstance(rec, dict) and rec.get("head") == head:
        if heads:
            st["merges"][pr] = {"head": heads[-1], "tried": True}
        else:
            st["merges"].pop(pr)


def _on_merge(ctx, cmd, ev):
    """The (PR, head) stays recorded as tried after `merged` and `failed`; a `refused` one is evaluated again."""
    n, pr, head = cmd["issue"], str(cmd["pr"]), cmd.get("head")
    iss = ctx.st["issues"][str(n)]
    if ev.get("ok"):
        ctx.st.setdefault("merge_ok", {})[pr] = head
        ctx.st["merge_hold"] = pr  # no other merge until this one's base CI is known
        ctx.decide(n, "merged", f"#{pr} at {head}")
        return
    if ev.get("refused") is not None:
        _clear_tried(ctx.st, pr, head)
        if ev.get("released"):  # not dispatched (the run was not running): reconsidered when it runs again
            return
        reason = str(ev["refused"])
        if ev.get("pause"):
            if ctx.st["status"] == "running":
                ctx.st["status"] = f"paused: {reason}"
                ctx.decide(None, f"run {ctx.st['status']}", reason)
                ctx.emit("notify", n, title=f"flowy lead: #{n} run paused", body=reason)
        if iss["status"] == "ready-for-merge":
            ctx.set(n, "ready-for-merge", f"merge refused: {reason}")
        return
    why = ev.get("failed") or ev.get("reason") or "unknown"
    failed = ctx.st.setdefault("merge_failed", {}).setdefault(pr, [])
    if head not in failed:
        failed.append(head)
    ctx.set(n, "waiting", f"merge of #{pr} at {head} failed: {why}", wait=MERGE_WAIT)
    iss["grace"] = True  # one more poll for a new head before the run ends on this wait


# ---- after a merge (task 7 of 873): base CI, closing issues and sessions, cleanup ---------------------------------------

CI_VALUES = ("passed", "failed", "pending", "none", "unknown")
AFTER_TRIES = 3
AFTER_KEYS = {"close-issues": "issues", "close-sessions": "sessions"}


def _ci_waits(rec):
    """True while the base CI of a merged PR is not known well enough to go on."""
    return rec.get("ci") == "pending" or (rec.get("ci") == "unknown" and not rec.get("unknown_said"))


def _ci_polls(rec):
    """True while the base CI of a merged PR is still to be read (pending, or unreadable: polled without end)."""
    return rec.get("ci") in ("pending", "unknown")


def _after_recs(after):
    return list((after.get("prs") or {}).values())


def ci_waiting(state):
    """True when the base CI of any merged base PR is pending (or unknown for fewer than 3 checks)."""
    return any(_ci_waits(r) for iss in state["issues"].values() for r in _after_recs(iss.get("after") or {}))


def ci_failed(state):
    return any(r.get("ci") == "failed" for iss in state["issues"].values() for r in _after_recs(iss.get("after") or {}))


def after_open(iss):
    """True while the after-merge work of an issue is not finished (base CI, closing, cleanup of a done issue)."""
    after = iss.get("after")
    if not after:
        return False
    if any(_ci_polls(r) for r in _after_recs(after)):
        return True
    if iss.get("status") == "done":
        return any(after.get(k) is None for k in AFTER_KEYS.values()) or any(
            r.get("cleanup") is None for r in _after_recs(after))
    return False


def _after_sync(after):
    recs = _after_recs(after)
    after["sha"] = recs[-1].get("sha") if recs else None
    cis = [r.get("ci") for r in recs]
    for ci in ("failed", "pending", "unknown", "passed"):
        if ci in cis:
            after["ci"] = ci
            return
    after["ci"] = "none"


def _track_merges(ctx, features):
    """Record every merged base PR once; a merge the run did not make is reported as such."""
    for entry in ctx.plan["issues"]:
        n = entry["number"]
        iss = ctx.st["issues"][str(n)]
        feat = features.get(str(n))
        if feat is None or iss["status"] in ("todo", "skipped"):
            continue
        for p in feat.get("base_prs") or []:
            if p.get("state") != "merged":
                continue
            after = iss.setdefault("after", {"sha": None, "ci": "pending", "issues": None, "sessions": None,
                                             "tries": {}, "prs": {}})
            key = str(p["pr"])
            sha = p.get("merged_sha")
            if key in after["prs"]:
                rec = after["prs"][key]
                if not rec.get("sha") and sha:  # the merge commit was not readable at first: it is checked now
                    rec.update(sha=sha, ci="pending", unknown=0)
                    rec.pop("unknown_said", None)
                    _after_sync(after)
                continue
            head = p.get("head")
            confirmed = (ctx.st.get("merge_ok") or {}).get(key) == head
            attempted = not confirmed and _tried(ctx.st, p["pr"], head) and \
                head not in (ctx.st.get("merge_failed") or {}).get(key, [])
            by = "run" if confirmed else "unsure" if attempted else "outside"
            after["prs"][key] = {"sha": sha, "head": head, "by": by, "ci": "pending" if sha else "none", "unknown": 0, "cleanup": None}
            _after_sync(after)
            if by == "unsure":
                reason = f"#{p['pr']} was merged into {ctx.plan['base']}; a merge attempt of the run was interrupted"
                ctx.decide(n, "merged (attempt interrupted)", reason)
                ctx.emit("notify", n, title=f"flowy lead: #{n} merged", body=reason)
            elif by == "outside":
                reason = f"#{p['pr']} was merged into {ctx.plan['base']} by someone else"
                ctx.decide(n, "merged outside the run", reason, by="outside the run")
                ctx.emit("notify", n, title=f"flowy lead: #{n} merged outside the run", body=reason)


def _inflight(ctx, type_, n, pr=None):
    return any(c["type"] == type_ and c.get("issue") == n and (pr is None or c.get("pr") == pr)
               for c in ctx.st["outbox"])


def _cleanup_due(feat, iss):
    """A task PR (the issue is not done): only once the coordinator recorded a merge for each merged base PR."""
    if iss["status"] == "done" or feat is None or feat.get("all_tasks_merged"):
        return True
    merged = [t for t in (feat.get("tasks") or {}).values() if t.get("stage") in ("merged", "released")]
    return len(merged) >= len(_after_recs(iss.get("after") or {}))


def _after_rules(ctx, features):
    if ctx.st["status"] != "running":
        return
    for entry in ctx.plan["issues"]:
        n = entry["number"]
        iss = ctx.st["issues"][str(n)]
        after = iss.get("after")
        if not after:
            continue
        waiting = False
        for pr, rec in after["prs"].items():
            if _ci_polls(rec) and rec.get("sha"):
                ctx.emit("base-ci", n, pr=int(pr), sha=rec["sha"])
            if _ci_waits(rec):
                waiting = True
        if waiting:
            continue
        if iss["status"] == "done":
            nxt = next((t for t, k in AFTER_KEYS.items() if after.get(k) is None), None)
            if nxt:
                if not _inflight(ctx, nxt, n):
                    ctx.emit(nxt, n, pr=int(list(after["prs"])[-1]))
                continue
        if not _cleanup_due(features.get(str(n)), iss):
            continue
        for pr, rec in after["prs"].items():
            if rec.get("cleanup") is None and not _inflight(ctx, "cleanup", n, int(pr)):
                ctx.emit("cleanup", n, pr=int(pr))
                break


def _ask_rules(ctx, facts, features):
    """One `ask` per plain task question of a running feature, once per need id (task 8 of 873).
    Nothing is asked when the run cost is unknown or at the budget (no model launch then)."""
    if ctx.st["status"] != "running":
        return
    cost = facts.get("cost", 0)
    if cost is None or cost >= ctx.plan["budget_usd"]:
        return
    asked = ctx.st.setdefault("asked", {})
    for entry in ctx.plan["issues"]:
        n = entry["number"]
        if ctx.st["issues"][str(n)]["status"] != "running":
            continue
        for need in (features.get(str(n)) or {}).get("needs") or []:
            key = f"{n}:{need.get('id')}"
            if need.get("plain") is True and key not in asked:
                asked[key] = "asking"
                ctx.emit("ask", n, need=need["id"], task=need.get("task"))


def _on_ask(ctx, cmd, ev):
    n = cmd["issue"]
    asked = ctx.st.setdefault("asked", {})
    key = f"{n}:{cmd['need']}"
    if ev.get("deferred") or ev.get("released"):
        asked.pop(key, None)  # no model ran: the need is asked again when the run may
        return
    if ev.get("ok") and ev.get("answered"):
        by = ev.get("by") if ev.get("by") in ("leader", "advisor") else "leader"
        asked[key] = f"answered by {by}"
        ctx.decide(n, f"question {cmd['need']} answered", f"a {by} model answer was recorded", by=by)
        return
    why = ev.get("developer") or ev.get("reason") or "no answer"
    asked[key] = f"developer: {why}"
    ctx.decide(n, f"question {cmd['need']} left to the developer", why)
    ctx.emit("notify", n, title=f"flowy lead: #{n} question {cmd['need']} needs you",
             body=f"question {cmd['need']} was not answered by a model; see the run decisions")


def _gave_up(ctx, n, what, reason):
    ctx.decide(n, f"{what} gave up", f"{reason} (tried {AFTER_TRIES} times)")
    ctx.emit("notify", n, title=f"flowy lead: #{n} {what} failed", body=f"{reason}; the run goes on")


def _on_base_ci(ctx, cmd, ev):
    n = cmd["issue"]
    after = ctx.st["issues"][str(n)].get("after") or {}
    rec = (after.get("prs") or {}).get(str(cmd["pr"]))
    if rec is None:
        return
    ci = ev.get("ci") if ev.get("ok") and ev.get("ci") in CI_VALUES else "unknown"
    rec["ci"] = ci
    if ci == "unknown":
        rec["unknown"] = rec.get("unknown", 0) + 1
        if rec["unknown"] >= AFTER_TRIES and not rec.get("unknown_said"):
            rec["unknown_said"] = True
            ctx.decide(n, "base CI unknown", f"#{cmd['pr']} at {cmd.get('sha')}: unreadable {AFTER_TRIES} times; "
                       "the run goes on and keeps checking")
    else:
        rec["unknown"] = 0
    _after_sync(after)


def _on_after(ctx, cmd, ev):
    n = cmd["issue"]
    after = ctx.st["issues"][str(n)].get("after") or {}
    if cmd["type"] == "cleanup":
        holder, key = (after.get("prs") or {}).get(str(cmd["pr"])), "cleanup"
    else:
        holder, key = after, AFTER_KEYS[cmd["type"]]
    if holder is None:
        return
    if ev.get("ok"):
        holder[key] = "ok"
        return
    tries = after.setdefault("tries", {})
    tkey = f"{cmd['type']}-{cmd.get('pr')}" if cmd["type"] == "cleanup" else cmd["type"]
    tries[tkey] = tries.get(tkey, 0) + 1
    ctx.decide(n, f"{cmd['type']} failed", ev.get("reason", ""))
    if tries[tkey] >= AFTER_TRIES:
        holder[key] = "gave up"
        _gave_up(ctx, n, cmd["type"], ev.get("reason", ""))


RESULTS = {"ff": _on_ff, "start": _on_start, "rerun": _on_rerun, "report": _on_report,
           "close-session": _on_close, "notify": _on_notify, "baseline": _on_baseline, "merge": _on_merge,
           "base-ci": _on_base_ci, "close-issues": _on_after, "close-sessions": _on_after, "cleanup": _on_after, "ask": _on_ask}


def _apply_result(ctx, ev):
    cmd = _pop_outbox(ctx, ev.get("id"))
    if cmd is None:
        return
    if cmd.get("cancelled"):  # the run stopped while it was out: its answer means nothing
        if cmd.get("issue") is not None:
            ctx.st["issues"][str(cmd["issue"])].pop("intent", None)
            if ctx.st["issues"][str(cmd["issue"])]["status"] == "starting":
                ctx.set(cmd["issue"], "todo")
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
            head = p["head"]
            seen = reruns.setdefault(str(p["pr"]), {})  # attempts by (PR, head) for the whole run
            rec = seen.get(head)
            if rec is None:
                if p.get("run") is None:
                    verdict = f"CI red on {head} and it has no run to rerun"
                else:
                    seen[head] = {"attempt": p.get("attempt", 1)}
                    ctx.emit("rerun", n, pr=p["pr"], run=p["run"], head=head)
            elif rec.get("refused"):
                verdict = rec["refused"]
            elif p.get("attempt", 1) > rec["attempt"] or (
                    rec.get("done") and p.get("attempt", 1) == rec["attempt"]):
                verdict = f"CI red after a rerun on {head}"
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
                status == "waiting" and iss.get("wait") in ("ci", MERGE_WAIT)):
            continue
        if _feature_done(feat):
            ctx.set(n, "done")
            continue
        if status == "planning" and feat.get("stage") == "in-progress":
            ctx.set(n, "running")
            status = "running"
            if not iss.get("baseline"):  # the first in-progress, after the approval: the plan files are hashed now
                ctx.emit("baseline", n)
        if status == "waiting" and iss.get("wait") == MERGE_WAIT:
            continue  # only a new head or the PR being merged ends this wait (_merge_rule)
        if status in ("planning", "running", "waiting"):
            if status != "waiting" and not active_work(feat) and _open_prs(feat):
                ctx.set(n, "ready-for-merge")
        elif status == "ready-for-merge" and active_work(feat):
            ctx.set(n, "running")
        if ctx.st["issues"][str(n)]["status"] == "ready-for-merge" or (
                ctx.st["issues"][str(n)]["status"] == "waiting" and ctx.st["issues"][str(n)].get("wait") == "ci"):
            _ci_rule(ctx, n, feat)


def _merge_rule(ctx, facts, features):
    """Reasons of a `ready-for-merge` issue that is not merged by the script (AC-7): its merge rule, a missing grant;
    a merge that failed waits for a new head. Nothing is queued here (see _merge_schedule)."""
    grant = facts.get("grant") if isinstance(facts.get("grant"), dict) else {"ok": False, "reason": "no grant read"}
    for entry in ctx.plan["issues"]:
        n = entry["number"]
        iss = ctx.st["issues"][str(n)]
        feat = features.get(str(n))
        if feat is None:
            continue
        open_prs = _open_prs(feat)
        if iss["status"] == "waiting" and iss.get("wait") == MERGE_WAIT:
            if all(_tried(ctx.st, p["pr"], p.get("head")) for p in open_prs):
                continue
            ctx.set(n, "ready-for-merge")
        if iss["status"] != "ready-for-merge" or not open_prs:
            continue
        if entry.get("merge") != "script":
            ctx.set(n, "ready-for-merge", "waits for the developer's merge")
            continue
        if ctx.st["status"] != "running" or any(c["type"] == "merge" and c.get("issue") == n for c in ctx.st["outbox"]):
            continue
        if not grant.get("ok"):
            ctx.set(n, "ready-for-merge", f"no merge grant: {grant.get('reason', '')}")


def _merge_schedule(ctx, facts, features):
    """Queue one `merge` per open base PR head that was not tried yet, recorded before it runs (intent first).

    Runs after the pause and stop rules and only in a running run: a merge is never queued for a run that paused or
    stopped in the same pass. The gate itself is flowy_lead_merge's; every eligible pair is queued, so a refused PR
    never starves the next one."""
    grant = facts.get("grant") if isinstance(facts.get("grant"), dict) else {}
    if ctx.st["status"] != "running" or not grant.get("ok") or ci_waiting(ctx.st):
        return  # a merged base PR whose CI is not known yet holds the next merge
    hold = ctx.st.get("merge_hold")
    if hold:  # the run's last merge: wait until it is seen as merged (its CI hold starts then)
        seen = any(hold in (i.get("after") or {}).get("prs", {}) for i in ctx.st["issues"].values())
        if not seen:
            return
        ctx.st.pop("merge_hold")
    for entry in ctx.plan["issues"]:
        n = entry["number"]
        iss = ctx.st["issues"][str(n)]
        feat = features.get(str(n))
        if feat is None or iss["status"] != "ready-for-merge" or entry.get("merge") != "script":
            continue
        for p in _open_prs(feat):
            head = p.get("head")
            # ci "none" goes to the gate too: it records why (no required check has run on the head)
            if head and p.get("ci") in ("passed", "none") and not _tried(ctx.st, p["pr"], head):
                _mark_tried(ctx.st, p["pr"], head)  # intent first: a restart never repeats it
                ctx.emit("merge", n, pr=p["pr"], head=head)


def _any_active(ctx, features):
    for n, iss in ctx.st["issues"].items():
        if iss["status"] in FINISHED:
            continue
        feat = features.get(n)
        if iss["status"] == "todo":  # a feature that already exists and works is active work, whoever made it
            if feat is not None and active_work(feat):
                return True
            continue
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
            if di.get("wait") == "ci" and ctx.prev.get(str(d)) != di.get("reason"):
                return False
            return True
        if d not in seen and _blocked(ctx, d, seen + (n,)):
            return True
    return False


def _stop(ctx, status):
    ctx.st["status"] = status
    ctx.st["stopped"] = None if status == "done" else status
    for cmd in list(ctx.st["outbox"]):  # no session starts after a stop
        if cmd["type"] == "ff":
            ctx.st["outbox"].remove(cmd)
            iss = ctx.st["issues"][str(cmd["issue"])]
            iss.pop("intent", None)
            if iss["status"] == "starting":
                ctx.set(cmd["issue"], "todo")
        elif cmd["type"] == "start":
            cmd["cancelled"] = True
    ctx.decide(None, f"run {status}", status)
    ctx.emit("report", None, status=status)


def _check_stop(ctx, facts, active):
    issues = ctx.st["issues"]
    if facts.get("base_ci") == "failed" or ci_failed(ctx.st):
        return _stop(ctx, "stopped: red base CI")
    if all(i["status"] in FINISHED for i in issues.values()):
        return None if any(after_open(i) for i in issues.values()) else _stop(ctx, "done")
    if any(after_open(i) for i in issues.values()):
        return None
    cost = facts.get("cost", 0)
    if cost is not None and cost >= ctx.plan["budget_usd"] and not active:
        return _stop(ctx, "stopped: run budget spent")
    for entry in ctx.plan["issues"]:
        i = issues[str(entry["number"])]
        if i["status"] in REMAINING[1:] or (i["status"] == "waiting" and i.get("wait") in REVIVABLE):
            return None
        if i["status"] == "waiting" and i.get("wait") == "ci" and ctx.prev.get(str(entry["number"])) != i.get("reason"):
            return None  # a new CI wait gets one more poll: a new head ends it
        if i["status"] == "waiting" and i.get("wait") == MERGE_WAIT and i.pop("grace", None):
            return None
        if i["status"] == "todo" and not _blocked(ctx, entry["number"]):
            return None
    return _stop(ctx, "stopped: every remaining issue waiting or skipped")


def _maybe_start(ctx, facts, active):
    issues = ctx.st["issues"]
    # the previous issue must be finished or waiting for the developer (a ready PR, a wait), never half-done
    if active or any(i["status"] in STARTED for i in issues.values()):
        return
    cost = facts.get("cost", 0)
    if cost is None or cost >= ctx.plan["budget_usd"]:  # unknown cost: no start until a consistent total exists
        return
    if ci_waiting(ctx.st):  # the base CI of a merge is not known yet
        return
    if ctx.st.get("launch_hold"):  # the first listing after a restart was incomplete: a session may exist already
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


def _sess(iss):
    s = iss.get("session")
    return {"id": s} if isinstance(s, str) else s if isinstance(s, dict) else None


def _find_session(state, facts, n):
    """The session of issue n found by facts: the feature's recorded one, the stored id, then the start name."""
    iss = state["issues"][str(n)]
    feat = (facts.get("features") or {}).get(str(n))
    live = facts.get("live_sessions")
    if feat and feat.get("session"):
        return {"id": feat["session"], "name": (live or {}).get(feat["session"], {}).get("name"),
                "started_by": "feature"}
    stored = (iss.get("start_result") or {}).get("id")
    if stored and live and stored in live:
        return {"id": stored, "name": live[stored].get("name"), "started_by": "lead"}
    for sid, info in (live or {}).items():
        if info.get("name") == f"lead-{state.get('run')}-{n}":
            # a name alone proves no ownership: it stops a second start, it gives no right to close the session
            return {"id": sid, "name": info.get("name"), "started_by": "name"}
    return None


def _drop(ctx, n, types):
    ctx.st["outbox"] = [c for c in ctx.st["outbox"] if not (str(c.get("issue")) == str(n) and c["type"] in types)]
    ctx.st["issues"][str(n)].pop("intent", None)


def _adopt(ctx, n, facts, launch):
    """An issue with a start out (or held): adopt the session that exists, hold while liveness is unknown.

    Nothing found and liveness known: a feature folder without a recorded session waits for the developer; else
    `launch` emits one start (with a fresh fast-forward), otherwise the issue is due for the start rule at once."""
    iss = ctx.st["issues"][str(n)]
    found = _find_session(ctx.st, facts, n)
    _drop(ctx, n, ("start",))
    if found:
        iss.pop("hold", None)
        iss.pop("start_result", None)
        for key in ("start_attempts", "next_try", "start_ambiguous"):
            iss.pop(key, None)
        iss["session"] = found
        ctx.set(n, "planning")
    elif facts.get("live_sessions") is None:
        iss["hold"] = True
        ctx.set(n, "starting", "session liveness unknown")
    elif (facts.get("features") or {}).get(str(n)):
        iss.pop("hold", None)
        reason = "a feature folder exists without a recorded session"
        ctx.set(n, "waiting", reason, wait="session")
        ctx.emit("notify", int(n), title=f"flowy lead: #{n} needs a look", body=reason)
    else:
        iss.pop("hold", None)
        ctx.set(n, "starting")
        if launch:
            ctx.emit("start", int(n), refresh=True)
        else:
            iss.setdefault("next_try", ctx.now)


def _unseen_merge(state, facts):
    """True when a base PR is merged that the run has not recorded yet (its base CI is not known)."""
    for n, feat in (facts.get("features") or {}).items():
        recorded = ((state["issues"].get(n) or {}).get("after") or {}).get("prs") or {}
        if any(p.get("state") == "merged" and str(p.get("pr")) not in recorded for p in feat.get("base_prs") or []):
            return True
    return False


def recheck_failed_ci(state):
    """On an explicit resume, a red base commit is checked again before more work (in place)."""
    for iss in state["issues"].values():
        after = iss.get("after") or {}
        for rec in _after_recs(after):
            if rec.get("ci") == "failed":
                rec.update(ci="pending", unknown=0)
                rec.pop("unknown_said", None)
        if after:
            _after_sync(after)


def recover(state, facts, now, plan=None):
    """(state, commands, decisions) after a restart: adopt or keep a started session, never start a second one.

    Every persisted start is dropped from the outbox; only when nothing is found, liveness is known and the run
    may start (running, budget left), one new start is made; otherwise the start rule sees the issue later.
    A persisted ff is dropped (the start rule retries it); a persisted rerun is dropped and its record waits for the
    developer, as nobody knows whether gh ran."""
    ctx = _Ctx(copy.deepcopy(state), plan, now)
    if facts.get("live_sessions") is None:
        ctx.st["launch_hold"] = True  # no new launch until a complete listing (step clears it)
    cost = facts.get("cost", 0)
    launch = ctx.st["status"] == "running" and cost is not None and (plan is None or cost < plan["budget_usd"]) \
        and not ci_waiting(ctx.st) and not _unseen_merge(ctx.st, facts)
    for c in [c for c in ctx.st["outbox"] if c["type"] == "ask"]:
        # a model may have run and been charged: never replayed, the developer decides
        ctx.st["outbox"] = [x for x in ctx.st["outbox"] if x["id"] != c["id"]]
        why = "the run stopped while the question session ran; it is not asked again"
        ctx.st.setdefault("asked", {})[f"{c.get('issue')}:{c.get('need')}"] = f"developer: {why}"
        ctx.decide(c.get("issue"), f"question {c.get('need')} left to the developer", why)
        ctx.emit("notify", c.get("issue"), title=f"flowy lead: #{c.get('issue')} question {c.get('need')} needs you",
                 body=f"question {c.get('need')} was not answered by a model; see the run decisions")
    for n, iss in list(ctx.st["issues"].items()):
        mine = [c for c in ctx.st["outbox"] if str(c.get("issue")) == n]
        backoff = iss["status"] == "starting" and not iss.get("intent") and (iss.get("next_try") or iss.get("start_attempts"))
        if iss.get("session") is None and (iss.get("hold") or backoff or any(c["type"] == "start" for c in mine)):
            _adopt(ctx, n, facts, launch)
        elif any(c["type"] == "ff" for c in mine):
            _drop(ctx, n, ("ff",))
            if iss["status"] == "starting":
                ctx.set(n, "todo")
        for c in mine:
            if c["type"] == "rerun":
                rec = ctx.st["reruns"].get(str(c.get("pr")), {}).get(c.get("head"))
                if rec is not None and not rec.get("done") and not rec.get("refused"):
                    rec["refused"] = f"rerun on {c.get('head')} was not confirmed before a restart"
        if any(c["type"] == "rerun" for c in mine):
            _drop(ctx, n, ("rerun",))
        for c in mine:
            if c["type"] == "merge":  # whether gh ran is unknown: the PR state says, the developer decides
                _drop(ctx, n, ("merge",))
                prs = ((facts.get("features") or {}).get(n) or {}).get("base_prs") or []
                if not any(p.get("pr") == c.get("pr") and p.get("state") == "merged" for p in prs):
                    ctx.set(int(n), "waiting", f"merge of #{c.get('pr')} at {c.get('head')} interrupted; "
                            "the developer decides", wait=MERGE_WAIT)
    return ctx.st, ctx.cmds, ctx.decs


def _planning_rules(ctx, facts):
    features = facts.get("features") or {}
    live = facts.get("live_sessions")
    for entry in ctx.plan["issues"]:
        n = entry["number"]
        iss = ctx.st["issues"][str(n)]
        sess = _sess(iss)
        feat = features.get(str(n))
        if sess is None or iss["status"] in FINISHED:
            continue
        if iss["status"] == "planning" and feat is None and live is not None and sess["id"] not in live:
            ctx.set(n, "waiting", "feature session ended before the feature folder existed", wait="session")
            ctx.emit("notify", n, title=f"flowy lead: #{n} stopped",
                     body="feature session ended before the feature folder existed")
            continue
        if (feat and feat.get("stage") == "in-progress" and feat.get("coordinator_running")
                and sess.get("started_by") == "lead" and live and sess["id"] in live
                and isinstance(iss.get("session"), dict) and not sess.get("closing")):
            iss["session"]["closing"] = True
            ctx.emit("close-session", n, session=sess["id"], window=live[sess["id"]].get("window"))
            if iss["status"] == "planning":
                ctx.set(n, "running")


def _retry_starts(ctx, facts):
    """An issue that waits for its next try looks for the session it may have made, then starts again."""
    cost = facts.get("cost", 0)
    hold = ci_waiting(ctx.st)  # no new launch while a merge's base CI is not known; an existing session is adopted
    for entry in ctx.plan["issues"]:
        n = entry["number"]
        iss = ctx.st["issues"][str(n)]
        if iss["status"] != "starting" or iss.get("intent") or iss.get("hold") or not iss.get("next_try"):
            continue
        if cost is not None and cost >= ctx.plan["budget_usd"]:
            for key in ("start_attempts", "next_try"):
                iss.pop(key, None)
            ctx.set(n, "todo")
        elif cost is not None and iss["next_try"] <= ctx.now:
            if facts.get("live_sessions") is not None:
                _adopt(ctx, str(n), facts, not hold)  # a failed start may have made the session: find it first
            elif not iss.get("start_ambiguous") and not hold:
                ctx.emit("start", n, refresh=True)


def _resolve_holds(ctx, facts):
    if facts.get("live_sessions") is None:
        return
    for n, iss in list(ctx.st["issues"].items()):
        if iss.get("hold") and iss.get("session") is None:
            _adopt(ctx, n, facts, False)  # the start rule starts it once the run is running and under budget


def _blocked_name(facts, iss, feat):
    live = facts.get("live_sessions") or {}
    sess = _sess(iss)
    ids = [sess["id"]] if sess else []
    if feat:
        ids += [feat.get("session")] + list(feat.get("sessions") or [])
    for sid in ids:
        if sid and (live.get(sid) or {}).get("status") == "blocked":
            return live[sid].get("name") or sid
    return None


def _pause_rule(ctx, facts):
    """A permission block of 10 minutes pauses the run; it goes on when nothing is blocked (AC-10)."""
    if facts.get("live_sessions") is None:
        return
    features = facts.get("features") or {}
    worst = None
    for n, iss in ctx.st["issues"].items():
        name = None if iss["status"] in FINISHED else _blocked_name(facts, iss, features.get(n))
        if name is None:
            iss.pop("blocked_since", None)
            iss.pop("blocked_name", None)
            continue
        since = iss.setdefault("blocked_since", ctx.now)
        iss["blocked_name"] = name
        if worst is None and _secs(ctx.now) - _secs(since) >= PAUSE_AFTER:
            worst = name
    status = ctx.st["status"]
    if worst and status == "running":
        ctx.st["status"] = f"paused: permission block {worst}"
        ctx.decide(None, f"run {ctx.st['status']}", "a session waits for a permission for 10 minutes")
        ctx.emit("notify", None, title="flowy lead: run paused", body=f"permission block in session {worst}")
    elif not worst and status.startswith("paused: permission block"):
        ctx.st["status"] = "running"
        ctx.decide(None, "run running", "no session is blocked")


def halt(state, status, now, plan):
    """(state, commands, decisions) that stop a run that is not finished yet (the plan changed, ...)."""
    ctx = _Ctx(copy.deepcopy(state), plan, now)
    if ctx.st["status"] != "done" and not str(ctx.st["status"]).startswith("stopped"):
        _stop(ctx, status)
    return ctx.st, ctx.cmds, ctx.decs


def step(state, event, now, plan):
    ctx = _Ctx(copy.deepcopy(state), plan, now)
    if event.get("type") == "result":
        _apply_result(ctx, event)
    elif event.get("type") == "facts" and (ctx.st["status"] == "running" or ctx.st["status"].startswith("paused")):
        facts = event.get("facts") or {}
        features = facts.get("features") or {}
        if facts.get("live_sessions") is not None:
            ctx.st.pop("launch_hold", None)
        _resolve_holds(ctx, facts)
        _update_issues(ctx, features)
        _track_merges(ctx, features)
        _merge_rule(ctx, facts, features)
        _planning_rules(ctx, facts)
        _pause_rule(ctx, facts)
        if ctx.st["status"] == "running":
            _retry_starts(ctx, facts)
        _skip_dependents(ctx)
        active = _any_active(ctx, features)
        _check_stop(ctx, facts, active)
        _ask_rules(ctx, facts, features)
        _after_rules(ctx, features)
        _merge_schedule(ctx, facts, features)
        if ctx.st["status"] == "running":
            _maybe_start(ctx, facts, active)
    return ctx.st, ctx.cmds, ctx.decs
