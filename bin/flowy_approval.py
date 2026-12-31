"""AI plan approval checks (ADR 0073): the approver, grant, author, plan hash and round checks of `flowy-state approve`.

Stubs: the checks come with the implementation.
"""


def plan_sha(fdir) -> str:
    return ""


def away_refusal(fdir, st):
    return None


def ai_approve_refusal(fdir, st, by, token=None, sha=None, session=None):
    return "not implemented"


def round_cost_recorded(fdir, session) -> bool:
    return True


def round_costs_missing(fdir, st) -> list:
    return []


def round_limit(fdir) -> int:
    return 2


def failed_rounds(st) -> int:
    return 0
