"""The change-plan dialog (add a task, revise the plan) and sending a request to the orchestrator."""
from __future__ import annotations

import json
import re

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Input, RadioButton, RadioSet, SelectionList, Static, TextArea

import agterm
from board_model import task_order

from .base import orchestrator_session, rich_text, session_cell
from .close import failure, run_state
from .confirm import HINT, ButtonRow
from .plan_actions import request_payload

VERBS = {"add-task": "ADD-TASK", "revise-plan": "REVISE-PLAN", "retry": "RETRY", "start-task": "START"}
KINDS = {"add": "add-task", "revise": "revise-plan"}
WHAT_HAPPENS = ("\nWHAT HAPPENS\n"
                "The board writes nothing itself. It records the request and sends it to the orchestrator via "
                "flowy-msg; the orchestrator {} and asks you to approve it.")
NEW_SESSION_HAPPENS = ("\nWHAT HAPPENS\n"
                       "The board writes nothing itself. It records the request and starts a new flowy-feature "
                       "session for it; that session {} and asks you to approve it.")


def has_number(n: str) -> bool:
    """Whether the task key is a plain number: requests take no suffixed keys such as 2a."""
    return n.isdecimal() and str(int(n)) == n


def record_request(st: dict, kind: str, payload: dict) -> tuple[str | None, str]:
    """Record the request in state: (id, "") or (None, why it was not recorded). Blocks: call from a thread worker."""
    done, why = run_state(st, "request", kind, json.dumps(payload))
    if done is None or done.returncode != 0:
        return None, why or failure(done)
    rid = done.stdout.strip()
    if not re.fullmatch(r"r[0-9]+", rid):
        return None, "no request id was returned"
    return rid, ""


def send_request(st: dict, kind: str, payload: dict, new_session: bool = False) -> tuple[str | None, str, bool]:
    """Record the request and deliver it, or start a plan-only session for it (always, for add-task and revise-plan on a coordinator feature): (id or None, why, delivered).

    why tells why it was not recorded, or, with an id, why the planner did not start.

    Blocks: call from a thread worker. Only the id goes into the message."""
    rid, why = record_request(st, kind, payload)
    if rid is None:
        return None, why, False
    if agterm.coordinator_feature(st):  # the coordinator takes the request; a new task or a plan change also gets a plan-only session
        error = agterm.start_coordinator(st)
        if kind in ("add-task", "revise-plan") and agterm.has_agterm(st["_ws"]):
            sid, why = agterm.plan_request(st, rid, kind=kind)
            return rid, "" if sid else why, sid is not None
        return rid, error, not error
    if new_session:
        sid, error = agterm.plan_request(st, rid)
        return rid, error, sid is not None
    live, complete = agterm.live_snapshot()
    sent = agterm.deliver(st, f"{VERBS[kind]} {rid}", brief_kind="request", brief_ref=rid,
                          live=live, complete=complete)
    return rid, "", sent


def report(app, st: dict, rid: str | None, why: str, sent: bool) -> None:
    """Notify what send_request did; call on the app's thread."""
    if rid is None:
        app.notify(f"request not recorded: {why}", severity="error", markup=False)
        return
    outcome = "sent" if sent else f"recorded, planner not started: {why}" if why else "recorded but not delivered"
    app.notify(f"{st['feature']}: {rid} {outcome}", severity="information" if sent else "error", markup=False)
    app.action_refresh()


