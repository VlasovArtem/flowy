"""bin/flowy-state wait and need --poll: polled answers, first answer wins, the wait loop (run as a subprocess)."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import subprocess
import tempfile
import time
import types
import unittest
from unittest import mock

from tests.helpers import BIN

SCRIPT = str(BIN / "flowy-state")


def load_state():
    loader = importlib.machinery.SourceFileLoader("flowy_state_wait", SCRIPT)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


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

    def wait_in_process(self, nid, on_first_sleep):
        """wait_need with on_first_sleep run in place of its first sleep, so after its first read; its stdout."""
        module, calls = load_state(), []

        def sleep(seconds):
            if not calls:
                on_first_sleep()
            calls.append(seconds)
            time.sleep(min(seconds, 0.05))
        out = io.StringIO()
        fake = types.SimpleNamespace(monotonic=time.monotonic, sleep=sleep)
        with mock.patch.object(module, "time", fake), contextlib.redirect_stdout(out):
            module.wait_need(self.dir / "state.json", [nid, "--timeout", "20"])
        self.assertTrue(calls, "wait never slept: the first read already had the answer")
        return out.getvalue()


class WaitTest(Base):
    def test_wait_prints_answer(self):
        self.init()
        self.ok("need", "q1", "which?", "--reply", "board", "--to", "s1", "--poll")
        out = self.wait_in_process("q1", lambda: self.ok("answer", "q1", "blue"))
        self.assertEqual(out, "blue\n")
        self.assertEqual(self.need("q1")["answer"], "blue")  # the need stays
        r = self.ok("wait", "q1", "--timeout", "5")  # the command itself
        self.assertEqual(r.stdout, "blue\n")

    def test_wait_reads_a_repaired_state(self):
        self.init()
        self.ok("need", "q1", "which?")
        self.ok("answer", "q1", "blue")
        good = self.state()
        (self.dir / "state.json").write_text("{not json")
        self.assertEqual(self.wait_in_process("q1", lambda: self.write_state(good)), "blue\n")

    def test_wait_missing_state_file(self):
        r = self.st("wait", "q1", "--timeout", "1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("state.json unreadable", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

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
        self.assertIn("state.json unreadable", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.write_state({"feature": "x"})
        r = self.st("wait", "q1", "--timeout", "1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("no needs list", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.write_state({"needs": [{"id": "q1", "text": "t", "task": None, "answer": 5}], "tasks": {}})
        r = self.st("wait", "q1", "--timeout", "1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("invalid answer", r.stderr)

    def test_wait_bad_timeout(self):
        self.init()
        self.ok("need", "q1", "which?")
        for bad in ("0", "abc", "3601", "\u00b2", "9" * 5000):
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
                st["tasks"] = {"3": {"stage": "in-progress", "title": "t", "attempt": 2, "flow": {"step": step, "attempt": 2}}}
                self.write_state(st)
                r = self.st("wait", "q1", "--timeout", "2")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(step, r.stderr)

    def test_wait_ignores_an_inactive_flow(self):
        self.init()
        self.ok("need", "q1", "which?", "--task", "3")
        st = self.state()
        st["tasks"] = {"3": {"stage": "in-progress", "title": "t", "attempt": 2,
                             "flow": {"step": "blocked", "attempt": 1}}}
        self.write_state(st)
        r = self.st("wait", "q1", "--timeout", "1")
        self.assertEqual(r.returncode, 124, r.stdout + r.stderr)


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

    def test_poll_defaults_to_this_session(self):
        self.init()
        for nid, env, to in (("x", {"AGTERM_SESSION_ID": "S1"}, "S1"),
                             ("y", {"AGTERM_SESSION_ID": "S1", "AGTERM_PANE_ID": "P2"}, "S1:P2")):
            with self.subTest(nid):
                self.ok("need", nid, "t", "--reply", "board", "--poll", env=env)
                self.assertEqual((self.need(nid)["to"], self.need(nid)["poll"]), (to, True))

    def test_poll_refuses_an_answer_the_tick_cannot_record(self):
        self.init()
        self.ok("need", "x", "t", "--reply", "board", "--poll")
        self.ok("need", "tq-1-1", "t")
        for nid in ("x", "tq-1-1"):
            for bad in ("\x01\x02", " \x1b ", "key AKIA0000000000000000", "y" * 2001):
                with self.subTest(nid=nid, bad=bad[:30]):
                    r = self.st("answer", nid, bad)
                    self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                    self.assertNotIn("AKIA", r.stdout + r.stderr)
                    self.assertNotIn("answer", self.need(nid))

    def test_poll_replaces_a_stored_answer_the_tick_cannot_record(self):
        self.init()
        self.ok("need", "x", "t", "--reply", "board", "--poll")
        for bad in ("\x01", "AKIA0000000000000000", "y" * 2001):
            with self.subTest(bad[:30]):
                st = self.state()
                st["needs"][0]["answer"] = bad  # stored by an older version
                self.write_state(st)
                self.ok("answer", "x", "good")
                self.assertEqual(self.need("x")["answer"], "good")
                self.assertEqual(self.st("answer", "x", "other").returncode, 1)
                self.assertEqual(self.need("x")["answer"], "good")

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
