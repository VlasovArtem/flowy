"""The board's config screen: `flowy config list --json` per key, edits saved through `flowy config`."""
from __future__ import annotations

import json

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.widgets import Input, Static, Switch

import agterm

from .base import BoardTable, FlowyScreen, HeaderBar
from .confirm import ConfirmDialog
from .footer import BoardFooter


def show(value) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        return ", ".join(str(i) for i in value) if value else "[]"
    return str(value)


class Cell(Text):
    """A plain-text cell that also equals its text as a str."""

    def __eq__(self, other: object) -> bool:
        return self.plain == other if isinstance(other, str) else super().__eq__(other)

    __hash__ = Text.__hash__


class ConfigEditDialog(ConfirmDialog):
    """Edit one key at the global or the workspace level; an empty value unsets it."""

    DEFAULT_CSS = """
    ConfigEditDialog #level { align-horizontal: left; margin-bottom: 1; }
    ConfigEditDialog #level > Static { width: auto; padding: 1 1; }
    """

    def __init__(self, key: str, info: dict, ws: str) -> None:
        allowed = info.get("allowed")
        allowed = " | ".join(show(a) for a in allowed) if isinstance(allowed, list) else str(allowed)
        super().__init__(f"Edit {key}", [f"allowed: {allowed}", f"default: {show(info.get('default'))}",
                                         "An empty value removes the key from the chosen level."], "Save")
        self.key_name, self.info, self.ws = key, info, ws
        self._input = Input(value="" if info.get("global") is None else show(info["global"]), id="value")
        self._global = Switch(value=True, id="global")

    def compose(self) -> ComposeResult:
        with VerticalScroll():
            yield Static(Text(self.heading + "\n"))
            yield Static(Text("\n".join(self.lines) + "\n"))
            yield self._input
            with Horizontal(id="level"):
                yield self._global
                yield Static(Text(f"global (off = workspace {self.ws})"))
            yield from self.compose_buttons()

    def on_switch_changed(self, event: Switch.Changed) -> None:
        level = "global" if event.value else "workspace"
        current = self.info.get(level)
        self._input.value = "" if current is None else show(current)

    @property
    def value(self) -> str:
        return self._input.value

    @property
    def level(self) -> str:
        return "global" if self._global.value else "workspace"


class ConfigScreen(FlowyScreen):
    BINDINGS = [
        Binding("escape", "app.pop_screen", "Back"),
        Binding("enter", "edit", "Edit"),
        Binding("g", "reread", "Refresh"),
        Binding("q", "app.quit", "Quit", show=False),
    ]

    def __init__(self, ws: str) -> None:
        super().__init__()
        self.ws = ws
        self.keys: dict = {}
        self.hashes: dict = {}
        self._saving = False

    def compose(self) -> ComposeResult:
        yield HeaderBar()
        yield BoardTable("Edit")
        yield BoardFooter()

    def on_mount(self) -> None:
        t = self.query_one(BoardTable)
        for label in ("Key", "Global", "Workspace", "Effective", "Source"):
            t.add_column(label)
        t.focus()
        self.action_reread()

    def refresh_data(self) -> None:
        self.query_one(HeaderBar).show(self.ws, "Config")

    @staticmethod
    def save_args(key: str, value: str, level: str, ws: str, hashes: dict) -> list[str]:
        """The `flowy config` arguments of one save; an empty value unsets the key."""
        where = ["--global"] if level == "global" else ["--workspace", ws]
        head = ["set", key, value] if value != "" else ["unset", key]
        return [*head, *where, "--expect-hash", hashes.get(level) or ""]

    def action_reread(self) -> None:
        self._read()

    @work(thread=True, exclusive=True, group="read")
    def _read(self) -> None:
        done = agterm.run_flowy_config("list", "--json", "--workspace", self.ws)
        self.app.call_from_thread(self._show, done)

    def _show(self, done) -> None:
        if not self.is_attached:
            return
        t = self.query_one(BoardTable)
        data = None
        if done.returncode == 0:
            try:
                data = json.loads(done.stdout)
            except ValueError:
                pass
        if data is None:
            self.warn((done.stderr or "").strip() or "flowy config list failed", "error")
            self.keys, self.hashes = {}, {}
            t.clear()
            return
        self.keys, self.hashes = data["keys"], data.get("hash") or {}
        keep = self.current_key()
        t.clear()
        for key, info in self.keys.items():
            source = info.get("source") or ""
            t.add_row(*(Cell(show(v)) for v in (key, info.get("global"), info.get("workspace"), info.get("value"))),
                      Cell(source), key=key)
        if keep in self.keys:
            t.move_cursor(row=list(self.keys).index(keep))

    def current_key(self) -> str | None:
        t = self.query_one(BoardTable)
        if not t.row_count:
            return None
        return t.coordinate_to_cell_key(t.cursor_coordinate).row_key.value

    def on_data_table_row_selected(self, _event) -> None:
        self.action_edit()

    def action_edit(self) -> None:
        key = self.current_key()
        if key is None or self._saving:
            return

        dialog = ConfigEditDialog(key, self.keys[key], self.ws)
        hashes = dict(self.hashes)  # the snapshot the dialog's row was shown from
        self.app.push_screen(dialog, lambda ok: self._confirmed(dialog, key, hashes, ok))

    def _confirmed(self, dialog: ConfigEditDialog, key: str, hashes: dict, ok: bool | None) -> None:
        if not ok:
            return
        args = self.save_args(key, dialog.value, dialog.level, self.ws, hashes)
        self._saving = True
        self._save(args)

    @work(thread=True)
    def _save(self, args: list[str]) -> None:
        done = agterm.run_flowy_config(*args)
        self.app.call_from_thread(self._saved, done)

    def _saved(self, done) -> None:
        self._saving = False
        if done.returncode == 0:
            self.warn((done.stdout or "").strip() or "saved", "information")
            self.action_reread()
        else:
            self.warn((done.stderr or "").strip() or f"flowy config exit {done.returncode}", "error")
