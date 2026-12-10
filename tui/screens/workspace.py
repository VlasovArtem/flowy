"""The Workspace screen (features grouped Blocked / Processing / Open / Ready) and what the screens share."""
from __future__ import annotations

from rich.text import Text
from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.coordinate import Coordinate
from textual.screen import Screen
from textual.widgets import DataTable, Footer, Static

import agterm
import board_links
from board_links import esc
from board_model import (DEFAULT_STALE_AFTER, LABEL, feature_group, open_needs, task_is_stale)

GROUPS = ("blocked", "processing", "open", "ready", "hidden")
STATUS_GLYPH = {"blocked": "[b red]◆ waiting[/]", "active": "[green]▶ running[/]",
                "completed": "[yellow]✓ done[/]", None: "[dim]· idle[/]", "closed": "[dim]✕ closed[/]"}


def rich_text(markup: str) -> Text:
    """Rich Text, never a str: Textual would parse a str with its own markup, which esc does not cover."""
    return Text.from_markup(markup, emoji=False)


def orchestrator_session(st: dict) -> str | None:
    orch = st.get("orchestrator")
    if isinstance(orch, dict) and orch.get("session"):
        return orch["session"]
    return st.get("session")


class GroupedTable(DataTable):
    """A DataTable whose group heading rows (key `g:<group>`) the cursor never lands on."""

    def is_heading(self, row: int) -> bool:
        return self.ordered_rows[row].key.value.startswith("g:")

    def validate_cursor_coordinate(self, value: Coordinate) -> Coordinate:
        row, column = super().validate_cursor_coordinate(value)
        if self.row_count and self.is_heading(row):
            # the next row in the direction of travel, else the nearest one the other way
            step = 1 if row >= self.cursor_coordinate.row else -1
            ahead, behind = (range(row + s, self.row_count if s > 0 else -1, s) for s in (step, -step))
            row = next((r for r in (*ahead, *behind) if not self.is_heading(r)), row)
        return Coordinate(row, column)

    def _on_click(self, event: events.Click) -> None:
        row = event.style.meta.get("row", -1)  # -1 is the column header
        if row >= 0 and self.is_heading(row):
            event.prevent_default()  # DataTable would move to the next row and may select it
            event.stop()


class BoardScreen(Screen):
    """A header, one row-cursor DataTable and a panel for the selected row, rebuilt from the app's model."""

    COLUMNS: tuple = ()

    def on_screen_resume(self) -> None:
        self.refresh_data()

    def on_data_table_row_highlighted(self, _event) -> None:
        self.update_panel()

    def on_data_table_row_selected(self, _event) -> None:
        self.action_open()

    def warn(self, message: str, severity: str = "warning") -> None:
        """Notify with plain text: dynamic values are never parsed as markup."""
        self.notify(message, severity=severity, markup=False)

    def current_key(self) -> str | None:
        t = self.query_one(DataTable)
        if not t.row_count:
            return None
        return t.coordinate_to_cell_key(t.cursor_coordinate).row_key.value

    def fill(self, rows: list[tuple[str, list[str]]], default: str | None = None) -> None:
        """Replace the table's (key, markup cells) rows, keeping the selected row."""
        t = self.query_one(DataTable)
        if not t.columns:
            t.add_columns(*self.COLUMNS)
        keep = self.current_key()
        t.clear()
        for key, cells in rows:
            t.add_row(*(rich_text(c) for c in cells), key=key)
        keys = [key for key, _ in rows]
        target = keep if keep in keys else default
        if target in keys:
            t.move_cursor(row=keys.index(target))
        self.update_panel()

    def refresh_data(self) -> None:
        raise NotImplementedError

    def update_panel(self) -> None:
        raise NotImplementedError

    def action_open(self) -> None:
        raise NotImplementedError

    def action_toggle_released(self) -> None:
        self.app.show_released = not self.app.show_released
        self.refresh_data()


