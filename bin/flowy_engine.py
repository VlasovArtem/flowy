"""The engine of an existing feature and of each of its tasks, from state.json only (ADR 0080).

Invariant: the workspace setting never changes an existing feature's engine.
"""

LAST_TICK_RELEASE = "<x.y.z>"


def feature_engine(state) -> str:
    return ""


def runner_of(state) -> str:
    return ""


def task_engine(state, n) -> str:
    return ""


def busy_task(fdir, state):
    return None
