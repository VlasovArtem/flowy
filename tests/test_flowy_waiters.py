"""bin/flowy_waiters: waiter records live only while locked, pick-up records, which needs a waiter covers (ADR 0065)."""
import fcntl
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN

sys.path.insert(0, str(BIN))
import flowy_schedule_inputs  # noqa: E402
import flowy_waiters  # noqa: E402


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fdir = pathlib.Path(self._tmp.name)

    def wdir(self):
        return self.fdir / ".run" / "waiters"


class WaiterRecordTest(Base):
    def test_live_only_while_locked(self):
        waiter = flowy_waiters.register(self.fdir, kind="any", need=None, session="S1")
        self.addCleanup(waiter.release)
        files = sorted(self.wdir().glob("*.json"))
        self.assertEqual(len(files), 1)
        stale = self.wdir() / f"{os.getpid() + 1}-deadbeef.json"  # kill -9, or a reused pid: nobody holds the lock
        stale.write_text(json.dumps({"kind": "need", "need": "q1", "session": "S2", "pid": os.getpid(), "since": "x"}))
        listed = flowy_waiters.waiters(self.fdir)
        self.assertEqual(len(listed), 1)
        self.assertEqual((listed[0]["kind"], listed[0]["need"], listed[0]["session"], listed[0]["pid"]),
                         ("any", None, "S1", os.getpid()))
        self.assertTrue(files[0].exists())
        waiter.release()
        self.assertFalse(files[0].exists())
        self.assertEqual(flowy_waiters.waiters(self.fdir), [])

    def test_record_appears_locked(self):
        seen = []
        real_rename = os.rename

        def check(src, dst, *a, **kw):
            fd = os.open(src, os.O_RDONLY)
            try:
                try:
                    fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
                    seen.append((os.path.basename(src), False))
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except BlockingIOError:
                    seen.append((os.path.basename(src), True))
            finally:
                os.close(fd)
            return real_rename(src, dst, *a, **kw)
        with mock.patch.object(os, "rename", side_effect=check):
            waiter = flowy_waiters.register(self.fdir, kind="need", need="q1", session=None)
        self.addCleanup(waiter.release)
        self.assertEqual(len(seen), 1, "the record is created by one rename")
        self.assertTrue(seen[0][0].startswith("."), seen)
        self.assertTrue(seen[0][1], "the temp file is locked before it gets its final name")
        self.assertEqual(len(flowy_waiters.waiters(self.fdir)), 1)
        (self.wdir() / ".1-abc.tmp").write_text("{}")  # a temp name is never a record
        self.assertEqual(len(flowy_waiters.waiters(self.fdir)), 1)


class PickUpTest(Base):
    def test_read_record_matches_answer_time(self):
        self.wdir().mkdir(parents=True)
        flowy_waiters.mark_read(self.fdir, "approve-plan", answered="T1")
        need = {"id": "approve-plan", "answer": "ok", "answered": "T1"}
        self.assertTrue(flowy_waiters.picked_up(self.fdir, need))
        self.assertFalse(flowy_waiters.picked_up(self.fdir, {**need, "answered": "T2"}))
        self.assertFalse(flowy_waiters.picked_up(self.fdir, {**need, "id": "other"}))
        (self.wdir() / "read-approve-plan.json").write_text("{damaged")
        self.assertFalse(flowy_waiters.picked_up(self.fdir, need))
        self.assertEqual(flowy_waiters.waiters(self.fdir), [], "a pick-up record is no waiter")

    def test_same_second_answers_and_stale_writer(self):
        self.wdir().mkdir(parents=True)
        first = {"id": "q1", "answer": "a", "answered": "T1", "answer_gen": "001"}
        second = {"id": "q1", "answer": "b", "answered": "T1", "answer_gen": "002"}
        flowy_waiters.mark_read(self.fdir, "q1", "T1", "001")
        self.assertTrue(flowy_waiters.picked_up(self.fdir, first))
        self.assertFalse(flowy_waiters.picked_up(self.fdir, second), "same second, another answer: unread")
        flowy_waiters.mark_read(self.fdir, "q1", "T1", "002")
        flowy_waiters.mark_read(self.fdir, "q1", "T1", "001")  # a delayed waiter of the old answer
        self.assertTrue(flowy_waiters.picked_up(self.fdir, second))

    def test_zombie_is_not_alive(self):
        with mock.patch("os.kill"), mock.patch.object(pathlib.Path, "read_text", return_value="1 (sh) Z 0 0"):
            self.assertFalse(flowy_waiters.alive(4242))
        with mock.patch("os.kill"), mock.patch.object(pathlib.Path, "read_text", return_value="1 (sh) S 0 0"):
            self.assertTrue(flowy_waiters.alive(4242))


