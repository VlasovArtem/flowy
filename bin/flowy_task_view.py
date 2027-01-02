"""The read-only data of a task page: header, stage mapping, log selection and --once text (ADR 0027: no scheduler).

Reads `state.json`, `tasks/<n>/cost/`, `.run/specs`, `.run/actions/*` and `0_plan.md`; writes nothing and calls no
`flowy-msg`. No Textual import: the page (tui/task_page.py) and `flowy-task-view --once` share this module."""
import datetime
import functools
import importlib.util
import json
import os
import pathlib
import re
import subprocess
import sys
import time
from dataclasses import dataclass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flowy_engine  # noqa: E402
import flowy_statefile  # noqa: E402

STAGES = ("plan", "implementation", "validate", "review", "fix", "pr-review", "pr-fixes", "merged")
LABELS = {"plan": "Plan", "implementation": "Implementation", "validate": "Validate", "review": "Review",
          "fix": "Fix", "pr-review": "PR review", "pr-fixes": "PR fixes", "merged": "Merged"}
# the one table: action kind -> stage of the page (every kind of the flow RESULTS table)
KIND_STAGE = {
    **dict.fromkeys(("branch", "tests", "red", "commit-tests", "implement", "commit"), "implementation"),
    **dict.fromkeys(("generate", "check", "gate", "visual", "ci", "fix"), "validate"),
    **dict.fromkeys(("review", "verify", "decider"), "review"),
    **dict.fromkeys(("ship", "merge-base", "signoff", "final"), "pr-review"),
    "pr-fix": "pr-fixes",
}
AFTER_PR_FIX = ("fix", "generate", "check", "gate")  # these belong to PR fixes once a pr-fix ran in the attempt
PROGRESS_PHASES = ("branch", "tests", "red", "commit-tests", "implement", "generate", "check", "review", "fix",
                   "ship", "ci", "final", "pr-review", "pr-fixes", "merged")
STEP_PHASE = {
    "branch": "branch", "tests": "tests", "red": "red", "commit-tests": "commit-tests", "implement": "implement",
    "commit": "implement", "visual": "check", "generate": "generate", "check": "check", "gate": "check", "fix": "fix",
    "review": "review", "verify": "review", "decider": "review", "ship": "ship", "merge-base": "ship", "ci": "ci", "pr-fix": "pr-fixes",
    "final": "final", "signoff": "final", "pr-review": "pr-review", "pr-fixes": "pr-fixes", "merged": "merged",
}
MARK = "————"
TAIL = 200
PLACEHOLDER = "-"


def stage_of(kind, source=None):
    """The page stage of an action kind; a `fix` whose source is a review is the Fix stage (else Validate)."""
    if kind == "fix" and source in ("review", "signoff"):
        return "fix"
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
        data = flowy_statefile.load(fdir)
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
    mine = []
    for need in needs if isinstance(needs, list) else []:
        if not isinstance(need, dict) or "answer" in need or need.get("task") is None:
            continue
        if str(need["task"]) == str(view.n):
            mine.append(need)
    for need in mine:  # a question of the tick scheduler is the one the page can answer
        if str(need.get("id", "")).startswith(("tq-", "dep-")):
            return need
    return mine[0] if mine else None


VISUAL_ANSWERS = ("Approve", "Request changes", "Accept as is")
NOTE_ANSWERS = VISUAL_ANSWERS[1:]


class VisualRow(dict):
    """An image row; `root` is the task folder its path must stay under (not part of the dict's items)."""
    def __init__(self, items, root=None):
        super().__init__(items)
        self.root = root


_IMG_RE = re.compile(r"!\[[^\]]*\]\(<?([^)>]+?)>?\)")


def visual_images(task_dir):
    """[{name, path, exists}] of the side-by-side images linked in visual.md (existence is checked here)."""
    task_dir = pathlib.Path(task_dir)
    try:
        text = (task_dir / "visual.md").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    rows, name = [], None
    for line in text.splitlines():
        if line.startswith("## "):
            name = line[3:].strip()
            continue
        for target in _IMG_RE.findall(line):
            if not target.endswith("side-by-side.png"):
                continue
            path = os.path.abspath(task_dir / target)
            exists = False
            try:
                p = pathlib.Path(path)
                exists = (p.suffix == ".png" and p.is_file()
                          and p.resolve().is_relative_to(task_dir.resolve()))
            except (OSError, ValueError, RuntimeError):
                exists = False
            rows.append(VisualRow({"name": name or pathlib.Path(path).parent.name, "path": path, "exists": exists}, os.path.abspath(task_dir)))
    return rows


