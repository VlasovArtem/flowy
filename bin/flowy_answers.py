"""answers.jsonl of a feature: the append-only decision log (ADR 0074). One line per recorded plan decision."""
import datetime
import fcntl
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
    """Append one line under a file lock; a failure prints a warning and returns False."""
    path = pathlib.Path(fdir) / NAME
    try:
        data = (json.dumps(record, sort_keys=True) + "\n").encode("utf-8")
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            os.write(fd, data)
        finally:
            os.close(fd)
        return True
    except (OSError, ValueError, TypeError) as e:
        print(f"flowy: {NAME} not written: {e}", file=sys.stderr)
        return False


def read(fdir):
    """(records, number of malformed lines skipped)."""
    path = pathlib.Path(fdir) / NAME
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return [], 0
    except (OSError, ValueError):
        return [], 1
    out, bad = [], 0
    for line in text.splitlines():
        if not line.strip():
            continue
        try:
            x = json.loads(line)
        except ValueError:
            bad += 1
            continue
        if isinstance(x, dict):
            out.append(x)
        else:
            bad += 1
    return out, bad


def session_cost(fdir, sessions):
    """Sum of `models[*].usd` in cost/<sid>.json of the sessions; None when there is no snapshot or one is unreadable."""
    total, found = 0.0, False
    for sid in sessions or []:
        try:
            x = json.loads((pathlib.Path(fdir) / "cost" / f"{sid}.json").read_text(encoding="utf-8"))
            total += sum(float(m["usd"]) for m in x["models"].values())
            found = True
        except FileNotFoundError:
            continue
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return None
    return round(total, 6) if found else None
