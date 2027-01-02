"""Pure board model for tui/board.py: loading, grouping, counting and cell markup. No Textual, no rich."""
from __future__ import annotations

import json
import pathlib
import re
import subprocess
import sys
from datetime import datetime, timedelta

from board_links import esc

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORKSPACES = ROOT / "workspaces"
if str(ROOT / "bin") not in sys.path:
    sys.path.insert(0, str(ROOT / "bin"))

import agterm  # noqa: E402
import answers  # noqa: E402
import flowy_agents  # noqa: E402
import flowy_config  # noqa: E402
import flowy_statefile  # noqa: E402
import flowy_waiters  # noqa: E402
POLLED_ID_RE = re.compile(r"tq-[0-9]+-[0-9]+")  # as in bin/flowy-state

FEATURE_STAGES = ["todo", "planning", "decomposition", "in-progress", "release-ready", "released", "closed"]
TASK_STAGES = ["todo", "implementation", "ai-review", "pr-review", "testing", "release-ready", "merged", "released",
               "failed", "blocked", "stalled", "closed"]
STALE_STAGES = ("implementation", "ai-review")
HIDDEN_STAGES = ("released", "closed")
PROCESSING_STAGES = ("planning", "decomposition", "in-progress")
BLOCKED_TASK_STAGES = ("failed", "blocked", "stalled")
INBOX_KINDS = ("plan-review", "question", "failed")
DEFAULT_STALE_AFTER = timedelta(minutes=30)
TIMELINE = ["todo", "implementation", "ai-review", "pr-review", "testing", "merged", "released"]
FEATURE_TIMELINE = ["todo", "planning", "decomposition", "in-progress", "release-ready", "released"]
LABEL = {"todo": "To Do", "planning": "Planning", "decomposition": "Decomposition",
         "in-progress": "In progress", "implementation": "Implementation", "ai-review": "AI review",
         "pr-review": "PR review", "testing": "Testing", "release-ready": "Release Ready", "merged": "Merged",
         "released": "Released", "failed": "Failed", "blocked": "Blocked", "stalled": "Stalled", "closed": "Closed"}


def _yq(path: pathlib.Path, expr: str) -> str:
    """Stripped `yq -r <expr> <path>` output; '' on any error."""
    try:
        out = subprocess.run(["yq", "-r", expr, str(path)], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


def leader_text(ws_dir: pathlib.Path) -> str:
    """The effective leader role of a workspace as `provider/model`; never raises."""
    try:
        ws = json.loads(_yq(ws_dir / "flowy.yaml", ".agents.leader // {} | @json") or "{}")
    except (ValueError, TypeError):
        ws = {}
    if not isinstance(ws, dict):
        ws = {}
    try:
        glob = flowy_agents.load_agents(flowy_agents.agents_path(pathlib.Path.home()))
    except Exception:
        glob = {}
    role = flowy_agents.leader_role({"leader": ws} if ws else {}, glob if isinstance(glob, dict) else {})
    return f"{role.get('provider')}/{role.get('model')}"


def parse_duration(text) -> timedelta | None:
    """'10m', '1h', '30s', '2d' -> positive timedelta; anything else -> None."""
    m = re.fullmatch(r"\s*(\d+)\s*([smhd])\s*", str(text)) if text is not None else None
    if not m or int(m.group(1)) <= 0:
        return None
    unit = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}[m.group(2)]
    try:
        return timedelta(**{unit: int(m.group(1))})
    except (ValueError, OverflowError):
        return None


def stale_after(ws_dir: pathlib.Path) -> timedelta:
    """board.stale_after, workspace over global; DEFAULT_STALE_AFTER when invalid or unreadable."""
    own = _yq(ws_dir / "flowy.yaml", '.board.stale_after // ""')  # one yq call, as before; the global file is read by flowy_config
    try:
        return parse_duration(str(flowy_config.get("board.stale_after", ws_dir,
                                                   ws_config={"board": {"stale_after": own}} if own else {}))) or DEFAULT_STALE_AFTER
    except flowy_config.ConfigError:
        return DEFAULT_STALE_AFTER


def feature_cost(d: pathlib.Path) -> float:
    total = 0.0
    for p in d.glob("**/cost/*.json"):
        try:
            total += json.loads(p.read_text()).get("usd") or 0
        except (OSError, ValueError):
            pass
    return total


