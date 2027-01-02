#!/usr/bin/env python3
"""Per-task AI cost tracking for the cs-* workflow.

record  - hook entry (Stop / SessionEnd). Reads hook JSON on stdin. Does nothing
          unless FLOWY_TASK_DIR is set or the transcript has a FLOWY-BIND line (see
          `bound`). Writes an idempotent per-session snapshot to
          <that dir>/cost/<session_id>.json, then re-renders cost.md. A session that printed bind
          lines for two or more phase steps (specs, plan, decompose, orchestrator) gets one
          <session_id>.<step>.json per step instead; every session also gets
          <session_id>.requests.jsonl, one row per request.
render  - render cost.md for a task dir, or a feature dir (sums all tasks).
explain - read-only: what each session of a feature folder cost and why (split, subagents, totals).
backfill - split old feature-level orchestrator snapshots into planning and orchestrator at the first task event.
Never raises in hook mode: a cost failure must not break a session.
"""
import json, os, re, sys, glob, datetime, pathlib, time, urllib.parse

BASE = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(BASE / "bin"))
import flowy_statefile  # noqa: E402
FIELDS = ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h")
USD = chr(36)


def load_pricing():
    return json.loads((BASE / "pricing.json").read_text())["models"]


def model_key(m, pricing):
    if m in pricing:
        return m
    for k in pricing:  # tolerate suffixes such as "[1m]"
        if m.startswith(k):
            return k
    return m


def _add(per_model, model, req, pricing):
    """Add one request (the FIELDS of `req`) to the totals of its model."""
    t = per_model.setdefault(model, dict.fromkeys(FIELDS, 0) | {"messages": 0})
    for field in FIELDS:
        t[field] += req[field]
    t["messages"] += 1
    long = ((pricing or {}).get(model_key(model, pricing or {})) or {}).get("long_context")
    if long and sum(req[field] for field in FIELDS if field != "output") > long["above"]:
        over = t.setdefault("long_context", dict.fromkeys(FIELDS, 0))
        for field in FIELDS:
            over[field] += req[field]


def _agent(path, first):
    if first:
        return "main"
    try:
        meta = json.loads(pathlib.Path(os.path.splitext(path)[0] + ".meta.json").read_text())
        kind = meta.get("agentType")
        return kind if isinstance(kind, str) and kind else "unknown"
    except (OSError, ValueError, AttributeError):
        return "unknown"


def _tool_names(msg, name_of=None):
    """(identity, name) of the tool_use blocks of a message. The identity is the block id when it is a string,
    else the block itself, so a repeated record without ids adds no name twice."""
    content = msg.get("content")
    out = []
    for b in content if isinstance(content, list) else []:
        if isinstance(b, dict) and b.get("type") == "tool_use" and isinstance(b.get("name"), str):
            tid = b.get("id")
            ident = tid if isinstance(tid, str) and tid else ("anon", json.dumps(b, sort_keys=True, default=str))
            out.append((ident, name_of(b) if name_of else b["name"]))
    return out


def _gather(store, key, msg, name_of=None):
    names, ids = store.setdefault(key, ([], set()))
    for ident, name in _tool_names(msg, name_of):
        if ident not in ids:
            ids.add(ident)
            names.append(name)


