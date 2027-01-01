"""One process per open action of a scripted task (ADR 0033): claim, process record, result file.

Used by flowy-action, and by flowy-state (`alive`, `action_dir`, with the state lock held). An action's files are in <feature>/tasks/<n>/.run/actions/<action id>/. What an agent
writes there is data: it is checked, never run."""
import contextlib, fcntl, functools, json, math, os, pathlib, re, shlex, signal, stat, subprocess, sys, time

import flowy_events
import flowy_flow
import flowy_statefile  # noqa: E402

MAX_RESULT = 16384


class ActionError(Exception):
    """The command cannot run; `code` is its exit status."""

    def __init__(self, message, code=2):
        super().__init__(message)
        self.code = code


def write_atomic(path, text):
    """Files that others read are written as tmp plus rename."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def action_dir(fdir, n, action_id):
    return fdir / "tasks" / n / ".run" / "actions" / action_id


@contextlib.contextmanager
def state_lock(fdir):
    """The lock of flowy-state, with its timeout."""
    try:
        timeout = float(os.environ.get("FLOWY_STATE_LOCK_TIMEOUT", "5"))
    except ValueError:
        timeout = 5.0
    if not math.isfinite(timeout) or timeout < 0:
        timeout = 5.0
    deadline = time.monotonic() + timeout
    with open(fdir / ".state.lock", "w") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ActionError("lock busy", 1) from None
                time.sleep(0.05)
        yield


def read_task(fdir, n):
    try:
        return flowy_statefile.load(fdir)["tasks"].get(n)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise ActionError(f"cannot read state.json of {fdir}: {exc}") from None


def claim(fdir, n, action_id, name=None):
    """Claim an open action. Returns "NOT-OPEN", "ALREADY-CLAIMED", the adopt line of a foreign feature or the claim: a dict with the locked
    descriptor `fd` (hold it for the life of the process; it is not inherited), `folder`, `action`, `attempt`
    and `spawn`. The id is compared with the open actions before a path is built from it."""
    if not (fdir / "state.json").is_file():
        raise ActionError(f"no state.json in {fdir}")
    with state_lock(fdir):
        if flowy_statefile.is_foreign(fdir):  # checked under the lock, before any claim file exists
            return flowy_statefile.adopt_line(fdir)
        task = read_task(fdir, n)
        if not isinstance(task, dict):
            raise ActionError(f"task {n} is not registered")
        action = flowy_events.open_action(task, action_id)
        if action is None:
            return "NOT-OPEN"
        folder = action_dir(fdir, n, action["id"])
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        folder.chmod(0o700)
        try:
            fd = os.open(folder / "claim.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            return "ALREADY-CLAIMED"
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        attempt = task.get("attempt", 0)
        # action ids repeat across features; the cost ledger needs spawn ids unique in the whole workspace
        spawn = f"{name or action['kind']}-{fdir.name}-{action['id']}"
        os.write(fd, json.dumps({"task": n, "attempt": attempt, "action": action["id"], "spawn": spawn}).encode())
    return {"fd": fd, "folder": folder, "action": action, "attempt": attempt, "spawn": spawn}


def is_open(fdir, n, action_id):
    """Read without the lock (state writes are atomic); an unreadable state decides nothing."""
    try:
        task = read_task(fdir, n)
    except ActionError:
        return True
    return isinstance(task, dict) and flowy_events.open_action(task, action_id) is not None


@functools.lru_cache(maxsize=None)
def boot_id():
    try:
        return pathlib.Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return subprocess.run(["sysctl", "-n", "kern.bootsessionuuid"], capture_output=True, text=True).stdout.strip()


def start_time(pid):
    """When the process started, as text that only has to compare equal; "" when it is gone."""
    if sys.platform.startswith("linux"):
        try:
            return pathlib.Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]
        except (OSError, IndexError):
            return ""
    env = dict(os.environ, LC_ALL="C", TZ="UTC")
    return subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], env=env,
                          capture_output=True, text=True).stdout.strip()


def signal_group(pgid, sig):
    """Signal a process group; False when nothing is left of it."""
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError):  # PermissionError: macOS, only a zombie is left
        return False
    return True


def has_exited(pid):
    """True when the child has ended. It is not reaped, so its pid and group stay ours."""
    if hasattr(os, "waitid"):
        return os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
    out = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
    return not out or out.startswith("Z")


def read_small(path):
    """The bytes of a regular file of at most MAX_RESULT, else None. Never follows a link or blocks."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        raw = os.read(fd, MAX_RESULT + 1)
    except OSError:
        return None
    finally:
        os.close(fd)
    return raw if len(raw) <= MAX_RESULT else None


