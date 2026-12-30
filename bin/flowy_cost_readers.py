"""Codex, agy and revmux cost readers (ADR 0007): spawn ledger, matcher, snapshot I/O and provider parsing."""
import datetime, hashlib, json, os, pathlib, re, urllib.parse

WINDOW = 120
REASONS = ("ambiguous match", "no matching log", "no cwd recorded", "write failed", "unreadable log: no usage found")
AMBIGUOUS, NO_LOG, NO_CWD, WRITE_FAILED, UNREADABLE = REASONS


def features_root(d):
    """FLOWY_FEATURES, else the nearest ancestor named `features`, else d: where all ledgers of the workspace live."""
    env = os.environ.get("FLOWY_FEATURES")
    if env:
        return pathlib.Path(env)
    p = pathlib.Path(d).resolve()
    for a in (p, *p.parents):
        if a.name == "features":
            return a
    return p


def ledger(root):
    """{spawn_id: (task_dir, entry)} from every **/.run/sessions.jsonl under root; unreadable lines are skipped."""
    out = {}
    for p in sorted(pathlib.Path(root).glob("**/.run/sessions.jsonl")):
        try:
            lines = p.read_text().splitlines()
        except OSError:
            continue
        for line in lines:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if isinstance(e, dict) and e.get("spawn"):
                out[e["spawn"]] = (p.parent.parent, e)
    return out


def _real(path):
    try:
        return os.path.realpath(path) if path else None
    except (OSError, ValueError, TypeError):
        return None


def _num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def candidates(log, spawns):
    """Spawn ids whose cwd equals the log's (or one of its `cwds`) and whose start is within WINDOW seconds after
    `started`."""
    cwds, start = {_real(c) for c in log.get("cwds") or [log.get("cwd")]} - {None}, _num(log.get("start"))
    if not cwds or start is None:
        return []
    out = []
    for sid, (_, e) in spawns.items():
        started = _num(e.get("started"))
        if not e.get("cwd") or started is None or _real(e["cwd"]) not in cwds:
            continue
        if 0 <= start - started <= WINDOW:
            out.append(sid)
    return out


def match(log, spawns):
    """(spawn_id, None) for a unique match, (None, 'ambiguous match') for several, (None, None) for none."""
    cand = candidates(log, spawns)
    sha = log.get("first_user_sha")
    if sha:
        hit = [s for s in cand if spawns[s][1].get("brief_sha256") == sha]
        if len(hit) == 1:
            return hit[0], None
    if len(cand) == 1:
        return cand[0], None
    return (None, AMBIGUOUS) if cand else (None, None)


def match_all(logs, spawns):
    """-> ({spawn_id: log}, {spawn_id: reason}) for every spawn; a spawn matched by several logs is ambiguous."""
    found, ambiguous = {}, set()
    for lg in logs:
        sid, reason = match(lg, spawns)
        if reason == AMBIGUOUS:
            ambiguous.update(candidates(lg, spawns))
        elif sid:
            found.setdefault(sid, []).append(lg)
    matches = {}
    for sid, lgs in found.items():
        if len(lgs) > 1:
            ambiguous.add(sid)
        elif sid not in ambiguous:
            matches[sid] = lgs[0]
    for sid in ambiguous:
        matches.pop(sid, None)
    reasons = {}
    for sid, (_, e) in spawns.items():
        if sid in matches:
            continue
        if not e.get("cwd"):
            reasons[sid] = NO_CWD
        else:
            reasons[sid] = AMBIGUOUS if sid in ambiguous else NO_LOG
    return matches, reasons


def write_snapshot(task_dir, spawn, snap):
    """Atomic write of <task_dir>/cost/<spawn>.json; None, or 'write failed' (never raises)."""
    cost = pathlib.Path(task_dir) / "cost"
    tmp = cost / f"{spawn}.json.{os.getpid()}.tmp"
    try:
        cost.mkdir(parents=True, exist_ok=True)
        tmp.write_text(json.dumps({**snap, "spawn": spawn, "session_id": spawn}, indent=1))
        tmp.replace(cost / f"{spawn}.json")
    except (OSError, TypeError, ValueError):
        try:
            tmp.unlink()
        except OSError:
            pass
        return WRITE_FAILED
    return None


