"""The one reader and writer of state.json and state.local.json (ADR 0076): only this module parses them.

`save` keeps the machine keys (repo, orchestrator, orchestrator_since, tasks.<n>.session/worktree, needs[].to) out of
state.json and writes them to state.local.json (with `dir` and `device`) first, then state.json.

`load` returns the stored dict and fills `repo` from the workspace of the feature folder (flowy_config.workspace_repo),
so an old `repo` value in state.json no longer counts in a registered workspace. Standard library only;
flowy_config is imported lazily (hooks must not pay for it).
"""
import copy
import fcntl
import glob
import json
import os
import pathlib
import secrets
import subprocess
import threading

STATE = "state.json"
LOCAL = "state.local.json"
_REPO_CACHE = {}


def state_path(fdir):
    return pathlib.Path(fdir) / STATE


def _mtime(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return 0


def workspace_repo_of(fdir):
    """The repo of the registered workspace that holds the feature folder, as a string; None when there is none."""
    import flowy_config
    try:
        name, ws_dir = flowy_config.feature_workspace(fdir)
        if name is None:
            return None
        def signature():
            return (os.path.realpath(ws_dir), _mtime(pathlib.Path(ws_dir) / "flowy.yaml"),
                    _mtime(pathlib.Path(ws_dir) / "flowy.local.yaml"))
        key = signature()
        if key in _REPO_CACHE:
            return _REPO_CACHE[key]
        found = flowy_config.workspace_repo(ws_dir)
        value = None if found is None else str(found)
        if signature() == key:
            _REPO_CACHE[key] = value
        return value
    except flowy_config.ConfigError:
        return None


def load(fdir, *, repo=True):
    """The parsed state.json of the feature folder; errors are the reader's own (FileNotFoundError, OSError,
    UnicodeDecodeError, ValueError). A value that is not a dict is returned unchanged."""
    shared = json.loads(state_path(fdir).read_text(encoding="utf-8"))
    if not isinstance(shared, dict):
        return shared
    kind, local = _read_local(fdir)
    st = _status(fdir, shared, kind, local)
    _LOADED[os.path.realpath(fdir)] = st
    if st == "local":
        data = merge(shared, local)
    elif st == "legacy":
        data = shared
    else:
        data = strip(shared)
        if st == "corrupt":
            _warn_corrupt(fdir)
        elif st == "unknown":
            _warn_unknown(fdir)
    data = _State(data)
    data.flowy_status = st  # the ownership this dict was read with; save refuses it when that changed
    if isinstance(repo, str):
        data["repo"] = repo
    elif repo:
        ws = workspace_repo_of(fdir)
        if ws is not None:
            data["repo"] = ws
    return data


MACHINE_TOP = ("repo", "orchestrator", "orchestrator_since")
MACHINE_TASK = ("session", "worktree")
MACHINE_NEED = ("to",)
_DEVICE = {}
_DEVICE_LOCK = threading.Lock()
_LEGACY = {}
_WARNED = set()
_PROBE_FAILED = 255  # a git probe that could not run: neither tracked nor untracked
# _old_file_here: an old file of this device, confirmed not one, or a Git probe that could not tell (status "unknown":
# read as foreign, but every write is refused so the machine keys still in state.json are not stripped)
_YES, _NO, _UNKNOWN = "yes", "no", "unknown"
_GIT_VARS = {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_PREFIX",
             "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE",
             "GIT_CEILING_DIRECTORIES", "GIT_DISCOVERY_ACROSS_FILESYSTEM"}
_LOADED = {}  # realpath -> status at the last load (a stripped load must not be saved as local)


class StateFileError(Exception):
    pass


class _State(dict):
    """A loaded state: a dict that remembers the status (local, legacy, foreign, corrupt, unknown) it was read with."""
    flowy_status = None


def local_path(fdir):
    return pathlib.Path(fdir) / LOCAL


def _set(v):
    return v is not None and v != ""


def _device_path(home=None):
    base = pathlib.Path(home) if home is not None else pathlib.Path.home()
    return base / ".config" / "flowy" / "device-id"


def _read_device(path):
    """("missing" | "empty" | "error" | "ok", id or None): an unreadable file is an error, not a missing one."""
    try:
        text = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return "missing", None
    except (OSError, ValueError):
        return "error", None
    return ("ok", text) if text else ("empty", None)


def device_id(*, create=False, home=None):
    """The random id of this device (~/.config/flowy/device-id); created on first use when `create`.

    An unreadable file reads as no id and, with `create`, raises StateFileError; it is never replaced. A missing or
    empty file is created under the lock file `device-id.lock`, rechecked once the lock is held, so two processes
    agree on one id."""
    path = _device_path(home)
    key = str(path)
    with _DEVICE_LOCK:
        if key in _DEVICE:
            return _DEVICE[key]
    kind, value = _read_device(path)
    if kind == "error" and create:
        raise StateFileError(f"{path} cannot be read: fix its permissions; nothing was written")
    if kind in ("missing", "empty") and create:
        path.parent.mkdir(parents=True, exist_ok=True)
        lock = os.open(path.with_name("device-id.lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(lock, fcntl.LOCK_EX)
            kind, value = _read_device(path)
            if kind == "error":
                raise StateFileError(f"{path} cannot be read: fix its permissions; nothing was written")
            if kind in ("missing", "empty"):
                tmp = path.with_name(f"device-id.{os.getpid()}.{threading.get_ident()}.tmp")
                try:
                    tmp.unlink()
                except OSError:
                    pass
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(secrets.token_hex(16) + "\n")
                try:
                    if kind == "missing":
                        try:
                            os.link(tmp, path)
                        except FileExistsError:
                            pass
                    else:
                        os.replace(tmp, path)
                finally:
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
                kind, value = _read_device(path)
        finally:
            os.close(lock)
    if kind == "ok":
        with _DEVICE_LOCK:
            _DEVICE[key] = value
        return value
    return None


def strip(shared):
    """A deep copy of `shared` without the machine keys."""
    out = copy.deepcopy(shared)
    if not isinstance(out, dict):
        return out
    for k in MACHINE_TOP:
        out.pop(k, None)
    tasks = out.get("tasks")
    if isinstance(tasks, dict):
        for t in tasks.values():
            if isinstance(t, dict):
                for k in MACHINE_TASK:
                    t.pop(k, None)
    needs = out.get("needs")
    if isinstance(needs, list):
        for n in needs:
            if isinstance(n, dict):
                for k in MACHINE_NEED:
                    n.pop(k, None)
    return out


def merge(shared, local):
    """`shared` without machine keys plus those of `local` (only for tasks and needs that `shared` has)."""
    out = strip(shared)
    if not isinstance(out, dict) or not isinstance(local, dict):
        return out
    for k in MACHINE_TOP:
        if _set(local.get(k)):
            out[k] = copy.deepcopy(local[k])
    ltasks = local.get("tasks")
    tasks = out.get("tasks")
    if isinstance(ltasks, dict) and isinstance(tasks, dict):
        for n, t in tasks.items():
            lt = ltasks.get(n)
            if isinstance(t, dict) and isinstance(lt, dict):
                for k in MACHINE_TASK:
                    if _set(lt.get(k)):
                        t[k] = copy.deepcopy(lt[k])
    lneeds = local.get("needs")
    needs = out.get("needs")
    if isinstance(lneeds, dict) and isinstance(needs, list):
        for n in needs:
            ln = lneeds.get(n.get("id")) if isinstance(n, dict) else None
            if isinstance(ln, dict):
                for k in MACHINE_NEED:
                    if _set(ln.get(k)):
                        n[k] = copy.deepcopy(ln[k])
    return out


def split(data, *, fdir, device, adopted=None, keep_repo=True):
    """(the shared part, the local part) of `data`."""
    local = {"dir": os.path.realpath(fdir), "device": device}
    if adopted:
        local["adopted"] = adopted
    for k in MACHINE_TOP:
        if (k != "repo" or keep_repo) and _set(data.get(k)):
            local[k] = copy.deepcopy(data[k])
    tasks = {}
    stored = data.get("tasks")
    for n, t in (stored.items() if isinstance(stored, dict) else ()):
        if isinstance(t, dict):
            e = {k: t[k] for k in MACHINE_TASK if _set(t.get(k))}
            if e:
                tasks[n] = e
    if tasks:
        local["tasks"] = tasks
    needs = {}
    stored = data.get("needs")
    for n in (stored if isinstance(stored, list) else ()):
        if isinstance(n, dict) and n.get("id") is not None:
            e = {k: n[k] for k in MACHINE_NEED if _set(n.get(k))}
            if e:
                needs[n["id"]] = e
    if needs:
        local["needs"] = needs
    return strip(data), local


def _read_local(fdir):
    try:
        data = json.loads(local_path(fdir).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return "missing", None
    except (OSError, ValueError):
        return "corrupt", None
    if not isinstance(data, dict) or not isinstance(data.get("dir"), str) or not isinstance(data.get("device"), str):
        return "corrupt", None
    return "ok", data


def _status(fdir, shared, kind, local):
    if kind == "corrupt":
        return "corrupt"
    if kind == "ok":
        if local["dir"] == os.path.realpath(fdir) and local["device"] == device_id():
            return "local"
        return "foreign"
    found = _old_file_here(fdir, shared)
    return {_YES: "legacy", _UNKNOWN: "unknown"}.get(found, "foreign")


def status(fdir):
    """local | legacy | foreign | corrupt | unknown: whose feature the folder is on this device. `unknown` is an old
    state.json whose Git probe could not run: it reads as foreign and refuses every write until the probe works."""
    try:
        shared = json.loads(state_path(fdir).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        shared = {}
    kind, local = _read_local(fdir)
    return _status(fdir, shared if isinstance(shared, dict) else {}, kind, local)


def is_foreign(fdir):
    return status(fdir) in ("foreign", "corrupt", "unknown")


def _has_machine_key(shared):
    if any(_set(shared.get(k)) for k in MACHINE_TOP):
        return True
    tasks = shared.get("tasks")
    if isinstance(tasks, dict):
        for t in tasks.values():
            if isinstance(t, dict) and any(_set(t.get(k)) for k in MACHINE_TASK):
                return True
    needs = shared.get("needs")
    if isinstance(needs, list):
        for n in needs:
            if isinstance(n, dict) and any(_set(n.get(k)) for k in MACHINE_NEED):
                return True
    return False


def _session_files(fdir):
    base = pathlib.Path(fdir)
    runs = [base / ".run"]
    tasks = base / "tasks"
    if not os.path.islink(tasks) and os.path.isdir(tasks):
        try:
            names = sorted(os.listdir(tasks))
        except OSError:
            names = []
        runs += [tasks / n / ".run" for n in names if not os.path.islink(tasks / n) and os.path.isdir(tasks / n)]
    out = []
    for run in runs:
        f = run / "sessions.jsonl"
        if not os.path.islink(run) and not os.path.islink(f) and os.path.isfile(f):
            out.append(f)
    return out


def _git_entry(path):
    """The nearest `.git` (dir or file) at or above `path`, or None: positive evidence of a folder outside Git."""
    cur = pathlib.Path(os.path.realpath(path))
    for d in (cur, *cur.parents):
        if os.path.lexists(d / ".git"):
            return d / ".git"
    return None


def _stamp(path):
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino, st.st_mtime_ns, st.st_size)


def _index_stamp(fdir):
    """The identity of the Git index that tracks `fdir` (a `git add` or `git rm --cached` rewrites it)."""
    entry = _git_entry(fdir)
    if entry is None:
        return None
    gitdir = entry
    if not os.path.isdir(entry):
        try:
            text = entry.read_text(encoding="utf-8").strip()
        except (OSError, ValueError):
            return ("unreadable", str(entry))
        if not text.startswith("gitdir:"):
            return ("unreadable", str(entry))
        gitdir = pathlib.Path(entry.parent, text[len("gitdir:"):].strip())
    return (str(entry), _stamp(entry), _stamp(gitdir / "index"))


def _fingerprint(fdir, shared):
    """What a positive old-file result stands on: the repo value, the workspace repo, the identity of the session
    files and of the Git index that tracks them; any change revalidates it."""
    files = []
    for f in _session_files(fdir):
        try:
            st = os.stat(f)
        except OSError:
            continue
        files.append((str(f), st.st_dev, st.st_ino))
    repo = str(shared.get("repo") or "")
    ws = workspace_repo_of(fdir) if repo else None
    return (repo, ws, tuple(files), _index_stamp(fdir))


def _common_dir(path):
    """(_YES, realpath of the common dir) | (_NO, None) when git says it is no repo | (_UNKNOWN, None) when git
    could not run."""
    r = _git(["rev-parse", "--path-format=absolute", "--git-common-dir"], path)
    if r.returncode == _PROBE_FAILED:
        return _UNKNOWN, None
    if r.returncode != 0 or not (r.stdout or "").strip():
        return _NO, None
    return _YES, os.path.realpath(r.stdout.strip())


def _untracked(fdir):
    """_YES when a session file is untracked, _NO when every one is tracked (or none exists), _UNKNOWN when a probe
    could not tell and none was found untracked."""
    outside = _git_entry(fdir) is None
    found = _NO
    for f in _session_files(fdir):
        r = _git(["ls-files", "--error-unmatch", "--", os.path.relpath(f, fdir)], fdir)
        # positive evidence only: exit 1 is an unmatched path; exit 128 counts only where no `.git` exists at or
        # above the folder (the diagnostic text is not read: it is translated, and a broken repository prints it too)
        if r.returncode == 1 or (r.returncode == 128 and outside):
            return _YES
        if r.returncode != 0:  # a probe that could not run, broken metadata, an unreadable or locked index
            found = _UNKNOWN
    return found


def _repo_here(fdir, shared):
    """_YES when the recorded repo is empty, or exists here and shares the workspace repo's common dir."""
    repo = shared.get("repo")
    if not _set(repo):
        return _YES
    path = os.path.expanduser(str(repo))
    if not os.path.isdir(path):
        return _NO
    ws = workspace_repo_of(fdir)
    if ws is None:
        return _YES
    (ka, a), (kb, b) = _common_dir(path), _common_dir(ws)
    if _UNKNOWN in (ka, kb):
        return _UNKNOWN
    return _YES if ka == kb == _YES and a == b else _NO


def _old_file_here(fdir, shared):
    """AC-4: _YES for an old state.json (machine keys in it, no local file) that this device wrote, _NO when that is
    confirmed false, _UNKNOWN when a Git probe could not tell. A cached positive result covers only the session file
    evidence (its fingerprint); the repo evidence is checked again on every call (a symlink may be retargeted)."""
    key = os.path.realpath(fdir)
    if not isinstance(shared, dict) or not _has_machine_key(shared):
        _LEGACY.pop(key, None)
        return _NO
    finger = _fingerprint(fdir, shared)
    if _LEGACY.get(key) != finger:
        _LEGACY.pop(key, None)
        found = _untracked(fdir)
        if found != _YES:
            return found
    found = _repo_here(fdir, shared)
    if found != _YES:
        _LEGACY.pop(key, None)
        return found
    _LEGACY[key] = finger
    return _YES


def _warn_corrupt(fdir):
    import sys
    key = str(local_path(fdir))
    if key in _WARNED:
        return
    _WARNED.add(key)
    print(f"flowy: {key} cannot be read: machine values read as not set; "
          "writes are refused until it is fixed or deleted", file=sys.stderr)


def _warn_unknown(fdir):
    import sys
    key = "unknown:" + os.path.realpath(fdir)
    if key in _WARNED:
        return
    _WARNED.add(key)
    print(f"flowy: {fdir}: git could not tell whether this device wrote state.json: machine values read as not set; "
          "writes are refused until git works here", file=sys.stderr)


def adopt_line(fdir):
    name = pathlib.Path(fdir).name
    return f"{name}: not taken over on this device: run flowy-state {name} adopt"


def adopted(feature_dir):
    """The `adopted` time of a valid local file, else None."""
    kind, local = _read_local(feature_dir)
    if kind != "ok":
        return None
    value = local.get("adopted")
    return value if isinstance(value, str) and value else None


def adopt(feature_dir):
    """Take a foreign feature over: write its local file (`dir`, `device`, `adopted`; no machine key). The caller
    holds the locks and has written state.json already."""
    import datetime
    fdir = pathlib.Path(feature_dir)
    kind, _ = _read_local(fdir)
    if kind == "corrupt":
        raise StateFileError(f"{local_path(fdir)} cannot be read: fix or delete it; nothing was written")
    if kind == "ok" and status(fdir) == "local":
        raise StateFileError(f"{fdir.name}: already taken over on this device")
    device = device_id(create=True)
    if not device:
        raise StateFileError(f"{_device_path()} has no usable id: delete it; nothing was written")
    now = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    _write(local_path(fdir), _bytes({"dir": os.path.realpath(fdir), "device": device, "adopted": now}, False),
           False, None)
    _LOADED.pop(os.path.realpath(fdir), None)


def _git(args, cwd):
    try:
        env = {k: v for k, v in os.environ.items() if k not in _GIT_VARS}
        env.update(LC_ALL="C", LANGUAGE="C")
        return subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True, timeout=10, env=env)
    except (OSError, subprocess.SubprocessError):
        return subprocess.CompletedProcess(args, _PROBE_FAILED, "", "")


def _bytes(part, durable):
    if durable:
        return (json.dumps(part, ensure_ascii=False, allow_nan=False, indent=2) + "\n").encode()
    return (json.dumps(part, indent=1) + "\n").encode()


def _write(path, data, durable, ops):
    if durable:
        import flowy_store
        flowy_store.write_durable(path, data, ops)
        return
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.unlink()
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
    tmp.replace(path)


def save(fdir, data, *, durable=False, ops=None, adopting=False):
    """Write the feature: state.local.json first (only when its bytes change), then state.json. The caller holds
    its lock. A foreign feature gets only its shared part written (a coordinator feature is refused)."""
    fdir = pathlib.Path(fdir)
    import flowy_paths
    flowy_paths.port_state(data, fdir)
    kind, local = _read_local(fdir)
    if kind == "corrupt":
        raise StateFileError(f"{local_path(fdir)} cannot be read: fix or delete it; nothing was written")
    if _read_device(_device_path())[0] == "error":
        raise StateFileError(f"{_device_path()} cannot be read: fix its permissions; nothing was written")
    new = not state_path(fdir).exists()
    s = "local" if new else status(fdir)
    key = os.path.realpath(fdir)
    origin = getattr(data, "flowy_status", None)  # the status `data` was loaded with (None: not from load)
    if s == "unknown":
        # an old state.json whose Git probe could not run: writing it as foreign would strip machine values of this
        # device that no local file holds yet
        _LOADED.pop(key, None)
        raise StateFileError(f"{fdir.name}: git could not tell whether this device owns state.json; "
                             "nothing was written, try again once git works")
    if adopting and not new and s != "foreign":
        _LOADED.pop(key, None)
        raise StateFileError(f"{fdir.name}: not confirmed as a foreign feature; nothing was written")
    owned = s in ("local", "legacy")
    changed = origin is not None and (origin in ("local", "legacy")) != owned
    if not new and not adopting and (changed or (owned and _LOADED.get(key) in ("foreign", "corrupt", "unknown"))):
        # `data` was read with another ownership than the files have now (a Git or config read that failed once):
        # saving it would lose machine values (a stripped dict saved as local, or old keys stripped as foreign)
        _LOADED.pop(key, None)
        raise StateFileError(f"{fdir.name}: the feature changed while it was read; nothing was written, try again")
    both = new or s in ("local", "legacy")
    if not both and not adopting and data.get("engine") == "coordinator":
        raise StateFileError(adopt_line(fdir))
    if both:
        adopted = local.get("adopted") if (kind == "ok" and s == "local") else None
        device = device_id(create=True)
        if not device:
            raise StateFileError(f"{pathlib.Path.home() / '.config' / 'flowy' / 'device-id'} has no usable id: "
                                 "delete it; nothing was written")
        shared, lpart = split(data, fdir=fdir, device=device, adopted=adopted,
                              keep_repo=workspace_repo_of(fdir) is None)
        lbytes = _bytes(lpart, durable)
    else:
        shared, lbytes = strip(data), None
    sbytes = _bytes(shared, durable)
    if lbytes is not None:
        try:
            same = local_path(fdir).read_bytes() == lbytes
        except OSError:
            same = False
        if not same:
            _write(local_path(fdir), lbytes, durable, ops)
    _write(state_path(fdir), sbytes, durable, ops)
    _LOADED[key] = "local" if both else s
    if isinstance(data, _State):
        data.flowy_status = _LOADED[key]
