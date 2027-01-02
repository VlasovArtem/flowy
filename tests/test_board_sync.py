"""tui/board_sync.py: the board's auto-sync tick (stdlib only, no Textual)."""
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import threading
import types
import unittest
from unittest import mock

from tests.helpers import ROOT

sys.path.insert(0, str(ROOT / "tui"))

import agterm  # noqa: E402
import board_sync  # noqa: E402

GH_LIST = ["--state", "all", "--json", "number,state,mergedAt,isDraft", "--limit", "500"]
PRS = '[{"number": 1, "state": "OPEN", "mergedAt": null}]'


def feature(name, repo="o/r", stage="in-progress", **extra):
    return {"feature": name, "stage": stage, "github_repo": repo, "tasks": {}, "needs": [],
            "_dir": pathlib.Path("/nonexistent/features") / name, **extra}


def gh_repo(argv):
    return argv[argv.index("-R") + 1] if "-R" in argv else None


def is_gh(argv):
    return argv[0] == "gh"


def state_feature(argv):
    return pathlib.Path(argv[1]).name


class FakeRun:
    """Stands in for subprocess.run, for both the gh calls and flowy-state."""

    def __init__(self, gh=None, state=None):
        self.calls = []  # (argv, kwargs)
        self.gh = gh or (lambda argv, kwargs: (0, PRS, ""))
        self.state = state or (lambda argv, kwargs: (0, "ok\n", ""))

    def __call__(self, argv, **kwargs):
        argv = [str(a) for a in argv]
        self.calls.append((argv, kwargs))
        code, out, err = (self.gh if is_gh(argv) else self.state)(argv, kwargs)
        return subprocess.CompletedProcess(argv, code, out, err)

    @property
    def gh_calls(self):
        return [c for c in self.calls if is_gh(c[0])]

    @property
    def state_calls(self):
        return [c for c in self.calls if not is_gh(c[0])]


