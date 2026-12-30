"""Waiter records and pick-up records of `flowy-state wait` (ADR 0065).

A waiter record `<fdir>/.run/waiters/<pid>-<random>.json` counts as live only while its process holds an flock on it
(it is created locked: a temp file is locked, then renamed). A pick-up record `read-<id>.json` says which answer of a
need was printed to a waiter. Both are hints only: `state.json` stays the source of truth."""
import datetime
import fcntl
import json
import os
import pathlib
import re
import subprocess
import sys
import uuid

DIR = ".run/waiters"
_NOT_WAITERS = ("read-", "nudge-")


class Waiter:
    """The record of one running wait; `release()` removes it (a no-op when it was never written)."""

    def __init__(self, path=None, fd=None, record=None):
        self.path, self.fd, self.record = path, fd, record or {}

    def release(self):
        path, fd, self.path, self.fd = self.path, self.fd, None, None
        if path is not None:
            try:
                os.unlink(path)
            except OSError:
                pass
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass


def register(fdir, kind, need, session):
    record = {"kind": kind, "need": need, "session": session, "pid": os.getpid(),
              "since": datetime.datetime.now().isoformat(timespec="seconds")}
    fd = tmp = None
    if not pathlib.Path(fdir).is_dir():  # a feature folder that is gone is not recreated
        return Waiter(record=record)
    try:
        wdir = pathlib.Path(fdir) / DIR
        wdir.mkdir(parents=True, exist_ok=True)
        name = f"{os.getpid()}-{uuid.uuid4().hex[:12]}"
        tmp = wdir / f".{name}.tmp"
        fd = os.open(tmp, os.O_RDWR | os.O_CREAT | os.O_EXCL, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX)
        os.write(fd, json.dumps(record).encode())
        final = wdir / f"{name}.json"
        os.rename(tmp, final)
        return Waiter(final, fd, record)
    except OSError as e:
        print(f"flowy-state: waiter record not written: {e}", file=sys.stderr)
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if tmp is not None:
            try:
                os.unlink(tmp)
            except OSError:
                pass
        return Waiter(record=record)


def waiters(fdir):
    """The records whose process holds the lock; unlocked ones (a killed process) are dropped."""
    found = []
    try:
        files = sorted((pathlib.Path(fdir) / DIR).glob("*.json"))
    except OSError:
        return found
    for f in files:
        if f.name.startswith(_NOT_WAITERS) or f.name.startswith("."):
            continue
        try:
            fd = os.open(f, os.O_RDONLY)
        except OSError:
            continue
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
            except BlockingIOError:
                try:
                    data = json.loads(f.read_text())
                except (OSError, ValueError, RecursionError):
                    continue
                if isinstance(data, dict):
                    found.append(data)
                continue
            except OSError:
                continue
            try:
                os.unlink(f)
            except OSError:
                pass
        finally:
            os.close(fd)
    return found


def _gen(answered, gen):
    return (str(gen) if gen is not None else "", str(answered))


def mark_read(fdir, need_id, answered, gen=None):
    """Record that the answer (its time and generation) was printed. A record of a newer answer is never replaced
    by an older one (a delayed waiter), and the check and the rename happen under one lock."""
    if not pathlib.Path(fdir).is_dir():
        return
    lock = None
    try:
        wdir = pathlib.Path(fdir) / DIR
        wdir.mkdir(parents=True, exist_ok=True)
        lock = os.open(wdir / f".read-{need_id}.lock", os.O_RDWR | os.O_CREAT, 0o644)
        fcntl.flock(lock, fcntl.LOCK_EX)
        final = wdir / f"read-{need_id}.json"
        try:
            old = json.loads(final.read_text())
            if isinstance(old, dict) and old.get("answered") is not None \
                    and _gen(old["answered"], old.get("gen")) > _gen(answered, gen):
                return
        except (OSError, ValueError, RecursionError):
            pass
        tmp = wdir / f".read-{os.getpid()}-{uuid.uuid4().hex[:8]}.tmp"
        rec = {"need": need_id, "answered": answered}
        if gen is not None:
            rec["gen"] = gen
        tmp.write_text(json.dumps(rec))
        os.rename(tmp, final)
    except OSError as e:
        print(f"flowy-state: pick-up record not written: {e}", file=sys.stderr)
    finally:
        if lock is not None:
            os.close(lock)


def picked_up(fdir, need):
    try:
        data = json.loads((pathlib.Path(fdir) / DIR / f"read-{need.get('id')}.json").read_text())
    except (OSError, ValueError, RecursionError, AttributeError):
        return False
    return (isinstance(data, dict) and need.get("answered") is not None and data.get("answered") == need.get("answered")
            and data.get("gen") == need.get("answer_gen"))


def planning_need(need):
    nid = need.get("id")
    return (need.get("reply") == "board" and need.get("poll") is True and isinstance(nid, str)
            and not re.match(r"(tq-|dep-)", nid) and nid != "budget" and need.get("kind") != "visual-ok")


def covers(waiter, need, state, planners):
    """Whether the waiter is the one a planning answer is for (a waiter for the id, or a `--any` of its session)."""
    if waiter.get("kind") == "need":
        return waiter.get("need") == need.get("id")
    session = str(waiter["session"]).upper() if waiter.get("session") else None
    asker = str(need["to"]).split(":")[0].upper() if need.get("to") else None
    if asker is not None and asker in {s for s in planners.values() if s}:
        return False
    orch = state.get("orchestrator") if isinstance(state, dict) else None
    orch = str(orch["session"]).upper() if isinstance(orch, dict) and orch.get("session") else None
    return session is None or asker is None or orch is None or session in (asker, orch)


def ancestors():
    """The pids above this process, nearest first, up to (not including) pid 1."""
    me = os.getppid()
    try:
        out = subprocess.run(["ps", "-axo", "pid=,ppid="], capture_output=True, text=True, timeout=10).stdout
        parent = {}
        for line in out.splitlines():
            a = line.split()
            if len(a) == 2 and a[0].isdigit() and a[1].isdigit():
                parent[int(a[0])] = int(a[1])
        chain, pid = [], me
        while pid > 1 and pid not in chain:
            chain.append(pid)
            pid = parent.get(pid, 0)
        return chain or [me]
    except Exception:  # no ps, no permission: the parent alone
        return [me]


def alive(pid):
    """The process exists and is not a zombie (an ended parent that its supervisor has not reaped yet)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        pass
    try:
        stat = pathlib.Path(f"/proc/{pid}/stat").read_text()
        return stat.rsplit(")", 1)[1].split()[0] != "Z"
    except (OSError, IndexError):
        pass
    return True
