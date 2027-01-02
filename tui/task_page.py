"""The Textual page of one task: header, status, Pause and Start, stage buttons, follow/pin log area.

Reads through bin/flowy_task_view.py; writes no file and
calls no flowy-msg. It records only the answer, a pause and a start, through `flowy-state` (ADR 0051, 0059). The pin
lives in memory only."""
from __future__ import annotations

import pathlib
import shlex
import signal
import subprocess
import sys
import threading

from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button, DataTable, Markdown, RichLog, Static

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "bin"))
import agterm  # noqa: E402
from flowy_config import ConfigError, feature_workspace  # noqa: E402
import board_links  # noqa: E402
import json  # noqa: E402
import re  # noqa: E402
import headless  # noqa: E402,F401
import flowy_task_status  # noqa: E402
import flowy_task_view as tv  # noqa: E402
import flowy_engine  # noqa: E402
import flowy_statefile  # noqa: E402
from task_header import TaskDetails, TaskHeader, detail_fields, header_fields  # noqa: E402
from screens.answer import AnswerForm, record_answer  # noqa: E402,F401
from screens.close import failure, run_state  # noqa: E402,F401
from screens.confirm import ConfirmDialog  # noqa: E402,F401
from theme import BLUE, FLOWY_THEME, GREEN, NARROW_COLS, RED, SHARED_CSS, YELLOW  # noqa: E402

TICK_NEED = ("tq-", "dep-")  # needs of the tick scheduler: the page answers these
GROUP = "attempt:"  # key prefix of the attempt group rows of the journal

STATUS_COLOURS = {"red": RED, "green": GREEN, "blue": BLUE, "yellow": YELLOW}
REQUEST_ID = re.compile(r"r[0-9]+")

PAGE_CSS = """
#controls { height: 1; padding: 0 1; }
#task-status { width: auto; margin-right: 2; }
#controls Button { height: 1; min-width: 0; border: none; padding: 0 1; margin-right: 1; }
#stages { height: auto; padding: 0 1; }
#stages Button { height: 1; min-width: 0; border: none; padding: 0 1; margin-right: 1; }
#stages Button.-shown { background: $block-cursor-background; text-style: bold; }
#strip-line { height: 1; padding: 0 1; }
#need-panel { height: auto; padding: 0 1; border: round $warning; }
#facts-line { height: auto; padding: 0 1; }
#log, #journal { height: 1fr; padding: 0 1; }
#plan { height: 1fr; padding: 0 1; }
#hints { height: 1; padding: 0 1; }
#hints Static { width: auto; margin-right: 2; }
.-narrow #stages Button { padding: 0; margin-right: 1; }
.-narrow #controls Button { padding: 0; }
"""


def plan_markdown(text: str) -> str:
    """The plan without its YAML front matter; `no plan yet` when nothing is left."""
    lines = text.split("\n")
    if lines and lines[0].rstrip() == "---":
        for i in range(1, len(lines)):
            if lines[i].rstrip() == "---":
                text = "\n".join(lines[i + 1:])
                break
    return text.strip("\n").rstrip() or "no plan yet"


class HintLink(Static):
    """A clickable hint entry that runs an app action."""

    def __init__(self, label: str, action: str, **kw) -> None:
        super().__init__(label, **kw)
        self.target = action

    async def on_click(self, event) -> None:
        if getattr(event, "button", 1) == 1 and getattr(event, "chain", 1) == 1:
            event.stop()
            await self.app.run_action(self.target)


LAUNCH_WAIT = 1.5  # an opened tool that exits nonzero within this time is a failure; one still running is the review