class SyncTest(unittest.TestCase):
    def patched(self, fake):
        """flowy-state goes through agterm.run_flowy_state, which calls subprocess.run itself."""
        return mock.patch.object(subprocess, "run", fake)

    def tick(self, features, fake):
        with self.patched(fake):
            return board_sync.run_tick(features, run=fake)

    def test_sync_tick_one_gh_per_repo(self):
        features = [feature("a"), feature("b"), feature("c"), feature("d", repo="o/s"),
                    feature("old", stage="released"), feature("shut", repo="o/t", stage="closed")]

        def state(argv, kwargs):
            return 0, "task 1: merged\nok\n" if state_feature(argv) == "a" else "ok\n", ""

        fake = FakeRun(state=state)
        result = self.tick(features, fake)

        self.assertEqual(sorted(argv for argv, _ in fake.gh_calls),
                         [["gh", "pr", "list", "-R", repo, *GH_LIST] for repo in ("o/r", "o/s")])
        for _, kwargs in fake.gh_calls:
            self.assertEqual(kwargs.get("timeout"), 60)
            self.assertTrue(kwargs.get("capture_output"))
            self.assertIsNone(kwargs.get("cwd"))
        self.assertEqual(sorted(state_feature(argv) for argv, _ in fake.state_calls), ["a", "b", "c", "d"])
        for argv, kwargs in fake.state_calls:
            self.assertEqual(pathlib.Path(argv[0]).name, "flowy-state")
            self.assertEqual(argv[2:4], ["sync", "--pr-states"])
            self.assertEqual(len(argv), 5, argv)
            self.assertEqual(kwargs.get("timeout"), 60)
        self.assertEqual(result.failures, [])
        self.assertEqual(result.warnings, [])
        self.assertEqual(len(result.changes), 1, result.changes)
        self.assertIn("task 1: merged", result.changes[0])

    def test_foreign_feature_gets_no_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            coord_dir = pathlib.Path(tmp) / "features" / "c"
            (coord_dir / "inbox").mkdir(parents=True)
            (coord_dir / "inbox" / "00000000000000000001-in.json").write_text("{}")
            tasks = {"1": {"stage": "todo", "runner": "tick"}}

            def state(argv, kwargs):
                if "claim-next" in argv:
                    return 0, '{"picks": [{"task": 1}], "requests": [], "needs": []}', ""
                return 0, "ok\n", ""

            def features(foreign):
                return [feature("a", tasks=tasks, _foreign=foreign),
                        feature("c", repo="o/c", engine="coordinator", _foreign=foreign, _dir=coord_dir)]

            for foreign in (False, True):
                with self.subTest(foreign=foreign), mock.patch.dict(os.environ, {"FLOWY_WAKE": "on"}):
                    fake = FakeRun(state=state)
                    with mock.patch.object(agterm, "trigger_tick", autospec=True, return_value="") as tick, \
                            mock.patch.object(agterm, "start_coordinator", autospec=True, return_value="") as coord:
                        result = self.tick(features(foreign), fake)
                    synced = sorted(state_feature(argv) for argv, _ in fake.state_calls if "sync" in argv)
                    dry = [argv for argv, _ in fake.state_calls if "--dry-run" in argv]
                    self.assertEqual(result.failures, [])
                    if foreign:
                        self.assertEqual(synced, ["a"])  # a foreign tick feature still syncs
                        self.assertEqual(dry, [])
                        tick.assert_not_called()
                        coord.assert_not_called()
                    else:
                        self.assertEqual(synced, ["a"])  # c has no PR to poll: no sync input
                        self.assertEqual(dry, [])
                        tick.assert_not_called()
                        coord.assert_called_once()

    def test_a_tick_feature_gets_no_claim_pass(self):
        with tempfile.TemporaryDirectory() as tmp:
            coord_dir = pathlib.Path(tmp) / "features" / "c"
            (coord_dir / "inbox").mkdir(parents=True)
            (coord_dir / "inbox" / "00000000000000000001-in.json").write_text("{}")
            todo = {"stage": "todo"}

            def state(argv, kwargs):
                if "claim-next" in argv:
                    return 0, '{"picks": [{"task": 1}], "requests": [], "needs": []}', ""
                return 0, "ok\n", ""

            features = [feature("a", engine="tick", tasks={"1": todo}),
                        feature("b", tasks={"1": {**todo, "runner": "tick"}}),
                        feature("m", tasks={"1": {**todo, "runner": "model"}}),
                        feature("c", repo="o/c", engine="coordinator", _dir=coord_dir)]
            fake = FakeRun(state=state)
            with mock.patch.dict(os.environ, {"FLOWY_WAKE": "on"}), \
                    mock.patch.object(agterm, "start_coordinator", autospec=True, return_value="") as coord, \
                    mock.patch.object(agterm, "trigger_tick", autospec=True, return_value="") as tick, \
                    mock.patch.object(agterm.subprocess, "Popen", autospec=True) as popen:
                result = self.tick(features, fake)
            words = [argv for argv, _ in fake.calls]
            self.assertEqual([a for a in words if "claim-next" in a], [])
            self.assertEqual([a for a in words if "tick" in a[1:3]], [])
            popen.assert_not_called()
            tick.assert_not_called()
            self.assertEqual(result.failures, [])
            coord.assert_called_once()  # the coordinator feature of the same pass still wakes

    def test_sync_tick_collects_drafts(self):
        prs = ('[{"number": 1, "state": "OPEN", "mergedAt": null, "isDraft": true},'
               ' {"number": 2, "state": "OPEN", "mergedAt": null, "isDraft": false},'
               ' {"number": 3, "state": "MERGED", "mergedAt": "2026-01-01T00:00:00Z", "isDraft": false},'
               ' {"number": 4, "state": "CLOSED", "mergedAt": null, "isDraft": true}]')

        def gh(argv, kwargs):
            return (1, "", "boom\n") if gh_repo(argv) == "o/s" else (0, prs, "")

        fake = FakeRun(gh=gh)
        result = self.tick([feature("a"), feature("b", repo="o/s")], fake)
        self.assertEqual(result.drafts, {("o/r", 1)})
        self.assertEqual(result.listed, {"o/r"})  # a failed list is not "listed"
        self.assertEqual(len(fake.gh_calls), 2)
        for argv, _ in fake.gh_calls:
            self.assertIn("number,state,mergedAt,isDraft", argv)

    def test_sync_tick_uses_repo_dir_without_github_repo(self):
        with tempfile.TemporaryDirectory() as repo:
            fake = FakeRun()
            result = self.tick([feature("local", repo="") | {"repo": repo},
                                feature("lost", repo="") | {"repo": "/nonexistent/repo"}], fake)
        self.assertEqual([argv for argv, _ in fake.gh_calls], [["gh", "pr", "list", *GH_LIST]])
        self.assertEqual(str(fake.gh_calls[0][1].get("cwd")), repo)
        self.assertEqual([state_feature(argv) for argv, _ in fake.state_calls], ["local"])
        self.assertEqual(result.failures, ["lost: no repo"])

    def test_sync_tick_skips_released_closed(self):
        fake = FakeRun()
        result = self.tick([feature("old", stage="released"), feature("shut", stage="closed")], fake)
        self.assertEqual(fake.calls, [])
        self.assertEqual(result.failures, [])
        self.assertEqual(result.changes, [])

    def test_sync_tick_partial_failure(self):
        def gh(argv, kwargs):
            return (1, "", "HTTP 401: Bad credentials\n") if gh_repo(argv) == "o/r" else (0, PRS, "")

        def state(argv, kwargs):
            name = state_feature(argv)
            if name == "broken":
                return 1, "", "bad --pr-states file: boom\n"
            if name == "slow":
                raise subprocess.TimeoutExpired(argv, 60)
            return 0, "task 2: merged\nok\n", ""

        fake = FakeRun(gh=gh, state=state)
        result = self.tick([feature("a"), feature("broken", repo="o/s"), feature("slow", repo="o/s"),
                            feature("fine", repo="o/s")], fake)

        self.assertEqual(sorted(state_feature(argv) for argv, _ in fake.state_calls), ["broken", "fine", "slow"])
        failures = sorted(result.failures)
        self.assertEqual(len(failures), 3, failures)
        self.assertTrue(failures[0].startswith("broken: "), failures)
        self.assertIn("boom", failures[0])
        self.assertTrue(failures[1].startswith("o/r: "), failures)
        self.assertIn("Bad credentials", failures[1])
        self.assertEqual(failures[2], "slow: timeout")
        self.assertEqual(len(result.changes), 1, result.changes)
        self.assertIn("task 2: merged", result.changes[0])

    def test_feature_pr_failure_is_warning(self):
        def state(argv, kwargs):
            return 0, "ok\n", "noise\nFEATURE-PR-FAILED gh pr create: boom\n"

        result = self.tick([feature("a")], FakeRun(state=state))
        self.assertEqual(result.warnings, ["a: FEATURE-PR-FAILED gh pr create: boom"])
        self.assertEqual(result.failures, [])

    def test_sync_tick_truncation_warning(self):
        full = "[" + ",".join('{"number": %d, "state": "OPEN", "mergedAt": null}' % n for n in range(500)) + "]"
        fake = FakeRun(gh=lambda argv, kwargs: (0, full if gh_repo(argv) == "o/r" else PRS, ""))
        result = self.tick([feature("a"), feature("d", repo="o/s")], fake)
        self.assertEqual(result.warnings, ["PR list truncated at 500 (o/r)"])
        self.assertEqual(len(fake.state_calls), 2)

    def test_sync_tick_skips_when_busy(self):
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def gh(argv, kwargs):
            entered.set()
            release.wait(10)
            return 0, PRS, ""

        fake = FakeRun(gh=gh)
        ticker = board_sync.Ticker()
        results = []
        with self.patched(fake):
            first = threading.Thread(target=lambda: results.append(ticker.try_tick([feature("a")], run=fake)),
                                     daemon=True)
            first.start()
            self.assertTrue(entered.wait(5), "the first tick never reached gh")
            self.assertEqual(ticker.try_tick([feature("a")], run=fake), "skipped")
            self.assertEqual(len(fake.calls), 1)
            release.set()
            first.join(10)
        self.assertFalse(first.is_alive())
        self.assertEqual(results[0].failures, [])

    def test_sync_tick_timeout_clears_busy(self):
        def gh(argv, kwargs):
            raise subprocess.TimeoutExpired(argv, 60)

        ticker = board_sync.Ticker()
        slow = FakeRun(gh=gh)
        with self.patched(slow):
            result = ticker.try_tick([feature("a")], run=slow)
        self.assertEqual(result.failures, ["o/r: timeout"])
        self.assertEqual(slow.state_calls, [])

        fine = FakeRun()
        with self.patched(fine):
            result = ticker.try_tick([feature("a")], run=fine)
        self.assertNotEqual(result, "skipped")
        self.assertEqual(len(fine.gh_calls), 1)
        self.assertEqual(len(fine.state_calls), 1)

        def crash(argv, kwargs):
            raise RuntimeError("unexpected")

        broken = FakeRun(gh=crash)
        with self.patched(broken):
            try:
                ticker.try_tick([feature("a")], run=broken)
            except RuntimeError:
                pass
        with self.patched(fine):
            self.assertNotEqual(ticker.try_tick([feature("a")], run=fine), "skipped")

    def test_pr_states_file_private(self):
        made, seen = [], []
        real_mkdtemp = tempfile.mkdtemp

        def mkdtemp(*args, **kwargs):
            made.append(real_mkdtemp(*args, **kwargs))
            return made[-1]

        def state(argv, kwargs):
            path = pathlib.Path(argv[4])
            seen.append({"path": path, "mode": stat.S_IMODE(path.stat().st_mode),
                         "dir_mode": stat.S_IMODE(path.parent.stat().st_mode), "text": path.read_text()})
            return 0, "ok\n", ""

        old = os.umask(0)  # the modes must be explicit, not the umask's
        self.addCleanup(os.umask, old)
        with mock.patch.object(tempfile, "mkdtemp", mkdtemp):
            self.tick([feature("a"), feature("d", repo="o/s")], FakeRun(state=state))

        self.assertEqual(len(seen), 2)
        for entry in seen:
            self.assertEqual(entry["mode"], 0o600)
            self.assertEqual(entry["dir_mode"], 0o700)
            self.assertIn(str(entry["path"].parent), made)
            self.assertEqual(entry["text"], PRS)
        for d in made:
            self.assertFalse(os.path.exists(d), f"{d} left behind")

        made.clear()

        def crash(argv, kwargs):
            raise RuntimeError("unexpected")

        with mock.patch.object(tempfile, "mkdtemp", mkdtemp):
            try:
                self.tick([feature("a")], FakeRun(state=crash))
            except RuntimeError:
                pass
        self.assertTrue(made)
        for d in made:
            self.assertFalse(os.path.exists(d), f"{d} left behind after an error")

    def test_sync_tick_uses_workspace_token(self):
        """gh runs as each workspace's github.token_cmd account; one repo is never listed once for two accounts."""
        lookups, gh_envs = [], []

        def run(argv, **kwargs):
            if kwargs.get("shell"):  # the token_cmd itself: "print-token <ws>"
                return subprocess.CompletedProcess(argv, 0, f"tok-{argv.split()[-1]}\n", "")
            argv = [str(a) for a in argv]
            if argv[1:] == ["ws", "github.token_cmd"]:
                ws = kwargs["env"]["FLOWY_WS"]
                lookups.append(ws)
                return subprocess.CompletedProcess(argv, 0, f"print-token {ws}\n", "")
            if is_gh(argv):
                gh_envs.append((gh_repo(argv), (kwargs.get("env") or {}).get("GH_TOKEN")))
                return subprocess.CompletedProcess(argv, 0, PRS, "")
            return subprocess.CompletedProcess(argv, 0, "ok\n", "")

        features = [feature("a", _ws="one"), feature("b", _ws="one"), feature("c", _ws="two")]
        with mock.patch.object(subprocess, "run", run):
            result = board_sync.run_tick(features, run=run)
        self.assertEqual(result.failures, [])
        self.assertEqual(sorted(gh_envs), [("o/r", "tok-one"), ("o/r", "tok-two")])
        self.assertEqual(sorted(lookups), ["one", "two"], "one token lookup per workspace and tick")

    def test_sync_tick_token_error_is_a_failure(self):
        gh_calls, state_calls = [], []

        def run(argv, **kwargs):
            if kwargs.get("shell"):
                return subprocess.CompletedProcess(argv, 1, "", "not logged in\n")
            argv = [str(a) for a in argv]
            if argv[1:] == ["ws", "github.token_cmd"]:
                if kwargs["env"]["FLOWY_WS"] == "bad":
                    return subprocess.CompletedProcess(argv, 0, "print-token\n", "")
                return subprocess.CompletedProcess(argv, 1, "", "flowy: github.token_cmd not set in x\n")
            (gh_calls if is_gh(argv) else state_calls).append(argv)
            return subprocess.CompletedProcess(argv, 0, PRS if is_gh(argv) else "ok\n", "")

        features = [feature("a", _ws="bad"), feature("d", repo="o/s", _ws="good")]
        with mock.patch.object(subprocess, "run", run):
            result = board_sync.run_tick(features, run=run)
        self.assertEqual(len(result.failures), 1, result.failures)
        self.assertTrue(result.failures[0].startswith("o/r: github.token_cmd failed"), result.failures)
        self.assertEqual([gh_repo(argv) for argv in gh_calls], ["o/s"], "no fall back to the ambient account")
        self.assertEqual([state_feature(argv) for argv in state_calls], ["d"])

    def test_tick_error_becomes_a_failure(self):
        ticker = board_sync.Ticker()
        fake = FakeRun()
        with mock.patch.object(agterm, "private_tmpdir", side_effect=OSError("no space left")), self.patched(fake):
            result = ticker.try_tick([feature("a")], run=fake)
        self.assertEqual(result.failures, ["sync: no space left"])
        with self.patched(fake):
            self.assertEqual(ticker.try_tick([feature("a")], run=fake).failures, [])

    def test_old_code_is_reported(self):
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as other:
            root, source, outside = pathlib.Path(tmp), pathlib.Path(tmp) / "a.py", pathlib.Path(other) / "b.py"
            source.write_text("A = 1\n")
            outside.write_text("B = 1\n")
            mods = [types.SimpleNamespace(__file__=str(source)), types.SimpleNamespace(__file__=str(outside)),
                    types.SimpleNamespace(__file__=None), types.SimpleNamespace()]
            ticker = board_sync.Ticker(watch=board_sync.CodeWatch(root, modules=lambda: mods))
            fake = FakeRun()

            def tick():
                with self.patched(fake):
                    return ticker.try_tick([], run=fake)

            warning = "board code changed on disk: restart the board"
            self.assertEqual(board_sync.CODE_WARNING, warning)
            with self.subTest("unchanged"):
                result = tick()
                self.assertNotIn(warning, result.warnings)
                self.assertFalse(result.code_toast)
            late = root / "c.py"  # a module that appears after the first check is watched too
            late.write_text("C = 1\n")
            mods.append(types.SimpleNamespace(__file__=str(late)))
            with self.subTest("a module seen later: unchanged"):
                self.assertNotIn(warning, tick().warnings)
            late.write_text("C = 2\n")
            with self.subTest("a module seen later: edited"):
                result = tick()
                self.assertEqual(result.warnings.count(warning), 1)
                self.assertTrue(result.code_toast)
            late.write_text("C = 1\n")
            self.assertNotIn(warning, tick().warnings)
            outside.write_text("B = 2\n")  # not below the root: never read
            source.write_text("A = 2\n")
            with self.subTest("edited"):
                result = tick()
                self.assertEqual(result.warnings.count(warning), 1)
                self.assertTrue(result.code_toast)
            source.write_text("A = 3\n")
            with self.subTest("edited again: no second toast while it differs"):
                result = tick()
                self.assertEqual(result.warnings.count(warning), 1)
                self.assertFalse(result.code_toast)
            source.write_text("A = 1\n")
            with self.subTest("restored"):
                result = tick()
                self.assertNotIn(warning, result.warnings)
                self.assertFalse(result.code_toast)
            source.unlink()
            with self.subTest("deleted"):
                result = tick()
                self.assertEqual(result.warnings.count(warning), 1)
                self.assertTrue(result.code_toast)
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as other:
            outside = pathlib.Path(other) / "b.py"
            outside.write_text("B = 1\n")
            watch = board_sync.CodeWatch(pathlib.Path(tmp), modules=lambda: [types.SimpleNamespace(__file__=str(outside))])
            with self.subTest("a file outside the root is never watched"):
                self.assertFalse(watch.check())
                outside.write_text("B = 2\n")
                self.assertFalse(watch.check())
                outside.unlink()
                self.assertFalse(watch.check())

    def test_sync_tick_falls_back_to_workspace_repo(self):
        fake = FakeRun()
        result = self.tick([feature("a"), feature("old", repo="", _github_repo="o/r"),
                            feature("odd", repo="", _github_repo="bad repo")], fake)
        self.assertEqual([argv for argv, _ in fake.gh_calls], [["gh", "pr", "list", "-R", "o/r", *GH_LIST]])
        self.assertEqual(sorted(state_feature(argv) for argv, _ in fake.state_calls), ["a", "old"])
        self.assertEqual(result.failures, ["odd: no repo"])

    def test_sync_tick_leaves_out_legacy(self):
        fake = FakeRun()
        result = self.tick([feature("ancient", repo="", legacy=True)], fake)
        self.assertEqual(fake.calls, [])
        self.assertEqual(result.failures, [])

    def test_write_private_tightens_existing_modes(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = pathlib.Path(tmp) / "run"
            parent.mkdir(mode=0o755)
            path = parent / "answer.md"
            path.write_text("old")
            os.chmod(parent, 0o755)
            os.chmod(path, 0o644)
            agterm.write_private(str(path), "new")
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(parent.stat().st_mode), 0o700)
            self.assertEqual(path.read_text(), "new")

    def test_sync_now_feature(self):
        fake = FakeRun()
        st = feature("a")
        with self.patched(fake):
            board_sync.sync_now(st)
        self.assertEqual(len(fake.calls), 1, fake.calls)
        argv = fake.calls[0][0]
        self.assertEqual(pathlib.Path(argv[0]).name, "flowy-state")
        self.assertEqual(argv[1:], [str(st["_dir"]), "sync"])


if __name__ == "__main__":
    unittest.main()
