"""tui/answers.py: the status of a planning answer on the board and the message after it is recorded (AC-5)."""
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import ROOT
from tests.test_board_deliver import ago, snapshot

sys.path.insert(0, str(ROOT / "tui"))
import agterm  # noqa: E402,F401  (puts bin/ on sys.path)
import answers  # noqa: E402
import flowy_waiters  # noqa: E402

CONTINUE = "recorded, nobody is waiting: type `continue` in the session or run /flowy-feature feat"
RUN = "recorded, nobody is waiting: run /flowy-feature feat"
NOBODY = answers.NOBODY
NUDGING = "recorded, nobody is waiting: nudging the session"


def need(nid="approve-plan", **extra):
    return {"id": nid, "text": "approve?", "reply": "board", "poll": True, "kind": "plan-review", "to": "ASK-1:left",
            "answer": "ok", "answered": "2026-01-02T10:00:00", **extra}


class StatusTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fdir = pathlib.Path(tmp.name)

    def state(self):
        return {"feature": "feat", "orchestrator": {"session": "ORCH-1", "pane": None},
                "orchestrator_since": ago(3600), "_dir": self.fdir, "_ws": "alpha"}

    def status(self, n, *, waiters=(), picked=False, live=None, complete=True, has_agterm=True, record=None):
        if record is not None:
            record = {"answered": n.get("answered"), **record}
        with mock.patch.object(flowy_waiters, "waiters", return_value=list(waiters)), \
                mock.patch.object(flowy_waiters, "picked_up", return_value=picked), \
                mock.patch.object(answers, "nudge_record", return_value=record):
            return answers.status(self.state(), n, live=snapshot() if live is None else live, complete=complete,
                                  agterm=has_agterm, fdir=self.fdir)

    def test_status_table(self):
        covering = {"kind": "need", "need": "approve-plan", "session": "ASK-1"}
        other = {"kind": "any", "session": "OTHER-9"}
        with self.subTest("a covering waiter runs"):
            self.assertEqual(self.status(need(), waiters=[covering]), "recorded")
            self.assertEqual(self.status(need(), waiters=[{"kind": "any", "session": "ASK-1"}]), "recorded")
        with self.subTest("picked up"):
            self.assertEqual(self.status(need(), picked=True), "picked up")
        with self.subTest("no agterm"):
            self.assertEqual(self.status(need(), has_agterm=False), CONTINUE)
        with self.subTest("agterm, asker live"):
            self.assertEqual(self.status(need(), live=snapshot("ASK-1")), NUDGING)
        with self.subTest("agterm, orchestrator live"):
            self.assertEqual(self.status(need(), live=snapshot("ORCH-1")), NUDGING)
        with self.subTest("agterm, partial snapshot is unknown, not gone"):
            self.assertEqual(self.status(need(), live=snapshot(), complete=False), CONTINUE)
        with self.subTest("agterm, asker and orchestrator gone"):
            self.assertEqual(self.status(need()), RUN)
            self.assertEqual(self.status(need(to=None)), RUN)
        with self.subTest("agterm, a held nudge says why"):
            for why in ("session is busy", "session asks something", "unsent text or unknown prompt",
                        "agterm error"):
                self.assertEqual(self.status(need(), live=snapshot("ASK-1"), record={"count": 1, "held": why}),
                                 f"{NOBODY}nudge held ({why})", why)
        with self.subTest("agterm, a session that is not Claude or was nudged 3 times: the continue text follows"):
            for why, count in (("not a Claude session", 0), ("nudged 3 times", 3)):
                got = self.status(need(), live=snapshot("ASK-1"), record={"count": count, "held": why})
                self.assertTrue(got.startswith(NOBODY), got)
                self.assertIn(f"nudge held ({why})", got)
                self.assertTrue(got.endswith("type `continue` in the session or run /flowy-feature feat"), got)
            got = self.status(need(), live=snapshot("ASK-1"), record={"count": 3})
            self.assertTrue(got.endswith("type `continue` in the session or run /flowy-feature feat"), got)
            self.assertNotEqual(got, NUDGING)
        with self.subTest("a record of an older answer is ignored"):
            self.assertEqual(self.status(need(), live=snapshot("ASK-1"),
                                         record={"answered": "2025-01-01T00:00:00", "count": 3, "held": "agterm error"}),
                             NUDGING)
        with self.subTest("not a planning answer"):
            for n in (need("tq-1-1"), need("dep-2"), need("budget"), need(kind="visual-ok"),
                      need(poll=False), need(reply="agent")):
                self.assertIsNone(self.status(n), n["id"])
        with self.subTest("a waiter of another known session does not cover"):
            self.assertEqual(self.status(need(), waiters=[other], has_agterm=False), CONTINUE)

    def test_message_after_answer(self):
        nobody = CONTINUE
        with self.subTest("a waiter was there before the record"):
            self.assertEqual(answers.message("feat", "approve-plan", nobody, (False, ""), True),
                             "feat: approve-plan recorded")
        with self.subTest("a waiter now"):
            for status in ("recorded", "picked up"):
                self.assertEqual(answers.message("feat", "approve-plan", status, (False, ""), False),
                                 "feat: approve-plan recorded")
        with self.subTest("a new orchestrator was started"):
            self.assertEqual(answers.message("feat", "approve-plan", RUN, (True, ""), False),
                             "feat: approve-plan recorded, nobody is waiting: started a new orchestrator")
        with self.subTest("it could not be started"):
            self.assertEqual(answers.message("feat", "approve-plan", RUN, (False, "spawn boom"), False),
                             "feat: approve-plan recorded, nobody is waiting: orchestrator not started: spawn boom")
        with self.subTest("nothing started: the status"):
            self.assertEqual(answers.message("feat", "approve-plan", CONTINUE, (False, ""), False),
                             f"feat: approve-plan {CONTINUE}")


if __name__ == "__main__":
    unittest.main()
