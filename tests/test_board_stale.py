"""tui/board.py: stale? marking, failure stage labels and board.stale_after (display only)."""
import copy
import importlib.util
import pathlib
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from tests.helpers import ROOT

try:
    import textual  # noqa: F401
    spec = importlib.util.spec_from_file_location("flowy_board", ROOT / "tui" / "board.py")
    board = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(board)
except ImportError:
    board = None

NOW = datetime(2026, 1, 1, 12, 0, 0)  # naive local, like flowy-state timestamps
OLD = "2026-01-01T11:00:00"  # 60m old
HALF = timedelta(minutes=30)


def task(stage="implementation", session="SID-1", updated=OLD):
    t = {"stage": stage, "session": session}
    if updated is not None:
        t["updated"] = updated
    return t


def live(status="active", foreground=("claude",), sid="OTHER"):
    return {sid: {"id": sid, "status": status, "window": None, "foreground": list(foreground)}}


@unittest.skipIf(board is None, "textual is not installed (run through the board virtualenv)")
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
        self.assertIn("stale?", self.cell(task(session="SID-1"), live("commandWait", (), "SID-1")))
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
        self.assertIn("stale?", self.cell(task(), live("commandWait", (), "SID-1"), False))

    def test_timezone_offsets(self):
        aware_old = "2026-01-01T09:00:00+00:00"
        with mock.patch.object(board, "datetime", wraps=datetime):
            now = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
            self.assertTrue(board.task_is_stale(task(updated=aware_old), live(), True, HALF, now=now))
            self.assertFalse(board.task_is_stale(task(updated="2026-01-01T11:50:00+00:00"), live(), True, HALF, now=now))

    def test_reads_workspace_threshold(self):
        with tempfile.TemporaryDirectory() as tmp:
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
        self.assertEqual(board.parse_duration("45m"), timedelta(minutes=45))
        self.assertIsNone(board.parse_duration("abc"))
        self.assertIsNone(board.parse_duration(None))

    def test_renders_failure_stage_labels(self):
        for stage, label in (("failed", "Failed"), ("blocked", "Blocked"), ("stalled", "Stalled")):
            c = self.cell(task(stage), live())
            self.assertIn(label, c)
            self.assertNotIn("stale?", c)
            self.assertIn(stage, board.TASK_STAGES)


if __name__ == "__main__":
    unittest.main()
