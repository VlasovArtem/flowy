"""flowy lead: what the run does after a merge into the base branch (docs/leader.md, task 7 of 873).

Stubs: the tests of task 7 are written first; the code follows. Results are `{ok, reason?, ...}` dicts."""
import flowy_cleanup  # noqa: F401
import flowy_commands  # noqa: F401

NOT_IMPLEMENTED = "not implemented"


def base_ci(gh, repo, sha):
    """(status, detail): passed | failed (detail names the check) | pending | none | unknown."""
    return "unknown", NOT_IMPLEMENTED


def close_issues(gh, repo, feature_state):
    return {"ok": False, "reason": NOT_IMPLEMENTED}


def recorded_sessions(fdir, issue_state):
    return []


def close_sessions(ids, close):
    return {"ok": False, "reason": NOT_IMPLEMENTED}


def cleanup(fdir):
    return {"ok": False, "reason": NOT_IMPLEMENTED}