class ChangePlanDialog(ModalScreen):
    """Ask the orchestrator for a new task or a plan change; mode is "add" or "revise"."""

    DEFAULT_CSS = """
    ChangePlanDialog { align: center middle; }
    ChangePlanDialog .hint { width: 100%; text-align: right; color: $text-muted; }
    ChangePlanDialog #tabs { height: auto; }
    ChangePlanDialog #add-mode { margin-right: 2; }
    ChangePlanDialog #add, ChangePlanDialog #revise { height: auto; }
    ChangePlanDialog TextArea { height: 8; }
    ChangePlanDialog SelectionList { height: 6; }
    ChangePlanDialog #writer { width: 100%; }
    ChangePlanDialog .happens { border: round $panel; padding: 0 1; }
    """
    BINDINGS = [
        Binding("escape", "cancel", "Cancel"),
        Binding("ctrl+s", "send", "Send"),
        Binding("a", "mode('add')", "Add task", show=False),
        Binding("e", "mode('revise')", "Revise plan", show=False),
    ]

    def __init__(self, st: dict, mode: str) -> None:
        super().__init__()
        self.st, self.mode = st, mode
        self.sending = False

    def compose(self) -> ComposeResult:
        # every dynamic value goes in as rich Text: Textual would parse a str as its own markup
        tasks = self.st.get("tasks") or {}
        writer = rich_text(session_cell(self.app, orchestrator_session(self.st))).plain
        orchestrator = agterm.tries_orchestrator(self.st, self.app.live, self.app.live_complete)
        coordinator = agterm.coordinator_feature(self.st)
        numbers = sorted(filter(has_number, tasks), key=task_order)
        with Vertical(classes="dialog"):
            with Vertical(classes="head"):
                yield Static(Text(f"Change the plan of {self.st['feature']}\n"))
                with Horizontal(id="tabs"):
                    yield Button("a · Add task", id="add-mode")
                    yield Button("e · Revise plan", id="revise-mode")
            with VerticalScroll(classes="body"):
                with Vertical(id="add"):
                    yield Static("Task title")
                    yield Input(placeholder="title", id="title")
                    yield Static("What it should do")
                    yield TextArea(id="what")
                    if numbers:
                        yield Static("Depends on")
                        yield SelectionList(*((f"task {n}", int(n)) for n in numbers))
                    yield Static("Who writes the task plan")
                    with RadioSet(id="writer"):
                        yield RadioButton(Text(f"orchestrator session {writer}"),
                                          value=orchestrator and not coordinator, disabled=coordinator)
                        yield RadioButton(Text("a new flowy-feature session"), value=coordinator or not orchestrator)
                    yield Static("", id="happens", classes="happens")
                with Vertical(id="revise"):
                    yield Static("what to change in the plan")
                    yield TextArea(id="text")
                    yield Static(Text(NEW_SESSION_HAPPENS.format("revises 1_plan.md") if coordinator
                                          else WHAT_HAPPENS.format("revises 1_plan.md")), classes="happens")
            with Vertical(classes="fixed"):
                yield Static(HINT, classes="hint")
                with ButtonRow(classes="buttons"):
                    yield Button("Cancel Esc", id="cancel")
                    yield Button("Send ⌃s", id="send", variant="primary")

    def on_mount(self) -> None:
        self.action_mode(self.mode)

    def new_session(self) -> bool:
        """Whether a new session writes the task plan; revising keeps to the orchestrator."""
        if self.mode == "revise":
            return agterm.coordinator_feature(self.st)
        return self.query_one("#writer", RadioSet).pressed_index == 1

    def show_writer(self) -> None:
        """WHAT HAPPENS and the send button follow the mode and the chosen writer."""
        new = self.new_session()
        happens = NEW_SESSION_HAPPENS.format("writes tasks/<n>/0_plan.md") if new else WHAT_HAPPENS.format("writes tasks/<n>/0_plan.md")
        self.query_one("#happens", Static).update(Text(happens))
        self.query_one("#send", Button).label = f"Send to {'a new session' if new else 'orchestrator'} ⌃s"
        self.query_one(ButtonRow).fit()

    def on_radio_set_changed(self, _event) -> None:
        self.show_writer()

    def action_mode(self, mode: str) -> None:
        self.mode = mode
        for name in KINDS:
            self.query_one(f"#{name}").display = name == mode
            self.query_one(f"#{name}-mode", Button).variant = "primary" if name == mode else "default"
        self.query_one("#title" if mode == "add" else "#text").focus()
        self.show_writer()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "send":
            self.action_send()
        elif event.button.id == "cancel":
            self.action_cancel()
        else:
            self.action_mode(event.button.id.removesuffix("-mode"))

    def action_cancel(self) -> None:
        if self.sending:
            self.notify("sending: wait for the result", severity="warning", markup=False)
        else:
            self.dismiss()

    def payload(self) -> tuple[dict, str]:
        """(request payload, "") or ({}, what is missing)."""
        if self.mode == "revise":
            return request_payload("revise", text=self.query_one("#text", TextArea).text)
        depends = (n for box in self.query(SelectionList) for n in box.selected)
        return request_payload("add", title=self.query_one("#title", Input).value,
                               what=self.query_one("#what", TextArea).text, depends=depends)

    def action_send(self) -> None:
        if self.sending:
            return
        payload, missing = self.payload()
        if missing:
            self.notify(missing, severity="warning", markup=False)
            return
        self.sending = True
        self.query_one("#send", Button).disabled = True
        self._send(KINDS[self.mode], payload, self.new_session())

    @work(thread=True)
    def _send(self, kind: str, payload: dict, new_session: bool) -> None:
        self.app.call_from_thread(self._sent, *send_request(self.st, kind, payload, new_session))

    def _sent(self, rid: str | None, why: str, sent: bool) -> None:
        self.sending = False
        app = self.app
        if rid is None:
            self.query_one("#send", Button).disabled = False
        else:  # recorded: sending again would record it twice
            self.dismiss()
        report(app, self.st, rid, why, sent)
