"""The wrapper of flowy-action without a parent: FIFO `go`, launch nonce, SIGHUP, liveness from proc.json (ADR 0033).

The first tests start `_wrap` by hand and play the launcher; the others run a real launcher. They synchronise on
files with a bounded poll (ADR 0025)."""
import json
import os
import signal
import subprocess
import sys
import time

from tests import test_flowy_action as run_tests
from tests.helpers import BIN

sys.path.insert(0, str(BIN))
import flowy_actions  # noqa: E402

ACTION = str(BIN / "flowy-action")
result = run_tests.result
alive_group = run_tests.alive_group

SLEEPER = ("import os, subprocess, sys, time\n"
           "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
           "open(sys.argv[1], 'w').write(str(child.pid))\n"
           "time.sleep(60)\n")
TOUCH = "import sys; open(sys.argv[1], 'w').write('x')"


class FifoTest(run_tests.ActionTest):
    """Inherits the helpers of ActionTest; its own tests are removed below so that they do not run twice."""

    def folder(self):
        folder = self.tmp / "action"
        folder.mkdir()
        os.mkfifo(folder / "go")
        return folder

    def wrapper(self, folder, nonce, *command, env=None):
        """A wrapper started by hand, leader of its own session; nothing writes to its FIFO yet."""
        p = subprocess.Popen([sys.executable, "-I", ACTION, "_wrap", str(folder), nonce, *command],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                             env=self.env | (env or {}), start_new_session=True)
        self.pgids.add(p.pid)

        def stop():
            if p.poll() is None:
                p.kill()
            p.wait()
            p.stderr.close()
        self.addCleanup(stop)
        return p

    def send(self, folder, text):
        """The launcher end of the FIFO; returns the descriptor, which the caller closes. It opens only when the
        wrapper already has the read end."""
        self.wait_for((folder / "proc.json").exists, "proc.json")
        fd = os.open(folder / "go", os.O_WRONLY | os.O_NONBLOCK)
        os.write(fd, text.encode())
        return fd

    def ends(self, p, what="the wrapper to end"):
        self.wait_for(lambda: p.poll() is not None, what)

    # the wrapper by hand

    def test_wrapper_fifo_order(self):
        folder, ran = self.folder(), self.path("ran")
        p = self.wrapper(folder, "n1", sys.executable, "-c", TOUCH, str(ran))
        self.wait_for((folder / "proc.json").exists, "proc.json")
        # the read end is open before proc.json is written: opening the write end does not fail with ENXIO
        fd = os.open(folder / "go", os.O_WRONLY | os.O_NONBLOCK)
        try:
            proc = json.loads((folder / "proc.json").read_text())
            self.assertEqual(proc["pid"], p.pid)
            self.assertEqual(proc["nonce"], "n1")
            self.assertEqual(proc["boot"], flowy_actions.boot_id())
            self.assertEqual(proc["started"], flowy_actions.start_time(p.pid))
            time.sleep(0.5)
            self.assertFalse(ran.exists(), "the agent ran before go")
            os.write(fd, b"go n1\n")
            self.wait_for(ran.exists, "the agent to run after go")
            self.wait_for((folder / "exit").exists, "the exit file")
            self.assertEqual((folder / "exit").read_text().strip(), "0")
            self.assertIsNone(p.poll(), "the wrapper stays until the launcher closes the FIFO")
        finally:
            os.close(fd)
        self.ends(p)  # it ends the group, itself included
        self.wait_for(lambda: not alive_group(p.pid), "the group to end")

    def test_wrapper_nonce_mismatch(self):
        folder, ran = self.folder(), self.path("ran")
        p = self.wrapper(folder, "right", sys.executable, "-c", TOUCH, str(ran))
        self.wait_for((folder / "proc.json").exists, "proc.json")
        before = (folder / "proc.json").read_bytes()
        fd = os.open(folder / "go", os.O_WRONLY | os.O_NONBLOCK)
        try:
            os.write(fd, b"go wrong\n")
            self.ends(p)
        finally:
            os.close(fd)
        self.assertEqual((folder / "proc.json").read_bytes(), before)
        self.assertFalse(ran.exists())
        self.assertFalse((folder / "exit").exists())
        self.wait_for(lambda: not alive_group(p.pid), "the group to end")

    def test_wrapper_no_writer_stops_group(self):
        folder, ran = self.folder(), self.path("ran")
        began = time.monotonic()
        p = self.wrapper(folder, "n1", sys.executable, "-c", TOUCH, str(ran), env={"FLOWY_ACTION_FIFO_WAIT": "1"})
        self.ends(p)
        self.assertLess(time.monotonic() - began, 15)
        self.assertFalse(ran.exists())
        self.wait_for(lambda: not alive_group(p.pid), "the group to end")

    def test_wrapper_sighup_stops_group(self):
        folder, child = self.folder(), self.path("child")
        p = self.wrapper(folder, "n1", sys.executable, "-c", SLEEPER, str(child))
        fd = self.send(folder, "go n1\n")
        try:
            self.wait_for(child.exists, "the child to start")
            member = int(child.read_text())
            os.kill(p.pid, signal.SIGHUP)
            began = time.monotonic()
            self.wait_for(lambda: not alive_group(p.pid), "the group to end")
            self.assertLess(time.monotonic() - began, 10)
            self.wait_for(lambda: not run_tests.alive(member), "the child to die")
        finally:
            os.close(fd)

    # a real launcher

    def test_leader_gone_no_exit_code_minus1(self):
        aid = self.new_task("1")
        p = self.launch("1", aid, {"argv": self.argv(self.rec("a"), ["hang"])})
        record = self.record("a", p)
        proc = self.adir("1", aid) / "proc.json"
        self.wait_for(proc.exists, "proc.json", p)
        os.kill(json.loads(proc.read_text())["pid"], signal.SIGKILL)
        began = time.monotonic()
        lines = self.finish(p, timeout=30)
        self.assertLess(time.monotonic() - began, 25)
        self.assert_recorded(lines, "1", aid, "agent-exited", {"code": -1})
        self.assertFalse((self.adir("1", aid) / "exit").exists())
        self.assert_gone(record["pgid"])

    def test_group_stopped_with_session(self):
        aid = self.new_task("1")
        p = self.launch("1", aid, {"argv": self.argv(self.rec("a"), ["hang"])})
        record = self.record("a", p)
        self.rewrite(lambda t: t["1"]["flow"].update(open=[]))
        self.assertEqual(self.finish(p, timeout=20), ["STOPPED"])
        self.assert_gone(record["pgid"])
        self.assertEqual(flowy_actions.group_state(self.adir("1", aid)), "gone")
        self.assertEqual(self.events_of("1"), [])

    def test_second_launch_noop(self):
        aid = self.new_task("1")
        ran, release = self.path("ran"), self.path("release")
        fields = {"argv": self.argv(["append", ran], self.rec("a"), ["wait", release],
                                    ["result", result("branch-ready")])}
        first = self.launch("1", aid, fields)
        self.record("a", first)
        second = self.launch("1", aid, fields)
        self.assertEqual(self.finish(second), ["ALREADY-CLAIMED"])
        release.write_text("x")
        self.assert_recorded(self.finish(first), "1", aid, "branch-ready", {})
        self.assertEqual(ran.read_text(), "run\n")

    def test_group_gone_within_10s(self):
        aid = self.new_task("1")
        child = self.path("grandchild")
        p = self.launch("1", aid, {"argv": self.argv(["ignore-term"], ["grandchild", child], self.rec("a"),
                                                     ["hang"])})
        record = self.record("a", p)
        self.rewrite(lambda t: t["1"]["flow"].update(open=[]))
        began = time.monotonic()
        self.assertEqual(self.finish(p, timeout=20), ["STOPPED"])
        self.assertGreaterEqual(time.monotonic() - began, 4)  # TERM first, KILL 5 seconds later
        self.assertTrue(self.path("grandchild").exists())
        self.assert_gone(record["pgid"])
        self.assertLess(time.monotonic() - began, 10)
        self.wait_for(lambda: not run_tests.alive(int(child.read_text())), "the grandchild to die")

    def test_exit_code_real(self):
        aid = self.new_task("1")
        lines = self.finish(self.launch("1", aid, {"argv": self.argv(["exit", 7])}))
        self.assert_recorded(lines, "1", aid, "agent-exited", {"code": 7})

    def test_timeout_true(self):
        aid = self.new_task("1")
        self.rewrite(lambda t: t["1"]["flow"]["open"][0].update(timeout=2))
        p = self.launch("1", aid, {"argv": self.argv(self.rec("a"), ["hang"])})
        lines = self.finish(p, timeout=30)
        e = self.assert_recorded(lines, "1", aid, "agent-exited")
        self.assertIs(e["data"]["timeout"], True)

    def test_result_rules_oversize_invalid_late(self):
        cases = {
            "oversize": ([["result", result("branch-ready") + " " * 17000], ["exit", 4]],
                         "agent-exited", {"code": 4}),
            "invalid": ([["result", "nonsense"], ["exit", 4]], "agent-exited", {"code": 4}),
            "late": ([["result", result("branch-ready", {"note": "first"})], ["wait-accepted"],
                      ["result", result("branch-ready", {"note": "second"})], ["exit", 0]],
                     "branch-ready", {"note": "first"}),
        }
        running = {}
        for i, (name, (steps, _, _)) in enumerate(cases.items(), 1):
            aid = self.new_task(str(i))
            running[name] = (str(i), aid, self.launch(str(i), aid, {"argv": self.argv(*steps), "grace": 30}))
        for name, (n, aid, p) in running.items():
            with self.subTest(name):
                _, type_, data = cases[name]
                self.assert_recorded(self.finish(p, timeout=40), n, aid, type_, data)


# the helpers of ActionTest are inherited; its tests are not
for _name in [n for n in vars(run_tests.ActionTest) if n.startswith("test_") and n not in vars(FifoTest)]:
    setattr(FifoTest, _name, None)