def visual_lines(task_dir):
    """One line per image of visual.md: `<name>: <path>` or `<name>: missing <path>`."""
    task_dir = pathlib.Path(task_dir)
    if not (task_dir / "visual.md").is_file():
        return [f"missing {task_dir / 'visual.md'}"]
    rows = visual_images(task_dir)
    if not rows:
        return [f"no images in {task_dir / 'visual.md'}"]
    return [f"{r['name']}: {'' if r['exists'] else 'missing '}{r['path']}" for r in rows]


def need_panel(view):
    """{id, kind, text, options, since} of the open need of the task, else None. The text is data, never cut."""
    need = open_need(view)
    if not need:
        return None
    options = need.get("options")
    panel = {"id": _text(need.get("id")), "kind": _text(need.get("kind") or "question"),
             "text": str(need.get("text", "")),
             "options": [str(o) for o in options] if isinstance(options, list) else [],
             "since": _text(need.get("since"))}
    if need.get("kind") == "visual-ok":
        panel["options"] = list(VISUAL_ANSWERS)
        panel["images"] = visual_lines(view.task_dir)
    return panel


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
    tin = tout = usable = 0
    unpriced = False
    for path in files:
        rec = _read_json(path)
        if not rec:
            continue
        try:
            _, i, o, u = _rec_cost(rec)
        except (TypeError, ValueError, AttributeError, KeyError, OverflowError):
            approx = True  # a file with no usable numbers is skipped, the total is partial
            continue
        usable += 1
        tin, tout, unpriced = tin + i, tout + o, unpriced or u
    if not usable:
        return PLACEHOLDER
    return f"{'~' if approx else ''}{_cost_text(total, tin, tout, unpriced)}"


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


def _flow_step(flow):
    """The step the flow works on: a blocked/failed flow gives the step before, a waiting one its continuation."""
    step = flow.get("step")
    if step in ("blocked", "failed"):
        before = flow.get("before")
        return before.get("step") if isinstance(before, dict) else None
    if step == "waiting":
        cont = flow.get("continuation")
        return cont.get("kind") if isinstance(cont, dict) else None
    return step


def _reached(view, flow):
    """The highest progress phase index the attempt reached: its actions, and the PR review / PR round floors."""
    attempt = flow.get("attempt")
    at = -1
    for a in actions(view):
        phase = STEP_PHASE.get(a.kind)
        if a.attempt == attempt and phase:
            at = max(at, PROGRESS_PHASES.index(phase))
    if view.task.get("stage") == "pr-review":
        at = max(at, PROGRESS_PHASES.index("pr-review"))
    if flow.get("pr_round"):
        at = max(at, PROGRESS_PHASES.index("pr-fixes"))
    return at


def progress(view):
    """(completed phases, total) of the flow, None when the step is unknown; the bar never goes backwards: it is the
    highest phase reached (a fix returns the flow to check or review). Done is complete only once merged."""
    flow = active_flow(view)
    if flow is None:
        return None
    total = len(PROGRESS_PHASES)
    step = flow.get("step")
    if finished(view):
        return (total, total)
    if step == "start":
        return (0, total)
    if step == "done":
        if view.task.get("stage") == "pr-review":
            return (max(_reached(view, flow), PROGRESS_PHASES.index("pr-review")), total)
        return (total, total)
    step = _flow_step(flow)
    phase = STEP_PHASE.get(step) if isinstance(step, str) else None
    if phase == "merged":
        return (total, total)
    if not phase:
        return None
    return (max(PROGRESS_PHASES.index(phase), _reached(view, flow)), total)


def lifecycle(view):
    """The session status of the task: active, blocked, waiting (PR opened) or done (merged)."""
    task = view.task
    if finished(view):
        return "done"
    flow = active_flow(view) or {}
    if flow.get("step") in ("blocked", "failed") or open_need(view) is not None:
        return "blocked"
    if task.get("stage") == "pr-review" and flow.get("step", "done") == "done":
        return "waiting"
    return "active"


def colour(view):
    """The colour word of the task status (`task_status`): blue, yellow, red, green or `default`."""
    return task_status(view)[1]


