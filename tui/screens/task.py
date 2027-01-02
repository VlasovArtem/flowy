"""The Task screen: stage timeline, facts and file views."""
from __future__ import annotations

import json
import os
import pathlib
import re
import subprocess
import threading

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, HorizontalScroll, Vertical, VerticalScroll
from textual.widgets import OptionList, Static
from textual.widgets.option_list import Option

import agterm
import board_links
import flowy_task_view as tv
from flowy_launch import script_argv
import flowy_engine  # noqa: E402
import flowy_statefile  # noqa: E402
import headless
from board_links import esc
from board_model import DEFAULT_STALE_AFTER, LABEL, TIMELINE, format_time, task_cost, task_graph, task_is_stale, timeline
from task_header import TaskHeader, details, header_fields
from theme import BLUE, DIM, GREEN, YELLOW

from .base import ClickAction, FeatureScreenBase, HeaderBar, repo_name, rich_text, session_cell
from .change_plan import has_number, record_request, report, send_request
from .close import CloseDialog, fresh_tasks
from .confirm import ConfirmDialog
from .footer import BoardFooter
from .start import REFUSED, StartDialog

FILES = {"p": ("0_plan.md", "plan"), "r": ("review.md", "review"), "o": ("result.md", "result"),
         "l": ("log.md", "log")}
NEXT = {"todo": "press s to start the task, or start it from the feature's orchestrator",
        "implementation": "wait for the implementer; l shows the log; s to continue if its session is gone",
        "ai-review": "wait for the reviewers; r shows the review",
        "pr-review": "review the PR (u), then merge it",
        "testing": "test the change, then merge",
        "release-ready": "merge the PR (u), then release the feature",
        "merged": "release the feature",
        "released": "nothing, the task is released",
        "failed": "read the log (l) and the note, then retry or close, or s to continue",
        "blocked": "answer what the task waits for, or s to continue",
        "stalled": "check the session (j) and resume the task, or s to continue",
        "closed": "nothing, the task is closed"}

DUPLICATE = "start already requested"

# held from the running check and the shared-folder check until the request is recorded, so two starts cannot both pass them
_start_lock = threading.Lock()


def running_state(st: dict, n: str) -> tuple[str, str | None, dict[str, dict]] | None:
    """("live", session or None for a headless pid, snapshot), ("unknown", session, snapshot), or None
    when task n is not running. The snapshot is the one that gave the answer (empty for a headless pid).

    Blocks: call from a thread worker."""
    if headless.headless_alive(st["_dir"] / "tasks" / n) is not None:
        return "live", None, {}
    sid = (fresh_tasks(st).get(n) or {}).get("session")
    if not sid or not agterm.has_agterm(st["_ws"]):
        return None
    live, complete = agterm.live_snapshot()
    info = agterm.live_info(sid, live)
    if agterm.is_live(info):
        return "live", sid, live
    return ("unknown", sid, live) if info is None and not complete else None


def running_refusal(running: tuple[str, str | None, dict[str, dict]], n: str) -> str:
    if running[0] == "live":
        return "already running"
    return f"cannot verify: the session of task {n} may be live"


def gate_refusal(st: dict, n: int) -> str:
    """headless.start_gate, with a crash reported as a refusal. Blocks: call from a thread worker."""
    try:
        return headless.start_gate(st, n)
    except Exception as e:  # noqa: BLE001 - an unhandled worker error would exit the app
        return f"start gate failed: {e}"


