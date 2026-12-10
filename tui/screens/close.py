"""The close dialog of a feature or a task: what `flowy-state close --dry-run` prints, then that very run."""
from __future__ import annotations

import pathlib
import subprocess

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Static, Switch

import agterm
from board_model import task_order

CLOSE_REASON = "closed from the flowy board"
KEPT = ("merged", "released")
# a close runs one gh call after another, each with its own timeout inside flowy-state
TIMEOUT = 600


def run_state(st: dict, cmd: str, *args: str, **kwargs) -> tuple[subprocess.CompletedProcess | None, str]:
    """(finished process, "") or (None, why it did not run). Blocks: call from a thread worker."""
    try:
        return agterm.run_flowy_state(pathlib.Path(st["_dir"]), cmd, *args, **kwargs), ""
    except subprocess.TimeoutExpired:
        return None, "timeout"
    except (OSError, ValueError) as e:
        return None, str(e)


def failure(done: subprocess.CompletedProcess) -> str:
    """The FAILED lines of a flowy-state run, else its stderr."""
    failed = [line for line in done.stdout.splitlines() if line.startswith("FAILED")]
    return "\n".join(failed) or done.stderr.strip() or f"exit {done.returncode}"


class CloseDialog(ModalScreen):
    """Close the feature, or one of its tasks; nothing runs without the hash of the dry-run on screen."""

    DEFAULT_CSS = """
    CloseDialog { align: center middle; }
    CloseDialog > VerticalScroll { width: 100; max-width: 95%; height: auto; max-height: 90%; padding: 1 2;
        background: $surface; border: solid $error; }
    CloseDialog Horizontal { height: auto; }
    CloseDialog #buttons { align-horizontal: right; }
    CloseDialog #switch-label { padding: 1; width: auto; }
    CloseDialog #error { color: $error; }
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
            title = f"Close feature {feature}"
            count = sum(t.get("stage") not in (*KEPT, "closed") for t in tasks.values())
            label = f"Close feature and {count} tasks"
        else:
            title = f"Close task {self.task_number} of {feature} · {(tasks.get(self.task_number) or {}).get('title') or '-'}"
            label = f"Close task {self.task_number}"
        kept = [f"  task {n} · {tasks[n].get('title') or '-'} ({tasks[n]['stage']})"
                for n in sorted(tasks, key=task_order) if tasks[n].get("stage") in KEPT]
        with VerticalScroll():
            yield Static(Text(title + "\n"))
            yield Static("", id="actions")
            yield Static("", id="error")
            if self.task_number is None and kept:
                yield Static(Text("\n".join(["KEPT", *kept]) + "\n"))
            with Horizontal():
                yield Switch(value=False)
                yield Static("delete the branch (remote)", id="switch-label")
            yield Input(placeholder=CLOSE_REASON)
            with Horizontal(id="buttons"):
                yield Button("Cancel", id="cancel")
                yield Button(Text(label), id="close", variant="error", disabled=True)

    def on_mount(self) -> None:
        self.reload()

    def show(self, selector: str, text: str) -> None:
        self.query_one(selector, Static).update(Text(text))

    def reload(self) -> None:
        """Run the dry-run again; until it answers there is no hash to close with."""
        self.digest = None
        self.dry_runs += 1
        self.query_one("#close", Button).disabled = True
        self.show("#actions", "loading…")
        self.show("#error", "")
        self._dry_run(self.dry_runs, [*self.target(), *self.delete_branch(), "--dry-run"])

    @work(thread=True)
    def _dry_run(self, number: int, args: list[str]) -> None:
        done, why = run_state(self.st, "close", *args, timeout=TIMEOUT)
        self.app.call_from_thread(self._dry_ran, number, done, why)

    def _dry_ran(self, number: int, done: subprocess.CompletedProcess | None, why: str) -> None:
        if not self.is_attached or number != self.dry_runs:
            return
        lines = done.stdout.splitlines() if done else []
        if done and done.returncode == 0 and lines and lines[-1].startswith("expect "):
            self.digest = lines[-1].removeprefix("expect ")
            self.show("#actions", "\n".join(["ACTIONS", *(f"  {line}" for line in lines[:-1])]) + "\n")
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
        self._run_close(args)

    @work(thread=True)
    def _run_close(self, args: list[str]) -> None:
        done, why = run_state(self.st, "close", *args, timeout=TIMEOUT)
        if done and done.returncode == 0 and self.task_number is not None:
            agterm.send_if_live(self.st, f"CLOSED {self.task_number}")
        self.app.call_from_thread(self._close_ran, done, why)

    def _close_ran(self, done: subprocess.CompletedProcess | None, why: str) -> None:
        self.set_closing(False)
        if done and done.returncode == 0:
            what = "feature" if self.task_number is None else f"task {self.task_number} of"
            self.app.notify(f"closed {what} {self.st['feature']}", markup=False)
            for line in done.stdout.splitlines():  # a session that did not stop
                if line.startswith("WARN"):
                    self.app.notify(line, severity="warning", markup=False)
            app = self.app
            self.dismiss()
            app.action_refresh()
        elif done and done.returncode == 3:
            self.notify("actions changed since dry-run", severity="warning", markup=False)
            self.reload()
        else:
            self.show("#error", why or failure(done))
