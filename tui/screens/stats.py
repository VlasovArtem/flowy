"""The Statistics screen of a workspace: counts, cost, disk and RAM, read by bin/flowy-stats."""
from __future__ import annotations

import importlib.util
import json
import os
import pathlib
import subprocess
import sys
from importlib.machinery import SourceFileLoader

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.widgets import Static

import board_model

from .base import FlowyScreen, HeaderBar
from .footer import BoardFooter

SCRIPT = board_model.ROOT / "bin" / "flowy-stats"


def _script():
    """bin/flowy-stats as a module (it has no .py suffix): the screen shows the same text."""
    loader = SourceFileLoader("flowy_stats_script", str(SCRIPT))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    write, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    path = list(sys.path)
    try:
        loader.exec_module(module)
    finally:
        sys.dont_write_bytecode, sys.path[:] = write, path
    return module


def read_suggestion(ws_dir: pathlib.Path, board_pid: int) -> str:
    """The stats role's suggestions, or why there are none. Blocks: call from a worker."""
    argv = [sys.executable, str(SCRIPT), "suggest", "--ws-dir", str(ws_dir), "--board-pid", str(board_pid)]
    try:
        # no timeout here: the script limits the model call, and killing it would leave the model running
        done = subprocess.run(argv, capture_output=True, text=True, errors="replace")
    except OSError as e:
        return f"flowy-stats failed: {e}"
    if done.returncode != 0:
        return done.stderr.strip()[-300:] or f"flowy-stats exit {done.returncode}"
    return done.stdout.strip()


def read_stats(ws_dir: pathlib.Path, board_pid: int) -> tuple[dict | None, str]:
    """(statistics, "") of the workspace, or (None, why). Blocks: call from a worker."""
    argv = [sys.executable, str(SCRIPT), "--ws-dir", str(ws_dir), "--json", "--board-pid", str(board_pid)]
    try:
        done = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=120)
        if done.returncode != 0:
            return None, done.stderr.strip()[-300:] or f"flowy-stats exit {done.returncode}"
        return json.loads(done.stdout), ""
    except (OSError, ValueError, subprocess.TimeoutExpired) as e:
        return None, f"flowy-stats failed: {e}"


class StatsScreen(FlowyScreen):
    BINDINGS = [
        Binding("escape", "app.pop_screen", "Back"),
        Binding("g", "reread", "Refresh"),
        Binding("s", "suggest", "Suggest"),
        Binding("q", "app.quit", "Quit", show=False),
    ]

    def __init__(self, ws: str) -> None:
        super().__init__()
        self.ws = ws
        self._reading = False
        self._suggesting = False

    def compose(self) -> ComposeResult:
        yield HeaderBar()
        with VerticalScroll():
            yield Static("", id="stats", markup=False)
            yield Static("", id="suggestion", markup=False)
        yield BoardFooter()

    def on_mount(self) -> None:
        self.action_reread()

    def refresh_data(self) -> None:
        # the app's periodic reload lands here: it only redraws the header, a read walks the disk
        self.query_one(HeaderBar).show(self.ws, "Statistics")

    def action_reread(self) -> None:
        if not self._reading:
            self._reading = True
            self.query_one("#stats", Static).update(Text("reading…"))
            self._read()

    @work(thread=True)
    def _read(self) -> None:
        data, why = read_stats(board_model.flowy_config.workspace_dir(self.ws, board_model.WORKSPACES), os.getpid())
        self.app.call_from_thread(self._show, data, why)

    def _show(self, data: dict | None, why: str) -> None:
        self._reading = False
        if self.is_attached:
            self.query_one("#stats", Static).update(Text(why if data is None else _script().stats_text(data)))

    def action_suggest(self) -> None:
        if not self._suggesting:
            self._suggesting = True
            self.query_one("#suggestion", Static).update(Text("\nasking for suggestions…"))
            self._suggest()

    @work(thread=True)
    def _suggest(self) -> None:
        text = read_suggestion(board_model.flowy_config.workspace_dir(self.ws, board_model.WORKSPACES), os.getpid())
        self.app.call_from_thread(self._show_suggestion, text)

    def _show_suggestion(self, text: str) -> None:
        self._suggesting = False
        if self.is_attached:
            self.query_one("#suggestion", Static).update(Text(f"\nsuggestions\n{text}"))