def scan(paths, since=None, pricing=None, until=None, rows=None, name_of=None):
    """Per-model totals of the requests in `paths`. A list passed as `rows` gets one dict per counted request
    (ts, model, the FIELDS, agent, tools). A request without a timestamp is placed (since/until) by the previous one."""
    seen, per_model, tools_by_key, last = set(), {}, {}, None
    for i, p in enumerate(paths):
        agent = None
        try:
            fh = open(p, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                if '"usage"' not in line and not (rows is not None and '"tool_use"' in line):
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                msg = rec.get("message") if isinstance(rec, dict) else None
                if not isinstance(msg, dict):
                    continue
                u, mid, model = msg.get("usage"), msg.get("id"), msg.get("model")
                key = (mid, rec.get("requestId")) if isinstance(mid, str) else None
                own = {}
                if rows is not None:  # tool names of every record of the request, usage or not
                    _gather(tools_by_key if mid and key else own, key or 0, msg, name_of)
                if not u or not model or model == "<synthetic>":
                    continue
                own_ts = rec.get("timestamp")
                if not isinstance(own_ts, str):
                    own_ts = None  # a malformed stamp counts as a missing one
                ts = own_ts or last
                last = ts
                if since and (ts or "") < since:
                    continue  # before the FLOWY-BIND line: not this feature's cost
                if until and (ts or "") >= until:
                    continue  # from the FLOWY-BIND line on: counted, not left out
                key = (mid, rec.get("requestId"))
                if mid and key in seen:
                    continue
                seen.add(key)
                cc = u.get("cache_creation") or {}
                w1h = cc.get("ephemeral_1h_input_tokens", 0) or 0
                w5m = cc.get("ephemeral_5m_input_tokens")
                if w5m is None:
                    w5m = (u.get("cache_creation_input_tokens", 0) or 0) - w1h
                req = {
                    "input": u.get("input_tokens", 0) or 0,
                    "output": u.get("output_tokens", 0) or 0,
                    "cache_read": u.get("cache_read_input_tokens", 0) or 0,
                    "cache_write_5m": max(w5m, 0),
                    "cache_write_1h": w1h,
                }
                _add(per_model, model, req, pricing)
                if rows is not None:
                    if agent is None:
                        agent = _agent(p, i == 0)
                    rows.append({"ts": own_ts, "model": model, **req, "agent": agent,
                                 "_key": key if mid else None, "_own": own.get(0, ([],))[0]})
    if rows is not None:
        for row in rows:
            key, own = row.pop("_key", None), row.pop("_own", [])
            row["tools"] = list(tools_by_key[key][0]) if key in tools_by_key else own
    return per_model


def _raw(t, p):
    """Cost of the totals `t` at the rates `p`, in millionths of a dollar, unrounded."""
    cost = sum(t[f] * p[f] for f in FIELDS)
    if "long_context" in t and "long_context" in p:  # requests over the threshold pay the difference
        cost += sum(t["long_context"][f] * (p["long_context"][f] - p[f]) for f in FIELDS)
    return cost


def price(per_model, pricing):
    total = 0.0
    for m, t in per_model.items():
        p = pricing.get(model_key(m, pricing))
        if p:
            t["usd"] = round(_raw(t, p) / 1e6, 4)
        else:
            t["usd"] = None
        total += t["usd"] or 0
    return round(total, 4)


BIND = re.compile(r"^FLOWY-BIND=(\S+) step=([\w-]+)$", re.M)
STEPS = ("specs", "plan", "decompose", "orchestrator")
# subagent type (meta agentType) -> (step, role) its requests are costed under
AGENT_STEPS = {
    "implementer": ("implement", "implementer"), "template-implementer": ("implement", "implementer"),
    "fixer": ("validate-fixer", "fixer"), "pr-fixer": ("pr-fix", "fixer"),
    "code-reviewer": ("review", "code_reviewer"), "security-reviewer": ("review", "code_reviewer"),
    "verifier": ("review-verify", "verifier"),
}
ORCH_STEPS = ("specs", "plan", "decompose", "planning", "orchestrator", "need")


START = re.compile(r"^(?:run\s+)?`?/flowy-feature(?=[\s`]|$)", re.I)


def _prompt(rec):
    """Stripped text of a record the user typed, else None (also for anything of an unexpected shape).
    A prompt typed while a turn is running is a `queued_command` attachment, not a `user` record."""
    if not isinstance(rec, dict) or rec.get("type") not in ("user", "attachment"):
        return None
    if rec.get("isMeta") or rec.get("isSidechain") or rec.get("isCompactSummary"):
        return None
    if rec["type"] == "user":
        msg = rec.get("message")
        content = msg.get("content") if isinstance(msg, dict) else None
    else:
        att = rec.get("attachment")
        if not isinstance(att, dict) or att.get("type") != "queued_command" or att.get("commandMode") != "prompt":
            return None
        origin = att.get("origin")
        if not isinstance(origin, dict) or origin.get("kind") != "human":
            return None
        content = att.get("prompt")
    if isinstance(content, list):
        if not content or not all(isinstance(b, dict) and b.get("type") != "tool_result" for b in content):
            return None
        content = " ".join(b["text"] for b in content if isinstance(b.get("text"), str))
    if not isinstance(content, str):
        return None
    text = content.strip()
    return None if text.startswith(("<task-notification>", "<local-command-", "[Request interrupted")) else text


def _starts_feature(text):
    command = text.startswith(("<command-message>", "<command-name>")) and "<command-name>/flowy-feature</command-name>" in text
    return command or bool(START.match(text)) or text.startswith("Read the Flowy resume skill at ")


def bound(tp, cwd=None, binds=None):
    """Untagged sessions (the orchestrator) tag themselves by printing a line
    'FLOWY-BIND=<feature dir> step=<step>' from a command (absolute, or relative to cwd); the last one wins.
    Returns (dir, step, since). `since` is None for a clean session, which counts from its first request: every
    bind line names one feature, a prompt that starts that feature comes before the first one, no request or
    compact summary comes before that prompt, and no other prompt or compact summary between it and the line.
    Otherwise `since` is the timestamp of the first line of the last run of bind lines for one feature."""
    hit = feature = since = start = None
    clean = True
    try:
        with open(tp, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                has_bind = "FLOWY-BIND=" in line and '"tool_result"' in line
                # the history is parsed only while it can still decide whether the session is clean
                history = clean and hit is None and (
                    '"user"' in line or '"usage"' in line or '"queued_command"' in line or "isCompactSummary" in line)
                if not has_bind and not history:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(rec, dict):
                    continue
                msg = rec.get("message")
                msg = msg if isinstance(msg, dict) else {}
                if history:
                    text = _prompt(rec)
                    if rec.get("isCompactSummary"):
                        clean = False
                    elif start is None and msg.get("usage") and msg.get("model") not in (None, "<synthetic>"):
                        clean = False
                    elif text is not None:
                        same = " ".join(text.split())
                        if start is not None:
                            clean = same == start
                        elif _starts_feature(text):
                            start = same
                content, ts = msg.get("content"), rec.get("timestamp")
                if not has_bind or not ts or not isinstance(content, list):
                    continue
                for block in content:
                    if not isinstance(block, dict) or block.get("type") != "tool_result":
                        continue
                    c = block.get("content")
                    texts = [c] if isinstance(c, str) else [x.get("text", "") for x in c or [] if isinstance(x, dict)]
                    for t in texts:
                        for m in BIND.finditer(t):
                            target = pathlib.Path(cwd or ".", m.group(1)).resolve()
                            if target != feature:
                                clean = clean and feature is None and start is not None
                                feature, since = target, ts
                            hit = m.groups()
                            if binds is not None:
                                binds.append((ts, target, m.group(2)))
    except OSError:
        pass
    return hit and hit + (None if clean else since,)


def phases(binds, feature, since):
    """(ts, step) of the bind lines of `feature` (from `since` on) that name a known step, in order."""
    return [(ts, step) for ts, target, step in binds
            if target == feature and (not since or ts >= since) and step in STEPS]


def _assign(rows, marks):
    """Set row["phase"]: the step of the last mark at or before the row's ts; the first mark's step before the
    first mark; the previous row's phase for a row without ts."""
    prev = marks[0][1]
    for row in rows:
        ts = row["ts"]
        if ts is not None:
            prev = marks[0][1]
            for mts, step in marks:
                if mts <= ts:
                    prev = step
        row["phase"] = prev


def _write(path, text):
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text)
    tmp.replace(path)


def record():
    hook = json.load(sys.stdin)
    tp, sid = hook.get("transcript_path"), hook.get("session_id")
    if not tp or not sid:
        return
    task_dir = os.environ.get("FLOWY_TASK_DIR")
    since, binds = None, []
    if not task_dir:
        b = bound(tp, hook.get("cwd"), binds)
        if not b:
            return
        task_dir = b[0]
        os.environ["FLOWY_STEP"] = b[1]
        since = b[2]
    task = pathlib.Path(hook.get("cwd") or ".", task_dir).resolve()
    marks = [] if os.environ.get("FLOWY_TASK_DIR") else phases(binds, task, since)
    sub = sorted(glob.glob(os.path.join(os.path.splitext(tp)[0], "subagents", "*.jsonl")))
    pricing = load_pricing()
    rows = []
    per_model = scan([tp] + sub, since, pricing, rows=rows)
    if marks:
        _assign(rows, marks)
    parent = os.environ.get("FLOWY_STEP", "unknown")
    marked = list(dict.fromkeys(r["phase"] for r in rows)) if marks else []
    if marks and len(marked) == 1 and parent in STEPS and marked[0] != parent:
        parent = marked[0]
    for r in rows:
        if not marks or len(marked) < 2:
            r["phase"] = parent
        if r["agent"] in AGENT_STEPS:
            r["phase"] = AGENT_STEPS[r["agent"]][0]
    steps = list(dict.fromkeys(r["phase"] for r in rows))
    if len(steps) > 1:  # the parent transcript's first step comes first: it alone carries startup / before_bind
        first = next((r["phase"] for r in rows if r["agent"] == "main"), steps[0])
        steps.remove(first)
        steps.insert(0, first)

    def mapped(step):
        """{"role", "subagent"} when every row of the step is from a mapped subagent, else {}."""
        mine = [r for r in rows if r["phase"] == step]
        if mine and all(r["agent"] in AGENT_STEPS for r in mine):
            return {"role": AGENT_STEPS[mine[0]["agent"]][1], "subagent": True}
        return {}
    sys.path.insert(0, str(BASE / "bin"))
    import flowy_cost_readers
    base = {
        "session_id": sid,
        "spawn": os.environ.get("FLOWY_SPAWN"),
        "event": hook.get("hook_event_name"),
        "updated": datetime.datetime.now().isoformat(timespec="seconds"),
        "subagent_transcripts": len(sub),
    }
    extra = {}
    st = flowy_cost_readers.startup_tokens(tp, since)
    if st is not None:
        extra["startup"] = st
    if since:
        before = scan([tp] + sub, None, pricing, until=since)
        requests = sum(t["messages"] for t in before.values())
        if requests:
            extra["before_bind"] = {"requests": requests, "usd": price(before, pricing)}
    out = task / "cost"
    out.mkdir(parents=True, exist_ok=True)
    files = {}  # name -> text, all written together under the session lock
    if len(steps) < 2:
        step = steps[0] if steps else parent
        snap = {**base, "step": step, "models": per_model, "usd": price(per_model, pricing), **extra, **mapped(step)}
        files[sid + ".json"] = json.dumps(snap, indent=1)
    else:
        last = {}  # the step of a model's final part: the last one written, whatever the order of the rows
        for step in steps:
            for r in rows:
                if r["phase"] == step:
                    last[r["model"]] = step
        cum, done = {}, {}  # per model: raw cost so far and what the earlier phases were charged
        for n, step in enumerate(steps):
            pm = {}
            for r in rows:
                if r["phase"] == step:
                    _add(pm, r["model"], r, pricing)
            total = 0.0
            for m, t in pm.items():  # rounded cumulatively, so the phases add up to the unsplit model price
                p = pricing.get(model_key(m, pricing))
                if p:
                    cum[m] = cum.get(m, 0.0) + _raw(t, p)
                    # the final part lands on the unsplit price, free of float drift in the running sum
                    upto = round((_raw(per_model[m], p) if last[m] == step else cum[m]) / 1e6, 4)
                    t["usd"] = round(upto - done.get(m, 0.0), 4)
                    done[m] = upto
                else:
                    t["usd"] = None
                total += t["usd"] or 0
            snap = {**base, "step": step, "models": pm, "usd": round(total, 4), **(extra if n == 0 else {}),
                    **mapped(step)}
            files[f"{sid}.{urllib.parse.quote(step, safe='')}.json"] = json.dumps(snap, indent=1)
    lines = []
    for r in rows:
        one = {}
        _add(one, r["model"], r, pricing)
        p = pricing.get(model_key(r["model"], pricing))
        lines.append(json.dumps({
            "ts": r["ts"], "phase": r["phase"], "model": r["model"], "input": r["input"], "output": r["output"],
            "cache_read": r["cache_read"], "cache_write": r["cache_write_5m"] + r["cache_write_1h"],
            "usd": round(_raw(one[r["model"]], p) / 1e6, 8) if p else None, "agent": r["agent"], "tools": r["tools"]}))
    files[sid + ".requests.jsonl"] = "".join(x + "\n" for x in lines)
    lock = os.open(out, os.O_RDONLY)  # the cost folder itself is the lock: no extra file to list
    try:
        try:
            import fcntl
            for _ in range(100):  # one recorder per session at a time; the other one writes the same data
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    time.sleep(0.1)
            else:
                return
        except ImportError:
            pass
        # stage everything, drop the stale snapshots, then publish: an interruption loses totals until the next
        # record, it never leaves the old total beside the phase files (readers would count both)
        for name, text in files.items():
            (out / f"{name}.{os.getpid()}.tmp").write_text(text)
        for old in [out / (sid + ".json"), *out.glob(glob.escape(sid) + ".*.json")]:
            if old.name not in files:
                old.unlink(missing_ok=True)
        for name in files:
            (out / f"{name}.{os.getpid()}.tmp").replace(out / name)
    finally:
        os.close(lock)
    render(task)


def short(m):
    return m.replace("claude-", "")


def fmt(n):
    return f"{n/1e6:.2f}M" if n >= 1e6 else f"{n/1e3:.0f}k" if n >= 1e3 else str(n)


# cost steps that belong to a findings stage family; plan and analyze run in the orchestrator, so their cost
# cannot be told apart from the rest of its session
STAGE_STEPS = {"review": ("review",), "pr-round": ("pr-fix",)}


def by_stage(d, rows):
    """Findings per stage from <feature>/findings.jsonl (ADR 0007), with the cost of the stage where its steps are separate."""
    f = d / "findings.jsonl"
    if not f.exists():
        f = d.parent.parent / "findings.jsonl"
    stages = {}
    for line in f.read_text().splitlines() if f.exists() else []:
        try:
            r = json.loads(line)
        except ValueError:
            continue
        s = stages.setdefault(r["stage"].rsplit("-", 1)[0] if r["stage"].rsplit("-", 1)[-1].lstrip("r").isdigit() else r["stage"],
                              {"n": 0, "crit": 0, "major": 0, "minor": 0, "rej": 0})
        s["n"] += 1
        if r.get("status") == "accepted":
            s[{"critical": "crit", "major": "major", "minor": "minor"}[r["severity"]]] += 1
        else:
            s["rej"] += 1
    if not stages:
        return []
    out = ["", "By stage (findings accepted; cost where the stage has its own sessions):", "",
           f"| Stage | Findings | Critical | Major | Minor | Rejected/dropped | {USD} | {USD} per accepted critical/major |",
           "|---|---|---|---|---|---|---|---|"]
    for fam, s in sorted(stages.items()):
        steps = STAGE_STEPS.get(fam)
        usd = sum(r["usd"] for (st, _), r in rows.items() if steps and st.startswith(steps)) if steps else None
        serious = s["crit"] + s["major"]
        per = "-" if usd is None else (f"{usd / serious:.2f}" if serious else "none accepted")
        out.append(f"| {fam} | {s['n']} | {s['crit']} | {s['major']} | {s['minor']} | {s['rej']} | "
                   f"{'-' if usd is None else format(usd, '.2f')} | {per} |")
    return out


def _load_ledger(d):
    spawned = {}
    for p in sorted(d.glob("**/.run/sessions.jsonl")):
        try:
            lines = p.read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict):
                spawned[e.get("spawn") or line] = e
    return spawned


