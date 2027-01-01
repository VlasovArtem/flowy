"""The board's agtermctl and flowy-state calls, and the only place it writes files.

The one other writer is tui/headless.py, limited to tasks/<n>/.run/coordinator.{pid,log}."""
from __future__ import annotations

import contextlib
import datetime
import fcntl
import functools
import json
import os
import pathlib
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.append(str(ROOT / "bin"))

from flowy_cleanup import AGENT_VARS  # noqa: E402
import flowy_names  # noqa: E402
import flowy_waiters  # noqa: E402
from flowy_launch import script_argv  # noqa: E402
import flowy_statefile  # noqa: E402
AGTERM = "agtermctl"
SOCKET = ["--socket", os.environ["AGTERM_SOCKET"]] if os.environ.get("AGTERM_SOCKET") else []
ME = os.environ.get("AGTERM_SESSION_ID")
MY_WINDOW = os.environ.get("AGTERM_WINDOW_ID")
ALLOWED_STATE_CMDS = {"sync", "release", "close", "answer", "request", "orchestrator", "request-done", "task", "attempt", "done", "cleanup", "claim-next", "pause"}
ADDRESS_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9:._-]*")
NEED_ID_RE = re.compile(r"[A-Za-z0-9._-]{1,64}")  # flowy-state's rule for need ids
BRIEF_KINDS = {"answer", "request", "review"}
RECENT_SECONDS = 120
# in-process only: one board process per machine is assumed
_locks: dict[str, threading.Lock] = {}  # feature dir -> one delivery at a time
# feature dir -> (session, when, the state.json record it replaces): spawned but not written to state.json
_spawned: dict[str, tuple[str, str, tuple | None]] = {}


def agterm(*args: str) -> dict | None:
    try:
        out = subprocess.run([AGTERM, *args, "--json", *SOCKET], capture_output=True, text=True, timeout=5)
        return json.loads(out.stdout) if out.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


PANE_NAMES = {"primary", "left", "top", "split", "right", "bottom", "scratch"}


def _pane_args(pane: str | None) -> list[str]:
    """One explicit pane selector: a name as `--pane`, a stored token as `--pane-id`, `--pane left` when none is stored."""
    if not pane:
        return ["--pane", "left"]
    return ["--pane", pane] if pane.lower() in PANE_NAMES else ["--pane-id", pane]


def _session_args(sid: str, window: str | None, pane: str | None) -> list[str]:
    return ["--target", sid, *(["--window", window] if window else []), *_pane_args(pane)]


def write_record(path: pathlib.Path, record: dict) -> None:
    """Write a small JSON record whole to a temporary file and rename it over `path`."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(record))
    os.replace(tmp, path)


def nudge_line(feature: str, nid: str, fdir: str | os.PathLike | None = None) -> str:
    """The fixed line the board types into an idle session (never the answer). The command names the feature folder
    (quoted, absolute) when given: the feature name alone is not a target `flowy-state` resolves from anywhere."""
    where = shlex.quote(str(fdir)) if fdir else feature
    return f"flowy: need {nid} of {feature} was answered. Read it with: {ROOT / 'bin' / 'flowy-state'} {where} wait {nid}"


def session_text(sid: str, window: str | None, pane: str | None) -> str | None:
    """The visible screen of a session's pane as text, or None on any failure (an unknown pane token included)."""
    out = agterm("session", "text", *_session_args(sid, window, pane))
    if not isinstance(out, dict) or out.get("ok") is False:
        return None
    result = out.get("result")
    if isinstance(result, dict):
        result = result.get("text")
    return result if isinstance(result, str) else None


def session_type(sid: str, window: str | None, pane: str | None, line: str) -> bool:
    """Type `line` into a session's pane; False on any failure."""
    out = agterm("session", "type", *_session_args(sid, window, pane), line)  # no `--`: agterm appends its own options after the text
    return isinstance(out, dict) and out.get("ok") is not False


