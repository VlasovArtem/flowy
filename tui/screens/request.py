"""A requested plan change: start a plan-only session for it, or withdraw it."""
from __future__ import annotations

import json
import pathlib
import sys

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, Static

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
if str(ROOT / "bin") not in sys.path:
    sys.path.insert(0, str(ROOT / "bin"))

import flowy_statefile  # noqa: E402

import agterm  # noqa: E402
import plan_requests
from board_model import format_time

from .close import failure, run_state
from .confirm import HINT, ButtonRow


def _fresh(st: dict) -> dict:
    """st updated with the state.json on disk; st itself when it cannot be read."""
    try:
        disk = flowy_statefile.load(pathlib.Path(st["_dir"]))
    except (OSError, ValueError):
        return st
    return {**st, **disk} if isinstance(disk, dict) else st


def _refusal(st: dict, rid: str) -> str:
    """Why request rid cannot be started or withdrawn now, else ""."""
    if not any(r["id"] == rid for r in plan_requests.open_plan_requests(st)):
        return f"{rid} is no longer open"
    live, complete = agterm.live_snapshot()
    if plan_requests.request_state(st, rid, live, complete)[0] in ("starting", "planning"):
        return f"{rid}: a session plans it"
    return ""


def start_planning(st: dict, rid: str) -> tuple[bool, str]:
    """Start a plan-only session for the open request rid: (started, message). Blocks: call from a thread worker."""
    st = _fresh(st)
    if why := plan_requests.ended(st):
        return False, why
    if not agterm.has_agterm(st["_ws"]):
        return False, "needs agterm"
    if why := _refusal(st, rid):
        return False, why
    with agterm.planner_lock(st):  # re-read the request under the lock, then reserve in plan_request
        st = _fresh(st)
        if why := plan_requests.ended(st) or _refusal(st, rid):
            return False, why
        kind = next(r["kind"] for r in plan_requests.open_plan_requests(st) if r["id"] == rid)
        sid, why = agterm.plan_request(st, rid, kind=kind)
    if sid is None:
        return False, f"{rid}: planner not started: {why}"
    return True, f"{rid}: planning started"


def withdraw(st: dict, rid: str) -> tuple[bool, str]:
    """Close the open request rid: (done, message). Blocks: call from a thread worker."""
    with agterm.planner_lock(st):
        st = _fresh(st)
        if why := _refusal(st, rid):
            return False, why
        done, why = run_state(st, "request-done", rid)
    if done is None or done.returncode != 0:
        return False, f"{rid} not withdrawn: {why or failure(done)}"
    return True, f"{rid} withdrawn"


class RequestDialog(ModalScreen):
    """A requested plan change with the buttons Start planning and Withdraw."""

    DEFAULT_CSS = """
    RequestDialog { align: center middle; }
    RequestDialog .hint { width: 100%; text-align: right; color: $text-muted; }
    """
    BINDINGS = [
        Binding("escape", "cancel", "Close"),
        Binding("ctrl+s", "start", "Start planning"),
    ]

    def __init__(self, st: dict, request: dict) -> None:
        super().__init__()
        self.st, self.request = st, request
        self.running = False

    def state_text(self) -> str:
        return plan_requests.request_state(self.st, self.request["id"], self.app.live, self.app.live_complete)[0]

    def compose(self) -> ComposeResult:
        # every dynamic value goes in as rich Text: Textual would parse a str as its own markup
        payload = self.request["payload"]
        deps = payload.get("depends_on")
        deps = " ".join(f"#{d}" for d in deps) if isinstance(deps, list) and deps else "-"
        title, body = plan_requests.request_summary(self.request)
        add = self.request.get("kind") != "revise-plan"
        with Vertical(classes="dialog"):
            with Vertical(classes="head"):
                yield Static(Text(f"{self.request['id']} · {title}\n"))
            with VerticalScroll(classes="body"):
                yield Static(Text(f"state: {self.state_text()}"))
                yield Static(Text(f"requested {format_time(self.request.get('since'))}"))
                if add:
                    yield Static(Text(f"depends on: {deps}\n"))
                yield Static(Text(body))
            with Vertical(classes="fixed"):
                yield Static(HINT, classes="hint")
                with ButtonRow(classes="buttons"):
                    yield Button("Close Esc", id="close")
                    yield Button("Withdraw", id="withdraw")
                    yield Button("Start planning ⌃s", id="start", variant="primary")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "start":
            self.action_start()
        elif event.button.id == "withdraw":
            self.run_action(withdraw)
        else:
            self.action_cancel()

    def action_cancel(self) -> None:
        if self.running:
            self.notify("running: wait for the result", severity="warning", markup=False)
        else:
            self.dismiss()

    def action_start(self) -> None:
        self.run_action(start_planning)

    def run_action(self, action) -> None:
        if self.running:
            return
        self.running = True
        for button in ("#withdraw", "#start"):
            self.query_one(button, Button).disabled = True
        self._run(action)

    @work(thread=True)
    def _run(self, action) -> None:
        try:
            result = action(self.st, self.request["id"])
        except Exception as e:  # the dialog must stay closable
            result = (False, f"{self.request['id']}: {type(e).__name__}: {e}")
        self.app.call_from_thread(self._done, *result)

    def _done(self, ok: bool, message: str) -> None:
        app = self.app
        self.running = False
        self.dismiss()  # FeatureScreen refreshes once no load runs
        app.notify(message, severity="information" if ok else "error", markup=False)
