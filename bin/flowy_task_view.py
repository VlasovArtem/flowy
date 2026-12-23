"""The read-only data of a task page: header, stage mapping, log selection and --once text (ADR 0027: no scheduler).

Reads `state.json`, `tasks/<n>/cost/`, `.run/specs`, `.run/actions/*` and `0_plan.md`; writes nothing and calls no
`flowy-msg`. No Textual import: the page (tui/task_page.py) and `flowy-task-view --once` share this module."""
import functools
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
from dataclasses import dataclass

STAGES = ("plan", "implementation", "validate", "review", "pr-review", "pr-fixes")
LABELS = {"plan": "Plan", "implementation": "Implementation", "validate": "Validate", "review": "Review",
          "pr-review": "PR review", "pr-fixes": "PR fixes"}
# the one table: action kind -> stage of the page (every kind of the flow RESULTS table)
KIND_STAGE = {
    **dict.fromkeys(("branch", "tests", "red", "commit-tests", "implement", "commit"), "implementation"),
    **dict.fromkeys(("generate", "check", "gate", "ci", "fix"), "validate"),
    **dict.fromkeys(("review", "verify", "decider"), "review"),
    **dict.fromkeys(("ship", "final"), "pr-review"),
    "pr-fix": "pr-fixes",
}
AFTER_PR_FIX = ("fix", "generate", "check", "gate")  # these belong to PR fixes once a pr-fix ran in the attempt
PROGRESS_PHASES = ("branch", "tests", "red", "commit-tests", "implement", "generate", "check", "review", "ship",
                   "ci", "final")
STEP_PHASE = {
    "branch": "branch", "tests": "tests", "red": "red", "commit-tests": "commit-tests", "implement": "implement",
    "commit": "implement", "generate": "generate", "check": "check", "gate": "check", "fix": "check",
    "review": "review", "verify": "review", "decider": "review", "ship": "ship", "ci": "ci", "pr-fix": "ci",
    "final": "final",
}
MARK = "————"
TAIL = 200
PLACEHOLDER = "-"


def stage_of(kind):
    return KIND_STAGE.get(kind, kind)


@dataclass
class Action:
    id: str
    kind: str
    attempt: int
    stage: str
    started: float
    folder: pathlib.Path
    ended: bool

    @property
    def log(self):
        return self.folder / "output.log"


@dataclass
class View:
    fdir: pathlib.Path
    n: int
    state: dict
    error: str
    task: dict

    @property
    def task_dir(self):
        return self.fdir / "tasks" / str(self.n)


def _read_json(path):
    try:
        data = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def load(fdir, n):
    """The task's view of state.json; never raises: an unusable file gives an error text and an empty task."""
    fdir = pathlib.Path(fdir)
    path = fdir / "state.json"
    state, error = {}, ""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            state = data
        else:
            error = "state.json is not an object"
    except FileNotFoundError:
        error = "state.json missing"
    except (OSError, ValueError) as e:
        error = f"state.json unreadable: {str(e).splitlines()[0] if str(e) else type(e).__name__}"
    tasks = state.get("tasks")
    task = tasks.get(str(n)) if isinstance(tasks, dict) else None
    return View(fdir, int(n), state, error, task if isinstance(task, dict) else {})


def known(view):
    """False only when state.json is readable and has no such task."""
    tasks = view.state.get("tasks")
    return not (view.state and isinstance(tasks, dict) and str(view.n) not in tasks)


def active_flow(view):
    """The task's flow of the current attempt while the task is not closed (as flowy_events.active_flow)."""
    flow = view.task.get("flow")
    if isinstance(flow, dict) and flow.get("attempt") == view.task.get("attempt", 0) \
            and view.task.get("stage") != "closed":
        return flow
    return None


def open_need(view):
    needs = view.state.get("needs")
    for need in needs if isinstance(needs, list) else []:
        if not isinstance(need, dict) or "answer" in need or need.get("task") is None:
            continue
        if str(need["task"]) == str(view.n):
            return need
    return None


