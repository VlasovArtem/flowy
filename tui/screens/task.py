"""The Task screen: stage timeline, facts and file views."""
from __future__ import annotations

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.widgets import Footer, Static

import agterm
import board_links
from board_links import esc
from board_model import DEFAULT_STALE_AFTER, stage_cell, task_cost, timeline
from theme import DIM

from .base import FeatureScreenBase, HeaderBar, repo_name, rich_text, session_cell
from .close import CloseDialog

FILES = {"p": ("0_plan.md", "plan"), "r": ("review.md", "review"), "o": ("result.md", "result"),
         "l": ("log.md", "log")}
NEXT = {"todo": "start the task from the feature's orchestrator",
        "implementation": "wait for the implementer; l shows the log",
        "ai-review": "wait for the reviewers; r shows the review",
        "pr-review": "review the PR (u), then merge it",
        "testing": "test the change, then merge",
        "release-ready": "merge the PR (u), then release the feature",
        "merged": "release the feature",
        "released": "nothing, the task is released",
        "failed": "read the log (l) and the note, then retry or close",
        "blocked": "answer what the task waits for",
        "stalled": "check the session (j) and resume the task",
        "closed": "nothing, the task is closed"}


class TaskScreen(FeatureScreenBase):
    BINDINGS = [
        Binding("escape", "app.pop_screen", "Back"),
        Binding("j", "jump", "Jump to session"),
        Binding("u", "open_link", "Open PR"),
        Binding("F", "fix_pr", "Fix PR comments"),
        Binding("x", "close", "Close task"),
        *(Binding(key, f"view('{name}')", title.capitalize(), show=False) for key, (name, title) in FILES.items()),
        Binding("d", "diff", "Diff", show=False),
        Binding("q", "app.quit", "Quit", show=False),
    ]

    def __init__(self, st: dict, n: str) -> None:
        super().__init__(st)
        self.n = n
        self._spawning = False

    def compose(self) -> ComposeResult:
        yield HeaderBar()
        yield Static("", id="info")
        with VerticalScroll():
            yield Static("", id="facts")
        yield Footer()

    def task(self) -> dict:
        return (self.st.get("tasks") or {}).get(self.n) or {}

    def refresh_data(self) -> None:
        self.reload()
        task = self.task()
        marks = {"done": "✓ {}", "current": "[b]{}[/]", "todo": f"[{DIM}]{{}}[/]"}
        steps = " → ".join(marks[state].format(esc(label)) for label, state in timeline(task))
        title = f"[b]{esc(task.get('title') or '-')}[/]"
        self.query_one(HeaderBar).show(self.st["_ws"], self.st["feature"], f"task {self.n}")
        self.query_one("#info", Static).update(Text("\n").join([rich_text(title), rich_text(steps)]))
        self.query_one("#facts", Static).update(rich_text("\n".join(self.facts(task))))

    def facts(self, task: dict) -> list[str]:
        """The facts, files, note and next-step markup lines."""
        stage, repo = task.get("stage") or "todo", repo_name(self.st)
        pr = board_links.task_cell({"pr": task["pr"]}, repo) if task.get("pr") else "-"
        if task.get("pr") and stage in ("pr-review", "testing", "release-ready", "merged", "released"):
            pr += " (merged)" if stage in ("merged", "released") else " (open)"
        issue = board_links.task_cell({"issue": task["issue"]}, repo) if task.get("issue") else "-"
        sid = task.get("session")
        session = session_cell(self.app, sid) + (f"  {esc(str(sid)[:8])}" if sid else "")
        cost = task_cost(self.st["_dir"] / "tasks" / self.n)
        current = stage_cell(task, self.app.live, self.app.live_complete,
                             self.st.get("_stale_after", DEFAULT_STALE_AFTER))
        lines = [f"stage:   {current}",
                 f"PR:      {pr}",
                 f"issue:   {issue}",
                 f"branch:  {esc(task.get('branch') or '-')}",
                 f"base:    {esc(task.get('base') or '-')}",
                 f"session: {session}",
                 f"updated: {esc(task.get('updated') or '-')}",
                 f"cost:    {'-' if cost is None else f'${cost:.2f}'}",
                 "",
                 "[b]FILES[/]",
                 *(f"  {key}  {title} ({name})" for key, (name, title) in FILES.items()),
                 "  d  diff"]
        if task.get("note"):
            lines += ["", "[b]NOTE[/]", esc(task["note"])]
        return lines + ["", "[b]NEXT[/]", NEXT.get(stage, "-")]

    # ---------- actions ----------
    def action_close(self) -> None:
        self.app.push_screen(CloseDialog(self.st, self.n))

    def action_fix_pr(self) -> None:
        if not self.task().get("pr"):
            self.warn("no PR yet")
        elif not agterm.has_agterm(self.st["_ws"]):
            self.warn("needs agterm")
        elif self._spawning:
            self.warn("PR fixer already starting")
        else:
            self._spawning = True
            self.warn("starting PR fixer…", "information")
            self._fix_pr(self.st)

    @work(thread=True)
    def _fix_pr(self, st: dict) -> None:
        try:
            sid, error = agterm.spawn_pr_fixer(st["_ws"], st, self.n)
            message = f"PR fixer started: session {sid}" if sid else f"PR fixer not started: {error}"
            self.app.call_from_thread(self.warn, message, "information" if sid else "error")
        finally:
            self._spawning = False

    def action_view(self, name: str) -> None:
        self.view_file(self.st["_dir"] / "tasks" / self.n / name, "text" if name == "log.md" else "markdown")

    def action_diff(self) -> None:
        self.diff_task(self.n, self.task())

    def action_jump(self) -> None:
        self.jump_task(self.task())

    def action_open_link(self) -> None:
        self.open_task_url(self.task())
