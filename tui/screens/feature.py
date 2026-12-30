"""The Feature screen: its tasks grouped Failed / Active / Merged, and sync now."""
from __future__ import annotations

import functools
import pathlib
import subprocess
import time
from dataclasses import dataclass

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Grid, Horizontal, ItemGrid
from textual.widgets import Button, Static

import agterm
import board_links
import board_sync
import flowy_cleanup
import flowy_config
import headless
import plan_requests
from board_links import esc
from board_model import (DEFAULT_STALE_AFTER, FEATURE_TIMELINE, LABEL, feature_group, feature_header,
                         feature_timeline, format_time, needs_for, open_needs, stage_cell, task_graph, task_group, task_order)
from theme import DIM, GREEN, RED, YELLOW

from .actions import ActionsDialog
from .base import (GROUP_COLOR, BoardScreen, ClickAction, FeatureScreenBase, GroupedTable, HeaderBar, group_heading,
                   orchestrator_session, repo_name, rich_text, session_cell)
from .change_plan import ChangePlanDialog as BaseChangePlanDialog
from .change_plan import has_number, record_request, report, send_request
from .cleanup import NOT_WRITTEN, CleanupDialog
from .close import TIMEOUT, CloseDialog, failure, run_state
from .deps import DepsScreen
from .footer import BoardFooter
from .request import RequestDialog
from .task import TaskScreen, _start_lock, start_refusal

GROUPS = {"failed": ("✕", "FAILED / ◆ BLOCKED / ⧖ STALLED", RED), "active": ("▶", "ACTIVE", GREEN),
          "requested": ("+", "REQUESTED", YELLOW),
          "merged": ("✓", "MERGED", YELLOW), "hidden": ("✕", "CLOSED", DIM)}
HINT = ("p plan · s specs · S sync · a add · e revise · f orch · R release · D deps · x close task · X close feature"
        " · c cleanup · L log")


CHIPS = (("p", "review plan"), ("s", "specs"), ("S", "sync now"), ("a", "add task"), ("e", "revise plan"),
         ("f", "orchestrator session"), ("R", "release"), ("D", "dependencies"), ("x", "close task"), ("X", "close feature"),
         ("c", "cleanup"), ("L", "log"))
CARD = ("issue", "orchestrator", "tasks", "cost", "phase", "cleanup", "updated")
COORDINATOR_CLEANUP = "n/a (coordinator)"  # the coordinator feature has no cleanup status; flowy-state refuses it
SHORT = 33  # below this height, or on a narrow terminal, the chips collapse to one hint line
STAGES_COLS = 107  # the six bordered steps and their arrows; narrower, or short, the timeline is compact


SHORT_FLAGS = {"delete_worktree": "worktree", "delete_local_branch": "local", "delete_remote_branch": "remote",
               "auto": "auto"}
_settings: dict = {}  # {feature dir: ((flowy.yaml, global file mtime), settings)}, only of settings read without a warning


def _mtime(path: pathlib.Path):
    try:
        return path.stat().st_mtime_ns
    except OSError:
        return 0


def cleanup_settings(fdir: pathlib.Path):
    """The effective cleanup settings, read again only after flowy.yaml or the global file changed or when they had
    a warning. An unreadable global file gives the defaults with the error as a warning."""
    stamp = _mtime(fdir.parent.parent / "flowy.yaml"), _mtime(flowy_config.global_path())
    cached = _settings.get(fdir)
    if cached and cached[0] == stamp:
        return cached[1]
    try:
        settings = flowy_cleanup.load_settings(fdir)
    except flowy_config.ConfigError as e:
        settings = flowy_cleanup.Settings()
        settings.warnings.append(str(e))
    if settings.warnings:
        _settings.pop(fdir, None)
    else:
        _settings[fdir] = stamp, settings
    return settings