def startup_tokens(path, since=None):
    """startup tokens of a session: first request's input plus cache writes (#657 AC-9)"""
    try:
        fh = open(path, encoding="utf-8", errors="replace")
    except OSError:
        return None
    try:
        with fh:
            for line in fh:
                if '"usage"' not in line:
                    continue
                try:
                    rec = json.loads(line)
                except ValueError:
                    continue
                msg = rec.get("message") if isinstance(rec, dict) else None
                u = msg.get("usage") if isinstance(msg, dict) else None
                if not isinstance(u, dict) or not u:
                    continue
                if msg.get("model") == "<synthetic>":
                    continue
                if since and (rec.get("timestamp") or "") < since:
                    continue
                cc = u.get("cache_creation") or {}
                w1h = cc.get("ephemeral_1h_input_tokens", 0) or 0
                w5m = cc.get("ephemeral_5m_input_tokens")
                if w5m is None:
                    w5m = max((u.get("cache_creation_input_tokens", 0) or 0) - w1h, 0)
                inp = u.get("input_tokens", 0) or 0
                return {"tokens": inp + w1h + w5m, "input": inp, "cache_write": w1h + w5m}
    except OSError:
        return None
    return None


def load_snapshots(d):
    """Every **/cost/*.json under d as a dict; unreadable or corrupt files are skipped."""
    out = []
    for p in sorted(pathlib.Path(d).glob("**/cost/*.json")):
        try:
            s = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(s, dict) and isinstance(s.get("step", ""), str) and isinstance(s.get("session_id"), str) \
                and isinstance(s.get("models"), dict):
            out.append(s)
    return out


READERS = {}


def sync(d):
    """Run every registered reader on the workspace's features root. Fail soft: never raises."""
    try:
        root = features_root(d)
        for fn in list(READERS.values()):
            try:
                fn(root)
            except Exception:
                pass
    except Exception:
        pass


def _read(path):
    try:
        return json.loads(pathlib.Path(path).read_text())
    except (OSError, ValueError):
        return None


def sync_provider(root, provider, logs_fn, parse_fn):
    """Match this provider's logs to ledger spawns and write snapshots. Fail soft; returns
    {"written": [spawn], "reasons": {spawn: reason}} for the spawns without a snapshot.

    logs_fn() -> [{"cwd" (or "cwds", several),"start","first_user_sha","path","size","mtime"}]; parse_fn(log) -> snapshot dict or None.
    A snapshot keeps `source` {path,size,mtime}: an unchanged source is not re-parsed, and a partial parse never
    replaces a final snapshot unless the source grew."""
    spawns = {k: v for k, v in ledger(root).items() if v[1].get("provider") == provider}
    try:
        logs = list(logs_fn())
    except Exception:
        logs = []
    matches, reasons = match_all(logs, spawns)
    written = []
    for sid, lg in matches.items():
        task_dir, e = spawns[sid]
        src = {"path": lg.get("path"), "size": lg.get("size"), "mtime": lg.get("mtime")}
        old = _read(task_dir / "cost" / f"{sid}.json")
        old = old if isinstance(old, dict) else None
        osrc = (old or {}).get("source") or {}
        if old and osrc.get("path") == src["path"] and (osrc.get("size"), osrc.get("mtime")) == (src["size"], src["mtime"]):
            continue
        try:
            snap = parse_fn(lg)
        except Exception:
            snap = None
        if not snap:
            reasons[sid] = UNREADABLE
            continue
        grown = _num(src["size"]) is not None and _num(osrc.get("size")) is not None and src["size"] > osrc["size"]
        if old and not old.get("partial") and snap.get("partial") and osrc.get("path") == src["path"] and not grown:
            continue
        snap = {**snap, "source": src}
        snap.setdefault("provider", e.get("provider") or "unknown")
        snap.setdefault("role", e.get("role") or e.get("step") or "unknown")
        snap.setdefault("step", e.get("step") or "unknown")
        snap.setdefault("billing", "API-equivalent")
        snap["partial"] = bool(snap.get("partial"))
        failed = write_snapshot(task_dir, sid, snap)
        if failed:
            reasons[sid] = failed
        else:
            written.append(sid)
            reasons.pop(sid, None)
    for sid in list(reasons):
        if (spawns[sid][0] / "cost" / f"{sid}.json").exists():
            reasons.pop(sid)
    return {"written": written, "reasons": reasons}


