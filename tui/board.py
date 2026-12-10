"""flowy board: a read-only board of the features and tasks of every flowy workspace (v1).

Reads features/*/state.json (written by the agents through ~/git/flowy/bin/flowy-state),
the cost snapshots, and the live agterm tree. Enter on a feature folds its tasks; Enter on
a task jumps to its session; j jumps to the selected feature's or task's session; f jumps
to the feature's coordinator/orchestrator session. File views open as agterm overlays on this session.
"""
from __future__ import annotations

import pathlib
import subprocess
import sys

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import DataTable, Footer, Header, Static

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

import agterm  # noqa: E402
import board_links  # noqa: E402
from board_model import (DEFAULT_STALE_AFTER, HIDDEN_STAGES, LABEL, WORKSPACES, esc, load_features,  # noqa: E402
                         needs_for, open_needs, stage_cell, task_order)

FEATURES = WORKSPACES  # shown when there is nothing yet
STATUS_GLYPH = {"blocked": "[b red]◆ waiting[/]", "active": "[green]▶ running[/]",
                "completed": "[yellow]✓ done[/]", None: "[dim]· idle[/]", "closed": "[dim]✕ closed[/]"}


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
        Binding("u", "open_link", "Open URL"),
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
        if len({st["_ws"] for st in self.features}) > 1:  # feature names may repeat across workspaces
            for st in self.features:
                st["feature"] = f"{st['_ws']}:{st['feature']}"
        self.live, self.live_complete = agterm.live_snapshot()
        for st in self.features:  # fold open the features that wait on the developer
            if open_needs(st) and st["feature"] not in self.user_collapsed:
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
        feats = sorted(self.features, key=lambda s: (not open_needs(s), s.get("stage") in HIDDEN_STAGES, s["feature"]))
        waiting = 0
        for st in feats:
            if st.get("stage") in HIDDEN_STAGES and not self.show_released:
                continue
            if self.only_needs and not open_needs(st):
                continue
            waiting += bool(open_needs(st))
            name = st["feature"]
            tasks = st.get("tasks") or {}
            done = sum(1 for x in tasks.values() if x.get("stage") in ("release-ready", "merged", "released"))
            fneeds = needs_for(st, None)
            budget = st.get("budget_usd")
            cost = f"${st['_cost']:.2f}" + (f" / ${budget:.0f}" if budget else "")
            if budget and st["_cost"] > budget * 1.5:
                cost = f"[red]{cost}[/]"
            arrow = "▾" if name in self.expanded else "▸"
            title = st.get("title") or ""
            label = f"{arrow} [b]{esc(name)}[/]" + (f"  [dim]{esc(title)}[/]" if title and title != name else "")
            f_link = board_links.feature_cell(st)
            if f_link:
                label += f"  {f_link}"
            if st.get("legacy"):
                label += "  [dim](state.md only)[/]"
            mark = "[b red]●[/]" if open_needs(st) else " "
            orch = self.feature_session(st)
            t.add_row(mark, label, LABEL.get(st.get("stage")) or esc(st.get("stage") or "?"),
                      f"{done}/{len(tasks)} tasks" if tasks else "-", self.session_cell(orch), cost,
                      "; ".join(esc(n["text"]) for n in fneeds), key=f"f:{name}")
            self.rows[f"f:{name}"] = (st, None)
            if name not in self.expanded:
                continue
            for n in sorted(tasks, key=task_order):
                task = tasks[n]
                if self.only_needs and not needs_for(st, n):
                    continue
                tneeds = needs_for(st, n)
                pr = board_links.task_cell(task, st.get("github_repo"))
                note = "; ".join(esc(x["text"]) for x in tneeds) or (
                    f"[dim]{esc(task['note'])}[/]" if task.get("note") else "")
                t.add_row("[b red]●[/]" if tneeds else " ",
                          f"    #{esc(n)} {esc(task.get('title') or '')}", stage_cell(task, self.live, self.live_complete, st.get("_stale_after", DEFAULT_STALE_AFTER)),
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
            w.update(Text(f"No features yet. flowy-feature creates them in {FEATURES}"))
            return
        st, n = cur
        if n is None:
            orch = self.feature_session(st)
            lines = [f"[b]{esc(st['feature'])}[/]  ticket: {esc(st.get('ticket') or '-')}  session: {esc(orch or '-')}"
                     f"  updated: {esc(st.get('updated', '-'))}",
                     f"folder: {esc(st['_dir'])}"]
            lines += board_links.detail_links("feature", st)
            lines += [f"[red]●[/] {esc(x['text'])}" + (f" (task {esc(x['task'])})" if x.get("task") else "")
                      for x in open_needs(st)]
        else:
            task = st["tasks"][n]
            lines = [f"[b]{esc(st['feature'])} #{esc(n)}[/] {esc(task.get('title') or '')}"
                     f"  branch: {esc(task.get('branch') or '-')}"
                     f"  base: {esc(task.get('base') or '-')}  updated: {esc(task.get('updated', '-'))}"]
            lines += board_links.detail_links("task", st, task)
            if task.get("note"):
                lines.append(esc(task["note"]))
        # a rich Text: Textual would parse a str with its own markup, which esc does not cover
        w.update(Text.from_markup("\n".join(lines), emoji=False))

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

    def warn(self, message: str, severity: str = "warning") -> None:
        """Notify with plain text: dynamic values are never parsed as markup."""
        self.notify(message, severity=severity, markup=False)

    def jump(self, sid: str | None, what: str) -> None:
        if not sid:
            self.warn(f"{what} has no session yet")
        elif not agterm.is_live(self.live.get(sid.upper())):
            self.warn(f"{what}: session {sid[:8]} is closed (resume from the feature's orchestrator)")
        elif not agterm.jump(sid, self.live):
            self.warn(f"could not select session {sid[:8]}", "error")

    def task_dir(self, st: dict, n: str | None) -> pathlib.Path:
        return st["_dir"] / "tasks" / n if n else st["_dir"]

    def overlay(self, path: pathlib.Path, kind: str) -> None:
        if not path.exists():
            self.warn(f"{path.name} does not exist yet")
        elif not agterm.overlay(path, kind):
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
            self.warn(out.stderr.strip()[:200] or "git diff failed", "error")
            return
        self.overlay(agterm.write_temp(f"flowy board-{st['feature']}-{n}.diff", out.stdout or "(no changes)\n"), "text")

    def action_toggle_needs(self) -> None:
        self.only_needs = not self.only_needs
        self.render_table()

    def action_toggle_released(self) -> None:
        self.show_released = not self.show_released
        self.render_table()

    def action_open_link(self) -> None:
        cur = self.current()
        if not cur:
            return
        st, n = cur
        kind = "feature" if n is None else "task"
        task = None if n is None else st["tasks"][n]
        url = board_links.primary_url(kind, st, task)
        if not url:
            return
        if not board_links.open_url(url):
            self.warn(f"Could not open URL: {url}", "error")


if __name__ == "__main__":
    Board().run()
