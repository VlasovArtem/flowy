"""Which agterm session an action's close may close, and what it records, with `agtermctl` scripted.

The launcher, `recover` and the agtermctl process stay in test_flowy_action_session_close."""
import fcntl
import json
import os
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import BIN

sys.path.insert(0, str(BIN))
import flowy_actions  # noqa: E402

from tests.test_flowy_action_session import load_launcher  # noqa: E402


class CloseCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="flowy-close-unit-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name).resolve()
        self.tree = []  # what `tree` lists
        self.window_error = ""
        self.close_fails = False  # every `session close` fails, the session stays listed
        self.close_failures = 0  # the next n `session close` calls fail
        self.calls, self.logged = [], []
        for patcher in (mock.patch.object(flowy_actions, "agtermctl", autospec=True, side_effect=self.agtermctl),
                        mock.patch.dict(flowy_actions.TREES, clear=True)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def agtermctl(self, args, window, timeout=5):
        self.calls.append(args)
        if self.window_error:
            return subprocess.CompletedProcess(args, 1, "", self.window_error)
        if args[0] == "tree":
            body = {"result": {"tree": {"workspaces": [{"sessions": self.tree}]}}}
            return subprocess.CompletedProcess(args, 0, json.dumps(body), "")
        sid = args[args.index("--target") + 1]
        if self.close_failures:
            self.close_failures -= 1
            return subprocess.CompletedProcess(args, 1, "", "close failed")
        if self.close_fails:
            return subprocess.CompletedProcess(args, 1, "", "close failed")
        if not any(s["id"] == sid for s in self.tree):
            return subprocess.CompletedProcess(args, 1, "", "no such session")
        self.tree = [s for s in self.tree if s["id"] != sid]
        return subprocess.CompletedProcess(args, 0, "", "")

    def closes(self):
        return [c[c.index("--target") + 1] for c in self.calls if c[:2] == ["session", "close"]]

    def folder(self, n="1", aid="a1", session=None):
        folder = self.tmp / "tasks" / n / ".run" / "actions" / aid
        folder.mkdir(parents=True)
        (folder / "claim.json").write_text("{}")
        if session is not None:
            (folder / "session.json").write_text(json.dumps(session))
        return folder

    def saved(self, folder):
        return json.loads((folder / "session.json").read_text())

    def close(self, folder):
        flowy_actions.close_session(folder, flowy_actions.read_session(folder), self.logged.append)


class CloseSessionTest(CloseCase):
    def test_close_state_kept(self):
        folder = self.folder(session={"name": "n", "id": "S-9", "closed": True})
        self.close(folder)
        self.assertEqual(self.calls, [])
        self.assertIs(self.saved(folder)["closed"], True)
        with self.subTest("a session that is already gone is closed"):
            folder = self.folder("2", session={"name": "n", "id": "S-8", "closed": False})
            self.close(folder)
            self.assertIs(self.saved(folder)["closed"], True)
            self.assertEqual(self.logged, [])

    def test_close_retry_logged(self):
        for fails in (1, 2):
            with self.subTest(fails=fails):
                self.calls, self.logged, self.close_failures = [], [], fails
                self.tree = [{"id": "S-2", "name": "n"}]
                mock.patch.dict(flowy_actions.TREES, clear=True).start()
                folder = self.folder(str(fails), session={"name": "n", "id": "S-2", "closed": False})
                self.close(folder)
                self.assertEqual(self.closes(), ["S-2", "S-2"])
                self.assertIs(self.saved(folder)["closed"], fails == 1)
                if fails == 1:
                    self.assertEqual(self.tree, [])
                    self.assertEqual(self.logged, [])
                else:
                    self.assertEqual([s["id"] for s in self.tree], ["S-2"])
                    self.assertTrue(any("S-2" in line and "close failed" in line for line in self.logged), self.logged)

    def test_ambiguous_session_is_closed_by_name(self):
        folder = self.folder(session={"name": "n", "id": None, "closed": False})
        self.tree = [{"id": "S-2", "name": "n"}, {"id": "S-3", "name": "other"}]
        self.close(folder)
        self.assertEqual(self.closes(), ["S-2"])
        self.assertEqual([s["id"] for s in self.tree], ["S-3"])
        self.assertIs(self.saved(folder)["closed"], True)

    def test_window_gone_or_not_open(self):
        n = 0
        for error, closed in (("no such window: WIN-1", True), ("window not open: WIN-1", False)):
            for sid in ("S-7", None):
                n += 1
                with self.subTest(error, sid=sid):
                    folder = self.folder(str(n), session={"name": "n", "id": sid, "closed": False,
                                                          "window": "WIN-1"})
                    self.window_error, self.logged = error, []
                    flowy_actions.TREES.clear()
                    self.close(folder)
                    self.assertIs(self.saved(folder)["closed"], closed)
                    self.assertEqual(any("not closed" in line for line in self.logged), not closed, self.logged)

    def test_later_sibling_survives_recover(self):
        cases = {"its id is recorded": ("S-SIB", False), "still pending, launcher alive": (None, True)}
        for n, (case, (sid, live)) in enumerate(cases.items(), 1):
            with self.subTest(case):
                self.calls, self.logged = [], []
                folder = self.folder(str(n), session={"name": "n", "id": None, "closed": False})
                sibling = self.folder(str(n), "sibling", {"name": "n", "id": sid, "closed": not live})
                if live:  # hold its claim, as a launcher does
                    fd = os.open(sibling / "claim.json", os.O_RDONLY)
                    self.addCleanup(os.close, fd)
                    fcntl.flock(fd, fcntl.LOCK_EX)
                self.tree = [{"id": "S-SIB", "name": "n"}]
                self.close(folder)
                self.assertEqual(self.closes(), [])
                self.assertEqual([s["id"] for s in self.tree], ["S-SIB"])
                if live:
                    self.assertTrue(any("S-SIB" in line for line in self.logged), self.logged)
                    self.assertIs(self.saved(folder)["closed"], False)

    def test_recover_with_only_the_pending_marker_keeps_the_earlier_session(self):
        folder = self.folder(session={"name": "n2", "id": None, "closed": False, "others": ["S-OLD"]})
        self.tree = [{"id": "S-OLD", "name": "n2"}, {"id": "S-9", "name": "n2"}]
        self.close(folder)
        self.assertEqual(self.closes(), ["S-9"])
        self.assertEqual([s["id"] for s in self.tree], ["S-OLD"])
        self.assertIs(self.saved(folder)["closed"], True)


class LeftoverCloseTest(CloseCase):
    """Sessions that cannot be closed (was test_flowy_tick_sessions_close, through real ticks and an agtermctl stub)."""

    def tree_reads(self):
        return [c for c in self.calls if c[0] == "tree"]

    def leftovers(self, count):
        self.close_fails = True
        folders = []
        for k in range(count):
            sid = f"S-{k}"
            self.tree.append({"id": sid, "name": f"n{k}"})
            folders.append(self.folder("1", f"a{k}", {"name": f"n{k}", "id": sid, "closed": False}))
        for folder in folders:
            self.close(folder)
        return folders

    def test_failed_close_reads_the_tree_once(self):
        (folder,) = self.leftovers(1)
        self.assertEqual(self.closes(), ["S-0", "S-0"])  # retried once
        self.assertEqual(len(self.tree_reads()), 1, self.calls)  # the check after the failure
        self.assertIs(self.saved(folder)["closed"], False)
        self.assertEqual(sum("session not closed" in line for line in self.logged), 1, self.logged)

    def test_leftovers_share_one_tree(self):
        folders = self.leftovers(2)
        self.assertEqual(self.closes(), ["S-0", "S-0", "S-1", "S-1"])
        self.assertEqual(len(self.tree_reads()), 1, self.calls)  # one read for both closes
        self.assertEqual([self.saved(f)["closed"] for f in folders], [False, False])

    def test_a_later_pass_closes_them(self):
        folders = self.leftovers(2)
        self.close_fails = False
        mock.patch.dict(flowy_actions.TREES, clear=True).start()
        for folder in folders:
            self.close(folder)
        self.assertEqual(self.tree, [])
        self.assertEqual([self.saved(f)["closed"] for f in folders], [True, True])


class LaunchFilesTest(CloseCase):
    def test_agtermctl_timeouts(self):
        mock.patch.stopall()  # the real agtermctl wrapper, over a scripted subprocess
        done = subprocess.CompletedProcess([], 0, json.dumps({"result": {"id": "S-1", "tree": {"workspaces": []}}}), "")
        with mock.patch.object(flowy_actions.subprocess, "run", return_value=done) as run:
            flowy_actions.sessions("")
            self.assertEqual(run.call_args.kwargs["timeout"], 5)
            flowy_actions.close_one("S-1", "")
            self.assertEqual(run.call_args.kwargs["timeout"], 5)
            flowy_actions.session_new("n", "/", "true", "")
            self.assertEqual(run.call_args.kwargs["timeout"], 20)

    def test_new_launch_replaces_the_fifo(self):
        launcher = load_launcher()
        launcher.new_launch(self.tmp)
        fd = os.open(self.tmp / "go", os.O_RDONLY | os.O_NONBLOCK)  # the wrapper of an abandoned launch
        self.addCleanup(os.close, fd)
        launcher.new_launch(self.tmp)
        self.assertTrue(stat.S_ISFIFO(os.lstat(self.tmp / "go").st_mode))
        self.assertNotEqual(os.fstat(fd).st_ino, os.lstat(self.tmp / "go").st_ino)


if __name__ == "__main__":
    unittest.main()
