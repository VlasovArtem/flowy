"""bin/flowy-state wait and need --poll: polled answers, first answer wins, the wait loop (run as a subprocess)."""
import json
import os
import pathlib
import subprocess
import tempfile
import threading
import time
import unittest

from tests.helpers import BIN

SCRIPT = str(BIN / "flowy-state")


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)

    def st(self, *args, env=None):
        e = dict(os.environ)
        for k in ("FLOWY_RESULT", "AGTERM_SESSION_ID", "AGTERM_PANE_ID"):
            e.pop(k, None)
        e.update(env or {})
        e = {k: v for k, v in e.items() if v is not None}
        try:
            return subprocess.run([SCRIPT, str(self.dir), *args], capture_output=True, text=True, env=e, timeout=30)
        except subprocess.TimeoutExpired:
            self.fail("flowy-state blocked")

    def ok(self, *args, env=None):
        r = self.st(*args, env=env)
        self.assertEqual(r.returncode, 0, f"{args}: {r.stderr}")
        return r

    def init(self):
        self.ok("init", "--title", "Demo")

    def state(self):
        return json.loads((self.dir / "state.json").read_text())

    def write_state(self, st):
        (self.dir / "state.json").write_text(json.dumps(st))

    def need(self, nid):
        return next(n for n in self.state()["needs"] if n["id"] == nid)


class WaitTest(Base):
    def test_wait_prints_answer(self):
        self.init()
        self.ok("need", "q1", "which?", "--reply", "board", "--to", "s1", "--poll")

        def answer():
            time.sleep(1)
            self.st("answer", "q1", "blue")
        t = threading.Thread(target=answer)
        t.start()
        r = self.st("wait", "q1", "--timeout", "20")
        t.join()
        self.assertEqual((r.returncode, r.stdout), (0, "blue\n"), r.stderr)
        self.assertEqual(self.need("q1")["answer"], "blue")  # the need stays

    def test_wait_timeout(self):
        self.init()
        self.ok("need", "q1", "which?", "--reply", "board", "--to", "s1", "--poll")
        t0 = time.time()
        r = self.st("wait", "q1", "--timeout", "1")
        self.assertEqual(r.returncode, 124, r.stdout + r.stderr)
        self.assertLess(time.time() - t0, 10)

    def test_wait_missing_need(self):
        self.init()
        r = self.st("wait", "nope", "--timeout", "1")
        self.assertEqual(r.returncode, 1)
        self.assertIn("nope", r.stderr)
        r = self.st("wait", "bad id!", "--timeout", "1")
        self.assertEqual(r.returncode, 1)
        self.assertTrue(r.stderr.strip())

    def test_wait_bad_state(self):
        self.init()
        self.ok("need", "q1", "which?")
        (self.dir / "state.json").write_text("{not json")
        r = self.st("wait", "q1", "--timeout", "1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.write_state({"feature": "x"})
        r = self.st("wait", "q1", "--timeout", "1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.write_state({"needs": [{"id": "q1", "text": "t", "task": None, "answer": 5}], "tasks": {}})
        r = self.st("wait", "q1", "--timeout", "1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("invalid answer", r.stderr)

    def test_wait_bad_timeout(self):
        self.init()
        self.ok("need", "q1", "which?")
        for bad in ("0", "abc", "3601"):
            with self.subTest(bad):
                r = self.st("wait", "q1", "--timeout", bad)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn("timeout", r.stderr)
                self.assertNotIn("unknown command", r.stderr)

    def test_wait_terminal_task(self):
        self.init()
        self.ok("need", "q1", "which?", "--task", "3")
        st = self.state()
        st["tasks"] = {"3": {"stage": "closed", "title": "t"}}
        self.write_state(st)
        r = self.st("wait", "q1", "--timeout", "2")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("closed", r.stderr)
        for step in ("done", "blocked", "failed"):
            with self.subTest(step):
                st["tasks"] = {"3": {"stage": "in-progress", "title": "t", "flow": {"step": step}}}
                self.write_state(st)
                r = self.st("wait", "q1", "--timeout", "2")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(step, r.stderr)


class PollTest(Base):
    def test_poll_needs_board(self):
        self.init()
        r = self.st("need", "x", "t", "--poll")
        self.assertEqual(r.returncode, 2)
        self.assertIn("need: --poll needs --reply board", r.stderr)

    def test_poll_flag_no_value(self):
        self.init()
        self.ok("need", "x", "t", "--reply", "board", "--poll")  # no --to, no AGTERM_SESSION_ID
        self.assertIs(self.need("x")["poll"], True)

    def test_poll_first_answer_wins(self):
        self.init()
        self.ok("need", "x", "t", "--reply", "board", "--poll")
        self.ok("answer", "x", "first")
        r = self.st("answer", "x", "second")
        self.assertEqual(r.returncode, 1)
        self.assertIn("first", r.stdout + r.stderr)
        self.assertEqual(self.need("x")["answer"], "first")
        self.ok("answer", "x", "--sent")
        self.assertEqual(self.need("x")["delivery"], "sent")
        self.assertEqual(self.need("x")["answer"], "first")

    def test_poll_answer_too_long(self):
        self.init()
        self.ok("need", "x", "t", "--reply", "board", "--poll")
        r = self.st("answer", "x", "y" * 2001)
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("answer", self.need("x"))
        self.ok("answer", "x", "y" * 2000)

    def test_tq_counts_as_polled(self):
        self.init()
        self.ok("need", "tq-1-1", "t")
        self.ok("answer", "tq-1-1", "first")
        r = self.st("answer", "tq-1-1", "second")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.need("tq-1-1")["answer"], "first")
        self.ok("need", "tq-1-1x", "t")  # other ids are not polled
        self.ok("answer", "tq-1-1x", "a")
        self.ok("answer", "tq-1-1x", "b")

    def test_nonpoll_overwrite_kept(self):
        self.init()
        self.ok("need", "q1", "text")
        self.ok("answer", "q1", "first")
        self.ok("answer", "q1", "second")
        self.assertEqual(self.need("q1")["answer"], "second")


if __name__ == "__main__":
    unittest.main()
