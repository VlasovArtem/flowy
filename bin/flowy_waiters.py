"""Waiter records and pick-up records of `flowy-state wait` (ADR 0065). Stub: the code comes with the task."""


class Waiter:
    def release(self):
        return None


def register(fdir, kind, need, session):
    return Waiter()


def waiters(fdir):
    return []


def mark_read(fdir, need_id, answered):
    return None


def picked_up(fdir, need):
    return False


def planning_need(need):
    return False


def covers(waiter, need, state, planners):
    return False


def ancestors():
    return []


def alive(pid):
    return False