# Codex rollouts: <CODEX_HOME>/sessions/YYYY/MM/DD/rollout-*.jsonl, one {"timestamp","type","payload"} record per line.
HEAD_LINES = 200


def _jsonl(path):
    """The dict records of a JSONL log, streamed; unparsable lines are skipped."""
    with open(path, errors="replace") as f:
        for line in f:
            try:
                r = json.loads(line)
            except ValueError:
                continue
            if isinstance(r, dict):
                yield r


def _records(path):
    """The Codex records: those with a dict payload."""
    return (r for r in _jsonl(path) if isinstance(r.get("payload"), dict))


def _epoch(ts):
    try:
        t = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
    except (AttributeError, ValueError):
        return None
    return (t if t.tzinfo else t.replace(tzinfo=datetime.timezone.utc)).timestamp()


def _text(content):
    parts = content if isinstance(content, list) else []
    return "".join(p["text"] for p in parts if isinstance(p, dict) and isinstance(p.get("text"), str))


def _brief_sha(text):
    """flowy-spawn hashes the brief without trailing newlines."""
    return hashlib.sha256(text.rstrip("\n").encode(errors="replace")).hexdigest() if text else None


def _codex_head(path):
    """{"cwd","start","first_user_sha"} from the first records, or None without session_meta."""
    meta, prompt, fallback = None, None, None
    for n, r in enumerate(_records(path)):
        kind, p = r.get("type"), r["payload"]
        if kind == "session_meta" and meta is None:
            meta = p
        elif kind == "event_msg" and p.get("type") == "user_message":
            prompt = p.get("message")
        elif kind == "event_msg" and p.get("type") == "item_completed":
            item = p.get("item")
            if isinstance(item, dict) and item.get("type") == "UserMessage":
                prompt = _text(item.get("content"))
        elif kind == "response_item" and p.get("role") == "user" and fallback is None:
            text = _text(p.get("content"))
            if text and not text.startswith("<"):  # "<environment_context>" and the like are not the brief
                fallback = text
        if prompt or n >= HEAD_LINES:
            break
    if meta is None:
        return None
    prompt = prompt if isinstance(prompt, str) and prompt else fallback
    return {"cwd": meta.get("cwd"), "start": _epoch(meta.get("timestamp")), "first_user_sha": _brief_sha(prompt)}


def codex_logs(root, started, heads=None):
    """Rollouts under <root>/sessions/YYYY/MM/DD within 1 local day of `started`, as sync_provider log dicts.
    `heads` caches the head of each file across calls."""
    heads = {} if heads is None else heads
    try:
        day = datetime.date.fromtimestamp(started)
    except (OSError, OverflowError, ValueError, TypeError):
        return []
    out = []
    for delta in (-1, 0, 1):
        d = day + datetime.timedelta(days=delta)
        for p in sorted((pathlib.Path(root) / "sessions" / d.strftime("%Y/%m/%d")).glob("rollout-*.jsonl")):
            try:
                st = p.stat()
                if p not in heads:
                    heads[p] = _codex_head(p)
            except OSError:
                continue
            if heads[p]:
                out.append({**heads[p], "path": str(p), "size": st.st_size, "mtime": st.st_mtime})
    return out


def _usd(model, tokens):
    """Priced by exact model name from pricing.json; None (unpriced) when there is no entry."""
    try:
        data = json.loads((pathlib.Path(__file__).resolve().parent.parent / "pricing.json").read_text())
        p = data["models"][model]
        fields = ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h")
        return round(sum(tokens[f] * p[f] for f in fields) / 1e6, 4)
    except (OSError, ValueError, KeyError, TypeError):
        return None


CODEX_USAGE = ("input_tokens", "cached_input_tokens", "cache_write_input_tokens", "output_tokens",
               "reasoning_output_tokens")