@dataclass
class StatusRefresh:
    """The cleanup status refresh of one feature, shared by every page opened on it."""
    known: bool = False  # the recorded statuses may be shown
    running: bool = False  # a `--status` run or the wait to retry it
    busy: bool = False  # waiting for another cleanup to end
    again: bool = False  # what the running refresh reads is already out of date
    settings: flowy_cleanup.Settings | None = None  # as last shown on a page


def status_refresh(app, fdir: pathlib.Path) -> StatusRefresh:
    return app.__dict__.setdefault("cleanup_refreshes", {}).setdefault(fdir, StatusRefresh())


class ChangePlanDialog(BaseChangePlanDialog):  # same name: the dialog's CSS and tests key on it
    """The change-plan dialog of this page: it reads the stage again before recording, as the feature may have
    been closed while the dialog was open."""

    @work(thread=True)
    def _send(self, kind: str, payload: dict, new_session: bool) -> None:
        if why := plan_requests.ended_now(self.st):
            self.app.call_from_thread(self._refused, why)
            return
        self.app.call_from_thread(self._sent, *send_request(self.st, kind, payload, new_session))

    def _refused(self, why: str) -> None:
        self.sending = False
        self.query_one("#send", Button).disabled = False
        self.notify(why, severity="warning", markup=False)


def page_open(app, fdir: pathlib.Path) -> bool:
    return any(isinstance(s, FeatureScreen) and s.st["_dir"] == fdir for s in app.screen_stack)


def start_status_refresh(app, st: dict) -> None:
    """Run `cleanup --status` in a worker of the app, so it outlives the page; join the one that runs."""
    if agterm.coordinator_feature(st):  # `cleanup --status` is refused there: nothing to read
        return
    state = status_refresh(app, st["_dir"])
    if not state.running:
        state.running, state.again = True, False
        _run_status(app, st)


def _run_status(app, st: dict) -> None:
    app.run_worker(functools.partial(_read_status, app, st), thread=True)


def _read_status(app, st: dict) -> None:
    done, why = run_state(st, "cleanup", "--status", timeout=TIMEOUT)
    app.call_from_thread(_status_read, app, st, done, why)


def _retry_status(app, st: dict) -> None:
    state = status_refresh(app, st["_dir"])
    if page_open(app, st["_dir"]):
        state.again = False
        _run_status(app, st)
    else:
        state.running = state.busy = False


def _status_read(app, st: dict, done: subprocess.CompletedProcess | None, why: str) -> None:
    state = status_refresh(app, st["_dir"])
    failed = not done or done.returncode != 0
    busy = done is not None and failed and "feature is busy" in done.stderr
    if failed and not (busy and state.busy):  # the retries of a busy feature warn once
        app.notify(f"cleanup status: {why or failure(done)}", severity="warning", markup=False)
    if busy and page_open(app, st["_dir"]):
        state.busy = True
        app.set_timer(FeatureScreen.BUSY_RETRY, functools.partial(_retry_status, app, st))
        return
    state.running = state.busy = False
    if state.again:
        start_status_refresh(app, st)
    elif done and done.returncode in (0, 1):  # exit 1: written, with the failed items blocked
        state.known = NOT_WRITTEN not in done.stderr
        app.refresh_screens()
        app.action_refresh()