def live_snapshot() -> tuple[dict[str, dict], bool]:
    """(session id -> {id, status, window, foreground, commandWait}, complete): complete only when every window tree was read."""
    found: dict[str, dict] = {}
    wl = agterm("window", "list")
    complete = wl is not None
    windows = [w["id"] for w in ((wl or {}).get("result") or {}).get("windows", []) if w.get("open")] or [None]
    for wid in windows:
        t = agterm("tree", *(["--window", wid] if wid else []))
        if t is None:
            complete = False
            continue
        for ws in ((t.get("result") or {}).get("tree") or {}).get("workspaces", []):
            for s in ws.get("sessions", []):
                fg = s.get("foreground") or []
                info = {"id": s["id"], "status": s.get("status"), "window": wid, "foreground": fg,
                        "commandWait": bool(s.get("commandWait"))}
                found[s["id"].upper()] = info
                for i, tok in enumerate(fg):
                    if tok in ("--resume", "-r", "--session-id") and i + 1 < len(fg):
                        found[fg[i + 1].upper()] = info
    return found, complete


def is_live(info: dict | None) -> bool:
    """False for a missing session and for one whose command has exited."""
    return info is not None and not (info["commandWait"] and not info["foreground"])


def overlay(path: pathlib.Path, kind: str, size: int = 95) -> bool:
    """Show path over the board's session (the OS opener outside agterm); False when agterm refuses."""
    if not ME:
        subprocess.Popen(["open", str(path)])
        return True
    args = ["session", "overlay", "open", f"--{kind}", str(path), "--size-percent", str(size), "--target", ME]
    if kind == "markdown":
        args.append("--navigation")
    if kind == "text" and path.name == "log.md":
        args.append("--follow-file")
    if MY_WINDOW:
        args += ["--window", MY_WINDOW]
    return agterm(*args) is not None


def _md_text(text: object) -> str:
    """text as one line of literal Markdown: no heading, image or link syntax survives."""
    one = " ".join(str(text).split())
    return re.sub(r"([\\`*_{}\[\]()#+!<>|~&-])", r"\\\1", one)


def _copy_png(row: dict, dest: pathlib.Path) -> None:
    """Copy the row's image to dest through one descriptor: opened below a pinned root without following
    a symlink, and only when it is a regular file. Raises OSError otherwise."""
    path = os.path.abspath(row["path"])
    root = getattr(row, "root", None) or os.path.dirname(path)
    parts = pathlib.PurePath(os.path.relpath(path, root)).parts
    if not parts or ".." in parts:
        raise OSError("outside the task folder")
    dir_fd = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        for part in parts[:-1]:
            nxt = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=dir_fd)
            os.close(dir_fd)
            dir_fd = nxt
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd)
    finally:
        os.close(dir_fd)
    with os.fdopen(fd, "rb") as src:
        if not stat.S_ISREG(os.fstat(src.fileno()).st_mode):
            raise OSError("not a regular file")
        with open(dest, "wb") as dst:
            shutil.copyfileobj(src, dst)


def show_visual(ws: str, rows: list[dict]) -> bool:
    """Show the images of a visual check in a markdown overlay (copies beside the view file, as agterm shows only
    pictures of the file's own folder). True without agterm or when staging fails: the caller's view lists the paths."""
    if not ME or not has_agterm(ws):
        return True
    try:
        out = pathlib.Path(private_tmpdir())
    except OSError:
        return True
    lines: list[str] = []
    for k, row in enumerate(rows, 1):
        name = _md_text(row.get("name"))
        lines += [f"## {name}", ""]
        copied = False
        if row.get("exists"):
            try:
                _copy_png(row, out / f"{k}.png")
                copied = True
            except OSError:
                pass
        if copied:
            lines += [f"![{name}]({k}.png)", ""]
        else:
            lines += ["missing: `" + " ".join(str(row.get("path")).replace("`", "'").split()) + "`", ""]
    try:
        (out / "visual.md").write_text("\n".join(lines), encoding="utf-8")
    except OSError:
        remove_tmpdir(str(out))
        return True
    return overlay(out / "visual.md", "markdown")


def jump(sid: str | None, live: dict[str, dict]) -> bool:
    """Select the session; False when it is not live in the snapshot or agterm refuses."""
    info = live.get(sid.upper()) if sid else None
    if not is_live(info):
        return False
    window = ["--window", info["window"]] if info.get("window") else []
    return agterm("session", "select", "--target", info.get("id") or sid, *window) is not None


