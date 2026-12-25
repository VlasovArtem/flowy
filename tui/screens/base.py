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
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.coordinate import Coordinate
from textual.screen import Screen
from textual.widgets import DataTable, Static

import agterm
import board_links
import headless
from board_model import task_order
from theme import BLUE, DIM, GREEN, RED, YELLOW

from .close import failure, run_state
from .confirm import ConfirmDialog
from .footer import open_more

STATUS_GLYPH = {"blocked": f"[b {RED}]◆ waiting[/]", "active": f"[{GREEN}]▶ running[/]",
                "completed": f"[{YELLOW}]✓ done[/]", None: f"[{DIM}]· idle[/]", "closed": f"[{DIM}]✕ closed[/]"}
GROUP_COLOR = {"blocked": RED, "processing": GREEN, "open": "", "ready": YELLOW, "hidden": DIM}  # feature groups
MIN_TITLE = 10  # a title column never gets narrower than this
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
        return f"[{DIM}]-[/]"
    info = app.live.get(sid.upper())
    if agterm.is_live(info):
        return STATUS_GLYPH.get(info.get("status"), STATUS_GLYPH[None])
    # a missing session is proven closed only by a complete snapshot; an observed exit always is
    if info is None and not app.live_complete:
        return f"[{DIM}]-[/]"
    return STATUS_GLYPH["closed"]


def repo_name(st: dict) -> str | None:
    return st.get("github_repo") or st.get("_github_repo")


@functools.cache
def _diff_dir() -> str:
    """The board's private dir for diffs, removed on exit: an overlay may read its file at any time before."""
    path = agterm.private_tmpdir()
    atexit.register(agterm.remove_tmpdir, path)
    return path


def group_heading(glyph: str, title: str, count: int, color: str = "") -> str:
    """The markup of a group's heading row."""
    style = f"b {color}" if color else "b"
    return f"[{style}]{glyph} {title} ({count})[/]"


class ClickAction(Static):
    """A chip or line whose primary click runs an action of its screen."""

    def __init__(self, action: str, content="", **kwargs) -> None:
        super().__init__(content, **kwargs)
        self.click_action = action

    async def _on_click(self, event: events.Click) -> None:
        if event.button == 1:
            event.stop()
            if event.chain > 1:  # the first click of a double-click has run it
                return
            await self.screen.run_action(self.click_action)


class HeaderBar(Vertical):
    """Crumbs on the left, status on the right; a second line only for a last change, failures or warnings."""

    def __init__(self) -> None:
        super().__init__(id="header")
        self.crumbs, self.status, self.extra = Static(id="crumbs"), Static(id="status"), Static(id="extra")

    def compose(self) -> ComposeResult:
        with Horizontal():
            yield self.crumbs
            yield self.status
        yield self.extra

    def show(self, *crumbs: str, counts: Text | None = None) -> None:
        # every dynamic value goes in as rich Text: Textual would parse a str as its own markup
        parts = [Text("flowy board", style=f"bold {BLUE}"), *(Text(c) for c in crumbs)]
        parts[-1].stylize("bold")
        self.crumbs.update(Text(" › ", style=DIM).join(parts))
        sync, _, rest = self.app.sync_status().partition("\n")
        status = Text(" · ").join([*([counts] if counts else []), Text(sync)])
        status.highlight_words(["⟳"], GREEN)
        self.status.update(status)
        extra = Text(rest)
        extra.highlight_regex(r"sync failed: .*", RED)
        self.extra.update(extra)
        self.extra.display = bool(rest)


class FlowyScreen(Screen):
    """A screen that rebuilds from the app's model when it resumes."""

    BINDINGS = [Binding("f2,full_stop", "more", "More", show=False)]

    def action_more(self) -> None:
        open_more(self)

    def on_screen_resume(self) -> None:
        # a resize while a screen above was shown changed the app's -narrow class; restyle this one before it fills
        self.update_node_styles(animate=False)
        self.refresh_data()

    def refresh_data(self) -> None:
        raise NotImplementedError

    def on_resize(self, event: events.Resize) -> None:
        """Textual forwards the app's Resize to the screens: the app's narrow class follows from here."""
        fit = getattr(self.app, "fit_layout", None)
        if fit:
            fit(event.size.width)

    def warn(self, message: str, severity: str = "warning") -> None:
        """Notify with plain text: dynamic values are never parsed as markup."""
        self.notify(message, severity=severity, markup=False)

    @work(thread=True)
    def _open_page(self, st: dict, n: str) -> None:
        """Open (or restore) the page of task n: `flowy-task-view <feature-dir> <n> --open`."""
        argv = [str(headless.ROOT / "bin" / "flowy-task-view"), str(pathlib.Path(st["_dir"]).resolve()),
                str(n), "--open"]
        try:
            done = subprocess.run(argv, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=60,
                                  env={**os.environ, "FLOWY_WS": st["_ws"]})
        except (OSError, subprocess.SubprocessError) as e:
            self.app.call_from_thread(self.warn, f"page not opened: {e}", "error")
            return
        if done.returncode:
            reason = (done.stderr or done.stdout or "").strip() or f"exit {done.returncode}"
            self.app.call_from_thread(self.warn, f"page not opened: {reason}", "error")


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


