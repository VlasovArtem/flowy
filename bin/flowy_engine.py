"""The engine of an existing feature and of each of its tasks, from state.json only (ADR 0082).

Invariant: the workspace setting never changes an existing feature's engine.
"""
import pathlib
import sys

_BIN = str(pathlib.Path(__file__).resolve().parent)
if _BIN not in sys.path:
    sys.path.insert(0, _BIN)

import flowy_actions  # noqa: E402
import flowy_events  # noqa: E402
import flowy_schedule  # noqa: E402

LAST_TICK_RELEASE = "0.19.0"
MOVABLE = ("todo", "merged", "released", "closed")


def feature_engine(state) -> str:
    """`coordinator` or `tick` when the state stores that, else `model`."""
    value = state.get("engine") if isinstance(state, dict) else None
    return value if value in ("coordinator", "tick") else "model"


def tick_refusal(fdir, n=None) -> str:
    """One line naming the `engine coordinator` command and the last release with the tick."""
    who = f"task {n} runs" if n is not None else "this feature runs"
    folder = fdir if fdir else "<F>"
    return (f"{who} on the tick, which flowy {LAST_TICK_RELEASE} was the last to have: move the feature with "
            f"`flowy-state {folder} engine coordinator` when it is idle, finish it with flowy {LAST_TICK_RELEASE}, or close it")


def runner_of(state) -> str:
    """The `runner` argument of flowy_schedule: `tick` for a stored-tick feature, else `model`."""
    return "tick" if feature_engine(state) == "tick" else "model"


def task_engine(state, n) -> str:
    if feature_engine(state) == "coordinator":
        return "coordinator"
    task = ((state.get("tasks") or {}).get(str(n)) or {}) if isinstance(state, dict) else {}
    if not isinstance(task, dict):
        task = {}
    return "tick" if flowy_schedule.tick_owned(task, runner_of(state)) else "model"


def busy_task(fdir, state):
    """The first task (plan order) that is not movable, as (n, reason), else None."""
    import flowy_schedule_inputs
    tasks = state.get("tasks") or {}
    try:
        order = [str(n) for n in flowy_schedule_inputs.graph(fdir, state)[0]]
    except Exception:  # noqa: BLE001 - an unreadable plan falls back to sorted keys
        order = []
    order += [k for k in sorted(tasks) if k not in order]
    for n in order:
        task = tasks.get(n)
        if not isinstance(task, dict):
            continue
        stage = task.get("stage")
        if stage not in MOVABLE:
            return n, str(stage)
        if flowy_schedule.open_claim(task, "tick"):  # whatever the engine: a claim of an older feature counts
            return n, "claimed"
        flow = flowy_events.active_flow(task)
        if flow and flow.get("step") not in flowy_events.ENDED_STEPS:
            return n, f"flow {flow.get('step')}"
        if flowy_actions.alive(pathlib.Path(fdir) / "tasks" / n):
            return n, "action running"
    return None