def parse_result(raw):
    """(value, problem) of the bytes of a result file: {"type", "data"} or a fixed reason. Holds nothing of the file."""
    if raw is None:
        return None, f"not a regular file of at most {MAX_RESULT} bytes"
    try:
        text = raw.decode().strip()
        lines = text.split("\n")
        if len(lines) > 2 and lines[0].startswith("```") and lines[-1].strip() == "```":
            text = "\n".join(lines[1:-1])
        value = json.loads(text)
    except (ValueError, RecursionError):
        return None, "not JSON"
    if not (isinstance(value, dict) and set(value) == {"type", "data"} and isinstance(value["type"], str)):
        return None, "not one object with only the keys type and data"
    if not isinstance(value["data"], dict):
        return None, "data is not an object"
    return value, None


def _property_names(node, names):
    if isinstance(node, dict):
        names.update(node.get("properties", {}))
        for value in node.values():
            _property_names(value, names)
    elif isinstance(node, list):
        for value in node:
            _property_names(value, names)
    return names


def refusal_reason(stderr, schema):
    """A safe one-line reason from the refusal of `flowy-state event`: it keeps the problem and the fix, and names
    only the fields the schema knows (any other segment of the field path is `<other>`)."""
    prefix = "flowy-state: event: "
    line = next((x for x in stderr.splitlines() if x.startswith(prefix)), None)
    field, sep, rest = (line or "")[len(prefix):].rpartition(": ")  # the agent-chosen part is inside the field
    if not sep:
        return "refused by flowy-state"
    known = _property_names(schema, {"event"})
    segments = [seg if seg in known else "<other>" for seg in field.split(".")]
    return flowy_events.one_line(f"{'.'.join(segments)}: {rest}")


def process_record(folder):
    """What the wrapper wrote about itself in proc.json, or None."""
    try:
        record = json.loads(read_small(folder / "proc.json") or b"")
    except (ValueError, RecursionError):
        return None
    # 0 and 1 would signal our own group or every process
    return record if isinstance(record, dict) and type(record.get("pid")) is int and record["pid"] > 1 else None


def group_state(folder):
    """`gone`, `ours` or `unproven`: what is left of the process of this action folder. Never signals."""
    record = process_record(folder)
    if record is None or record.get("boot") != boot_id() or not signal_group(record["pid"], 0):
        return "gone"
    return ownership(record, start_time(record["pid"]))


def ownership(record, started):
    """`ours`, `gone` or `unproven` for a group that answers a signal 0: `started` is the start time now read for
    the record's pid (`""` when it cannot be read). A pid reused by another process has another start time. Pure."""
    if not started:
        return "unproven"
    return "ours" if started == record.get("started") else "gone"


def leader_alive(folder):
    """True while the process of proc.json lives: same boot, same start time, not a zombie. One lookup per call."""
    record = process_record(folder)
    if record is None or record.get("boot") != boot_id():
        return False
    pid = record["pid"]
    if sys.platform.startswith("linux"):
        try:
            fields = pathlib.Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
        except (OSError, IndexError):
            return False
        state, started = fields[0], fields[19]
    else:
        env = dict(os.environ, LC_ALL="C", TZ="UTC")
        out = subprocess.run(["ps", "-o", "stat=", "-o", "lstart=", "-p", str(pid)], env=env,
                             capture_output=True, text=True).stdout.split(None, 1)
        if len(out) < 2:
            return False
        state, started = out[0], out[1].strip()
    return not state.startswith("Z") and started == record.get("started")


