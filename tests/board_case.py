"""Shared base class for the Textual board tests: a faster, hermetic event loop and startup."""
import asyncio
import collections
import gc
import json
import os
import pathlib
import sys
import re
import shutil
import tempfile
import unittest
from unittest import mock

from tests.helpers import ROOT, write

sys.path.insert(0, str(ROOT / "tui"))
try:
    import agterm  # noqa: E402
    import board  # noqa: E402
    import flowy_cleanup  # noqa: E402
    import headless  # noqa: E402
    from screens.feature import FeatureScreen  # noqa: E402
    import textual.app  # noqa: E402
    import textual.pilot  # noqa: E402
    from textual.css.stylesheet import Stylesheet  # noqa: E402
    from textual.widgets import Button  # noqa: E402
except ImportError:
    agterm = board = flowy_cleanup = headless = FeatureScreen = textual = textual_idle = Stylesheet = Button = None
else:
    from tests import textual_idle  # noqa: E402  (outside the guard: a renamed Textual name must raise)


def fake_workspace_config(fdir):
    """`flowy_cleanup._workspace_config` without yq: only the flat `cleanup:` section the board tests write."""
    path = fdir.parent.parent / "flowy.yaml"
    if fdir.parent.name != "features" or not path.is_file():
        return None
    section = re.search(r"^cleanup:\n((?:  .*\n?)+)", path.read_text(encoding="utf-8"), re.M)
    if not section:
        return {}
    values = {}
    for line in section[1].splitlines():
        key, value = (x.strip() for x in line.split(":", 1))
        values[key] = {"true": True, "false": False}.get(value, value.strip('"'))
    return {"cleanup": values}


_PARSE_CACHE = collections.OrderedDict()  # process-wide LRU of parsed rules (ADR 0072)
_PARSE_CACHE_MAX = 512
_installed = []  # (class, name, original) of the patches in place


def _cached_parse_rules(original):
    def _parse_rules(self, *args, **kwargs):
        try:
            key = (args, tuple(sorted(kwargs.items())), tuple(sorted(self._variables.items())))
            hash(key)
        except TypeError:
            return original(self, *args, **kwargs)
        hit = _PARSE_CACHE.get(key)
        if hit is not None:
            _PARSE_CACHE.move_to_end(key)
            return list(hit)
        rules = original(self, *args, **kwargs)  # a raise is not stored
        if not any(rule.errors for rule in rules):
            _PARSE_CACHE[key] = list(rules)
            if len(_PARSE_CACHE) > _PARSE_CACHE_MAX:
                _PARSE_CACHE.popitem(last=False)
        return list(rules)
    return _parse_rules


def install_patches(stylesheet_cls, button_cls):
    """Install the CSS parse cache and the no-op button press effect (ADR 0072); a missing name raises."""
    original_parse = getattr(stylesheet_cls, "_parse_rules")
    original_effect = getattr(button_cls, "_start_active_affect")
    _installed.append((stylesheet_cls, "_parse_rules", original_parse))
    stylesheet_cls._parse_rules = _cached_parse_rules(original_parse)
    _installed.append((button_cls, "_start_active_affect", original_effect))
    button_cls._start_active_affect = lambda self: None


def uninstall_patches():
    """Undo the latest `install_patches` (installs nest: each call undoes its own two patches)."""
    for _ in range(2):
        if not _installed:
            return
        cls, name, original = _installed.pop()
        setattr(cls, name, original)


async def reset_to_root(pilot):
    """Pop screens back to the base screen and let the app settle.

    The case still owns any toggle it set (filters, hidden rows) and must undo it."""
    while len(pilot.app.screen_stack) > 1:
        await pilot.app.pop_screen()
    await pilot.pause()
    await pilot.app.workers.wait_for_complete()
    await pilot.pause()


def write_workspaces(root, spec, replace=False):
    """Write {workspace: {feature: state fields}} under root; replace=True first deletes every child of root."""
    if replace:
        for child in root.iterdir():
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
    for ws, features in spec.items():
        write(root, f"{ws}/flowy.yaml", "repo: /src/repo\n")
        for name, fields in features.items():
            state = {"feature": name, "stage": "todo", "tasks": {}, "needs": [], **fields}
            write(root, f"{ws}/features/{name}/state.json", json.dumps(state))


class BoardCase(unittest.IsolatedAsyncioTestCase):
    """No asyncio debug mode, no startup subprocesses, no refresh/sync timers, no yq for the cleanup settings,
    no waiting for CPU idle (`tests/textual_idle.py`).

    Tests that need the real `agterm.live_snapshot` call `real_live_snapshot()`; the start gate passes
    unless a test calls `real_start_gate()`. No task is a tick task unless a test patches `headless.tick_task`
    (the real one runs `flowy ws engine`). The feature page runs no cleanup status refresh unless a test calls
    `real_cleanup_status()`.
    """

    async def asyncSetUp(self):
        asyncio.get_running_loop().set_debug(False)
        if board is None:
            return
        threshold = gc.get_threshold()

        def restore_gc():
            gc.set_threshold(*threshold)
            gc.unfreeze()
        self.addCleanup(restore_gc)  # first: runs also when a later set-up step fails
        gc.freeze()
        gc.set_threshold(50_000, *threshold[1:])
        install_patches(Stylesheet, Button)
        self.addCleanup(uninstall_patches)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.xdg = pathlib.Path(tmp.name).resolve()  # a developer's real global settings never reach the tests
        env = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.xdg)})
        env.start()
        self.addCleanup(env.stop)
        self._live_snapshot = mock.patch.object(agterm, "live_snapshot", return_value=({}, True))
        self._start_gate = mock.patch.object(headless, "start_gate", return_value="")
        self._tick_task = mock.patch.object(headless, "tick_task", return_value=False)
        self._cleanup_status = mock.patch.object(FeatureScreen, "refresh_cleanup_status")
        settings = mock.patch.object(flowy_cleanup, "_workspace_config", fake_workspace_config)
        patchers = [settings, self._cleanup_status, self._start_gate, self._tick_task, mock.patch.object(agterm, "has_agterm", return_value=False), self._live_snapshot,
                    mock.patch.object(board.Board, "REFRESH_EVERY", 0), mock.patch.object(board.Board, "SYNC_EVERY", 0),
                    mock.patch.object(board.Board, "CLEANUP_EVERY", 0),
                    # Textual waits for an idle process; wait for the messages instead (ADR 0035)
                    mock.patch.object(textual.pilot, "wait_for_idle", textual_idle.wait_for_idle),
                    mock.patch.object(textual.app, "wait_for_idle", textual_idle.wait_for_idle)]
        for patcher in patchers:
            patcher.start()
            self.addCleanup(patcher.stop)

    def case(self, name):
        """One former test method grouped into a shared app session; `name` is its original method name,
        pinned by tests/test_run_parallel.py BoardTestIdsTest."""
        return self.subTest(case=name)

    def write_global(self, text):
        """The global settings file under this test's XDG_CONFIG_HOME."""
        path = self.xdg / "flowy" / "config.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
        return path

    def real_live_snapshot(self) -> None:
        """Use the real `agterm.live_snapshot` (for tests that fake `agterm.agterm`)."""
        self._live_snapshot.stop()  # safe to repeat

    def real_start_gate(self) -> None:
        """Use the real `headless.start_gate` (runs `flowy-task-step start-gate`)."""
        self._start_gate.stop()  # safe to repeat

    def real_cleanup_status(self) -> None:
        """Use the real `FeatureScreen.refresh_cleanup_status` (for tests that fake `agterm.run_flowy_state`)."""
        self._cleanup_status.stop()  # safe to repeat