def parse_codex(path):
    """The snapshot fields of one rollout, or None when it has no usage. The totals are cumulative, so each
    token_count adds its difference from the previous one to the model of the current turn_context; partial until
    a turn-complete event follows the last one."""
    info = model = plan = first = last = None
    done, records = False, 0
    seen, used = [0] * len(CODEX_USAGE), {}  # last cumulative counts, and {model: summed differences}
    try:
        for r in _records(path):
            kind, p = r.get("type"), r["payload"]
            ts = _epoch(r.get("timestamp"))
            if ts is not None:
                first, last, records = ts if first is None else first, ts, records + 1
            if kind == "turn_context":
                model = p.get("model") or model
            elif kind != "event_msg":
                continue
            elif p.get("type") == "token_count":
                limits, i = p.get("rate_limits"), p.get("info")
                if isinstance(limits, dict):
                    plan = limits.get("plan_type") or plan
                if isinstance(i, dict) and isinstance(i.get("total_token_usage"), dict):
                    info, done = i, False
                    now = [_num(i["total_token_usage"].get(k)) or 0 for k in CODEX_USAGE]
                    if now != seen:
                        name = model if isinstance(model, str) else "unknown"
                        used[name] = [u + n - old for u, n, old in zip(used.get(name) or [0] * len(now), now, seen)]
                        seen = now
            elif p.get("type") == "task_started":
                done = False
            elif p.get("type") in ("task_complete", "turn_complete"):
                done = True
    except OSError:
        return None
    if info is None:
        return None
    models = {}
    for name, (total, cached, write, output, reasoning) in (used or {"unknown": seen}).items():
        t = {"input": max(total - cached, 0), "output": output, "cache_read": cached,
             "cache_write_5m": write, "cache_write_1h": 0}
        t["usd"] = _usd(name, t)
        if info.get("last_usage_includes_reasoning") is True:  # already inside output: shown, never priced again
            t["reasoning"] = reasoning
        models[name] = t
    snap = {"models": models, "usd": round(sum(t["usd"] or 0 for t in models.values()), 4), "partial": not done,
            "billing": "subscription" if isinstance(plan, str) and plan != "api" else "API-equivalent"}
    if records > 1:
        snap["duration_s"] = round(last - first, 3)
    return snap


def _codex_sync(fr):
    """Logs of each Codex spawn: its account's CODEX_HOME first, the default one when that has no candidate."""
    default = os.environ.get("CODEX_HOME") or pathlib.Path.home() / ".codex"

    def logs():
        heads, found = {}, {}
        for sid, (task_dir, e) in ledger(fr).items():
            if e.get("provider") != "codex":
                continue
            own = codex_logs(e["log_root"], e.get("started"), heads) if e.get("log_root") else []
            if not any(candidates(lg, {sid: (task_dir, e)}) for lg in own):
                own = codex_logs(default, e.get("started"), heads)
            found.update((_real(lg["path"]), lg) for lg in own)
        return list(found.values())

    return sync_provider(fr, "codex", logs, lambda lg: parse_codex(lg["path"]))


READERS["codex"] = _codex_sync


# agy transcripts: <HOME>/.gemini/antigravity-cli/brain/<id>/.system_generated/logs/transcript_full.jsonl. No cwd in
# them: the folders of a conversation are the WorkspaceURIs of cache/conversation_metadata.json plus its `workspace`
# in history.jsonl, which is written live while the cache goes stale (best-effort match).
# The first record holds the brief: typed prompt (USER_INPUT) or a message from another agent (SYSTEM_MESSAGE).
AGY_BRIEF = (re.compile(r"<USER_REQUEST>\n(.*)\n</USER_REQUEST>", re.S),
             re.compile(r"content=(.*)\n</SYSTEM_MESSAGE>", re.S))
# Subagents run as conversations of their own, without a folder; their first message names the parent as sender.
AGY_SENDER = re.compile(r"\[Message\] timestamp=\S+ sender=(\S+) ")
AGY_USAGE = ("input_tokens", "cache_read_tokens", "output_tokens")


def _agy_head(path):
    """{"start","first_user_sha"} from the first record, or None without one."""
    r = next(_jsonl(path), None)
    if r is None:
        return None
    content = r.get("content")
    text = content if isinstance(content, str) else ""
    found = next((m for m in (p.search(text) for p in AGY_BRIEF) if m), None)
    return {"start": _epoch(r.get("created_at")), "first_user_sha": _brief_sha(found and found.group(1))}


def _uri_paths(uris):
    return [urllib.parse.unquote(urllib.parse.urlsplit(u).path) for u in uris if isinstance(u, str)
            and u.startswith("file://")]


