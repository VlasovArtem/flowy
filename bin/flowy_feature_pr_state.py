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
    if state.get("pr") and len(shipped) < len(live):
        # keeps the checklist and status current, and catches an early merge until its need exists
        nid = f"feature-pr-merged-{state['pr']}"
        return not any(n.get("id") == nid for n in state.get("needs") or [] if isinstance(n, dict))
    return False


def signature(state: dict) -> str:
    """A stable string of the task state that decides a feature-pr request (not pr/pr_issues/needs: the helper writes those)."""
    import json
    tasks = state.get("tasks") or {}
    rows = [[str(n), t.get("stage"), t.get("issue")] for n, t in sorted(tasks.items(), key=lambda kv: str(kv[0]))]
    return json.dumps([state.get("issue"), state.get("stage"), rows])
