"""The Feature screen: its tasks grouped Failed / Active / Merged, and sync now."""
from __future__ import annotations

import functools
import pathlib
import subprocess
import time

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Grid, ItemGrid
from textual.widgets import Footer, Static

import agterm
import board_links
import board_sync
import flowy_cleanup
from board_links import esc
from board_model import (DEFAULT_STALE_AFTER, LABEL, feature_group, feature_header, needs_for, open_needs,
                         stage_cell, task_graph, task_group, task_order)
from theme import DIM, GREEN, RED, YELLOW

from .base import (GROUP_COLOR, BoardScreen, FeatureScreenBase, GroupedTable, HeaderBar, group_heading,
                   orchestrator_session, repo_name, rich_text, session_cell)
from .change_plan import ChangePlanDialog, has_number, report, send_request
from .cleanup import CleanupDialog
from .close import TIMEOUT, CloseDialog, failure, run_state
from .deps import DepsScreen
from .task import TaskScreen

GROUPS = {"failed": ("✕", "FAILED / ◆ BLOCKED / ⧖ STALLED", RED), "active": ("▶", "ACTIVE", GREEN),
          "merged": ("✓", "MERGED", YELLOW), "hidden": ("✕", "CLOSED", DIM)}
HINT = ("p plan · s specs · S sync · a add · e revise · f orch · R release · D deps · x close task · X close feature"
        " · c cleanup · L log")


CHIPS = (("p", "review plan"), ("s", "specs"), ("S", "sync now"), ("a", "add task"), ("e", "revise plan"),
         ("f", "orchestrator session"), ("R", "release"), ("D", "dependencies"), ("x", "close task"), ("X", "close feature"),
         ("c", "cleanup"), ("L", "log"))
CARD = ("issue", "orchestrator", "tasks", "cost", "phase", "cleanup", "updated")
SHORT = 30  # below this height, or on a narrow terminal, the chips collapse to one hint line


@functools.lru_cache(maxsize=32)
def _load_settings(fdir: pathlib.Path, _stamp: int | None):
    try:
        text = (fdir.parent.parent / "flowy.yaml").read_text(encoding="utf-8")
    except (OSError, ValueError):
        text = ""
    # without the section these are the defaults: no yq process on the UI thread
    return flowy_cleanup.load_settings(fdir) if "cleanup" in text else flowy_cleanup.Settings()


def cleanup_settings(fdir: pathlib.Path):
    """The workspace's cleanup settings, read again only after flowy.yaml changed."""
    try:
        stamp = (fdir.parent.parent / "flowy.yaml").stat().st_mtime_ns
    except OSError:
        stamp = None
    return _load_settings(fdir, stamp)


