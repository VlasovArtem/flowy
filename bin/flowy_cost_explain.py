"""flowy-cost.py explain: what a feature's sessions cost and why (read-only).

Prints only ids, step / role / model / agent-type names and numbers: never message text, tool input,
command arguments, paths or tool results from a transcript.
"""
import glob
import json
import os
import bisect
import pathlib
import re
import sys

FIELDS = ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h")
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


PROGRAMS = ("flowy-state", "flowy-tick", "flowy-msg", "flowy-run", "flowy-task-step", "flowy-spawn", "flowy-analyze",
            "flowy-cost.py", "flowy-findings", "flowy-issues")
SUBS = ("gh", "tick", "ws")
WRAPPERS = ("env", "sudo", "command", "exec", "time", "nohup", "nice")
TOKEN = re.compile(r"\"[^\"]*\"|'[^']*'|[;&|\n]+|[^\s;&|\"']+")
WAKE_MIN_WRITE = 50_000


def _base(tok):
    return tok.strip("\"'").rsplit("/", 1)[-1]


def _program(cmd):
    """The listed flowy program a command line runs as executable or interpreter script, else None. First match wins."""
    segs, cur = [], []
    for t in TOKEN.findall(cmd):
        if t[0] in ";&|\n":
            segs.append(cur)
            cur = []
        else:
            cur.append(t)
    segs.append(cur)
    for seg in segs:
        i = 0
        while i < len(seg) and (re.match(r"[A-Za-z_]\w*=", seg[i]) or _base(seg[i]) in WRAPPERS or seg[i].startswith("-")):
            i += 1
        if i >= len(seg):
            continue
        if re.fullmatch(r"(ba|z|da)?sh|python[\d.]*", _base(seg[i])):
            i += 1
            while i < len(seg) and seg[i].startswith("-"):
                i += 1
            if i >= len(seg):
                continue
        name = _base(seg[i])
        if name in PROGRAMS:
            return name
        if name == "flowy" and i + 1 < len(seg) and seg[i + 1].strip("\"'") in SUBS:
            return "flowy " + seg[i + 1].strip("\"'")
    return None


def _kind(block):
    """Name of a tool call; a Bash call names the flowy program it runs (fixed list only), never its arguments."""
    name = block.get("name")
    if name != "Bash":
        return name
    inp = block.get("input")
    cmd = inp.get("command") if isinstance(inp, dict) else None
    prog = _program(cmd) if isinstance(cmd, str) else None
    return "Bash:" + prog if prog else "Bash"


def _requests(paths, cost):
    """The deduplicated requests of the transcripts, streamed, as scan(rows=) counts them but with the recorder's
    effective stamp in `ts` (an unstamped request takes the previous one's, else ""). Malformed records are skipped."""
    seen, last, rows, tools_by_key = set(), None, [], {}
    for i, p in enumerate(paths):
        agent = None
        try:
            fh = open(p, encoding="utf-8", errors="replace")
        except OSError:
            continue
        with fh:
            for line in fh:
                if '"usage"' not in line and '"tool_use"' not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                msg = rec.get("message") if isinstance(rec, dict) else None
                if not isinstance(msg, dict):
                    continue
                u, mid, model = msg.get("usage"), msg.get("id"), msg.get("model")
                rid = rec.get("requestId")
                if (mid is not None and not isinstance(mid, str)) or (rid is not None and not isinstance(rid, str)):
                    continue  # a malformed id: skipped before it is hashed
                key = (mid, rid)
                own = {}
                cost._gather(tools_by_key if mid else own, key if mid else 0, msg, _kind)
                if not isinstance(u, dict) or not u or not isinstance(model, str) or not model or model == "<synthetic>":
                    continue
                own_ts = rec.get("timestamp")
                ts = own_ts if isinstance(own_ts, str) else last
                last = ts
                if mid and key in seen:
                    continue
                seen.add(key)
                cc = u.get("cache_creation")
                cc = cc if isinstance(cc, dict) else {}
                w1h = _num(cc.get("ephemeral_1h_input_tokens"))
                w5m = cc.get("ephemeral_5m_input_tokens")
                w5m = _num(w5m) if w5m is not None else _num(u.get("cache_creation_input_tokens")) - w1h
                if agent is None:
                    agent = cost._agent(p, i == 0)
                rows.append({"ts": ts or "", "model": model, "input": _num(u.get("input_tokens")),
                             "output": _num(u.get("output_tokens")), "cache_read": _num(u.get("cache_read_input_tokens")),
                             "cache_write_5m": max(w5m, 0), "cache_write_1h": w1h, "agent": agent,
                             "_key": key if mid else None, "_own": own.get(0, ([],))[0]})
    for r in rows:
        key, own = r.pop("_key"), r.pop("_own")
        r["tools"] = list(tools_by_key[key][0]) if key in tools_by_key else own
    return rows


