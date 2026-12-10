"""The board's agtermctl and flowy-state calls, and the only place it writes files."""
from __future__ import annotations

import functools
import json
import os
import pathlib
import shutil
import subprocess
import tempfile

ROOT = pathlib.Path(__file__).resolve().parent.parent
AGTERM = "agtermctl"
SOCKET = ["--socket", os.environ["AGTERM_SOCKET"]] if os.environ.get("AGTERM_SOCKET") else []
ME = os.environ.get("AGTERM_SESSION_ID")
MY_WINDOW = os.environ.get("AGTERM_WINDOW_ID")
ALLOWED_STATE_CMDS = {"sync", "release", "close", "answer", "request"}


def agterm(*args: str) -> dict | None:
    try:
        out = subprocess.run([AGTERM, *args, "--json", *SOCKET], capture_output=True, text=True, timeout=5)
        return json.loads(out.stdout) if out.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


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


def jump(sid: str | None, live: dict[str, dict]) -> bool:
    """Select the session; False when it is not live in the snapshot or agterm refuses."""
    info = live.get(sid.upper()) if sid else None
    if not is_live(info):
        return False
    window = ["--window", info["window"]] if info.get("window") else []
    return agterm("session", "select", "--target", info.get("id") or sid, *window) is not None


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
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        os.fchmod(f.fileno(), 0o600)
        f.write(text)


def remove_tmpdir(path: str) -> None:
    shutil.rmtree(path, ignore_errors=True)


def run_flowy_state(fdir: pathlib.Path, cmd: str, *args: str, timeout: int = 60) -> subprocess.CompletedProcess:
    if cmd not in ALLOWED_STATE_CMDS:
        raise ValueError(f"flowy-state {cmd!r} is not allowed from the board")
    return subprocess.run([str(ROOT / "bin" / "flowy-state"), str(fdir), cmd, *args],
                          capture_output=True, text=True, timeout=timeout)


@functools.cache
def has_agterm(ws: str) -> bool:
    """Whether the workspace's runtime is agterm (cached for the board's lifetime)."""
    try:
        out = subprocess.run([str(ROOT / "bin" / "flowy"), "runtime"], env={**os.environ, "FLOWY_WS": ws},
                             capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        return False
    return out.returncode == 0 and out.stdout.strip() == "agterm"
