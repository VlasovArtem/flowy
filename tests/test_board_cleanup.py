"""The board's cleanup: the automatic pass (features, interval, env, header line) and the feature page
(settings line, status, dialog, log)."""
import asyncio
import contextlib
import fcntl
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from tests.board_case import BoardCase, board, write_workspaces
from tests.cleanup_case import AGENT_VARS, ALL_ON, CleanupCase, flowy_cleanup
from tests.helpers import ROOT, write
from tests.test_board_screens import (EVIL, cell, keys, highlight, notes, open_feature, screen_name, settle, statics_saying,
                                      until, workspaces)
from tests.state_helper import read_state, write_state

sys.path.insert(0, str(ROOT / "tui"))
import agterm  # noqa: E402
import board_model  # noqa: E402
import board_sync  # noqa: E402

try:
    from rich.table import Table
    from textual.geometry import Region
    from textual.widgets import Button, DataTable, Static
    from screens.feature import FeatureScreen
except ImportError:
    pass

AUTO = {**ALL_ON, "auto": True}


class Recorder:
    """A stand-in for subprocess.run that records the flowy-state calls."""

    def __init__(self, returncode=0, stderr=""):
        self.calls = []
        self.returncode, self.stderr = returncode, stderr

    def __call__(self, argv, **kwargs):
        self.calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, self.returncode, "", self.stderr)

    def features(self):
        return sorted(pathlib.Path(argv[1]).name for argv, _ in self.calls)


class PassCase(CleanupCase):
    def loaded(self, *names):
        """The features as the board loads them."""
        out = []
        for name in names:
            fdir = self.ws / "features" / name
            out.append(dict(self.read_state(fdir), _dir=fdir, _ws="ws"))
        return out