def lock_claim(folder):
    """The claim locked by us: its descriptor, -1 when a launcher holds it, None when there is no claim."""
    try:
        fd = os.open(folder / "claim.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return -1
    return fd


def launcher_alive(folder):
    """True while a launcher (or a repair) holds the claim; the caller holds the state lock."""
    fd = lock_claim(folder)
    if fd is None or fd < 0:
        return fd == -1
    os.close(fd)
    return False


def action_folders(task_dir):
    try:
        return sorted(p for p in (task_dir / ".run" / "actions").iterdir() if p.is_dir())
    except (FileNotFoundError, NotADirectoryError):
        return []


def alive(task_dir):
    """The id of the first action of the task with a live launcher or process, else None."""
    return next((folder.name for folder in action_folders(task_dir)
                 if launcher_alive(folder) or group_state(folder) != "gone"), None)


def _valid_result(task_dir, entry, value, attempt, parse_pr, github_repo):
    """True when `value` would be accepted for the open action `entry`: an allowed type for its kind and an event
    that passes the schema, as recovery judges it. Takes no lock."""
    kind = entry.get("kind") if isinstance(entry, dict) else None
    if value["type"] not in flowy_flow.RESULTS.get(kind, ()):
        return False
    n, action = task_dir.name, entry["id"]
    event = {"v": "1.1", "id": flowy_events.action_event_id(n, attempt, action), "feature": task_dir.parent.parent.name,  # feature name: workspace-name-ok
             "task": n, "attempt": attempt, "type": value["type"], "producer": {"role": "launcher", "session": "check"},
             "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "action": action, "data": value["data"]}
    try:
        flowy_events.validate_action(event, event["feature"], parse_pr, github_repo)
    except (flowy_events.EventError, ValueError, RecursionError, OSError):
        return False
    return True


def dead_actions(task_dir, actions, attempt=0, parse_pr=None, github_repo=None):
    """The ids of `actions` when every one has a dead agent (claimed, launcher and process group gone, no result
    that recovery would accept), else []. The caller holds the state lock; nothing is signalled."""
    entries = [a if isinstance(a, dict) else {"id": a} for a in actions or []]
    ids = [a.get("id") for a in entries]
    if not ids or not all(isinstance(a, str) and a for a in ids):
        return []
    for entry in entries:
        folder = task_dir / ".run" / "actions" / entry["id"]
        if not (folder / "claim.json").is_file() or launcher_alive(folder) or group_state(folder) != "gone":
            return []
        for name in ("accepted.json", "result.json"):
            value = parse_result(read_small(folder / name))[0]
            if value is not None and _valid_result(task_dir, entry, value, attempt, parse_pr or _no_pr, github_repo):
                return []
    return ids


def _no_pr(pr, github_repo):
    raise ValueError(pr)


# the agterm session that hosts the wrapper of an action

SESSION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._-]*")


def session_name(feature, n, attempt, kind):
    return re.sub(r"[^A-Za-z0-9._# -]", "-", f"{feature}#{n}.{attempt} {kind}")


def session_command(variables, command):
    """One shell line: the session runs in agterm's environment, so the variables travel in it."""
    return shlex.join(["env", *(f"{key}={value}" for key, value in variables.items()), *command])


def agtermctl(args, window, timeout=5):
    """The finished `agtermctl` call; OSError when it cannot run or does not answer."""
    socket = os.environ.get("AGTERM_SOCKET")
    place = (["--socket", socket] if socket else []) + (["--window", window] if window else [])
    try:  # tests and slow hosts may only shorten the limit; zero, negative or not a number is ignored
        shorter = float(os.environ["FLOWY_AGTERMCTL_TIMEOUT"])
        if shorter > 0:
            timeout = min(timeout, shorter)
    except (KeyError, ValueError):
        pass
    try:
        return subprocess.run(["agtermctl", *args, *place], capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise OSError(f"agtermctl {' '.join(args[:2])}: no answer") from None


def failure(r):
    return r.stderr.strip() or r.stdout.strip() or f"agtermctl exit {r.returncode}"


class SessionRefused(OSError):
    """agtermctl answered with a clean non-zero exit: no session was made."""


def session_new(name, cwd, command, window, parent=None, wait=False):
    """The id of a new, not selected session running `command`; with `wait` it stays open after the command ends."""
    r = agtermctl(["session", "new", "--no-select", *(["--parent", parent] if parent else []), "--name", name,
                   "--cwd", cwd, "--json", *(["--wait"] if wait else []), "--command", command], window, timeout=20)
    if r.returncode:
        raise SessionRefused(failure(r))
    try:
        sid = json.loads(r.stdout)["result"]["id"]
    except (ValueError, KeyError, TypeError, RecursionError):
        sid = None
    if not (isinstance(sid, str) and SESSION_ID_RE.fullmatch(sid)):
        raise OSError(f"unexpected answer of session new: {r.stdout.strip()[:200]}")
    return sid


def sessions(window):
    """{id: name} of the sessions that `tree` lists; OSError when it cannot be read."""
    r = agtermctl(["tree", "--json"], window)
    if r.returncode and "no such window" in failure(r):
        return {}  # its sessions went with it; a window that is only `not open` may come back
    if r.returncode:
        raise OSError(failure(r))
    try:
        return {s["id"]: s.get("name") for ws in json.loads(r.stdout)["result"]["tree"]["workspaces"]
                for s in ws["sessions"]}
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise OSError("unexpected answer of tree") from None


def pane_id(sid, window):
    """The pane id of the left surface of session `sid` from `tree`; None when it is not listed."""
    r = agtermctl(["tree", "--json"], window)
    if r.returncode:
        raise OSError(failure(r))
    try:
        for ws in json.loads(r.stdout)["result"]["tree"]["workspaces"]:
            for s in ws["sessions"]:
                if s.get("id") == sid:
                    for surface in s.get("surfaces") or []:
                        if surface.get("kind") == "left" and isinstance(surface.get("paneID"), str):
                            return surface["paneID"]
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise OSError("unexpected answer of tree") from None
    return None


def write_session(folder, session):
    write_atomic(folder / "session.json", json.dumps(session))


def read_session(folder):
    try:
        session = json.loads(read_small(folder / "session.json") or b"")
    except (ValueError, RecursionError):
        return None
    return session if isinstance(session, dict) and isinstance(session.get("name"), str) else None


TREES = {}  # window -> the listing, or why it failed, shared by the closes of this process (one `recover` run)


def listed(window):
    """`sessions(window)`, read once per process for the check after a failed close."""
    if window not in TREES:
        try:
            TREES[window] = sessions(window)
        except OSError as exc:
            TREES[window] = exc
    if isinstance(TREES[window], OSError):
        raise TREES[window]
    return TREES[window]


def close_one(sid, window):
    """None once the session is gone, else why it is not. A failing close is retried once."""
    error = ""
    for _ in range(2):
        try:
            r = agtermctl(["session", "close", "--target", sid], window)
            if not r.returncode:
                return None
            error = failure(r)
            if sid not in listed(window):
                return None
        except OSError as exc:
            error = error or str(exc)
    return error


def recorded_sessions(folder, name):
    """What the task's other actions recorded: their session ids, and True when a live one of `name` has no id
    yet, so a listed session of that name may be its own."""
    ids, unknown = set(), False
    with state_lock(folder.parents[4]):
        for other in action_folders(folder.parents[2]):
            session = read_session(other) if other != folder else None
            if not session:
                continue
            if isinstance(session.get("id"), str):
                ids.add(session["id"])
            elif session["name"] == name and not session.get("closed") and launcher_alive(other):
                unknown = True
    return ids, unknown


def close_session(folder, session, log):
    """Close what `session` (the record of session.json) names and keep the outcome; problems go to `log`.
    Without an id (a pending marker) it is found by name, sparing the sessions that had it before and those of
    the task's other actions; when one of them may still own a match, nothing is closed."""
    if not session or session.get("closed"):
        return
    window = session.get("window") if isinstance(session.get("window"), str) else ""
    sid = session.get("id")
    try:
        if sid:
            # `active` would close whatever the user looks at
            ids = [sid] if isinstance(sid, str) and SESSION_ID_RE.fullmatch(sid) and sid != "active" else []
        else:
            others = session.get("others") or []
            TREES[window] = listing = sessions(window)  # read now: an older one may lack the session
            ids = [i for i, name in listing.items() if name == session["name"] and i not in others]
            if ids:  # read after the tree: a sibling writes its marker before it makes its session
                siblings, unknown = recorded_sessions(folder, session["name"])
                ids = [i for i in ids if i not in siblings]
                if ids and unknown:
                    log(f"session {session['name']} not closed: {', '.join(ids)} may be of a running action")
                    return
        errors = [f"{i}: {error}" for i in ids if (error := close_one(i, window))]
        if errors:
            log(f"session not closed: {'; '.join(errors)}")
            return
    except (OSError, ActionError) as exc:
        log(f"session {sid or session['name']} not closed: {exc}")
        return
    try:
        write_session(folder, dict(session, closed=True))
    except OSError as exc:
        log(f"session {sid or session['name']} closed, but session.json was not saved: {exc}")


# the parent session of the actions of one task

TASK_SESSION = "task-session.json"


@contextlib.contextmanager
def task_lock(task_dir):
    (task_dir / ".run").mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + 30
    with open(task_dir / ".run" / "task-session.lock", "w") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ActionError("task lock busy", 1) from None
                time.sleep(0.05)
        yield


def read_task_session(task_dir):
    """(record, reason): the record when the file is usable; else None and why (None when there is no file)."""
    path = task_dir / ".run" / TASK_SESSION
    try:
        record = json.loads(path.read_text())
    except FileNotFoundError:
        return None, None
    except (OSError, ValueError, RecursionError) as exc:
        return None, f"{TASK_SESSION} unusable: {exc}"
    if isinstance(record, dict) and isinstance(record.get("id"), str) and SESSION_ID_RE.fullmatch(record["id"]) \
            and record["id"] != "active":
        return record, None
    return None, f"{TASK_SESSION} unusable: no session id"


def view_command(task_dir):
    """The argv of the task page that runs in the parent session."""
    return [str(pathlib.Path(__file__).resolve().parent / "flowy-task-view"), str(task_dir.parents[1]), task_dir.name]


def tree_sessions(window):
    """The raw session dicts of `tree` in the window; OSError when it cannot be read."""
    r = agtermctl(["tree", "--json"], window)
    if r.returncode and "no such window" in failure(r):
        return []
    if r.returncode:
        raise OSError(failure(r))
    try:
        return [s for ws in json.loads(r.stdout)["result"]["tree"]["workspaces"] for s in ws["sessions"]]
    except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
        raise OSError("unexpected answer of tree") from None


VIEW_RESTARTS = "view-restarts"
MAX_VIEW_RESTARTS = 3


def runs_view(entry, pane):
    """True when the surface of `pane` in the `tree` entry has the task page in the foreground."""
    surface = next((x for x in entry.get("surfaces") or [] if isinstance(x, dict) and x.get("paneID") == pane), None)
    field = "foreground" if surface is None or surface.get("kind") == "left" else "splitForeground"
    foreground = entry.get(field)
    tokens = foreground if isinstance(foreground, list) else [foreground] if isinstance(foreground, str) else []
    return any(isinstance(t, str) and t.rstrip("/").rsplit("/", 1)[-1] == "flowy-task-view" for t in tokens)


def restart_view(task_dir, window, log, tree, restart=True):
    """Record a parent the developer closed (AC-37) and, with `restart`, restart the task page of a live parent
    whose view process died, at most 3 times per task. `tree`: the raw session dicts of the parent's window.
    A parent missing from `tree` is looked up again under the lock before it is recorded as closed: the list may
    be older than a parent that an action or `--open` made since."""
    try:
        with task_lock(task_dir):
            record, reason = read_task_session(task_dir)
            if reason:
                log(reason)
            if not record or record.get("closed"):
                return
            own = record.get("window") if isinstance(record.get("window"), str) else window
            entry = next((s for s in tree if isinstance(s, dict) and s.get("id") == record["id"]), None)
            if entry is None:
                entry = next((s for s in tree_sessions(own) if isinstance(s, dict) and s.get("id") == record["id"]), None)
            if entry is None:  # the developer closed the parent: record it, never recreate it (AC-37)
                write_atomic(task_dir / ".run" / TASK_SESSION, json.dumps(dict(record, closed=True)))
                return
            if not restart or not isinstance(record.get("pane"), str):
                return
            # the recorded pane id is stable while panes swap: read the foreground of the surface that holds it
            if runs_view(entry, record["pane"]):
                return
            path = task_dir / ".run" / VIEW_RESTARTS
            try:
                count = int(path.read_text().strip())
            except (OSError, ValueError):
                count = 0
            if count > MAX_VIEW_RESTARTS:
                return
            if count == MAX_VIEW_RESTARTS:
                write_atomic(path, str(MAX_VIEW_RESTARTS + 1))  # the marker first: a failed write must not repeat the line
                log("view restarts exhausted")
                return
            write_atomic(path, str(count + 1))  # reserve the attempt before the call; no call when it cannot be kept
            try:
                r = agtermctl(["session", "restart", "--target", record["id"], "--pane-id", record["pane"],
                               "--command", shlex.join(view_command(task_dir))], own)
                error = failure(r) if r.returncode else None
            except OSError as exc:
                error = str(exc)
            log(f"view restart failed ({count + 1}/{MAX_VIEW_RESTARTS}): {error}" if error
                else f"view restarted ({count + 1}/{MAX_VIEW_RESTARTS})")
    except (OSError, ActionError) as exc:
        log(f"view not restarted: {exc}")


def show_page(task_dir, record, window, log):
    """Run the task page in the live parent when it does not run it (a `standard` parent tails tick.log); its
    companions stay. Called under the task lock."""
    try:
        entry = next((s for s in tree_sessions(window) if isinstance(s, dict) and s.get("id") == record["id"]), None)
        pane = record.get("pane") if isinstance(record.get("pane"), str) else pane_id(record["id"], window)
        if entry is None or pane is None or runs_view(entry, pane):
            return
        r = agtermctl(["session", "restart", "--target", record["id"], "--pane-id", pane,
                       "--command", shlex.join(view_command(task_dir))], window)
        if r.returncode:
            log(f"task page not shown: {failure(r)}")
            return
        write_atomic(task_dir / ".run" / TASK_SESSION, json.dumps(dict(record, pane=pane)))
    except OSError as exc:
        log(f"task page not shown: {exc}")


def task_session(task_dir, window, log, layout="standard", restore=False):
    """The id of the live parent session of the task, made when there is none; None when it cannot be.
    Layout `tui` runs the task page in it (ADR 0045); `standard` tails tick.log. `restore`: the developer opens
    the page of any task (`flowy-task-view --open`), also one whose flow ended; a closed record gets a new parent."""
    try:
        with task_lock(task_dir):
            record, reason = read_task_session(task_dir)
            if reason:
                log(reason)
            replaced = []
            if record and not record.get("closed"):
                own = record.get("window") if isinstance(record.get("window"), str) else ""
                if record["id"] in sessions(own):  # alive where it was made, whatever window asks
                    if restore:  # the developer asked for it: found in any window, with the page in it
                        if layout == "tui":
                            show_page(task_dir, record, own, log)
                        return record["id"]
                    return record["id"] if own == window else None
                replaced = [{"id": record["id"], "window": own}]
            if record:
                replaced += [r for r in record.get("replaced", []) if isinstance(r, dict)
                             and isinstance(r.get("id"), str) and isinstance(r.get("window"), str)]
            name = re.sub(r"[^A-Za-z0-9._# -]", "-", f"{task_dir.parents[1].name}#{task_dir.name}")
            tui = layout == "tui"
            if tui:
                command = shlex.join(view_command(task_dir))
            else:
                command = shlex.join(["tail", "-n", "+1", "-F", str(task_dir / ".run" / "tick.log")])
            sid = session_new(name, str(task_dir), command, window, wait=tui)
            pane = None
            if tui:
                try:
                    pane = pane_id(sid, window)
                except OSError as exc:
                    log(f"no pane id of the task session: {exc}")
                else:
                    if pane is None:
                        log("no pane id of the task session")
            try:  # a new parent starts a fresh view: its restarts are counted anew
                (task_dir / ".run" / VIEW_RESTARTS).unlink(missing_ok=True)
            except OSError as exc:
                log(f"view restart counter not reset: {exc}")
            write_atomic(task_dir / ".run" / TASK_SESSION,
                         json.dumps({"id": sid, "name": name, "window": window, "closed": False,
                                     **({"pane": pane} if pane else {}),
                                     **({"replaced": replaced} if replaced else {})}))
            return sid
    except (OSError, ValueError, ActionError) as exc:
        log(f"no task session, action session is top-level: {exc}")
        return None


def close_task_session(task_dir, log):
    """Close the parent session of the task unless one of its actions is alive."""
    try:
        with task_lock(task_dir):
            record, reason = read_task_session(task_dir)
            if reason:
                log(reason)
            if not record or record.get("closed"):
                return
            with state_lock(task_dir.parents[1]):
                busy = alive(task_dir)
            if busy:
                return
            window = record.get("window") if isinstance(record.get("window"), str) else ""
            error = close_one(record["id"], window)
            if error:
                log(f"task session {record['id']} not closed: {error}")
                return
            left = []
            for old in record.get("replaced", []):
                if isinstance(old, dict) and isinstance(old.get("id"), str) and isinstance(old.get("window"), str):
                    error = close_one(old["id"], old["window"])
                    if error:
                        left.append(old)
                        log(f"task session {old['id']} not closed: {error}")
            if left:
                write_atomic(task_dir / ".run" / TASK_SESSION, json.dumps(dict(record, replaced=left)))
                return
            write_atomic(task_dir / ".run" / TASK_SESSION, json.dumps(dict(record, closed=True)))
    except Exception as exc:  # noqa: BLE001  (the helper must end with a line in the log, never a traceback)
        log(f"task session not closed: {type(exc).__name__}: {exc}")


# the coordinator engine: the wrapper `flowy-exec` shows its action as a companion of the task session (ADR 0044)

def agterm_inside():
    """True when this process runs inside agterm and the runtime is not forced to `harness`."""
    return os.environ.get("AGTERM_ENABLED") == "1" and os.environ.get("FLOWY_RUNTIME") != "harness"


def session_log(fdir, n, who):
    """A logger that appends `<time> <who>: <text>` to the task's tick.log (the parent session tails it); never raises."""
    def log(text):
        try:
            path = fdir / "tasks" / n / ".run" / "tick.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S')} {who}: {flowy_events.one_line(text)}\n")
        except OSError:
            pass
    return log


def open_companion(fdir, n, held, command, cwd, log):
    """Make (or reuse) the task session and a companion of it that runs `command` (argv); returns the record of
    session.json, or None when no session could be made. The only line for `log` in that case is one that starts
    with `no agterm session`. Nothing raises: the action does not depend on it."""
    folder = held["folder"]
    name = session_name(fdir.name, n, held["attempt"], held["action"]["kind"])
    window = os.environ.get("AGTERM_WINDOW_ID", "")
    variables = {key: os.environ[key] for key in ("PATH", "HOME") if key in os.environ}
    notes, record = [], None
    try:
        try:
            import flowy_schedule_inputs
            layout = flowy_schedule_inputs.companion_layout(fdir)
        except Exception:  # noqa: BLE001  (no workspace or an unreadable setting: the default)
            layout = "standard"
        parent = task_session(fdir / "tasks" / n, window, notes.append, layout)
        others = [sid for sid, listed in sessions(window).items() if listed == name]
        marker = {"name": name, "id": None, "closed": False, "window": window, "others": others}
        write_session(folder, marker)
        record = marker
        line = session_command(variables, command)
        try:
            record["id"] = session_new(name, cwd, line, window, parent)
        except SessionRefused as exc:
            if not parent:
                raise
            notes.append(f"companion session not made, top-level instead: {exc}")
            record["id"] = session_new(name, cwd, line, window)
        write_session(folder, record)
    except (OSError, ValueError, ActionError) as exc:
        notes.append(f"{type(exc).__name__}: {exc}" if not str(exc) else str(exc))
        log("no agterm session, running without: " + "; ".join(notes))
        close_session(folder, record, notes.append)
        return None
    for note in notes:
        log(note)
    return record


def task_close_wait(fdir, n, task_dir, log, tries=20):
    """Close what the task left in agterm: companions of wrappers that are gone, then the task session once none of
    its actions is alive (waits up to `tries` seconds for the last wrapper). Failures are logged, never raised."""
    try:
        for folder in action_folders(task_dir):
            session = read_session(folder)
            if not session or session.get("closed"):
                continue
            with state_lock(fdir):
                busy = launcher_alive(folder)
            if not busy:
                close_session(folder, session, log)
        for _ in range(tries):
            with state_lock(fdir):
                busy = alive(task_dir)
            if not busy:
                break
            time.sleep(1)
        close_task_session(task_dir, log)
    except Exception as exc:  # noqa: BLE001  (the helper must end with a line in the log, never a traceback)
        log(f"task session not closed: {type(exc).__name__}: {exc}")
