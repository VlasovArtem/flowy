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
import flowy_statefile  # noqa: E402

MIN_AGE = 5  # seconds an answer waits for its waiter before it is nudged
INTERVAL = 300  # seconds between two nudges of one answer
LIMIT = 3  # nudges per answer
HIDDEN = ("closed", "released")  # features whose answers nobody waits for any more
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


def line_for(st: dict, nid: str) -> str:
    """The fixed line; the command names the feature folder (a bare feature name is not a target outside a workspace)."""
    return agterm.nudge_line(st["feature"], nid, st["_dir"])


def _answered_ts(need: dict) -> float | None:
    try:
        return datetime.datetime.fromisoformat(str(need["answered"])).timestamp()
    except (KeyError, TypeError, ValueError):
        return None


def _decide(st: dict, need: dict, live: dict[str, dict], complete: bool, screen, now: float):
    """(type?, held reason, checked target). The target is the one whose screen was read: it is the one typed into."""
    nid = need.get("id")
    if not flowy_waiters.planning_need(need) or not need.get("answer") or not agterm.NEED_ID_RE.fullmatch(str(nid)):
        return False, "", None
    answered = _answered_ts(need)
    if answered is None or now - answered < MIN_AGE:
        return False, "", None
    fdir = pathlib.Path(st["_dir"])
    # ADR 0065: waiting first, picked up second (a waiter prints, marks read, then releases its record)
    if answers.waiting(fdir, need, st, live, complete) or flowy_waiters.picked_up(fdir, need):
        return False, "", None
    where = answers.target(st, need, live, complete)
    if where is None:
        return False, "", None
    if not complete:  # a failed window listing: the new owner may be live, so hold and look again
        return False, "agterm error", None
    record = answers.nudge_record(fdir, need) or {}
    if (record.get("count") or 0) >= LIMIT:  # nothing more is typed: no agterm call
        return False, "nudged 3 times", None
    if now - (record.get("last") or 0) < INTERVAL and not record.get("held"):
        return False, "", None
    why = answers.known_hold(agterm.live_info(where[0], live))
    if why:
        return False, why, None
    text = screen(*where)
    if text is None:
        return False, "agterm error", None
    if prompt_empty(text) is not True:
        return False, "unsent text or unknown prompt", None
    return True, "", where


def decide(st: dict, need: dict, *, live: dict[str, dict], complete: bool, screen, now: float) -> tuple[bool, str]:
    """(type?, held reason). `screen(sid, window, pane)` reads the pane's text, or None. The cheap checks come first."""
    ok, why, _ = _decide(st, need, live, complete, screen, now)
    return ok, why


def _still_open(st: dict, need: dict) -> bool:
    """Whether state.json still has this very answer (time and generation) open and unread: checked under the lock."""
    fdir = pathlib.Path(st["_dir"])
    try:
        fresh = flowy_statefile.load(fdir)
    except (OSError, ValueError, RecursionError):
        return False
    if not isinstance(fresh, dict) or fresh.get("stage") in HIDDEN:
        return False
    tasks = fresh.get("tasks") if isinstance(fresh.get("tasks"), dict) else {}
    for n in fresh.get("needs") or []:
        if not isinstance(n, dict) or n.get("id") != need.get("id"):
            continue
        if (tasks.get(str(n.get("task"))) or {}).get("stage") == "closed":
            return False
        return (bool(n.get("answer")) and n.get("answered") == need.get("answered")
                and n.get("answer_gen") == need.get("answer_gen") and not flowy_waiters.picked_up(fdir, n))
    return False


def _update(st: dict, path: pathlib.Path, need: dict, change) -> bool:
    """Run `change(record) -> bool` on the count record under a stable lock; the record is written whole to a
    temporary file and renamed over the old one when it returns True. Nothing runs for an answer that is no longer
    the open one in state.json, or older than the record. Returns whether `change` ran and wrote."""
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = os.open(path.with_name("." + path.name + ".lock"), os.O_CREAT | os.O_RDWR, 0o644)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not _still_open(st, need):
            return False
        try:
            record = json.loads(path.read_text())
        except (OSError, ValueError, RecursionError):
            record = None
        mine = str(need.get("answered"))
        if isinstance(record, dict) and record.get("answered") is not None:
            if record["answered"] != need.get("answered") and str(record["answered"]) > mine:
                return False  # a delayed board never replaces the count of a newer answer
        if not isinstance(record, dict) or record.get("answered") != need.get("answered"):
            record = {"answered": need.get("answered"), "count": 0, "last": 0, "held": ""}
        if not change(record):
            return False
        agterm.write_record(path, record)
        return True
    finally:
        os.close(lock)  # closing releases the lock


def _hold(st: dict, path: pathlib.Path, need: dict, why: str) -> None:
    def change(record: dict) -> bool:
        if record.get("held") == why or (record.get("count") or 0) >= LIMIT and why != "nudged 3 times":
            return False
        record["held"] = why
        return True
    _update(st, path, need, change)


def _nudge(st: dict, path: pathlib.Path, need: dict, now: float, where, line: str) -> None:
    """Count the nudge under the lock before typing (I4), then type outside it, into the checked pane."""
    state = {"go": False}

    def change(record: dict) -> bool:
        if (record.get("count") or 0) >= LIMIT:
            if record.get("held") == "nudged 3 times":
                return False
            record["held"] = "nudged 3 times"
            return True
        if now - (record.get("last") or 0) < INTERVAL:
            if not record.get("held"):
                return False
            record["held"] = ""  # nothing holds it: it is only waiting for its interval
            return True
        record["count"] = (record.get("count") or 0) + 1
        record["last"] = now
        record["held"] = ""
        state["go"] = True
        return True
    _update(st, path, need, change)
    if state["go"]:
        agterm.session_type(*where, line + "\n")


def run(features: list[dict], live: dict[str, dict], complete: bool, *, now=time.time) -> None:
    """Nudge, where it is due, the target of every answered planning need of the features."""
    for st in features:
        if st.get("stage") in HIDDEN:
            continue
        for need in st.get("needs") or []:
            try:
                if ((st.get("tasks") or {}).get(str(need.get("task"))) or {}).get("stage") == "closed":
                    continue
                t = now()
                ok, why, where = _decide(st, need, live, complete, agterm.session_text, t)
                path = pathlib.Path(st["_dir"]) / flowy_waiters.DIR / f"nudge-{need['id']}.json"
                if ok:
                    _nudge(st, path, need, t, where, line_for(st, need["id"]))
                elif why:
                    _hold(st, path, need, why)
            except Exception:  # one bad need or feature never stops the others
                continue
