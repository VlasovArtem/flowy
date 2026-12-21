"""Inputs of the scheduling rules (ADR 0040): the workspace config (runs `flowy`) and the task graph (files only).

`flowy-state claim-next` reads the config before it takes the state lock and the graph under it, from the state it
plans on. `claim-next` is the only caller for now; `flowy tick --task` joins it in a later task.
"""
import os
import pathlib
import re
import subprocess
import sys

import flowy_events
import flowy_schedule

BIN = pathlib.Path(__file__).resolve().parent


class InputError(Exception):
    """An input that cannot be read: the reason is for the user."""


def _flowy(fdir, *args):
    """The `flowy` next to this script, run for the workspace the feature belongs to."""
    env = dict(os.environ, FLOWY_WS=pathlib.Path(fdir).resolve().parent.parent.name)
    return subprocess.run([str(BIN / "flowy"), *args], capture_output=True, text=True, env=env)


def _setting(fdir, key):
    """`flowy ws <key>` stripped; None when the key is not set; InputError when flowy cannot answer."""
    result = _flowy(fdir, "ws", key)
    if not result.returncode:
        return result.stdout.strip()
    if f"{key} not set" in result.stderr:
        return None
    raise InputError(f"{key}: {flowy_events.one_line(result.stderr) or f'exit {result.returncode}'}")


def runner(fdir):
    """planning.runner of the feature's workspace (`model` when not set)."""
    return _setting(fdir, "planning.runner") or "model"


def cap(fdir):
    """The effective cap: 1 unless the runtime is agterm (any error of `flowy runtime` is `harness`), else
    planning.max_parallel_tasks. An invalid value raises ValueError; a `flowy ws` that fails raises InputError."""
    result = _flowy(fdir, "runtime")
    runtime = result.stdout.strip() if not result.returncode else "harness"
    value = _setting(fdir, flowy_schedule.CAP_KEY)
    if value is not None and re.fullmatch(r"-?\d+", value):
        value = int(value)
    return flowy_schedule.parse_cap(value, runtime)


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