class FeatureScreen(FeatureScreenBase, BoardScreen):
    COLUMNS = ("", "#", "Task", "Stage", "Deps", "Ready", "PR", "Issue", "Session", "Cleanup")
    TITLE_COLUMN = 2
    CSS = f"""
    FeatureScreen #title, FeatureScreen #cleanup-settings {{ height: auto; padding: 0 1; }}
    #card {{ grid-size: 4; grid-columns: 14 1fr 14 1fr; grid-rows: 1; height: auto; margin: 0 1; padding: 0 1;
        border: round $panel; }}
    #chips {{ height: auto; padding: 0 1; }}
    #chips > Static {{ width: auto; padding: 0 1; border: round $panel; }}
    FeatureScreen #hint {{ height: 1; padding: 0 1; text-wrap: nowrap; text-overflow: ellipsis; }}
    #change {{ height: auto; margin: 0 1; padding: 0 1; border: round {GREEN}; }}
    """
    BINDINGS = [
        Binding("enter", "open", "Open", show=False),
        Binding("escape", "app.pop_screen", "Back"),
        Binding("j", "jump", "Task session"),
        Binding("d", "diff", "Diff"),
        Binding("u", "open_link", "Open link"),
        Binding("p", "view('1_plan.md')", "Plan", show=False),
        Binding("s", "view('0_specs.md')", "Specs", show=False),
        Binding("S", "sync_now", "Sync now", show=False),
        Binding("f", "orchestrator", "Orchestrator", show=False),
        Binding("h", "toggle_released", "Closed", show=False),
        Binding("i", "inbox", "Inbox", show=False),
        Binding("a", "change_plan('add')", "Add task", show=False),
        Binding("e", "change_plan('revise')", "Revise plan", show=False),
        Binding("t", "retry", "Retry", show=False),
        Binding("R", "release", "Release", show=False),
        Binding("D", "deps", "Dependencies", show=False),
        Binding("x", "close", "Close task", show=False),
        Binding("X", "close_feature", "Close feature", show=False),
        Binding("c", "cleanup", "Cleanup", show=False),
        Binding("L", "view_log", "Cleanup log", show=False),
        Binding("q", "app.quit", "Quit", show=False),
        Binding("m", "actions", "Actions", show=False),
        Binding("v", "open_page", "Task page"),
    ]

    BUSY_RETRY = 5.0  # seconds before `--status` is tried again while another cleanup holds the feature

    def __init__(self, st: dict, task: str | None = None) -> None:
        super().__init__(st)
        self.first_task = task  # selected when the screen opens
        self._retrying = False

    def on_mount(self) -> None:
        self.refresh_cleanup_status()

    def compose(self) -> ComposeResult:
        yield HeaderBar()
        yield Static("", id="title")
        with Horizontal(id="stages", classes="timeline"):
            for i in range(len(FEATURE_TIMELINE)):
                if i:
                    yield Static("→", classes="arrow")
                yield Static("", classes="step")
        with Grid(id="card"):
            for name in CARD:
                yield Static(rich_text(f"[{DIM}]{name}[/]"))
                yield Static("", id=f"card-{name}")
        with ItemGrid(id="chips", min_column_width=27):
            actions = self.key_actions()
            for key, label in CHIPS:
                yield ClickAction(actions[key], rich_text(f"[b]{key}[/] {label}"))
        yield ClickAction("actions", Text(f"m Actions · {HINT}"), id="hint")
        yield Static("", id="cleanup-settings", markup=False)
        yield GroupedTable("Open task")
        yield Static("", id="detail")
        yield Static("", id="change", markup=False)
        yield BoardFooter()

    def refresh_data(self) -> None:
        self.reload()
        st = self.st
        settings = self.check_settings()
        info = feature_header(st)
        repo = repo_name(st)
        issue = board_links.feature_cell({**st, "github_repo": repo})
        color = GROUP_COLOR[feature_group(st)]
        stage = esc(LABEL.get(st.get("stage")) or st.get("stage") or "?")
        title = [f"[b]{esc(info['title'])}[/]", esc(st.get("ticket") or ""),
                 f"[{color}]{stage}[/]" if color else stage]
        self.query_one(HeaderBar).show(st["_ws"], st["feature"])
        self.query_one("#title", Static).update(rich_text(f" [{DIM}]·[/] ".join(x for x in title if x)))
        for widget, (label, state) in zip(self.query(".step"), feature_timeline(st)):
            widget.update(Text(f"✓ {label}" if state == "done" else label))
            widget.set_class(state == "current", "-now")
        compact = self.app.size.height < SHORT or self.app.size.width < STAGES_COLS
        self.query_one("#stages").set_class(compact, "-compact")
        # narrow and short, the detail box and the sync box give their border lines to the task table
        flush = self.app.has_class("-narrow") and self.app.size.height < SHORT
        for box in ("#detail", "#change"):
            self.query_one(box).set_class(flush, "-flush")
        sid = orchestrator_session(st)
        card = {"issue": f"{issue} [{DIM}]{esc(repo or '')}[/]" if issue else "-",
                "orchestrator": self.coordinator_cell() if agterm.coordinator_feature(st)
                else session_cell(self.app, sid) + (f" [{DIM}]{esc(str(sid)[:8])}[/]" if sid else ""),
                "tasks": info["tasks"], "cost": info["cost"], "phase": esc(info["phase"]),
                "cleanup": self.cleanup_cell(st, reason=True),
                "updated": esc(info["updated"])}
        for name, value in card.items():
            self.query_one(f"#card-{name}", Static).update(rich_text(value))
        self.fit_card()
        short = self.app.size.height < SHORT or self.app.has_class("-narrow")
        self.query_one("#chips").display = not short
        self.query_one("#hint").display = short
        if short:
            values = " ".join(f"{SHORT_FLAGS[name]}:{'on' if getattr(settings, name) else 'off'}"
                              for name in flowy_cleanup.FLAGS) + " flowy.yaml"
        else:
            values = " · ".join(f"{name}: {str(getattr(settings, name)).lower()}"
                                for name in flowy_cleanup.FLAGS) + " · change in flowy.yaml"
        values += "".join(f" · {w}" for w in settings.warnings)
        line = self.query_one("#cleanup-settings", Static)
        # the narrow card has no cleanup pair, so the status leads this line
        # no separators there: with them the line takes a third row from the task table at 40 columns
        status = rich_text(self.cleanup_cell(st) + " ") if self.app.has_class("-narrow") else Text()
        line.update(Text.assemble("cleanup ", status, values))
        self.fill(*self.rows())
        self.show_change()

    def check_settings(self) -> flowy_cleanup.Settings:
        """The settings to show; when they changed, the recorded statuses are stale and are read again."""
        settings = cleanup_settings(self.st["_dir"])
        state = status_refresh(self.app, self.st["_dir"])
        previous, state.settings = state.settings, settings
        if previous is not None and previous != settings:
            self.invalidate_status()
        return settings

    def invalidate_status(self) -> None:
        """Show `unknown` until a status read that starts from now has answered."""
        state = status_refresh(self.app, self.st["_dir"])
        state.known, state.again = False, state.running
        self.refresh_cleanup_status()

    def fit_card(self) -> None:
        """On a narrow terminal the one-column card drops pairs, so the task table keeps its rows:
        cleanup and updated, and phase, tasks and cost too when the terminal is also short."""
        narrow = self.app.has_class("-narrow")
        dropped = set() if not narrow else {"cleanup", "updated"}
        if narrow and self.app.size.height < SHORT:
            dropped |= {"phase", "tasks", "cost"}
        cells = self.query_one("#card").children
        for i, widget in enumerate(cells):
            widget.display = CARD[i // 2] not in dropped  # widgets: a label and a value each

    def show_change(self) -> None:
        box = self.query_one("#change", Static)
        change = self.app.feature_changes.get(self.st["_dir"])
        box.display = bool(change)
        if change:
            at, text = change
            line = Text("⟳ auto-sync", style=f"bold {GREEN}")
            line.append(f" · {at} · ", style=DIM)
            line.append(text.removeprefix(f"{self.st['_dir'].name}: "))
            box.update(line)

    def rows(self) -> tuple[list[tuple[str, list[str]]], str | None]:
        """The table's rows and the first task's key."""
        tasks = self.st.get("tasks") or {}
        graph = task_graph(self.st)["tasks"]
        pad = [""] * (len(self.COLUMNS) - 3)
        groups: dict[str, list[str]] = {g: [] for g in GROUPS}
        for n in sorted(tasks, key=task_order):
            groups[task_group(tasks[n])].append(n)
        requests = plan_requests.open_add_requests(self.st)
        groups["requested"] = [r["id"] for r in requests]
        by_id = {r["id"]: r for r in requests}
        if not self.app.show_released:
            groups["hidden"] = []
        rows, first, first_request = [], None, None
        for group, numbers in groups.items():
            if not numbers:
                continue
            glyph, title, color = GROUPS[group]
            rows.append((f"g:{group}", ["", "", group_heading(glyph, title, len(numbers), color), *pad]))
            if group == "requested":
                first_request = f"r:{numbers[0]}"
                rows.extend((f"r:{rid}", self.request_row(by_id[rid])) for rid in numbers)
                continue
            for n in numbers:
                first = first or f"t:{n}"
                rows.append((f"t:{n}", self.task_row(n, tasks[n], graph.get(n))))
                if group == "failed":
                    rows.append((f"g:hint:{n}", ["", "", self.retry_hint(tasks[n]), *pad]))
        return rows, f"t:{self.first_task}" if self.first_task else first or first_request

    def request_row(self, request: dict) -> list[str]:
        rid = request["id"]
        payload = request["payload"]
        state, sid = plan_requests.request_state(self.st, rid, self.app.live, self.app.live_complete)
        color = RED if state == "not planned" else DIM if state == "starting" else GREEN
        deps = payload.get("depends_on")
        deps = " ".join(f"#{esc(d)}" for d in deps) if isinstance(deps, list) and deps else f"[{DIM}]-[/]"
        title = esc(" ".join(str(payload.get("title") or "-").split()))
        return ["", esc(rid), title, f"[{color}]{esc(state)}[/]", deps, "", "", "", self.request_session(sid), ""]

    def request_session(self, sid: str | None) -> str:
        """The accepted planner or orchestrator session: its id, and its status when the snapshot lists it."""
        if not sid:
            return session_cell(self.app, sid)
        info = self.app.live.get(sid.upper())
        status = session_cell(self.app, sid) if agterm.is_live(info) else f"[{DIM}]unseen[/]"
        return f"{esc(sid[:8])} {status}"

    def current_request(self) -> dict | None:
        key = self.current_key()
        if not key or not key.startswith("r:"):
            return None
        return next((r for r in plan_requests.open_add_requests(self.st) if r["id"] == key[2:]), None)

    def retry_hint(self, task: dict) -> str:
        closes = [f"{label} #{esc(task[key])}" for key, label in (("pr", "PR"), ("issue", "issue")) if task.get(key)]
        return f"[{DIM}]t retry · x close" + (f" (closes {' and '.join(closes)})" if closes else "") + "[/]"

    def ready_cell(self, task: dict, node: dict | None) -> str:
        status = (node or {}).get("status") or ""
        if task.get("stage") not in ("todo", "failed", "stalled") or not status:
            return ""
        color = GREEN if status == "ready" else RED if status.startswith("blocked") else DIM
        return f"[{color}]{esc(status)}[/]"

    def task_row(self, n: str, task: dict, node: dict | None = None) -> list[str]:
        repo = repo_name(self.st)
        stage = stage_cell(task, self.app.live, self.app.live_complete,
                           self.st.get("_stale_after", DEFAULT_STALE_AFTER))
        links = [board_links.task_cell({key: task.get(key)}, repo) for key in ("pr", "issue")]
        failed = task_group(task) == "failed"
        dot = f"[{RED}]✕[/]" if failed else f"[{RED}]●[/]" if needs_for(self.st, n) else ""
        title = esc(task.get("title") or "-")
        if failed and task.get("note"):
            title += f" [{DIM}]· {esc(' '.join(str(task['note']).split()))}[/]"
        deps = " ".join(f"#{esc(d)}" for d in (node or {}).get("deps") or []) or f"[{DIM}]-[/]"
        return [dot, esc(n), title, stage, deps, self.ready_cell(task, node), *links, session_cell(self.app, task.get("session")),
                self.cleanup_cell(task) if task.get("stage") in flowy_cleanup.CLEANED_STAGES else ""]

    def cleanup_cell(self, owner: dict, reason: bool = False) -> str:
        """The markup of the cleanup status of a task or the feature, `unknown` until it was refreshed."""
        if agterm.coordinator_feature(self.st):
            return f"[{DIM}]{COORDINATOR_CLEANUP}[/]"
        record = (owner.get("cleanup") if status_refresh(self.app, self.st["_dir"]).known else None) or {}
        status = record.get("status") or "unknown"
        color = {"blocked": RED, "pending": YELLOW, "done": GREEN}.get(status, DIM)
        why = " ".join(str(record.get("reason") or "").split()) if reason else ""
        return f"[{color}]{esc(status)}[/]" + (f" [{DIM}]· {esc(why)}[/]" if why else "")

    def action_open_page(self) -> None:
        cur = self.current()
        if cur is None:
            self.warn("no task selected")
        else:
            self._open_page(self.st, cur[0])

    def current(self) -> tuple[str, dict] | None:
        key = self.current_key()
        n = key[2:] if key and key.startswith("t:") else None
        task = (self.st.get("tasks") or {}).get(n)
        return None if task is None else (n, task)

    def update_panel(self) -> None:
        needs = open_needs(self.st)
        request = self.current_request()
        has_requests = bool(plan_requests.open_add_requests(self.st))
        lines = [] if self.st.get("tasks") or has_requests else [Text("No tasks yet.")]
        if cur := self.current():
            lines.append(self.dates_line(*cur))
        if request:
            payload = request["payload"]
            deps = payload.get("depends_on")
            deps = " ".join(f"#{d}" for d in deps) if isinstance(deps, list) and deps else "-"
            lines.append(Text(f"{request['id']} · requested {format_time(request.get('since'))} · depends on {deps}"))
            lines.append(Text(str(payload.get("what") or "")))
        if needs:
            lines.append(self.inbox_line(needs))
        panel = self.query_one("#detail", Static)
        panel.update(Text("\n").join(lines))
        panel.display = bool(lines)

    def dates_line(self, n: str, task: dict) -> Text:
        """The selected task's dates: one line, or one per date on a narrow terminal."""
        sep = "\n" if self.app.has_class("-narrow") else " · "
        return Text(f"#{n} · Created at {format_time(task.get('created'))}{sep}"
                    f"Updated at {format_time(task.get('updated'))}")

    def inbox_line(self, needs: list[dict]) -> Text:
        """One line: the count, the first question shortened to what is left, and the answer key."""
        first = needs[0]
        head = rich_text(f"[b {RED}]● INBOX {len(needs)}[/]  "
                         + (f"task {esc(first['task'])} asks: " if first.get("task") else ""))
        tail = rich_text(f" [{DIM}]·[/] [b]i[/] answer")
        question = Text(" ".join(str(first.get("text") or "").split()), style=DIM)
        room = self.size.width - 2 - head.cell_len - tail.cell_len  # 2: the panel's padding
        question.truncate(max(room, 1), overflow="ellipsis")
        return Text.assemble(head, question, tail)

    # ---------- actions ----------
    def key_actions(self) -> dict[str, str]:
        return {b.key: b.action for b in self.BINDINGS}

    def action_actions(self) -> None:
        actions = self.key_actions()

        async def chosen(action: str | None) -> None:
            if action:
                await self.run_action(action)

        self.app.push_screen(ActionsDialog([(key, label, actions[key]) for key, label in CHIPS]), chosen)

    def action_open(self) -> None:
        if request := self.current_request():
            self.app.push_screen(RequestDialog(self.st, request), lambda _: self.refresh_after_load())
            return
        cur = self.current()
        if cur:
            self.app.push_screen(TaskScreen(self.st, cur[0]))

    def action_deps(self) -> None:
        self.app.push_screen(DepsScreen(self.st))

    def action_inbox(self) -> None:
        from .inbox import InboxScreen  # the inbox opens this screen, so it imports this module

        self.app.push_screen(InboxScreen(self.st["_ws"]))

    def action_view(self, name: str) -> None:
        self.view_file(self.st["_dir"] / name)

    def coordinator_cell(self) -> str:
        """Whether this coordinator feature's coordinator runs (it holds coordinator.lock)."""
        if agterm.coordinator_running(self.st["_dir"]):
            return f"[{GREEN}]coordinator running[/]"
        return f"coordinator stopped [{DIM}](f starts it)[/]"

    def action_orchestrator(self) -> None:
        if agterm.coordinator_feature(self.st):  # no orchestrator session: start the coordinator, detached
            error = agterm.start_coordinator(self.st)
            self.warn(f"coordinator not started: {error}" if error else "coordinator running", "error" if error
                      else "information")
            self.refresh_data()
            return
        sid, what = orchestrator_session(self.st), f"feature {self.st['feature']}"
        self.jump_to(sid, f"{what} has no session yet",
                     f"{what}: session {str(sid)[:8]} is closed (resume from the feature's orchestrator)")

    def action_jump(self) -> None:
        cur = self.current()
        if cur:
            self.jump_task(cur[1])

    def action_diff(self) -> None:
        cur = self.current()
        if cur:
            self.diff_task(*cur)

    def action_open_link(self) -> None:
        cur = self.current()
        if cur:
            self.open_task_url(cur[1])

    def action_close(self) -> None:
        """The task under the cursor; with no task row, the feature."""
        if request := self.current_request():
            self.warn(f"{request['id']} is not a task yet")
            return
        cur = self.current()
        self.app.push_screen(CloseDialog(self.st, cur[0] if cur else None))

    def action_close_feature(self) -> None:
        self.app.push_screen(CloseDialog(self.st))

    def action_change_plan(self, mode: str) -> None:
        if why := plan_requests.ended_now(self.st) or plan_requests.ended(self.st):
            self.warn(why)
            return
        if not agterm.has_agterm(self.st["_ws"]) and not agterm.coordinator_feature(self.st):
            self.warn("needs agterm")
            return
        self.app.push_screen(ChangePlanDialog(self.st, mode), lambda _: self.refresh_after_load())

    def refresh_after_load(self) -> None:
        """Refresh once no load runs: one that started before a Send was recorded shows the old requests."""
        if getattr(self.app, "_loading", False):
            self.set_timer(0.1, self.refresh_after_load)
        else:
            self.app.action_refresh()

    def action_retry(self) -> None:
        cur = self.current()
        inside = agterm.has_agterm(self.st["_ws"]) or agterm.coordinator_feature(self.st)
        if not cur or task_group(cur[1]) != "failed":
            self.warn("retry: only failed, blocked or stalled tasks" if inside else "needs agterm")
        elif not has_number(cur[0]):
            self.warn(f"retry: task {cur[0]} has no number" if inside else "needs agterm")
        elif self._retrying:
            self.warn("retry already running")
        elif rid := self.open_retry(int(cur[0])):
            self.warn(f"retry already requested ({rid})")
        else:
            self._retrying = True
            if inside:  # outside agterm only a tick task can be retried: the worker finds out
                self.warn(f"retrying task {cur[0]}…", "information")
            self._retry(self.st, int(cur[0]))

    def open_retry(self, n: int) -> str | None:
        """The id of the retry request for task n that the orchestrator has not handled yet."""
        self.reload()
        return next((r.get("id") for r in self.st.get("requests") or []
                     if r.get("kind") == "retry" and r.get("status") == "open"
                     and (r.get("payload") or {}).get("task") == n), None)

    @work(thread=True)
    def _retry(self, st: dict, n: int) -> None:
        try:
            try:
                tick = headless.tick_task(st, n)
            except Exception as e:  # noqa: BLE001 - an unhandled worker error would exit the app
                self.app.call_from_thread(self.warn, f"task {n} not retried: {e}", "error")
                return
            if tick:
                self._retry_tick(st, n)
            elif agterm.has_agterm(st["_ws"]):
                self.app.call_from_thread(report, self.app, st, *send_request(st, "retry", {"task": n}))
            else:
                self.app.call_from_thread(self.warn, "needs agterm")
        finally:
            self._retrying = False

    def _retry_tick(self, st: dict, n: int) -> None:
        """Continue a tick task with `flowy tick`. Blocks: call from a thread worker."""
        payload = {"task": n}
        with _start_lock:
            if why := start_refusal(st, n, True, gate=False):  # the tick checks its own tasks
                self.app.call_from_thread(self.warn, why)
                return
            rid, why = record_request(st, "retry", payload)
        if rid is None:
            self.app.call_from_thread(self.warn, f"request not recorded: {why}", "error")
            return
        severity, text = headless.start_tick(st, n, rid, payload)
        self.app.call_from_thread(self.warn, f"task {n} not retried: {text}" if severity == "error"
                                  else f"task {n}: {text}" if text else f"task {n} retried on tick", severity)
        self.app.call_from_thread(self.app.action_refresh)

    def refresh_cleanup_status(self) -> None:
        """Run `cleanup --status` in a thread worker, then reload; a legacy row has no state.json to write."""
        if not self.st.get("legacy") and not agterm.coordinator_feature(self.st):
            start_status_refresh(self.app, self.st)

    def action_view_log(self) -> None:
        self.view_file(self.st["_dir"] / "cleanup.log", "text")

    def action_cleanup(self) -> None:
        if agterm.coordinator_feature(self.st):
            self.warn(f"cleanup: {COORDINATOR_CLEANUP}")
            return
        tasks = (self.st.get("tasks") or {}).values()
        settings = cleanup_settings(self.st["_dir"])
        if not flowy_cleanup.has_targets(settings):
            self.warn("; ".join(settings.warnings) or "nothing to clean: every cleanup target is off in flowy.yaml")
        elif self.st.get("stage") != "released" and \
                not any(t.get("stage") in flowy_cleanup.CLEANED_STAGES for t in tasks):
            self.warn("nothing to clean: no merged tasks")
        else:
            dialog = CleanupDialog(self.st)
            self.app.push_screen(dialog, lambda ran: self._cleaned(ran, dialog.recorded))

    def _cleaned(self, ran: bool | None, recorded: bool) -> None:
        if not ran:
            return
        if recorded:
            status_refresh(self.app, self.st["_dir"]).known = True
        else:
            self.invalidate_status()
        self.app.action_refresh()

    def action_release(self) -> None:
        self.release_feature(self.st)

    def action_sync_now(self) -> None:
        self.warn(f"syncing {self.st['feature']}…", "information")
        self._sync_now(self.st)

    @work(thread=True)
    def _sync_now(self, st: dict) -> None:
        try:
            done = board_sync.sync_now(st)
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            self.app.call_from_thread(self.warn, f"sync failed: {e}", "error")
            return
        if done.returncode != 0:
            message = done.stderr.strip()[-300:] or f"exit {done.returncode}"
            self.app.call_from_thread(self.warn, f"sync failed: {message}", "error")
            return
        if done.stderr.strip():  # a failed gh lookup still exits 0
            self.app.call_from_thread(self.warn, done.stderr.strip()[-300:])
        self.app.call_from_thread(self.warn, done.stdout.strip() or "synced", "information")
        self.app.call_from_thread(self._synced, st, done.stdout)

    def _synced(self, st: dict, stdout: str) -> None:
        self.app.last_sync = time.monotonic()
        changes = [line for line in stdout.splitlines() if line.strip() not in ("", "ok")]
        if changes:
            self.app.last_change = f"{st['_dir'].name}: {changes[-1]}"
            self.app.note_change(st["_dir"], self.app.last_change)
        self.app.refresh_screens()
        self.app.action_refresh()
