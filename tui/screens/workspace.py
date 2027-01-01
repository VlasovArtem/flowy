"""The Workspace screen: its features, one section per stage, newest first inside each."""
from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.widgets import Static

import agterm
from flowy_approval import ai_approver
import board_links
from board_links import esc
from board_model import (DEFAULT_STALE_AFTER, LABEL, feature_group, foreign_label, open_needs, stage_sections, task_is_stale,
                         workspace_counts)
from theme import DIM, GREEN, RED, YELLOW

from .base import (REFUSED, BoardScreen, GroupedTable, HeaderBar, group_heading, orchestrator_session, rich_text,
                   session_cell)
from .close import CloseDialog
from .feature import FeatureScreen
from .footer import BoardFooter
from .inbox import InboxScreen
from .stats import StatsScreen

# stage section: (glyph, title, color)
SECTIONS = {"todo": ("○", "TO DO", ""), "planning": ("✎", "PLANNING", ""),
            "decomposition": ("◇", "DECOMPOSITION", ""), "in-progress": ("▶", "IN PROGRESS", GREEN),
            "release-ready": ("★", "RELEASE READY", YELLOW), "other": ("?", "OTHER", ""),
            "released": ("✓", "RELEASED", DIM), "closed": ("✕", "CLOSED", DIM)}


