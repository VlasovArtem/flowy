"""Open add-task requests of a feature as the board shows them (pure logic, no Textual)."""
import agterm  # noqa: F401

ENDED = ("released", "closed")


def ended(st: dict) -> str:
    """Why the plan cannot change, or "" while the feature is not released or closed."""
    return ""


def open_add_requests(st: dict) -> list[dict]:
    """The open add-task requests, in recorded order."""
    return []


def request_state(st: dict, rid: str, live: dict, complete: bool) -> tuple[str, str | None]:
    """(state, session) of an open request: starting, planning, with orchestrator or not planned."""
    return ("not implemented", None)