def _tokens(r):
    return sum(r[f] for f in FIELDS)


def _hit(r):
    """Cache hit rate in percent (cache_read over all input-side tokens), None when there are none."""
    n = r["input"] + r["cache_write_5m"] + r["cache_write_1h"] + r["cache_read"]
    return r["cache_read"] / n * 100 if n else None


def _group(items, keyfn, keynames):
    """items: [(snapshot info, model, tokens, usd, reasoning)] -> rows grouped by keyfn, each with FIELDS, tokens,
    reasoning, usd (None when any member is unpriced), usd_priced (sum of the priced members), sessions and billing
    ('mixed' when the members differ)."""
    groups = {}
    for info, m, t, usd, reasoning in items:
        k = keyfn(info, m)
        g = groups.setdefault(k, dict(zip(keynames, k)) | dict.fromkeys(FIELDS, 0) |
                              {"reasoning": 0, "usd": 0.0, "unpriced": False, "_sessions": set(), "_billing": set()})
        for f in FIELDS:
            g[f] += t[f]
        g["reasoning"] += reasoning
        g["usd"] += usd or 0
        g["unpriced"] |= usd is None
        g["_sessions"].add(info["session_id"])
        g["_billing"].add(info["billing"])
    rows = []
    for g in groups.values():
        sessions, billing = g.pop("_sessions"), g.pop("_billing")
        g["tokens"] = _tokens(g)
        g["usd_priced"] = round(g["usd"], 4)
        g["usd"] = None if g.pop("unpriced") else g["usd_priced"]
        g["sessions"] = len(sessions)
        g["billing"] = billing.pop() if len(billing) == 1 else "mixed"
        rows.append(g)
    return sorted(rows, key=lambda r: -(r["usd"] or 0))


