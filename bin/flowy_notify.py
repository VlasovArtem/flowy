"""Notify the developer when a feature gets a new Inbox item (flowy-state calls it). Stdlib only."""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys

from flowy_launch import script_argv
from flowy_config import ConfigError, feature_workspace

FLOWY = pathlib.Path(__file__).resolve().parent / "flowy"
WAITING_STAGES = ("failed", "blocked", "stalled")
HIDDEN_STAGES = ("released", "closed")  # not in the Inbox, as tui/board_model.py


def _open_needs(st: dict) -> dict:
    """{id: need} without the needs of closed tasks, as open_needs in tui/board_model.py."""
    tasks = st.get("tasks") or {}
    return {n.get("id"): n for n in st.get("needs") or []
            if (tasks.get(str(n.get("task"))) or {}).get("stage") != "closed"}


def new_items(before: dict | None, after: dict) -> list[tuple[str, str]]:
    """(title, body) of the Inbox items of `after` that `before` did not have."""
    if after.get("stage") in HIDDEN_STAGES:
        return []
    if not before or before.get("stage") in HIDDEN_STAGES:
        before = {}
    title = f"{after.get('feature')} needs you"
    old_needs, old_tasks = _open_needs(before), before.get("tasks") or {}
    items = []
    for nid, need in _open_needs(after).items():
        old = old_needs.get(nid)
        if old is None or old.get("text") != need.get("text") or ("answer" in old and "answer" not in need):
            items.append((title, str(need.get("text") or nid)[:200]))
    for n, task in (after.get("tasks") or {}).items():
        stage = task.get("stage")
        flow = task.get("flow")
        if stage == "blocked" and isinstance(flow, dict) and flow.get("paused"):
            continue
        if stage in WAITING_STAGES and (old_tasks.get(n) or {}).get("stage") not in WAITING_STAGES:
            items.append((title, f"task {n} {stage}"))
    return items


def runtime(fdir: pathlib.Path) -> str:
    """"agterm" or "harness", as `flowy runtime` says for the feature's workspace."""
    env = dict(os.environ)
    if fdir.parent.name == "features" and (fdir.parent.parent / "flowy.yaml").exists():
        try:
            name = feature_workspace(fdir)[0]
        except ConfigError as err:
            sys.stderr.write(f"flowy-notify: {err}\n")
            raise SystemExit(1)
        if name:
            env["FLOWY_WS"] = name
    r = subprocess.run([*script_argv(FLOWY), "runtime"], stdin=subprocess.DEVNULL, capture_output=True, text=True,
                       env=env, timeout=5)
    return "agterm" if r.returncode == 0 and r.stdout.strip() == "agterm" else "harness"


def _run(argv: list[str]) -> str | None:
    """Run a notifier quietly; why it failed, or None."""
    try:
        r = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=5)
    except subprocess.TimeoutExpired:
        return f"{argv[0]} timed out"
    return None if r.returncode == 0 else f"{argv[0]} exit {r.returncode}"


def _agterm(title: str, body: str) -> str | None:
    target = []
    for flag, var in (("--target", "AGTERM_SESSION_ID"), ("--window", "AGTERM_WINDOW_ID")):
        if os.environ.get(var):
            target += [flag, os.environ[var]]
    sock = ["--socket", os.environ["AGTERM_SOCKET"]] if os.environ.get("AGTERM_SOCKET") else []
    base = ["agtermctl", "notify", "--title", title]
    why = _run([*base, *target, *sock, "--", body])
    # the session may be gone; a hung agterm would only time out again
    if why and "--target" in target and not why.endswith("timed out"):
        why = _run([*base, *sock, "--", body])
    return why


def _desktop(title: str, body: str) -> str | None:
    if sys.platform == "darwin":
        # the texts are script arguments, never part of the script
        return _run(["osascript", "-e", "on run argv", "-e",
                     "display notification (item 2 of argv) with title (item 1 of argv)", "-e", "end run",
                     "--", title, body])
    if sys.platform.startswith("linux"):
        return _run(["notify-send", "--", title, body])
    return None


def send(fdir: pathlib.Path, items: list) -> None:
    """Send one notification per item, stopping at the first failure; never raises."""
    try:
        if not items or os.environ.get("FLOWY_NOTIFY") == "off":
            return
        notify = _agterm if runtime(fdir) == "agterm" else _desktop
        for title, body in items:
            why = notify(title, body)
            if why:
                break
        else:
            return
    except Exception as e:
        why = " ".join(str(e).split())
    try:
        print(f"flowy-state: notification not sent: {why}", file=sys.stderr)
    except Exception:
        pass
