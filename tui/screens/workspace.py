"""The Workspace screen: its features grouped Blocked / Processing / Open / Ready."""
from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.widgets import Footer, Static

import agterm
import board_links
from board_links import esc
from board_model import (DEFAULT_STALE_AFTER, LABEL, feature_group, open_needs, task_is_stale)
from theme import DIM, GREEN, RED, YELLOW

from .base import (REFUSED, BoardScreen, GroupedTable, HeaderBar, group_heading, orchestrator_session, rich_text,
                   session_cell)
from .feature import FeatureScreen
from .inbox import InboxScreen

GROUPS = {"blocked": ("◆", "BLOCKED", RED), "processing": ("▶", "PROCESSING", GREEN), "open": ("○", "OPEN", ""),
          "ready": ("✓", "READY", YELLOW), "hidden": ("✕", "RELEASED / CLOSED", DIM)}


class WorkspaceScreen(BoardScreen):
    COLUMNS = ("Feature", "Stage", "Tasks", "Link", "Session", "Cost")
    TITLE_COLUMN = 0
    BINDINGS = [
        Binding("enter", "open", "Open", show=False),
        Binding("escape", "app.pop_screen", "Back"),
        Binding("f", "jump", "Orchestrator session"),
        Binding("j", "jump", "Session", show=False),
        Binding("p", "view('1_plan.md')", "Plan"),
        Binding("s", "view('0_specs.md')", "Specs"),
        Binding("c", "view('cost.md')", "Cost"),
        Binding("i", "inbox", "Inbox"),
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
        yield Footer()

    def features(self) -> list[dict]:
        return [st for st in self.app.features if st["_ws"] == self.ws]

    def refresh_data(self) -> None:
        self.query_one(HeaderBar).show("Workspaces", self.ws)
        groups: dict[str, list[dict]] = {g: [] for g in GROUPS}
        for st in sorted(self.features(), key=lambda s: s["feature"]):
            groups[feature_group(st)].append(st)
        if not self.app.show_released:
            groups["hidden"] = []
        rows, self.rows, first = [], {}, None
        for group, features in groups.items():
            if not features:
                continue
            glyph, title, color = GROUPS[group]
            heading = group_heading(glyph, title, len(features), color)
            rows.append((f"g:{group}", [heading] + [""] * (len(self.COLUMNS) - 1)))
            for st in features:
                key = f"f:{st['feature']}"
                first = first or key
                self.rows[key] = st
                rows.append((key, self.feature_row(st)))
        self.fill(rows, first)

    def feature_row(self, st: dict) -> list[str]:
        tasks = st.get("tasks") or {}
        name = " ".join(str(x) for x in (st.get("ticket"), st.get("title") or st["feature"]) if x)
        label = esc(name) + (f"  [{DIM}](state.md only)[/]" if st.get("legacy") else "")
        stage = LABEL.get(st.get("stage")) or esc(st.get("stage") or "?")
        threshold = st.get("_stale_after", DEFAULT_STALE_AFTER)
        if any(task_is_stale(t, self.app.live, self.app.live_complete, threshold) for t in tasks.values()):
            stage += f" [{YELLOW}]stale?[/]"
        done = sum(1 for t in tasks.values() if t.get("stage") in ("merged", "released"))
        budget = st.get("budget_usd")
        cost = f"${st['_cost']:.2f}" + (f" / ${budget:.0f}" if budget else "")
        if budget and st["_cost"] > budget * 1.5:
            cost = f"[{RED}]{cost}[/]"
        return [label, stage, f"{done}/{len(tasks)}" if tasks else "-", board_links.feature_cell(st) or "-",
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
        lines = [f"[b]{esc(st['feature'])}[/]  ticket: {esc(st.get('ticket') or '-')}"
                 f"  orchestrator: {session_cell(self.app, sid)}  session: {esc(sid or '-')}"
                 f"  updated: {esc(st.get('updated', '-'))}",
                 f"folder: {esc(st['_dir'])}"]
        lines += board_links.detail_links("feature", st)
        if st.get("note"):
            lines.append(esc(st["note"]))
        lines += [f"[{RED}]●[/] {esc(x['text'])}" + (f" (task {esc(x['task'])})" if x.get("task") else "")
                  for x in open_needs(st)]
        self.query_one("#detail", Static).update(rich_text("\n".join(lines)))

    # ---------- actions ----------
    def action_inbox(self) -> None:
        self.app.push_screen(InboxScreen(self.ws))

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