REVIEW_STAGES = ("pr-review", "testing", "release-ready")
STOPPED_STAGES = ("blocked", "failed", "stalled")


def task_status(view):
    """(label, colour) of the task: the AC-1 table, first match wins."""
    task = view.task
    stage = task.get("stage")
    if stage in ("merged", "released", "closed"):
        return "Completed", "blue"
    flow = active_flow(view)
    step = flow.get("step") if flow else None
    if flow and flow.get("paused") is True:
        return "Paused", "yellow"
    if step in ("blocked", "failed") or (step in (None, "done") and stage in STOPPED_STAGES):
        return "Blocked", "red"
    if step == "waiting" or open_need(view) is not None:
        return "Waiting for response", "yellow"
    if flow and step == "done" and stage in REVIEW_STAGES:
        return "Waiting for review", "yellow"
    if flow and step != "done":
        return "Running", "green"
    return "Not started", "default"


def _model_task(view):
    """True for a task the page does not control: it is run from the board (the model engine)."""
    task = view.task
    engine, runner = view.state.get("engine"), task.get("runner")
    if flowy_engine.task_engine(view.state, view.n) in ("coordinator", "tick"):
        return False
    if runner is None and engine != "model" and not task.get("attempt"):
        return False  # not started: the status rules apply
    return runner == "model" or not isinstance(task.get("flow"), dict)


def controls(view):
    """{"pause": bool, "start": bool, "why": str}: which controls the page enables."""
    if _model_task(view):
        return {"pause": False, "start": False, "why": f"task {view.n} is controlled from the board"}
    label = task_status(view)[0]
    return {"pause": label == "Running", "start": label in ("Paused", "Blocked", "Waiting for response"), "why": ""}


def start_choice(view):
    """What Start does: `retry` (a stopped flow), `answer` (an open need), `engine` (a waiting flow) or `nothing`."""
    flow = active_flow(view)
    step = flow.get("step") if flow else None
    if step in ("blocked", "failed"):
        return "retry"
    if task_status(view)[0] == "Blocked":
        return "nothing"
    if open_need(view) is not None:
        return "answer"
    if step == "waiting":
        return "engine"
    return "nothing"


def _current_stage(view, found):
    """The stage the task is in, from the flow step; None when unknown."""
    if finished(view):
        return "merged"
    flow = active_flow(view)
    if flow is None:
        return None
    step = _flow_step(flow)
    if step == "done" or step is None:
        if view.task.get("stage") == "pr-review":
            return "pr-review"
        return found[-1].stage if found else None
    if step in AFTER_PR_FIX and flow.get("pr_round") and step != "fix":
        return "pr-fixes"
    if step == "fix":
        fixes = [a for a in found if a.kind == "fix"]
        return fixes[-1].stage if fixes else "fix"
    if step in STAGES:
        return step
    if step == "pr-fix":
        return "pr-fixes"
    return KIND_STAGE.get(step)


def strip(view):
    """[(stage, mark)] over STAGES: `✓` done, `●` active, `–` skipped, `·` pending."""
    if not view.task:
        return []
    found = actions(view)
    cur = _current_stage(view, found)
    at = STAGES.index(cur) if cur in STAGES else None
    out = []
    for i, stage in enumerate(STAGES):
        if at is None or i > at:
            mark = "·"
        elif i == at:
            mark = "✓" if finished(view) else "●"
        elif (stage == "fix" and not any(a.stage == "fix" for a in found)) \
                or (stage == "pr-fixes" and not any(a.kind == "pr-fix" for a in found)):
            mark = "–"
        else:
            mark = "✓"
        out.append((stage, mark))
    return out