class WorkspaceScreen(BoardScreen):
    COLUMNS = ("", "Feature", "Stage", "Tasks", "Link", "Session", "Cost")
    TITLE_COLUMN = 1
    BINDINGS = [
        Binding("enter", "open", "Open", show=False),
        Binding("escape", "app.pop_screen", "Back"),
        Binding("f", "jump", "Orchestrator session"),
        Binding("j", "jump", "Session", show=False),
        Binding("p", "view('1_plan.md')", "Plan"),
        Binding("s", "view('0_specs.md')", "Specs"),
        Binding("c", "view('cost.md')", "Cost"),
        Binding("i", "inbox", "Inbox"),
        Binding("t", "stats", "Statistics"),
        Binding("R", "release", "Release"),
        Binding("x", "close", "Close"),
        Binding("u", "open_link", "Open link"),
        Binding("h", "toggle_released", "Released"),
        Binding("g", "app.refresh", "Refresh", show=False),
        Binding("q", "app.quit", "Quit", show=False),
    ]

    def __init__(self, ws: str) -> None:
        super().__init__()
        self.ws = ws
        self.rows: dict[str, dict] = {}

    def compose(self) -> ComposeResult:
        yield HeaderBar()
        yield GroupedTable("Open feature")
        yield Static("", id="detail")
        yield BoardFooter()

    def features(self) -> list[dict]:
        return [st for st in self.app.features if st["_ws"] == self.ws]

    def refresh_data(self) -> None:
        c = workspace_counts(self.features())
        counts = Text(f"{c['blocked'] + c['processing'] + c['open'] + c['ready']} open features · ")
        counts.append(f"inbox {c['inbox']}", style=RED if c["inbox"] else "")
        self.query_one(HeaderBar).show("Workspaces", self.ws, counts=counts)
        rows, self.rows, first = [], {}, None
        visible = [st for st in self.features() if self.app.show_released or feature_group(st) != "hidden"]
        for stage, group in stage_sections(visible):
            glyph, title, color = SECTIONS[stage]
            rows.append((f"g:{stage}", ["", group_heading(glyph, title, len(group), color), "", "", "", "", ""]))
            for st in group:
                key = f"f:{st['feature']}"
                first = first or key
                self.rows[key] = st
                rows.append((key, self.feature_row(st)))
        self.fill(rows, first)

    def feature_row(self, st: dict) -> list[str]:
        tasks = st.get("tasks") or {}
        dot = f"[{RED}]●[/]" if feature_group(st) == "blocked" else ""
        label = f"[b]{esc(st.get('ticket') or st['feature'])}[/]"
        if ai_approver(st):
            label += f" [{YELLOW}]AI[/]"
        if st.get("title"):
            label += f" [{DIM}]{esc(st['title'])}[/]"
        if st.get("legacy"):
            label += f"  [{DIM}](state.md only)[/]"
        if foreign_label(st):
            label += f"  [{YELLOW}]({foreign_label(st)})[/]"
        stage = LABEL.get(st.get("stage")) or esc(st.get("stage") or "?")
        threshold = st.get("_stale_after", DEFAULT_STALE_AFTER)
        if any(task_is_stale(t, self.app.live, self.app.live_complete, threshold) for t in tasks.values()):
            stage += f" [{YELLOW}]stale?[/]"
        done = sum(1 for t in tasks.values() if t.get("stage") in ("merged", "released"))
        budget = st.get("budget_usd")
        cost = f"${st['_cost']:.2f}" + (f" / ${budget:.0f}" if budget else "")
        if budget and st["_cost"] > budget * 1.5:
            cost = f"[{RED}]{cost}[/]"
        return [dot, label, stage, f"{done}/{len(tasks)}" if tasks else "-", board_links.feature_cell(st) or "-",
                session_cell(self.app, orchestrator_session(st)), cost]

    def current(self) -> dict | None:
        return self.rows.get(self.current_key())

    def update_panel(self) -> None:
        st = self.current()
        if st is None:
            text = "" if self.rows else f"No features yet. flowy-feature creates them in workspaces/{self.ws}/features"
            self.query_one("#detail", Static).update(Text(text))
            return
        sid = orchestrator_session(st)
        lines = [f"[b]{esc(st.get('ticket') or st['feature'])}[/] [{DIM}]· orchestrator:[/] "
                 f"{session_cell(self.app, sid)} [{DIM}]· updated {esc(st.get('updated') or '-')}[/]"]
        lines += [f"[{RED}]●[/] {esc(x['text'])}" + (f" [{DIM}](task {esc(x['task'])})[/]" if x.get("task") else "")
                  for x in open_needs(st)]
        lines += board_links.detail_links("feature", st)
        if st.get("note"):
            lines.append(esc(st["note"]))
        self.query_one("#detail", Static).update(rich_text("\n".join(lines)))

    # ---------- actions ----------
    def action_inbox(self) -> None:
        self.app.push_screen(InboxScreen(self.ws))

    def action_stats(self) -> None:
        self.app.push_screen(StatsScreen(self.ws))

    def action_release(self) -> None:
        st = self.current()
        if st:
            self.release_feature(st)

    def action_close(self) -> None:
        st = self.current()
        if st:
            self.app.push_screen(CloseDialog(st))

    def action_open(self) -> None:
        st = self.current()
        if st:
            self.app.push_screen(FeatureScreen(st))

    def action_jump(self) -> None:
        st = self.current()
        if not st:
            return
        if not agterm.has_agterm(self.ws):
            self.warn("needs agterm")
            return
        sid, what = orchestrator_session(st), f"feature {st['feature']}"
        if not sid:
            self.warn(f"{what} has no session yet")
        elif not agterm.is_live(self.app.live.get(sid.upper())):
            self.warn(f"{what}: session {sid[:8]} is closed (resume from the feature's orchestrator)")
        elif not agterm.jump(sid, self.app.live):
            self.warn(f"could not select session {sid[:8]}", "error")

    def action_view(self, name: str) -> None:
        st = self.current()
        if not st:
            return
        path = st["_dir"] / name
        if not path.exists():
            self.warn(f"{name} does not exist yet")
        elif not agterm.overlay(path, "markdown"):
            self.warn(REFUSED, "error")

    def action_open_link(self) -> None:
        st = self.current()
        url = board_links.primary_url("feature", st) if st else None
        if url and not board_links.open_url(url):
            self.warn(f"Could not open URL: {url}", "error")
