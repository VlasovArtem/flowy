"""The board's automatic cleanup: which features a pass visits, its interval, its env and its header line."""
import asyncio
import fcntl
import json
import os
import pathlib
import subprocess
import sys
import unittest
from unittest import mock

from tests.board_case import BoardCase, board
from tests.cleanup_case import AGENT_VARS, ALL_ON, CleanupCase, flowy_cleanup
from tests.helpers import ROOT

sys.path.insert(0, str(ROOT / "tui"))
import agterm  # noqa: E402
import board_model  # noqa: E402
import board_sync  # noqa: E402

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
        (broken / "state.json").write_text(json.dumps(dict(st, repo=str(self.tmp / "missing"))))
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
            (fdir / "state.json").write_text(json.dumps(dict(st, cleanup=feature, **extra)))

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


if __name__ == "__main__":
    unittest.main()