def _agy_cwds(app):
    """{conversation id: folders} from the metadata cache and history.jsonl; either may be missing or broken."""
    out = {}
    meta = _read(app / "cache" / "conversation_metadata.json")
    conversations = meta.get("conversations") if isinstance(meta, dict) else None
    for cid, c in (conversations if isinstance(conversations, dict) else {}).items():
        try:
            out[cid] = set(_uri_paths(c["summary"]["WorkspaceURIs"]))
        except (KeyError, TypeError, ValueError):
            continue
    try:
        for r in _jsonl(app / "history.jsonl"):
            cid, cwd = r.get("conversationId"), r.get("workspace")
            if isinstance(cid, str) and cid and isinstance(cwd, str) and cwd:
                out.setdefault(cid, set()).add(cwd)
    except OSError:
        pass
    return out


def _agy_children(app, folders):
    """{parent conversation id: [(child id, transcript)]}, from the first line of every conversation without folders."""
    out = {}
    for path in sorted((app / "brain").glob("*/.system_generated/logs/transcript_full.jsonl")):
        cid = path.parts[-4]
        if folders.get(cid):
            continue
        try:
            with open(path, errors="replace") as f:
                r = json.loads(f.readline())
            sender = AGY_SENDER.search(r["content"]) if r["type"] == "SYSTEM_MESSAGE" else None
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if sender:
            out.setdefault(sender.group(1), []).append((cid, path))
    return out


def _agy_descendants(cid, children):
    """Transcripts of every subagent under cid, each once."""
    seen, queue, out = {cid}, [cid], []
    while queue:
        for kid, path in children.get(queue.pop(), []):
            if kid not in seen:
                seen.add(kid)
                queue.append(kid)
                out.append(path)
    return out


def agy_logs(root):
    """Transcripts under <root>/.gemini/antigravity-cli as sync_provider log dicts."""
    app = pathlib.Path(root) / ".gemini" / "antigravity-cli"
    out, folders = [], _agy_cwds(app)
    children = _agy_children(app, folders)
    for cid, cwds in folders.items():
        if not cwds:
            continue
        try:
            path = app / "brain" / cid / ".system_generated" / "logs" / "transcript_full.jsonl"
            st, head = path.stat(), _agy_head(path)
        except (OSError, ValueError):
            continue
        if not head:
            continue
        kids, size, mtime = [], st.st_size, st.st_mtime
        for kid in _agy_descendants(cid, children):
            kids.append(str(kid))
            try:
                kst = kid.stat()
            except OSError:
                continue
            size, mtime = size + kst.st_size, max(mtime, kst.st_mtime)
        # size and mtime cover the subagents, so a change in any of them is parsed again
        out.append({**head, "cwds": sorted(cwds), "path": str(path), "children": kids, "size": size, "mtime": mtime})
    return out


def _agy_usage(path, used):
    """Add one transcript's usage to `used` ({model: counts}); -> (answered, first, last, timed records)."""
    done, records, first, last = False, 0, None, None
    for r in _jsonl(path):
        ts = _epoch(r.get("created_at"))
        if ts is not None:
            first, last, records = ts if first is None else first, ts, records + 1
        if r.get("type") in ("USER_INPUT", "SYSTEM_MESSAGE"):
            done = False
        elif r.get("type") == "PLANNER_RESPONSE":
            done = r.get("status") == "DONE" and bool(r.get("content")) and not r.get("tool_calls")
            model, counts = r.get("model"), [_num(r.get(k)) for k in AGY_USAGE]
            if isinstance(model, str) and model and None not in counts:
                used[model] = [a + b for a, b in zip(used.get(model) or [0] * len(counts), counts)]
    return done, first, last, records


def parse_agy(path, children=()):
    """The snapshot fields of one conversation and its subagent transcripts, or None when they have no usage. Usage
    is per record, summed by model; partial unless every transcript can be read and its last turn ends with an answer
    (a planner response without tool calls)."""
    used = {}
    try:
        done, first, last, records = _agy_usage(path, used)
    except OSError:
        return None
    for child in children:
        try:
            done = _agy_usage(child, used)[0] and done
        except OSError:
            done = False
    if not used:
        return None
    models = {}
    for name, (inp, cached, output) in used.items():
        t = {"input": inp, "output": output, "cache_read": cached, "cache_write_5m": 0, "cache_write_1h": 0}
        t["usd"] = _usd(name, t)
        models[name] = t
    snap = {"models": models, "usd": round(sum(t["usd"] or 0 for t in models.values()), 4), "partial": not done,
            "billing": "API-equivalent"}
    if records > 1:
        snap["duration_s"] = round(last - first, 3)
    return snap