def elapsed(view):
    """The task's elapsed time since task.run.started: `14m`, `2h05m`, `1d03h`; `-` when unknown."""
    run = view.task.get("run")
    started = run.get("started") if isinstance(run, dict) else None
    ends = finished(view) or view.task.get("stage") == "closed"
    first = [a.started for a in actions(view) if a.started > 0] if finished(view) else []
    try:
        start = float(started) if isinstance(started, (int, float)) else datetime.datetime.fromisoformat(str(started)).timestamp()
    except (TypeError, ValueError, OverflowError, OSError):
        start = None
    if first:  # a finished task counts from the first start of any attempt, or the run start when earlier
        start = min(first) if start is None else min(start, min(first))
    if start is None:
        return PLACEHOLDER
    now = time.time()
    if ends:  # the clock stops at the end of the task
        try:
            end = datetime.datetime.fromisoformat(str(view.task.get("updated"))).timestamp()
            now = end if end >= start else now
        except (TypeError, ValueError, OverflowError, OSError):
            pass
    minutes = max(0, int(now - start)) // 60
    if minutes < 60:
        return f"{minutes}m"
    hours, mins = divmod(minutes, 60)
    if hours < 24:
        return f"{hours}h{mins:02d}m"
    return f"{hours // 24}d{hours % 24:02d}h"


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
        source = spec.get("source") if isinstance(spec.get("source"), str) else None
        found.append(Action(folder.name, kind, attempt, stage_of(kind, source), _started(folder), folder,
                            _ended(folder)))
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
    if finished(view):
        return "merged"
    a = active_action(view)
    return a.stage if a else None


def _read_lines(path):
    try:
        return path.read_text(encoding="utf-8", errors="replace").splitlines()  # statefile-ok: any text file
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


STATUS_BAD = ("failed",)


def _duration(seconds):
    seconds = int(seconds)
    return f"{seconds // 60}m{seconds % 60:02d}s"


def _result(a):
    """result.json of an action as (type, data); (None, {}) when missing or malformed."""
    rec = _read_json(a.folder / "result.json")
    if not rec or not isinstance(rec.get("type"), str):
        return None, {}
    data = rec.get("data")
    return rec["type"], data if isinstance(data, dict) else {}