def shared_folder_conflict(st: dict, n: str, worktree: bool) -> str | None:
    """Why the current folder cannot be shared with the other running coordinators, else None.

    A current-folder start needs no other coordinator; a worktree start needs none in the current folder.
    A coordinator is running, or about to run while its start request is open. Call before this start's
    request is recorded. Blocks: call from a thread worker."""
    unknown = "cannot verify running coordinators"
    try:
        state = flowy_statefile.load(st["_dir"])
    except (OSError, ValueError):
        return f"{unknown}: state.json unreadable"
    starting = {str(p.get("task")) for r in state.get("requests") or []
                if r.get("kind") == "start-task" and r.get("status") == "open"
                and (p := r.get("payload") or {}) and (not worktree or p.get("worktree") is False)}
    others = {k: t for k, t in (state.get("tasks") or {}).items()
              if k != n and t.get("stage") not in ("merged", "released", "closed")
              and (not worktree or t.get("run_in") == "checkout" or k in starting)}
    live, complete = (agterm.live_snapshot() if any(t.get("session") for t in others.values())
                      else ({}, True))
    unseen = None
    for k, t in others.items():
        sid = t.get("session")
        info = agterm.live_info(sid, live) if sid else None
        if (k in starting or headless.headless_alive(st["_dir"] / "tasks" / k) is not None
                or agterm.is_live(info)):
            if worktree:
                return f"cannot start: task {k} is running in the current folder"
            return f"cannot start in the current folder: task {k} is running"
        if sid and info is None and not complete:
            unseen = k
    return f"{unknown}: the session of task {unseen} may be live" if unseen else None


def start_refusal(st: dict, n: int, worktree: bool, gate: bool = True) -> str:
    """Why task n must not be started from the board now, or "": it runs, the folder is taken, or the start gate.

    A coordinator task has no gate here (`gate=False`): the coordinator checks it. Blocks: call from a thread worker."""
    if running := running_state(st, str(n)):
        return running_refusal(running, str(n))
    return shared_folder_conflict(st, str(n), worktree) or (gate_refusal(st, n) if gate else "")


def stage_refusal(stage: str) -> str:
    """Why a task in this stage cannot be started from the board, or ""."""
    return f"cannot start: task is {stage}" if stage in REFUSED else ""


def open_start_request(st: dict, n: str) -> str | None:
    """The id of the start request for task n that the orchestrator has not handled yet."""
    if not has_number(n):
        return None
    return next((r.get("id") for r in st.get("requests") or []
                 if r.get("kind") == "start-task" and r.get("status") == "open"
                 and (r.get("payload") or {}).get("task") == int(n)), None)


def start_block(st: dict, n: str, running: tuple[str, str | None, dict[str, dict]] | None,
                open_request: str | None) -> tuple[str, str]:
    """(why, severity) task n must not start from the board now, or ("", "warning"): it runs, has no number,
    waits for an answer, has a start request open, or the gate refuses. Blocks: call from a thread worker."""
    if running:
        return running_refusal(running, n), "warning"
    if not has_number(n):
        return "start: task has no number", "warning"
    if any(re.fullmatch(rf"t?q-{n}-\d+", str(need.get("id")))
           and not (str(need.get("id")).startswith("tq-") and need.get("answer"))
           for need in st.get("needs") or []):
        return "answer its question in the Inbox first", "warning"
    if not agterm.coordinator_feature(st) and flowy_engine.task_engine(headless._state(st), int(n)) == "tick":
        return flowy_engine.tick_refusal(st.get("_dir"), int(n)), "warning"  # before any duplicate-request text
    if open_request:
        found = next((r for r in st.get("requests") or [] if str(r.get("id")) == str(open_request)), None)
        waiting = (found or {}).get("waiting")
        return f"start already requested ({open_request})" + (f": {waiting}" if waiting else ""), "warning"
    try:
        tick = headless.tick_task(st, int(n))
    except Exception as e:  # noqa: BLE001 - an unhandled worker error would exit the app
        return f"task {n} not started: {e}", "error"
    if tick and not agterm.coordinator_feature(st):  # a tick task: refused whatever the gate says
        return flowy_engine.tick_refusal(st.get("_dir"), int(n)), "warning"
    return ("" if tick else gate_refusal(st, int(n))), "warning"  # the coordinator checks its own tasks


def start_payload(dialog: "StartDialog", n: int) -> dict:
    """The start-task request a confirmed dialog records."""
    payload = {"task": n, "force": bool(dialog.unmet)}
    if text := dialog.text.strip():
        payload["text"] = text
    if not dialog.worktree:
        payload["worktree"] = False
    return payload