def _window(rows, snaps, folder, sid, cost, readers):
    """(rows the snapshots counted, ok); ok False when they could not be told apart."""
    n, want = _sums(snaps)
    if n == 0 and all(not m or all(isinstance(t, dict) and "messages" in t for t in m.values())
                      for m in (s["models"] for s in snaps)):
        return [], True  # the snapshot counted no request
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
    rows = sorted(rows, key=lambda r: r["ts"])
    allrows = rows
    if upper is not None:
        rows = [r for r in rows if r["ts"] <= upper]
    bind = next((s["before_bind"] for s in snaps if isinstance(s.get("before_bind"), dict)), None)
    if bind is not None:
        skip = bind.get("requests")
        skip = skip if isinstance(skip, int) else 0
        if skip and skip >= len(allrows):
            return [], False
        since = allrows[skip]["ts"] if skip else None
        return [r for r in rows if not since or r["ts"] >= since], True
    if n and len(rows) > n:
        for pick in (rows[-n:], rows[:n]):
            if _row_sums(pick) == want:
                return pick, True
        return rows, False
    return rows, True


def _rate(r, p, f):
    """The price of field f of request r: the long-context tier applies to the whole request over the threshold."""
    lc = p.get("long_context")
    if lc and sum(r[x] for x in FIELDS if x != "output") > lc["above"]:
        return lc[f]
    return p[f]


def _cost(rows, pricing, cost):
    """(usd of the priced models, {unpriced model: tokens})."""
    per, un = {}, {}
    for r in rows:
        p = pricing.get(cost.model_key(r["model"], pricing))
        if p:
            cost._add(per, r["model"], r, pricing)
        else:
            un[r["model"]] = un.get(r["model"], 0) + sum(r[f] for f in FIELDS)
    usd = 0.0
    for m, t in per.items():
        usd += cost._raw(t, pricing[cost.model_key(m, pricing)]) / 1e6
    return usd, {m: n for m, n in un.items() if n}


def _parts(rows, pricing, cost):
    """{part: (tokens, priced usd, priced tokens, {unpriced model: tokens})}: the $ of one field only."""
    out = {}
    for name, fields in PARTS:
        tokens, usd, ptok, un = 0, 0.0, 0, {}
        for r in rows:
            n = sum(r[f] for f in fields)
            tokens += n
            p = pricing.get(cost.model_key(r["model"], pricing))
            if p:
                usd += sum(r[f] * _rate(r, p, f) for f in fields) / 1e6
                ptok += n
            elif n:
                un[r["model"]] = un.get(r["model"], 0) + n
        out[name] = (tokens, usd, ptok, un)
    return out


def _unpriced(un, cost):
    return ", ".join(f"{cost.fmt(n)} unpriced ({m})" for m, n in sorted(un.items()))


REASONS = {"human": "user", "task-notification": "task", "peer": "agent"}