def _duration(s):
    n = s.get("duration_s")
    if isinstance(n, (int, float)) and not isinstance(n, bool) and n >= 0:
        return int(n) if n == int(n) else n
    a, b = s.get("first_ts"), s.get("last_ts")  # fallback for snapshots that carry the raw timestamps
    if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (a, b)) and b >= a:
        n = b - a
        return int(n) if n == int(n) else n
    return None


def summarize(d):
    """The data both outputs are made of: total, by_step, by_provider, by_role, by_model, sessions, coverage, before_bind, uncounted (+ internals)."""
    d = pathlib.Path(d).resolve()
    sys.path.insert(0, str(BASE / "bin"))
    import flowy_cost_readers
    spawned = _load_ledger(d)
    items, sessions, snaps = [], [], []
    left = {"sessions": 0, "requests": 0, "usd": 0}
    uncounted = []
    for s in flowy_cost_readers.load_snapshots(d):
        try:
            part = []
            for m, t in s["models"].items():
                usd = t.get("usd")
                usd is None or usd + 0
                reasoning = t.get("reasoning") or 0
                part.append((m, {f: (t.get(f) or 0) + 0 for f in FIELDS}, usd, reasoning + 0))
            # reasoning is per model entry; a reader may instead put one total on the snapshot: use it when no entry has any
            top = s.get("reasoning")
            if part and not any(p[3] for p in part) and isinstance(top, (int, float)) and not isinstance(top, bool) and top > 0:
                part[0] = (*part[0][:3], top)
        except (KeyError, TypeError, AttributeError):
            continue
        b = s.get("before_bind")
        if isinstance(b, dict) and all(isinstance(b.get(k), (int, float)) for k in ("requests", "usd")):
            left["sessions"] += 1
            left["requests"] += b["requests"]
            left["usd"] = round(left["usd"] + b["usd"], 4)
        uncounted += [u for u in s.get("uncounted") or [] if isinstance(u, dict) and isinstance(u.get("tokens"), (int, float))]
        e = spawned.get(s.get("spawn")) or {}
        step = s["step"] if isinstance(s.get("step"), str) and s["step"] else "unknown"
        info = {
            "session_id": s["session_id"], "step": step, "spawn": s.get("spawn"), "partial": bool(s.get("partial")),
            "provider": s.get("provider") or e.get("provider") or "claude",
            "role": s.get("role") or e.get("role") or e.get("step") or step,
            "billing": s.get("billing") or "API-equivalent", "subagent": s.get("subagent") is True,
        }
        snaps.append((info, part))
        for m, t, usd, reasoning in part:
            items.append((info, m, t, usd, reasoning))
        priced = all(usd is not None for _, _, usd, _ in part)
        sessions.append({
            "step": step, "role": info["role"], "provider": info["provider"],
            "model": ", ".join(m for m, *_ in part), "duration": _duration(s),
            "tokens": sum(_tokens(t) for _, t, _, _ in part),
            "startup": (s["startup"].get("tokens") if isinstance(s.get("startup"), dict)
                        and isinstance(s["startup"].get("tokens"), (int, float))
                        and not isinstance(s["startup"].get("tokens"), bool) else None),
            "usd": round(sum(usd or 0 for _, _, usd, _ in part), 4) if priced else None, "billing": info["billing"],
        })
    by_step = _group(items, lambda i, m: (i["step"], m), ("step", "model"))
    for r in by_step:
        x = _hit(r)
        r["cache_hit"] = None if x is None else round(x, 1)
    # a group with an unpriced member has usd None; the total counts every priced member
    total = round(sum(usd or 0 for _, _, _, usd, _ in items), 4)
    snap_by_spawn = {}
    for i, part in snaps:
        if i["spawn"]:
            snap_by_spawn.setdefault(i["spawn"], []).append((i, part))
    coverage = {}
    for k, e in spawned.items():
        prov = e.get("provider")
        if prov == "exec":
            continue
        c = coverage.setdefault(prov or "unknown", dict.fromkeys(("spawned", "counted", "priced", "unpriced", "partial"), 0))
        c["spawned"] += 1
        hit = snap_by_spawn.get(e.get("spawn"))
        if hit:  # one spawn can have several snapshot files (a split session): it counts once
            if any(_tokens(t) for _, part in hit for _, t, _, _ in part):  # counted = has a snapshot with tokens
                c["counted"] += 1
                c["partial"] += any(info["partial"] for info, _ in hit)
                c["unpriced" if any(usd is None for _, part in hit for _, _, usd, _ in part) else "priced"] += 1
    by_provider, by_role = (_group(items, lambda i, m: (i["provider"],), ("provider",)),
                            _group(items, lambda i, m: (i["role"],), ("role",)))
    n_prov, n_role = {}, {}
    for e in spawned.values():
        if e.get("provider") != "exec":
            for n, k in ((n_prov, e.get("provider") or "unknown"), (n_role, e.get("role") or e.get("step") or "unknown")):
                n[k] = n.get(k, 0) + 1
    for r in by_provider:
        r["spawned"] = n_prov.get(r["provider"], 0)
    own, via = {}, {}
    for i, part in snaps:
        if part:
            (via if i["subagent"] else own).setdefault(i["role"], set()).add(i["session_id"])
    for r in by_role:
        r["spawned"] = n_role.get(r["role"], 0)
        r["own"] = len(own.get(r["role"], ()))
        r["subagent_sessions"] = len(via.get(r["role"], set()) - own.get(r["role"], set()))
    needs = {}
    for e in spawned.values():
        nid = e.get("need")
        m = re.fullmatch(r"stop-(\d+)-a\d+", nid) if isinstance(nid, str) else None
        if m:
            r = needs.setdefault(nid, {"need": nid, "task": m.group(1), "sessions": 0, "usd": None})
            r["sessions"] += 1
            for i, part in snap_by_spawn.get(e.get("spawn"), []):
                if part and all(usd is not None for _, _, usd, _ in part):
                    r["usd"] = round((r["usd"] or 0) + sum(usd for _, _, usd, _ in part), 4)
    return {
        "by_need": [needs[k] for k in sorted(needs)],
        "total": total, "by_step": by_step,
        "by_provider": by_provider, "by_role": by_role,
        "by_model": _group(items, lambda i, m: (m,), ("model",)),
        "sessions": sessions, "coverage": coverage, "before_bind": left, "uncounted": uncounted,
        "_spawned": spawned, "_snaps": [i for i, _ in snaps],
        "_unpriced": {i["session_id"] for i, part in snaps if any(usd is None for _, _, usd, _ in part)},
    }


