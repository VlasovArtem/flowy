"""The close dialog of a feature or a task: what `flowy-state close --dry-run` prints, then that very run."""
from __future__ import annotations

import json
import pathlib
import sys
import subprocess

from rich import box
from rich.table import Table
from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static, Switch

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
if str(ROOT / "bin") not in sys.path:
    sys.path.insert(0, str(ROOT / "bin"))

import flowy_statefile  # noqa: E402

import agterm  # noqa: E402
from board_model import task_order
from theme import NARROW_COLS

from .confirm import HINT, ButtonRow

CLOSE_REASON = "closed from the flowy board"
KEPT = ("merged", "released")
# a close runs one gh call after another, each with its own timeout inside flowy-state
TIMEOUT = 600
# what each dry-run line of flowy-state does, by its start
RESULTS = (("gh pr close ", "PR closed"), ("gh issue close ", "issue closed"),
           ("gh issue comment ", "comment posted"), ("delete branch ", "branch deleted"),
           ("skip sessions:", "sessions left running"), ("stop session ", "session closed"), ("state: ", "always"))


def actions_table(lines: list[str]) -> Table:
    """The dry-run lines as they are, each with what it does."""
    table = Table(box=box.SIMPLE_HEAD, expand=True, pad_edge=False)
    table.add_column("ACTION", ratio=1, overflow="fold")
    table.add_column("RESULT", no_wrap=True)
    for line in lines:
        table.add_row(Text(line), Text(next((what for start, what in RESULTS if line.startswith(start)), "-")))
    return table

COORDINATOR_REFUSAL = ("close: not available for a feature with engine coordinator (only its coordinator writes "
                       "state.json). A close input is a follow-up after the pilot.")


def run_state(st: dict, cmd: str, *args: str, **kwargs) -> tuple[subprocess.CompletedProcess | None, str]:
    """(finished process, "") or (None, why it did not run). Blocks: call from a thread worker."""
    try:
        return agterm.run_flowy_state(pathlib.Path(st["_dir"]), cmd, *args, **kwargs), ""
    except subprocess.TimeoutExpired:
        return None, "timeout"
    except (OSError, ValueError) as e:
        return None, str(e)


def fresh_tasks(st: dict) -> dict:
    """The tasks state.json has now; st's own when it cannot be read."""
    try:
        return flowy_statefile.load(pathlib.Path(st["_dir"])).get("tasks") or {}
    except (OSError, ValueError, AttributeError):
        return st.get("tasks") or {}


def failure(done: subprocess.CompletedProcess) -> str:
    """The FAILED lines of a flowy-state run, else its stderr."""
    failed = [line for line in done.stdout.splitlines() if line.startswith("FAILED")]
    return "\n".join(failed) or done.stderr.strip() or f"exit {done.returncode}"


