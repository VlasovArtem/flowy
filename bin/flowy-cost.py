#!/usr/bin/env python3
"""Per-task AI cost tracking for the cs-* workflow.

record  - hook entry (Stop / SessionEnd). Reads hook JSON on stdin. Does nothing
          unless FLOWY_TASK_DIR is set. Writes an idempotent per-session snapshot to
          $FLOWY_TASK_DIR/cost/<session_id>.json, then re-renders cost.md.
render  - render cost.md for a task dir, or a feature dir (sums all tasks).
Never raises in hook mode: a cost failure must not break a session.
"""
import json, os, re, sys, glob, datetime, pathlib

BASE = pathlib.Path(__file__).resolve().parent.parent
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


def scan(paths, since=None):
    seen, per_model = set(), {}
    for p in paths:
        try:
            fh = open(p, encoding="utf-8")
        except OSError:
            continue
        with fh:
            for line in fh:
                if '"usage"' not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                msg = rec.get("message") or {}
                u, mid, model = msg.get("usage"), msg.get("id"), msg.get("model")
                if not u or not model or model == "<synthetic>":
                    continue
                if since and (rec.get("timestamp") or "") < since:
                    continue  # before the FLOWY-BIND line: not this feature's cost
                key = (mid, rec.get("requestId"))
                if mid and key in seen:
                    continue
                seen.add(key)
                cc = u.get("cache_creation") or {}
                w1h = cc.get("ephemeral_1h_input_tokens", 0) or 0
                w5m = cc.get("ephemeral_5m_input_tokens")
                if w5m is None:
                    w5m = (u.get("cache_creation_input_tokens", 0) or 0) - w1h
                t = per_model.setdefault(model, dict.fromkeys(FIELDS, 0) | {"messages": 0})
                t["input"] += u.get("input_tokens", 0) or 0
                t["output"] += u.get("output_tokens", 0) or 0
                t["cache_read"] += u.get("cache_read_input_tokens", 0) or 0
                t["cache_write_5m"] += max(w5m, 0)
                t["cache_write_1h"] += w1h
                t["messages"] += 1
    return per_model


def price(per_model, pricing):
    total = 0.0
    for m, t in per_model.items():
        p = pricing.get(model_key(m, pricing))
        t["usd"] = round(sum(t[f] * p[f] for f in FIELDS) / 1e6, 4) if p else None
        total += t["usd"] or 0
    return round(total, 4)


BIND = re.compile(r"^FLOWY-BIND=(\S+) step=([\w-]+)$", re.M)


def bound(tp):
    """Untagged sessions (the orchestrator) tag themselves by printing a line
    'FLOWY-BIND=<feature dir> step=<step>' from a command (absolute, or relative to cwd); the last one wins.
    Returns (dir, step, timestamp of that line): only usage from then on counts for the feature."""
    hit = None
    try:
        with open(tp, encoding="utf-8") as fh:
            for line in fh:
                if "FLOWY-BIND=" not in line or '"tool_result"' not in line:
                    continue
                try:
                    rec = json.loads(line)
                    content = (rec.get("message") or {}).get("content") or []
                except ValueError:
                    continue
                for block in content if isinstance(content, list) else []:
                    if not isinstance(block, dict) or block.get("type") != "tool_result":
                        continue
                    c = block.get("content")
                    texts = [c] if isinstance(c, str) else [x.get("text", "") for x in c or [] if isinstance(x, dict)]
                    for t in texts:
                        for m in BIND.finditer(t):
                            hit = m.groups() + (rec.get("timestamp") or None,)
    except OSError:
        pass
    return hit


def record():
    hook = json.load(sys.stdin)
    tp, sid = hook.get("transcript_path"), hook.get("session_id")
    if not tp or not sid:
        return
    task_dir = os.environ.get("FLOWY_TASK_DIR")
    since = None
    if not task_dir:
        b = bound(tp)
        if not b:
            return
        task_dir = b[0]
        os.environ["FLOWY_STEP"] = b[1]
        since = b[2]
    task = pathlib.Path(hook.get("cwd") or ".", task_dir).resolve()
    sub = glob.glob(os.path.join(os.path.splitext(tp)[0], "subagents", "*.jsonl"))
    pricing = load_pricing()
    per_model = scan([tp] + sub, since)
    snap = {
        "session_id": sid,
        "step": os.environ.get("FLOWY_STEP", "unknown"),
        "spawn": os.environ.get("FLOWY_SPAWN"),
        "event": hook.get("hook_event_name"),
        "updated": datetime.datetime.now().isoformat(timespec="seconds"),
        "subagent_transcripts": len(sub),
        "models": per_model,
        "usd": price(per_model, pricing),
    }
    out = task / "cost"
    out.mkdir(parents=True, exist_ok=True)
    tmp = out / (sid + ".json.tmp")
    tmp.write_text(json.dumps(snap, indent=1))
    tmp.replace(out / (sid + ".json"))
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


