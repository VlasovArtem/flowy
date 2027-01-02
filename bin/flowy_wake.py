"""Start a stopped coordinator for a coordinator feature that still has work (ADR 0057, ADR 0079).

`wake` only probes: the `flock` of the coordinator stays the one guard against a second coordinator. It writes only
`.run/coordinator-wake` (a memo for the 60 s limit), never state.json. Standard library plus the flowy_* helpers."""
import contextlib
import fcntl
import os
import pathlib
import re
import subprocess
import sys

BIN = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(BIN))  # python3 -I does not add it
import flowy_config  # noqa: E402
import flowy_engine  # noqa: E402
import flowy_inbox  # noqa: E402
import flowy_statefile  # noqa: E402
import flowy_step  # noqa: E402
import flowy_store  # noqa: E402

EVERY = 60
MARKER = ".run/coordinator-wake"


def enabled(env=os.environ):
    return env.get("FLOWY_WAKE") != "off"


def open_actions(state):
    """(task number, task, open action) of every open action of a running flow, as `flowy_step.recovery` sees them."""
    for n, task in sorted((state.get("tasks") or {}).items()):
        flow = task.get("flow") if isinstance(task, dict) else None
        if not (isinstance(flow, dict) and flow.get("attempt") == task.get("attempt", 0)
                and task.get("stage") != "closed" and flow.get("step") not in flowy_step.ENDED):
            continue
        for action in flow.get("open") or []:
            if isinstance(action, dict) and isinstance(action.get("id"), str):
                yield str(n), task, action


def busy(state, stuck=()):
    """Something is still going on: an action is open or a timer is set. `stuck` are timers that `step` refused:
    they stay in the state, but waiting for them would never end."""
    timers = [t for t in (state.get("coordinator") or {}).get("timers") or [] if t.get("id") not in stuck]
    if flowy_step.held(state):  # the open actions wait for the plan approval: the loop does not wait with them
        return any(t.get("kind") != "action-timeout" for t in timers)
    return bool(timers) or next(open_actions(state), None) is not None


def pending(fdir, state):
    """The coordinator has something to do: an inbox input, or work by the held rule of `busy`. Read-only."""
    try:
        names = os.listdir(pathlib.Path(fdir) / "inbox")
    except OSError:
        names = []
    if any(flowy_inbox.NAME_RE.fullmatch(name) for name in names):
        return True
    coord = state.get("coordinator")
    coord = coord if isinstance(coord, dict) else {}
    outbox = [c for c in coord.get("outbox") or [] if isinstance(c, dict)]
    if flowy_step.held(state):
        timers = [t for t in coord.get("timers") or [] if isinstance(t, dict)]
        return (any(t.get("kind") != "action-timeout" for t in timers)
                or any(c.get("type") not in flowy_step.HELD for c in outbox))
    return busy(state) or bool(coord.get("outbox"))


def lock_held(fdir):
    """True when a coordinator holds the lock of the feature."""
    fd = os.open(os.path.join(fdir, "coordinator.lock"), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)  # closing releases the lock again
    return False


def start(fdir):
    """Start `flowy-coordinator` for the feature, detached: never waited for, its output goes to coordinator.log."""
    fdir = pathlib.Path(fdir)
    env = dict(os.environ)
    if fdir.parent.name == "features":
        try:
            name = flowy_config.feature_workspace(fdir)[0]
        except flowy_config.ConfigError:
            name = None
        if name:
            env.setdefault("FLOWY_WS", name)
    with open(fdir / "coordinator.log", "ab") as log:
        subprocess.Popen([sys.executable, "-I", str(BIN / "flowy-coordinator"), str(fdir)],
                         stdin=subprocess.DEVNULL, stdout=log, stderr=log, env=env,
                         start_new_session=True, close_fds=True)


@contextlib.contextmanager
def _locked(fdir, name):
    """Hold an exclusive flock of `.run/<name>.lock` (blocking, short): the recheck and the reservation of a limit
    are one step across processes."""
    run = pathlib.Path(fdir) / ".run"
    run.mkdir(parents=True, exist_ok=True)
    fd = os.open(run / f"{name}.lock", os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def reserve(fdir, name, every):
    """True when nobody took `.run/<name>` in the last `every` seconds, and now this caller has it. Shared by every
    process (flock); the stamp is the system-wide monotonic clock, a stamp from a past boot counts as expired."""
    import time
    now = time.monotonic()
    path = pathlib.Path(fdir) / ".run" / name
    with _locked(fdir, name):
        try:
            last = float(path.read_text())
        except (OSError, ValueError):
            last = None
        if last is not None and 0 <= now - last < every:
            return False
        path.write_text(repr(now))
    return True


def wake(fdir, state=None, every=None, start=None, now=None):
    """True when a coordinator was started. With `every`, at most once per that many seconds (marker mtime), the
    recheck and the touch of the marker are one step across processes. An OSError of the start propagates."""
    import time
    if not enabled():
        return False
    fdir = pathlib.Path(fdir)
    if state is not None:  # given by the caller: a board dict was checked for foreign state already
        if getattr(state, "flowy_status", "local") in ("foreign", "corrupt", "unknown"):
            return False
    elif flowy_statefile.is_foreign(fdir):
        return False
    if state is None:
        try:
            state = flowy_store.load(fdir)
        except flowy_store.StoreError:
            return False
    if not isinstance(state, dict) or flowy_engine.feature_engine(state) != "coordinator":
        return False
    if every:
        marker = fdir / MARKER
        with _locked(fdir, "coordinator-wake"):
            now = time.time() if now is None else now
            try:
                if marker.stat().st_mtime > now - every:
                    return False
            except OSError:
                pass
            if not pending(fdir, state) or lock_held(fdir):
                return False
            marker.touch()  # before the start, so a failing start is limited too
            os.utime(marker, (now, now))
    elif not pending(fdir, state) or lock_held(fdir):
        return False
    (start or globals()["start"])(fdir)
    return True
