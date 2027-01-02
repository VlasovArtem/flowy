"""The Workspaces screen: counts per workspace and what the selected one waits on you for."""
from __future__ import annotations

from datetime import timedelta

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.widgets import Input, Static

from board_links import esc
from board_model import (BLOCKED_TASK_STAGES, LABEL, budget_line, feature_group, open_needs, task_order,
                         workspace_counts)
from theme import DIM, GREEN, RED, YELLOW

from .base import BoardScreen, BoardTable, HeaderBar, rich_text
from .footer import BoardFooter
from .config import ConfigScreen
from .inbox import InboxScreen
from .workspace import WorkspaceScreen


LEGEND = "\n".join([
    f"\n[b {DIM}]LEGEND[/]",
    f"[{RED}]◆ Blocked[/]    [{DIM}]something in the inbox, or a task failed / blocked / stalled[/]",
    f"[{GREEN}]▶ Processing[/]   [{DIM}]planning, decomposition, in-progress[/]",
    f"○ Open   [{DIM}]todo: nothing started yet[/]",
    f"[{YELLOW}]✓ Ready[/]   [{DIM}]every task merged; press R on the feature to mark it released[/]",
    f"[{DIM}]Released and closed features are hidden. Press h to show them.[/]"])


def _count(glyph: str, n: int, style: str) -> str:
    style = style if n else DIM
    return f"[{style}]{glyph} {n}[/]" if style else f"{glyph} {n}"


def _pair(label: str, value: str) -> str:
    return f"[{DIM}]{label:<13}[/]{esc(value)}"


def _duration(value: timedelta) -> str:
    seconds = int(value.total_seconds())
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds % size == 0:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


class WorkspacesScreen(BoardScreen):
    COLUMNS = ("", "Workspace", "Blocked", "Processing", "Open", "Ready", "Cost")
    TITLE_COLUMN = 1
    # the legend sits right under the rows: the table takes the height they leave, capped at its rows
    CSS = """
    #main { width: 1fr; }
    #legend { height: auto; padding: 0 1; }
    """
    BINDINGS = [
        Binding("enter", "open", "Open", show=False),
        Binding("i", "inbox", "Inbox"),
        Binding("c", "config", "Config", show=False),
        Binding("exclamation_mark", "toggle_needs", "Needs you only"),
        Binding("h", "toggle_released", "Released"),
        Binding("slash", "filter", "Filter"),
        Binding("escape", "clear_filter", "Clear filter", show=False),
    ]

    def compose(self) -> ComposeResult:
        yield HeaderBar()
        with Horizontal(id="panes"):
            with Vertical(id="main"):
                yield BoardTable("Open")
                yield Static(rich_text(LEGEND), id="legend")
                box = Input(placeholder="filter workspaces", id="filter")
                box.display = False
                yield box
            with VerticalScroll(id="panel"):
                yield Static("", id="side")
        yield BoardFooter()

    def waiting(self, ws: dict) -> list[str]:
        """A markup line per item of the workspace's inbox, by the rule of workspace_counts."""
        lines = []
        for st in ws["features"]:
            if feature_group(st) == "hidden":
                continue
            name = f"[{RED}]●[/] {esc(st['feature'])}"
            lines += [name + (f" (task {esc(n['task'])})" if n.get("task") else "") + f": {esc(n['text'])}"
                      for n in open_needs(st)]
            tasks = st.get("tasks") or {}
            lines += [f"{name} (task {esc(k)}): {LABEL[tasks[k]['stage']]}" for k in sorted(tasks, key=task_order)
                      if tasks[k].get("stage") in BLOCKED_TASK_STAGES]
        return lines

    def refresh_data(self) -> None:
        workspaces = self.app.workspaces
        inbox = sum(workspace_counts(w["features"])["inbox"] for w in workspaces)
        counts = Text(f"{len(workspaces)} workspaces · ")
        counts.append(f"inbox {inbox}", style=RED if inbox else "")
        if self.app.only_needs:
            counts.append(" · needs-you filter")
        self.query_one(HeaderBar).show("Workspaces", counts=counts)
        rows = []
        needle = self.query_one("#filter", Input).value.casefold()
        for ws in workspaces:
            c = workspace_counts(ws["features"])
            if (self.app.only_needs and not c["inbox"]) or needle not in ws["name"].casefold():
                continue
            rows.append((ws["name"], [f"[{RED}]●[/]" if c["inbox"] else "",
                                      f"[b]{esc(ws['name'])}[/] [{DIM}]· {esc(ws['tracker'])}[/]",
                                      _count("◆", c["blocked"], f"b {RED}"), _count("▶", c["processing"], GREEN),
                                      _count("○", c["open"], ""), _count("✓", c["ready"], YELLOW),
                                      f"${c['cost']:.2f}"]))
        self.query_one(BoardTable).styles.max_height = len(rows) + 1  # + the column header
        self.fill(rows)

    def current(self) -> dict | None:
        key = self.current_key()
        return next((w for w in self.app.workspaces if w["name"] == key), None)

    def update_panel(self) -> None:
        side = self.query_one("#side", Static)
        ws = self.current()
        if ws is None:
            side.update(Text("nothing waits on you" if self.app.only_needs else "no workspaces"))
            return
        lines = [f"[b]{esc(ws['name'])}[/]",
                 f"[{DIM}]{esc(ws['repo'] or '-')}[/]",
                 "",
                 _pair("tracker", ws["tracker"]),
                 _pair("github", ws["github_repo"] or "-"),
                 _pair("linked", ", ".join(ws["linked"]) or "-"),
                 _pair("leader", ws.get("leader") or "-"),
                 _pair("stale after", _duration(ws["stale_after"])),
                 "",
                 f"[b {RED}]● WAITING ON YOU[/]",
                 *(self.waiting(ws) or [f"[{DIM}]nothing[/]"]),
                 "",
                 f"[b {DIM}]BUDGET[/]",
                 esc(budget_line(ws["features"]))]
        side.update(rich_text("\n".join(lines)))

    def on_input_changed(self, _event) -> None:
        self.refresh_data()

    def on_input_submitted(self, _event) -> None:
        self.query_one(BoardTable).focus()

    # ---------- actions ----------
    def action_open(self) -> None:
        ws = self.current()
        if ws:
            self.app.push_screen(WorkspaceScreen(ws["name"]))

    def action_inbox(self) -> None:
        ws = self.current()
        if ws:
            self.app.push_screen(InboxScreen(ws["name"]))

    def action_config(self) -> None:
        ws = self.current()
        if ws:
            self.app.push_screen(ConfigScreen(ws["name"]))
        else:
            self.notify("no workspace selected", markup=False)

    def action_filter(self) -> None:
        box = self.query_one("#filter", Input)
        box.display = True
        box.focus()

    def action_clear_filter(self) -> None:
        box = self.query_one("#filter", Input)
        if box.display:
            box.value = ""
            box.display = False
            self.query_one(BoardTable).focus()
            self.refresh_data()

    def action_toggle_needs(self) -> None:
        self.app.only_needs = not self.app.only_needs
        self.refresh_data()