class CoversTest(Base):
    STATE = {"orchestrator": {"session": "O1"}}
    NEED = {"id": "approve-plan", "reply": "board", "poll": True, "to": "A1:1", "answer": "ok", "answered": "T"}

    def waiter(self, kind, need=None, session=None):
        return {"kind": kind, "need": need, "session": session, "pid": 1, "since": "x"}

    def test_covers_table(self):
        covers = flowy_waiters.covers
        no_orch = {}
        rows = [  # name, waiter, need, state, planners, expected
            ("id", self.waiter("need", "approve-plan", "X9"), self.NEED, self.STATE, {}, True),
            ("other id", self.waiter("need", "q1", "A1"), self.NEED, self.STATE, {}, False),
            ("any, asker", self.waiter("any", None, "A1"), self.NEED, self.STATE, {}, True),
            ("any, asker lower case", self.waiter("any", None, "a1"), self.NEED, self.STATE, {}, True),
            ("any, orchestrator", self.waiter("any", None, "O1"), self.NEED, self.STATE, {}, True),
            ("any, other known", self.waiter("any", None, "X9"), self.NEED, self.STATE, {}, False),
            ("any, unknown session", self.waiter("any", None, None), self.NEED, self.STATE, {}, True),
            ("any, unknown orchestrator", self.waiter("any", None, "X9"), self.NEED, no_orch, {}, True),
            ("any, unknown asker", self.waiter("any", None, "X9"), {**self.NEED, "to": None}, self.STATE, {}, True),
            ("any, live plan-only asker", self.waiter("any", None, "A1"), self.NEED, self.STATE, {"r1": "A1"}, False),
            ("any, live plan-only asker, unknown session", self.waiter("any", None, None), self.NEED, self.STATE,
             {"r1": "A1"}, False),
            ("id, live plan-only asker", self.waiter("need", "approve-plan", "A1"), self.NEED, self.STATE,
             {"r1": "A1"}, True),
            ("any, other plan-only session", self.waiter("any", None, "A1"), self.NEED, self.STATE, {"r1": "B2"}, True),
        ]
        for name, waiter, need, state, planners, expected in rows:
            with self.subTest(name):
                self.assertIs(covers(waiter, need, state, planners), expected)

        # a marker naming a session absent from the live listing does not count
        run = self.fdir / ".run"
        run.mkdir()
        (run / "plan-r1.session").write_text("A1\n")
        gone = flowy_schedule_inputs.live_planners(self.fdir, {"OTHER": ("OTHER", None)})
        self.assertEqual(gone, {})
        waiter = self.waiter("any", None, "A1")
        self.assertTrue(flowy_waiters.covers(waiter, self.NEED, self.STATE, gone))
        live = flowy_schedule_inputs.live_planners(self.fdir, {"A1": ("A1", None)})
        self.assertFalse(flowy_waiters.covers(waiter, self.NEED, self.STATE, live))

    def test_planning_need(self):
        base = {"reply": "board", "poll": True}
        rows = [("approve-plan", base, True), ("tq-1-1", base, False), ("dep-2", base, False),
                ("budget", base, False), ("q9", {**base, "kind": "visual-ok"}, False),
                ("q8", {"reply": "board"}, False), ("q7", {"reply": "board", "poll": False}, False),
                ("q6", {"poll": True}, False), ("q5", {"reply": "chat", "poll": True}, False)]
        for nid, extra, expected in rows:
            with self.subTest(nid):
                self.assertIs(flowy_waiters.planning_need({"id": nid, **extra}), expected)


if __name__ == "__main__":
    unittest.main()
