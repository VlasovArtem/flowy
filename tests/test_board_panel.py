"""`flowy panel`: the waiting and running lists built from the board model."""
import sys
import unittest
from datetime import datetime, timedelta

from tests.helpers import ROOT

sys.path.insert(0, str(ROOT / "tui"))
import board_panel  # noqa: E402

NOW = datetime(2026, 12, 29, 12, 0)


def ago(**delta):
    return (NOW - timedelta(**delta)).isoformat()


def feature(name="f", stage="in-progress", tasks=None, needs=(), updated=None, **more):
    return {"_ws": "ws", "feature": name, "stage": stage, "tasks": tasks or {}, "needs": list(needs),
            "updated": updated or ago(minutes=5), **more}


def alive(*sids):
    return {s: {"id": s, "window": "W", "foreground": ["claude"], "commandWait": True} for s in sids}


def panel(*features, live=None):
    return board_panel.panel(list(features), live or {}, True, NOW.timestamp())


class WaitingTest(unittest.TestCase):
    def test_oldest_first_with_text_and_kind(self):
        out = panel(
            feature("a", needs=[{"id": "q", "text": "Which\n one?", "task": "1", "since": ago(hours=1)}],
                    tasks={"1": {"stage": "implementation"}}),
            feature("b", tasks={"2": {"stage": "blocked", "note": "paused", "updated": ago(hours=3)}}))["waiting"]
        self.assertEqual([(w["feature"], w["task"], w["kind"], w["text"]) for w in out],
                         [("b", "2", "blocked", "paused"), ("a", "1", "question", "Which one?")])
        self.assertEqual(out[0]["since"], int((NOW - timedelta(hours=3)).timestamp()))

    def test_answered_and_closed_are_left_out(self):
        need = {"id": "q", "text": "?", "since": ago(hours=1)}
        out = panel(feature("a", needs=[{**need, "answer": "yes", "reply": "board", "poll": True}]),
                    feature("b", stage="closed", needs=[need]))
        self.assertEqual(out["waiting"], [])

    def test_session_is_the_asker_else_the_live_orchestrator(self):
        need = {"id": "q", "text": "?", "to": "ASK:pane", "since": ago(hours=1)}
        st = feature(needs=[need], orchestrator={"session": "ORCH"})
        for live, want in ((alive("ASK", "ORCH"), {"id": "ASK", "window": "W"}),
                           (alive("ORCH"), {"id": "ORCH", "window": "W"}), ({}, None)):
            self.assertEqual(panel(st, live=live)["waiting"][0]["session"], want)


class RunningTest(unittest.TestCase):
    def test_progress_and_current_task(self):
        out = panel(feature(tasks={
            "1": {"stage": "merged"}, "2": {"stage": "closed"}, "3": {"stage": "todo"},
            "10": {"stage": "testing"}, "4": {"stage": "ai-review", "title": "T", "run": {"started": ago(minutes=12)}}}))
        (r,) = out["running"]
        self.assertEqual((r["merged"], r["total"], r["stage"]), (1, 4, "In progress"))
        self.assertEqual([(t["task"], t["stage"]) for t in r["tasks"]], [("4", "AI review"), ("10", "Testing")])
        self.assertEqual(r["tasks"][0]["started"], int((NOW - timedelta(minutes=12)).timestamp()))

    def test_quiet_features_are_counted_unless_a_session_lives(self):
        old = feature(updated=ago(days=3), orchestrator={"session": "ORCH"})
        out = panel(old)
        self.assertEqual((out["running"], out["idle"]), ([], 1))
        out = panel(old, live=alive("ORCH"))
        self.assertEqual((len(out["running"]), out["idle"]), (1, 0))

    def test_a_blocked_feature_runs_only_while_another_task_works(self):
        blocked = {"1": {"stage": "failed", "updated": ago(hours=1)}}
        out = panel(feature("a", tasks=blocked), feature("b", tasks={**blocked, "2": {"stage": "implementation"}}))
        self.assertEqual([r["feature"] for r in out["running"]], ["b"])
        self.assertEqual((len(out["waiting"]), out["idle"]), (2, 0))

    def test_open_and_ready_features_are_not_running(self):
        out = panel(feature(stage="todo"), feature(stage="release-ready"), feature(stage="?"))
        self.assertEqual((out["running"], out["idle"]), ([], 0))


if __name__ == "__main__":
    unittest.main()