class CloseDialog(ModalScreen):
    """Close the feature, or one of its tasks; nothing runs without the hash of the dry-run on screen."""

    DEFAULT_CSS = """
    CloseDialog { align: center middle; }
    CloseDialog .hint { width: 100%; text-align: right; color: $text-muted; }
    CloseDialog #switch-row { height: auto; }
    CloseDialog #switch-label { padding: 1; width: auto; }
    CloseDialog #busy, CloseDialog #error-box { display: none; }
    CloseDialog #error-box { height: auto; max-height: 5; }
    CloseDialog #error { color: $error; }
    CloseDialog #title { color: $error; text-style: bold; }
    CloseDialog #kept { display: none; border: round $panel; padding: 0 1; }
    /* narrow: one-row controls, so the preview and a failure both fit */
    CloseDialog.-tight Switch { border: none; height: 1; }
    CloseDialog.-tight #switch-label { padding: 0 1; }
    CloseDialog.-tight Input { border: none; height: 1; }
    CloseDialog.-tight Button.-style-default { border: none; height: 1; min-height: 1; }
    """
    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("ctrl+s", "close_it", "Close"),
    ]

    def __init__(self, st: dict, task: str | None = None) -> None:
        super().__init__()
        self.st, self.task_number = st, task
        self.digest: str | None = None  # of the dry-run on screen
        self.closing = False
        self.dry_runs = 0  # only the latest one is shown

    def target(self) -> list[str]:
        return [] if self.task_number is None else ["--task", self.task_number]

    def delete_branch(self) -> list[str]:
        return ["--delete-branch"] if self.query_one(Switch).value else []

    def compose(self) -> ComposeResult:
        # every dynamic value goes in as rich Text: Textual would parse a str as its own markup
        tasks = self.st.get("tasks") or {}
        feature = self.st["feature"]
        if self.task_number is None:
            title = f"Close feature {feature}?"
            label = "Close feature"  # the count comes with each dry-run
        else:
            title = f"Close task {self.task_number} of {feature} · {(tasks.get(self.task_number) or {}).get('title') or '-'}"
            label = f"Close task {self.task_number}"
        with Vertical(classes="dialog"):
            with VerticalScroll(classes="body"):
                yield Static(Text(title), id="title")
                yield Static("Closed means we decided not to do it. Nothing below is sent until you confirm.\n")
                yield Static("", id="actions")
                yield Static("", id="kept")
                yield Static("Jira tickets are not touched.")
            with Vertical(classes="fixed"):
                yield Static("", id="busy")
                with VerticalScroll(id="error-box"):
                    yield Static("", id="error")
                with Horizontal(id="switch-row"):
                    yield Switch(value=False)
                    yield Static("delete the branch (remote)", id="switch-label")
                yield Static("Reason")
                yield Input(placeholder=CLOSE_REASON)
                yield Static(HINT, classes="hint")
                with ButtonRow(classes="buttons"):
                    yield Button("Cancel Esc", id="cancel")
                    yield Button(Text(f"{label} ⌃s"), id="close", variant="error", disabled=True)

    def on_mount(self) -> None:
        self.show_tasks(self.st.get("tasks") or {})
        self.reload()

    def on_resize(self) -> None:
        self.set_class(self.app.size.width < NARROW_COLS, "-tight")

    def show(self, selector: str, content: str | Table) -> None:
        widget = self.query_one(selector, Static)
        widget.update(Text(content) if isinstance(content, str) else content)
        if selector in ("#busy", "#kept"):
            widget.display = bool(content)
        elif selector == "#error":
            widget.parent.display = bool(content)

    def show_tasks(self, tasks: dict) -> None:
        """The task count on the button and the KEPT list of a feature close."""
        if self.task_number is not None:
            return
        count = sum(t.get("stage") not in (*KEPT, "closed") for t in tasks.values())
        self.query_one("#close", Button).label = Text(f"Close feature and {count} tasks ⌃s")
        self.query_one(ButtonRow).fit()
        kept = [f"  task {n} · {tasks[n].get('title') or '-'} ({tasks[n]['stage']})"
                for n in sorted(tasks, key=task_order) if tasks[n].get("stage") in KEPT]
        self.show("#kept", "\n".join(["KEPT", *kept]) if kept else "")

    def reload(self) -> None:
        """Run the dry-run again; until it answers there is no hash to close with."""
        self.digest = None
        self.dry_runs += 1
        if agterm.coordinator_feature(self.st):  # flowy-state refuses close there; a close input is a follow-up
            self.query_one("#close", Button).disabled = True
            self.show("#actions", "")
            self.show("#error", COORDINATOR_REFUSAL)
            return
        self.query_one("#close", Button).disabled = True
        self.show("#actions", "loading…")
        self.show("#error", "")
        self._dry_run(self.dry_runs, [*self.target(), *self.delete_branch(), "--dry-run"])

    @work(thread=True)
    def _dry_run(self, number: int, args: list[str]) -> None:
        done, why = run_state(self.st, "close", *args, timeout=TIMEOUT)
        self.app.call_from_thread(self._dry_ran, number, done, why, fresh_tasks(self.st))

    def _dry_ran(self, number: int, done: subprocess.CompletedProcess | None, why: str, tasks: dict) -> None:
        if not self.is_attached or number != self.dry_runs:
            return
        lines = done.stdout.splitlines() if done else []
        if done and done.returncode == 0 and lines and lines[-1].startswith("expect "):
            self.digest = lines[-1].removeprefix("expect ")
            self.show_tasks(tasks)
            self.show("#actions", actions_table(lines[:-1]))
            self.query_one("#close", Button).disabled = False
        else:
            self.show("#actions", "")
            self.show("#error", why or failure(done))

    def on_switch_changed(self, _event) -> None:
        self.reload()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "close":
            self.action_close_it()
        else:
            self.action_cancel()

    def action_cancel(self) -> None:
        if self.closing:
            self.notify("closing: wait for the result", severity="warning", markup=False)
        else:
            self.dismiss()

    def set_closing(self, closing: bool) -> None:
        self.closing = closing
        for widget in self.query("Switch, Input, Button"):
            widget.disabled = closing

    def action_close_it(self) -> None:
        if self.closing or self.digest is None:
            return
        reason = self.query_one(Input).value.strip() or CLOSE_REASON
        args = [*self.target(), *self.delete_branch(), "--reason", reason, "--expect", self.digest]
        self.set_closing(True)
        self.show("#error", "")
        self.show("#busy", "closing…")
        self._run_close(args)

    @work(thread=True)
    def _run_close(self, args: list[str]) -> None:
        done, why = run_state(self.st, "close", *args, timeout=TIMEOUT)
        sent = None
        if done and done.returncode == 0 and self.task_number is not None:
            sent = agterm.send_if_live(self.st, f"CLOSED {self.task_number}")
        self.app.call_from_thread(self._close_ran, done, why, sent)

    def _close_ran(self, done: subprocess.CompletedProcess | None, why: str, sent: bool | None) -> None:
        self.set_closing(False)
        self.show("#busy", "")
        if done and done.returncode == 0:
            what = "feature" if self.task_number is None else f"task {self.task_number} of"
            self.app.notify(f"closed {what} {self.st['feature']}", markup=False)
            for line in done.stdout.splitlines():  # a session that did not stop
                if line.startswith("WARN"):
                    self.app.notify(line, severity="warning", markup=False)
            if sent is False:
                self.app.notify(f"orchestrator not told: CLOSED {self.task_number} not delivered",
                                severity="warning", markup=False)
            app = self.app
            self.dismiss()
            app.action_refresh()
        elif done and done.returncode == 3:
            self.notify("actions changed since dry-run", severity="warning", markup=False)
            self.reload()
        else:
            self.show("#error", why or failure(done))