def public(summary):
    return {k: v for k, v in summary.items() if not k.startswith("_")}


def _dur(n):
    if n is None:
        return "n/a"
    n = int(n)
    return f"{n // 3600}h{n % 3600 // 60:02d}m" if n >= 3600 else f"{n // 60}m{n % 60:02d}s" if n >= 60 else f"{n}s"


def _usd(v):
    return "unpriced" if v is None else format(v, ".2f")


def _tok(r):
    return fmt(r["tokens"]) + (f" (of which reasoning {fmt(r['reasoning'])})" if r["reasoning"] else "")


def group_table(title, key, rows):
    out = ["", title, "", f"| {key.capitalize()} | Sessions | Tokens | {USD} | Billing |", "|---|---|---|---|---|"]
    for r in rows:
        n = f"{r['sessions']} / {r['spawned']}" if "spawned" in r else r["sessions"]  # counted / spawned
        if "own" in r:  # a role: own sessions / own spawns, + sessions that reach it only through subagents
            n = (f"{r['own']} / {r['spawned']}" + (f" + {r['subagent_sessions']} subagent" if r["subagent_sessions"] else "")
                 if r["spawned"] else r["sessions"])
        out.append(f"| {short(r[key])} | {n} | {_tok(r)} | {_usd(r['usd'])} | {r['billing']} |")
    return out