class WorkspaceScreen(BoardScreen):
    COLUMNS = ("Feature", "Stage", "Tasks", "Link", "Session", "Cost")
    BINDINGS = [
        Binding("enter", "open", "Open"),
        Binding("escape", "app.pop_screen", "Back"),
        Binding("f", "jump", "Orchestrator"),
        Binding("j", "jump", "Session", show=False),
        Binding("p", "view('1_plan.md')", "Plan"),
        Binding("s", "view('0_specs.md')", "Specs"),
        Binding("c", "view('cost.md')", "Cost"),
        Binding("u", "open_link", "Open URL"),
        Binding("h", "toggle_released", "Released"),
    ]

    def __init__(self, ws: str) -> None:
        super().__init__()
        self.ws = ws
        self.rows: dict[str, dict] = {}

    def compose(self) -> ComposeResult:
        yield Static("", id="header", markup=False)
        yield GroupedTable(cursor_type="row", zebra_stripes=True)
        yield Static("", id="detail")
        yield Footer()

    def features(self) -> list[dict]:
        return [st for st in self.app.features if st["_ws"] == self.ws]

    def refresh_data(self) -> None:
        self.query_one("#header", Static).update(
            Text(f"flowy board › Workspaces › {self.ws}  synced {self.app.synced}\n{self.app.sync_status()}"))
        groups: dict[str, list[dict]] = {g: [] for g in GROUPS}
        for st in sorted(self.features(), key=lambda s: s["feature"]):
            groups[feature_group(st)].append(st)
        if not self.app.show_released:
            groups["hidden"] = []
        rows, self.rows, first = [], {}, None
        for group, features in groups.items():
            if not features:
                continue
            title = "RELEASED / CLOSED" if group == "hidden" else group.upper()
            if group == "blocked":
                title += f" ({len(features)})"
            rows.append((f"g:{group}", [f"[b]{title}[/]"] + [""] * (len(self.COLUMNS) - 1)))
            for st in features:
                key = f"f:{st['feature']}"
                first = first or key
                self.rows[key] = st
                rows.append((key, self.feature_row(st)))
        self.fill(rows, first)

    def feature_row(self, st: dict) -> list[str]:
        tasks = st.get("tasks") or {}
        name = " ".join(str(x) for x in (st.get("ticket"), st.get("title") or st["feature"]) if x)
        label = esc(name) + ("  [dim](state.md only)[/]" if st.get("legacy") else "")
        stage = LABEL.get(st.get("stage")) or esc(st.get("stage") or "?")
        threshold = st.get("_stale_after", DEFAULT_STALE_AFTER)
        if any(task_is_stale(t, self.app.live, self.app.live_complete, threshold) for t in tasks.values()):
            stage += " [yellow]stale?[/]"
        done = sum(1 for t in tasks.values() if t.get("stage") in ("merged", "released"))
        budget = st.get("budget_usd")
        cost = f"${st['_cost']:.2f}" + (f" / ${budget:.0f}" if budget else "")
        if budget and st["_cost"] > budget * 1.5:
            cost = f"[red]{cost}[/]"
        return [label, stage, f"{done}/{len(tasks)}" if tasks else "-", board_links.feature_cell(st) or "-",
                self.session_cell(orchestrator_session(st)), cost]

    def session_cell(self, sid: str | None) -> str:
        if not sid:
            return "[dim]-[/]"
        info = self.app.live.get(sid.upper())
        if agterm.is_live(info):
            return STATUS_GLYPH.get(info.get("status"), STATUS_GLYPH[None])
        # a missing session is proven closed only by a complete snapshot; an observed exit always is
        if info is None and not self.app.live_complete:
            return "[dim]-[/]"
        return STATUS_GLYPH["closed"]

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
                 f"  orchestrator: {self.session_cell(sid)}  session: {esc(sid or '-')}"
                 f"  updated: {esc(st.get('updated', '-'))}",
                 f"folder: {esc(st['_dir'])}"]
        lines += board_links.detail_links("feature", st)
        if st.get("note"):
            lines.append(esc(st["note"]))
        lines += [f"[red]●[/] {esc(x['text'])}" + (f" (task {esc(x['task'])})" if x.get("task") else "")
                  for x in open_needs(st)]
        self.query_one("#detail", Static).update(rich_text("\n".join(lines)))

    # ---------- actions ----------
    def action_open(self) -> None:
        if self.current():
            self.notify("feature screen: task 8")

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
            self.warn("agterm refused the overlay (another one open? ⌘W closes it)", "error")

    def action_open_link(self) -> None:
        st = self.current()
        url = board_links.primary_url("feature", st) if st else None
        if url and not board_links.open_url(url):
            self.warn(f"Could not open URL: {url}", "error")
