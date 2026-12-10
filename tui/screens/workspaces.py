"""The Workspaces screen: counts per workspace and what the selected one waits on you for."""
from __future__ import annotations

from datetime import timedelta

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import DataTable, Footer, Static

from board_links import esc
from board_model import HIDDEN_STAGES, open_needs, workspace_counts

from .workspace import BoardScreen, WorkspaceScreen, rich_text


def _duration(value: timedelta) -> str:
    seconds = int(value.total_seconds())
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds % size == 0:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


class WorkspacesScreen(BoardScreen):
    COLUMNS = ("Workspace", "Blocked", "Processing", "Open", "Ready", "Cost")
    BINDINGS = [
        Binding("enter", "open", "Open"),
        Binding("i", "inbox", "Inbox"),
        Binding("exclamation_mark", "toggle_needs", "Needs you"),
        Binding("h", "toggle_released", "Released"),
    ]

    def compose(self) -> ComposeResult:
        yield Static("", id="header", markup=False)
        with Horizontal():
            yield DataTable(cursor_type="row", zebra_stripes=True)
            with VerticalScroll(id="panel"):
                yield Static("", id="side")
        yield Footer()

    def needs(self, ws: dict) -> list[tuple[dict, dict]]:
        return [(st, n) for st in ws["features"]
                if self.app.show_released or st.get("stage") not in HIDDEN_STAGES
                for n in open_needs(st)]

    def refresh_data(self) -> None:
        workspaces = self.app.workspaces
        inbox = sum(workspace_counts(w["features"])["inbox"] for w in workspaces)
        header = (f"flowy board › Workspaces  {len(workspaces)} workspaces · inbox {inbox}"
                  f" · synced {self.app.synced}")
        if self.app.only_needs:
            header += "  [needs-you filter]"
        self.query_one("#header", Static).update(Text(header))
        rows = []
        for ws in workspaces:
            if self.app.only_needs and not self.needs(ws):
                continue
            c = workspace_counts(ws["features"])
            blocked = f"[b red]{c['blocked']}[/]" if c["blocked"] else "0"
            rows.append((ws["name"], [esc(ws["name"]), blocked, str(c["processing"]), str(c["open"]),
                                      str(c["ready"]), f"${c['cost']:.2f}"]))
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
                 f"repo: {esc(ws['repo'] or '-')}",
                 f"tracker: {esc(ws['tracker'])}",
                 f"github: {esc(ws['github_repo'] or '-')}",
                 f"stale after: {_duration(ws['stale_after'])}",
                 "",
                 "[b]WAITING ON YOU[/]"]
        needs = [f"[red]●[/] {esc(st['feature'])}"
                 + (f" (task {esc(n['task'])})" if n.get("task") else "") + f": {esc(n['text'])}"
                 for st, n in self.needs(ws)]
        side.update(rich_text("\n".join(lines + (needs or ["[dim]nothing[/]"]))))

    # ---------- actions ----------
    def action_open(self) -> None:
        ws = self.current()
        if ws:
            self.app.push_screen(WorkspaceScreen(ws["name"]))

    def action_inbox(self) -> None:
        self.notify("inbox: task 10")

    def action_toggle_needs(self) -> None:
        self.app.only_needs = not self.app.only_needs
        self.refresh_data()
