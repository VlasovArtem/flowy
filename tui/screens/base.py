"""What the screens share: markup, session cells, the file, jump, link and diff actions, and the base screens."""
from __future__ import annotations

import atexit
import functools
import os
import pathlib
import re
import subprocess

from rich.text import Text
from textual import events, work
from textual.coordinate import Coordinate
from textual.screen import Screen
from textual.widgets import DataTable

import agterm
import board_links

STATUS_GLYPH = {"blocked": "[b red]◆ waiting[/]", "active": "[green]▶ running[/]",
                "completed": "[yellow]✓ done[/]", None: "[dim]· idle[/]", "closed": "[dim]✕ closed[/]"}
REFUSED = "agterm refused the overlay (another one open? ⌘W closes it)"


def rich_text(markup: str) -> Text:
    """Rich Text, never a str: Textual would parse a str with its own markup, which esc does not cover."""
    return Text.from_markup(markup, emoji=False)


def orchestrator_session(st: dict) -> str | None:
    orch = st.get("orchestrator")
    if isinstance(orch, dict) and orch.get("session"):
        return orch["session"]
    return st.get("session")


def session_cell(app, sid: str | None) -> str:
    if not sid:
        return "[dim]-[/]"
    info = app.live.get(sid.upper())
    if agterm.is_live(info):
        return STATUS_GLYPH.get(info.get("status"), STATUS_GLYPH[None])
    # a missing session is proven closed only by a complete snapshot; an observed exit always is
    if info is None and not app.live_complete:
        return "[dim]-[/]"
    return STATUS_GLYPH["closed"]


def repo_name(st: dict) -> str | None:
    return st.get("github_repo") or st.get("_github_repo")


@functools.cache
def _diff_dir() -> str:
    """The board's private dir for diffs, removed on exit: an overlay may read its file at any time before."""
    path = agterm.private_tmpdir()
    atexit.register(agterm.remove_tmpdir, path)
    return path


class FlowyScreen(Screen):
    """A screen that rebuilds from the app's model when it resumes."""

    def on_screen_resume(self) -> None:
        self.refresh_data()

    def refresh_data(self) -> None:
        raise NotImplementedError

    def warn(self, message: str, severity: str = "warning") -> None:
        """Notify with plain text: dynamic values are never parsed as markup."""
        self.notify(message, severity=severity, markup=False)

    def action_later(self, task: str) -> None:
        self.warn(f"not available yet: {task}", "information")


class FeatureScreenBase(FlowyScreen):
    """A screen of one feature: it follows the app's reloads of that feature."""

    def __init__(self, st: dict) -> None:
        super().__init__()
        self.st = st

    def reload(self) -> None:
        self.st = next((s for s in self.app.features if s["_dir"] == self.st["_dir"]), self.st)

    def view_file(self, path, kind: str = "markdown") -> None:
        if not path.exists():
            self.warn(f"{path.name} not written yet")
        elif not agterm.overlay(path, kind):
            self.warn(REFUSED, "error")

    def jump_to(self, sid: str | None, missing: str, closed: str) -> None:
        if not agterm.has_agterm(self.st["_ws"]):
            self.warn("needs agterm")
        elif not sid:
            self.warn(missing)
        elif not agterm.is_live(self.app.live.get(sid.upper())):
            self.warn(closed)
        elif not agterm.jump(sid, self.app.live):
            self.warn(f"could not select session {sid[:8]}", "error")

    def jump_task(self, task: dict) -> None:
        self.jump_to(task.get("session"), "no live session", "no live session")

    def open_task_url(self, task: dict) -> None:
        pr = task.get("pr")
        if not pr:
            self.warn("no PR yet")
            return
        url = board_links.pr_url(repo_name(self.st), pr)
        if not url:
            self.warn(f"cannot open PR {pr}: no valid github_repo or PR number")
        elif not board_links.open_url(url):
            self.warn(f"Could not open URL: {url}", "error")

    def diff_task(self, n: str, task: dict) -> None:
        repo, branch = self.st.get("repo"), task.get("branch")
        if not (repo and branch):
            self.warn("task has no branch (or the feature no repo) yet")
            return
        name = re.sub(r"[^\w.-]", "_", f"{self.st['_dir'].name}-{n}") + ".diff"
        self._diff(repo, f"origin/{task.get('base') or 'master'}...{branch}", name)

    @work(thread=True)
    def _diff(self, repo: str, revisions: str, name: str) -> None:
        try:
            out = subprocess.run(["git", "-C", repo, "diff", "--no-color", revisions],
                                 capture_output=True, text=True, errors="replace", timeout=60)
            if out.returncode != 0:
                error = out.stderr.strip()[:200] or "git diff failed"
            else:
                path = os.path.join(_diff_dir(), name)
                agterm.write_private(path, out.stdout or "(no changes)\n")
                error = "" if agterm.overlay(pathlib.Path(path), "text") else REFUSED
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            error = str(e)
        if error:
            self.app.call_from_thread(self.warn, error, "error")


class GroupedTable(DataTable):
    """A DataTable whose rows keyed `g:...` (headings, hints) the cursor never lands on."""

    def is_heading(self, row: int) -> bool:
        return self.ordered_rows[row].key.value.startswith("g:")

    def validate_cursor_coordinate(self, value: Coordinate) -> Coordinate:
        row, column = super().validate_cursor_coordinate(value)
        if self.row_count and self.is_heading(row):
            # the next row in the direction of travel, else the nearest one the other way
            step = 1 if row >= self.cursor_coordinate.row else -1
            ahead, behind = (range(row + s, self.row_count if s > 0 else -1, s) for s in (step, -step))
            row = next((r for r in (*ahead, *behind) if not self.is_heading(r)), row)
        return Coordinate(row, column)

    def _on_click(self, event: events.Click) -> None:
        row = event.style.meta.get("row", -1)  # -1 is the column header
        if row >= 0 and self.is_heading(row):
            event.prevent_default()  # DataTable would move to the next row and may select it
            event.stop()


class BoardScreen(FlowyScreen):
    """A header, one row-cursor DataTable and a panel for the selected row, rebuilt from the app's model."""

    COLUMNS: tuple = ()

    def on_data_table_row_highlighted(self, _event) -> None:
        self.update_panel()

    def on_data_table_row_selected(self, _event) -> None:
        self.action_open()

    def current_key(self) -> str | None:
        t = self.query_one(DataTable)
        if not t.row_count:
            return None
        return t.coordinate_to_cell_key(t.cursor_coordinate).row_key.value

    def fill(self, rows: list[tuple[str, list[str]]], default: str | None = None) -> None:
        """Replace the table's (key, markup cells) rows, keeping the selected row."""
        t = self.query_one(DataTable)
        if not t.columns:
            t.add_columns(*self.COLUMNS)
        keep = self.current_key()
        t.clear()
        for key, cells in rows:
            t.add_row(*(rich_text(c) for c in cells), key=key)
        keys = [key for key, _ in rows]
        target = keep if keep in keys else default
        if target in keys:
            t.move_cursor(row=keys.index(target))
        self.update_panel()

    def update_panel(self) -> None:
        raise NotImplementedError

    def action_open(self) -> None:
        raise NotImplementedError

    def action_toggle_released(self) -> None:
        self.app.show_released = not self.app.show_released
        self.refresh_data()
