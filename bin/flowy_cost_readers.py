"""Shared pieces of the Codex and agy cost readers (ADR 0007): spawn ledger, matcher, snapshot I/O. No provider parsing."""
import json, os, pathlib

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
    """Spawn ids whose cwd equals the log's and whose start is within WINDOW seconds after `started`."""
    cwd, start = _real(log.get("cwd")), _num(log.get("start"))
    if cwd is None or start is None:
        return []
    out = []
    for sid, (_, e) in spawns.items():
        started = _num(e.get("started"))
        if not e.get("cwd") or started is None or _real(e["cwd"]) != cwd:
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

    logs_fn() -> [{"cwd","start","first_user_sha","path","size","mtime"}]; parse_fn(log) -> snapshot dict or None.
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


def codex_logs(root, started):
    """Rollouts under <root>/sessions/YYYY/MM/DD within 1 local day of `started`, as sync_provider log dicts."""
    return []


def parse_codex(path):
    """The snapshot fields of one rollout, or None when it has no usage."""
    return None


def _codex_sync(fr):
    return sync_provider(fr, "codex", lambda: [], lambda lg: parse_codex(lg["path"]))


READERS["codex"] = _codex_sync
