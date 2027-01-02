"""The inbox of a coordinator feature (<F>/inbox/), docs/coordinator.md sections 1 and 2.

Producers write inputs with `write`; only the coordinator lists, reads and deletes them. A file is
`<ts>-<id>.json`, where <ts> is the producer's time_ns, zero-padded to 20 digits, so name order is arrival order.
Input files are data from other processes: size, symlinks and content are checked; a bad one is set aside in
rejected/ with a `.reason` file and never blocks the rest. Standard library only."""
import json, os, pathlib, re, stat, time

import flowy_events
import flowy_store

VERSION = "coord-1"
TYPES = ("result", "answer", "request", "pr-state", "state-change", "timer", "need-result")
NAME_RE = re.compile(r"([0-9]{20})-([A-Za-z0-9._-]{1,100})\.json")
REJECTED = "rejected"


class InboxError(Exception):
    pass


def name_for(ts_ns, input_id):
    return f"{ts_ns:020d}-{input_id}.json"


def id_of(name):
    """The input id of a file name, or None when the name is not an input name."""
    m = NAME_RE.fullmatch(name)
    return m.group(2) if m else None


def check(event, feature=None):
    """Raise InboxError unless `event` is a valid coord-1 envelope."""
    if not isinstance(event, dict):
        raise InboxError("not a JSON object")
    if event.get("v") != VERSION:
        raise InboxError(f"v is not {VERSION}")
    if not isinstance(event.get("id"), str) or not flowy_events.ID_RE.fullmatch(event["id"]):
        raise InboxError("id invalid")
    if event.get("type") not in TYPES:
        raise InboxError("type unknown")
    if not isinstance(event.get("feature"), str) or not event["feature"]:
        raise InboxError("feature missing")
    if feature is not None and event["feature"] != feature:
        raise InboxError("feature is not this feature")
    if not isinstance(event.get("ts"), str) or not event["ts"]:
        raise InboxError("ts missing")
    if "task" in event and not isinstance(event["task"], str):
        raise InboxError("task is not a string")
    if "attempt" in event and (type(event["attempt"]) is not int or event["attempt"] < 0):
        raise InboxError("attempt is not an integer >= 0")
    if not isinstance(event.get("data"), dict):
        raise InboxError("data is not an object")
    try:
        flowy_events.check_strings(event)
        flowy_events.check_depth(event, "event")
        flowy_events.check_size(event)
    except flowy_events.EventError as exc:
        raise InboxError(str(exc)) from None


def read(path, feature=None):
    """The checked event of an input file. Raises InboxError for a symlink, a non-file, an oversized, unreadable,
    non-JSON or invalid file, or an id that differs from the file name."""
    path = pathlib.Path(path)
    try:
        flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_NONBLOCK", 0)
        fd = os.open(path, flags)
    except OSError as exc:
        raise InboxError(f"cannot open (symlink or unreadable): {exc.strerror}") from None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise InboxError("not a regular file")
        with os.fdopen(fd, "rb") as f:
            fd = None
            raw = f.read(flowy_events.MAX_BYTES + 1)
    except OSError as exc:
        raise InboxError(f"cannot read: {exc.strerror or exc}") from None
    finally:
        if fd is not None:
            os.close(fd)
    if len(raw) > flowy_events.MAX_BYTES:
        raise InboxError(f"over {flowy_events.MAX_BYTES} bytes")
    try:
        event = json.loads(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise InboxError("not valid JSON") from None
    check(event, feature)
    if id_of(path.name) != event["id"]:
        raise InboxError("id differs from the file name")
    return event


def set_aside(inbox, path, reason):
    """Move an input to inbox/rejected/ with `<name>.reason`. Never raises: when the move is impossible the bad
    file is deleted as a last resort, so the loop never gets stuck on it. Returns the new path or None."""
    inbox, path = pathlib.Path(inbox), pathlib.Path(path)
    folder = inbox / REJECTED
    try:
        folder.mkdir(exist_ok=True)
        target = folder / path.name
        n = 0
        while target.exists() or target.is_symlink():
            n += 1
            target = folder / f"{path.name}.{n}"
        os.rename(path, target)
    except FileNotFoundError:
        return None
    except OSError:
        try:
            if path.is_dir() and not path.is_symlink():
                os.rmdir(path)
            else:
                path.unlink()
        except OSError:
            pass
        return None
    try:
        one_line = " ".join(str(reason).split())
        target.with_name(target.name + ".reason").write_text(one_line + "\n", encoding="utf-8")
    except OSError:
        pass
    return target


def list_inputs(inbox):
    """Paths of the well-named inputs, in arrival order (by file name). Ignores *.tmp and rejected/;
    anything else that is not an input name is set aside."""
    inbox = pathlib.Path(inbox)
    try:
        names = sorted(os.listdir(inbox))
    except FileNotFoundError:
        return []
    out = []
    for name in names:
        if name == REJECTED or name.endswith(".tmp"):
            continue
        if NAME_RE.fullmatch(name):
            out.append(inbox / name)
        else:
            set_aside(inbox, inbox / name, "not an input file name")
    return out


def take(inbox, feature=None):
    """The oldest readable input as (path, event), or None. Unreadable ones met on the way are set aside."""
    for path in list_inputs(inbox):
        try:
            return path, read(path, feature)
        except InboxError as exc:
            set_aside(inbox, path, exc)
    return None


def delete(path):
    """Delete a handled input and make the delete durable. A missing file is fine."""
    path = pathlib.Path(path)
    try:
        path.unlink()
    except FileNotFoundError:
        return
    flowy_store.FileOps().fsync_dir(path.parent)


def consume(inbox, handle, save, feature=None):
    """One turn of the loop for the oldest input: handle(event) -> new state, save(state), then delete the file.

    The input is deleted only after `save` returned, so a crash in between leaves it to be read again. Returns the
    event, or None when the inbox is empty."""
    got = take(inbox, feature)
    if got is None:
        return None
    path, event = got
    save(handle(event))
    delete(path)
    return event


def write(inbox, event, ts_ns=None, ops=None):
    """Hand over one input. It appears in `inbox` complete or not at all. Returns the path.

    Best effort, not exact: a file of the same id that is already in the inbox with the same payload is a no-op
    (its path is returned), with another payload it raises. The check is check-then-act, so two producers racing on
    one id can both write; the contract is that the consumer dedupes by id (`seen` of the state). A vanished or
    unreadable same-id file counts as not there."""
    inbox = pathlib.Path(inbox)
    check(event)
    if ts_ns is None:
        ts_ns = time.time_ns()
    if type(ts_ns) is not int or not 0 <= ts_ns < 10 ** 20:
        raise InboxError("ts_ns is not an integer in [0, 10**20)")
    try:
        data = (json.dumps(event, ensure_ascii=False, allow_nan=False, separators=(",", ":")) + "\n").encode()
    except (ValueError, RecursionError):
        raise InboxError("cannot be stored as JSON") from None
    inbox.mkdir(parents=True, exist_ok=True)
    for name in sorted(os.listdir(inbox)):
        if id_of(name) != event["id"]:
            continue
        try:
            existing = read(inbox / name)
        except InboxError:
            continue
        if existing != event:
            raise InboxError(f"id {event['id']} already used with another payload")
        return inbox / name
    path = inbox / name_for(ts_ns, event["id"])
    flowy_store.write_durable(path, data, ops)
    return path
