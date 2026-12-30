"""Status of a planning answer on the board: recorded, picked up, or nobody waits (pure, no Textual)."""
from __future__ import annotations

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
    """(session id, window, stored pane) the nudge goes to, or None (stub: not implemented)."""
    return None


def nudge_record(fdir: pathlib.Path, need: dict) -> dict | None:
    """The nudge count file of this answer time, or None (stub: not implemented)."""
    return None
