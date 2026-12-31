"""answers.jsonl of a feature: the append-only decision log (ADR 0074). One line per recorded plan decision."""
import datetime
import fcntl
import glob
import json
import os
import pathlib
import sys

NAME = "answers.jsonl"


def plan_record(answer, by, plan_sha, route, rules, cost_usd) -> dict:
    return {"kind": "plan-approval", "question": "approve 1_plan.md", "fingerprint": plan_sha, "answer": answer,
            "by": by, "confidence": None, "scope": "feature",
            "ts": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "held": None,
            "route": route, "rules": list(rules or []), "cost_usd": cost_usd}


def append(fdir, record) -> bool:
    """Append one line under a file lock; a failure prints a warning and returns False.

    A short write is cut back to the old size; an unterminated tail left by an earlier crash gets a newline first, so
    it cannot swallow this record."""
    path = pathlib.Path(fdir) / NAME
    try:
        data = (json.dumps(record, sort_keys=True) + "\n").encode("utf-8")
        fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            size = os.fstat(fd).st_size
            if size and os.pread(fd, 1, size - 1) != b"\n":
                data = b"\n" + data
            n = os.write(fd, data)
            if n != len(data):
                try:
                    os.ftruncate(fd, size)
                except OSError:
                    pass
                raise OSError(f"short write ({n} of {len(data)} bytes)")
        finally:
            os.close(fd)
        return True
    except (OSError, ValueError, TypeError) as e:
        print(f"flowy: {NAME} not written: {e}", file=sys.stderr)
        return False


def read(fdir):
    """(records, number of malformed lines skipped); each physical line is decoded on its own."""
    path = pathlib.Path(fdir) / NAME
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return [], 0
    except OSError:
        return [], 1
    out, bad = [], 0
    for line in raw.split(b"\n"):
        if not line.strip():
            continue
        try:
            x = json.loads(line.decode("utf-8"))
        except ValueError:  # includes UnicodeDecodeError
            bad += 1
            continue
        if isinstance(x, dict):
            out.append(x)
        else:
            bad += 1
    return out, bad


def session_cost(fdir, sessions):
    """Sum of `models[*].usd` over the cost snapshots (`cost/<sid>.json`, `cost/<sid>.<step>.json`) of the sessions.

    None when a session has no snapshot or one is unreadable (the total is unknown)."""
    total = 0.0
    root = pathlib.Path(fdir) / "cost"
    for sid in sessions or []:
        if not isinstance(sid, str) or not sid or "/" in sid or sid.startswith("."):
            return None
        found = False
        for p in [root / f"{sid}.json", *sorted(root.glob(glob.escape(sid) + ".*.json"))]:
            try:
                x = json.loads(p.read_text(encoding="utf-8"))
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                return None
            try:
                if x.get("session_id", sid) != sid:
                    continue
                total += sum(float(m["usd"]) for m in x["models"].values())
                found = True
            except (KeyError, TypeError, AttributeError, ValueError):
                return None
        if not found:
            return None
    return round(total, 6) if sessions else None