@functools.lru_cache(maxsize=1)
def _cost_module():
    spec = importlib.util.spec_from_file_location("flowy_cost_for_view", str(pathlib.Path(__file__).resolve().parent / "flowy-cost.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def cost(view):
    """`-` without cost files, `$1.50`, `~$1.50` when a file is unreadable (or the total could not be read)."""
    files = sorted((view.task_dir / "cost").glob("*.json"))
    if not files:
        return PLACEHOLDER
    approx = any(_read_json(p) is None for p in files)
    try:
        total = float(_cost_module().summarize(view.task_dir)["total"])
    except Exception:  # a cost that cannot be read is shown as a dash, never raised
        return PLACEHOLDER
    return f"{'~' if approx else ''}${total:.2f}"


def _open_entries(flow):
    """The well-formed entries of flow.open: objects with a string id."""
    entries = (flow or {}).get("open")
    return [e for e in entries if isinstance(e, dict) and isinstance(e.get("id"), str)] if isinstance(entries, list) else []


def _bad_open(flow):
    entries = flow.get("open")
    return entries is not None and (not isinstance(entries, list) or len(_open_entries(flow)) != len(entries))


def _text(value):
    return PLACEHOLDER if value is None or value == "" else str(value)


def header(view):
    """{stage, step, attempt, pr, need, cost, error} as display text; `-` for what is unknown."""
    task, flow = view.task, active_flow(view)
    h = dict.fromkeys(("stage", "step", "attempt", "pr", "need", "cost"), PLACEHOLDER)
    h["error"] = view.error
    if not task:
        h["error"] = h["error"] or f"task {view.n} not in state.json"
        return h
    if flow is not None and _bad_open(flow):
        h["error"] = h["error"] or "flow.open is malformed"
        return h
    h["stage"] = _text(task.get("stage"))
    h["attempt"] = _text(task.get("attempt"))
    h["pr"] = f"#{task['pr']}" if task.get("pr") not in (None, "") else PLACEHOLDER
    need = open_need(view)
    if need:
        h["need"] = f"{_text(need.get('id'))}: {need.get('text', '')}"
    h["cost"] = cost(view)
    if flow is None:
        h["error"] = h["error"] or "task has no flow"
    else:
        h["step"] = _text(flow.get("step"))
    return h


def progress(view):
    """(completed phases, total) of the flow, None when the step is unknown."""
    flow = active_flow(view)
    if flow is None:
        return None
    total = len(PROGRESS_PHASES)
    step = flow.get("step")
    if step == "done":
        return (total, total)
    if step == "start":
        return (0, total)
    if step in ("blocked", "failed"):
        step = (flow.get("before") or {}).get("step") if isinstance(flow.get("before"), dict) else None
    elif step == "waiting":
        step = (flow.get("continuation") or {}).get("kind") if isinstance(flow.get("continuation"), dict) else None
    phase = STEP_PHASE.get(step) if isinstance(step, str) else None
    return (PROGRESS_PHASES.index(phase), total) if phase else None


def _process_alive(folder):
    """True while the pid of proc.json lives and is no zombie (a pid probe: this module stays a plain reader)."""
    record = _read_json(folder / "proc.json")
    pid = record.get("pid") if record else None
    if type(pid) is not int or pid <= 1:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True
    try:
        state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True,
                               timeout=2, env=dict(os.environ, LC_ALL="C")).stdout.strip()
    except (OSError, subprocess.SubprocessError):
        return True
    return bool(state) and not state.startswith("Z")


def _ended(folder):
    """`exit` is there, or the wrapper is gone. A claimed action whose wrapper has not written proc.json yet is live."""
    if (folder / "exit").exists():
        return True
    if not (folder / "proc.json").exists():
        return not (folder / "claim.json").exists()
    return not _process_alive(folder)


def _started(folder):
    """Start time: proc.json started is a text, so claim.json mtime, then the folder's creation time."""
    try:
        return (folder / "claim.json").stat().st_mtime
    except OSError:
        pass
    try:
        st = folder.stat()
        return getattr(st, "st_birthtime", st.st_ctime)
    except OSError:
        return 0.0


def actions(view):
    """Every action folder of the task, in start order, with its page stage."""
    root = view.task_dir / ".run" / "actions"
    flow = active_flow(view) or {}
    flow_open = {a["id"]: a for a in _open_entries(flow)}
    flow_attempt = flow.get("attempt") if isinstance(flow.get("attempt"), int) else 0
    found = []
    try:
        folders = [p for p in root.iterdir() if p.is_dir()]
    except OSError:
        folders = []
    for folder in folders:
        spec = _read_json(view.task_dir / ".run" / "specs" / f"{folder.name}.json") or {}
        entry = flow_open.get(folder.name)
        kind = next((v for v in (spec.get("kind"), (entry or {}).get("kind")) if isinstance(v, str) and v), "unknown")
        attempt = next((v for v in (spec.get("attempt"), (entry or {}).get("attempt"))
                        if type(v) is int), flow_attempt if entry else 0)
        found.append(Action(folder.name, kind, attempt, stage_of(kind), _started(folder), folder, _ended(folder)))
    found.sort(key=lambda a: (a.started, a.id))
    seen_pr_fix = set()
    for a in found:
        if a.kind == "pr-fix":
            seen_pr_fix.add(a.attempt)
        elif a.kind in AFTER_PR_FIX and a.attempt in seen_pr_fix:
            a.stage = "pr-fixes"
    return found


def active_action(view, found=None):
    found = actions(view) if found is None else found
    by_id = {a.id: a for a in found}
    flow = active_flow(view) or {}
    for entry in _open_entries(flow):
        a = by_id.get(entry["id"])
        if a and not a.ended:
            return a
    return found[-1] if found else None


def active_stage(view):
    a = active_action(view)
    return a.stage if a else None


def _read_lines(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None


def _tail(out, lines):
    return out[-lines:] if lines > 0 else []


def stage_log(view, stage, lines=TAIL, follow=True):
    """The newest `lines` lines of the stage's logs (highest attempt, start order, delimited when several).
    Following, the active action's missing log is answered first; `follow=False` prints archived logs as they are."""
    if stage == "plan":
        out = _read_lines(view.task_dir / "0_plan.md")
        return "\n".join(_tail(out, lines)) if out is not None else "no log yet"
    found = actions(view)
    current = active_action(view, found)
    if follow and current is not None and current.stage == stage and not current.log.is_file():
        return "no log: action ended" if current.ended else "waiting for log"
    mine = [a for a in found if a.stage == stage]
    with_log = [a for a in mine if a.log.is_file()]
    if with_log:
        top = max(a.attempt for a in with_log)
        chosen = [a for a in with_log if a.attempt == top]
        out = []
        for a in chosen:
            if len(chosen) > 1:
                out.append(f"{MARK} {a.kind} {a.id} {MARK}")
            out.extend(_read_lines(a.log) or [])
        return "\n".join(_tail(out, lines))
    return "no log yet"


def journal(view, stage):
    """One row per action of the stage in start order: step, status, start, duration, cost, outcome, attempt (task 8)."""
    return []


def stage_facts(view, stage):
    """The (label, value) facts of one stage (task 8)."""
    return []


def once_text(fdir, n, lines=20):
    view = load(fdir, n)
    h = header(view)
    out = [f"{key}: {h[key]}" for key in ("stage", "step", "attempt", "pr", "need", "cost")]
    if h["error"]:
        out.append(f"error: {h['error']}")
    found = actions(view)
    for stage in STAGES:
        if stage != "plan" and any(a.stage == stage and a.log.is_file() for a in found):
            out.append(f"== {stage} ==")
            out.append(stage_log(view, stage, lines, follow=False))
    return "\n".join(out) + "\n"