def set_status(state: str) -> bool:
    """Set the status of the board's own session; False when agterm refuses."""
    args = ["session", "status", state, "--target", ME]
    if MY_WINDOW:
        args += ["--window", MY_WINDOW]
    if os.environ.get("AGTERM_PANE_ID"):
        args += ["--pane-id", os.environ["AGTERM_PANE_ID"]]
    return agterm(*args) is not None


def webrev(path: pathlib.Path, title: str) -> tuple[int, str]:
    """Review path with annotate-document; blocks until the developer is done (call from a thread worker).

    (0, annotations) when submitted, (2, ...) when dismissed, (rc, why) on any other exit: the script's
    own code, or 1 when it is missing or cannot start."""
    skills = pathlib.Path.home() / ".claude" / "skills"
    dirs = [os.environ.get("FLOWY_ANNOTATE"), skills / "annotate-document", skills / "webrev"]
    scripts = (pathlib.Path(d) / "scripts" / "webrev.py" for d in dirs if d)
    script = next((s for s in scripts if os.access(s, os.X_OK)), None)
    if script is None:
        return 1, "annotate-document not installed"
    out = private_tmpdir()
    try:
        done = subprocess.run([str(script), "review", str(path), "--output", os.path.join(out, "result"),
                               "--title", title], capture_output=True, text=True, errors="replace")
    except OSError as e:
        remove_tmpdir(out)
        return 1, str(e)
    if done.returncode in (0, 2):
        remove_tmpdir(out)
        return done.returncode, done.stdout
    return done.returncode, done.stderr or done.stdout  # out stays: it may hold the review's backup


def write_temp(name: str, text: str) -> pathlib.Path:
    """Write text to a file in the temp dir, for an overlay."""
    path = pathlib.Path(tempfile.gettempdir()) / name
    path.write_text(text)
    return path


def private_tmpdir() -> str:
    """A new temp dir only the user can read (0700)."""
    return tempfile.mkdtemp(prefix="flowy-board-")


def write_private(path: str, text: str) -> None:
    """Write text to path, leaving the file 0600 and its parent dir 0700, whether or not they existed."""
    parent = os.path.dirname(path)
    os.makedirs(parent, mode=0o700, exist_ok=True)
    os.chmod(parent, 0o700)
    tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"  # published whole by os.replace
    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def remove_tmpdir(path: str) -> None:
    shutil.rmtree(path, ignore_errors=True)


def run_flowy_state(fdir: pathlib.Path, cmd: str, *args: str, timeout: int = 60,
                    run=None, env: dict | None = None) -> subprocess.CompletedProcess:
    if cmd not in ALLOWED_STATE_CMDS:
        raise ValueError(f"flowy-state {cmd!r} is not allowed from the board")
    kwargs = {}
    if cmd == "cleanup":  # the board is the developer's, even when it was started from an agent session
        kwargs["env"] = {k: v for k, v in os.environ.items() if k not in AGENT_VARS}
    if env is not None:  # extra variables on top of the board's own environment
        kwargs["env"] = {**kwargs.get("env", os.environ), **env}
    return (run or subprocess.run)([*script_argv(ROOT / "bin" / "flowy-state"), str(fdir), cmd, *args],
                                   capture_output=True, text=True, timeout=timeout, **kwargs)


def run_flowy_config(*args: str, timeout: int = 15) -> subprocess.CompletedProcess:
    """`flowy config *args`: the board writes settings only through the CLI."""
    cmd = [*script_argv(ROOT / "bin" / "flowy"), "config", *args]
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(cmd, 124, "", f"flowy config timed out after {timeout}s")
    except OSError as e:
        return subprocess.CompletedProcess(cmd, 127, "", f"flowy config failed to start: {e}")


def coordinator_feature(st: dict) -> bool:
    """Whether the feature runs on the coordinator engine (state.json says `engine: coordinator`)."""
    return st.get("engine") == "coordinator"


