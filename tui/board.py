"""flowy board: a read-only board of the features and tasks of every flowy workspace (v1).

Reads features/*/state.json (written by the agents through ~/git/flowy/bin/flowy-state),
the cost snapshots, and the live agterm tree. Enter on a feature folds its tasks; Enter on
a task jumps to its session; j jumps to the selected feature's or task's session; f jumps
to the feature's coordinator/orchestrator session. File views open as agterm overlays on this session.
"""
from __future__ import annotations

import json
import os
import pathlib
import re
import subprocess
import tempfile
from datetime import datetime, timedelta

from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import DataTable, Footer, Header, Static

ROOT = pathlib.Path(__file__).resolve().parent.parent
WORKSPACES = ROOT / "workspaces"
FEATURES = WORKSPACES  # shown when there is nothing yet
AGTERM = "agtermctl"
SOCKET = ["--socket", os.environ["AGTERM_SOCKET"]] if os.environ.get("AGTERM_SOCKET") else []
ME = os.environ.get("AGTERM_SESSION_ID")
MY_WINDOW = os.environ.get("AGTERM_WINDOW_ID")

FEATURE_STAGES = ["todo", "planning", "decomposition", "in-progress", "release-ready", "released"]
TASK_STAGES = ["todo", "implementation", "ai-review", "pr-review", "testing", "release-ready", "released",
               "failed", "blocked", "stalled"]
STALE_STAGES = ("implementation", "ai-review")
DEFAULT_STALE_AFTER = timedelta(minutes=30)
LABEL = {"todo": "To Do", "planning": "Planning", "decomposition": "Decomposition",
         "in-progress": "In progress", "implementation": "Implementation", "ai-review": "AI review",
         "pr-review": "PR review", "testing": "Testing", "release-ready": "Release Ready",
         "released": "Released", "failed": "Failed", "blocked": "Blocked", "stalled": "Stalled"}
STATUS_GLYPH = {"blocked": "[b red]◆ waiting[/]", "active": "[green]▶ running[/]",
                "completed": "[yellow]✓ done[/]", None: "[dim]· idle[/]", "closed": "[dim]✕ closed[/]"}


def agterm(*args: str) -> dict | None:
    try:
        out = subprocess.run([AGTERM, *args, "--json", *SOCKET], capture_output=True, text=True, timeout=5)
        return json.loads(out.stdout) if out.returncode == 0 else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def live_sessions() -> dict[str, dict]:
    """session id (agterm or claude --resume/--session-id) -> {id, status, window} across all open windows."""
    found: dict[str, dict] = {}
    wl = agterm("window", "list") or {}
    windows = [w["id"] for w in (wl.get("result") or {}).get("windows", []) if w.get("open")] or [None]
    for wid in windows:
        t = agterm("tree", *(["--window", wid] if wid else [])) or {}
        for ws in ((t.get("result") or {}).get("tree") or {}).get("workspaces", []):
            for s in ws.get("sessions", []):
                info = {"id": s["id"], "status": s.get("status"), "window": wid}
                found[s["id"].upper()] = info
                fg = s.get("foreground") or []
                for i, tok in enumerate(fg):
                    if tok in ("--resume", "-r", "--session-id") and i + 1 < len(fg):
                        found[fg[i + 1].upper()] = info
    return found


def parse_duration(text) -> timedelta | None:
    """'10m', '1h', '30s', '2d' -> positive timedelta; anything else -> None."""
    m = re.fullmatch(r"\s*(\d+)\s*([smhd])\s*", str(text)) if text is not None else None
    if not m or int(m.group(1)) <= 0:
        return None
    unit = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days"}[m.group(2)]
    return timedelta(**{unit: int(m.group(1))})


