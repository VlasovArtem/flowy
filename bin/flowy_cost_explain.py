"""flowy-cost.py explain: what a feature's sessions cost and why (read-only).

Prints only ids, step / role / model / agent-type names and numbers: never message text, tool input,
command arguments, paths or tool results from a transcript.
"""
import glob
import json
import os
import pathlib
import sys

PARTS = (("input", ("input",)), ("cache read", ("cache_read",)),
         ("cache write", ("cache_write_5m", "cache_write_1h")), ("output", ("output",)))


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else 0


def _usd(v):
    return f"${v:,.2f}"


def _snapshots(d):
    """[(cost folder, owner label, snapshot)] of cost/*.json and tasks/*/cost/*.json, unreadable ones skipped."""
    out = []
    found = [(d / "cost", "orchestrator", p) for p in sorted(d.glob("cost/*.json"))]
    for p in sorted(d.glob("tasks/*/cost/*.json")):
        found.append((p.parent, "task " + p.parts[-3], p))
    for folder, owner, p in found:
        try:
            s = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(s, dict) and isinstance(s.get("session_id"), str) and isinstance(s.get("models"), dict):
            out.append((folder, owner, s))
    return out


def _transcript(sid):
    """The largest <root>/projects/*/<sid>.jsonl of the Claude config roots, else None."""
    if not sid or "/" in sid or sid.startswith("."):
        return None
    roots = [pathlib.Path(p) for p in glob.glob(os.path.join(os.path.expanduser("~"), ".claude*"))]
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        roots.append(pathlib.Path(os.environ["CLAUDE_CONFIG_DIR"]))
    best, size = None, -1
    for root in roots:
        for p in sorted(root.glob("projects/*/" + glob.escape(sid) + ".jsonl")):
            try:
                n = p.stat().st_size
            except OSError:
                continue
            if n > size:
                best, size = p, n
    return best


def _sums(snaps):
    """(requests, {field: tokens}) over the models of the snapshots."""
    n, tot = 0, dict.fromkeys(("input", "output", "cache_read", "cache_write_5m", "cache_write_1h"), 0)
    for s in snaps:
        for t in s["models"].values():
            if isinstance(t, dict):
                n += int(_num(t.get("messages")))
                for f in tot:
                    tot[f] += _num(t.get(f))
    return n, tot


def _row_sums(rows):
    tot = dict.fromkeys(("input", "output", "cache_read", "cache_write_5m", "cache_write_1h"), 0)
    for r in rows:
        for f in tot:
            tot[f] += r[f]
    return tot


def _window(rows, snaps, folder, sid, paths, cost, readers):
    """(rows the snapshots counted, ok); ok False when they could not be told apart."""
    upper = None
    try:
        for line in (folder / f"{sid}.requests.jsonl").read_text().splitlines():
            try:
                ts = json.loads(line).get("ts")
            except (ValueError, AttributeError):
                continue
            if isinstance(ts, str) and (upper is None or ts > upper):
                upper = ts
    except OSError:
        pass
    if upper is None:
        stamps = [e for e in (cost._epoch(s.get("updated")) for s in snaps if s.get("updated")) if e is not None]
        if stamps:
            upper = readers._stamp(max(stamps) + 2)
    if upper is not None:
        rows = [r for r in rows if (r["ts"] or "") <= upper]
    rows = sorted(rows, key=lambda r: r["ts"] or "")
    bind = next((s["before_bind"] for s in snaps if isinstance(s.get("before_bind"), dict)), None)
    if bind is not None:
        skip = bind.get("requests")
        ok, since = readers.since_after(paths, skip if isinstance(skip, int) else 0)
        if not ok:
            return [], False
        return [r for r in rows if not since or (r["ts"] or "") >= since], True
    n, want = _sums(snaps)
    if n and len(rows) > n:
        for pick in (rows[-n:], rows[:n]):
            if _row_sums(pick) == want:
                return pick, True
        return rows, False
    return rows, True


def _cost(rows, pricing, cost):
    """(usd, unpriced) of the rows, priced per model."""
    per = {}
    for r in rows:
        cost._add(per, r["model"], r, pricing)
    usd, unpriced = 0.0, False
    for m, t in per.items():
        p = pricing.get(cost.model_key(m, pricing))
        if p:
            usd += cost._raw(t, p) / 1e6
        else:
            unpriced = True
    return usd, unpriced


def _parts(rows, pricing, cost):
    """{part: (tokens, usd or None)}: the $ of one field only, per model."""
    out = {}
    for name, fields in PARTS:
        tokens, usd, unpriced = 0, 0.0, False
        for r in rows:
            tokens += sum(r[f] for f in fields)
            p = pricing.get(cost.model_key(r["model"], pricing))
            if p:
                usd += sum(r[f] * p[f] for f in fields) / 1e6
            elif sum(r[f] for f in fields):
                unpriced = True
        out[name] = (tokens, None if unpriced else usd)
    return out