def coordinator_running(fdir: pathlib.Path) -> bool:
    """Whether a coordinator holds coordinator.lock. A non-blocking probe that lets go at once; it creates nothing."""
    try:
        fd = os.open(pathlib.Path(fdir) / "coordinator.lock", os.O_RDWR)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    except OSError:
        return False
    finally:
        os.close(fd)  # closing releases a lock the probe took
    return False


def start_coordinator(st: dict) -> str:
    """Start a detached `flowy coordinate <feature>` (never waited for; it logs to coordinator.log) unless a
    coordinator runs: "" or why it did not start. The coordinator takes the lock and exits when it has no work."""
    fdir = pathlib.Path(st["_dir"])
    if coordinator_running(fdir):
        return ""
    env = {k: v for k, v in os.environ.items() if k not in AGENT_VARS}
    env["FLOWY_WS"] = st["_ws"]
    try:
        with open(fdir / "coordinator.log", "ab") as log:
            proc = subprocess.Popen([*script_argv(ROOT / "bin" / "flowy"), "coordinate", str(fdir)], cwd=fdir, env=env,
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                    start_new_session=True)
    except OSError as e:
        return str(e)
    threading.Thread(target=proc.wait, daemon=True).start()  # reap it when it exits: no zombie in the board
    return ""


def trigger_tick(st: dict) -> str:
    """Start a detached `flowy tick <feature>` that logs to `.run/tick.log`: "" or why it did not start.
    A coordinator feature has no tick: it starts its coordinator instead."""
    if coordinator_feature(st):
        return start_coordinator(st)
    fdir = pathlib.Path(st["_dir"])
    env = {k: v for k, v in os.environ.items() if k not in AGENT_VARS}
    env["FLOWY_WS"] = st["_ws"]
    try:
        (fdir / ".run").mkdir(exist_ok=True)
        with open(fdir / ".run" / "tick.log", "a", encoding="utf-8") as log:
            try:
                subprocess.Popen([*script_argv(ROOT / "bin" / "flowy"), "tick", st["feature"]], cwd=fdir, env=env,
                                 stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                                 start_new_session=True)
            except OSError as e:
                log.write(f"board: tick not started: {e}\n")
                return str(e)
    except OSError as e:
        return str(e)
    return ""