def _is_result(rec):
    content = (rec.get("message") or {}).get("content") if isinstance(rec.get("message"), dict) else None
    return isinstance(content, list) and any(isinstance(b, dict) and b.get("type") == "tool_result" for b in content)


def _triggers(path, cost):
    """([(ts, reason)] wake-ups in time order, [ts] compactions in time order) of the main transcript.
    Only stamps and kinds. A record without a stamp takes the previous one's."""
    trig, comp, last = [], [], ""
    try:
        fh = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return [], []
    with fh:
        for line in fh:
            if '"user"' not in line and '"attachment"' not in line and "compact_boundary" not in line:
                continue
            try:
                rec = json.loads(line)
            except ValueError:
                continue
            if not isinstance(rec, dict) or rec.get("isSidechain"):
                continue
            ts = rec.get("timestamp")
            ts = ts if isinstance(ts, str) else last
            last = ts
            if rec.get("type") == "system":
                if rec.get("subtype") == "compact_boundary":
                    comp.append(ts)
                continue
            origin = rec.get("origin")
            if rec.get("type") == "attachment":
                att = rec.get("attachment")
                if not isinstance(att, dict) or att.get("type") != "queued_command":
                    continue
                origin = att.get("origin")
            elif rec.get("type") != "user" or _is_result(rec):
                continue
            if isinstance(origin, dict) and origin.get("kind") is not None:
                kind = origin.get("kind")
                trig.append((ts, REASONS.get(kind, "other") if isinstance(kind, str) else "other"))
            elif rec.get("isMeta") or rec.get("isCompactSummary") or cost._prompt(rec) is None:
                continue
            else:
                trig.append((ts, None))
    trig.sort(key=lambda t: t[0])  # stable: equal stamps keep file order
    trig = [(t, r or ("user" if i else "start")) for i, (t, r) in enumerate(trig)]
    return trig, sorted(comp)


def _show(usd, un, cost, cents=None):
    """A $ figure, with its unpriced tokens beside it, or `unpriced` when nothing in it is priced."""
    money = _usd(usd) if cents is None else f"${cents / 100:,.2f}"
    if un and not usd:
        return "unpriced"
    return money + (" + " + _unpriced(un, cost) if un else "")


def _cents(values):
    """Whole cents of the values (largest remainder) adding up to the cents of their sum."""
    total = round(sum(values) * 100)
    base = [int(v * 100) for v in values]
    order = sorted(range(len(values)), key=lambda i: values[i] * 100 - base[i], reverse=True)
    for i in order[:max(total - sum(base), 0)]:
        base[i] += 1
    return base


def _ctx(r):
    return r["input"] + r["cache_read"] + r["cache_write_5m"] + r["cache_write_1h"]


def _clock(ts):
    return ts[:19].replace("T", " ") if ts else "-"


