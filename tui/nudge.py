"""The board types one fixed line into an idle Claude session about its planning answer (ADR 0066; pure, no Textual).

Only for an answered planning need that nobody waits for and nobody picked up. Everything unknown holds the nudge."""
from __future__ import annotations

import datetime
import fcntl
import json
import os
import pathlib
import time

import agterm
import answers
import flowy_waiters

MIN_AGE = 5  # seconds an answer waits for its waiter before it is nudged
INTERVAL = 300  # seconds between two nudges of one answer
LIMIT = 3  # nudges per answer
RULE_SHARE = 0.5  # a rule line is at least this share of `─`


def _is_rule(line: str) -> bool:
    text = line.strip()
    return len(text) >= 3 and text.count("─") / len(text) >= RULE_SHARE and text.count("─") >= 3


def prompt_empty(text: str) -> bool | None:
    """Whether the prompt box (between the last two rule lines) is empty; None when it cannot be recognised."""
    lines = text.splitlines()
    rules = [i for i, line in enumerate(lines) if _is_rule(line)]
    if len(rules) < 2 or rules[-1] - rules[-2] != 2:
        return None
    box = lines[rules[-2] + 1].replace("\xa0", " ").strip()
    if box == "❯":
        return True
    return False if box.startswith("❯") else None


def line_for(feature: str, nid: str) -> str:
    return agterm.nudge_line(feature, nid)


def _answered_ts(need: dict) -> float | None:
    try:
        return datetime.datetime.fromisoformat(str(need["answered"])).timestamp()
    except (KeyError, TypeError, ValueError):
        return None


def decide(st: dict, need: dict, *, live: dict[str, dict], complete: bool, screen, now: float) -> tuple[bool, str]:
    """(type?, held reason). `screen(sid, window, pane)` reads the pane's text, or None. The cheap checks come first."""
    nid = need.get("id")
    if not flowy_waiters.planning_need(need) or not need.get("answer") or not agterm.NEED_ID_RE.fullmatch(str(nid)):
        return False, ""
    answered = _answered_ts(need)
    if answered is None or now - answered < MIN_AGE:
        return False, ""
    fdir = pathlib.Path(st["_dir"])
    if flowy_waiters.picked_up(fdir, need) or answers.waiting(fdir, need, st, live, complete):
        return False, ""
    where = answers.target(st, need, live, complete)
    if where is None:
        return False, ""
    sid, window, pane = where
    info = agterm.live_info(sid, live) or {}
    status = info.get("status")
    if status == "active":
        return False, "session is busy"
    if status == "blocked":
        return False, "session asks something"
    if not any(os.path.basename(str(tok)) == "claude" for tok in info.get("foreground") or []):
        return False, "not a Claude session"
    text = screen(sid, window, pane)
    if text is None:
        return False, "agterm error"
    if prompt_empty(text) is not True:
        return False, "unsent text or unknown prompt"
    return True, ""


def _update(path: pathlib.Path, need: dict, now: float, change) -> bool:
    """Run `change(record) -> bool` on the count record under an exclusive lock; the record is written when it
    returns True. Returns that result (False when the file cannot be used)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            record = json.loads(os.read(fd, 1 << 16).decode() or "{}")
        except ValueError:
            record = {}
        if not isinstance(record, dict) or record.get("answered") != need.get("answered"):
            record = {"answered": need.get("answered"), "count": 0, "last": 0, "held": ""}
        if not change(record):
            return False
        os.lseek(fd, 0, os.SEEK_SET)
        os.ftruncate(fd, 0)
        os.write(fd, json.dumps(record).encode())
        return True
    finally:
        os.close(fd)  # closing releases the lock


def _hold(path: pathlib.Path, need: dict, now: float, why: str) -> None:
    def change(record: dict) -> bool:
        if record.get("held") == why:
            return False
        record["held"] = why
        return True
    _update(path, need, now, change)


def _nudge(path: pathlib.Path, need: dict, now: float, where, line: str) -> None:
    """Count the nudge under the lock before typing (I4), then type outside it."""
    state = {"go": False}

    def change(record: dict) -> bool:
        if (record.get("count") or 0) >= LIMIT:
            record["held"] = "nudged 3 times"
            return True
        if now - (record.get("last") or 0) < INTERVAL:
            return False
        record["count"] = (record.get("count") or 0) + 1
        record["last"] = now
        record["held"] = ""
        state["go"] = True
        return True
    _update(path, need, now, change)
    if state["go"]:
        agterm.session_type(*where, line + "\n")


def run(features: list[dict], live: dict[str, dict], complete: bool, *, now=time.time) -> None:
    """Nudge, where it is due, the target of every answered planning need of the features."""
    for st in features:
        try:
            for need in st.get("needs") or []:
                if ((st.get("tasks") or {}).get(str(need.get("task"))) or {}).get("stage") == "closed":
                    continue
                t = now()
                ok, why = decide(st, need, live=live, complete=complete, screen=agterm.session_text, now=t)
                path = pathlib.Path(st["_dir"]) / flowy_waiters.DIR / f"nudge-{need['id']}.json"
                if ok:
                    _nudge(path, need, t, answers.target(st, need, live, complete), line_for(st["feature"], need["id"]))
                elif why:
                    _hold(path, need, t, why)
        except (OSError, KeyError, TypeError, ValueError):
            continue