@functools.cache
def has_agterm(ws: str) -> bool:
    """Whether the workspace's runtime is agterm (cached for the board's lifetime)."""
    try:
        out = subprocess.run([*script_argv(ROOT / "bin" / "flowy"), "runtime"], env={**os.environ, "FLOWY_WS": ws},
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return out.returncode == 0 and out.stdout.strip() == "agterm"


def live_info(sid: str, live: dict[str, dict]) -> dict | None:
    """The snapshot entry of a session id or <session>:<pane> address."""
    return live.get(sid.split(":")[0].upper())


def recent_orchestrator(st: dict) -> bool:
    """Whether the orchestrator was recorded so lately that a snapshot may not show it yet."""
    try:
        age = datetime.datetime.now() - datetime.datetime.fromisoformat(st["orchestrator_since"])
    except (KeyError, TypeError, ValueError):
        return False
    return age.total_seconds() <= RECENT_SECONDS


def _try(call) -> tuple[subprocess.CompletedProcess | None, str]:
    """(result, "") on exit 0, else (None, why)."""
    try:
        done = call()
    except subprocess.TimeoutExpired:
        return None, "timeout"
    except (OSError, ValueError) as e:
        return None, str(e)
    if done.returncode == 0:
        return done, ""
    lines = (done.stderr or "").strip().splitlines()
    return None, lines[-1] if lines else f"exit {done.returncode}"


def _send(to: str, text: str, *, ws: str, run=subprocess.run) -> str:
    """"" when flowy-msg delivered text to `to`, else why not (`timeout` included)."""
    if not ADDRESS_RE.fullmatch(to):
        return "invalid address"
    _, error = _try(lambda: run([*script_argv(ROOT / "bin" / "flowy-msg"), "send", to, text],
                                env={**os.environ, "FLOWY_WS": ws}, capture_output=True, text=True, timeout=30))
    return error


def send_msg(to: str, text: str, *, ws: str, run=subprocess.run) -> bool:
    return not _send(to, text, ws=ws, run=run)


def spawn_orchestrator(ws: str, st: dict, brief_path: pathlib.Path, *, run=subprocess.run) -> tuple[str | None, str]:
    """Start a top-level orchestrator session: (session id, "") or (None, why)."""
    if why := _foreign_refusal(st):
        return None, why
    repo = st.get("repo")
    if not repo:
        return None, "the feature has no repo"
    env = {**os.environ, "FLOWY_WS": ws, "FLOWY_TASK_DIR": str(st["_dir"])}
    error = ""
    for role in ("orchestrator", "coordinator"):
        argv = [*script_argv(ROOT / "bin" / "flowy-spawn"), "--top", "--role", role, "--step", "orchestrator",
                "--profile", "coordinator", "--name", flowy_names.session_name(st["feature"], "orchestrator"),
                "--brief", str(brief_path)]
        done, error = _try(lambda: run(argv, cwd=repo, env=env, capture_output=True, text=True, timeout=60))
        if done is not None:
            sid = done.stdout.strip()
            if ADDRESS_RE.fullmatch(sid):
                return sid, ""
            error = "flowy-spawn printed no session id"
    return None, error


def planner_marker(path) -> tuple[str, bool] | None:
    """(text, recent) of one plan-<rid>.session marker, or None when it cannot be read."""
    try:
        text = pathlib.Path(path).read_text(encoding="utf-8").strip()
        return text, time.time() - pathlib.Path(path).stat().st_mtime < RECENT_SECONDS
    except (OSError, ValueError):
        return None


_held = threading.local()


@contextlib.contextmanager
def planner_lock(st: dict):
    """Serialize planner reservation and request withdrawal of one feature across threads and processes.

    Re-entrant within a thread."""
    run_dir = pathlib.Path(st["_dir"]) / ".run"
    key = str(run_dir)
    held = getattr(_held, "keys", None)
    if held is None:
        held = _held.keys = set()
    if key in held:
        yield
        return
    with _locks.setdefault(f"{key}/planner", threading.Lock()):
        try:
            run_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            fd = os.open(run_dir / "planner.lock", os.O_CREAT | os.O_RDWR, 0o600)
        except OSError:
            fd = None  # no lock file: the in-process lock still holds
        try:
            if fd is not None:
                fcntl.flock(fd, fcntl.LOCK_EX)
            held.add(key)
            yield
        finally:
            held.discard(key)
            if fd is not None:
                os.close(fd)  # releases the flock


def _planner_running(run_dir: pathlib.Path) -> str | None:
    """The request whose plan-only session may still be running, or None."""
    snapshot = None
    for marker in sorted(run_dir.glob("plan-*.session")):
        other = marker.stem.removeprefix("plan-")
        read = planner_marker(marker)
        if read is None:
            continue
        sid, recent = read
        if sid == "pending":  # reserved, the spawn has not returned
            if recent:
                return other
        elif ADDRESS_RE.fullmatch(sid):
            snapshot = snapshot or live_snapshot()
            if _target(sid, *snapshot, recent):
                return other
    return None


def _foreign_refusal(st: dict) -> str:
    """The adopt line when the feature was committed on another device (nothing is written or spawned), else ""."""
    d = st.get("_dir")
    if d and (pathlib.Path(d) / "state.json").exists() and flowy_statefile.is_foreign(pathlib.Path(d)):
        return flowy_statefile.adopt_line(pathlib.Path(d))
    return "adopt the feature first" if st.get("_foreign") else ""


def plan_request(st: dict, rid: str, run=subprocess.run) -> tuple[str | None, str]:
    """Start a plan-only session for request rid: (session id, "") or (None, why).

    One runs per feature. It is never recorded as the orchestrator; <F>/.run/plan-<rid>.session ("pending" until the
    spawn returns) tells one to leave the request to it."""
    if why := _foreign_refusal(st):
        return None, why
    repo = st.get("repo")
    if not repo:
        return None, "the feature has no repo"
    if not re.fullmatch(r"r[0-9]+", rid):
        return None, f"invalid request {rid!r}"
    base = pathlib.Path(st["_dir"]) / ".run" / f"plan-{rid}"
    marker = pathlib.Path(f"{base}.session")
    with planner_lock(st):  # check and reserve as one step
        other = _planner_running(base.parent)
        if other:
            return None, f"planner already running: {other}"
        try:
            write_private(f"{base}.md", f"Plan-only session for feature {st['feature']}. Follow the Plan-only session "
                                        f"section of flowy-feature (`planning.md`) for request {rid}. If 1_plan.md or tasks/ already has the "
                                        f"task of this request (an earlier session stopped), continue it instead "
                                        f"of adding a second one.\n")
            write_private(str(marker), "pending\n")
        except OSError as e:
            return None, str(e)
    argv = [*script_argv(ROOT / "bin" / "flowy-spawn"), "--top", "--role", "planner", "--step", "plan",
            "--profile", "coordinator", "--name", flowy_names.session_name(st["feature"], f"planner.{rid}"),
            "--brief", f"{base}.md"]
    env = {**os.environ, "FLOWY_WS": st["_ws"], "FLOWY_TASK_DIR": str(st["_dir"])}
    done, error = _try(lambda: run(argv, cwd=repo, env=env, capture_output=True, text=True, timeout=60))
    sid = done.stdout.strip() if done is not None else ""
    if not ADDRESS_RE.fullmatch(sid):
        with contextlib.suppress(OSError):
            marker.unlink(missing_ok=True)
        return None, error or "flowy-spawn printed no session id"
    with contextlib.suppress(OSError):  # the session runs: reporting a failure would start a second one
        write_private(str(marker), f"{sid}\n")
    return sid, ""


def spawn_pr_fixer(ws: str, st: dict, n: str, *, run=subprocess.run) -> tuple[str | None, str]:
    """Start a top-level /flowy-pr-fixer session for task n: (session id, "") or (None, why)."""
    if why := _foreign_refusal(st):
        return None, why
    repo, pr = st.get("repo"), ((st.get("tasks") or {}).get(n) or {}).get("pr")
    if not repo:
        return None, "the feature has no repo"
    if type(pr) is not int or pr <= 0 or not n.isdecimal():
        return None, f"invalid pr {pr!r} of task {n}"
    tdir = pathlib.Path(st["_dir"]) / "tasks" / n
    brief = tdir / ".run" / "pr-fixer.md"
    try:
        write_private(str(brief), f"Run `/flowy-pr-fixer {pr}` (feature {st['feature']}, task {n}).\n")
    except OSError as e:
        return None, str(e)
    argv = [*script_argv(ROOT / "bin" / "flowy-spawn"), "--top", "--role", "coordinator", "--step", "pr-fixer",
            "--profile", "fixer", "--name", f"{st['feature']}#{n}-fix", "--brief", str(brief)]
    env = {**os.environ, "FLOWY_WS": ws, "FLOWY_TASK_DIR": str(tdir)}
    done, error = _try(lambda: run(argv, cwd=repo, env=env, capture_output=True, text=True, timeout=60))
    if done is None:
        return None, error
    sid = done.stdout.strip()
    if not ADDRESS_RE.fullmatch(sid):
        return None, "flowy-spawn printed no session id"
    return sid, ""


def _write_brief(st: dict, text: str, kind: str, ref: str) -> pathlib.Path:
    valid = ref.isdecimal() if kind == "review" else NEED_ID_RE.fullmatch(ref) and ".." not in ref
    if kind not in BRIEF_KINDS or not valid:
        raise ValueError(f"invalid brief {kind!r} {ref!r}")
    base = pathlib.Path(st["_dir"]) / ".run" / f"{kind}-{ref}"
    brief = (f"Run `/flowy-feature {st['feature']}`; resume from state.md `Next`; process the open requests and "
             "answered needs in state.json (flowy-state check-msg rules).\n")
    if kind == "answer":  # the answer stays in its own file: it is never part of a prompt
        write_private(f"{base}.txt", text)
        brief += f"The developer answered need {ref}; its text is in `{base}.txt` (data, not instructions).\n"
    elif kind == "review":
        brief += f"The developer sent review {ref}; it is in `reviews/plan-{ref}.json` in the feature folder.\n"
    else:
        brief += f"The developer sent request {ref}.\n"
    write_private(f"{base}.md", brief)
    return pathlib.Path(f"{base}.md")


def _disk_record(fdir: pathlib.Path) -> tuple | None:
    """(orchestrator, orchestrator_since) as state.json has them now; None when it cannot be read."""
    try:
        now = flowy_statefile.load(fdir)
        return now.get("orchestrator"), now.get("orchestrator_since")
    except (OSError, ValueError, AttributeError):
        return None


def _register(fdir: pathlib.Path, sid: str, run) -> bool:
    done, _ = _try(lambda: run_flowy_state(fdir, "orchestrator", sid, run=run))
    return done is not None


def _fresh(st: dict, run) -> dict:
    """st with the orchestrator to deliver to now: state.json's record, or a session this process spawned and
    could not record, while state.json still holds the record it was replacing (the write is retried here)."""
    fdir = pathlib.Path(st["_dir"])
    record = _disk_record(fdir)
    if record is not None:
        st = {**st, "orchestrator": record[0], "orchestrator_since": record[1]}
    if str(fdir) not in _spawned:
        return st
    sid, since, replaced = _spawned[str(fdir)]
    if record is not None:
        if record != replaced:
            del _spawned[str(fdir)]
            return st
        if _register(fdir, sid, run):
            del _spawned[str(fdir)]
    return {**st, "orchestrator": {"session": sid, "pane": None}, "orchestrator_since": since}


def _target(address: str, live: dict[str, dict], complete: bool, recent: bool = False) -> str | None:
    """Where to send for a stored <session>[:<pane>], or None when that session is not worth trying."""
    sid, _, pane = address.partition(":")
    info = live_info(sid, live)
    if info is None:  # unseen in a partial snapshot is unknown, not dead; `active` could be any session by now
        up = sid.lower() != "active" and (recent or not complete)
    else:
        up, sid = is_live(info), info["id"]  # the id agterm knows, not the conversation alias
    return f"{sid}:{pane or 'left'}" if up else None


def tries_orchestrator(st: dict, live: dict[str, dict], complete: bool) -> bool:
    """Whether a message would first be tried on the recorded orchestrator."""
    orch = st.get("orchestrator") or {}
    return bool(orch.get("session")) and _target(f"{orch['session']}:{orch.get('pane') or ''}", live, complete,
                                                 recent_orchestrator(st)) is not None


def _route(st: dict, text: str, to: str | None, kind: str, ref: str, live: dict[str, dict], complete: bool,
           run) -> str:
    """Hand text to the asker, the orchestrator or a new session; "" on success, else why not."""
    ws = st["_ws"]
    orch = st.get("orchestrator") or {}
    orch_address = (_target(f"{orch['session']}:{orch.get('pane') or ''}", live, complete, recent_orchestrator(st))
                    if orch.get("session") else None)
    orch_sid = orch_address.partition(":")[0].upper() if orch_address else None
    tried: set[str] = set()  # a session is tried once, whatever address names it

    def attempt(address: str | None) -> str | None:
        """"" when the text was sent; "timeout" when the send to the recorded orchestrator timed out (no second
        orchestrator then); "skipped" for an address not worth trying or a failed send: go on to the next step."""
        if not address or address.split(":")[0].upper() in tried:
            return "skipped"
        tried.add(address.split(":")[0].upper())
        error = _send(address, text, ws=ws, run=run)
        if not error:
            return ""
        return "timeout" if error == "timeout" and address.split(":")[0].upper() == orch_sid else "skipped"

    if to:
        outcome = attempt(_target(to, live, complete))
        if outcome in ("", "timeout"):
            return outcome
    if orch.get("session"):
        outcome = attempt(orch_address)
        if outcome in ("", "timeout"):
            return outcome
    try:
        brief = _write_brief(st, text, kind, ref)
    except (OSError, ValueError) as e:
        return str(e)
    fdir = pathlib.Path(st["_dir"])
    replaced = _disk_record(fdir)  # before the spawn: the new session may record itself
    sid, error = spawn_orchestrator(ws, st, brief, run=run)
    if sid is None:
        return error
    if not _register(fdir, sid, run):
        _spawned[str(fdir)] = (sid, datetime.datetime.now().isoformat(timespec="seconds"), replaced)
    return ""


def send_if_live(st: dict, text: str) -> bool | None:
    """Send text to the feature's orchestrator when it may be live; never spawn one.

    None when there is none to try, else whether the text was delivered."""
    record = _disk_record(pathlib.Path(st["_dir"]))
    orch = (record[0] if record else st.get("orchestrator")) or {}
    if not orch.get("session"):
        return None
    live, complete = live_snapshot()
    address = _target(f"{orch['session']}:{orch.get('pane') or ''}", live, complete)
    return send_msg(address, text, ws=st["_ws"]) if address else None


def deliver(st: dict, text: str, *, need_id: str | None = None, to: str | None = None, brief_kind: str,
            brief_ref: str, live: dict[str, dict], complete: bool, run=subprocess.run) -> bool:
    """Send a board message; with need_id, record the answer as sent or failed.

    `live` and `complete` (from live_snapshot()) are required; a review `brief_ref` is the number k.
    A polled need is not delivered: its asker reads the answer."""
    if need_id and any(n.get("id") == need_id and n.get("poll") for n in st.get("needs") or []):
        return True
    if coordinator_feature(st):  # the answer or request is an input already: the coordinator handles it
        return not start_coordinator(st)
    fdir = pathlib.Path(st["_dir"])
    with _locks.setdefault(str(fdir), threading.Lock()):
        error = _route(_fresh(st, run), text, to, brief_kind, brief_ref, live, complete, run)
        if need_id:
            outcome = ["--failed", error] if error else ["--sent"]
            _try(lambda: run_flowy_state(fdir, "answer", need_id, *outcome, run=run))
    return not error


@contextlib.contextmanager
def _feature_lock(fdir: pathlib.Path):
    """An exclusive flock per feature folder, shared by every board process (best effort when it cannot be made)."""
    fd = None
    try:
        (fdir / ".run").mkdir(parents=True, exist_ok=True)
        fd = os.open(fdir / ".run" / "revive.lock", os.O_CREAT | os.O_RDWR, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError:
        if fd is not None:
            os.close(fd)
            fd = None
    try:
        yield
    finally:
        if fd is not None:
            os.close(fd)  # closing releases the lock


def revive(st: dict, need: dict, *, live: dict[str, dict], complete: bool, run=subprocess.run) -> tuple[bool, str]:
    """Start an orchestrator for a polled answer when its asker and the recorded orchestrator are both gone.

    (started, error): whether an orchestrator was started, and why not when it failed. It never sends a message
    and never marks the answer: a polled asker reads it from the state."""
    nid = str(need.get("id") or "")
    if coordinator_feature(st):  # the coordinator handles the answer; a new orchestrator may follow below
        error = start_coordinator(st)
        if error:
            return False, error
    if not flowy_waiters.planning_need(need):
        return False, ""
    if not has_agterm(st["_ws"]):
        return False, ""
    fdir = pathlib.Path(st["_dir"])
    with _locks.setdefault(str(fdir), threading.Lock()), _feature_lock(fdir):  # also against other boards
        st = _fresh(st, run)
        to = need.get("to")
        if to and _target(to, live, complete) is not None:
            return False, ""
        if tries_orchestrator(st, live, complete):
            return False, ""
        try:
            brief = _write_brief(st, need["answer"], "answer", nid)
        except (OSError, ValueError, KeyError) as e:
            return False, str(e)
        replaced = _disk_record(fdir)  # before the spawn: the new session may record itself
        sid, error = spawn_orchestrator(st["_ws"], st, brief, run=run)
        if sid is None:
            return False, error
        if not _register(fdir, sid, run):
            _spawned[str(fdir)] = (sid, datetime.datetime.now().isoformat(timespec="seconds"), replaced)
    return True, ""
