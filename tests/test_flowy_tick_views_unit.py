"""`flowy-tick` view restarts and page snapshots, with agtermctl, the view process and the layout scripted.

The real CLI tick, its agterm calls and the real flowy-task-view snapshot stay in test_flowy_tick_sessions."""
import importlib.machinery
import importlib.util
import json
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import BIN

sys.path.insert(0, str(BIN))
import flowy_actions  # noqa: E402

PARENT = "S-parent"
PANE = "P-" + PARENT


def load_tick():
    loader = importlib.machinery.SourceFileLoader("flowy_tick_views_unit_script", str(BIN / "flowy-tick"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


TICK = load_tick()


class ViewCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="flowy-tick-views-")
        self.addCleanup(tmp.cleanup)
        self.feature = Path(tmp.name)
        self.task = self.feature / "tasks" / "3"
        (self.task / ".run").mkdir(parents=True)
        self.layout = "tui"
        self.task_entry = {"stage": "implementation", "flow": {"step": "blocked"}}
        self.sessions = []  # what `tree` lists
        self.calls = []  # agtermctl argv

    def record(self, **fields):
        record = {"id": PARENT, "pane": PANE, "closed": False, **fields}
        (self.task / ".run" / "task-session.json").write_text(json.dumps(record))

    def parent_record(self):
        return json.loads((self.task / ".run" / "task-session.json").read_text())

    def entry(self, **fields):
        self.sessions = [{"id": PARENT, **{k: v for k, v in fields.items() if v is not None}}]

    def kill_view(self):
        """The view process of the parent died: listed, waiting for its command, no foreground."""
        self.entry(commandWait=True)

    def view_argv(self):
        return [str(BIN / "flowy-task-view"), str(self.feature), "3"]

    def agtermctl(self, argv, window):
        self.calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    def restart_pass(self):
        with mock.patch.object(TICK, "read_state", autospec=True, return_value={"tasks": {"3": self.task_entry}}), \
                mock.patch.object(TICK.flowy_schedule_inputs, "companion_layout", autospec=True,
                                  return_value=self.layout), \
                mock.patch.object(TICK, "tree_sessions", autospec=True, side_effect=lambda w: self.sessions), \
                mock.patch.object(flowy_actions, "tree_sessions", autospec=True,
                                  side_effect=lambda w: self.sessions), \
                mock.patch.object(flowy_actions, "agtermctl", autospec=True, side_effect=self.agtermctl):
            TICK.restart_views(self.feature)

    def restarts(self):
        return [c for c in self.calls if c[:2] == ["session", "restart"]]

    def tick_log(self):
        path = self.task / ".run" / "tick.log"
        return path.read_text() if path.exists() else ""

    def restarts_file(self):
        path = self.task / ".run" / "view-restarts"
        return path.read_text().strip() if path.exists() else None


class ViewRestartTest(ViewCase):
    def test_dead_view_restarted_max_3(self):
        self.record()
        for k in (1, 2, 3):
            self.kill_view()
            self.restart_pass()
            self.assertEqual(len(self.restarts()), k, self.tick_log())
            argv = self.restarts()[-1]
            self.assertEqual(argv[:6], ["session", "restart", "--target", PARENT, "--pane-id", PANE])
            self.assertEqual(argv[6], "--command")
            command = shlex.split(argv[7])
            self.assertEqual(os.path.basename(command[0]), "flowy-task-view")
            self.assertEqual(command[1:], [str(self.feature), "3"])
            self.assertEqual(self.restarts_file(), str(k))
            self.assertNotIn("exhausted", self.tick_log())
        for _ in (4, 5):
            self.kill_view()
            self.restart_pass()
            self.assertEqual(len(self.restarts()), 3, self.tick_log())
            self.assertEqual(self.tick_log().count("view restarts exhausted"), 1, self.tick_log())
        self.assertEqual(self.parent_record()["id"], PARENT)
        self.assertEqual(self.calls, self.restarts())  # no new parent session is made

    def test_exhausted_counter_does_not_call_when_unwritable(self):
        self.record()
        (self.task / ".run" / "view-restarts").mkdir()
        self.kill_view()
        for _ in range(3):
            self.restart_pass()
        self.assertEqual(self.restarts(), [], self.tick_log())

    def test_new_parent_resets_restart_counter(self):
        counter = self.task / ".run" / "view-restarts"
        counter.write_text("4")
        sid = "S-new"
        with mock.patch.object(flowy_actions, "session_new", autospec=True, return_value=sid), \
                mock.patch.object(flowy_actions, "pane_id", autospec=True, return_value="P-" + sid):
            self.assertEqual(flowy_actions.task_session(self.task, "", lambda m: None, "tui"), sid)
        self.assertFalse(counter.exists())

    def test_standard_parent_closed_by_hand_is_recorded(self):
        self.layout = "standard"
        self.record()
        self.restart_pass()  # the tree does not list the parent
        self.assertIs(self.parent_record()["closed"], True, self.tick_log())
        self.assertEqual(self.restarts(), [], self.tick_log())

    def test_restart_reuses_parent(self):
        self.record()
        with self.subTest("a live view is left alone"):
            self.entry(foreground=self.view_argv(), commandWait=True)
            self.restart_pass()
            self.assertEqual(self.restarts(), [], self.tick_log())
        with self.subTest("layout standard makes no tree-based restart"):
            self.kill_view()
            self.layout = "standard"
            self.restart_pass()
            self.assertEqual(self.restarts(), [], self.tick_log())
        with self.subTest("a parent that is not listed is not restarted nor made by the pass"):
            self.layout = "tui"
            self.sessions = []
            self.restart_pass()
            self.assertEqual(self.calls, [], self.tick_log())
        self.assertEqual(self.parent_record()["id"], PARENT)


    def test_parent_stays_after_pr_review(self):
        """The pass never closes the parent, whatever the flow and the task are doing (AC-37)."""
        self.record()
        for case, entry in {"flow done, PR review": {"stage": "pr-review", "pr": 7, "flow": {"step": "done"}},
                            "merged": {"stage": "merged", "pr": 7, "flow": {"step": "done"}},
                            "blocked": {"stage": "implementation", "flow": {"step": "blocked"}},
                            "failed": {"stage": "implementation", "flow": {"step": "failed"}},
                            "closed": {"stage": "closed", "flow": {"step": "done"}}}.items():
            with self.subTest(case):
                self.task_entry = entry
                self.entry(foreground=self.view_argv(), commandWait=True)
                self.restart_pass()
                self.restart_pass()
                self.assertEqual([c for c in self.calls if c[:2] == ["session", "close"]], [], self.tick_log())
                self.assertFalse(self.parent_record()["closed"])
                self.assertEqual(self.sessions[0]["id"], PARENT)

    def test_swapped_panes_follow_recorded_pane(self):
        """The page lives in the right pane after a swap: the recorded pane id finds it."""
        self.record()
        self.entry(foreground=["zsh"], commandWait=True, splitForeground=self.view_argv(),
                   surfaces=[{"kind": "left", "paneID": "P-other"}, {"kind": "right", "paneID": PANE}])
        self.restart_pass()
        self.assertEqual(self.restarts(), [], self.tick_log())
        self.entry(foreground=["zsh"], commandWait=True,  # now that page died
                   surfaces=[{"kind": "left", "paneID": "P-other"}, {"kind": "right", "paneID": PANE}])
        self.restart_pass()
        self.assertEqual(len(self.restarts()), 1, self.tick_log())

    def test_one_tree_read_per_window(self):
        self.record()
        self.entry(foreground=self.view_argv(), commandWait=True)
        reads = []
        with mock.patch.object(TICK, "read_state", autospec=True,
                               return_value={"tasks": {"3": self.task_entry, "4": self.task_entry}}), \
                mock.patch.object(TICK.flowy_schedule_inputs, "companion_layout", autospec=True, return_value="tui"), \
                mock.patch.object(TICK, "tree_sessions", autospec=True,
                                  side_effect=lambda w: reads.append(w) or self.sessions):
            other = self.feature / "tasks" / "4" / ".run"
            other.mkdir(parents=True)
            (other / "task-session.json").write_text(json.dumps({"id": PARENT, "pane": PANE, "closed": False}))
            TICK.restart_views(self.feature)
        self.assertEqual(reads, [""])


class PageSnapshotTest(ViewCase):
    PAGE = "stage: pr-review\npr: #7\n"

    def snapshot_pass(self):
        run = mock.Mock(return_value=subprocess.CompletedProcess([], 0, self.PAGE, ""))
        with mock.patch.object(TICK, "read_state", autospec=True, return_value={"tasks": {"3": self.task_entry}}), \
                mock.patch.object(TICK.subprocess, "run", run):
            TICK.snapshot_pages(self.feature)
        return run.call_args_list

    def test_snapshot_on_pr_review(self):
        page = self.task / ".run" / "page.txt"
        with self.subTest("no PR yet: no snapshot"):
            self.assertEqual(self.snapshot_pass(), [])
            self.assertFalse(page.exists(), self.tick_log())
        with self.subTest("the flow passed ship with a PR"):
            self.task_entry = {"stage": "pr-review", "pr": 7, "flow": {"step": "done"}}
            (call,) = self.snapshot_pass()
            self.assertEqual(call.args[0][1:], [str(BIN / "flowy-task-view"), str(self.feature), "3", "--once",
                                                "--snapshot", "--no-raw"])
            self.assertEqual(page.read_text(), self.PAGE)
        with self.subTest("written once"):
            page.write_text("KEPT\n")
            self.assertEqual(self.snapshot_pass(), [])
            self.assertEqual(page.read_text(), "KEPT\n", self.tick_log())


if __name__ == "__main__":
    unittest.main()
