"""Scheduling rules of a feature's tick tasks (ADR 0040): decisions from plain data, no I/O."""


def is_tick_task(task, runner):
    return False


def open_claim(task, runner):
    return None


def running(tasks, runner, live):
    return []


def parse_cap(value, runtime):
    raise NotImplementedError("parse_cap")


def plan(state, order, deps, runner, cap, live, auto=True):
    return {"picks": [], "close": [], "refuse": [], "waiting": {}}
