"""Inputs of the scheduling rules that need a process: the workspace config and the task graph (ADR 0040).

`flowy-state claim-next` reads them before it takes the state lock; `flowy tick --task` uses the same functions.
"""
import os
import pathlib
import re
import subprocess
import sys

import flowy_schedule

BIN = pathlib.Path(__file__).resolve().parent


class InputError(Exception):
    """An input that cannot be read: the reason is for the user."""


def _one_line(text):
    return " ".join(str(text).split())


def _flowy(fdir, *args):
    """The `flowy` next to this script, run for the workspace the feature belongs to."""
    env = dict(os.environ, FLOWY_WS=pathlib.Path(fdir).resolve().parent.parent.name)
    return subprocess.run([str(BIN / "flowy"), *args], capture_output=True, text=True, env=env)


def config(fdir):
    """(runner, cap) of the feature's workspace.

    The cap is the effective one (1 unless the runtime is agterm). An invalid planning.max_parallel_tasks raises
    ValueError; a `flowy ws` that fails for another reason raises InputError."""
    runtime = _flowy(fdir, "runtime")
    runtime = runtime.stdout.strip() if not runtime.returncode else "harness"
    result = _flowy(fdir, "ws", "planning.runner")
    if result.returncode:
        if "planning.runner not set" not in result.stderr:
            raise InputError(f"planning.runner: {_one_line(result.stderr) or f'exit {result.returncode}'}")
        runner = "model"
    else:
        runner = result.stdout.strip()
    result = _flowy(fdir, "ws", flowy_schedule.CAP_KEY)
    value = None
    if result.returncode:
        if f"{flowy_schedule.CAP_KEY} not set" not in result.stderr:
            raise InputError(f"{flowy_schedule.CAP_KEY}: {_one_line(result.stderr) or f'exit {result.returncode}'}")
    else:
        value = result.stdout.strip()
        if re.fullmatch(r"-?\d+", value):
            value = int(value)
    return runner, flowy_schedule.parse_cap(value, runtime)


def graph(fdir, state):
    """(order, deps): the task numbers in plan order (the Tasks table first, then the rest) and {n: [n]}.

    Dependencies are those of the board: `depends` of the task in state, else 1_plan.md."""
    sys.path.append(str(BIN.parent / "tui"))
    import board_model
    try:
        plan = (pathlib.Path(fdir) / "1_plan.md").read_text(encoding="utf-8")
    except (OSError, ValueError):
        plan = ""
    tasks = state.get("tasks") or {}
    keys = [k for k in board_model.plan_tasks(plan) if k in tasks]
    keys += [k for k in sorted(tasks, key=board_model.task_order) if k not in keys]
    info = board_model.task_graph(state, plan)["tasks"]
    order = [int(k) for k in keys if str(k).isdigit()]
    deps = {int(k): [int(d) for d in info.get(k, {}).get("deps", []) if str(d).isdigit()]
            for k in keys if str(k).isdigit()}
    return order, deps
