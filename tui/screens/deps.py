"""The Dependencies screen: the open tasks in waves, and the blocked ones. Read-only."""
from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.widgets import Static

from board_model import LABEL, task_graph
from theme import DIM, RED

from .base import FeatureScreenBase, HeaderBar
from .footer import BoardFooter


class DepsScreen(FeatureScreenBase):
    CSS = "DepsScreen VerticalScroll { padding: 0 1; } #deps { height: auto; }"
    BINDINGS = [Binding("escape", "app.pop_screen", "Back"), Binding("q", "app.quit", "Quit", show=False)]

    def compose(self) -> ComposeResult:
        yield HeaderBar()
        with VerticalScroll():
            yield Static("", id="deps")
        yield BoardFooter()

    def refresh_data(self) -> None:
        self.reload()
        self.query_one(HeaderBar).show(self.st["_ws"], self.st["feature"], "dependencies")
        self.query_one("#deps", Static).update(self.render_graph(task_graph(self.st)))

    def render_graph(self, graph: dict) -> Text:
        """Plain Text only: task titles are untrusted."""
        tasks = self.st.get("tasks") or {}
        out = Text()

        def line(n: str, tail: Text) -> None:
            out.append(f"  #{n} {tasks[n].get('title') or '-'} - ")
            out.append_text(tail)
            out.append("\n")

        for i, wave in enumerate(graph["waves"], 1):
            out.append(f"wave {i}\n", style="bold")
            for n in wave:
                stage = tasks[n].get("stage")
                deps = graph["tasks"][n]["deps"]
                tail = Text(str(LABEL.get(stage) or stage or "?"))
                if deps:
                    tail.append(" (deps " + " ".join(f"#{d}" for d in deps) + ")", style=DIM)
                line(n, tail)
            out.append("\n")
        if graph["blocked"]:
            out.append(f"blocked ({len(graph['blocked'])})\n", style=f"bold {RED}")
            for n, why in graph["blocked"].items():
                line(n, Text(why, style=RED))
        if not graph["waves"] and not graph["blocked"]:
            out.append("no open tasks", style=DIM)
        out.rstrip()
        return out
