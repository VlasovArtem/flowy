"""tui/board_model.py and tui/agterm.py: stale? marking, failure stage labels and board.stale_after (display only)."""
import copy
import importlib.util
import json
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from tests.helpers import ROOT
from tests.state_helper import write_state

sys.path.insert(0, str(ROOT / "tui"))


def load(name):
    spec = importlib.util.spec_from_file_location(f"flowy_{name}", ROOT / "tui" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


board = load("board_model")
agterm = load("agterm")

NOW = datetime(2026, 1, 1, 12, 0, 0)  # naive local, like flowy-state timestamps
OLD = "2026-01-01T11:00:00"  # 60m old
HALF = timedelta(minutes=30)


def task(stage="implementation", session="SID-1", updated=OLD):
    t = {"stage": stage, "session": session}
    if updated is not None:
        t["updated"] = updated
    return t


def live(status="active", foreground=("claude",), sid="OTHER", command_wait=False):
    return {sid: {"id": sid, "status": status, "window": None, "foreground": list(foreground),
                  "commandWait": command_wait}}


class BoardStaleTest(unittest.TestCase):
    def cell(self, t, lv, complete=True, threshold=HALF):
        return board.stage_cell(t, lv, complete, threshold, now=NOW)

    def test_marks_old_tasks_with_dead_sessions(self):
        for stage, label in (("implementation", "Implementation"), ("ai-review", "AI review")):
            t = task(stage)
            before = copy.deepcopy(t)
            c = self.cell(t, live())
            self.assertIn("stale?", c)
            self.assertIn(label, c)
            self.assertEqual(t, before)
        # a commandWait session with no foreground command has exited
        self.assertIn("stale?", self.cell(task(session="SID-1"), live("active", (), "SID-1", True)))
        # case-insensitive lookup with a dead registered session id in lower case
        self.assertIn("stale?", self.cell(task(session="sid-1"), live()))

    def test_suppresses_stale_when_evidence_is_insufficient(self):
        cases = {
            "live session": (task(), live("active", ("claude",), "SID-1"), True),
            "no session id": (task(session=None), live(), True),
            "incomplete snapshot": (task(), live(), False),
            "offline snapshot": (task(), {}, False),
            "other stage": (task("pr-review"), live(), True),
            "missing timestamp": (task(updated=None), live(), True),
            "malformed timestamp": (task(updated="yesterday"), live(), True),
            "exactly at threshold": (task(updated="2026-01-01T11:30:00"), live(), True),
            "younger than threshold": (task(updated="2026-01-01T11:45:00"), live(), True),
        }
        for name, (t, lv, complete) in cases.items():
            with self.subTest(name):
                self.assertNotIn("stale?", self.cell(t, lv, complete))
        # incomplete snapshot still trusts a commandWait session it did inspect
        self.assertIn("stale?", self.cell(task(), live("active", (), "SID-1", True), False))
        # commandWait with a foreground command is still running
        self.assertNotIn("stale?", self.cell(task(), live("active", ("claude",), "SID-1", True)))
        # case-insensitive lookup finds the live session, so no marker
        self.assertNotIn("stale?", self.cell(task(session="sid-1"), live("active", ("claude",), "SID-1")))

    def test_timezone_offsets(self):
        aware_now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
        stale = lambda updated, now: board.task_is_stale(task(updated=updated), live(), True, HALF, now=now)
        self.assertTrue(stale("2026-01-01T09:00:00+00:00", aware_now))
        self.assertFalse(stale("2026-01-01T11:50:00+00:00", aware_now))
        # naive now + aware updated
        naive_now = datetime(2026, 1, 1, 12, 0)
        local_old = naive_now.astimezone() - timedelta(hours=3)
        local_new = naive_now.astimezone() - timedelta(minutes=10)
        self.assertTrue(stale(local_old.isoformat(), naive_now))
        self.assertFalse(stale(local_new.isoformat(), naive_now))
        # aware now + naive updated (naive is local time)
        local_now = naive_now.astimezone()
        self.assertTrue(stale("2026-01-01T09:00:00", local_now))
        self.assertFalse(stale("2026-01-01T11:50:00", local_now))
        # now=None uses datetime.now()
        with mock.patch.object(board, "datetime", wraps=datetime) as dt:
            dt.now.return_value = naive_now
            self.assertTrue(stale(OLD, None))
            self.assertFalse(stale("2026-01-01T11:50:00", None))

    @unittest.skipUnless(shutil.which("yq"), "yq is required")
    def test_reads_workspace_threshold(self):
        with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(pathlib.Path(tmp) / "none")}):
            def ws(name, body):
                d = pathlib.Path(tmp) / name
                d.mkdir()
                if body is not None:
                    (d / "flowy.yaml").write_text(body)
                return d
            self.assertEqual(board.stale_after(ws("a", "board:\n  stale_after: 10m\n")), timedelta(minutes=10))
            self.assertEqual(board.stale_after(ws("b", "board:\n  stale_after: 2h\n")), timedelta(hours=2))
            for i, body in enumerate([None, "repo: x\n", "board:\n  stale_after: soon\n", "board:\n  stale_after: 0m\n",
                                      "board:\n  stale_after: -5m\n", "board:\n  stale_after: [1\n"]):
                with self.subTest(body=body):
                    self.assertEqual(board.stale_after(ws(f"c{i}", body)), timedelta(minutes=30))
            # the global file sets the threshold of a workspace that does not; the workspace wins per key
            xdg = pathlib.Path(tmp) / "xdg"
            (xdg / "flowy").mkdir(parents=True)
            (xdg / "flowy" / "config.yaml").write_text("board:\n  stale_after: 2h\n")
            with mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(xdg)}):
                self.assertEqual(board.stale_after(ws("g1", None)), timedelta(hours=2))
                self.assertEqual(board.stale_after(ws("g2", "repo: x\n")), timedelta(hours=2))
                self.assertEqual(board.stale_after(ws("g3", "board:\n  stale_after: 45m\n")), timedelta(minutes=45))
                (xdg / "flowy" / "config.yaml").write_text("board: [\n")  # unreadable: the default, the pass reports it
                self.assertEqual(board.stale_after(ws("g4", "repo: x\n")), timedelta(minutes=30))
        self.assertEqual(board.parse_duration("45m"), timedelta(minutes=45))
        self.assertIsNone(board.parse_duration("abc"))
        self.assertIsNone(board.parse_duration(None))
        self.assertIsNone(board.parse_duration("1000000000d"))
        self.assertIsNone(board.parse_duration("9" * 20 + "m"))

    @unittest.skipUnless(shutil.which("yq"), "yq is required")
    def test_load_features_uses_owning_workspace_threshold(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = pathlib.Path(tmp)
            for name, body in (("w1", "board:\n  stale_after: 10m\n"), ("w2", "board:\n  stale_after: 2h\n"),
                               ("w3", "repo: x\n")):
                f = root / name / "features" / "feat"
                f.mkdir(parents=True)
                (root / name / "flowy.yaml").write_text(body)
                write_state(f, {"feature": "feat", "stage": "in-progress", "tasks": {}})
            with mock.patch.object(board, "WORKSPACES", root):
                got = {st["_dir"].parent.parent.name: st["_stale_after"] for st in board.load_features()}
        self.assertEqual(got, {"w1": timedelta(minutes=10), "w2": timedelta(hours=2), "w3": timedelta(minutes=30)})

    def test_live_snapshot_completeness(self):
        def tree(*sessions):
            return {"result": {"tree": {"workspaces": [{"sessions": list(sessions)}]}}}
        wl = {"result": {"windows": [{"id": "w1", "open": True}, {"id": "w2", "open": True},
                                     {"id": "w3", "open": False}]}}
        sess_a = {"id": "aaa", "status": "active", "foreground": ["claude", "--resume", "abc-123"]}
        sess_b = {"id": "bbb", "status": None, "commandWait": True, "foreground": []}

        def fake(trees, window_list):
            def call(*args):
                if args[:2] == ("window", "list"):
                    return window_list
                return trees.get(args[args.index("--window") + 1] if "--window" in args else None)
            return call

        with mock.patch.object(agterm, "agterm", fake({}, None)):
            self.assertFalse(agterm.live_snapshot()[1])
        with mock.patch.object(agterm, "agterm", fake({"w1": tree(sess_a), "w2": None}, wl)):
            found, complete = agterm.live_snapshot()
            self.assertFalse(complete)
            self.assertIn("AAA", found)
        with mock.patch.object(agterm, "agterm", fake({"w1": tree(sess_a), "w2": tree(sess_b)}, wl)):
            found, complete = agterm.live_snapshot()
        self.assertTrue(complete)
        self.assertEqual(set(found), {"AAA", "ABC-123", "BBB"})
        self.assertIs(found["ABC-123"], found["AAA"])
        self.assertEqual(found["AAA"]["foreground"], ["claude", "--resume", "abc-123"])
        self.assertTrue(found["BBB"]["commandWait"])
        self.assertEqual(found["BBB"]["window"], "w2")

    def test_renders_failure_stage_labels(self):
        for stage, label in (("failed", "Failed"), ("blocked", "Blocked"), ("stalled", "Stalled"),
                             ("merged", "Merged"), ("closed", "Closed")):
            c = self.cell(task(stage), live())
            self.assertIn(label, c)
            self.assertNotIn("stale?", c)
            self.assertIn(stage, board.TASK_STAGES)


if __name__ == "__main__":
    unittest.main()
