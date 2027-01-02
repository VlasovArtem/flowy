"""The answer form of a question, and recording an answer through flowy-state."""
from __future__ import annotations

import pathlib
import re
import subprocess

from rich.text import Text
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Button, Input, RadioButton, RadioSet, Static

import agterm
import flowy_events  # agterm puts bin/ on sys.path
import flowy_task_view as tv

from . import close
from .confirm import HINT, ButtonRow


STOP_OR_DEP = r"dep-([0-9]+)|stop-([0-9]+)-a[0-9]+"  # the coordinator's dependency and stop needs, as flowy-state matches them


def record_answer(st: dict, need_id: str, text: str) -> tuple[str | None, str]:
    """Record the answer: (the text as stored, "") or (None, why). Blocks: call from a thread worker."""
    try:
        closing = (m := re.fullmatch(STOP_OR_DEP, need_id)) and text.strip() == f"close task {m.group(1) or m.group(2)}"
        done = agterm.run_flowy_state(pathlib.Path(st["_dir"]), "answer", need_id, "--", text,
                                      **({"timeout": close.TIMEOUT} if closing else {}))
    except subprocess.TimeoutExpired:
        return None, "timeout"
    except (OSError, ValueError) as e:
        return None, str(e)
    if done.returncode != 0:
        lines = (done.stderr or "").strip().splitlines()
        return None, lines[-1] if lines else f"exit {done.returncode}"
    return done.stdout.rstrip("\r\n"), ""


SESSION_GONE = "Session gone? The board starts a new session and passes the answer in its brief."


