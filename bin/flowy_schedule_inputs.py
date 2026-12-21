"""Inputs of the scheduling rules that need a process: the workspace config and the task graph (ADR 0040).

`flowy-state claim-next` reads them before it takes the state lock.
"""


def config(fdir):
    """(runner, cap) of the feature's workspace; raises ValueError for an invalid planning.max_parallel_tasks."""
    return "model", 1  # stub


def graph(fdir, state):
    """(order, deps): the plan order of the task numbers and {n: [n]} of their dependencies."""
    return [], {}  # stub