class TaskScreen(FeatureScreenBase):
    CSS = f"""
    TaskScreen VerticalScroll {{ padding: 0 1; }}
    #boxes {{ height: auto; }}
    #facts, #files, #note, #next {{ height: auto; padding: 0 1; border: round $panel; }}
    #facts {{ width: 1fr; }}
    #files {{ width: 42; margin-left: 1; }}
    #deps_text {{ height: auto; padding: 0 1; }}
    #deps {{ height: auto; max-height: 10; }}
    """
    BINDINGS = [
        Binding("escape", "app.pop_screen", "Back"),
        Binding("j", "jump", "Jump to session"),
        Binding("u", "open_link", "Open PR"),
        Binding("s", "start", "Start"),
        Binding("F", "fix_pr", "Fix PR comments"),
        Binding("x", "close", "Close task"),
        Binding("w", "clear_worktree", "Clear worktree"),
        *(Binding(key, f"view('{name}')", title.capitalize(), show=False) for key, (name, title) in FILES.items()),
        Binding("d", "diff", "Diff", show=False),
        Binding("v", "open_page", "Task page"),
        Binding("q", "app.quit", "Quit", show=False),
    ]

    def __init__(self, st: dict, n: str) -> None:
        super().__init__(st)
        self.n = n
        self._spawning = False
        self._starting = False
        self._clearing = False
        self._open_start: str | None = None

    def compose(self) -> ComposeResult:
        yield HeaderBar()
        with VerticalScroll():
            with HorizontalScroll(id="timeline", classes="timeline"):
                for i in range(len(TIMELINE)):
                    if i:
                        yield Static("→", classes="arrow")
                    yield Static("", classes="step")
            yield TaskHeader({}, id="task-header")
            with Horizontal(id="boxes"):
                yield Static("", id="facts")
                with Vertical(id="files"):
                    yield Static(rich_text(f"[b {DIM}]FILES[/]"))
                    for key, (name, _title) in FILES.items():
                        yield ClickAction(f"view('{name}')", rich_text(f"[b]{key}[/]  {name}"))
                    yield ClickAction("diff", id="diff-line")
            yield Static("", id="deps_text")
            yield OptionList(id="deps")
            yield Static("", id="note")
            yield Static("", id="next")
        yield BoardFooter()

    def _task_dir(self) -> pathlib.Path:
        return self.st["_dir"] / "tasks" / self.n

    def task(self) -> dict:
        return (self.st.get("tasks") or {}).get(self.n) or {}

    def refresh_data(self) -> None:
        self.reload()
        self._open_start = self.open_start()
        task = self.task()
        self.query_one(HeaderBar).show(self.st["_ws"], self.st["feature"],
                                       f"#{self.n} {task.get('title') or '-'}")
        stale = task_is_stale(task, self.app.live, self.app.live_complete,
                              self.st.get("_stale_after", DEFAULT_STALE_AFTER))
        for widget, (label, state) in zip(self.query(".step"), timeline(task)):
            text = Text(f"✓ {label}" if state == "done" else label)
            if stale and state == "current":
                text.append(" stale?", style=YELLOW)
            widget.update(text)
            widget.set_class(state == "current", "-now")
        fields = header_fields(tv.load(self.st["_dir"], int(self.n)))
        board_cost = task_cost(self._task_dir())  # the same figure as the facts box below
        if board_cost is not None:
            fields["cost"] = f"${board_cost:.2f}"
        self.query_one("#task-header", TaskHeader).update_fields(fields)
        self.box("#facts", self.facts(task))
        self.box("#diff-line", [f"[b]d[/]  diff [{DIM}]· origin/{esc(task.get('base') or 'master')}…branch[/]"])
        self.show_deps()
        note = self.query_one("#note", Static)
        note.display = bool(task.get("note"))
        if note.display:
            self.box("#note", [f"[b {DIM}]NOTE[/]", esc(task["note"])])
        self.box("#next", [f"[b {DIM}]NEXT[/]", self.next_step(task)])

    def show_deps(self) -> None:
        """Direct blocked-by and blocks lists: resolvable entries are options, the rest is plain text."""
        graph = task_graph(self.st)["tasks"]
        tasks = self.st.get("tasks") or {}
        blocked_by = (graph.get(self.n) or {}).get("deps") or []
        blocks = [n for n, g in graph.items() if self.n in (g.get("deps") or [])]
        options, lines = [], []
        for heading, numbers in (("Blocked by", blocked_by), ("Blocks", blocks)):
            known = [n for n in numbers if n in tasks]
            unresolved = [f"{esc(n)} (unresolved)" for n in numbers if n not in tasks]
            if not numbers:
                lines.append(f"[b]{heading}:[/] none")
                continue
            lines.append(f"[b]{heading}:[/]" + (" " + ", ".join(unresolved) if unresolved else ""))
            options += [Option(Text(f"{heading} #{n} {tasks[n].get('title') or '-'} {self.stage_label(tasks[n])}"),
                               id=f"{heading}:{n}") for n in known]
        self.box("#deps_text", lines)
        deps = self.query_one("#deps", OptionList)
        kept = deps.get_option_at_index(deps.highlighted).id if deps.highlighted is not None else None
        deps.clear_options()
        deps.add_options(options)
        deps.display = bool(options)
        if options:
            deps.highlighted = next((i for i, o in enumerate(options) if o.id == kept), None) if kept else None

    @staticmethod
    def stage_label(task: dict) -> str:
        stage = task.get("stage") or "todo"
        return LABEL.get(stage) or stage

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if event.option.disabled or not event.option.id:
            return
        self.app.push_screen(TaskScreen(self.st, event.option.id.split(":", 1)[1]))

    def box(self, selector: str, lines: list[str]) -> None:
        self.query_one(selector, Static).update(rich_text("\n".join(lines)))

    def facts(self, task: dict) -> list[str]:
        """The label and value markup lines."""
        stage, repo = task.get("stage") or "todo", repo_name(self.st)
        number = board_links.pr_number(task.get("pr"))
        pr = board_links.task_cell({"pr": number}, repo) if task.get("pr") else "-"
        if task.get("pr") and stage in ("merged", "released"):
            pr += " merged"
        elif task.get("pr") and stage in ("pr-review", "testing", "release-ready"):
            pr += f" [{GREEN}]open[/]"
            if (repo, number) in self.app.drafts:
                pr += f" [{DIM}]· draft[/]"
        issue = board_links.task_cell({"issue": task["issue"]}, repo) if task.get("issue") else "-"
        sid = task.get("session")
        session = session_cell(self.app, sid) + (f"  {esc(str(sid)[:8])}" if sid else "")
        cost = task_cost(self._task_dir())
        values = {"PR": pr, "issue": issue, "branch": esc(task.get("branch") or "-"),
                  "base": esc(task.get("base") or "-"), "worktree": self.worktree_cell(task), "session": session,
                  "Created at": format_time(task.get("created")),
                  "Updated at": format_time(task.get("updated")), "cost": "-" if cost is None else f"${cost:.2f}"}
        values.update(details(self._task_dir(), task))
        if self._open_start:
            values["request"] = "start requested"
        if (status := headless.headless_status(self._task_dir())) is not None:
            values["headless"] = esc(status)
        return [f"[{DIM}]{label:<11}[/]{value}" for label, value in values.items()]

    @staticmethod
    def worktree_cell(task: dict) -> str:
        path = task.get("worktree")
        if not path:
            return "-"
        return f"{esc(path)} [{DIM}]· {'exists' if os.path.isdir(path) else 'missing'}[/]"

    def next_step(self, task: dict) -> str:
        stage, pr = task.get("stage") or "todo", task.get("pr")
        if stage == "pr-review" and pr:
            return (f"Run [{BLUE}]/flowy-pr-fixer {esc(pr)}[/] after review comments arrive, "
                    "or [b]F[/] to start it in a new session.")
        return NEXT.get(stage, "-")

    # ---------- actions ----------
    def action_close(self) -> None:
        self.app.push_screen(CloseDialog(self.st, self.n))

    def action_clear_worktree(self) -> None:
        self.reload()
        task = self.task()
        stage = task.get("stage") or "todo"
        if stage not in ("merged", "released", "closed"):
            self.warn(f"cannot clear the worktree: task is {stage}")
        elif not task.get("worktree"):
            self.warn("no worktree")
        elif self._clearing:
            self.warn("worktree removal already running")
        else:
            self._confirm_clear(f"Clear the worktree of task #{self.n}?",
                                [task["worktree"], "The branch is kept."], "clear", force=False)

    def _confirm_clear(self, title: str, lines: list[str], label: str, force: bool) -> None:
        # the force dialog opens by itself: a held or repeated ctrl+s from the first one must not confirm it
        key = "ctrl+f" if force else "ctrl+s"

        def chosen(confirmed: bool | None) -> None:
            if confirmed and not self._clearing:
                self._clearing = True
                self._clear_worktree(self.st, force)

        self.app.push_screen(ConfirmDialog(title, lines, label, key), chosen)

    @work(thread=True)
    def _clear_worktree(self, st: dict, force: bool) -> None:
        argv = [*script_argv(headless.ROOT / "bin" / "flowy-task-step"), "clear-worktree", "--task-dir",
                str(pathlib.Path(st["_dir"]).resolve() / "tasks" / self.n), *(["--force"] if force else [])]
        try:
            try:
                done = subprocess.run(argv, capture_output=True, text=True, timeout=300,
                                      env={**os.environ, "FLOWY_WS": st["_ws"]})
            except (OSError, subprocess.SubprocessError) as e:
                self.app.call_from_thread(self.warn, f"worktree not cleared: {e}", "error")
                return
        finally:
            self._clearing = False
        self.app.call_from_thread(self._cleared, done, force)

    def _cleared(self, done: subprocess.CompletedProcess, force: bool) -> None:
        output = "\n".join(t.strip() for t in (done.stdout, done.stderr) if t and t.strip())
        if done.returncode == 0:
            self.warn(output or "worktree cleared", "information")
            self.app.action_refresh()
        elif not force and "CLEAR-BLOCKED dirty" in done.stdout and self.app.screen is self:
            reason = done.stdout.partition("CLEAR-BLOCKED dirty worktree:")[2].strip()
            title = "git refused to remove the worktree" if reason else "The worktree has uncommitted changes"
            self._confirm_clear(f"{title}. Force remove?",
                                [self.task().get("worktree") or "", *([reason] if reason else []),
                                 "Uncommitted changes are lost."],
                                "Force remove", force=True)
        else:
            self.warn(f"worktree not cleared: {output or f'exit {done.returncode}'}", "error")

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

    def open_start(self) -> str | None:
        """The id of the start request for this task that the orchestrator has not handled yet."""
        return open_start_request(self.st, self.n)

    def running_state(self, st: dict) -> tuple[str, str | None, dict[str, dict]] | None:
        """`running_state` of this screen's task. Blocks: call from a thread worker."""
        return running_state(st, self.n)

    def running_refusal(self, running: tuple[str, str | None, dict[str, dict]]) -> str:
        return running_refusal(running, self.n)

    def action_start(self) -> None:
        self.reload()
        if why := stage_refusal(self.task().get("stage") or "todo"):
            self.warn(why)
        elif self._starting:
            self.warn("start already running")
        else:
            self._starting = True  # until the checks and the gate answer
            self._gate_start(self.st)

    @work(thread=True)
    def _gate_start(self, st: dict) -> None:
        """The running check and the start gate (it may write state), then the dialog; a refusal is only shown."""
        running = None
        try:
            running = self.running_state(st)
            why, severity = start_block(st, self.n, running, self.open_start())
        finally:
            self._starting = False
        if running and running[0] == "live" and running[1]:
            self.app.call_from_thread(self._jump_running, running[1], running[2])
        elif why:
            self.app.call_from_thread(self.warn, why, severity)
        else:
            self.app.call_from_thread(self.confirm_start)

    def _jump_running(self, sid: str, live: dict[str, dict]) -> None:
        """Select the session found running; the board's cached snapshot may not have it yet."""
        if self.app.screen is not self:  # the developer moved on while the check ran
            return
        if not agterm.jump(sid.split(":")[0], live):
            self.warn(f"could not select session {sid[:8]}", "error")

    def confirm_start(self) -> None:
        if self.app.screen is not self:  # the developer moved on while the gate ran
            return
        self.reload()
        dialog = StartDialog(self.st, int(self.n))

        def chosen(confirmed: bool | None) -> None:
            if confirmed:
                payload = start_payload(dialog, int(self.n))
                self._starting = True
                self.warn("starting task…", "information")
                self._dispatch_start(self.st, int(self.n), payload)

        self.app.push_screen(dialog, chosen)

    def shared_folder_conflict(self, st: dict, worktree: bool) -> str | None:
        """`shared_folder_conflict` of this screen's task. Blocks: call from a thread worker."""
        return shared_folder_conflict(st, self.n, worktree)

    @work(thread=True)
    def _dispatch_start(self, st: dict, n: int, payload: dict) -> None:
        """A tick task is refused; a coordinator task is queued for it; another goes to the orchestrator, or starts
        headless outside agterm."""
        try:
            try:
                tick = headless.tick_task(st, n)
            except Exception as e:  # noqa: BLE001 - an unhandled worker error would exit the app
                self.app.call_from_thread(self.warn, f"task {n} not started: {e}", "error")
                return
            if tick and not agterm.coordinator_feature(st):
                self.app.call_from_thread(self.warn, flowy_engine.tick_refusal(st.get("_dir"), n))
                return
            if not tick and agterm.has_agterm(st["_ws"]):
                self._start(st, n, payload)
            else:
                self._start_here(st, n, payload, tick)
        finally:
            self._starting = False

    def _start(self, st: dict, n: int, payload: dict) -> None:
        """Send the start request to the orchestrator. Blocks: call from a thread worker."""
        with _start_lock:
            if running := self.running_state(st):
                self.app.call_from_thread(self.warn, self.running_refusal(running))
                return
            if why := self.shared_folder_conflict(st, payload.get("worktree", True)):
                self.app.call_from_thread(self.warn, why)
                return
            sent = send_request(st, "start-task", payload)
        if sent[0] is None and DUPLICATE in sent[1]:
            self.app.call_from_thread(self.warn, sent[1][sent[1].index(DUPLICATE):])
            return
        self.app.call_from_thread(report, self.app, st, *sent)

    def _start_here(self, st: dict, n: int, payload: dict, tick: bool) -> None:
        """Start from the board, by the coordinator or a headless launch. Blocks: call from a thread worker."""
        with _start_lock:
            # the dialog may have been open for long; no orchestrator re-gates a start from the board
            if why := start_refusal(st, n, payload.get("worktree", True), gate=not tick):
                self.app.call_from_thread(self.warn, why)
                return
            rid, why = record_request(st, "start-task", payload)
        if rid is None:
            if DUPLICATE in why:
                self.app.call_from_thread(self.warn, why[why.index(DUPLICATE):])
            else:
                self.app.call_from_thread(self.warn, f"request not recorded: {why}", "error")
            return
        if tick:
            severity, text = headless.start_tick(st, n, rid, payload)
            self.app.call_from_thread(self.warn, f"task {n} not started: {text}" if severity == "error"
                                      else f"task {n}: {text}" if text else f"task {n} started on the coordinator", severity)
            self.app.call_from_thread(self.app.action_refresh)
            return
        ok, error = headless.start_headless(st, n, rid, payload)
        started = f"task {n} started headless"
        if ok and error:
            self.app.call_from_thread(self.warn, f"{started}, but {error}", "warning")
        else:
            self.app.call_from_thread(self.warn, started if ok else f"task {n} not started: {error}",
                                      "information" if ok else "error")
        self.app.call_from_thread(self.app.action_refresh)

    def action_view(self, name: str) -> None:
        self.view_file(self.st["_dir"] / "tasks" / self.n / name, "text" if name == "log.md" else "markdown")

    def action_open_page(self) -> None:
        """Open (or restore) the companion page of the task: `flowy-task-view <feature-dir> <n> --open`."""
        self._open_page(self.st, self.n)

    def action_diff(self) -> None:
        self.diff_task(self.n, self.task())

    def action_jump(self) -> None:
        self.jump_task(self.task())

    def action_open_link(self) -> None:
        self.open_task_url(self.task())