def _agy_sync(fr):
    """Logs of each agy spawn: its own HOME (log_root) first, the current one when that has no candidate."""
    def logs():
        roots, found = {}, {}
        def of(root):
            if root not in roots:
                roots[root] = agy_logs(root)
            return roots[root]
        for sid, (task_dir, e) in ledger(fr).items():
            if e.get("provider") != "agy":
                continue
            own = of(e["log_root"]) if e.get("log_root") else []
            if not any(candidates(lg, {sid: (task_dir, e)}) for lg in own):
                own = of(str(pathlib.Path.home()))
            found.update((_real(lg["path"]), lg) for lg in own)
        return list(found.values())

    return sync_provider(fr, "agy", logs, lambda lg: parse_agy(lg["path"], lg["children"]))


READERS["agy"] = _agy_sync


# revmux archives: <task>/.run/revmux/<task name>/<round>/manifest.json, plus agents/<name>.jsonl per Claude finder.
# Claude finders report exact usage in their `result` record. The other stages (synthesis, verify) and the Codex
# finder only have a token total in the manifest: those go to `uncounted`, never into dollars.
REVMUX_USAGE = {"input": "inputTokens", "output": "outputTokens", "cache_read": "cacheReadInputTokens",
                "cache_write_5m": "cacheCreationEphemeral5mInputTokens",
                "cache_write_1h": "cacheCreationEphemeral1hInputTokens"}


def _revmux_agent(path, models):
    """Add the usage of one finder log to `models`; False when it has none. The usage of a session is cumulative, so
    its last `result` record counts; a retried finder has one session per try."""
    last = {}
    try:
        for r in _jsonl(path):
            if r.get("type") == "result" and isinstance(r.get("modelUsage"), dict) and r["modelUsage"]:
                last[r.get("session_id")] = r["modelUsage"]
    except OSError:
        return False
    for usage in last.values():
        for name, u in usage.items():
            t = {f: _num(u.get(k)) or 0 for f, k in REVMUX_USAGE.items()}
            if not t["cache_write_5m"] and not t["cache_write_1h"]:  # older CLIs do not split the cache writes
                t["cache_write_5m"] = _num(u.get("cacheCreationInputTokens")) or 0
            usd = _usd(name, t)
            t["usd"] = _num(u.get("costUSD")) if usd is None else usd
            m = models.setdefault(name, dict.fromkeys(REVMUX_USAGE, 0) | {"usd": 0})
            for f in REVMUX_USAGE:
                m[f] += t[f]
            m["usd"] = None if m["usd"] is None or t["usd"] is None else round(m["usd"] + t["usd"], 4)
    return bool(last)


def parse_revmux(run):
    """The snapshot fields of one finished revmux round, or None without a manifest."""
    manifest = _read(run / "manifest.json")
    if not isinstance(manifest, dict):
        return None
    models, uncounted = {}, []
    for a in manifest.get("agents") or []:
        if not _revmux_agent(run / "agents" / f"{a.get('name')}.jsonl", models) and _num(a.get("tokens")):
            uncounted.append({"name": a.get("name"), "model": a.get("actual_model") or a.get("requested_model"),
                              "tokens": a["tokens"]})
    for st in manifest.get("stages") or []:
        if st.get("name") != "find" and _num(st.get("tokens")):  # `find` is the sum of the agents
            uncounted.append({"name": st["name"], "model": st.get("model"), "tokens": st["tokens"]})
    snap = {"provider": "revmux", "role": "code_reviewer", "step": "review", "billing": "API-equivalent", "partial": False,
            "models": models, "usd": round(sum(t["usd"] or 0 for t in models.values()), 4), "uncounted": uncounted}
    if _num(manifest.get("duration_ms")) is not None:
        snap["duration_s"] = round(manifest["duration_ms"] / 1000, 3)
    return snap