def _repo_text(ws: pathlib.Path) -> str:
    """The workspace repo (flowy.local.yaml over flowy.yaml); empty when unset or unreadable: the board never fails on it."""
    try:
        return str(flowy_config.workspace_repo(ws) or "")
    except flowy_config.ConfigError:
        return ""


def load_workspaces() -> list[dict]:
    """Every workspace with a flowy.yaml, with its settings and features."""
    out = []
    for ws_name, ws in sorted(flowy_config.workspaces(WORKSPACES).items()):
        config = ws / "flowy.yaml"
        github_repo = _yq(config, '.github.repo // ""')
        features = load_features(ws)
        for st in features:
            st["_github_repo"] = github_repo
        out.append({"name": ws_name, "dir": ws,
                    "tracker": _yq(config, '.trackers[0].type // "none"') or "none",
                    "github_repo": github_repo,
                    "repo": _repo_text(ws),
                    "linked": [n for n in _yq(config, ".linked_workspaces[].workspace").splitlines()
                               if n not in ("", "null")],
                    "leader": leader_text(ws),
                    "features": features})
    return out


def load_features(ws_dir: pathlib.Path | None = None) -> list[dict]:
    """The features of one workspace, or of all of them."""
    out = []
    dirs = sorted(ws_dir.glob("features/*/") if ws_dir else
                  (d for w in flowy_config.workspaces(WORKSPACES).values() for d in w.glob("features/*/")))
    thresholds: dict[pathlib.Path, timedelta] = {}
    names: dict[pathlib.Path, str] = {}
    for d in dirs:
        sj, sm = d / "state.json", d / "state.md"
        if sj.exists():
            try:
                st = flowy_statefile.load(d)
            except ValueError:
                st = {"feature": d.name, "stage": "?", "tasks": {}, "needs": [], "note": "state.json unreadable"}
        elif sm.exists():  # older feature without state.json: show its phase line only
            m = re.search(r"^Phase:\s*(\S+)", sm.read_text(), re.M | re.I)
            st = {"feature": d.name, "stage": m.group(1) if m else "?", "tasks": {}, "needs": [], "legacy": True}
        else:
            continue
        for need in st.get("needs") or []:
            if POLLED_ID_RE.fullmatch(str(need.get("id"))):  # polled however it was raised (AC-7)
                need.update(reply="board", poll=True)
        st["_dir"] = d
        st["_foreign"] = bool(sj.exists() and flowy_statefile.is_foreign(d))
        ws = d.parent.parent
        if ws not in names:
            try:
                names[ws] = flowy_config.workspace_name_of(ws, WORKSPACES) or ws.name  # workspace-name-ok
            except flowy_config.ConfigError:
                names[ws] = ws.name  # workspace-name-ok
        st["_ws"] = names[ws]
        if ws not in thresholds:
            thresholds[ws] = stale_after(ws)
        st["_stale_after"] = thresholds[ws]
        st["_cost"] = feature_cost(d)
        try:
            st["_plan"] = (d / "1_plan.md").read_text()
        except (OSError, ValueError):
            st["_plan"] = ""
        out.append(st)
    return out


def _tasks_in(st: dict, stages: tuple) -> int:
    return sum(1 for t in (st.get("tasks") or {}).values() if t.get("stage") in stages)


def open_needs(st: dict) -> list[dict]:
    """The feature's needs, without those of closed tasks (the board hides them)."""
    tasks = st.get("tasks") or {}
    return [n for n in st.get("needs") or [] if (tasks.get(str(n.get("task"))) or {}).get("stage") != "closed"]


def foreign_label(st: dict) -> str:
    """"not taken over" for a feature committed on another device, else "" (flowy-state <F> adopt takes it over)."""
    return "not taken over" if st.get("_foreign") else ""


def feature_group(st: dict) -> str:
    """blocked | processing | open | ready | hidden."""
    stage = st.get("stage")
    if stage in HIDDEN_STAGES:
        return "hidden"
    if open_needs(st) or _tasks_in(st, BLOCKED_TASK_STAGES):
        return "blocked"
    if stage in PROCESSING_STAGES:
        return "processing"
    return "ready" if stage == "release-ready" else "open"


def creation_order(features: list[dict]) -> list[dict]:
    """The features newest creation first, ties by name; those without a usable `created` last, by name."""
    def timestamp(value) -> float | None:  # a naive time is local
        if not isinstance(value, str):
            return None
        try:
            return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).timestamp()
        except (ValueError, OverflowError, OSError):
            return None

    def key(st: dict) -> tuple:
        created = timestamp(st.get("created"))
        return (created is None, -(created or 0), st["feature"])

    return sorted(features, key=key)