class BoardTable(DataTable):
    """A row-cursor table whose Enter shows in the footer, refilled when its size changes."""

    def __init__(self, enter: str) -> None:
        super().__init__(cursor_type="row", zebra_stripes=True)
        self._bindings = self._bindings.copy()
        self._bindings.key_to_bindings["enter"] = [Binding("enter", "select_cursor", enter)]

    async def _on_click(self, event: events.Click) -> None:
        """One primary click on a row selects and opens it; DataTable would open only the cursor's row."""
        meta = event.style.meta
        row = meta.get("row", -1)  # -1 is the column header
        if row < 0 or "column" not in meta:
            return
        event.prevent_default()  # DataTable selects even from right of the last column
        event.stop()
        if event.button != 1 or event.chain > 1 or meta.get("out_of_bounds") or row >= self.row_count:
            return
        self.move_cursor(row=row)
        self.action_select_cursor()

    def on_resize(self) -> None:
        if self.screen is self.app.screen:
            self.screen.refresh_data()


class GroupedTable(BoardTable):
    """A table whose rows keyed `g:...` (headings, hints) the cursor never lands on."""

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
        if 0 <= row < self.row_count and self.is_heading(row):
            event.prevent_default()  # BoardTable would move to the nearest selectable row and open it
            event.stop()


class BoardScreen(FlowyScreen):
    """A header, one row-cursor DataTable and a panel for the selected row, rebuilt from the app's model."""

    COLUMNS: tuple = ()
    TITLE_COLUMN: int | None = None  # takes the width the other columns leave

    def on_data_table_row_highlighted(self, _event) -> None:
        self.update_panel()

    def on_data_table_row_selected(self, _event) -> None:
        self.action_open()

    def current_key(self) -> str | None:
        t = self.query_one(DataTable)
        if not t.row_count:
            return None
        return t.coordinate_to_cell_key(t.cursor_coordinate).row_key.value

    def fill(self, rows: list[tuple[str, list[str]]], default: str | None = None, height: int = 1) -> None:
        """Replace the table's (key, markup cells) rows, keeping the selected row; headings are one line high."""
        t = self.query_one(DataTable)
        keep = self.current_key()
        t.clear(columns=True)
        texts = [(key, [rich_text(c) for c in cells]) for key, cells in rows]
        width = self.fit_titles(t, texts)
        for i, label in enumerate(self.COLUMNS):
            t.add_column(label, width=width if i == self.TITLE_COLUMN else None)
        for key, cells in texts:
            t.add_row(*cells, key=key, height=1 if key.startswith("g:") else height)
        keys = [key for key, _ in rows]
        target = keep if keep in keys else default
        if target in keys:
            t.move_cursor(row=keys.index(target))
        self.update_panel()

    def fit_titles(self, t: DataTable, rows: list[tuple[str, list[Text]]]) -> int | None:
        """Shorten the titles to what the other columns leave: the title column's width, or None before layout.

        Headings are never shortened."""
        column = self.TITLE_COLUMN
        if column is None or not t.size.width:
            return None
        others = sum(max([len(label), *(cells[i].cell_len for _, cells in rows)]) + 2 * t.cell_padding
                     for i, label in enumerate(self.COLUMNS) if i != column)
        room = t.size.width - 2 * t.cell_padding
        if len(rows) + 1 > t.size.height:
            room -= t.styles.scrollbar_size_vertical
        headings = [cells[column].cell_len for key, cells in rows if key.startswith("g:")]
        width = max(room - others, MIN_TITLE, *headings)
        for key, cells in rows:
            if not key.startswith("g:"):
                cells[column].truncate(width, overflow="ellipsis")
        return width

    def update_panel(self) -> None:
        raise NotImplementedError

    def action_open(self) -> None:
        raise NotImplementedError

    def action_toggle_released(self) -> None:
        self.app.show_released = not self.app.show_released
        self.refresh_data()

    def release_feature(self, st: dict) -> None:
        """Mark a release-ready feature released, after a confirmation."""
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
