"""Rule-based route of a plan approval (ADR 0074): `leader`, `plan_approver` or `developer`. Stubs: task 1 fills them in."""


def route(fdir, grant=None, budget=True):
    """(route, rules): the route of the plan in the feature folder and the names of the rules that fired."""
    return "", []


def listed(path, patterns) -> bool:
    """True when the repo-relative path matches one of the fnmatch patterns."""
    return False


def feature_cost(fdir):
    """(total usd, None) or (None, why): the cost of the feature."""
    return None, "not implemented"