def default_opener(fdir, n, need_id):
    """Ask flowy-task-view which command opens the need and start it; the opened tool answers, not the page.

    Returns None when a tool was started, else the text to show (the board hint). Raises RuntimeError with one line."""
    script = pathlib.Path(__file__).resolve().parent.parent / "bin" / "flowy-task-view"
    r = subprocess.run([sys.executable, str(script), str(fdir), str(n), f"--open-need={need_id}"],
                       capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL)
    if r.returncode != 0:
        lines = (r.stderr or r.stdout).strip().splitlines()
        raise RuntimeError(lines[-1] if lines else "open-need failed")
    cmd = r.stdout.strip()
    if not cmd.startswith("run: "):
        return cmd or None
    proc = subprocess.Popen(shlex.split(cmd[5:]), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True, start_new_session=True)
    try:
        err = proc.communicate(timeout=LAUNCH_WAIT)[1]
    except subprocess.TimeoutExpired:  # the interactive review is running: reap it in the background
        threading.Thread(target=proc.communicate, daemon=True).start()
        return None
    if proc.returncode != 0:
        lines = (err or "").strip().splitlines()
        raise RuntimeError(f"exit {proc.returncode}: {lines[-1]}" if lines else f"exit {proc.returncode}")
    return None


class AnswerDialog(ModalScreen):
    """The answer form of a tick-scheduler question, over the page."""

    DEFAULT_CSS = """
    AnswerDialog { align: center middle; }
    AnswerDialog > AnswerForm { width: 90%; max-width: 100; height: 90%; border: round $accent; background: $surface; }
    """

    def __init__(self, st: dict, need: dict) -> None:
        super().__init__()
        self.st, self.need = st, need

    def compose(self) -> ComposeResult:
        yield AnswerForm(self.st, self.need, Text(f"{self.need['id']} · task {self.need.get('task', '')}"))

    def on_mount(self) -> None:
        for b in self.query("#jump"):
            b.display = False
        self.query_one(AnswerForm).focus_input()

    def leave_form(self) -> None:
        self.dismiss(None)

    def action_jump(self) -> None:
        pass

    def on_answer_form_answered(self, event) -> None:
        event.stop()
        options = [str(o) for o in self.need.get("options") or []]
        if str(self.need.get("id", "")).startswith("dep-") and event.text not in options:
            # the scheduler accepts exactly one option: a note or free text would reopen the question
            self.notify("a dependency question takes exactly one of its options: choose one and leave the note empty",
                        severity="warning", markup=False)
            return
        self.dismiss(event.text)


def pause_task(st: dict, n: int) -> tuple[str, str]:
    """Pause task n through `flowy-state`: (severity, text). Blocks: call from a worker."""
    done, why = run_state(st, "pause", str(n))
    if done is None:
        return "error", f"pause failed: {why}"
    if done.returncode == 0:
        return "information", f"task {n} paused"
    if done.returncode == 124:
        return "warning", f"task {n}: the pause is queued for the coordinator"
    return "error", failure(done)


def _open_retry(st: dict, n: int) -> str:
    """The id of an open `retry` request of task n in the current state.json, else ""."""
    try:
        state = flowy_statefile.load(pathlib.Path(st["_dir"]))
    except (OSError, ValueError, KeyError, TypeError):
        return ""
    for r in state.get("requests") or [] if isinstance(state, dict) else []:
        if isinstance(r, dict) and r.get("kind") == "retry" and r.get("status") == "open" \
                and str((r.get("payload") or {}).get("task")) == str(n) and REQUEST_ID.fullmatch(str(r.get("id", ""))):
            return str(r["id"])
    return ""


def start_task(st: dict, n: int) -> tuple[str, str]:
    """Record a retry for task n (or use its open one) and start the engine: (severity, text). Blocks.
    A tick task is refused before anything is written."""
    try:
        stored = flowy_statefile.load(pathlib.Path(st["_dir"]))
    except (OSError, ValueError, KeyError, TypeError):
        stored = st
    if flowy_engine.task_engine(stored, n) == "tick":
        return "error", flowy_engine.tick_refusal(st["_dir"], n)
    rid = _open_retry(st, n)
    if not rid:
        done, why = run_state(st, "request", "retry", json.dumps({"task": n}))
        if done is None:
            return "error", f"start failed: {why}"
        if done.returncode == 124:
            return "warning", f"task {n}: the start is queued for the coordinator"
        if done.returncode != 0:
            return "error", failure(done)
        rid = done.stdout.strip().splitlines()[-1].strip() if done.stdout.strip() else ""
        if not REQUEST_ID.fullmatch(rid):
            return "error", f"start failed: unexpected answer: {done.stdout.strip()[:80]!r}"
    severity, text = headless.start_tick(st, n, rid, {"task": n})
    return severity, text or f"task {n} started"