def _sections(tp, main, rows, pricing, cost):
    out = []
    trig, comp = _triggers(tp, cost)
    if main:
        stamps = [t for t, _ in trig]
        groups = {}
        for r in main:
            i = bisect.bisect_right(stamps, r["ts"]) - 1
            groups.setdefault(i, []).append(r)
        out.append("  wake-ups (main transcript):")
        per = {}
        for i in sorted(groups):
            g = groups[i]
            reason = trig[i][1] if i >= 0 else "start"
            usd, un = _cost(g, pricing, cost)
            big = max(g, key=_ctx)
            out.append(f"    {_clock(trig[i][0] if i >= 0 else g[0]['ts'])}  {reason:<6} requests {len(g)}  "
                       f"{_show(usd, un, cost)}  context first {cost.fmt(_ctx(g[0]))}, largest {cost.fmt(_ctx(big))}")
            n, u, w, pun = per.get(reason, (0, 0.0, 0, {}))
            for m, t in un.items():
                pun[m] = pun.get(m, 0) + t
            per[reason] = (n + len(g), u + usd, w + 1, pun)
        out.append("  wake-ups per reason:")
        for reason, (n, u, w, pun) in per.items():
            out.append(f"    {reason:<6} wake-ups {w}  requests {n}  {_show(u, pun, cost)}")
        kinds, text = {}, [0, 0.0, {}]
        for r in main:
            usd, un = _cost([r], pricing, cost)
            if not r["tools"]:
                text[0] += 1
                text[1] += usd
                for m, t in un.items():
                    text[2][m] = text[2].get(m, 0) + t
                continue
            n = len(r["tools"])
            for k in r["tools"]:
                e = kinds.setdefault(k, [0, 0.0, {}])
                e[1] += usd / n
                for m, t in un.items():
                    e[2][m] = e[2].get(m, 0) + t / n
            for k in set(r["tools"]):
                kinds[k][0] += 1
        entries = [(k, kinds[k]) for k in sorted(kinds)] + [("text-only replies", text)]
        cents = _cents([e[1] for _, e in entries])
        out.append("  tool calls by kind (a request with several splits its cost equally):")
        for (k, e), c in zip(entries, cents):
            un = {m: round(t) for m, t in e[2].items() if round(t)}
            out.append(f"    {k:<24} requests {e[0]}  {_show(e[1], un, cost, c)}")
    if rows:
        lo, hi = min(r["ts"] for r in rows), max(r["ts"] for r in rows)
        cs = [t for t in comp if lo <= t <= hi]
        if cs:
            out.append(f"  compactions {len(cs)}:")
            for t in cs:
                before = [r for r in main if r["ts"] <= t]
                after = [r for r in main if r["ts"] > t]
                b = cost.fmt(_ctx(before[-1])) if before else "-"
                a = cost.fmt(_ctx(after[0])) if after else "-"
                out.append(f"    {_clock(t)}  compaction context before {b}, after {a}")
    big = [r for r in sorted(rows, key=lambda r: r["ts"]) if r["cache_write_5m"] + r["cache_write_1h"] >= WAKE_MIN_WRITE]
    if big:
        out.append(f"  large cache rewrites (>= {WAKE_MIN_WRITE:,} tokens written):")
        for r in big:
            usd, un = _cost([r], pricing, cost)
            shown = "unpriced" if un else f"${usd:.4f}"
            out.append(f"    {_clock(r['ts'])}  {r['cache_write_5m'] + r['cache_write_1h']:,} tokens  {shown}")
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
    rows = _requests(paths, cost)
    rows, ok = _window(rows, snaps, folder, sid, cost, readers)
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
    main_usd, main_un = _cost(main, pricing, cost)
    parts = _parts(main, pricing, cost)
    out.append("  main transcript:")
    for name, (tokens, usd, ptok, un) in parts.items():
        if un and not ptok:
            shown = "unpriced"
        else:
            shown = _usd(usd) + (" + " + _unpriced(un, cost) if un else "")
        out.append(f"  {name:<12} {cost.fmt(tokens):>8}  {shown}")
    total, unpriced = main_usd, bool(main_un)
    out += _sections(tp, main, rows, pricing, cost)
    if subs:
        out.append("  subagents (separate from the main transcript):")
        for agent in sorted(subs):
            usd, un = _cost(subs[agent], pricing, cost)
            total += usd
            unpriced = unpriced or bool(un)
            shown = "unpriced" if un and not usd else _usd(usd) + (" + " + _unpriced(un, cost) if un else "")
            out.append(f"    {agent:<20} requests {len(subs[agent])}  {shown}")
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
        usd = sum(_num(s.get("usd")) for s in snaps)  # the totals are sums of snapshot usd
        for line in lines:
            print(line)
        sums["orchestrator" if owner == "orchestrator" else "tasks"] += usd
    print()
    print(f"orchestrator {_usd(sums['orchestrator'])}")
    print(f"tasks {_usd(sums['tasks'])}")
    print(f"total {_usd(sums['orchestrator'] + sums['tasks'])}")
    return 0