def _revmux_sync(fr):
    """One snapshot per finished round. No spawn matching: the archive is already inside the task folder."""
    written = []
    for path in sorted(pathlib.Path(fr).glob("**/.run/revmux/*/*/manifest.json")):
        run, task_dir = path.parent, path.parents[4]
        sid = f"revmux-{run.parent.name}-{run.name}"
        try:
            st = path.stat()
            src = {"path": str(path), "size": st.st_size, "mtime": st.st_mtime}
            old = _read(task_dir / "cost" / f"{sid}.json")
            if isinstance(old, dict) and old.get("source") == src:
                continue
            snap = parse_revmux(run)
        except Exception:  # one broken archive does not hide the others
            continue
        if snap and not write_snapshot(task_dir, sid, {**snap, "source": src}):
            written.append(sid)
    return {"written": written}


READERS["revmux"] = _revmux_sync


def _reprice(fr):
    """Fill in snapshots written before their model had a price. Finished sessions never run the hook again, and the
    board and flowy-stats read `usd` from the files."""
    for path in sorted(pathlib.Path(fr).glob("**/cost/*.json")):
        snap = _read(path)
        models = snap.get("models") if isinstance(snap, dict) else None
        if not isinstance(models, dict):
            continue
        changed = False
        for name, t in models.items():
            if isinstance(t, dict) and "usd" in t and t["usd"] is None:
                t["usd"] = _usd(name, t)
                changed |= t["usd"] is not None
        if not changed:
            continue
        snap["usd"] = round(sum(t.get("usd") or 0 for t in models.values() if isinstance(t, dict)), 4)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        try:
            tmp.write_text(json.dumps(snap, indent=1))
            tmp.replace(path)
        except OSError:
            tmp.unlink(missing_ok=True)


READERS["reprice"] = _reprice


def _recorder():
    """The snapshot recorder (bin/flowy-cost.py), whose scan and price define the recorded dollars."""
    import importlib.util
    spec = importlib.util.spec_from_file_location("flowy_cost_recorder", pathlib.Path(__file__).with_name("flowy-cost.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _stamp(epoch):
    """A transcript-style UTC stamp (millisecond precision) of epoch seconds, comparable as a string."""
    t = datetime.datetime.fromtimestamp(epoch, datetime.timezone.utc)
    return t.strftime("%Y-%m-%dT%H:%M:%S.") + f"{t.microsecond // 1000:03d}Z"


def since_after(paths, skip):
    """(ok, since): the stamp of the first request the recorder counts after it skipped `skip` deduplicated
    requests (by stamp order); `since` None for no skip; `ok` False when `skip` covers every request."""
    paths = [str(p) for p in ([paths] if isinstance(paths, (str, os.PathLike)) else paths)]
    stamps, seen = [], set()
    for path in paths:
        try:
            records = list(_jsonl(path))
        except OSError:
            continue
        for r in records:
            if not isinstance(r, dict):
                continue
            msg = r.get("message")
            u = msg.get("usage") if isinstance(msg, dict) else None
            if not u or not msg.get("model") or msg.get("model") == "<synthetic>":
                continue
            key = (msg.get("id"), r.get("requestId"))
            if msg.get("id") and key in seen:
                continue
            seen.add(key)
            ts = r.get("timestamp")
            stamps.append(ts if isinstance(ts, str) else "")  # a malformed stamp counts as a missing one
    stamps.sort()
    if not skip:
        return True, None
    if skip >= len(stamps):
        return False, None
    return True, stamps[skip]


def split_cost(paths, boundary, skip=0, until=None):
    """(usd before, usd after) `boundary` (epoch seconds, UTC) of the requests the recorder counts for a session
    snapshot: `paths` are the parent and subagent transcripts, `skip` the requests the snapshot left out before its
    bind line (its `before_bind.requests`), `until` an epoch upper bound (the snapshot's own time). Priced with the
    recorder's scan and price. None without a priced request."""
    rec = _recorder()
    pricing = rec.load_pricing()
    paths = [str(p) for p in ([paths] if isinstance(paths, (str, os.PathLike)) else paths)]
    ok, since = since_after(paths, skip)
    if not ok:
        return None
    cut = _stamp(boundary)
    end = _stamp(until) if until is not None else None
    first = rec.scan(paths, since, pricing, until=cut)
    second_since = max(since or "", cut)
    second = rec.scan(paths, second_since, pricing, until=end)
    before, after = rec.price(first, pricing), rec.price(second, pricing)
    return (before, after) if before + after > 0 else None