def summarize(d):
    raise NotImplementedError("summarize")


def render(d, sessions=False):
    d = pathlib.Path(d).resolve()
    sys.path.insert(0, str(BASE / "bin"))
    import flowy_cost_readers
    snaps = flowy_cost_readers.load_snapshots(d)
    rows = {}
    spawned = {}
    for p in sorted(d.glob("**/.run/sessions.jsonl")):
        for line in p.read_text().splitlines():
            try:
                e = json.loads(line)
            except ValueError:
                continue
            spawned[e.get("spawn") or line] = e
    have = {s.get("spawn") for s in snaps if s.get("spawn")}
    untracked = [e for k, e in spawned.items() if k not in have and e.get("provider") != "exec"]
    good = []
    for s in snaps:
        try:
            part = {m: ({f: t[f] + 0 for f in FIELDS}, t.get("usd")) for m, t in s["models"].items()}
            for _, usd in part.values():
                usd is None or usd + 0
        except (KeyError, TypeError, AttributeError):
            continue
        good.append(s)
        for m, (t, usd) in part.items():
            r = rows.setdefault((s["step"], m), dict.fromkeys(FIELDS, 0) | {"sessions": set(), "usd": 0.0, "unpriced": False})
            for f in FIELDS:
                r[f] += t[f]
            r["usd"] += usd or 0
            r["unpriced"] |= usd is None
            r["sessions"].add(s["session_id"])
    snaps = good
    total = sum(r["usd"] for r in rows.values())
    fresh = sum(r["input"] + r["cache_write_5m"] + r["cache_write_1h"] for r in rows.values())
    cread = sum(r["cache_read"] for r in rows.values())
    hit = cread / (cread + fresh) * 100 if cread + fresh else 0
    nsess = len({s["session_id"] for s in snaps})
    orch = sum(r["usd"] for (st, _), r in rows.items() if st == "orchestrator")
    budget = None
    try:
        budget = json.loads((d / "state.json").read_text()).get("budget_usd")
    except (OSError, ValueError):
        pass
    unpriced = {s["session_id"] for s in snaps for t in s["models"].values() if t.get("usd") is None}
    notcounted = len(untracked) + len(unpriced)
    warn = f" · **{notcounted} session(s) not counted: the total is a lower bound**" if notcounted else ""
    split = f" (tasks {USD}{total - orch:.2f} + orchestrator {USD}{orch:.2f})" if orch else ""
    vs = f" · budget {USD}{budget:.0f}: {total / budget * 100:.0f}% used" if budget else ""
    lines = [
        "# Cost: " + (f"{d.parent.parent.name} / task {d.name}" if d.parent.name == "tasks" else d.name), "",
        "_Generated by ~/git/flowy/bin/flowy-cost.py from cost/*.json; do not edit._", "",
        f"**API-equivalent total: {USD}{total:.2f}**{split}{vs} · sessions: {nsess} · cache hit: {hit:.0f}%{warn}", "",
        f"| Step | Model | Sessions | Input | Cache write | Cache read | Output | {USD} |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for (step, m), r in sorted(rows.items(), key=lambda kv: -kv[1]["usd"]):
        lines.append(f"| {step} | {short(m)} | {len(r['sessions'])} | {fmt(r['input'])} | "
                     f"{fmt(r['cache_write_5m'] + r['cache_write_1h'])} | {fmt(r['cache_read'])} | "
                     f"{fmt(r['output'])} | {'unpriced' if r['unpriced'] else format(r['usd'], '.2f')} |")
    if rows:
        top = max(rows.items(), key=lambda kv: kv[1]["usd"])[0]
        lines += ["", f"Most expensive: {top[0]} ({short(top[1])})."]
    lines += by_stage(d, rows)
    if untracked:
        lines += ["", "Untracked (started, no cost snapshot; a Claude session gets one when it ends):", "",
                  "| Session | Step | Provider | Model |", "|---|---|---|---|"]
        lines += [f"| {e.get('name')} | {e.get('step')} | untracked ({e.get('provider')}) | {e.get('model') or '-'} |"
                  for e in untracked]
    lines.append("")
    (d / "cost.md").write_text("\n".join(lines))
    return d / "cost.md"


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "record":
        try:
            record()
        except Exception as e:  # never break the session
            print(f"flowy-cost: {e}", file=sys.stderr)
        return
    if cmd == "render" and len(sys.argv) > 2:
        print(render(sys.argv[2]))
        return
    print("usage: flowy-cost.py record | render <task-or-feature-dir>", file=sys.stderr)
    sys.exit(2)


if __name__ == "__main__":
    main()