class PassTest(PassCase):
    def test_auto_lock_busy_failure_isolated_no_repeat_log(self):
        self.merged_task(1)
        self.configure(cleanup=AUTO)
        self.save()
        busy = self.feature("B", 70)
        broken = self.feature("C", 71)
        st = self.read_state(broken)
        write_state(broken, dict(st, repo=str(self.tmp / "missing")))
        blocked = self.feature("D", 72, pr_state="OPEN")

        def run(argv, **kwargs):
            return subprocess.run(argv, **dict(kwargs, env=self.env))

        (busy / ".run").mkdir()
        with open(busy / ".run" / "cleanup.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            for now in (0, 600):
                result = board_sync.run_cleanup_pass(self.loaded("B", "C", "D", "F"), run, now)
                self.assertEqual(1, len(result.failures), result.failures)
                self.assertTrue(result.failures[0].startswith("C: "), result.failures)
                self.assertIn("service repo", result.failures[0])
        heads = self.git("for-each-ref", "--format=%(refname:short)", "refs/heads/").splitlines()
        self.assertNotIn("feature/F/1", heads)
        self.assertLessEqual({"feature/B/1", "feature/C/1", "feature/D/1"}, set(heads))
        self.assertFalse((busy / "cleanup.log").exists())
        entries = [json.loads(line) for line in (blocked / "cleanup.log").read_text().splitlines()]
        self.assertEqual(["local_branch", "remote_branch"], [e["kind"] for e in entries])

    def test_pass_picks_unfinished_features_including_released(self):
        self.configure(cleanup=AUTO)
        self.task(1, "feature/F/1", stage="pr-review", pr=11)
        self.save()
        self.feature("G", 70)  # released, so plan_tick hides it
        done = self.feature("H", 71)
        waiting = self.feature("I", 72)
        settings = flowy_cleanup.load_settings(done)
        records, feature = flowy_cleanup.status_of(flowy_cleanup.Plan(sessions={"1": ""}), [], settings, None)
        self.assertEqual("done", feature["status"])
        for fdir, extra in ((done, {}), (waiting, {"pr": "90"})):  # I: its feature PR is not merged yet
            st = self.read_state(fdir)
            st["tasks"]["1"]["cleanup"] = records["1"]
            write_state(fdir, dict(st, cleanup=feature, **extra))

        run = Recorder()
        board_sync.run_cleanup_pass(self.loaded("F", "G", "H", "I"), run, 0)
        self.assertEqual(["G", "I"], run.features())
        for argv, kwargs in run.calls:
            self.assertEqual(["cleanup", "--auto", "--budget", "240"], argv[2:])
            self.assertEqual(300, kwargs["timeout"])

        self.configure(cleanup={**AUTO, "disposable": ["x"]})  # other settings reopen a done feature
        run = Recorder()
        board_sync.run_cleanup_pass(self.loaded("H"), run, 0)
        self.assertEqual(["H"], run.features())

    def test_pass_runs_on_interval_apart_from_sync(self):
        self.merged_task(1)
        self.configure(cleanup={**AUTO, "interval_minutes": 5})
        self.save()
        features = self.loaded("F")
        cleaner = board_sync.Cleaner()
        run = Recorder()
        for now, calls in ((1000, 1), (1060, 1), (1299, 1), (1300, 2), (1360, 2), (1600, 3)):
            result = cleaner.try_pass(features, run=run, now=now)
            self.assertEqual(calls, len(run.calls), now)
            if result is not None:
                self.assertEqual([], result.failures)

        with mock.patch.object(agterm, "run_flowy_state", return_value=subprocess.CompletedProcess([], 0, "", "")) \
                as state, mock.patch.object(board_sync, "token_env", return_value={}):
            board_sync.run_tick([dict(features[0], stage="in-progress")],
                                run=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "[]", ""))
        self.assertEqual(["sync"], [c.args[1] for c in state.call_args_list])

    def test_stop_ends_the_pass_before_the_next_feature(self):
        self.merged_task(1)
        self.configure(cleanup=AUTO)
        self.save()
        self.feature("G", 70)
        cleaner = board_sync.Cleaner()
        calls = []

        def run(argv, **kwargs):
            calls.append(argv)
            cleaner.stop.set()
            return subprocess.CompletedProcess(argv, 0, "", "")

        cleaner.try_pass(self.loaded("F", "G"), run=run, now=0)
        self.assertEqual(1, len(calls))

    def test_warnings_of_settings_and_successful_calls_are_reported(self):
        self.merged_task(1)
        self.configure(cleanup={**ALL_ON, "auto": "yes"})
        self.save()
        self.feature("G", 70)
        settings = flowy_cleanup.load_settings(self.fdir)
        stderr = f"warning: {settings.warnings[0]}\nflowy-state: cannot write cleanup.log: denied\n"
        result = board_sync.run_cleanup_pass(self.loaded("F", "G"), Recorder(0, stderr), 0)
        self.assertEqual([], result.failures)
        self.assertEqual([settings.warnings[0], "F: flowy-state: cannot write cleanup.log: denied",
                          "G: flowy-state: cannot write cleanup.log: denied"], result.warnings)

        # `auto` only in the global file: the pass takes it from there and calls flowy-state for both features
        self.configure(cleanup=ALL_ON)
        path = self.write_global("cleanup:\n  auto: true\n")
        run = Recorder()
        result = board_sync.run_cleanup_pass(self.loaded("F", "G"), run, 0)
        self.assertEqual(["F", "G"], run.features())
        self.assertEqual(([], []), (result.failures, result.warnings))

        # a malformed global file: a warning naming it, no call for that workspace
        path.write_text("cleanup: [\n")
        run = Recorder()
        last = {}
        result = board_sync.run_cleanup_pass(self.loaded("F", "G"), run, 0, last)
        self.assertEqual([], run.calls)
        self.assertEqual([], result.failures)
        self.assertEqual(1, len(result.warnings), result.warnings)
        self.assertIn(str(path), result.warnings[0])
        # the error is shown again only after the interval (10 min by default)
        self.assertIsNone(board_sync.run_cleanup_pass(self.loaded("F", "G"), run, 60, last))
        again = board_sync.run_cleanup_pass(self.loaded("F", "G"), run, 11 * 60, last)
        self.assertIn(str(path), again.warnings[0])
        self.assertEqual([], run.calls)

    def test_overlapping_pass_is_skipped(self):
        self.merged_task(1)
        self.configure(cleanup=AUTO)
        self.save()
        cleaner = board_sync.Cleaner()
        inner = []

        def run(argv, **kwargs):
            inner.append(cleaner.try_pass(self.loaded("F"), run=run, now=10 ** 6))
            return subprocess.CompletedProcess(argv, 0, "", "")

        cleaner.try_pass(self.loaded("F"), run=run, now=0)
        self.assertEqual(["skipped"], inner)

    def test_board_call_not_refused(self):
        self.merged_task(1)
        self.configure(cleanup=AUTO)
        self.save()
        markers = {name: "1" for name in AGENT_VARS}
        run = Recorder()
        with mock.patch.dict(os.environ, {**markers, "FLOWY_KEEP": "1"}):
            board_sync.run_cleanup_pass(self.loaded("F"), run, 0)
            agterm.run_flowy_state(self.fdir, "cleanup", "--status", run=run)
        self.assertEqual(2, len(run.calls))
        for _, kwargs in run.calls:
            self.assertEqual(set(), set(AGENT_VARS) & set(kwargs["env"]))
            self.assertEqual("1", kwargs["env"]["FLOWY_KEEP"])
            self.assertIn("PATH", kwargs["env"])


