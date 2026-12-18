"""The start-task confirmation: which dependencies are not done and what starting does."""
from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Button, Input, Static, Switch

from board_model import task_graph

from .confirm import ConfirmDialog

REFUSED = ("blocked", "implementation", "ai-review", "pr-review", "testing", "release-ready", "merged", "released", "closed")


def unmet(st: dict, n: int) -> list[tuple[str, str]]:
    """The dependencies of task n that are not merged or released, as (number, stage)."""
    tasks = st.get("tasks") or {}
    deps = (task_graph(st)["tasks"].get(str(n)) or {}).get("deps") or []
    return [(d, (tasks.get(d) or {}).get("stage") or "unknown") for d in deps
            if (tasks.get(d) or {}).get("stage") not in ("merged", "released")]


class StartDialog(ConfirmDialog):
    """Confirm starting task n; with unmet dependencies the button reads "Start anyway"."""

    DEFAULT_CSS = """
    StartDialog #mode { align-horizontal: left; margin-bottom: 1; }
    StartDialog #mode > Static { width: auto; padding: 1 1; }
    """

    def __init__(self, st: dict, n: int) -> None:
        self.unmet = unmet(st, n)
        lines = []
        if self.unmet:
            lines.append("Dependencies not done: " + ", ".join(f"#{d} {stage}" for d, stage in self.unmet) + ".")
            lines.append("Choose start anyway to run it now.")
            lines.append("")
        lines.append("The board writes nothing itself: it records a request and sends START <rid> "
                     "to the orchestrator.")
        super().__init__(f"Start task #{n}", lines, "Start anyway" if self.unmet else "Start")
        self._text = Input(id="text", placeholder="optional text appended to the request")
        self._worktree = Switch(value=True, id="worktree")

    def compose(self) -> ComposeResult:
        with VerticalScroll():
            yield Static(Text(self.heading + "\n"))
            yield Static(Text("\n".join(self.lines) + "\n"))
            yield self._text
            with Horizontal(id="mode"):
                yield self._worktree
                yield Static("new worktree (off = current folder)")
            with Horizontal():
                yield Button("Cancel", id="cancel")
                yield Button(Text(self.label), id="confirm", variant="primary")

    @property
    def text(self) -> str:
        return self._text.value

    @property
    def worktree(self) -> bool:
        return self._worktree.value