def _workspace_repo(fdir) -> str:
    """`github.repo` of the workspace flowy.yaml, "" when unknown."""
    cfg = pathlib.Path(fdir).resolve().parent.parent / "flowy.yaml"
    try:
        out = subprocess.run(["yq", "-r", '.github.repo // ""', str(cfg)], capture_output=True, text=True,
                             timeout=5, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return ""
    return out.stdout.strip() if out.returncode == 0 else ""


class TaskPage(App):
    TITLE = "flowy task"
    CSS = SHARED_CSS + PAGE_CSS
    ENABLE_COMMAND_PALETTE = False
    BINDINGS = [Binding(str(i + 1), f"pin('{s}')", tv.LABELS[s], show=False, priority=True)
                for i, s in enumerate(tv.STAGES)] + [
        Binding("0", "unpin", "Follow", show=False, priority=True),
        Binding("f", "unpin", "Follow", show=False, priority=True),
        Binding("left", "move(-1)", "Previous stage", show=False, priority=True),
        Binding("right", "move(1)", "Next stage", show=False, priority=True),
        Binding("a", "open_need", "Open need", show=False, priority=True),
        Binding("p", "open_pr", "PR", show=False, priority=True),
        Binding("z", "pause_task", "Pause", show=False, priority=True),
        Binding("s", "start_task", "Start", show=False, priority=True),
        Binding("l", "toggle_raw", "Raw log", show=False, priority=True),
        Binding("q", "quit", "Quit", show=False, priority=True)]

    def __init__(self, fdir, n, pin=None, interval=2.0, opener=None):
        super().__init__()
        self.opener = opener  # callable(fdir, n, need_id) that opens the need where it is answered
        self.fdir, self.n, self.pinned, self.interval = pathlib.Path(fdir), int(n), pin, interval
        self.status = flowy_task_status.Status(self.fdir, self.n)
        self._lock = threading.Lock()  # one load at a time; held only for file reads, never for agtermctl
        self._slock = threading.Lock()  # guards the status hand-off below
        self._pending = None  # the newest view not yet sent to Status (older ones are dropped)
        self._runner = False  # a status thread is running
        self._closing = False
        self._shown = None
        self.raw = False
        self.selected = None  # id of the journal row (action) under the cursor
        self._rows_key = None
        self.stage_now = None  # the stage the page shows now
        self._plan_text = None
        self._acting = False  # a pause or a start is in progress
        self._controls = {"pause": False, "start": False, "why": ""}

    def check_action(self, action: str, parameters) -> bool | None:
        """The page keys are priority bindings and reach through a modal: keep them out while one is open."""
        if action in ("pin", "unpin", "move", "open_need", "open_pr", "toggle_raw", "quit",
                      "pause_task", "start_task") \
                and isinstance(self.screen, ModalScreen):
            return False
        return True

    def compose(self) -> ComposeResult:
        yield TaskHeader({}, id="task-header")
        yield TaskDetails({}, id="task-details")
        with Horizontal(id="controls"):
            yield Static("", id="task-status")
            for label, wid in (("Pause", "pause-task"), ("Start", "start-task")):
                b = Button(label, id=wid, compact=True, disabled=True)
                b.can_focus = False
                b.active_effect_duration = 0
                yield b
        yield Static("", id="strip-line")
        with Horizontal(id="stages"):
            for i, stage in enumerate(tv.STAGES):
                b = Button(tv.LABELS[stage], id=f"stage-{stage}", compact=True)
                b.can_focus = False
                b.active_effect_duration = 0
                yield b
        yield Static("", id="need-panel")
        yield VerticalScroll(Markdown("", id="plan-md"), id="plan")
        yield DataTable(id="journal", cursor_type="row")
        yield RichLog(id="log", max_lines=tv.TAIL, wrap=True, markup=False, highlight=False)
        yield Static("", id="facts-line")  # below the journal: the rows come first
        with Horizontal(id="hints"):
            yield HintLink("a answer", "open_need")
            yield HintLink("p PR", "open_pr")
            yield HintLink("l raw log", "toggle_raw")
            yield HintLink("q quit", "quit")

    def on_mount(self) -> None:
        self.register_theme(FLOWY_THEME)
        self.theme = FLOWY_THEME.name
        self.fit_layout(self.size.width)
        for sig in (signal.SIGTERM, signal.SIGINT):
            try:
                self._loop_signal(sig)
            except (NotImplementedError, RuntimeError, ValueError):
                pass
        self.refresh_now()
        self.set_interval(self.interval, self.refresh_now)

    def _loop_signal(self, sig) -> None:
        import asyncio
        asyncio.get_running_loop().add_signal_handler(sig, self.exit)

    def on_unmount(self) -> None:
        with self._slock:
            self._closing = True
            self._pending = None
            idle = not self._runner
        if idle:
            self.status.clear()  # else the status thread clears after its in-flight write

    def on_resize(self, event) -> None:
        self.fit_layout(event.size.width)

    def fit_layout(self, width: int) -> None:
        narrow = width < NARROW_COLS
        flipped = narrow != self.has_class("-narrow")
        self.set_class(narrow, "-narrow")
        if flipped:
            self._rows_key = None
            try:
                self.query_one(TaskHeader)
                self.refresh_now()
            except Exception:  # noqa: BLE001 - not composed yet
                pass
        try:
            self.query_one(TaskHeader).refresh(layout=True)
        except Exception:  # noqa: BLE001 - not composed yet
            pass

    # -- pin
    def action_pin(self, stage: str) -> None:
        self.pinned = stage
        self.refresh_now()

    def action_unpin(self) -> None:
        self.pinned = None
        self.refresh_now()

    def action_move(self, step: int) -> None:
        now = self.pinned or self.stage_now or tv.STAGES[0]
        i = tv.STAGES.index(now) if now in tv.STAGES else 0
        self.action_pin(tv.STAGES[min(max(i + step, 0), len(tv.STAGES) - 1)])

    def action_toggle_raw(self) -> None:
        self.raw = not self.raw
        self._shown = None
        self.refresh_now()

    def _state_for_answer(self, view) -> dict | None:
        """The state an action acts on, with the registered workspace name; None (and a message) when the feature has
        no registered owner, so no action starts under another workspace's name."""
        fdir = self.fdir.resolve()
        try:
            name = feature_workspace(fdir)[0]
        except ConfigError as err:
            self.notify(str(err), severity="error", markup=False)
            return None
        if name is None:
            self.notify(f"{fdir} is in no registered workspace", severity="error", markup=False)
            return None
        return {**view.state, "_dir": fdir, "_ws": name, "feature": fdir.name}

    def action_open_need(self) -> None:
        view = tv.load(self.fdir, self.n)
        panel = tv.need_panel(view)
        if not panel:
            self.notify("no open need", markup=False)
            return
        need = tv.open_need(view)
        answers = bool(need.get("poll") and (panel["id"].startswith(TICK_NEED) or need.get("kind") == "visual-ok"))
        st = None
        if panel["kind"] == "visual-ok" or answers:
            st = self._state_for_answer(view)
            if st is None:
                return
        if panel["kind"] == "visual-ok":
            self._show_images(st["_ws"], tv.visual_images(view.task_dir))
        if answers:
            self.push_screen(AnswerDialog(st, need), callback=lambda text: text and self._answer(st, need, text))
        else:
            self._open_need(panel["id"])

    @work(thread=True)
    def _show_images(self, ws: str, rows: list) -> None:
        if not agterm.show_visual(ws, rows):
            self._say("agterm refused the overlay", "error")

    def _say(self, message: str, severity: str = "information") -> None:
        try:
            self.call_from_thread(self.notify, message, severity=severity, markup=False)
        except Exception:  # noqa: BLE001 - the app is closing
            pass

    def _question_changed(self, st: dict, need: dict) -> str:
        """"" while the need of the dialog is still the open, unanswered need with the same text and options."""
        view = tv.load(self.fdir, self.n)
        now = next((x for x in view.state.get("needs") or []
                    if isinstance(x, dict) and x.get("id") == need["id"]), None)
        if now is None:
            return f"{need['id']} is gone"
        if "answer" in now:
            return f"{need['id']} is already answered"
        if now.get("text") != need.get("text") or now.get("options") != need.get("options"):
            return f"{need['id']} changed: open it again"
        return ""

    @work(thread=True, exclusive=False)
    def _answer(self, st: dict, need: dict, text: str) -> None:
        """Record the answer, then start the coordinator: only after the record was accepted."""
        nid = need["id"]
        try:
            changed = self._question_changed(st, need)
            if changed:
                self._say(f"answer not recorded: {changed}", "error")
                self.call_from_thread(self.refresh_now)
                return
            stored, error = record_answer(st, nid, text)
        except Exception as e:  # noqa: BLE001
            self._say(f"answer not recorded: {e}", "error")
            return
        if stored is None:
            self._say(f"answer not recorded: {error}", "error")
            return
        try:
            error = agterm.trigger_tick(st)
        except Exception as e:  # noqa: BLE001
            error = str(e)
        if error:
            self._say(f"{nid} recorded, coordinator not started: {error}", "warning")
        else:
            self._say(f"{nid} recorded")
        try:
            self.call_from_thread(self.refresh_now)
        except Exception:  # noqa: BLE001
            pass

    def action_open_pr(self) -> None:
        self._open_pr()

    @work(thread=True, exclusive=False)
    def _open_pr(self) -> None:
        try:
            view = tv.load(self.fdir, self.n)
            pr = view.task.get("pr")
            if pr in (None, ""):
                self._say("no PR yet", "warning")
                return
            repo = view.state.get("github_repo") or _workspace_repo(self.fdir)
            url = board_links.pr_url(repo, pr)
            if not url:
                self._say(f"cannot open PR {pr}: no valid github_repo or PR number", "warning")
            elif not board_links.open_url(url):
                self._say(f"Could not open URL: {url}", "error")
        except Exception as e:  # noqa: BLE001
            self._say(f"PR not opened: {e}", "error")

    @work(thread=True, exclusive=False)
    def _open_need(self, need_id: str) -> None:
        """Run the opener (never answers): a failure is one line in the task log."""
        try:
            hint = (self.opener or default_opener)(str(self.fdir), self.n, need_id)
        except Exception as e:  # noqa: BLE001
            self.status.log(f"open need {need_id} failed: {e}")
            return
        if hint:  # no tool to open: show how to answer it
            try:
                self.call_from_thread(self.notify, str(hint), timeout=20)
            except Exception:  # noqa: BLE001 - the app is closing
                pass

    # -- pause and start
    def _gate(self, key: str):
        """The view when the control may act, else None (a notice says why); nothing acts through a dialog or while busy."""
        if self._acting or isinstance(self.screen, ModalScreen):
            return None
        view = tv.load(self.fdir, self.n)
        ctl = tv.controls(view)
        if not ctl[key]:
            self.notify(ctl["why"] or f"task {self.n} is {tv.task_status(view)[0]}: {key} is not available",
                        severity="warning", markup=False)
            return None
        return view

    def action_pause_task(self) -> None:
        if self._gate("pause") is None:
            return
        self.push_screen(ConfirmDialog(
            f"Pause task {self.n}?",
            ["The current step stops now and runs again from its beginning when you press Start.",
             "Commits and changes in the worktree stay."], "Pause"), self._pause_chosen)

    def _pause_chosen(self, ok) -> None:
        if ok is not True or self._acting or self._gate("pause") is None:
            return
        st = self._state_for_answer(tv.load(self.fdir, self.n))
        if st is None:
            return
        self._acting = True
        self._control(lambda: pause_task(st, self.n))

    def action_start_task(self) -> None:
        view = self._gate("start")
        if view is None:
            return
        choice = tv.start_choice(view)
        if choice == "answer":
            self.action_open_need()
        elif choice == "nothing":
            self.notify("nothing to continue: start it from the board", severity="warning", markup=False)
        else:
            st = self._state_for_answer(view)
            if st is None:
                return
            self._acting = True
            if choice == "engine":
                self._control(lambda: self._engine(st))
            else:
                self._control(lambda: start_task(st, self.n))

    def _engine(self, st: dict) -> tuple[str, str]:
        error = agterm.trigger_tick(st)
        return ("error", error) if error else ("information", f"task {self.n}: engine started")

    @work(thread=True, exclusive=False)
    def _control(self, call) -> None:
        """Run a pause or a start off the UI thread, say its result, refresh, and free the controls."""
        try:
            severity, text = call()
        except Exception as e:  # noqa: BLE001 - a worker error would end the app
            severity, text = "error", str(e) or type(e).__name__
        finally:
            self._acting = False
        self._say(text, severity)
        try:
            self.call_from_thread(self.refresh_now)
        except Exception:  # noqa: BLE001 - the app is closing
            pass

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "pause-task":
            self.action_pause_task()
            return
        if event.button.id == "start-task":
            self.action_start_task()
            return
        stage = (event.button.id or "").removeprefix("stage-")
        if stage in tv.STAGES:
            self.action_pin(stage)

    # -- refresh
    def refresh_now(self) -> None:
        self._refresh()

    @work(thread=True)
    def _refresh(self) -> None:
        with self._lock:
            view = tv.load(self.fdir, self.n)
            fields = header_fields(view)
            details = detail_fields(view)
            active = tv.active_stage(view)
            shown = self.pinned or active
            rows = tv.journal(view, shown) if shown and shown != "plan" else []
            selected = self.selected if any(r["id"] == self.selected for r in rows) else None
            if shown == "plan":
                try:
                    raw_plan = (view.task_dir / "0_plan.md").read_text(encoding="utf-8", errors="replace")
                except OSError:
                    raw_plan = ""
                text = plan_markdown(raw_plan)
            elif self.raw and selected:  # the log of the selected step, with its own missing-log state
                text = tv.action_log(view, selected)
            else:
                text = tv.stage_log(view, shown) if shown else "no log yet"
            facts = tv.stage_facts(view, shown) if shown else []
            marks = tv.strip(view)
            need = tv.need_panel(view)
            ctl = tv.controls(view)
            if need:  # the hint and `a` use one predicate: a polled tq-/dep- need
                need = {**need, "poll": bool((tv.open_need(view) or {}).get("poll"))}
        self._submit_status(view)  # agtermctl may hang: it never delays the page below
        try:
            self.call_from_thread(self._apply, fields, shown, text, rows, facts, details, marks, need, ctl)
        except Exception:  # noqa: BLE001 - the app is closing
            pass

    def _submit_status(self, view) -> None:
        """Hand the newest view to the status thread; views queued behind a slow call are replaced, not stacked."""
        with self._slock:
            if self._closing:
                return
            self._pending = view
            if self._runner:
                return
            self._runner = True
        threading.Thread(target=self._status_loop, name="task-status").start()

    def _status_loop(self) -> None:
        while True:
            with self._slock:
                view, self._pending = self._pending, None
                if view is None or self._closing:
                    self._runner = False
                    final = self._closing
                    break
            self.status.update(view)
        if final:
            self.status.clear()

    def on_data_table_row_highlighted(self, event) -> None:
        key = event.row_key.value if event.row_key is not None else None
        if key is not None and key != self.selected and not str(key).startswith(GROUP):
            self.selected = key
            if self.raw:
                self._shown = None
                self.refresh_now()

    def _apply(self, fields: dict, shown, text: str, rows=(), facts=(), details=None, marks=(), need=None, ctl=None) -> None:
        if shown != self.stage_now:
            self.selected = None
        self.stage_now = shown
        self.query_one(TaskHeader).update_fields(fields)
        self.query_one(TaskDetails).update_fields(details or {})
        self._controls = ctl or self._controls
        self.query_one("#task-status", Static).update(
            Text(str(fields.get("status", "")), style=STATUS_COLOURS.get(str(fields.get("colour")), ""),
                 no_wrap=True))
        self.query_one("#pause-task", Button).disabled = not self._controls["pause"]
        self.query_one("#start-task", Button).disabled = not self._controls["start"]
        narrow = self.has_class("-narrow")
        mark_of = dict(marks)
        for i, stage in enumerate(tv.STAGES):
            b = self.query_one(f"#stage-{stage}", Button)
            b.set_class(stage == shown, "-shown")
            b.label = f"{i + 1}{mark_of.get(stage, '')}" if narrow else tv.LABELS[stage]
        self.query_one("#strip-line").display = not narrow
        self.query_one("#strip-line", Static).update(Text(" ".join(m for _, m in marks), no_wrap=True,
                                                          overflow="ellipsis"))
        panel = self.query_one("#need-panel", Static)
        if need:
            body = Text(f"need {need['id']} ({need['kind']}) since {need['since']}\n", style="bold")
            body.append(need["text"])
            for i, o in enumerate(need["options"], 1):
                body.append(f"\n  {i}. {o}")
            for line in need.get("images", []):
                body.append("\n" + line)
            here = bool(need.get("poll")) and (need["id"].startswith(TICK_NEED) or need["kind"] == "visual-ok")
            body.append("\n[a] answer here" if here else "\n[a] open where it is answered", style="dim")
            panel.update(body)
        panel.display = bool(need)
        line = "  ·  ".join(f"{k} {v}" for k, v in facts)
        self.query_one("#facts-line", Static).update(Text(line, no_wrap=True, overflow="ellipsis"))
        self.query_one("#facts-line").display = bool(line) and not self.raw
        use_journal = bool(rows) and not self.raw
        table, log = self.query_one("#journal", DataTable), self.query_one("#log", RichLog)
        plan = self.query_one("#plan")
        is_plan = shown == "plan"
        table.display, log.display = use_journal and not is_plan, not use_journal and not is_plan
        plan.display = is_plan
        if is_plan:
            self._rows_key = None  # the journal is rebuilt on return, the cursor restarts on its first step
            if text != self._plan_text:
                self._plan_text = text
                self.query_one("#plan-md", Markdown).update(text)
            return
        columns = ("step", "status", "duration", "cost") if narrow else (
            "step", "status", "start", "duration", "cost", "outcome", "attempt")
        rows_key = (shown, narrow, tuple(tuple(r.items()) for r in rows))
        if rows_key != self._rows_key:  # rebuild only when the rows changed; the cursor stays on its action id
            self._rows_key = rows_key
            table.clear(columns=True)
            table.add_columns(*columns)
            keys, last = [], None
            for r in rows:
                if len({x["attempt"] for x in rows}) > 1 and r["attempt"] != last:  # the group line of an attempt
                    last = r["attempt"]
                    table.add_row(f"attempt {last}", *[""] * (len(columns) - 1), key=f"{GROUP}{last}")
                    keys.append(f"{GROUP}{last}")
                table.add_row(*(str(r[k]) for k in columns), key=r["id"])
                keys.append(r["id"])
            ids = [r["id"] for r in rows]
            if self.selected in ids:
                table.move_cursor(row=keys.index(self.selected), animate=False)
            elif ids:
                self.selected = ids[0]
                table.move_cursor(row=keys.index(ids[0]), animate=False)
        key = (shown, text, self.raw)
        if key == self._shown:
            return
        self._shown = key
        log.clear()
        for ln in text.splitlines():
            log.write(Text.from_ansi(ln.replace("\r", "")), scroll_end=True)