@unittest.skipIf(board is None, "textual is not installed")
class BoardTest(BoardCase):
    async def test_cleanup_failures_have_their_own_line(self):
        app = board.Board()
        with mock.patch.object(app, "refresh_screens"):
            app.on_cleanup_result(board_sync.CleanupResult(failures=["F: boom"]))
            lines = app.sync_status().splitlines()
            self.assertIn("cleanup failed: F: boom", lines)
            self.assertFalse(any("sync failed" in line for line in lines), lines)
            app.on_cleanup_result(board_sync.CleanupResult())
            self.assertNotIn("cleanup", app.sync_status())

    async def test_cleanup_warnings_are_shown_and_quitting_stops_the_pass(self):
        app = board.Board()
        with mock.patch.object(app, "refresh_screens"):
            app.on_cleanup_result(board_sync.CleanupResult(warnings=["F: careful"]))
            self.assertIn("cleanup warning: F: careful", app.sync_status().splitlines())
        app.in_agterm = False
        app.on_unmount()
        self.assertTrue(app.cleaner.stop.is_set())

    async def test_board_runs_the_pass_on_a_timer(self):
        called = asyncio.Event()
        loop = asyncio.get_running_loop()

        def try_pass(features, **kwargs):
            loop.call_soon_threadsafe(called.set)

        with mock.patch.object(board.Board, "CLEANUP_EVERY", 0.05), \
                mock.patch.object(board_model, "load_workspaces", return_value=[]):
            app = board.Board()
            with mock.patch.object(app.cleaner, "try_pass", side_effect=try_pass):
                async with app.run_test():
                    await asyncio.wait_for(called.wait(), 5)


YAML = "repo: /src/repo\n"
TARGETS_ON = YAML + "cleanup:\n  delete_worktree: true\n  delete_local_branch: true\n  delete_remote_branch: true\n"
DRY = ("cleanup", "--dry-run", "--json")
STATUS = ("cleanup", "--status")
STATUS_WORDS = r"\b(unknown|off|pending|done|blocked)\b"


def spec(tasks):
    return {"alpha": {"feat": {"tasks": tasks}}}


def one_merged():
    return spec({"7": {"stage": "merged", "title": "first"}})


def recorded_done():
    """one_merged() with a `done` status already recorded."""
    record = {"status": "done", "reason": "", "items": {}}
    return {"alpha": {"feat": {"tasks": {"7": {"stage": "merged", "title": "first", "cleanup": record}},
                               "cleanup": record}}}


def write_status(fdir, status):
    path = pathlib.Path(fdir) / "state.json"
    st = read_state(pathlib.Path(fdir))
    record = {"status": status, "reason": "", "items": {}}
    st["cleanup"] = st["tasks"]["7"]["cleanup"] = record
    write_state(pathlib.Path(fdir), st)


def status_writer(*answers, gate=None):
    """Fake `agterm.run_flowy_state`: call N takes answers[N] (the last repeats): (recorded status or None,
    finished process). .calls records each call."""
    seen = mock.Mock(calls=[])

    def run_state(fdir, *args, **kwargs):
        seen.calls.append(args)
        status, done = answers[min(len(seen.calls), len(answers)) - 1]
        if gate:
            gate.wait(10)
        if status:
            write_status(fdir, status)
        return done

    seen.patch = mock.patch.object(agterm, "run_flowy_state", side_effect=run_state)
    return seen


def on_screen(app, selector):
    """What the widget really draws, without blanks: clipped text is missing."""
    w = app.screen.query_one(selector)
    strips = w.render_lines(Region(0, 0, w.size.width, w.size.height))
    return "".join("".join(seg.text for seg in strip).strip() for strip in strips).replace(" ", "")


def item(kind, target, task="7", action="delete", reason="", ignored=()):
    return {"task": task, "kind": kind, "target": target, "sha": "a" * 40, "action": action, "reason": reason,
            "ignored": list(ignored)}


def finished(stdout="", code=0, stderr=""):
    return subprocess.CompletedProcess([], code, stdout, stderr)


def dry(items, digest="abc", code=0, stderr=""):
    body = {"hash": digest, "settings": {}, "warnings": [], "items": items}
    return finished(json.dumps(body) + "\n", code, stderr)


@contextlib.contextmanager
def flowy_state(dries=(), runs=()):
    """Fake `agterm.run_flowy_state`: `dries` answer the dry-runs and `runs` the other calls, in order, the last
    one repeating. .calls, .kwargs and .threads record each call."""
    queues = {True: list(dries), False: list(runs) or [finished("ok\n")]}
    seen = mock.Mock(calls=[], kwargs=[], threads=[])

    def run_state(fdir, *args, **kwargs):
        seen.calls.append(args)
        seen.kwargs.append(kwargs)
        seen.threads.append(threading.current_thread())
        queue = queues["--dry-run" in args]
        return queue.pop(0) if len(queue) > 1 else queue[0]

    with mock.patch.object(agterm, "run_flowy_state", side_effect=run_state):
        yield seen


def shown_lines(app):
    """Every line the screen on top holds in statics and tables, one per table row."""
    lines = []
    for w in app.screen.query(Static):
        if isinstance(w.content, Table):
            lines += [" ".join(str(getattr(c, "plain", c)) for c in row)
                      for row in zip(*(col.cells for col in w.content.columns))]
        else:
            lines += w.render().plain.splitlines()
    for t in app.screen.query(DataTable):
        lines += [" ".join(str(getattr(c, "plain", c)) for c in t.get_row_at(i)) for i in range(t.row_count)]
    return lines