def _explain(folder, sid, snaps, cost, readers, pricing, ledger):
    """(lines, usd or None); usd None when the session was not explained."""
    snap_usd = sum(_num(s.get("usd")) for s in snaps)
    provider = next((s.get("provider") or (ledger.get(s.get("spawn")) or {}).get("provider") for s in snaps
                     if s.get("provider") or (ledger.get(s.get("spawn")) or {}).get("provider")), "claude")
    if provider != "claude":
        return [f"  not explained ({provider}): snapshot {_usd(snap_usd)}"], None
    tp = _transcript(sid)
    if tp is None:
        return [f"  transcript missing: snapshot {_usd(snap_usd)}"], None
    paths = [str(tp)] + [str(p) for p in sorted(tp.with_suffix("").glob("subagents/*.jsonl"))]
    rows = []
    cost.scan(paths, pricing=pricing, rows=rows)
    rows, ok = _window(rows, snaps, folder, sid, paths, cost, readers)
    main = [r for r in rows if r["agent"] == "main"]
    subs = {}
    for r in rows:
        if r["agent"] != "main":
            subs.setdefault(r["agent"], []).append(r)
    out = []
    ctx = [r["input"] + r["cache_read"] + r["cache_write_5m"] + r["cache_write_1h"] for r in main]
    if ctx:
        out.append(f"  requests {len(main)}, context avg {cost.fmt(sum(ctx) // len(ctx))}, max {cost.fmt(max(ctx))}")
    else:
        out.append("  requests 0")
    main_usd, main_unpriced = _cost(main, pricing, cost)
    parts = _parts(main, pricing, cost)
    for name, (tokens, usd) in parts.items():
        out.append(f"  {name:<12} {cost.fmt(tokens):>8}  {'unpriced' if usd is None else _usd(usd)}")
    total, unpriced = main_usd, main_unpriced
    if subs:
        out.append("  subagents (separate from the main transcript):")
        for agent in sorted(subs):
            usd, un = _cost(subs[agent], pricing, cost)
            total += usd
            unpriced = unpriced or un
            out.append(f"    {agent:<20} requests {len(subs[agent])}  {'unpriced' if un else _usd(usd)}")
    line = f"  = session {_usd(total)}"
    if unpriced:
        line += " (partial: a model has no price)"
    if not ok or abs(total - snap_usd) > 0.001:
        line += f"; differs from snapshot {_usd(snap_usd)}"
    out.append(line)
    return out, total


def run(d, cost):
    """Explain the cost of the sessions under the feature folder `d`; `cost` is the flowy-cost module."""
    d = pathlib.Path(d)
    if not d.is_dir():
        print("flowy-cost: explain: folder does not exist", file=sys.stderr)
        return 2
    sys.path.insert(0, str(cost.BASE / "bin"))
    import flowy_cost_readers as readers
    try:
        pricing = cost.load_pricing()
        groups = {}
        for folder, owner, s in _snapshots(d):
            groups.setdefault((str(folder), owner, s["session_id"]), (folder, []))[1].append(s)
        ledger = cost._load_ledger(d)
    except Exception as e:  # message text of an exception could carry a path
        print(f"flowy-cost: explain: {type(e).__name__}", file=sys.stderr)
        return 2
    if not groups:
        print("no sessions")
        return 0
    sums = {"orchestrator": 0.0, "tasks": 0.0}
    for (_, owner, sid), (folder, snaps) in sorted(groups.items()):
        steps = ", ".join(dict.fromkeys(s["step"] for s in snaps if isinstance(s.get("step"), str)))
        roles = ", ".join(dict.fromkeys(s["role"] for s in snaps if isinstance(s.get("role"), str)))
        print(f"{sid}  step {steps or '-'}" + (f"  role {roles}" if roles else "") + f"  {owner}")
        try:
            lines, usd = _explain(folder, sid, snaps, cost, readers, pricing, ledger)
        except Exception as e:  # never print an exception message: it may carry a transcript path
            lines, usd = [f"  not explained ({type(e).__name__})"], None
        if usd is None:
            usd = sum(_num(s.get("usd")) for s in snaps)
        for line in lines:
            print(line)
        sums["orchestrator" if owner == "orchestrator" else "tasks"] += usd
    print()
    print(f"orchestrator {_usd(sums['orchestrator'])}")
    print(f"tasks {_usd(sums['tasks'])}")
    print(f"total {_usd(sums['orchestrator'] + sums['tasks'])}")
    return 0