def stage_sections(features: list[dict]) -> list[tuple[str, list[dict]]]:
    """(stage, features) per non-empty section: open stages, "other" (unknown stage or legacy), released, closed."""
    order = [s for s in FEATURE_STAGES if s not in HIDDEN_STAGES] + ["other", *HIDDEN_STAGES]
    sections: dict[str, list[dict]] = {stage: [] for stage in order}
    for st in creation_order(features):
        stage = st.get("stage")
        sections[stage if stage in FEATURE_STAGES and not st.get("legacy") else "other"].append(st)
    return [(stage, group) for stage, group in sections.items() if group]


def workspace_counts(features: list[dict]) -> dict:
    """Features per group, total cost and inbox size (needs and failed, blocked or stalled tasks)."""
    counts = {"blocked": 0, "processing": 0, "open": 0, "ready": 0, "cost": 0.0, "inbox": 0}
    for st in features:
        counts["cost"] += st.get("_cost", 0)
        group = feature_group(st)
        if group != "hidden":
            counts[group] += 1
            counts["inbox"] += len(open_needs(st)) + _tasks_in(st, BLOCKED_TASK_STAGES)
    return counts


def _asker_gone(to, live: dict[str, dict] | None, complete: bool) -> bool:
    """Whether the session of a need's `to` is known not to run; False without a snapshot or an address."""
    if live is None or not to:
        return False
    info = live.get(str(to).split(":")[0].upper())
    if info is None:
        return complete  # absence proves death only in a complete snapshot
    return bool(info.get("commandWait")) and not info.get("foreground")


def inbox_items(features: list[dict], live: dict[str, dict] | None = None, complete: bool = False) -> list[dict]:
    """The inbox of the features: plan reviews, questions, then failed tasks, each group oldest first.

    With a live snapshot, a polled need whose asker is gone is marked."""
    items = []
    for st in features:
        if feature_group(st) == "hidden":
            continue
        base = {"st": st, "feature": st["feature"]}
        for need in open_needs(st):
            board = need.get("reply") == "board"
            plan = need.get("kind") == "plan-review" or (board and need.get("id") == "approve-plan")
            delivery = need.get("delivery")
            marker = ("sent" if delivery == "sent" else
                      f"not delivered: {need.get('delivery_error') or '?'}" if delivery == "failed" else
                      "not delivered" if need.get("answer") else "")
            polled = bool(need.get("poll"))
            answered = polled and bool(need.get("answer"))  # nobody delivers it: the asker reads it
            if polled:
                marker = ("answered (polled)" if answered else
                          "asker not live" if _asker_gone(need.get("to"), live, complete) else "")
                if answered and st.get("_dir") and flowy_waiters.planning_need(need):
                    marker = answers.status(st, need, live=live, complete=complete,
                                            agterm=agterm.has_agterm(st["_ws"]),
                                            fdir=pathlib.Path(st["_dir"])) or marker
            items.append({**base, "kind": "plan-review" if plan else "question", "task": need.get("task"),
                          "need": need, "since": str(need.get("since") or ""),
                          "answerable": bool(board and (need.get("to") or polled) and not answered), "marker": marker})
        for k, task in (st.get("tasks") or {}).items():
            if task.get("stage") in BLOCKED_TASK_STAGES:
                items.append({**base, "kind": "failed", "task": k, "need": None,
                              "since": str(task.get("updated") or ""), "answerable": False, "marker": ""})
    return sorted(items, key=lambda i: (INBOX_KINDS.index(i["kind"]), i["since"]))


def orchestrator_session(st: dict) -> str | None:
    orch = st.get("orchestrator")
    if isinstance(orch, dict) and orch.get("session"):
        return orch["session"]
    return st.get("session")


def asker(item: dict) -> str | None:
    """The session of the item: who asked the need, or who ran the failed task.

    A need without `to` was asked by its task's session, else by the feature orchestrator."""
    st, need = item["st"], item["need"]
    if need is None:
        return st["tasks"][item["task"]].get("session")
    if need.get("to"):
        return str(need["to"]).split(":")[0] or None
    task = (st.get("tasks") or {}).get(str(item["task"])) or {}
    return task.get("session") or orchestrator_session(st)


