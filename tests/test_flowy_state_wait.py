"""bin/flowy-state wait and need --poll: polled answers, first answer wins, the wait loop (in process, tests.state_inproc)."""
import contextlib
import datetime
import fcntl
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import shutil
import tempfile
import time
import types
import unittest
from unittest import mock

import sys

from tests.fakes import FakeClock
from tests.helpers import BIN
from tests.state_inproc import run_state
from tests.state_helper import read_state, write_state

sys.path.insert(0, str(BIN))
import flowy_waiters  # noqa: E402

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
        patcher = unittest.mock.patch.dict(os.environ, {"HOME": str(self.dir / "home")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def st(self, *args, env=None):
        e = dict(os.environ)
        for k in ("FLOWY_RESULT", "AGTERM_SESSION_ID", "AGTERM_PANE_ID"):
            e.pop(k, None)
        e.update(env or {})
        e = {k: v for k, v in e.items() if v is not None}
        self.clock = getattr(self, "clock", None) or FakeClock()
        return run_state(self.dir, *args, env=e, clock=self.clock)

    def ok(self, *args, env=None):
        r = self.st(*args, env=env)
        self.assertEqual(r.returncode, 0, f"{args}: {r.stderr}")
        return r

    def init(self):
        self.ok("init", "--title", "Demo")

    def state(self):
        return read_state(self.dir)

    def write_state(self, st):
        write_state(self.dir, st)

    def need(self, nid):
        return next(n for n in self.state()["needs"] if n["id"] == nid)

    def wait_in_process(self, nid, on_first_sleep):
        """wait_need with on_first_sleep run in place of its first sleep, so after its first read; its stdout."""
        module, calls = load_state(), []

        def sleep(seconds):
            if not calls:
                on_first_sleep()
            calls.append(seconds)
        out = io.StringIO()
        fake = types.SimpleNamespace(monotonic=time.monotonic, sleep=sleep, time=time.time)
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

    def test_wait_without_limit(self):
        self.init()
        self.ok("need", "q1", "which?", "--reply", "board", "--poll")
        module, clock, calls, during = load_state(), FakeClock(), [], []
        module.time = types.SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("__")})

        def sleep(seconds):
            calls.append(seconds)
            if len(calls) == 2:
                during.extend(flowy_waiters.waiters(self.dir))
                clock.advance(8 * 3600)
                self.ok("answer", "q1", "blue")
            elif len(calls) > 50:
                raise AssertionError("the wait never saw the answer")
            else:
                clock.advance(seconds)
        module.time.sleep, module.time.monotonic = sleep, clock.monotonic
        out, code = io.StringIO(), 0
        env = {k: v for k, v in os.environ.items() if k != "AGTERM_SESSION_ID"}
        with mock.patch.dict(os.environ, env, clear=True), contextlib.redirect_stdout(out), \
                mock.patch.object(flowy_waiters, "ancestors", return_value=[]), \
                mock.patch.object(flowy_waiters, "alive", return_value=True):
            try:
                module.wait_need(self.dir / "state.json", ["q1", "--timeout", "0"])
            except SystemExit as e:
                code = e.code
        self.assertEqual((code, out.getvalue()), (0, "blue\n"))
        self.assertGreaterEqual(clock.now, 8 * 3600)
        self.assertEqual([w["need"] for w in during], ["q1"], "a waiter record exists during the wait")
        self.assertEqual(flowy_waiters.waiters(self.dir), [])
        record = json.loads((self.dir / ".run" / "waiters" / "read-q1.json").read_text())
        self.assertEqual(record["answered"], self.need("q1")["answered"])

    def test_wait_reads_a_repaired_state(self):
        self.init()
        self.ok("need", "q1", "which?")
        self.ok("answer", "q1", "blue")
        good = self.state()
        (self.dir / "state.json").write_text("{not json")  # raw-state-ok
        self.assertEqual(self.wait_in_process("q1", lambda: self.write_state(good)), "blue\n")

    def test_wait_missing_state_file(self):
        r = self.st("wait", "q1", "--timeout", "1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("state.json unreadable", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_wait_timeout(self):
        self.init()
        self.ok("need", "q1", "which?", "--reply", "board", "--to", "s1", "--poll")
        r = self.st("wait", "q1", "--timeout", "1")
        self.assertEqual(r.returncode, 124, r.stdout + r.stderr)
        self.assertGreaterEqual(self.clock.now, 1)  # it waited on the fake clock
        self.assertLess(self.clock.now, 10)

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
        (self.dir / "state.json").write_text("{not json")  # raw-state-ok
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
        for bad in ("abc", "-1", "3601", "\u00b2", "9" * 5000):
            with self.subTest(bad):
                r = self.st("wait", "q1", "--timeout", bad)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn("timeout", r.stderr)
                self.assertNotIn("unknown command", r.stderr)
        self.ok("answer", "q1", "blue")
        r = self.st("wait", "q1", "--timeout", "0")  # 0 is valid now: no limit; an answer ends it
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("blue", r.stdout)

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


def ago(seconds):
    return (datetime.datetime.now() - datetime.timedelta(seconds=seconds)).isoformat(timespec="seconds")


class StopWaiting(Exception):
    pass


class WaitAnyTest(Base):
    """wait --any: the answers and requests the orchestrator of a tick feature has to act on, read from state.json."""

    def setUp(self):
        super().setUp()
        self.module = load_state()
        clock = self.clock = FakeClock()  # a wait that times out takes no real time
        self.module.time = types.SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("__")})
        self.module.time.sleep, self.module.time.monotonic = clock.sleep, clock.monotonic
        self.init()

    def seed(self, needs=(), requests=(), tasks=None):
        st = self.state()
        st["needs"], st["requests"] = list(needs), list(requests)
        st["tasks"] = tasks or {}
        self.write_state(st)

    def polled(self, nid, answer="x", **extra):
        return {"id": nid, "text": "t?", "reply": "board", "poll": True, "since": ago(60), "answer": answer, **extra}

    def request(self, rid, kind="add-task", age=60, status="open"):
        return {"id": rid, "kind": kind, "payload": {"title": "T", "what": "W", "depends_on": []}, "status": status,
                "since": ago(age)}

    def marker(self, rid, text, age=0):
        path = self.dir / ".run" / f"plan-{rid}.session"
        path.parent.mkdir(exist_ok=True)
        path.write_text(text + "\n")
        if age:
            os.utime(path, (time.time() - age, time.time() - age))

    def run_any(self, *args, runtime="agterm", runner="model", live=None):
        """(exit code, stdout, fetch mock) of wait_any in process; code 0 when it returns.

        runner may be an exception instance (raised by the runner lookup); stderr is kept in self.last_stderr."""
        inputs = self.module.flowy_schedule_inputs
        out, err, code = io.StringIO(), io.StringIO(), 0
        runner_patch = ({"side_effect": runner} if isinstance(runner, BaseException) else {"return_value": runner})
        with mock.patch.object(inputs, "fetch_live_sessions", return_value=live) as fetch, \
                mock.patch.object(inputs, "runtime", return_value=runtime), \
                mock.patch.object(inputs, "runner", **runner_patch), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                self.module.wait_any(self.dir, self.dir / "state.json", list(args))
            except SystemExit as e:
                code = e.code
        self.last_stderr = err.getvalue()
        return code, out.getvalue(), fetch

    def items(self, out):
        try:
            return json.loads(out)
        except ValueError:
            return f"not JSON: {out!r}"

    def ids(self, out):
        items = self.items(out)
        return [i["id"] for i in items] if isinstance(items, list) else items

    def test_wait_any_lists_until_done(self):
        r1, r2 = self.request("r1", age=30), self.request("r2", "revise-plan", 30)
        r2["payload"] = {"text": "change it"}
        q1 = self.polled("q1", "blue", task="2", to="S1")  # as `need --task 2` stores it
        self.seed([q1], [r1, r2], {"2": {"stage": "implementation", "runner": "tick"}})
        before = (self.dir / "state.json").read_bytes()  # raw-state-ok
        expected = [{"kind": "answer", "id": "q1", "task": 2, "answer": "blue"},
                    {"kind": "request", "id": "r1", "request": r1},
                    {"kind": "request", "id": "r2", "request": r2}]
        for _ in range(2):
            code, out, _ = self.run_any("--any", "--timeout", "5", runtime="harness")
            self.assertEqual((code, self.items(out)), (0, expected))
        self.assertEqual((self.dir / "state.json").read_bytes(), before, "wait --any writes nothing")  # raw-state-ok
        self.ok("done", "q1")
        self.ok("request-done", "r1")
        code, out, _ = self.run_any("--any", "--timeout", "5", runtime="harness")
        self.assertEqual((code, self.ids(out)), (0, ["r2"]))
        self.ok("request-done", "r2")
        code, out, _ = self.run_any("--any", "--timeout", "1", runtime="harness")
        self.assertEqual((code, out), (124, ""))
        self.seed([self.polled("c1", "x"), self.polled("v1", "y", kind="visual-ok")])  # a task flow applies it (D8)
        code, out, _ = self.run_any("--any", "--timeout", "1", runtime="harness")
        self.assertEqual((code, self.ids(out)), (0, ["c1"]))
        for args in (("--any", "q1"), ("--any", "--timeout", "3601"), ("--any", "--timeout", "-1")):
            with self.subTest(args=args):
                r = self.st("wait", *args)
                self.assertEqual((r.returncode, r.stdout), (2, ""), r.stderr)
                self.assertIn("wait --any [--timeout <seconds 0-3600, 0 = no limit>]", r.stderr)

    def run_unlimited(self, env=None, stop_after=20, on_sleep=None, alive=True, ancestors=(4242,)):
        """(code, stdout, sleeps) of wait_any --timeout 0 on the fake clock; the loop is stopped by an AssertionError."""
        calls = []

        def sleep(seconds):
            calls.append(seconds)
            if on_sleep:
                on_sleep(len(calls))
            if len(calls) > stop_after:
                raise StopWaiting()
            self.clock.advance(seconds)
        environ = {k: v for k, v in os.environ.items() if k != "AGTERM_SESSION_ID"}
        environ.update(env or {})
        alive_patch = {"side_effect": alive} if callable(alive) else {"return_value": alive}
        with mock.patch.dict(os.environ, environ, clear=True), mock.patch.object(self.module.time, "sleep", sleep), \
                mock.patch.object(flowy_waiters, "ancestors", return_value=list(ancestors)), \
                mock.patch.object(flowy_waiters, "alive", **alive_patch):
            try:
                code, out, _ = self.run_any("--any", "--timeout", "0", runtime="harness")
            except StopWaiting:
                code, out = "still waiting", ""
        return code, out, calls

    def test_wait_any_without_limit(self):
        self.seed()
        during, states = [], []

        def on_sleep(n):
            if n == 2:
                during.extend(flowy_waiters.waiters(self.dir))
                self.clock.advance(8 * 3600)
                self.seed([self.polled("n1", "blue", answered=ago(0))])
                states.append((self.dir / "state.json").read_bytes())  # raw-state-ok
        code, out, _ = self.run_unlimited(on_sleep=on_sleep)
        self.assertEqual((code, self.ids(out)), (0, ["n1"]), self.last_stderr)
        self.assertGreaterEqual(self.clock.now, 8 * 3600)
        self.assertEqual([(w["kind"], w["need"]) for w in during], [("any", None)])
        self.assertEqual(flowy_waiters.waiters(self.dir), [])
        record = json.loads((self.dir / ".run" / "waiters" / "read-n1.json").read_text())
        self.assertEqual(record["answered"], self.need("n1")["answered"])
        self.assertEqual((self.dir / "state.json").read_bytes(), states[0], "wait writes nothing to state.json")  # raw-state-ok

    def test_wait_any_of_unrelated_session_writes_no_pickup(self):
        st = self.state()
        st["orchestrator"] = {"session": "ORCH"}
        self.write_state(st)
        self.seed([self.polled("n1", "blue", answered=ago(0), to="ASKER")])
        with mock.patch.dict(os.environ, {"AGTERM_SESSION_ID": "OTHER"}):
            code, out, _ = self.run_any("--any", "--timeout", "30", live={"ASKER", "ORCH", "OTHER"})
        self.assertEqual((code, self.ids(out)), (0, ["n1"]), self.last_stderr)
        self.assertEqual(flowy_waiters.waiters(self.dir), [])
        self.assertFalse((self.dir / ".run" / "waiters" / "read-n1.json").exists())

    def test_unlimited_wait_ends_with_session_or_feature(self):
        self.seed()
        with self.subTest("an ancestor ended"):
            code, out, _ = self.run_unlimited(alive=False)
            self.assertEqual((code, out), (1, ""))
            self.assertTrue(self.last_stderr.strip())
            self.assertNotIn("Traceback", self.last_stderr)
            self.assertEqual(flowy_waiters.waiters(self.dir), [])
        for stage in ("closed", "released"):
            with self.subTest(stage):
                st = self.state()
                st["stage"] = stage
                self.write_state(st)
                code, out, _ = self.run_unlimited()
                self.assertEqual((code, out), (1, ""))
                self.assertIn(stage, self.last_stderr)
                self.assertEqual(flowy_waiters.waiters(self.dir), [])
        with self.subTest("handed over to another session"):
            st = self.state()
            st["stage"] = "in-progress"
            st["orchestrator"] = {"session": "NEW1"}
            self.write_state(st)

            def on_sleep(n):
                if n == 2:
                    self.clock.advance(8 * 3600)
                    self.seed([self.polled("n1", "blue", answered=ago(0))])
                    st2 = self.state()
                    st2["orchestrator"] = {"session": "NEW1"}
                    self.write_state(st2)
                    self.assertEqual(flowy_waiters.waiters(self.dir), [], "the old session has no waiter record")
            code, out, calls = self.run_unlimited(env={"AGTERM_SESSION_ID": "OLD1"}, on_sleep=on_sleep)
            self.assertEqual((code, out), ("still waiting", ""))
            self.assertGreater(len(calls), 2)
            self.assertEqual(flowy_waiters.waiters(self.dir), [])
            self.assertFalse((self.dir / ".run" / "waiters" / "read-n1.json").exists())
        with self.subTest("folder gone"):
            shutil.rmtree(self.dir)
            code, out, _ = self.run_unlimited()
            self.assertEqual((code, out), (1, ""))
            self.assertTrue(self.last_stderr.strip())
            self.assertNotIn("Traceback", self.last_stderr)

    def test_wait_any_starts_a_stopped_coordinator_at_most_once_per_minute(self):
        st = self.state()
        st["engine"] = "coordinator"
        st["coordinator"] = {"seen": [], "outbox": [], "seq": 0, "cap": 2, "config": {},
                             "timers": [{"id": "tm-1", "kind": "poll", "due": "2027-01-01T10:00:00"}]}
        self.write_state(st)
        raw = (self.dir / "state.json").read_bytes()  # raw-state-ok: bytes compared, never parsed
        with mock.patch.dict(os.environ, {"FLOWY_WAKE": "on"}), \
                mock.patch.object(self.module, "start_coordinator") as start:
            for _ in range(2):  # each run turns the loop several times
                self.assertEqual(self.run_any("--any", "--timeout", "3")[0], 124)
            self.assertEqual(start.call_count, 1)
            self.assertEqual(start.call_args.args, (self.dir,))
            (self.dir / ".run" / "coordinator-wake").unlink(missing_ok=True)
            fd = os.open(self.dir / "coordinator.lock", os.O_CREAT | os.O_RDWR, 0o644)
            self.addCleanup(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # a coordinator runs
            self.assertEqual(self.run_any("--any", "--timeout", "3")[0], 124)
            self.assertEqual(start.call_count, 1)
        self.assertEqual((self.dir / "state.json").read_bytes(), raw)  # raw-state-ok

    def test_wait_any_fails_on_an_invalid_engine(self):
        """The engine of an existing feature is the stored one: a bad workspace setting fails nothing here (ADR 0080)."""
        inputs = self.module.flowy_schedule_inputs
        bad = inputs.InputError("engine: invalid value 'bogus'")
        with self.subTest("empty state"):
            self.seed()
            start = time.monotonic()
            code, out, _ = self.run_any("--any", "--timeout", "5", runtime="harness", runner=bad)
            self.assertEqual((code, out), (124, ""))
            self.assertNotIn("bogus", self.last_stderr)
            self.assertLess(time.monotonic() - start, 4, "no real wait")
        with self.subTest("a stored tick feature leaves out its tq- answers and the dep of a tick task"):
            self.seed([self.polled("tq-3-1", task="3"), self.polled("dep-4")], [],
                      {"3": {"stage": "implementation", "runner": "tick"}, "4": {"stage": "todo"}})
            st = self.state()
            st["engine"] = "tick"
            self.write_state(st)
            code, out, _ = self.run_any("--any", "--timeout", "5", runtime="harness", runner=bad)
            self.assertEqual((code, out), (124, ""))
            self.assertNotIn("bogus", self.last_stderr)

    def test_wait_any_shows_a_new_answer_during_the_wait(self):
        self.seed([self.polled("h1", "x", to="S9:left")], [])
        self.marker("r9", "S9")
        calls = []

        def sleep(_):  # a new answer is written while the wait runs
            calls.append(1)
            if len(calls) == 2:
                st = self.state()
                st["needs"].append(self.polled("n1", "new"))
                self.write_state(st)
        with mock.patch.object(self.module.time, "sleep", side_effect=sleep):
            code, out, fetch = self.run_any("--any", "--timeout", "30", live={"S9": ("S9", None)})
        self.assertEqual((code, self.ids(out)), (0, ["n1"]))
        self.assertGreaterEqual(len(calls), 2)
        self.assertEqual(fetch.call_count, 1, "the listing is fetched once across iterations")

    def stop_need(self, since, nid="stop-2-a1", task=2):
        return {"id": nid, "task": task, "since": since, "text": f"task {task} blocked: red repeats"}

    def seen_pairs(self):
        path = self.dir / ".run" / "stops-seen.json"
        return json.loads(path.read_text())["seen"] if path.exists() else None

    def test_wait_any_returns_each_stop_raise_once(self):
        since = ago(5)
        self.seed([self.stop_need(since)], [], {"2": {"stage": "blocked"}})
        before = (self.dir / "state.json").read_bytes()  # raw-state-ok
        expected = [{"kind": "stop", "id": "stop-2-a1", "task": 2, "text": "task 2 blocked: red repeats"}]

        def unchanged():
            self.assertEqual((self.dir / "state.json").read_bytes(), before)  # raw-state-ok
        args = ("--any", "--timeout", "5")
        code, out, _ = self.run_any(*args, runtime="harness", runner="coordinator")
        self.assertEqual((code, self.items(out)), (0, expected))
        unchanged()
        self.assertEqual(self.run_any(*args, runtime="harness", runner="coordinator")[:2], (124, ""))
        unchanged()
        st = self.state()
        new_since = ago(2)
        st["needs"] = [self.stop_need(new_since)]
        self.write_state(st)
        before = (self.dir / "state.json").read_bytes()  # raw-state-ok
        code, out, _ = self.run_any(*args, runtime="harness", runner="coordinator")
        self.assertEqual((code, self.items(out)), (0, expected), "a reopened need is returned again")
        unchanged()
        self.assertEqual(self.seen_pairs(), [["stop-2-a1", new_since]])
        st = self.state()
        st["needs"] = []
        self.write_state(st)
        before = (self.dir / "state.json").read_bytes()  # raw-state-ok
        self.assertEqual(self.run_any(*args, runtime="harness", runner="coordinator")[:2], (124, ""))
        unchanged()
        self.assertEqual(self.seen_pairs(), [], "pairs of closed needs are dropped")
        with self.subTest("written during the wait"):
            calls = []

            def sleep(_):
                calls.append(1)
                if len(calls) == 2:
                    st = self.state()
                    st["needs"].append(self.stop_need(ago(1), "stop-3-a1", 3))
                    st["tasks"]["3"] = {"stage": "failed"}
                    self.write_state(st)
            with mock.patch.object(self.module.time, "sleep", side_effect=sleep):
                code, out, _ = self.run_any(*args, runtime="harness", runner="coordinator")
            self.assertEqual((code, self.ids(out)), (0, ["stop-3-a1"]))
        with self.subTest("closed task"):
            self.seed([self.stop_need(ago(3))], [], {"2": {"stage": "closed"}})
            self.assertEqual(self.run_any(*args, runtime="harness", runner="coordinator")[:2], (124, ""))

    def test_wait_any_hides_owned_stops_and_coordinator_stop_answers(self):
        owned = dict(self.stop_need(ago(5), "stop-2-a1", 2), owner={"since": ago(5), "started": ago(5), "timeout": 900})
        answered = dict(self.polled("stop-3-a1", "retry", task=3), text="task 3 blocked: red repeats")
        plain = self.stop_need(ago(3), "stop-4-a1", 4)
        tick = {"stage": "blocked", "runner": "tick"}
        self.seed([owned, answered, plain], [], {"2": dict(tick), "3": dict(tick), "4": dict(tick)})
        before = (self.dir / "state.json").read_bytes()  # raw-state-ok
        code, out, _ = self.run_any("--any", "--timeout", "5", runtime="harness", runner="coordinator")
        self.assertEqual(code, 0)
        self.assertEqual([(i["kind"], i["id"]) for i in self.items(out)], [("stop", "stop-4-a1")])
        self.assertEqual((self.dir / "state.json").read_bytes(), before)  # raw-state-ok
        with self.subTest("an ended session gives the stop back"):
            st = self.state()
            st["needs"][0]["owner"]["ended"] = "need session timed out after 900 s"
            st["needs"][0]["reply"] = "board"
            st["needs"][0]["options"] = ["retry", "close task 2", "leave it"]
            self.write_state(st)
            code, out, _ = self.run_any("--any", "--timeout", "5", runtime="harness", runner="coordinator")
            self.assertEqual(code, 124, "a need for the board is not a stop item")
        with self.subTest("an owned need without reply and ended is hidden, the session ended it"):
            st = self.state()
            st["needs"] = [dict(self.stop_need(ago(9), "stop-2-a2", 2),
                                owner={"since": ago(9), "started": ago(9), "timeout": 900, "decision": "retry"})]
            self.write_state(st)
            self.assertEqual(self.run_any("--any", "--timeout", "5", runtime="harness", runner="coordinator")[0], 124)

    def test_wait_any_skips_answered_stops_of_a_coordinator_feature_without_runner(self):
        answered = dict(self.polled("stop-3-a1", "retry", task=3), text="task 3 blocked: red repeats", applied="r1")
        plain = self.stop_need(ago(3), "stop-4-a1", 4)
        st = self.state()
        st["engine"] = "coordinator"
        self.write_state(st)
        self.seed([answered, plain], [], {"3": {"stage": "blocked"}, "4": {"stage": "blocked"}})
        code, out, _ = self.run_any("--any", "--timeout", "5", runtime="harness", runner="model")
        self.assertEqual([(i["kind"], i["id"]) for i in self.items(out)], [("stop", "stop-4-a1")])

    def test_a_stop_is_not_marked_seen_when_the_print_fails(self):
        self.seed([self.stop_need(ago(5))], [], {"2": {"stage": "blocked"}})
        args = ("--any", "--timeout", "5")
        with mock.patch.object(self.module, "print", create=True, side_effect=BrokenPipeError):
            with self.assertRaises(BrokenPipeError):
                self.run_any(*args, runtime="harness", runner="coordinator")
        self.assertFalse((self.dir / ".run" / "stops-seen.json").exists())
        code, out, _ = self.run_any(*args, runtime="harness", runner="coordinator")
        self.assertEqual((code, self.ids(out)), (0, ["stop-2-a1"]))

    def test_wait_any_leaves_out(self):
        live = {"S9": ("S9", None), "C2": ("C2", None)}
        control = self.polled("c1")
        tick = {"runner": "tick", "stage": "todo"}
        cases = [  # name, needs, requests, tasks, markers {rid: (text, age)}, runtime, listing, listed ids, fetches
            ("tq", [self.polled("tq-3-1")], [], {}, {}, "agterm", live, [], 0),
            ("budget", [self.polled("budget")], [], {}, {}, "agterm", live, [], 0),
            ("dep of a tick task", [self.polled("dep-4")], [], {"4": tick}, {}, "agterm", live, [], 0),
            ("dep of a model task", [self.polled("dep-5")], [], {"5": {"stage": "todo", "runner": "model"}}, {},
             "agterm", live, ["dep-5"], 0),
            ("no board reply", [{**self.polled("n1"), "reply": None}], [], {}, {}, "agterm", live, [], 0),
            ("unanswered", [{k: v for k, v in self.polled("n2").items() if k != "answer"}], [], {}, {}, "agterm",
             live, [], 0),
            ("start-task", [], [self.request("r1", "start-task")], {}, {}, "agterm", live, [], 0),
            ("fresh add-task", [], [self.request("r1", age=5)], {}, {}, "agterm", live, [], 0),
            ("done request", [], [self.request("r1", status="done")], {}, {}, "agterm", live, [], 0),
            ("live planner", [], [self.request("r3")], {}, {"r3": ("S9", 0)}, "agterm", live, [], 1),
            ("need to the planner", [self.polled("n3", to="S9:left")], [self.request("r3")], {},
             {"r3": ("S9", 0)}, "agterm", live, [], 1),
            ("pending 30 s", [], [self.request("r3")], {}, {"r3": ("pending", 30)}, "agterm", live, [], 0),
            ("pending 200 s", [], [self.request("r3")], {}, {"r3": ("pending", 200)}, "agterm", live, ["r3"], 0),
            ("planner gone", [], [self.request("r3")], {}, {"r3": ("S9", 0)}, "agterm", {"OTHER": ("OTHER", None)},
             ["r3"], 1),
            ("planner address", [], [self.request("r3")], {}, {"r3": ("S9:p1", 0)}, "agterm", live, [], 1),
            ("unknown listing", [self.polled("n5", to="S9")], [self.request("r3")], {}, {"r3": ("S9", 0)},
             "agterm", None, [], 1),
            ("not agterm", [self.polled("n6", to="S9:left")], [self.request("r3")], {}, {"r3": ("S9", 0)},
             "harness", live, ["n6", "r3"], 0),
            ("task session live", [self.polled("n7", task=2, to="C2:left")], [],
             {"2": {"stage": "implementation", "session": "C2", "runner": "model"}}, {}, "agterm", live, [], 1),
            ("task session gone", [self.polled("n7", task=2, to="C2:left")], [],
             {"2": {"stage": "implementation", "session": "C2", "runner": "model"}}, {}, "agterm",
             {"S9": ("S9", None)}, ["n7"], 1),
        ]
        for name, needs, requests, tasks, markers, runtime, listing, listed, fetches in cases:
            with self.subTest(name):
                for old in (self.dir / ".run").glob("plan-*.session") if (self.dir / ".run").exists() else ():
                    old.unlink()
                self.seed([control, *needs], requests, tasks)
                for rid, (text, age) in markers.items():
                    self.marker(rid, text, age)
                code, out, fetch = self.run_any("--any", "--timeout", "5", runtime=runtime, live=listing)
                self.assertEqual(code, 0)
                self.assertEqual(sorted(self.ids(out)), sorted(["c1", *listed]))
                self.assertLessEqual(fetch.call_count, 1)
                if not fetches:
                    self.assertEqual(fetch.call_count, 0, "no item depends on a session")
                if name == "planner address":
                    self.assertEqual(self.module.flowy_schedule_inputs.live_planners(self.dir, live), {"r3": "S9"})


if __name__ == "__main__":
    unittest.main()
