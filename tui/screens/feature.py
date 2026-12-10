"""The Feature screen: its tasks grouped Failed / Active / Merged, and sync now."""
from __future__ import annotations

import subprocess
import time

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.widgets import Footer, Static

import agterm
import board_links
import board_sync
from board_links import esc
from board_model import (DEFAULT_STALE_AFTER, feature_header, open_needs, stage_cell, task_group, task_order)
from theme import DIM, GREEN, RED, YELLOW

from .base import (BoardScreen, FeatureScreenBase, GroupedTable, HeaderBar, group_heading, orchestrator_session,
                   repo_name, rich_text, session_cell)
from .change_plan import ChangePlanDialog, has_number, report, send_request
from .close import CloseDialog, failure, run_state
from .confirm import ConfirmDialog
from .task import TaskScreen

GROUPS = {"failed": ("✕", "FAILED / ◆ BLOCKED / ⧖ STALLED", RED), "active": ("▶", "ACTIVE", GREEN),
          "merged": ("✓", "MERGED", YELLOW), "hidden": ("✕", "CLOSED", DIM)}
HINT = "p plan · s specs · S sync now · a add task · e revise plan · f orchestrator · R release · x close task · X close feature"


class FeatureScreen(FeatureScreenBase, BoardScreen):
    COLUMNS = ("#", "Task", "Stage", "PR", "Issue", "Session")
    TITLE_COLUMN = 1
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
        Binding("x", "close", "Close task", show=False),
        Binding("X", "close_feature", "Close feature", show=False),
        Binding("q", "app.quit", "Quit", show=False),
    ]

    def __init__(self, st: dict, task: str | None = None) -> None:
        super().__init__(st)
        self.first_task = task  # selected when the screen opens
        self._retrying = False

    def compose(self) -> ComposeResult:
        yield HeaderBar()
        yield Static("", id="info")
        yield Static(Text(HINT), id="hint")
        yield GroupedTable("Open task")
        yield Static("", id="detail")
        yield Static("", id="change", markup=False)
        yield Footer()

    def refresh_data(self) -> None:
        self.reload()
        st = self.st
        info = feature_header(st)
        issue = board_links.feature_cell({**st, "github_repo": repo_name(st)})
        title = " ".join(x for x in (esc(st.get("ticket") or ""), f"[b]{esc(info['title'])}[/]", issue) if x)
        facts = (f"orchestrator: {session_cell(self.app, orchestrator_session(st))}  tasks {info['tasks']}"
                 f"  cost {info['cost']}  phase {esc(info['phase'])}  updated {esc(info['updated'])}")
        self.query_one(HeaderBar).show(st["_ws"], st["feature"])
        self.query_one("#info", Static).update(Text("\n").join([rich_text(title), rich_text(facts)]))
        self.fill(*self.rows())
        change = self.app.feature_changes.get(st["_dir"])
        self.query_one("#change", Static).update(Text(f"last auto-sync change: {change}" if change else ""))

    def rows(self) -> tuple[list[tuple[str, list[str]]], str | None]:
        """The table's rows and the first task's key."""
        tasks = self.st.get("tasks") or {}
        groups: dict[str, list[str]] = {g: [] for g in GROUPS}
        for n in sorted(tasks, key=task_order):
            groups[task_group(tasks[n])].append(n)
        if not self.app.show_released:
            groups["hidden"] = []
        rows, first = [], None
        for group, numbers in groups.items():
            if not numbers:
                continue
            glyph, title, color = GROUPS[group]
            rows.append((f"g:{group}", ["", group_heading(glyph, title, len(numbers), color), "", "", "", ""]))
            for n in numbers:
                first = first or f"t:{n}"
                rows.append((f"t:{n}", self.task_row(n, tasks[n])))
                if group == "failed":
                    rows.append((f"g:hint:{n}", ["", f"[{DIM}]t retry · x close[/]", "", "", "", ""]))
        return rows, f"t:{self.first_task}" if self.first_task else first

    def task_row(self, n: str, task: dict) -> list[str]:
        repo = repo_name(self.st)
        stage = stage_cell(task, self.app.live, self.app.live_complete,
                           self.st.get("_stale_after", DEFAULT_STALE_AFTER))
        links = [board_links.task_cell({key: task.get(key)}, repo) for key in ("pr", "issue")]
        return [esc(n), esc(task.get("title") or "-"), stage, *links, session_cell(self.app, task.get("session"))]

    def current(self) -> tuple[str, dict] | None:
        key = self.current_key()
        n = key[2:] if key and key.startswith("t:") else None
        task = (self.st.get("tasks") or {}).get(n)
        return None if task is None else (n, task)

    def update_panel(self) -> None:
        lines = [f"[{RED}]●[/] {esc(x['text'])}" + (f" (task {esc(x['task'])})" if x.get("task") else "")
                 for x in open_needs(self.st)]
        if not self.st.get("tasks"):
            lines.insert(0, "No tasks yet.")
        self.query_one("#detail", Static).update(rich_text("\n".join(lines)))

    # ---------- actions ----------
    def action_open(self) -> None:
        cur = self.current()
        if cur:
            self.app.push_screen(TaskScreen(self.st, cur[0]))

    def action_inbox(self) -> None:
        from .inbox import InboxScreen  # the inbox opens this screen, so it imports this module

        self.app.push_screen(InboxScreen(self.st["_ws"]))

    def action_view(self, name: str) -> None:
        self.view_file(self.st["_dir"] / name)

    def action_orchestrator(self) -> None:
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
        cur = self.current()
        self.app.push_screen(CloseDialog(self.st, cur[0] if cur else None))

    def action_close_feature(self) -> None:
        self.app.push_screen(CloseDialog(self.st))

    def action_change_plan(self, mode: str) -> None:
        if not agterm.has_agterm(self.st["_ws"]):
            self.warn("needs agterm")
            return
        self.app.push_screen(ChangePlanDialog(self.st, mode))

    def action_retry(self) -> None:
        cur = self.current()
        if not agterm.has_agterm(self.st["_ws"]):
            self.warn("needs agterm")
        elif not cur or task_group(cur[1]) != "failed":
            self.warn("retry: only failed, blocked or stalled tasks")
        elif not has_number(cur[0]):
            self.warn(f"retry: task {cur[0]} has no number")
        elif self._retrying:
            self.warn("retry already running")
        elif rid := self.open_retry(int(cur[0])):
            self.warn(f"retry already requested ({rid})")
        else:
            self._retrying = True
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
            self.app.call_from_thread(report, self.app, st, *send_request(st, "retry", {"task": n}))
        finally:
            self._retrying = False

    def action_release(self) -> None:
        st = self.st
        if st.get("stage") != "release-ready":
            self.warn("not release-ready")
            return
        tasks = st.get("tasks") or {}
        lines = [f"task {n} · {tasks[n].get('title') or '-'}: merged → released"
                 for n in sorted(tasks, key=task_order) if tasks[n].get("stage") == "merged"]

        def confirmed(yes: bool | None) -> None:
            if yes:
                self._release(st)

        self.app.push_screen(ConfirmDialog(f"Release {st['feature']}?", lines or ["no task left to release"],
                                           "Release"), confirmed)

    @work(thread=True)
    def _release(self, st: dict) -> None:
        done, why = run_state(st, "release")
        if done is None or done.returncode != 0:
            self.app.call_from_thread(self.warn, f"release failed: {why or failure(done)}", "error")
            return
        self.app.call_from_thread(self.warn, f"released {st['feature']}", "information")
        self.app.call_from_thread(self.app.action_refresh)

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
        self.app.refresh_screens()
        self.app.action_refresh()