def render(d, sessions=False, sm=None):
    """Write cost.md from `sm` (default: a fresh summarize) and return its path."""
    d = pathlib.Path(d).resolve()
    sm = sm or summarize(d)
    # usd here is the priced part of a group, so a mixed group still counts in the orchestrator split, by-stage and ranking
    rows = {(r["step"], r["model"]): {**r, "unpriced": r["usd"] is None, "usd": r["usd_priced"]} for r in sm["by_step"]}
    untracked = [e for k, e in sm["_spawned"].items()
                 if k not in {i["spawn"] for i in sm["_snaps"] if i["spawn"]} and e.get("provider") != "exec"]
    total = sm["total"]
    fresh = sum(r["input"] + r["cache_write_5m"] + r["cache_write_1h"] for r in rows.values())
    cread = sum(r["cache_read"] for r in rows.values())
    hit = cread / (cread + fresh) * 100 if cread + fresh else 0
    nsess = len({i["session_id"] for i in sm["_snaps"]})
    orch = sum(r["usd"] for (st, _), r in rows.items() if st in ORCH_STEPS)
    budget = None
    try:
        budget = flowy_statefile.load(d).get("budget_usd")
    except (OSError, ValueError):
        pass
    notcounted = len(untracked) + len(sm["_unpriced"]) + len(sm["uncounted"])
    warn = f" · **{notcounted} session(s) not counted: the total is a lower bound**" if notcounted else ""
    split = f" (tasks {USD}{total - orch:.2f} + orchestrator {USD}{orch:.2f})" if orch else ""
    vs = f" · budget {USD}{budget:.0f}: {total / budget * 100:.0f}% used" if budget else ""
    lines = [
        "# Cost: " + (f"{d.parent.parent.name} / task {d.name}" if d.parent.name == "tasks" else d.name), "",  # feature name: workspace-name-ok
        "_Generated by ~/git/flowy/bin/flowy-cost.py from cost/*.json; do not edit._", "",
        f"**API-equivalent total: {USD}{total:.2f}**{split}{vs} · sessions: {nsess} · cache hit: {hit:.0f}%{warn}", "",
        f"| Step | Model | Sessions | Input | Cache write | Cache read | Cache hit | Output | {USD} | Billing |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for (step, m), r in sorted(rows.items(), key=lambda kv: -kv[1]["usd"]):
        out = fmt(r["output"]) + (f" (of which reasoning {fmt(r['reasoning'])})" if r["reasoning"] else "")
        x = _hit(r)
        lines.append(f"| {step} | {short(m)} | {r['sessions']} | {fmt(r['input'])} | "
                     f"{fmt(r['cache_write_5m'] + r['cache_write_1h'])} | {fmt(r['cache_read'])} | "
                     f"{'-' if x is None else format(x, '.0f') + '%'} | "
                     f"{out} | {'unpriced' if r['unpriced'] else format(r['usd'], '.2f')} | {r['billing']} |")
    if rows:
        top = max(rows.items(), key=lambda kv: kv[1]["usd"])[0]
        lines += ["", f"Most expensive: {top[0]} ({short(top[1])})."]
    left = sm["before_bind"]
    if left["sessions"]:
        lines += ["", f"Left out: {left['sessions']} session(s) with usage before the FLOWY-BIND line "
                      f"({left['requests']} requests, {USD}{left['usd']:.2f}); it may belong to other work."]
    if sm["uncounted"]:
        names = {}
        for u in sm["uncounted"]:
            names[u.get("name")] = names.get(u.get("name"), 0) + u["tokens"]
        lines += ["", "Not counted: review stages with a token total only ("
                  + ", ".join(f"{n} {fmt(t)}" for n, t in sorted(names.items(), key=lambda kv: -kv[1])) + ")."]
    lines += group_table("By provider:", "provider", sm["by_provider"])
    lines += group_table("By role:", "role", sm["by_role"])
    lines += group_table("By model:", "model", sm["by_model"])
    if sm.get("by_need"):
        lines += ["", "By need:", "", "| Need | Task | Sessions | " + USD + " |", "|---|---|---|---|"]
        lines += [f"| {r['need']} | {r['task']} | {r['sessions']} | {_usd(r['usd'])} |" for r in sm["by_need"]]
    if sm["coverage"]:
        lines += ["", "Coverage (spawned sessions with a cost snapshot):", "",
                  "| Provider | Spawned | Counted | Priced | Unpriced | Partial |", "|---|---|---|---|---|---|"]
        lines += [f"| {p} | {c['spawned']} | {c['counted']} | {c['priced']} | {c['unpriced']} | {c['partial']} |"
                  for p, c in sorted(sm["coverage"].items())]
    if sessions:
        lines += ["", "Sessions:", "",
                  f"| Step | Role | Provider | Model | Duration | Tokens | Startup | {USD} | Billing |", "|---|---|---|---|---|---|---|---|---|"]
        lines += [f"| {x['step']} | {x['role']} | {x['provider']} | {short(x['model'])} | {_dur(x['duration'])} | "
                  f"{fmt(x['tokens'])} | {'n/a' if x['startup'] is None else fmt(x['startup'])} | {_usd(x['usd'])} | {x['billing']} |" for x in sm["sessions"]]
    lines += by_stage(d, rows)
    if untracked:
        lines += ["", "Untracked (started, no cost snapshot; a Claude session gets one when it ends):", "",
                  "| Session | Step | Provider | Model |", "|---|---|---|---|"]
        lines += [f"| {e.get('name')} | {e.get('step')} | untracked ({e.get('provider')}) | {e.get('model') or '-'} |"
                  for e in untracked]
    lines.append("")
    (d / "cost.md").write_text("\n".join(lines))
    return d / "cost.md"


def _epoch(ts):
    try:
        return datetime.datetime.fromisoformat(str(ts).replace("Z", "+00:00")).timestamp()  # naive = local time
    except ValueError:
        return None


def _split_point(fdir):
    """Epoch seconds of the first event of the feature, else of the first task start in state.json; None if none."""
    import flowy_events
    times = [_epoch(e.get("ts")) for e in flowy_events.read_events(fdir) if e.get("ts")]
    times = [t for t in times if t is not None]
    if not times:
        try:
            tasks = (flowy_statefile.load(fdir) or {}).get("tasks") or {}
        except (OSError, ValueError, AttributeError):
            tasks = {}
        for t in tasks.values() if isinstance(tasks, dict) else []:
            run = t.get("run") if isinstance(t, dict) else None
            started = _epoch(run.get("started")) if isinstance(run, dict) and run.get("started") else None
            if started is not None:
                times.append(started)
    return min(times) if times else None


import contextlib


@contextlib.contextmanager
def _locked(out):
    """The cost folder lock record() takes; yields False when it stays busy."""
    fd = os.open(out, os.O_RDONLY)
    got = True
    try:
        try:
            import fcntl
            for _ in range(100):
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    time.sleep(0.1)
            else:
                got = False
        except ImportError:
            pass
        yield got
    finally:
        os.close(fd)


def _rollback(out, sid):
    """Undo an interrupted backfill commit: drop the new phase files, put the old total back."""
    bak = out / f"{sid}.json.bak"
    if bak.exists():
        for step in ("planning", "orchestrator"):
            (out / f"{sid}.{step}.json").unlink(missing_ok=True)
        bak.replace(out / f"{sid}.json")


def backfill(fdir, home=None):
    """Split each old feature-level orchestrator snapshot at the first task event into <sid>.planning.json and
    <sid>.orchestrator.json. Returns [(session_id, "split" or the reason it was left unchanged)]."""
    sys.path.insert(0, str(BASE / "bin"))
    import flowy_cost_readers as readers
    fdir = pathlib.Path(fdir)
    home = pathlib.Path(home) if home else pathlib.Path.home()
    pricing = load_pricing()
    out = fdir / "cost"
    results = []
    if not out.is_dir():
        return results
    for bak in sorted(out.glob("*.json.bak")):  # recovery of a commit that was interrupted
        with _locked(out) as got:
            if got:
                _rollback(out, bak.name[:-len(".json.bak")])
    for path in sorted(out.glob("*.json")):
        try:
            old = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(old, dict) or old.get("step") != "orchestrator":
            continue
        sid = old.get("session_id") or path.stem
        if any(s == sid for s, _ in results):
            continue
        try:
            outcome = _backfill_one(fdir, path, sid, home, pricing, readers)
        except Exception:  # one unreadable session must not stop the others
            outcome = "unreadable"
        results.append((sid, outcome))
    if any(o == "split" for _, o in results):
        render(fdir)
    return results


def _units(x):
    """Ten-thousandths of a dollar as an int (None for no amount)."""
    return None if x is None else int(round(x * 1e4))


def _backfill_one(fdir, path, sid, home, pricing, readers):
    out = fdir / "cost"
    with _locked(out) as got:
        if not got:
            return "busy"
        return _backfill_locked(fdir, path, sid, home, pricing, readers)


def _backfill_locked(fdir, path, sid, home, pricing, readers):
    out = fdir / "cost"
    try:  # read under the lock: a recorder may have replaced the snapshot since the listing
        old = json.loads(path.read_text())
    except (OSError, ValueError):
        return "changed"
    if not isinstance(old, dict) or old.get("step") != "orchestrator":
        return "changed"
    if any(out.glob(glob.escape(sid) + ".*.json")):
        return "phase files"
    found = sorted(home.glob(".claude/projects/*/" + glob.escape(sid) + ".jsonl")) if "/" not in sid else []
    if not found:
        return "no transcript"
    tp = found[0]
    try:
        tp.read_bytes()
    except OSError:
        return "no transcript"
    paths = [str(tp)] + [str(p) for p in sorted(tp.with_suffix("").glob("subagents/*.jsonl"))]
    epoch = _split_point(fdir)
    if epoch is None:
        return "no split point"
    cut = readers._stamp(epoch)
    skip = (old.get("before_bind") or {}).get("requests") or 0
    ok, since = readers.since_after(paths, skip if isinstance(skip, int) else 0)
    if not ok:
        return "sum differs"
    upd = _epoch(old.get("updated")) if old.get("updated") else None
    until = readers._stamp(upd + 2) if upd is not None else None
    first = scan(paths, since, pricing, until=cut)
    second = scan(paths, max(since or "", cut), pricing, until=until)
    if not first or not second:
        return "no split point"
    models = old.get("models")
    if not isinstance(models, dict):
        return "sum differs"
    tot_a = tot_b = 0
    for m in set(models) | set(first) | set(second):
        a, b, o = first.get(m, {}), second.get(m, {}), models.get(m, {})
        for k in (*FIELDS, "messages"):
            if a.get(k, 0) + b.get(k, 0) != o.get(k, 0):
                return "sum differs"
        p = pricing.get(model_key(m, pricing))
        ou = _units(o.get("usd"))
        if not p:
            if ou is not None:
                return "sum differs"
            for t in (a, b):
                t["usd"] = None
            continue
        if ou is None:
            return "sum differs"
        ca = _raw(a, p) if a else 0.0
        cb = _raw(b, p) if b else 0.0
        ua = int(round(ca / 100))  # cumulative rounding, as record() does: the parts add up to the whole
        ub = int(round((ca + cb) / 100)) - ua
        if abs(ua + ub - ou) > 1:
            return "sum differs"
        if a:
            a["usd"] = round(ua / 1e4, 4)
            tot_a += ua
        if b:
            b["usd"] = round(ub / 1e4, 4)
            tot_b += ub
    old_total = old.get("usd")
    if not isinstance(old_total, (int, float)) or isinstance(old_total, bool) or tot_a + tot_b != _units(old_total):
        return "sum differs"
    files = {}
    for step, pm, units in (("planning", first, tot_a), ("orchestrator", second, tot_b)):
        snap = dict(old)
        snap.update({"step": step, "models": pm, "usd": round(units / 1e4, 4)})
        if step != "planning":
            snap.pop("startup", None)
            snap.pop("before_bind", None)
        files[f"{sid}.{urllib.parse.quote(step, safe='')}.json"] = json.dumps(snap, indent=1)
    reqs = out / f"{sid}.requests.jsonl"
    if reqs.is_file():
        lines, prev = [], "planning"
        for line in reqs.read_text().splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                lines.append(line)
                continue
            if isinstance(row, dict):
                ts = row.get("ts")
                prev = ("planning" if readers._stamp(_epoch(ts)) < cut else "orchestrator") \
                    if ts and _epoch(ts) is not None else prev
                row["phase"] = prev
            lines.append(json.dumps(row))
        files[reqs.name] = "".join(x + "\n" for x in lines)
    # stage every output first (a full disk fails here, nothing published), then publish with the old total kept
    # as <sid>.json.bak so that an interrupted commit is rolled back instead of leaving both kinds of file
    tmps = {name: out / f"{name}.{os.getpid()}.tmp" for name in files}
    try:
        for name, text in files.items():
            tmps[name].write_text(text)
    except BaseException:
        for t in tmps.values():
            t.unlink(missing_ok=True)
        raise
    bak = out / f"{sid}.json.bak"
    try:
        path.replace(bak)
        for name, t in tmps.items():
            t.replace(out / name)
    except BaseException:
        for t in tmps.values():
            t.unlink(missing_ok=True)
        _rollback(out, sid)
        raise
    bak.unlink(missing_ok=True)
    return "split"


USAGE = ("usage: flowy-cost.py record | render <task-or-feature-dir> [--sessions] [--json] | "
         "backfill <feature-dir> | explain <feature-dir>")


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "record":
        try:
            record()
        except Exception as e:  # never break the session
            print(f"flowy-cost: {e}", file=sys.stderr)
        return
    args = sys.argv[2:]
    flags = {a for a in args if a.startswith("--")}
    dirs = [a for a in args if not a.startswith("--")]
    if cmd == "render" and len(dirs) == 1 and flags <= {"--sessions", "--json"}:
        sys.path.insert(0, str(BASE / "bin"))
        import flowy_cost_readers
        flowy_cost_readers.sync(pathlib.Path(dirs[0]).resolve())  # CLI only: the hook path never reads provider logs
        sm = summarize(dirs[0])
        path = render(dirs[0], "--sessions" in flags, sm)
        print(json.dumps(public(sm), indent=1) if "--json" in flags else path)
        return
    if cmd == "backfill" and len(dirs) == 1 and not flags:
        got = backfill(dirs[0])
        for sid, outcome in got:
            print(f"{sid}: split" if outcome == "split" else f"{sid}: skipped: {outcome}")
        if not got:
            print("nothing to backfill")
        return
    if cmd == "explain" and len(dirs) == 1 and not flags:
        sys.path.insert(0, str(BASE / "bin"))
        import flowy_cost_explain
        sys.exit(flowy_cost_explain.run(pathlib.Path(dirs[0]), sys.modules[__name__]))
    print(USAGE, file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    main()
