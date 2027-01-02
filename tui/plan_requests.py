"""Open add-task and revise-plan requests as the board shows them: which are open, who plans them, and the ended-feature warning."""
from __future__ import annotations

import json
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
if str(ROOT / "bin") not in sys.path:
    sys.path.insert(0, str(ROOT / "bin"))

import flowy_statefile  # noqa: E402
import agterm  # noqa: E402

ENDED = ("released", "closed")


def ended(st: dict) -> str:
    """The warning for a feature whose plan cannot change, else ""."""
    stage = st.get("stage")
    return f"feature is {stage}: its plan cannot change" if stage in ENDED else ""


def ended_now(st: dict) -> str:
    """The warning for the stage state.json has now; st's own stage when it cannot be read."""
    try:
        stage = flowy_statefile.load(pathlib.Path(st["_dir"])).get("stage")
    except (OSError, ValueError, AttributeError):
        return ended(st)
    return f"feature is {stage}: its plan cannot change" if stage in ENDED else ""


def open_plan_requests(st: dict) -> list[dict]:
    """The open add-task and revise-plan requests with a usable id and payload, in recorded order."""
    requests = st.get("requests")
    if not isinstance(requests, list):
        return []
    return [r for r in requests
            if isinstance(r, dict) and r.get("kind") in ("add-task", "revise-plan") and r.get("status") == "open"
            and isinstance(r.get("id"), str) and re.fullmatch(r"r[0-9]+", r["id"])
            and isinstance(r.get("payload"), dict)]


def request_summary(request: dict) -> tuple[str, str]:
    """(title, body) of a request row: an add-task's title and what, a revise-plan's fixed title and text."""
    payload = request.get("payload")
    payload = payload if isinstance(payload, dict) else {}
    if request.get("kind") == "revise-plan":
        return "revise plan", str(payload.get("text") or "")
    return " ".join(str(payload.get("title") or "").split()), str(payload.get("what") or "")


def request_state(st: dict, rid: str, live: dict, complete: bool) -> tuple[str, str | None]:
    """(state, session) of request rid: starting, planning, with orchestrator or not planned."""
    # same liveness rule as agterm._planner_running
    read = agterm.planner_marker(pathlib.Path(st["_dir"]) / ".run" / f"plan-{rid}.session")
    if read:
        text, recent = read
        if text == "pending":
            if recent:
                return "starting", None
        elif agterm.ADDRESS_RE.fullmatch(text) and agterm._target(text, live, complete, recent):
            return "planning", text.partition(":")[0]
    if not agterm.coordinator_feature(st) and agterm.tries_orchestrator(st, live, complete):
        return "with orchestrator", st["orchestrator"]["session"]
    return "not planned", None
