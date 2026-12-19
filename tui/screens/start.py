"""The start-task confirmation: which dependencies are not done and what starting does."""
from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Button, Input, Static, Switch

from board_model import task_graph

from .confirm import ConfirmDialog

REFUSED = ("pr-review", "testing", "release-ready", "merged", "released", "closed")


CONTINUED = ("implementation", "ai-review", "blocked", "failed", "stalled")


def unmet(st: dict, n: int) -> list[tuple[str, str]]:
    """The dependencies of task n that are not merged or released, as (number, stage)."""
    tasks = st.get("tasks") or {}
    deps = (task_graph(st)["tasks"].get(str(n)) or {}).get("deps") or []
    return [(d, (tasks.get(d) or {}).get("stage") or "unknown") for d in deps
            if (tasks.get(d) or {}).get("stage") not in ("merged", "released")]


class StartDialog(ConfirmDialog):
    """Confirm starting or continuing task n; with unmet dependencies the button ends in "anyway"."""

    DEFAULT_CSS = """
    StartDialog #mode { align-horizontal: left; margin-bottom: 1; }
    StartDialog #mode > Static { width: auto; padding: 1 1; }
    """

    def __init__(self, st: dict, n: int) -> None:
        self.unmet = unmet(st, n)
        task = (st.get("tasks") or {}).get(str(n)) or {}
        stage = task.get("stage") or "todo"
        # the launcher has not counted the new attempt yet: any counted one means the task was started
        continued = task.get("attempt", 0) >= 1 or stage in CONTINUED
        verb = "Continue" if continued else "Start"
        lines = []
        if continued:
            lines.append(f"The task is in stage {stage}. A new session continues the work; nothing is reset.")
            lines.append("")
        if self.unmet:
            lines.append("Dependencies not done: " + ", ".join(f"#{d} {stage}" for d, stage in self.unmet) + ".")
            lines.append(f"Choose {verb.lower()} anyway to run it now.")
            lines.append("")
        lines.append("The board writes nothing itself: it records a request and sends START <rid> "
                     "to the orchestrator.")
        super().__init__(f"{verb} task #{n}", lines, f"{verb} anyway" if self.unmet else verb)
        self._text = Input(id="text", placeholder="optional text appended to the request")
        # a continue stays in the folder that holds the work
        run_in = task.get("run_in") or ("worktree" if task.get("worktree") else None)
        fixed = continued and run_in is not None
        self._worktree = Switch(value=not (fixed and run_in == "checkout"), id="worktree", disabled=fixed)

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
