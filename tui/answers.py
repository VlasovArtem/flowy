"""Status of a planning answer on the board: recorded, picked up, or nobody waits (pure, no Textual)."""
from __future__ import annotations

import json
import os
import pathlib

import agterm as agterm_mod  # puts bin/ on sys.path
import flowy_schedule_inputs
import flowy_waiters

NOBODY = "recorded, nobody is waiting: "


def waiting(fdir: pathlib.Path, need: dict, st: dict, live: dict[str, dict] | None = None,
            complete: bool = True) -> bool:
    """Whether a live waiter covers the need's answer. `live` is the board's snapshot (None: unknown).

    A partial snapshot is unknown liveness, as for `wait --any`; a complete one leaves out exited sessions."""
    found = flowy_waiters.waiters(fdir)
    if not found:
        return False
    known = None if live is None or not complete else {k: v for k, v in live.items() if agterm_mod.is_live(v)}
    planners = flowy_schedule_inputs.live_planners(fdir, known)
    return any(flowy_waiters.covers(w, need, st, planners) for w in found)


def status(st: dict, need: dict, *, live: dict[str, dict] | None, complete: bool, agterm: bool,
           fdir: pathlib.Path) -> str | None:
    """`recorded`, `picked up` or `recorded, nobody is waiting: <next>` for an answered planning need, else None."""
    if not flowy_waiters.planning_need(need) or not need.get("answer"):
        return None
    if waiting(fdir, need, st, live, complete):
        return "recorded"
    if flowy_waiters.picked_up(fdir, need):
        return "picked up"
    feature = st.get("feature")
    if agterm:
        step = next_step(st, need, live=live or {}, complete=complete, fdir=fdir) if live else None
        if step:
            return NOBODY + step
        snap = live or {}
        to = need.get("to")
        asker_gone = not to or agterm_mod._target(to, snap, complete and live is not None) is None
        if asker_gone and not agterm_mod.tries_orchestrator(st, snap, complete and live is not None):
            return f"{NOBODY}run /flowy-feature {feature}"
    return f"{NOBODY}type `continue` in the session or run /flowy-feature {feature}"


def message(feature: str, nid: str, status: str | None, revived: tuple[bool, str] = (False, ""),
            waited_before: bool = False) -> str:
    """The board message after a planning answer was recorded."""
    head = f"{feature}: {nid} recorded"
    started, error = revived
    if waited_before or status in ("recorded", "picked up"):
        return f"{head}, but not started: {error}" if error else head
    if started:
        return f"{head}, nobody is waiting: started a new orchestrator"
    if error:
        return f"{head}, nobody is waiting: orchestrator not started: {error}"
    return f"{feature}: {nid} {status}" if status else head


def target(st: dict, need: dict, live: dict[str, dict], complete: bool) -> tuple[str, str | None, str | None] | None:
    """(session id, window, stored pane) the nudge goes to, or None when no candidate is live in the snapshot.

    The asker when it is a live plan-only session or the live coordinator of the need's task; else the recorded
    orchestrator when live (an old orchestrator that asked is not nudged); else the asker when live."""
    fdir = pathlib.Path(st["_dir"])

    def pick(address: str | None) -> tuple[str, str | None, str | None] | None:
        if not address:
            return None
        sid, _, pane = str(address).partition(":")
        info = agterm_mod.live_info(sid, live)
        if not agterm_mod.is_live(info):
            return None
        return info["id"], info.get("window"), pane or None

    asker = pick(need.get("to"))
    if asker:
        known = {k: v for k, v in live.items() if agterm_mod.is_live(v)}
        key = str(need["to"]).partition(":")[0].upper()
        info = agterm_mod.live_info(key, live)
        keys = {key, str(info["id"]).upper()}
        if any(s and str(s).upper() in keys for s in flowy_schedule_inputs.live_planners(fdir, known).values()):
            return asker
        tasks = st.get("tasks") if isinstance(st.get("tasks"), dict) else {}
        task = tasks.get(str(need.get("task"))) if need.get("task") is not None else None
        if isinstance(task, dict) and task.get("session") and str(task["session"]).partition(":")[0].upper() in keys:
            return asker
    orch = st.get("orchestrator") if isinstance(st.get("orchestrator"), dict) else {}
    if orch.get("session"):
        got = pick(f"{orch['session']}:{orch.get('pane') or ''}")
        if got:
            return got
    return asker


def nudge_record(fdir: pathlib.Path, need: dict) -> dict | None:
    """The nudge count file `{answered, count, last, held}` of this answer time, or None."""
    try:
        data = json.loads((pathlib.Path(fdir) / flowy_waiters.DIR / f"nudge-{need.get('id')}.json").read_text())
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(data, dict) or data.get("answered") != need.get("answered"):
        return None
    return data


def known_hold(info: dict | None) -> str:
    """Why a live session is certainly not typed into (from the snapshot alone), else ""."""
    info = info or {}
    status = info.get("status")
    if status == "active":
        return "session is busy"
    if status == "blocked":
        return "session asks something"
    if status not in (None, "idle", "completed"):
        return "agterm error"
    fg = info.get("foreground") or []
    if not fg or os.path.basename(str(fg[0])) != "claude":
        return "not a Claude session"
    return ""


def next_step(st: dict, need: dict, *, live: dict[str, dict], complete: bool, fdir: pathlib.Path) -> str | None:
    """What happens next under agterm when a live target exists (the nudge), else None."""
    where = target(st, need, live, complete)
    if where is None:
        return None
    feature = st.get("feature")
    cont = f"type `continue` in the session or run /flowy-feature {feature}"
    record = nudge_record(fdir, need) or {}
    if record.get("answered") != need.get("answered"):  # the record of an older answer
        record = {}
    exhausted = (record.get("count") or 0) >= 3 or record.get("held") == "nudged 3 times"
    if exhausted:  # exhaustion comes before any other reason
        return f"nudge held (nudged 3 times), {cont}"
    held = known_hold(agterm_mod.live_info(where[0], live)) or record.get("held")
    if held:
        text = f"nudge held ({held})"
        return f"{text}, {cont}" if held == "not a Claude session" else text
    return "nudging the session"
