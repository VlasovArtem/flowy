"""What the feature PR should say and when bin/flowy-feature-pr has work to do."""


def expected_issues(state: dict) -> str:
    """Comma list: the parent `issue`, then the sorted issues of the non-closed tasks."""
    return ""


def needs_run(state: dict) -> bool:
    return False