def _exit_code(a):
    try:
        return int((a.folder / "exit").read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None


def _status(a, rtype):
    """running|ok|failed|blocked|?: from the kind-specific result; a missing result is `?` unless the exit failed."""
    if not a.ended:
        return "running"
    if rtype in ("blocked", "question"):
        return "blocked"
    if rtype in ("agent-exited", "step-failed", "red-invalid", "checks-failed", "ci-failed") \
            or (rtype and rtype.endswith("failed")):
        return "failed"
    if rtype is None:
        code = _exit_code(a)
        return "failed" if code not in (None, 0) else "?"
    if rtype == "red-unjudged":
        return "?"
    return "ok"


def _spawn(a):
    spawn = (_read_json(a.folder / "claim.json") or {}).get("spawn")
    return spawn if isinstance(spawn, str) and spawn else None


COST_TOKENS = ("input", "cache_read", "cache_write_5m", "cache_write_1h")
FALLBACK_SCRIPT_KINDS = ("branch", "red", "commit-tests", "commit", "visual", "generate", "check", "gate", "ship", "merge-base", "ci", "signoff", "final")


@functools.lru_cache(maxsize=1)
def _script_kinds():
    """The kinds that run no model (flowy_tick_spec.SCRIPT_KINDS); the literal tuple when it cannot be imported."""
    try:
        kinds = importlib.import_module("flowy_tick_spec").SCRIPT_KINDS
        return tuple(kinds)
    except Exception:  # noqa: BLE001 - the view stays a plain reader
        return FALLBACK_SCRIPT_KINDS


def _count(m, key):
    v = m.get(key, 0)
    if type(v) is not int:
        raise ValueError(f"{key} is not an int")
    return v


def _has_number(m, keys):
    return any(type(m.get(k)) is int for k in keys)


def _rec_cost(rec):
    """(usd, input tokens, output tokens, unpriced) of one cost file; tokens count only the models without a price."""
    models = rec.get("models")
    if not isinstance(models, dict):
        return float(rec["usd"]), 0, 0, False
    usd, tin, tout, unpriced, usable = 0.0, 0, 0, False, False
    for m in models.values():
        if not isinstance(m, dict):
            raise ValueError("model is not an object")
        if m.get("usd") is None:
            unpriced = True
            tin += sum(_count(m, k) for k in COST_TOKENS)
            tout += _count(m, "output")
            usable = usable or _has_number(m, COST_TOKENS + ("output",))
        else:
            usd += float(m["usd"])
            usable = True
    if not usable:
        raise ValueError("no usable numbers")
    return usd, tin, tout, unpriced


def _tokens(n):
    """A token count: as is under 1000, else `<n>k` rounded half up."""
    return str(n) if n < 1000 else f"{(n + 500) // 1000}k"


def _cost_text(usd, tin, tout, unpriced):
    if not unpriced or tin + tout == 0:
        return f"${usd:.2f}"
    sub = f"sub {_tokens(tin)} in / {_tokens(tout)} out"
    return sub if usd == 0 else f"${usd:.2f} + {sub}"


def _action_cost(view, a):
    """`$0.12` of the cost files of the action: claim.json `spawn` is the cost file's `spawn` (claude) or its name
    (codex, agy); the session.json `session_id` is the older link. `$0.00` for a step that runs no model, `-` when
    unknown."""
    if a.kind in _script_kinds():
        return "$0.00"
    spawn = _spawn(a)
    session = (_read_json(a.folder / "session.json") or {}).get("session_id")
    session = session if isinstance(session, str) and session else None
    if not spawn and not session:
        return PLACEHOLDER
    total, tin, tout, unpriced, found = 0.0, 0, 0, False, False
    for path in sorted((view.task_dir / "cost").glob("*.json")):
        rec = _read_json(path)
        if not rec:
            continue
        if not ((spawn and (rec.get("spawn") == spawn or path.stem == spawn))
                or (session and rec.get("session_id") == session)):
            continue
        try:
            usd, i, o, u = _rec_cost(rec)
        except (TypeError, ValueError, AttributeError, KeyError, OverflowError):
            return PLACEHOLDER
        total, tin, tout, unpriced, found = total + usd, tin + i, tout + o, unpriced or u, True
    return _cost_text(total, tin, tout, unpriced) if found else PLACEHOLDER


def _severities(findings):
    counts = {}
    for f in findings if isinstance(findings, list) else []:
        sev = f.get("severity") if isinstance(f, dict) else None
        counts[str(sev or "?")] = counts.get(str(sev or "?"), 0) + 1
    return counts


def _outcome(rtype, data):
    if rtype is None:
        return PLACEHOLDER
    failed = data.get("failed")
    if isinstance(failed, list) and failed:
        text = f"{', '.join(map(str, failed))} failed"
        return f"{text}: {data['sig']}" if isinstance(data.get("sig"), str) and data["sig"] else text
    if rtype == "fixed" and isinstance(data.get("unresolved"), list):
        return f"fixed, {len(data['unresolved'])} unresolved" if data["unresolved"] else "fixed"
    if "findings" in data:
        counts = _severities(data["findings"])
        return ", ".join(f"{n} {sev}" for sev, n in counts.items()) if counts else "no findings"
    if isinstance(data.get("pr"), (int, str)) and data["pr"] != "":
        return f"PR #{data['pr']}"
    for key in ("text", "result"):
        if isinstance(data.get(key), str) and data[key]:
            return data[key]
    return rtype


def _step_name(a, spec):
    """The kind and the name of the action; a script check carries its name in argv after `--name`."""
    name = spec.get("name") if isinstance(spec.get("name"), str) else None
    argv = spec.get("argv")
    if (not name or name == a.kind) and isinstance(argv, list) and "--name" in argv:
        i = argv.index("--name")
        name = argv[i + 1] if i + 1 < len(argv) and isinstance(argv[i + 1], str) else None
    if not name or name == a.kind or name.startswith(f"{a.kind} "):
        return name if name and name != a.kind else a.kind
    return f"{a.kind} {name}"


def journal(view, stage):
    """One row per action of the stage, grouped by attempt, then in start order: step, status, start, duration, cost,
    outcome, attempt. Built from the action files only; a missing or half written file gives `-` (task 8)."""
    rows = []
    for a in sorted((a for a in actions(view) if a.stage == stage), key=lambda a: (a.attempt, a.started, a.id)):
        spec = _read_json(view.task_dir / ".run" / "specs" / f"{a.id}.json") or {}
        rtype, data = _result(a)
        step = _step_name(a, spec)
        duration = PLACEHOLDER
        if a.ended and a.started:
            try:
                took = (a.folder / "exit").stat().st_mtime - a.started
                duration = _duration(took) if took >= 0 else PLACEHOLDER
            except OSError:
                pass
        rows.append({"id": a.id, "step": step, "status": _status(a, rtype),
                     "start": time.strftime("%H:%M", time.localtime(a.started)) if a.started else PLACEHOLDER,
                     "duration": duration, "cost": _action_cost(view, a),
                     "outcome": _outcome(rtype, data) if a.ended else PLACEHOLDER, "attempt": a.attempt})
    return rows


def _results(view, kinds, stage=None):
    return [_result(a) for a in actions(view) if a.kind in kinds and a.ended and (stage is None or a.stage == stage)]


def attempts_text(view):
    """`2 of 2`: the task's attempt and the highest attempt seen in the actions; `-` when unknown."""
    attempt = view.task.get("attempt")
    if attempt in (None, ""):
        return PLACEHOLDER
    try:
        return f"{attempt} of {max([int(attempt), *(a.attempt for a in actions(view))])}"
    except (TypeError, ValueError):
        return str(attempt)


def stage_facts(view, stage):
    """The (label, value) facts of one stage; never raises (task 8)."""
    try:
        return _stage_facts(view, stage)
    except Exception:  # noqa: BLE001 - facts are decoration, the page must keep refreshing
        return []


def finished(view):
    """True when the task is merged or released."""
    return view.task.get("stage") in ("merged", "released")


def task_merged(view):
    return finished(view)


def issues_fixed(view):
    """How many issues the completed review fixes closed: the verified ones, else the review's findings. 0 while no fix
    has completed and a review has findings; None when there is no evidence."""
    found = actions(view)
    confirmed, findings, refuted = set(), set(), set()
    for a in found:
        if not a.ended:
            continue
        if a.kind == "verify":
            for v in _result(a)[1].get("verdicts") or []:
                if isinstance(v, dict) and isinstance(v.get("id"), str):
                    if v.get("verdict") == "CONFIRMED":
                        confirmed.add(v["id"])
                    elif v.get("verdict") == "REFUTED":
                        refuted.add(v["id"])
        elif a.kind == "review":
            for f in _result(a)[1].get("findings") or []:
                if isinstance(f, dict) and isinstance(f.get("id"), str):
                    findings.add(f["id"])
    done = [d for a in found if a.stage == "fix" and a.ended for t, d in [_result(a)]
            if t == "fixed" and isinstance(d.get("unresolved"), list)]
    base = (confirmed or findings) - refuted
    if not base:
        return None
    if not done:
        return 0 if findings else None
    return len(base - {i for i in done[-1]["unresolved"] if isinstance(i, str)})


def _pr_state(task):
    stage = task.get("stage")
    if stage in ("merged", "released"):
        return "merged"
    if stage in ("pr-review", "testing", "release-ready"):
        return "open"
    return PLACEHOLDER


def _validation_rounds(view, found):
    """Validation runs of the attempt: a check run after something else (a fix) starts a round; parallel checks are one."""
    attempt = (active_flow(view) or {}).get("attempt", view.task.get("attempt"))
    rounds, prev_check = 0, False
    for a in found:
        if a.attempt != attempt:
            continue
        is_check = a.stage == "validate" and a.kind in ("check", "gate", "ci")
        if is_check and not prev_check:
            rounds += 1
        prev_check = is_check
    return rounds


def _stage_facts(view, stage):
    task = view.task
    flow = active_flow(view) or {}
    found = actions(view)
    if stage == "implementation":
        return [("branch", _text(task.get("branch"))), ("base", _text(task.get("base")))]
    if stage == "validate":
        last = next((d for t, d in reversed(_results(view, ("check", "gate", "ci"), "validate"))
                     if isinstance(d.get("failed"), list) and d["failed"]), None)
        facts = [("rounds", str(_validation_rounds(view, found))), ("fixes", _text(flow.get("fixes"))),
                 ("last failing check", _outcome("checks-failed", last) if last else PLACEHOLDER)]
        if flow.get("round") not in (None, ""):
            facts.insert(1, ("review round", _text(flow.get("round"))))
        return facts
    if stage == "review":
        reviews = [a for a in found if a.kind == "review"]
        names = []
        for a in reviews:
            spec = _read_json(view.task_dir / ".run" / "specs" / f"{a.id}.json") or {}
            names.append(spec["name"] if isinstance(spec.get("name"), str) and spec["name"] else "review")
        counts = {}
        for t, d in _results(view, ("review",)):
            for sev, n in _severities(d.get("findings")).items():
                counts[sev] = counts.get(sev, 0) + n
        return [("reviewers", ", ".join(dict.fromkeys(names)) or PLACEHOLDER),
                ("findings", ", ".join(f"{sev} {n}" for sev, n in counts.items()) or "none")]
    if stage == "fix":
        fixes = [a for a in found if a.stage == "fix"]
        reviews = [d for t, d in _results(view, ("review",)) if "findings" in d]
        if not fixes and reviews and not any(d["findings"] for d in reviews if isinstance(d["findings"], list)):
            return [("status", "skipped: review had no findings")]
        fixed = issues_fixed(view)
        return [("fixes", str(len(fixes))), ("issues fixed", PLACEHOLDER if fixed is None else str(fixed))]
    if stage == "pr-review":
        pr = task.get("pr")
        link = str(pr) if isinstance(pr, str) and pr.startswith("http") else f"#{pr}"
        return [("PR", link if pr not in (None, "") else PLACEHOLDER), ("state", _pr_state(task)),
                ("unresolved threads", PLACEHOLDER)]  # no writer records PR threads
    if stage == "pr-fixes":
        return [("rounds", str(sum(1 for a in found if a.kind == "pr-fix")))]
    if stage == "merged":
        pr = task.get("pr")
        link = str(pr) if isinstance(pr, str) and pr.startswith("http") else f"#{pr}"
        when = str(task.get("updated") or "")[:16].replace("T", " ")
        return [("released" if task.get("stage") == "released" else "merged", _text(when)),
                ("PR", link if pr not in (None, "") else PLACEHOLDER), ("branch", _text(task.get("branch")))]
    return []


def _sections(text):
    """(head lines, [(title line, lines)]) of a --once text split at its `== stage ==` lines."""
    head, parts = [], []
    for line in text.splitlines():
        if line.startswith("== ") and line.endswith(" =="):
            parts.append((line, []))
        elif parts:
            parts[-1][1].append(line)
        else:
            head.append(line)
    return head, parts


def _finished_page(view, fdir, n, lines, raw, snap):
    """A finished task over its stored page: the stored journal, the current header and the finished facts."""
    live = once_text(fdir, n, lines, raw, stored=False)
    head, _ = _sections(live)
    _, old = _sections(snap)
    _, now = _sections(live)
    merged = [p for p in now if p[0] in ("== merged ==", "== released ==")]
    out = list(head)
    for title, body in [p for p in old if p[0] not in ("== merged ==", "== released ==")] + merged:
        out.append(title)
        out.extend(body)
    return "\n".join(out) + "\n"


def once_text(fdir, n, lines=20, raw=True, stored=True):
    """The `--once` text. `stored`: with no live stage log, the page the tick pass stored at PR review (AC-39)."""
    view = load(fdir, n)
    if stored:
        page = view.fdir / "tasks" / str(n) / ".run" / "page.txt"
        if page.is_file() and not any(a.log.is_file() for a in actions(view)):
            try:
                snap = page.read_text(encoding="utf-8", errors="replace")
            except OSError:
                snap = None
            if snap is not None:
                return _finished_page(view, fdir, n, lines, raw, snap) if finished(view) else snap
    h = header(view)
    shown = dict(h)
    if h["attempt"] != PLACEHOLDER:
        shown["attempt"] = attempts_text(view)
    out = [f"{key}: {shown[key]}" for key in ("stage", "step", "attempt", "pr", "need", "cost")]
    if h["error"]:
        out.append(f"error: {h['error']}")
    found = actions(view)
    for stage in STAGES:
        if stage == "plan":
            continue
        facts = stage_facts(view, stage)
        rows = journal(view, stage)
        has_log = any(a.stage == stage and a.log.is_file() for a in found)
        skipped = stage == "fix" and facts[:1] == [("status", "skipped: review had no findings")]
        if not (rows or (raw and has_log) or skipped or (stage == "merged" and task_merged(view))):
            continue
        out.append(f"== {stage} ==")
        if raw and has_log:
            out.append(stage_log(view, stage, lines, follow=False))
        out.extend(f"{k}: {v}" for k, v in facts)
        last = None
        for row in rows:
            if row["attempt"] != last:
                last = row["attempt"]
                out.append(f"attempt {last}")
            out.append(" | ".join(str(row[k]) for k in ("step", "status", "start", "duration", "cost", "outcome")))
    return "\n".join(out) + "\n"


def action_log(view, action_id, lines=TAIL, follow=True):
    """The newest `lines` lines of one action's log, with its own missing-log state."""
    a = next((x for x in actions(view) if x.id == action_id), None)
    if a is None:
        return "no log yet"
    if not a.log.is_file():
        return "no log: action ended" if a.ended else "waiting for log"
    return "\n".join(_tail(_read_lines(a.log) or [], lines))