def stale_after(ws_dir: pathlib.Path) -> timedelta:
    """board.stale_after of a workspace's flowy.yaml; DEFAULT_STALE_AFTER when missing, invalid or unreadable."""
    try:
        out = subprocess.run(["yq", "-r", '.board.stale_after // ""', str(ws_dir / "flowy.yaml")],
                             capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return DEFAULT_STALE_AFTER
    return (parse_duration(out.stdout.strip()) if out.returncode == 0 else None) or DEFAULT_STALE_AFTER


def live_snapshot() -> tuple[dict[str, dict], bool]:
    """(session id -> {id, status, window, foreground}, complete): complete only when every window tree was read."""
    found: dict[str, dict] = {}
    wl = agterm("window", "list")
    complete = wl is not None
    windows = [w["id"] for w in ((wl or {}).get("result") or {}).get("windows", []) if w.get("open")] or [None]
    for wid in windows:
        t = agterm("tree", *(["--window", wid] if wid else []))
        if t is None:
            complete = False
            continue
        for ws in ((t.get("result") or {}).get("tree") or {}).get("workspaces", []):
            for s in ws.get("sessions", []):
                fg = s.get("foreground") or []
                info = {"id": s["id"], "status": s.get("status"), "window": wid, "foreground": fg}
                found[s["id"].upper()] = info
                for i, tok in enumerate(fg):
                    if tok in ("--resume", "-r", "--session-id") and i + 1 < len(fg):
                        found[fg[i + 1].upper()] = info
    return found, complete


def live_sessions() -> dict[str, dict]:
    """session id (agterm or claude --resume/--session-id) -> {id, status, window} across all open windows."""
    return live_snapshot()[0]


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


def task_is_stale(task: dict, live: dict[str, dict], complete: bool, threshold: timedelta,
                  now: datetime | None = None) -> bool:
    if task.get("stage") not in STALE_STAGES or not task.get("session") or not task.get("updated"):
        return False
    s = live.get(str(task["session"]).upper())
    if s is None:
        dead = complete  # absence proves death only in a complete snapshot
    else:
        dead = s.get("status") == "commandWait" and not s.get("foreground")
    return dead and _age_exceeds(task["updated"], threshold, now)


def stage_cell(task: dict, live: dict[str, dict], complete: bool, threshold: timedelta,
               now: datetime | None = None) -> str:
    label = LABEL.get(task.get("stage"), task.get("stage") or "?")
    if task_is_stale(task, live, complete, threshold, now):
        label += " [yellow]stale?[/]"
    return label


def feature_cost(d: pathlib.Path) -> float:
    total = 0.0
    for p in d.glob("**/cost/*.json"):
        try:
            total += json.loads(p.read_text()).get("usd") or 0
        except (OSError, ValueError):
            pass
    return total


def load_features() -> list[dict]:
    out = []
    dirs = sorted(WORKSPACES.glob("*/features/*/"))
    multi = len({d.parent.parent for d in dirs}) > 1
    thresholds: dict[pathlib.Path, timedelta] = {}
    for d in dirs:
        sj, sm = d / "state.json", d / "state.md"
        if sj.exists():
            try:
                st = json.loads(sj.read_text())
            except ValueError:
                st = {"feature": d.name, "stage": "?", "tasks": {}, "needs": [], "note": "state.json unreadable"}
        elif sm.exists():  # older feature without state.json: show its phase line only
            m = re.search(r"^Phase:\s*(\S+)", sm.read_text(), re.M | re.I)
            st = {"feature": d.name, "stage": m.group(1) if m else "?", "tasks": {}, "needs": [], "legacy": True}
        else:
            continue
        if multi:  # feature names may repeat across workspaces
            st["feature"] = f"{d.parent.parent.name}:{st['feature']}"
        st["_dir"] = d
        ws = d.parent.parent
        if ws not in thresholds:
            thresholds[ws] = stale_after(ws)
        st["_stale_after"] = thresholds[ws]
        st["_cost"] = feature_cost(d)
        out.append(st)
    return out


def task_order(k: str) -> tuple:
    m = re.match(r"(\d+)(.*)", k)
    return (int(m.group(1)), m.group(2)) if m else (10**6, k)


def needs_for(st: dict, task: str | None) -> list[dict]:
    return [n for n in st.get("needs", []) if (n.get("task") or None) == task]


class Board(App):
    TITLE = "flowy board"
    CSS = """
    DataTable { height: 1fr; }
    #detail { height: auto; max-height: 6; padding: 0 1; color: $text-muted; border-top: solid $panel; }
    """
    BINDINGS = [
        Binding("enter", "open", "Open/jump", show=True),
        Binding("j", "jump_session", "Session", show=True),
        Binding("f", "jump_feature", "Feature session", show=True),
        Binding("p", "view('plan')", "Plan"),
        Binding("s", "view('specs')", "Specs"),
        Binding("r", "view('review')", "Review"),
        Binding("o", "view('result')", "Result"),
        Binding("l", "view('log')", "Log"),
        Binding("c", "view('cost')", "Cost"),
        Binding("d", "diff", "Diff"),
        Binding("exclamation_mark", "toggle_needs", "Needs you"),
        Binding("h", "toggle_released", "Released"),
        Binding("g", "refresh", "Refresh"),
        Binding("q", "quit", "Quit"),
    ]

    def __init__(self) -> None:
        super().__init__()
        self.features: list[dict] = []
        self.live: dict[str, dict] = {}
        self.live_complete = False
        self.expanded: set[str] = set()
        self.user_collapsed: set[str] = set()
        self.only_needs = False
        self.show_released = False
        self.rows: dict[str, tuple[dict, str | None]] = {}

    def compose(self) -> ComposeResult:
        yield Header()
        yield DataTable(cursor_type="row", zebra_stripes=True)
        yield Static("", id="detail")
        yield Footer()

    def on_mount(self) -> None:
        t = self.query_one(DataTable)
        t.add_columns(" ", "Item", "Stage", "Tasks / PR", "Session", "Cost", "Waiting on you")
        self.action_refresh()
        self.set_interval(5, self.action_refresh)

    # ---------- data ----------
    def action_refresh(self) -> None:
        self.features = load_features()
        self.live, self.live_complete = live_snapshot()
        for st in self.features:  # fold open the features that wait on the developer
            if st.get("needs") and st["feature"] not in self.user_collapsed:
                self.expanded.add(st["feature"])
        self.render_table()

    def session_cell(self, sid: str | None) -> str:
        if not sid:
            return "[dim]-[/]"
        s = self.live.get(sid.upper())
        return STATUS_GLYPH["closed"] if s is None else STATUS_GLYPH.get(s.get("status"), STATUS_GLYPH[None])

    def render_table(self) -> None:
        t = self.query_one(DataTable)
        keep = None
        if t.row_count:
            try:
                keep = t.coordinate_to_cell_key((t.cursor_row, 0)).row_key.value
            except Exception:
                keep = None
        t.clear()
        self.rows.clear()
        feats = sorted(self.features, key=lambda s: (not s.get("needs"), s.get("stage") == "released", s["feature"]))
        waiting = 0
        for st in feats:
            if st.get("stage") == "released" and not self.show_released:
                continue
            if self.only_needs and not st.get("needs"):
                continue
            waiting += bool(st.get("needs"))
            name = st["feature"]
            tasks = st.get("tasks") or {}
            done = sum(1 for x in tasks.values() if x.get("stage") in ("release-ready", "released"))
            fneeds = needs_for(st, None)
            budget = st.get("budget_usd")
            cost = f"${st['_cost']:.2f}" + (f" / ${budget:.0f}" if budget else "")
            if budget and st["_cost"] > budget * 1.5:
                cost = f"[red]{cost}[/]"
            arrow = "▾" if name in self.expanded else "▸"
            title = st.get("title") or ""
            label = f"{arrow} [b]{name}[/]" + (f"  [dim]{title}[/]" if title and title != name else "")
            if st.get("legacy"):
                label += "  [dim](state.md only)[/]"
            mark = "[b red]●[/]" if st.get("needs") else " "
            orch = self.feature_session(st)
            t.add_row(mark, label, LABEL.get(st.get("stage"), st.get("stage") or "?"),
                      f"{done}/{len(tasks)} tasks" if tasks else "-", self.session_cell(orch), cost,
                      "; ".join(n["text"] for n in fneeds) or "", key=f"f:{name}")
            self.rows[f"f:{name}"] = (st, None)
            if name not in self.expanded:
                continue
            for n in sorted(tasks, key=task_order):
                task = tasks[n]
                if self.only_needs and not needs_for(st, n):
                    continue
                tneeds = needs_for(st, n)
                pr = f"#{task['pr']}" if task.get("pr") else (task.get("branch") or "-")
                note = "; ".join(x["text"] for x in tneeds) or (f"[dim]{task['note']}[/]" if task.get("note") else "")
                t.add_row("[b red]●[/]" if tneeds else " ",
                          f"    #{n} {task.get('title') or ''}", stage_cell(task, self.live, self.live_complete, st.get("_stale_after", DEFAULT_STALE_AFTER)),
                          pr, self.session_cell(task.get("session")), "", note, key=f"t:{name}:{n}")
                self.rows[f"t:{name}:{n}"] = (st, n)
        self.sub_title = f"{len(feats)} features · {waiting} need you" + ("  [needs-you filter]" if self.only_needs else "")
        if keep and keep in self.rows:
            t.move_cursor(row=t.get_row_index(keep))
        self.update_detail()

    def current(self) -> tuple[dict, str | None] | None:
        t = self.query_one(DataTable)
        if not t.row_count:
            return None
        try:
            key = t.coordinate_to_cell_key((t.cursor_row, 0)).row_key.value
        except Exception:
            return None
        return self.rows.get(key)

    def update_detail(self) -> None:
        cur = self.current()
        w = self.query_one("#detail", Static)
        if not cur:
            w.update("No features yet. flowy-feature creates them in " + str(FEATURES))
            return
        st, n = cur
        if n is None:
            orch = self.feature_session(st)
            lines = [f"[b]{st['feature']}[/]  ticket: {st.get('ticket') or '-'}  session: {orch or '-'}  updated: {st.get('updated', '-')}",
                     f"folder: {st['_dir']}"]
            lines += [f"[red]●[/] {x['text']}" + (f" (task {x['task']})" if x.get("task") else "") for x in st.get("needs", [])]
        else:
            task = st["tasks"][n]
            lines = [f"[b]{st['feature']} #{n}[/] {task.get('title') or ''}  branch: {task.get('branch') or '-'}"
                     f"  base: {task.get('base') or '-'}  updated: {task.get('updated', '-')}"]
            if task.get("note"):
                lines.append(task["note"])
        w.update("\n".join(lines))

    def on_data_table_row_highlighted(self, _event) -> None:
        self.update_detail()

    # ---------- actions ----------
    def on_data_table_row_selected(self, _event) -> None:
        self.action_open()

    def action_open(self) -> None:
        cur = self.current()
        if not cur:
            return
        st, n = cur
        if n is None:
            name = st["feature"]
            if name in self.expanded:
                self.expanded.discard(name)
                self.user_collapsed.add(name)
            else:
                self.expanded.add(name)
                self.user_collapsed.discard(name)
            self.render_table()
            return
        sid = st["tasks"][n].get("session")
        self.jump(sid, f"task #{n}")

    def feature_session(self, st: dict) -> str | None:
        orch = st.get("orchestrator")
        if isinstance(orch, dict) and orch.get("session"):
            return orch["session"]
        return st.get("session")

    def action_jump_session(self) -> None:
        cur = self.current()
        if not cur:
            return
        st, n = cur
        if n is None:
            self.jump(self.feature_session(st), f"feature {st['feature']}")
        else:
            self.jump(st["tasks"][n].get("session"), f"task #{n}")

    def action_jump_feature(self) -> None:
        cur = self.current()
        if not cur:
            return
        st, _ = cur
        self.jump(self.feature_session(st), f"feature {st['feature']}")

    def jump(self, sid: str | None, what: str) -> None:
        if not sid:
            self.notify(f"{what} has no session yet", severity="warning")
            return
        s = self.live.get(sid.upper())
        if s is None:
            self.notify(f"{what}: session {sid[:8]} is closed (resume from the feature's orchestrator)", severity="warning")
            return
        target = s.get("id") or sid
        args = ["session", "select", "--target", target] + (["--window", s["window"]] if s.get("window") else [])
        if agterm(*args) is None:
            self.notify(f"could not select session {sid[:8]}", severity="error")

    def task_dir(self, st: dict, n: str | None) -> pathlib.Path:
        return st["_dir"] / "tasks" / n if n else st["_dir"]

    def overlay(self, path: pathlib.Path, kind: str) -> None:
        if not path.exists():
            self.notify(f"{path.name} does not exist yet", severity="warning")
            return
        if not ME:
            subprocess.Popen(["open", str(path)])
            return
        args = ["session", "overlay", "open", f"--{kind}", str(path), "--size-percent", "95", "--target", ME]
        if kind == "markdown":
            args.append("--navigation")
        if kind == "text" and path.suffix == ".md" and path.name == "log.md":
            args.append("--follow-file")
        if MY_WINDOW:
            args += ["--window", MY_WINDOW]
        if agterm(*args) is None:
            self.notify("agterm refused the overlay (another one open? ⌘W closes it)", severity="error")

    def action_view(self, what: str) -> None:
        cur = self.current()
        if not cur:
            return
        st, n = cur
        d = self.task_dir(st, n)
        files = {"plan": "0_plan.md" if n else "1_plan.md", "specs": "0_specs.md",
                 "review": "review.md", "result": "result.md", "log": "log.md", "cost": "cost.md"}
        if what == "specs":
            d = st["_dir"]
        if what in ("review", "result", "log") and n is None:
            self.notify("select a task for this view", severity="warning")
            return
        self.overlay(d / files[what], "text" if what == "log" else "markdown")

    def action_diff(self) -> None:
        cur = self.current()
        if not cur or cur[1] is None:
            self.notify("select a task for its diff", severity="warning")
            return
        st, n = cur
        task, repo = st["tasks"][n], st.get("repo")
        if not (repo and task.get("branch")):
            self.notify("task has no branch (or the feature no repo) yet", severity="warning")
            return
        base = task.get("base") or "master"
        out = subprocess.run(["git", "-C", repo, "diff", "--no-color", f"origin/{base}...{task['branch']}"],
                             capture_output=True, text=True)
        if out.returncode != 0:
            self.notify(out.stderr.strip()[:200] or "git diff failed", severity="error")
            return
        f = pathlib.Path(tempfile.gettempdir()) / f"flowy board-{st['feature']}-{n}.diff"
        f.write_text(out.stdout or "(no changes)\n")
        self.overlay(f, "text")

    def action_toggle_needs(self) -> None:
        self.only_needs = not self.only_needs
        self.render_table()

    def action_toggle_released(self) -> None:
        self.show_released = not self.show_released
        self.render_table()


if __name__ == "__main__":
    Board().run()