def shown(app):
    return "\n".join(shown_lines(app))


def static(app, selector):
    return app.screen.query_one(selector, Static).render().plain


def confirm_enabled(app):
    return not app.screen.query_one("#confirm", Button).disabled


def row(app, key):
    return " ".join(cell(app, key, i).plain for i in range(len(app.screen.query_one(DataTable).columns)))


async def fresh(pilot, root, state):
    """Rewrite the workspaces under root, go back to the workspaces screen and reload it with no notification left over."""
    pilot.app.clear_notifications()
    write_workspaces(root, state, replace=True)
    while len(pilot.app.screen_stack) > 2:  # the base screen is Textual's default; the board's first is the workspaces
        await pilot.app.pop_screen()
    await pilot.press("g")
    await settle(pilot)


async def key(pilot, name):
    await pilot.press(name)
    await settle(pilot)


@unittest.skipIf(board is None, "textual is not installed")
class FeaturePageTest(BoardCase):
    def assert_note(self, app, pattern, severity=None):
        found = [n for n in app._notifications if re.search(pattern, n.message)]
        self.assertTrue(found, f"{pattern!r} not in {notes(app)}")
        self.assertFalse(found[0].markup, "notifications with dynamic text must not parse markup")
        if severity:
            self.assertEqual(severity, found[0].severity)

    def worktree_dir(self, size=2 * 1024 * 1024):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = pathlib.Path(tmp.name) / "wt"
        (path / "sub").mkdir(parents=True)
        (path / "sub" / "blob").write_bytes(b"x" * size)
        return str(path)

    async def test_group_settings(self):
        with workspaces({}) as root:
            async with board.Board().run_test(size=(200, 50)) as pilot:
                await settle(pilot)
                with self.case("test_feature_page_shows_settings"):
                    cases = (("one target", "cleanup:\n  delete_worktree: true\n", ("true", "false", "false", "false")),
                             ("no section", "", ("false",) * 4),
                             ("not a boolean", "cleanup:\n  auto: \"yes\"\n  delete_remote_branch: true\n",
                              ("false", "false", "true", "false")))
                    for name, section, values in cases:
                        with self.subTest(name):
                            await fresh(pilot, root, one_merged())
                            write(root, "alpha/flowy.yaml", YAML + section)
                            await open_feature(pilot)
                            app = pilot.app
                            line = static(app, "#cleanup-settings")
                            for flag, value in zip(("delete_worktree", "delete_local_branch", "delete_remote_branch",
                                                    "auto"), values):
                                self.assertRegex(line, rf"\b{flag}: {value}\b")
                            self.assertIn("change in flowy.yaml", line)
                            self.assertTrue(app.screen.query_one("#cleanup-settings").display)
                            for chip in ("c cleanup", "L log"):
                                self.assertEqual(1, len(statics_saying(app, chip)), chip)
                                self.assertIn(chip, static(app, "#hint"))

                with self.case("test_settings_warnings_are_shown"):
                    await fresh(pilot, root, one_merged())
                    with flowy_state([dry([])]) as flowy:
                        write(root, "alpha/flowy.yaml", YAML + "cleanup:\n  delete_worktree: \"yes\"\n")
                        await open_feature(pilot)
                        self.assertIn("delete_worktree: not a boolean", static(pilot.app, "#cleanup-settings"))
                        await key(pilot, "c")
                        self.assert_note(pilot.app, "not a boolean", "warning")
                        self.assertFalse([n for n in notes(pilot.app) if "is off" in n])
                        self.assertEqual([], flowy.calls)

                with self.case("test_warned_settings_are_read_again"):
                    warned = flowy_cleanup.Settings(warnings=["cleanup: cannot read"])
                    await fresh(pilot, root, one_merged())
                    write(root, "alpha/flowy.yaml", TARGETS_ON)
                    with mock.patch.object(flowy_cleanup, "load_settings", return_value=warned) as load:
                        await open_feature(pilot)
                        before = load.call_count
                        pilot.app.screen.refresh_data()
                        self.assertGreater(load.call_count, before)

    async def test_feature_page_reports_a_failed_status_refresh(self):
        # its own app: the busy failure leaves a retry timer and a StatusRefresh that must not outlive it
        self.real_cleanup_status()
        with workspaces({}) as root:
            async with board.Board().run_test(size=(200, 50)) as pilot:
                await settle(pilot)
                busy = f"flowy-state: feature is busy {EVIL}"
                await fresh(pilot, root, recorded_done())
                with flowy_state(runs=[finished(code=2, stderr=busy + "\n")]) as flowy:
                    write(root, "alpha/flowy.yaml", TARGETS_ON)
                    await open_feature(pilot)
                    await settle(pilot)
                    self.assertEqual([STATUS], flowy.calls)
                    self.assert_note(pilot.app, re.escape(busy), "warning")
                    self.assertEqual("unknown", static(pilot.app, "#card-cleanup").strip())

    async def test_group_status(self):
        self.real_cleanup_status()
        with workspaces({}) as root:
            async with board.Board().run_test(size=(200, 50)) as pilot:
                await settle(pilot)
                with self.case("test_reopened_page_joins_the_running_status_refresh"):
                    release = threading.Event()
                    state = status_writer(("done", finished()), gate=release)
                    await fresh(pilot, root, one_merged())
                    with state.patch:
                        write(root, "alpha/flowy.yaml", TARGETS_ON)
                        try:
                            await open_feature(pilot)
                            self.assertTrue(await until(pilot, lambda: state.calls))
                            await pilot.press("escape")
                            await highlight(pilot, "f:feat")
                            await pilot.press("enter")
                            await pilot.pause()
                            self.assertEqual("unknown", static(pilot.app, "#card-cleanup").strip())
                        finally:
                            release.set()
                        self.assertTrue(await until(pilot, lambda: "done" in static(pilot.app, "#card-cleanup")),
                                        static(pilot.app, "#card-cleanup"))
                        self.assertEqual([STATUS], state.calls)

                with self.case("test_busy_status_refresh_is_retried"):
                    busy = finished(code=2, stderr="flowy-state: feature is busy: another cleanup is running\n")
                    state = status_writer((None, busy), (None, busy), ("done", finished()))
                    await fresh(pilot, root, one_merged())
                    with state.patch, mock.patch.object(FeatureScreen, "BUSY_RETRY", 0.05):
                        write(root, "alpha/flowy.yaml", TARGETS_ON)
                        await open_feature(pilot)
                        self.assertTrue(await until(pilot, lambda: "done" in static(pilot.app, "#card-cleanup")),
                                        static(pilot.app, "#card-cleanup"))
                        self.assertEqual([STATUS] * 3, state.calls)
                        self.assertEqual(1, len([n for n in notes(pilot.app) if "busy" in n]))

                with self.case("test_status_not_written_stays_unknown"):
                    done = finished(code=1, stderr="flowy-state: the cleanup status was not written: state.json is locked\n")
                    await fresh(pilot, root, recorded_done())
                    with flowy_state(runs=[done]):
                        write(root, "alpha/flowy.yaml", TARGETS_ON)
                        await open_feature(pilot)
                        await settle(pilot)
                        self.assertEqual("unknown", static(pilot.app, "#card-cleanup").strip())

                with self.case("test_edited_settings_are_reread_and_the_status_refreshed"):
                    state = status_writer(("done", finished()), ("pending", finished()))
                    await fresh(pilot, root, one_merged())
                    with state.patch:
                        write(root, "alpha/flowy.yaml", TARGETS_ON)
                        await open_feature(pilot)
                        await settle(pilot)
                        write(root, "alpha/flowy.yaml", YAML + "cleanup:\n  auto: true\n")
                        pilot.app.action_refresh()
                        self.assertTrue(await until(pilot, lambda: "pending" in static(pilot.app, "#card-cleanup")),
                                        static(pilot.app, "#card-cleanup"))
                        self.assertRegex(static(pilot.app, "#cleanup-settings"), r"\bauto: true\b")
                        self.assertEqual([STATUS] * 2, state.calls)

                    # only the global file changes: the workspace yaml carries no `cleanup` text
                    state = status_writer(("done", finished()), ("pending", finished()))
                    await fresh(pilot, root, one_merged())
                    with state.patch:
                        write(root, "alpha/flowy.yaml", YAML)
                        await open_feature(pilot)
                        await settle(pilot)
                        self.assertNotRegex(static(pilot.app, "#cleanup-settings"), r"\bauto: true\b")
                        global_file = self.write_global("cleanup:\n  auto: true\n")
                        pilot.app.action_refresh()
                        self.assertTrue(await until(pilot, lambda: re.search(r"\bauto: true\b", static(pilot.app, "#cleanup-settings"))),
                                        static(pilot.app, "#cleanup-settings"))
                        self.assertTrue(await until(pilot, lambda: "pending" in static(pilot.app, "#card-cleanup")),
                                        static(pilot.app, "#card-cleanup"))
                        global_file.unlink()  # undo: the next case reads no global settings

                with self.case("test_legacy_feature_runs_no_status_refresh"):
                    await fresh(pilot, root, one_merged())
                    with flowy_state() as flowy:
                        await open_feature(pilot)
                        await settle(pilot)
                        flowy.calls.clear()
                        pilot.app.screen.st["legacy"] = True
                        pilot.app.screen.refresh_cleanup_status()
                        await settle(pilot)
                        self.assertEqual([], flowy.calls)

    async def test_feature_page_shows_status(self):
        self.real_cleanup_status()
        tasks = {"1": {"stage": "merged"}, "2": {"stage": "released"}, "3": {"stage": "pr-review"},
                 "4": {"stage": "merged"}}
        release, calls, threads = threading.Event(), [], []
        statuses = {"1": ("done", ""), "2": ("blocked", EVIL), "4": ("pending", "")}

        def run_state(fdir, *args, **kwargs):
            calls.append(args)
            threads.append(threading.current_thread())
            release.wait(10)
            path = pathlib.Path(fdir) / "state.json"
            st = read_state(pathlib.Path(fdir))
            for n, (status, reason) in statuses.items():
                st["tasks"][n]["cleanup"] = {"status": status, "reason": reason, "items": {}}
            st["cleanup"] = {"status": "blocked", "reason": f"task 2: {EVIL}", "items": {}}
            write_state(pathlib.Path(fdir), st)
            return finished()

        for task in tasks.values():
            task["cleanup"] = {"status": "off", "reason": "", "items": {}}
        recorded = {"alpha": {"feat": {"tasks": tasks, "cleanup": {"status": "off", "reason": "", "items": {}}}}}
        with workspaces(recorded) as root, mock.patch.object(agterm, "run_flowy_state", side_effect=run_state):
            write(root, "alpha/flowy.yaml", TARGETS_ON)
            async with board.Board().run_test(size=(220, 50)) as pilot:
                try:
                    await open_feature(pilot)
                    app = pilot.app
                    self.assertTrue(await until(pilot, lambda: calls), "no status refresh on open")
                    self.assertEqual("unknown", static(app, "#card-cleanup").strip())
                    for n in ("1", "2", "4"):
                        self.assertRegex(row(app, f"t:{n}"), r"\bunknown\b")
                    self.assertNotRegex(row(app, "t:3"), STATUS_WORDS)
                finally:
                    release.set()
                self.assertTrue(await until(pilot, lambda: "blocked" in static(app, "#card-cleanup")),
                                static(app, "#card-cleanup"))
                await settle(pilot)
                self.assertIn(f"task 2: {EVIL}", static(app, "#card-cleanup"))
                for n, (status, _) in statuses.items():
                    self.assertRegex(row(app, f"t:{n}"), rf"\b{status}\b")
                self.assertNotRegex(row(app, "t:3"), STATUS_WORDS)
                self.assertIn("t:3", keys(app))
                self.assertEqual([STATUS], calls)
                self.assertIsNot(threading.main_thread(), threads[0])

    async def test_group_dialog(self):
        with workspaces({}) as root:
            async with board.Board().run_test(size=(200, 60)) as pilot:
                await settle(pilot)
                with self.case("test_cleanup_confirms_listed_items_and_ignored_files"):
                    worktree = self.worktree_dir()
                    items = [item("worktree", worktree, ignored=["secret.env", EVIL]),
                             item("local_branch", "feature/feat/local"), item("remote_branch", "feature/feat/remote"),
                             item("local_branch", "feature/feat/kept", task="8", action="blocked", reason=f"open PR {EVIL}")]
                    dries = [dry(items, "h1"), dry(items, "h1"), dry(items, "h2")]
                    runs = [finished(code=3, stderr="changed since dry-run\n"), finished("ok\n")]
                    await fresh(pilot, root, one_merged())
                    with flowy_state(dries, runs) as flowy:
                        write(root, "alpha/flowy.yaml", TARGETS_ON)
                        await open_feature(pilot)
                        app = pilot.app
                        await key(pilot, "c")
                        self.assertEqual("CleanupDialog", screen_name(app))
                        lines = shown_lines(app)
                        for kind, target in (("worktree", worktree), ("local[_ ]branch", "feature/feat/local"),
                                             ("remote[_ ]branch", "feature/feat/remote")):
                            found = [x for x in lines if target in x and re.search(kind, x)]
                            self.assertTrue(found, f"{kind} {target} not in {lines}")
                            self.assertRegex(found[0], r"(^|\s|task )7(\s|$)")
                            if kind == "worktree":
                                self.assertRegex(found[0], r"\b2(\.0)? ?Mi?B\b")
                        for text in ("secret.env", EVIL, f"open PR {EVIL}", "feature/feat/kept"):
                            self.assertIn(text, shown(app))
                        self.assertTrue(confirm_enabled(app))
                        self.assertEqual([DRY], flowy.calls)

                        await key(pilot, "escape")  # cancel deletes nothing
                        self.assertEqual("FeatureScreen", screen_name(app))
                        self.assertEqual([DRY], flowy.calls)

                        await key(pilot, "c")
                        await key(pilot, "ctrl+s")  # exit 3: the plan changed, so it is read again
                        self.assertEqual("CleanupDialog", screen_name(app))
                        self.assertEqual([DRY, DRY, ("cleanup", "--expect", "h1"), DRY], flowy.calls)
                        self.assert_note(app, "changed", "warning")
                        self.assertTrue(confirm_enabled(app))

                        await key(pilot, "ctrl+s")
                        self.assertEqual(("cleanup", "--expect", "h2"), flowy.calls[-1])
                        self.assertEqual(5, len(flowy.calls))
                        self.assertEqual("FeatureScreen", screen_name(app))
                        self.assert_note(app, "(?i)clean")
                        for kwargs, thread in zip(flowy.kwargs, flowy.threads):
                            self.assertEqual(600, kwargs.get("timeout"))
                            self.assertIsNot(threading.main_thread(), thread)

                with self.case("test_cleanup_failures_are_shown"):
                    items = [item("local_branch", "feature/feat/local")]
                    refused = f"flowy-state: cleanup --expect is refused {EVIL}"
                    broken = f"flowy-state: the service repo is missing: {EVIL}"
                    cases = (("dry-run fails", [finished(code=2, stderr=broken + "\n")], (), broken, False, 1),
                             ("run fails", [dry(items)], [finished(code=2, stderr=refused + "\n")], refused, True, 2))
                    for name, dries, runs, text, hashed, calls in cases:
                        with self.subTest(name):
                            await fresh(pilot, root, one_merged())
                            with flowy_state(dries, runs) as flowy:
                                write(root, "alpha/flowy.yaml", TARGETS_ON)
                                await open_feature(pilot)
                                await key(pilot, "c")
                                await key(pilot, "ctrl+s")
                                self.assertEqual("CleanupDialog", screen_name(pilot.app))
                                self.assertIn(text, shown(pilot.app))
                                self.assertEqual(calls, len(flowy.calls))
                                if not hashed:
                                    self.assertFalse(confirm_enabled(pilot.app))

                with self.case("test_cleanup_dry_run_with_a_failed_call_is_still_confirmable"):
                    items = [item("local_branch", "feature/feat/local"),
                             item("remote_branch", "feature/feat/local", action="blocked", reason="HTTP 500")]
                    await fresh(pilot, root, one_merged())
                    with flowy_state([dry(items, code=1, stderr="flowy-state: HTTP 500\n")]) as flowy:
                        write(root, "alpha/flowy.yaml", TARGETS_ON)
                        await open_feature(pilot)
                        await key(pilot, "c")
                        self.assertIn("HTTP 500", shown(pilot.app))
                        self.assertTrue(confirm_enabled(pilot.app))
                        await key(pilot, "ctrl+s")
                        self.assertEqual(("cleanup", "--expect", "abc"), flowy.calls[-1])

                with self.case("test_run_results_are_shown"):
                    items = [item("local_branch", "feature/feat/local"),
                             item("remote_branch", "feature/feat/kept", action="blocked", reason="open PR")]
                    blocked = f"skipped task 7 remote_branch feature/feat/kept {'a' * 12}: open PR"
                    lines = [f"failed task 7 local_branch feature/feat/local {'a' * 12}: {EVIL}",
                             "skipped task 7 worktree /x: the worktree changed since the plan",
                             "deleted task 7 worktree /y: the record could not be cleared"]
                    clean = "deleted task 7 local_branch feature/feat/ok"
                    out = "\n".join([*lines, blocked, clean]) + "\n"
                    runs = [finished(out, code=1, stderr="flowy-state: boom\n")]
                    await fresh(pilot, root, one_merged())
                    with flowy_state([dry(items)], runs):
                        write(root, "alpha/flowy.yaml", TARGETS_ON)
                        await open_feature(pilot)
                        await key(pilot, "c")
                        await key(pilot, "ctrl+s")
                        error = static(pilot.app, "#error")
                        for text in (*lines, "flowy-state: boom"):
                            self.assertIn(text, error)
                        self.assertNotIn(blocked, error)
                        self.assertNotIn(clean, error)

                    for name, out, severity in (("skipped", f"{lines[1]}\n{blocked}\n", "warning"),
                                                ("only blocked", blocked + "\n", "information")):
                        with self.subTest(name):
                            await fresh(pilot, root, one_merged())
                            with flowy_state([dry(items)], [finished(out)]):
                                write(root, "alpha/flowy.yaml", TARGETS_ON)
                                await open_feature(pilot)
                                await key(pilot, "c")
                                await key(pilot, "ctrl+s")
                                self.assertEqual("FeatureScreen", screen_name(pilot.app))
                                self.assert_note(pilot.app, "cleaned up", severity)
                                said = "\n".join(notes(pilot.app))
                                self.assertEqual(name == "skipped", lines[1] in said, said)
                                self.assertNotIn(blocked, said)

                with self.case("test_status_after_a_cleanup"):
                    unwritten = "flowy-state: the cleanup status was not written: state.json is locked\n"
                    for name, done, refreshes in (("clean", finished(), 0), ("not written", finished(stderr=unwritten), 1),
                                                  ("failed", finished(code=1, stderr="boom\n"), 1)):
                        state = status_writer(("done", done))
                        with self.subTest(name):
                            await fresh(pilot, root, one_merged())
                            with state.patch, mock.patch.object(FeatureScreen, "refresh_cleanup_status") as refresh:
                                write(root, "alpha/flowy.yaml", TARGETS_ON)
                                plan = dry([item("local_branch", "feature/feat/local")])
                                await open_feature(pilot)
                                refresh.reset_mock()
                                with flowy_state([plan]):
                                    await key(pilot, "c")
                                await key(pilot, "ctrl+s")
                                if name == "failed":
                                    await key(pilot, "escape")
                                self.assertEqual("FeatureScreen", screen_name(pilot.app))
                                self.assertEqual(refreshes, refresh.call_count)
                                self.assertEqual("unknown" if refreshes else "done",
                                                 static(pilot.app, "#card-cleanup").strip())

    async def test_unknown_size_and_nothing_to_clean(self):
        items = [item("worktree", "/nonexistent/flowy-wt")]
        with workspaces(one_merged()) as root, flowy_state([dry(items)]) as flowy:
            write(root, "alpha/flowy.yaml", TARGETS_ON)
            async with board.Board().run_test(size=(200, 60)) as pilot:
                await open_feature(pilot)
                await key(pilot, "c")
                found = [x for x in shown_lines(pilot.app) if "/nonexistent/flowy-wt" in x]
                self.assertTrue(found, shown(pilot.app))
                self.assertRegex(found[0], r"\bunknown\b")
                self.assertTrue(confirm_enabled(pilot.app))
                await key(pilot, "ctrl+s")
                self.assertEqual(("cleanup", "--expect", "abc"), flowy.calls[-1])

        cases = (("all targets off", YAML, one_merged(), r"(?i)\boff\b|no .*target|enabled"),
                 ("auto alone is no target", YAML + "cleanup:\n  auto: true\n", one_merged(),
                  r"(?i)\boff\b|no .*target|enabled"),
                 ("no merged task", TARGETS_ON, spec({"7": {"stage": "pr-review"}}), r"(?i)merged"))
        with workspaces({}) as root:
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await settle(pilot)
                for name, yaml, tasks, why in cases:
                    with self.subTest(name), flowy_state([dry([])]) as flowy:
                        await fresh(pilot, root, tasks)
                        write(root, "alpha/flowy.yaml", yaml)
                        await open_feature(pilot)
                        await key(pilot, "c")
                        self.assertEqual("FeatureScreen", screen_name(pilot.app))
                        self.assert_note(pilot.app, why)
                        self.assertEqual([], flowy.calls)

    async def test_group_page(self):
        with workspaces({}) as root:
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await settle(pilot)
                with self.case("test_feature_page_opens_log"):
                    for present in (True, False):
                        with self.subTest(present=present), \
                                mock.patch.object(agterm, "overlay", return_value=True) as overlay:
                            await fresh(pilot, root, one_merged())
                            log = root / "alpha/features/feat/cleanup.log"
                            if present:
                                log.write_text("{}\n")
                            await open_feature(pilot)
                            await key(pilot, "L")
                            if present:
                                overlay.assert_called_once()
                                self.assertEqual(log, overlay.call_args.args[0])
                            else:
                                overlay.assert_not_called()
                                self.assert_note(pilot.app, r"cleanup\.log not written yet", "warning")

                with self.case("test_nothing_left_to_clean"):
                    items = [item("local_branch", "feature/feat/local", action="gone")]
                    await fresh(pilot, root, one_merged())
                    with flowy_state([dry(items)]) as flowy:
                        write(root, "alpha/flowy.yaml", TARGETS_ON)
                        await open_feature(pilot)
                        await key(pilot, "c")
                        self.assertEqual("FeatureScreen", screen_name(pilot.app))
                        self.assert_note(pilot.app, "nothing left to clean")
                        self.assertEqual([DRY], flowy.calls)

    async def test_narrow_dialog_shows_targets_reasons_and_ignored_files(self):
        items = [item("worktree", "/srv/worktrees/feat-7-long-name", ignored=["secret.env"]),
                 item("local_branch", "feature/feat/kept", action="blocked", reason="open PR 12")]
        for width in (45, 50):
            with self.subTest(width), workspaces({}) as root, flowy_state([dry(items)]):
                async with board.Board().run_test(size=(width, 60)) as pilot:
                    await settle(pilot)
                    await fresh(pilot, root, one_merged())
                    write(root, "alpha/flowy.yaml", TARGETS_ON)
                    await open_feature(pilot)
                    await key(pilot, "c")
                    drawn = on_screen(pilot.app, "#items")
                    for text in ("/srv/worktrees/feat-7-long-name", "secret.env", "feature/feat/kept", "openPR12"):
                        self.assertIn(text, drawn)

    async def test_compact_settings_line_shows_every_flag(self):
        for size in ((80, 24), (45, 24), (45, 50)):
            with self.subTest(size=size), workspaces(one_merged()) as root:
                write(root, "alpha/flowy.yaml", TARGETS_ON)
                async with board.Board().run_test(size=size) as pilot:
                    await open_feature(pilot)
                    drawn = on_screen(pilot.app, "#cleanup-settings")
                    for text in ("worktree:on", "local:on", "remote:on", "auto:off", "flowy.yaml"):
                        self.assertIn(text, drawn)


if __name__ == "__main__":
    unittest.main()