class FeatureScreen(FeatureScreenBase, BoardScreen):
    COLUMNS = ("", "#", "Task", "Stage", "Deps", "Ready", "PR", "Issue", "Session", "Cleanup")
    TITLE_COLUMN = 2
    CSS = f"""
    FeatureScreen #title, FeatureScreen #hint, FeatureScreen #cleanup-settings {{ height: auto; padding: 0 1; }}
    #card {{ grid-size: 4; grid-columns: 14 1fr 14 1fr; grid-rows: 1; height: auto; margin: 0 1; padding: 0 1;
        border: round $panel; }}
    FeatureScreen #cleanup-settings.compact {{ height: 1; text-wrap: nowrap; text-overflow: ellipsis; }}
    #chips {{ height: auto; padding: 0 1; }}
    #chips > Static {{ width: auto; padding: 0 1; border: round $panel; }}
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
    ]

    def __init__(self, st: dict, task: str | None = None) -> None:
        super().__init__(st)
        self.first_task = task  # selected when the screen opens
        self._retrying = False
        self._cleanup_known = False  # recorded statuses show only after this screen refreshed them

    def on_mount(self) -> None:
        self.refresh_cleanup_status()

    def compose(self) -> ComposeResult:
        yield HeaderBar()
        yield Static("", id="title")
        with Grid(id="card"):
            for name in CARD:
                yield Static(rich_text(f"[{DIM}]{name}[/]"))
                yield Static("", id=f"card-{name}")
        with ItemGrid(id="chips", min_column_width=27):
            for key, label in CHIPS:
                yield Static(rich_text(f"[b]{key}[/] {label}"))
        yield Static(Text(HINT), id="hint")
        yield Static("", id="cleanup-settings", markup=False)
        yield GroupedTable("Open task")
        yield Static("", id="detail")
        yield Static("", id="change", markup=False)
        yield Footer()

    def refresh_data(self) -> None:
        self.reload()
        st = self.st
        info = feature_header(st)
        repo = repo_name(st)
        issue = board_links.feature_cell({**st, "github_repo": repo})
        color = GROUP_COLOR[feature_group(st)]
        stage = esc(LABEL.get(st.get("stage")) or st.get("stage") or "?")
        title = [f"[b]{esc(info['title'])}[/]", esc(st.get("ticket") or ""),
                 f"[{color}]{stage}[/]" if color else stage]
        self.query_one(HeaderBar).show(st["_ws"], st["feature"])
        self.query_one("#title", Static).update(rich_text(f" [{DIM}]·[/] ".join(x for x in title if x)))
        sid = orchestrator_session(st)
        card = {"issue": f"{issue} [{DIM}]{esc(repo or '')}[/]" if issue else "-",
                "orchestrator": session_cell(self.app, sid) + (f" [{DIM}]{esc(str(sid)[:8])}[/]" if sid else ""),
                "tasks": info["tasks"], "cost": info["cost"], "phase": esc(info["phase"]),
                "cleanup": self.cleanup_cell(st, reason=True),
                "updated": esc(info["updated"])}
        for name, value in card.items():
            self.query_one(f"#card-{name}", Static).update(rich_text(value))
        self.fit_card()
        short = self.app.size.height < SHORT or self.app.has_class("-narrow")
        self.query_one("#chips").display = not short
        self.query_one("#hint").display = short
        settings = cleanup_settings(st["_dir"])
        values = " · ".join(f"{name}: {str(getattr(settings, name)).lower()}" for name in flowy_cleanup.FLAGS)
        line = self.query_one("#cleanup-settings", Static)
        line.set_class(short, "compact")
        # the narrow card has no cleanup pair, so the status leads this line
        status = rich_text(self.cleanup_cell(st) + " · ") if self.app.has_class("-narrow") else Text()
        line.update(Text.assemble("cleanup ", status, f"{values} · change in flowy.yaml"))
        self.fill(*self.rows())
        self.show_change()

    def fit_card(self) -> None:
        """On a narrow terminal the one-column card drops its last pairs, so the task table keeps its rows:
        cleanup and updated, and phase too when the terminal is also short."""
        narrow = self.app.has_class("-narrow")
        dropped = 0 if not narrow else 6 if self.app.size.height < SHORT else 4  # widgets: a label and a value each
        cells = self.query_one("#card").children
        for i, widget in enumerate(cells):
            widget.display = i < len(cells) - dropped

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
        if not self.app.show_released:
            groups["hidden"] = []
        rows, first = [], None
        for group, numbers in groups.items():
            if not numbers:
                continue
            glyph, title, color = GROUPS[group]
            rows.append((f"g:{group}", ["", "", group_heading(glyph, title, len(numbers), color), *pad]))
            for n in numbers:
                first = first or f"t:{n}"
                rows.append((f"t:{n}", self.task_row(n, tasks[n], graph.get(n))))
                if group == "failed":
                    rows.append((f"g:hint:{n}", ["", "", self.retry_hint(tasks[n]), *pad]))
        return rows, f"t:{self.first_task}" if self.first_task else first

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
        record = (owner.get("cleanup") if self._cleanup_known else None) or {}
        status = record.get("status") or "unknown"
        color = {"blocked": RED, "pending": YELLOW, "done": GREEN}.get(status, DIM)
        why = " ".join(str(record.get("reason") or "").split()) if reason else ""
        return f"[{color}]{esc(status)}[/]" + (f" [{DIM}]· {esc(why)}[/]" if why else "")

    def current(self) -> tuple[str, dict] | None:
        key = self.current_key()
        n = key[2:] if key and key.startswith("t:") else None
        task = (self.st.get("tasks") or {}).get(n)
        return None if task is None else (n, task)

    def update_panel(self) -> None:
        needs = open_needs(self.st)
        lines = [] if self.st.get("tasks") else [Text("No tasks yet.")]
        if needs:
            lines.append(self.inbox_line(needs))
        panel = self.query_one("#detail", Static)
        panel.update(Text("\n").join(lines))
        panel.display = bool(lines)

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
    def action_open(self) -> None:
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

    def refresh_cleanup_status(self) -> None:
        """Run `cleanup --status` in a thread worker, then reload."""
        self._cleanup_status(self.st)

    @work(thread=True)
    def _cleanup_status(self, st: dict) -> None:
        done, why = run_state(st, "cleanup", "--status", timeout=TIMEOUT)
        self.app.call_from_thread(self._status_read, done, why)

    def _status_read(self, done: subprocess.CompletedProcess | None, why: str) -> None:
        if not done or done.returncode != 0:
            self.app.notify(f"cleanup status: {why or failure(done)}", severity="warning", markup=False)
        if done and done.returncode in (0, 1):  # exit 1: written, with the failed items blocked
            self._cleanup_known = True
            self.app.action_refresh()

    def action_view_log(self) -> None:
        self.view_file(self.st["_dir"] / "cleanup.log", "text")

    def action_cleanup(self) -> None:
        tasks = (self.st.get("tasks") or {}).values()
        if not flowy_cleanup.has_targets(cleanup_settings(self.st["_dir"])):
            self.warn("nothing to clean: every cleanup target is off in flowy.yaml")
        elif self.st.get("stage") != "released" and \
                not any(t.get("stage") in flowy_cleanup.CLEANED_STAGES for t in tasks):
            self.warn("nothing to clean: no merged tasks")
        else:
            self.app.push_screen(CleanupDialog(self.st), self._cleaned)

    def _cleaned(self, ran: bool | None) -> None:
        if ran:
            self._cleanup_known = True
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
