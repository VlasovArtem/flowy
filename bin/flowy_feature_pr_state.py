"""What the feature PR should say and when bin/flowy-feature-pr has work to do (the early-feature-PR ADR)."""

SHIPPED = ("merged", "released")


def live_tasks(state: dict) -> list[dict]:
    return [t for t in (state.get("tasks") or {}).values() if t.get("stage") != "closed"]


def expected_issues(state: dict) -> str:
    """Comma list: the parent `issue`, then the sorted issues of the non-closed tasks."""
    issues = [int(state["issue"])] if state.get("issue") else []
    issues += sorted(int(t["issue"]) for t in live_tasks(state) if t.get("issue"))
    return ",".join(map(str, issues))


def needs_run(state: dict) -> bool:
    if not state.get("branch") or not state.get("github_repo") or state.get("stage") in ("released", "closed"):
        return False
    live = live_tasks(state)
    shipped = [t for t in live if t.get("stage") in SHIPPED]
    if not state.get("pr") and shipped:
        return True
    if live and len(shipped) == len(live):
        return state.get("pr_issues") != expected_issues(state)
    return bool(state.get("pr_issues")) and len(shipped) < len(live)
