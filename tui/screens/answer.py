"""The answer dialog of a question, and recording an answer through flowy-state."""
from __future__ import annotations

import pathlib
import subprocess

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widget import Widget
from textual.widgets import Button, Input, RadioButton, RadioSet, Static

import agterm


def record_answer(st: dict, need_id: str, text: str) -> tuple[str | None, str]:
    """Record the answer: (the text as stored, "") or (None, why). Blocks: call from a thread worker."""
    try:
        done = agterm.run_flowy_state(pathlib.Path(st["_dir"]), "answer", need_id, "--", text)
    except subprocess.TimeoutExpired:
        return None, "timeout"
    except (OSError, ValueError) as e:
        return None, str(e)
    if done.returncode != 0:
        lines = (done.stderr or "").strip().splitlines()
        return None, lines[-1] if lines else f"exit {done.returncode}"
    return done.stdout.rstrip("\r\n"), ""


class AnswerForm(Widget):
    """The answer to one question, beside the Inbox list (stub)."""

    class Answered(Message):
        def __init__(self, text: str) -> None:
            super().__init__()
            self.text = text

    def __init__(self, st: dict, need: dict) -> None:
        super().__init__()
        self.st, self.need = st, need


class AnswerDialog(ModalScreen):
    """Dismisses with the answer text, or None when cancelled."""

    DEFAULT_CSS = """
    AnswerDialog { align: center middle; }
    AnswerDialog RadioSet { width: 100%; }
    """
    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("ctrl+s", "send", "Send"),
    ]

    def __init__(self, st: dict, need: dict) -> None:
        super().__init__()
        self.st, self.need = st, need
        self.options = [str(o) for o in need.get("options") or []]

    def compose(self) -> ComposeResult:
        # every dynamic value goes in as rich Text: Textual would parse a str as its own markup
        task = f" · task {self.need['task']}" if self.need.get("task") else ""
        with Vertical(classes="dialog"):
            with VerticalScroll(classes="body"):
                yield Static(Text(f"{self.st['feature']}{task}\n\n{self.need.get('text') or ''}\n"))
                with RadioSet():
                    for label in (*self.options, "Other"):
                        yield RadioButton(Text(label))
                yield Static("Other answer")
                yield Input(placeholder="other answer", id="other")
                yield Static("Note (optional)")
                yield Input(placeholder="note (optional)", id="note")
                yield Static("", id="preview", markup=False)
            with Horizontal(classes="fixed buttons"):
                yield Button("Cancel", id="cancel")
                yield Button("Send", id="send", variant="primary")

    def on_mount(self) -> None:
        self.update_preview()

    def answer(self) -> str:
        """The chosen option or the other text, with the note; "" while there is none."""
        index = self.query_one(RadioSet).pressed_index
        if index < 0:
            return ""
        text = self.options[index] if index < len(self.options) else self.query_one("#other", Input).value.strip()
        note = self.query_one("#note", Input).value.strip()
        return f"{text} — {note}" if text and note else text

    def update_preview(self) -> None:
        self.query_one("#preview", Static).update(
            Text(f'SENDS flowy-msg send {self.need["to"]} "ANSWER {self.need["id"]}: {self.answer() or "…"}"'))

    def on_radio_set_changed(self, _event) -> None:
        self.update_preview()

    def on_input_changed(self, _event) -> None:
        self.update_preview()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "send":
            self.action_send()
        else:
            self.action_cancel()

    def action_cancel(self) -> None:
        self.dismiss(None)

    def action_send(self) -> None:
        text = self.answer()
        if not agterm.has_agterm(self.st["_ws"]):
            self.notify("needs agterm", severity="warning", markup=False)
        elif not text:
            self.notify("choose an option or type an answer", severity="warning", markup=False)
        else:
            self.dismiss(text)