class AnswerForm(Widget):
    """The answer to one question, beside the Inbox list; it posts Answered and sends nothing itself."""

    DEFAULT_CSS = """
    AnswerForm { height: 1fr; width: 1fr; }
    AnswerForm > .body { height: 1fr; }
    AnswerForm > .fixed { dock: bottom; height: auto; }
    AnswerForm .buttons { height: auto; align-horizontal: right; }
    AnswerForm .hint { width: 100%; text-align: right; color: $text-muted; }
    AnswerForm RadioSet { width: 100%; }
    AnswerForm #sends { height: auto; border: round $panel; padding: 0 1; }
    """
    BINDINGS = [
        Binding("escape", "leave", "Back to the list"),
        Binding("ctrl+s", "send", "Send"),
    ]

    class Answered(Message):
        def __init__(self, form: "AnswerForm", text: str) -> None:
            super().__init__()
            self.form, self.text = form, text
            self.st, self.need = form.st, form.need  # of the need shown, whatever the list's cursor does

    def __init__(self, st: dict, need: dict, head: Text, sending: bool = False) -> None:
        super().__init__()
        self.st, self.need, self.head = st, need, head
        self.visual = need.get("kind") == "visual-ok"
        self.options = list(tv.VISUAL_ANSWERS) if self.visual else [str(o) for o in need.get("options") or []]
        self.sending = sending
        self._focus_wanted = False
        self._refocus_send = False

    def compose(self) -> ComposeResult:
        # every dynamic value goes in as rich Text: Textual would parse a str as its own markup
        with VerticalScroll(classes="body"):
            yield Static(self.head, id="head")
            yield Static(Text(f"{self.need.get('text') or ''}\n"), id="question")
            if self.visual:
                yield Static(Text(self._images()), id="images")
            with RadioSet():
                for label in (self.options if self.visual else (*self.options, "Other")):
                    yield RadioButton(Text(label))
            if not self.visual:
                yield Static("Other answer")
                yield Input(placeholder="other answer", id="other")
            note = "Note (required for Request changes and Accept as is)" if self.visual else "Note (optional)"
            yield Static(note)
            yield Input(placeholder=note.lower() if not self.visual else "note", id="note")
            with Vertical(id="sends"):
                yield Static("", id="preview", markup=False)
                if not self.need.get("poll") and self.need.get("to"):
                    yield Static(Text(SESSION_GONE))
        with Vertical(classes="fixed"):
            yield Static(f"Esc list {HINT}", classes="hint")
            with ButtonRow(classes="buttons"):
                yield Button("Jump to session j", id="jump")
                yield Button("Send answer ⏎ ⌃s", id="send", variant="primary", disabled=self.sending)

    def on_mount(self) -> None:
        self.update_preview()
        if self._focus_wanted:
            self.call_after_refresh(self.focus_input)

    def _images(self) -> str:
        task = pathlib.Path(self.st["_dir"]) / "tasks" / str(self.need.get("task"))
        return "\n".join(tv.visual_lines(task))

    def focus_input(self) -> None:
        found = self.query(RadioSet)
        if found:
            found.first().focus()
        else:  # not composed yet
            self._focus_wanted = True

    def refresh_need(self, st: dict, need: dict, head: Text) -> None:
        """The same question as read again: what was typed stays."""
        self.st, self.need, self.head = st, need, head
        for widget in self.query("#head"):
            widget.update(head)
        if self.visual:
            for widget in self.query("#images"):
                widget.update(Text(self._images()))
        self.update_preview()

    def set_sending(self, sending: bool) -> None:
        self.sending = sending
        for button in self.query("#send"):
            # a focused button that gets disabled hands the focus to Jump, so the body holds it meanwhile
            if sending and button.has_focus:
                self._refocus_send = True
                self.screen.set_focus(self.query_one(".body"))
            button.disabled = sending
            if not sending and self._refocus_send:
                self._refocus_send = False
                if self.query_one(".body").has_focus:
                    button.focus()

    def answer(self) -> str:
        """The chosen option or the other text, with the note; "" while there is none."""
        index = self.query_one(RadioSet).pressed_index
        if index < 0:
            return ""
        text = self.options[index] if index < len(self.options) else self.query_one("#other", Input).value.strip()
        note = self.query_one("#note", Input).value.strip()
        if self.note_ignored(text):
            return text  # an action the coordinator matches exactly: a note would turn it into a free-text retry
        return f"{text} — {note}" if text and note else text

    def note_ignored(self, text: str) -> bool:
        """`leave it` and `close task <n>` of a stop or dependency need of task n are matched exactly."""
        m = re.fullmatch(STOP_OR_DEP, str(self.need.get("id", "")))
        n = m and (m.group(1) or m.group(2))
        return bool(n) and str(self.need.get("task")) == n and text in ("leave it", f"close task {n}")

    def update_preview(self) -> None:
        index = self.query_one(RadioSet).pressed_index if self.query(RadioSet) else -1
        chosen = (self.options[index] if 0 <= index < len(self.options) else "")
        for note in self.query("#note"):
            note.disabled = self.note_ignored(chosen)
        for preview in self.query("#preview"):
            text = self.answer() or "…"
            if self.need.get("poll") or not self.need.get("to"):
                preview.update(Text(f'RECORDS {self.need["id"]}: "{text}" (the asker reads it, nothing is sent)'))
            else:
                preview.update(Text(f'SENDS flowy-msg send {self.need["to"]} "ANSWER {self.need["id"]}: {text}"'))

    def on_radio_set_changed(self, _event) -> None:
        self.update_preview()

    def on_input_changed(self, _event) -> None:
        self.update_preview()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        send = self.query_one("#send", Button)
        if not send.disabled:
            send.focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        event.stop()
        if event.button.id == "send":
            self.action_send()
        else:
            self.screen.action_jump()

    def action_leave(self) -> None:
        self.screen.leave_form()

    def action_send(self) -> None:
        text = self.answer()
        option = self.options[self.query_one(RadioSet).pressed_index] if self.visual and text else ""
        if self.visual and option in tv.NOTE_ANSWERS and not self.query_one("#note", Input).value.strip():
            self.notify(f"{option} needs a note", severity="warning", markup=False)
        elif not self.need.get("poll") and self.need.get("to") and not agterm.has_agterm(self.st["_ws"]):  # a polled or record-only answer is not sent
            self.notify("needs agterm", severity="warning", markup=False)
        elif not text:
            self.notify("choose an option or type an answer", severity="warning", markup=False)
        elif self.need.get("poll") and len(text) > flowy_events.MAX_TEXT:
            self.notify(f"the answer is over {flowy_events.MAX_TEXT} characters", severity="warning", markup=False)
        else:
            self.post_message(self.Answered(self, text))