def _age_exceeds(updated, threshold: timedelta, now: datetime | None) -> bool:
    try:
        ts = datetime.fromisoformat(str(updated).strip().replace("Z", "+00:00"))
    except ValueError:
        return False
    now = now or datetime.now()
    if ts.tzinfo is None and now.tzinfo is not None:
        ts = ts.astimezone()
    elif ts.tzinfo is not None and now.tzinfo is None:
        now = now.astimezone()
    return now - ts > threshold


def parse_time(value) -> datetime | None:
    """A state.json timestamp as a timezone-aware datetime (naive input is local); None when missing or invalid."""
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value.strip().replace("Z", "+00:00")).astimezone()
    except (ValueError, TypeError, OverflowError):
        return None


def format_time(value) -> str:
    """A state.json timestamp as local 'YYYY-MM-DD HH:MM:SS'; "-" when missing or invalid."""
    ts = parse_time(value)
    return "-" if ts is None else ts.strftime("%Y-%m-%d %H:%M:%S")


def task_is_stale(task: dict, live: dict[str, dict], complete: bool, threshold: timedelta,
                  now: datetime | None = None) -> bool:
    if task.get("stage") not in STALE_STAGES or not task.get("session") or not task.get("updated"):
        return False
    s = live.get(str(task["session"]).upper())
    if s is None:
        dead = complete  # absence proves death only in a complete snapshot
    else:
        dead = bool(s.get("commandWait")) and not s.get("foreground")
    return dead and _age_exceeds(task["updated"], threshold, now)


def stage_cell(task: dict, live: dict[str, dict], complete: bool, threshold: timedelta,
               now: datetime | None = None) -> str:
    label = LABEL.get(task.get("stage")) or esc(task.get("stage") or "?")
    if task_is_stale(task, live, complete, threshold, now):
        label += " [#e3b341]stale?[/]"
    return label


def task_order(k: str) -> tuple:
    m = re.match(r"(\d+)(.*)", k)
    return (int(m.group(1)), m.group(2)) if m else (10**6, k)


def needs_for(st: dict, task: str | None) -> list[dict]:
    return [n for n in open_needs(st) if (n.get("task") or None) == task]


def task_group(task: dict) -> str:
    """failed | active | merged | hidden."""
    stage = task.get("stage")
    if stage in BLOCKED_TASK_STAGES:
        return "failed"
    if stage in ("merged", "released"):
        return "merged"
    return "hidden" if stage == "closed" else "active"


def timeline(task: dict) -> list[tuple[str, str]]:
    """(label, "done" | "current" | "todo") per step. A stage off the TIMELINE takes the current step's place.
    Labels of unknown stages are raw: escape them before using them as markup."""
    stage = task.get("stage") or "todo"
    labels = [LABEL[s] for s in TIMELINE]
    if stage in TIMELINE:
        at = TIMELINE.index(stage)
    else:
        # state keeps no history: a PR proves the steps before PR review
        reached = "merged" if stage == "release-ready" else "pr-review" if task.get("pr") else "implementation"
        at = TIMELINE.index(reached)
        labels[at] = LABEL.get(stage) or str(stage)
    return [(label, "done" if i < at else "current" if i == at else "todo") for i, label in enumerate(labels)]


def feature_timeline(st: dict) -> list[tuple[str, str]]:
    """timeline() for a feature: a stage off FEATURE_TIMELINE takes the place of In progress. Labels may be raw."""
    stage = st.get("stage") or "todo"
    labels = [LABEL[s] for s in FEATURE_TIMELINE]
    at = FEATURE_TIMELINE.index(stage if stage in FEATURE_TIMELINE else "in-progress")
    if stage not in FEATURE_TIMELINE:
        labels[at] = LABEL.get(stage) or str(stage)
    return [(label, "done" if i < at else "current" if i == at else "todo") for i, label in enumerate(labels)]


def feature_header(st: dict) -> dict:
    """The Feature screen's header values, as plain text."""
    groups = [task_group(t) for t in (st.get("tasks") or {}).values()]
    budget = st.get("budget_usd")
    return {"title": str(st.get("title") or st["feature"]),
            "tasks": f"{groups.count('merged')} merged · {groups.count('failed')} failed"
                     f" · {groups.count('active')} open",
            "cost": f"${st.get('_cost', 0):.2f}" + (f" of ${budget:.0f}" if budget else ""),
            "phase": str(st.get("phase") or LABEL.get(st.get("stage")) or st.get("stage") or "?"),
            "updated": str(st.get("updated") or "-")}


