"""The board's config screen (task 432/3): it shows `flowy config list --json` and saves through `flowy config`."""
import contextlib
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from tests.board_case import BoardCase, board
from tests.helpers import ROOT, write
from tests.test_board_screens import cell, highlight, keys, screen_name, settle, workspaces

sys.path.insert(0, str(ROOT / "bin"))
sys.path.insert(0, str(ROOT / "tui"))
import agterm  # noqa: E402
import flowy_config  # noqa: E402

try:
    from textual.widgets import Input, Switch
    from screens.config import ConfigScreen
except ImportError:
    ConfigScreen = None

HAS_YQ = shutil.which("yq") is not None
KEY, GLOBAL, WORKSPACE, EFFECTIVE, SOURCE = range(5)


def fake_run_flowy_config(root, calls):
    """`agterm.run_flowy_config` that runs `flowy_config.main` in-process on the fixture workspaces."""
    lock = threading.Lock()  # per fake, so no state outlives its test

    def run(*args, timeout=15):
        calls.append(args)
        out, err = io.StringIO(), io.StringIO()
        with lock, mock.patch.object(flowy_config, "WSROOT", root), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = flowy_config.main(list(args))
        return subprocess.CompletedProcess(["flowy", "config", *args], code, out.getvalue(), err.getvalue())
    return run


async def until_cell(pilot, app, key, column, expected, timeout=5.0):
    """Wait (bounded, no fixed sleep) until the cell shows `expected`; returns the last value seen."""
    deadline = time.monotonic() + timeout
    value = cell(app, key, column)
    while value != expected and time.monotonic() < deadline:
        await settle(pilot)
        value = cell(app, key, column)
    return value


def notes(app):
    return [n.message for n in app._notifications]


@unittest.skipIf(board is None or ConfigScreen is None, "textual not installed")
@unittest.skipUnless(HAS_YQ, "yq is required")
class ConfigScreenTest(BoardCase):
    @contextlib.asynccontextmanager
    async def config_screen(self, global_yaml="cleanup:\n  interval_minutes: 30\n", ws_yaml="repo: /src/repo\nengine: tick\n"):
        """The open config screen of workspace `flowy`: yields (app, pilot, root, global file, calls)."""
        with tempfile.TemporaryDirectory() as tmp, workspaces({"flowy": {"feat": {}}}) as root:
            gfile = write(pathlib.Path(tmp), "flowy/config.yaml", global_yaml)
            write(root, "flowy/flowy.yaml", ws_yaml)
            calls = []
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": tmp}), \
                    mock.patch.object(flowy_config, "WSROOT", root), \
                    mock.patch.object(agterm, "run_flowy_config", fake_run_flowy_config(root, calls)):
                app = board.Board()
                async with app.run_test(size=(140, 45)) as pilot:
                    await settle(pilot)
                    await highlight(pilot, "flowy")
                    await pilot.press("c")
                    await settle(pilot)
                    yield app, pilot, root, gfile, calls

    async def test_screen_shows_levels_and_sources(self):
        async with self.config_screen() as (app, pilot, root, gfile, calls):
            self.assertEqual(screen_name(app), "ConfigScreen")
            self.assertEqual(len(keys(app)), len(flowy_config.KEYS))
            self.assertEqual(cell(app, "cleanup.interval_minutes", GLOBAL), "30")
            self.assertEqual(cell(app, "cleanup.interval_minutes", EFFECTIVE), "30")
            self.assertEqual(cell(app, "cleanup.interval_minutes", SOURCE), "global")
            self.assertEqual(cell(app, "engine", WORKSPACE), "tick")
            self.assertEqual(cell(app, "engine", SOURCE), "workspace")
            self.assertEqual(cell(app, "tick.max_fixes", SOURCE), "default")
            self.assertEqual(calls[0][:2], ("list", "--json"))
            self.assertIn("flowy", calls[0])

    async def edit(self, pilot, value, global_level=True, before_confirm=None):
        await pilot.press("enter")
        await settle(pilot)
        self.assertEqual(screen_name(pilot.app), "ConfigEditDialog")
        pilot.app.screen.query_one(Switch).value = global_level
        pilot.app.screen.query_one(Input).value = value
        await pilot.pause()
        if before_confirm:
            before_confirm()
        await pilot.press("ctrl+s")
        await settle(pilot)

    async def test_edit_saves_through_cli_and_shows_errors(self):
        async with self.config_screen() as (app, pilot, root, gfile, calls):
            self.assertEqual(screen_name(app), "ConfigScreen")
            await highlight(pilot, "cleanup.auto")
            before = gfile.read_text()
            # a rejected value: the CLI's allowed-values text is shown, the file stays
            await self.edit(pilot, "maybe")
            self.assertEqual(gfile.read_text(), before)
            self.assertTrue(any("true" in n and "false" in n for n in notes(app)), notes(app))
            self.assertEqual(calls[-1][0], "set")
            self.assertIn("--expect-hash", calls[-1])
            self.assertEqual(screen_name(app), "ConfigScreen")
            # a valid value: written, the approval notice shown, the row refreshed
            await self.edit(pilot, "true")
            self.assertIn("auto: true", gfile.read_text())
            self.assertTrue(any("approves" in n for n in notes(app)), notes(app))
            self.assertEqual(await until_cell(pilot, app, "cleanup.auto", GLOBAL, "true"), "true")
            self.assertEqual(await until_cell(pilot, app, "cleanup.auto", SOURCE, "global"), "global")
            # the file changed between opening the dialog and confirming: nothing is written
            await highlight(pilot, "cleanup.delete_worktree")
            changed = lambda: gfile.write_text(gfile.read_text() + "tick:\n  max_fixes: 4\n")
            notes_before = len(notes(app))
            await self.edit(pilot, "true", before_confirm=changed)
            self.assertNotIn("delete_worktree", gfile.read_text())
            self.assertTrue(any("changed since read" in n for n in notes(app)[notes_before:]), notes(app))


class ConfigCommandTest(unittest.TestCase):
    def test_run_flowy_config_builds_level_args(self):
        if ConfigScreen is None:
            self.skipTest("textual not installed")
        hashes = {"global": "g1", "workspace": "w1"}
        build = ConfigScreen.save_args
        self.assertEqual(build("cleanup.auto", "true", "global", "flowy", hashes),
                         ["set", "cleanup.auto", "true", "--global", "--expect-hash", "g1"])
        self.assertEqual(build("engine", "tick", "workspace", "flowy", hashes),
                         ["set", "engine", "tick", "--workspace", "flowy", "--expect-hash", "w1"])
        from tui.screens.config import show as tui_show
        import flowy_config
        key = "leader.required_checks"
        for value in (["ci", "lint"], []):
            text = tui_show(value)
            self.assertEqual(flowy_config.parse_cli(key, build(key, text, "global", "flowy", hashes)[2]), value)
        self.assertEqual(build("engine", "", "workspace", "flowy", hashes),
                         ["unset", "engine", "--workspace", "flowy", "--expect-hash", "w1"])