def budget_line(features: list[dict]) -> str:
    """The cost of the open features against their budgets."""
    shown = [st for st in features if feature_group(st) != "hidden"]
    budget = sum(st.get("budget_usd") or 0 for st in shown)
    of = f" of ${budget:.0f}" if budget else ""
    return f"${sum(st.get('_cost', 0) for st in shown):.2f}{of} across {len(shown)} open features"


def task_cost(task_dir: pathlib.Path) -> float | None:
    """The task's cost from its cost snapshots; None when it has none."""
    return feature_cost(task_dir) if any(task_dir.glob("cost/*.json")) else None


def _plan_table(plan_text: str) -> list[list[str]]:
    """The cell lists of the first markdown table under `## Tasks` (header and separator rows included)."""
    lines, rows, found = plan_text.splitlines(), [], False
    for line in lines:
        if not found:
            found = re.match(r"(?i)##\s+Tasks", line) is not None
        elif re.match(r"##\s", line):
            break
        elif line.strip().startswith("|"):
            rows.append([c.strip() for c in re.split(r"(?<!\\)\|", line.strip().strip("|"))])
        elif rows:
            break
    return rows


def plan_tasks(plan_text: str) -> dict[str, dict]:
    """{n: {deps, base, review, branch}} from the Tasks table of 1_plan.md; {} when it has none."""
    out = {}
    for cells in _plan_table(plan_text or ""):
        if not cells[0].isdigit():
            continue
        cells = [*cells, "", "", "", "", "", ""]
        out[cells[0]] = {"deps": re.findall(r"\d+", cells[2]), "base": cells[3], "review": cells[4],
                         "branch": cells[5]}
    return out


def task_graph(st: dict, plan_text: str | None = None) -> dict:
    """Dependencies, readiness and waves of the tasks: {tasks: {n: {deps, status, wave}}, waves, blocked}.

    A task's deps come from its `depends` in state, else from the plan's Tasks table. Merged and released tasks
    satisfy a dependency, closed ones block it. status: "" (not open), ready, "waits #a, #b", "blocked: <why>"."""
    tasks = st.get("tasks") or {}
    plan = plan_tasks(st.get("_plan", "") if plan_text is None else plan_text)
    order = sorted(tasks, key=task_order)
    stage = {n: tasks[n].get("stage") for n in order}
    deps = {n: sorted({str(d) for d in tasks[n]["depends"] or []}, key=task_order) if "depends" in tasks[n]
            else sorted(set(plan.get(n, {}).get("deps", [])), key=task_order) for n in order}
    done = {n for n in order if stage[n] in ("merged", "released")}
    open_ = [n for n in order if stage[n] not in ("merged", "released", "closed")]
    reasons: dict[str, str | None] = {}

    def reason(n: str, seen: tuple = ()) -> str | None:
        """Why the open task n can never start (failed, blocked, stalled, closed or unknown dep), or None."""
        if n in reasons:
            return reasons[n]
        found = None
        for d in deps[n]:
            if d not in tasks:
                found = f"#{d} unknown"
            elif stage[d] in (*BLOCKED_TASK_STAGES, "closed"):
                found = f"#{d} {stage[d]}"
            elif d not in done and d not in seen and d != n:
                found = reason(d, (*seen, n))
            if found:
                break
        reasons[n] = found
        return found

    blocked = {n: r for n in open_ if (r := reason(n))}
    waves, placed = [], set(done)
    left = [n for n in open_ if n not in blocked]
    while left:
        layer = [n for n in left if all(d in placed for d in deps[n])]
        if not layer:
            break
        waves.append(layer)
        placed.update(layer)
        left = [n for n in left if n not in layer]
    blocked.update({n: "cycle" for n in left})
    wave_of = {n: i for i, layer in enumerate(waves, 1) for n in layer}
    out = {}
    for n in order:
        if n not in open_:
            status = ""
        elif n in blocked:
            status = f"blocked: {blocked[n]}"
        else:
            waiting = [d for d in deps[n] if d not in done]
            status = f"waits {', '.join('#' + d for d in waiting)}" if waiting else "ready"
        out[n] = {"deps": deps[n], "status": status, "wave": wave_of.get(n)}
    return {"tasks": out, "waves": waves, "blocked": {n: blocked[n] for n in sorted(blocked, key=task_order)}}
