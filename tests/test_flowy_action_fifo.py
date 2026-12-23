"""The wrapper of flowy-action without a parent: FIFO `go`, launch nonce, SIGHUP, liveness from proc.json (ADR 0033).

The first tests start `_wrap` by hand and play the launcher; the others run a real launcher. They synchronise on
files with a bounded poll (ADR 0025)."""
import json
import os
import pty
import select
import signal
import subprocess
import sys
import textwrap
import threading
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

    def folder(self, nonce="n1"):
        """An action folder as start_wrapper leaves it: the launch nonce and the FIFO."""
        folder = self.tmp / "action"
        folder.mkdir()
        (folder / "nonce").write_text(nonce)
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

    def patch_task(self, n, **fields):
        """As the inherited one, but atomic: a wrapper or launcher may read state.json at any moment."""
        st = self.state()
        st["tasks"].setdefault(n, {"stage": "implementation"}).update(fields)
        tmp = self.dir / "state.json.tmp"
        tmp.write_text(json.dumps(st))
        os.replace(tmp, self.dir / "state.json")

    # the test helpers

    def test_patch_task_is_atomic(self):
        self.patch_task("1", filler="x" * 1_000_000)  # a large file widens the window of a partial write
        started, done = threading.Event(), threading.Event()
        reads, errors = [], []

        def read():
            while not done.is_set():
                try:
                    self.state()
                except (OSError, ValueError) as e:
                    errors.append(repr(e))
                reads.append(1)
                started.set()

        reader = threading.Thread(target=read, daemon=True)
        reader.start()
        try:
            self.assertTrue(started.wait(10), "the reader did not start")
            for i in range(200):
                self.patch_task("1", attempt=i)
        finally:
            done.set()
            reader.join(10)
        self.assertEqual(errors[:3], [], f"{len(errors)} of {len(reads)} reads saw a partial state.json")
        self.assertEqual(self.state()["tasks"]["1"]["attempt"], 199)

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
        folder, ran = self.folder("right"), self.path("ran")
        p = self.wrapper(folder, "right", sys.executable, "-c", TOUCH, str(ran))
        self.wait_for((folder / "proc.json").exists, "proc.json")
        before = (folder / "proc.json").read_bytes()
        # a late wrapper of an abandoned launch: it ends at once, without touching proc.json or the FIFO
        late = self.wrapper(folder, "stale", sys.executable, "-c", TOUCH, str(ran))
        self.ends(late)
        self.assertEqual(late.returncode, 0)
        self.assertEqual((folder / "proc.json").read_bytes(), before)
        # it did not take the go meant for the wrapper of this launch
        fd = os.open(folder / "go", os.O_WRONLY | os.O_NONBLOCK)
        try:
            os.write(fd, b"go right\n")
            self.wait_for(ran.exists, "the agent of the right wrapper")
            self.assertEqual((folder / "proc.json").read_bytes(), before)
        finally:
            os.close(fd)
        self.ends(p)

    def test_wrapper_without_nonce_file(self):
        folder, ran = self.folder(), self.path("ran")
        (folder / "nonce").unlink()
        p = self.wrapper(folder, "n1", sys.executable, "-c", TOUCH, str(ran))
        self.ends(p)
        self.assertFalse((folder / "proc.json").exists())
        self.assertFalse(ran.exists())

    def test_wrapper_no_writer_stops_group(self):
        folder, ran = self.folder(), self.path("ran")
        began = time.monotonic()
        p = self.wrapper(folder, "n1", sys.executable, "-c", TOUCH, str(ran), env={"FLOWY_ACTION_FIFO_WAIT": "1"})
        self.wait_for((folder / "proc.json").exists, "proc.json")
        self.assertEqual(json.loads((folder / "proc.json").read_text())["nonce"], "n1")
        self.ends(p)
        elapsed = time.monotonic() - began
        self.assertEqual(p.returncode, 0, p.stderr.read())
        self.assertGreaterEqual(elapsed, 1, "it waited the configured second")
        self.assertLess(elapsed, 15)
        self.assertFalse(ran.exists())
        self.wait_for(lambda: not alive_group(p.pid), "the group to end")

    def stops_on(self, sig):
        folder, child = self.folder(), self.path("child")
        p = self.wrapper(folder, "n1", sys.executable, "-c", SLEEPER, str(child))
        fd = self.send(folder, "go n1\n")
        try:
            self.wait_for(lambda: child.exists() and child.read_text(), "the child to start")  # not only created
            member = int(child.read_text())
            os.kill(p.pid, sig)
            began = time.monotonic()
            self.ends(p)  # reaped: an unreaped zombie leader keeps its group alive on Linux
            self.wait_for(lambda: not alive_group(p.pid), "the group to end")
            self.assertLess(time.monotonic() - began, 10)
            self.wait_for(lambda: not run_tests.alive(member), "the child to die")
        finally:
            os.close(fd)

    def test_wrapper_sighup_stops_group(self):
        self.stops_on(signal.SIGHUP)

    def test_wrapper_sigint_stops_group(self):
        self.stops_on(signal.SIGINT)

    def test_wrapper_sigquit_stops_group(self):
        self.stops_on(signal.SIGQUIT)

    def test_wrapper_non_leader_on_a_pty(self):
        """A wrapper in the group of its parent, with a pty as stdin: it leads a new group, makes it the
        foreground group of the terminal, and the agent reads the terminal without being stopped."""
        folder, seen, status = self.folder(), self.path("seen"), self.path("status")
        agent = ("import os, sys\n"
                 "line = sys.stdin.readline()\n"
                 "open(sys.argv[1], 'w').write(f'{os.getpgrp()} {os.isatty(0)} {line.strip()}')\n"
                 "import time; time.sleep(60)\n")
        parent = textwrap.dedent("""\
            import fcntl, subprocess, sys, termios
            fcntl.ioctl(0, termios.TIOCSCTTY, 0)  # the pty is our terminal and our group its foreground
            p = subprocess.Popen([sys.executable, "-I", sys.argv[1], "_wrap", *sys.argv[2:]])
            open(sys.argv[2] + "/status", "w").write(str(p.wait()))
            """)
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        try:
            leader = subprocess.Popen([sys.executable, "-c", parent, ACTION, str(folder), "n1", sys.executable,
                                       "-c", agent, str(seen)], stdin=slave, stdout=subprocess.DEVNULL,
                                      stderr=subprocess.DEVNULL, env=self.env, start_new_session=True)
        finally:
            os.close(slave)
        self.pgids.add(leader.pid)
        groups = [leader.pid]  # KILL: a stopped group does not act on TERM

        def stop():
            for pgid in groups:
                try:
                    os.killpg(pgid, signal.SIGKILL)
                except OSError:
                    pass
            leader.wait()
        self.addCleanup(stop)
        fd = self.send(folder, "go n1\n")
        try:
            wrapper = json.loads((folder / "proc.json").read_text())["pid"]
            self.assertNotEqual(wrapper, leader.pid, "the wrapper is not a group leader at its start")
            self.pgids.add(wrapper)
            groups.append(wrapper)
            os.write(master, b"hello\n")
            self.wait_for(seen.exists, "the agent to read the terminal")
            self.wait_for(lambda: seen.read_text().endswith("hello"), "the line")
            self.assertEqual(seen.read_text(), f"{wrapper} True hello")  # its group is the wrapper's, a tty
        finally:
            os.close(fd)
        self.wait_for(lambda: leader.poll() is not None, "the parent to end")
        self.assertEqual(leader.returncode, 0, "stopping the group did not reach the group of the parent")
        self.wait_for(lambda: not alive_group(wrapper), "the group to end")

    # the capture: a wrapper with a pty as stdin (an agterm session) relays the command's output to output.log

    def task_folder(self, nonce="n1"):
        """An action folder below a task's .run, so that the wrapper finds the tick.log of the task."""
        folder = self.dir / "tasks" / "1" / ".run" / "actions" / "a1"
        folder.mkdir(parents=True)
        (folder / "nonce").write_text(nonce)
        os.mkfifo(folder / "go")
        return folder

    def pty_wrapper(self, folder, nonce, *command, to_tty=False):
        """A wrapper that leads its own session and has a pty slave as stdin; returns it, the launcher end of the
        FIFO is `send`."""
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        try:
            p = subprocess.Popen([sys.executable, "-I", ACTION, "_wrap", str(folder), nonce, *command], stdin=slave,
                                 stdout=slave if to_tty else subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                 env=self.env, start_new_session=True)
        finally:
            os.close(slave)
        p.master = master
        self.pgids.add(p.pid)

        def stop():
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except OSError:
                pass
            p.wait()
        self.addCleanup(stop)
        return p

    def log_has(self, folder, text):
        path = folder / "output.log"
        return lambda: path.is_file() and text in path.read_text(errors="replace")

    def test_command_keeps_tty(self):
        folder = self.task_folder()
        p = self.pty_wrapper(folder, "n1", sys.executable, "-c",
                             "import sys;print(sys.stdout.isatty(), sys.stdin.isatty())")
        fd = self.send(folder, "go n1\n")
        try:
            self.wait_for((folder / "exit").exists, "the exit file")
            self.assertEqual((folder / "exit").read_text().strip(), "0")
            self.wait_for(self.log_has(folder, "True True"), "the tty answer in output.log")
        finally:
            os.close(fd)
        self.ends(p)

    def test_exit_code_through_relay(self):
        folder = self.task_folder()
        p = self.pty_wrapper(folder, "n1", "sh", "-c", "echo x; exit 7")
        fd = self.send(folder, "go n1\n")
        try:
            self.wait_for((folder / "exit").exists, "the exit file")
            self.assertEqual((folder / "exit").read_text().strip(), "7")
            self.wait_for(self.log_has(folder, "x"), "the output in output.log")
        finally:
            os.close(fd)
        self.ends(p)

    def test_unwritable_log_action_runs(self):
        folder, ran = self.task_folder(), self.path("ran")
        (folder / "output.log").mkdir()  # cannot be opened as a file
        p = self.pty_wrapper(folder, "n1", sys.executable, "-c", TOUCH, str(ran))
        fd = self.send(folder, "go n1\n")
        try:
            self.wait_for(ran.exists, "the command to run without a log")
            self.wait_for((folder / "exit").exists, "the exit file")
            self.assertEqual((folder / "exit").read_text().strip(), "0")
        finally:
            os.close(fd)
        self.ends(p)
        tick = (self.dir / "tasks" / "1" / ".run" / "tick.log").read_text().splitlines()
        self.assertEqual(len([line for line in tick if "output.log" in line]), 1, tick)

    def test_output_reaches_the_terminal(self):
        folder = self.task_folder()
        p = self.pty_wrapper(folder, "n1", "sh", "-c", "echo to-term", to_tty=True)
        fd = self.send(folder, "go n1\n")
        try:
            self.wait_for((folder / "exit").exists, "the exit file")
            got = b""
            end = time.monotonic() + 5
            while b"to-term" not in got and time.monotonic() < end:
                if select.select([p.master], [], [], 0.1)[0]:
                    got += os.read(p.master, 4096)
            self.assertIn(b"to-term", got)
            self.wait_for(self.log_has(folder, "to-term"), "the output in output.log")
        finally:
            os.close(fd)
        self.ends(p)

    def test_ctrl_c_interrupts_a_cooked_command(self):
        folder, ready = self.task_folder(), self.path("ready")
        code = "import time,sys;open(sys.argv[1],'w').close();time.sleep(60)"
        p = self.pty_wrapper(folder, "n1", sys.executable, "-c", code, str(ready))
        fd = self.send(folder, "go n1\n")
        try:
            self.wait_for(ready.exists, "the command")
            os.write(p.master, b"\x03")
            self.wait_for((folder / "exit").exists, "the command to stop on Ctrl-C")
            self.assertNotEqual((folder / "exit").read_text().strip(), "0")
        finally:
            os.close(fd)
        self.ends(p)

    def test_large_paste_does_not_stall_output(self):
        folder, done = self.task_folder(), self.path("done")
        code = ("import sys,tty,time;tty.setraw(0);sys.stdout.write('A'*300000);sys.stdout.flush();"
                "n=0\nwhile n<400000: n+=len(sys.stdin.buffer.read1(65536))\nopen(sys.argv[1],'w').close()")
        p = self.pty_wrapper(folder, "n1", sys.executable, "-c", code, str(done))
        fd = self.send(folder, "go n1\n")
        try:
            def feed():
                os.set_blocking(p.master, False)
                data, sent = b"x" * 400000, 0
                end = time.monotonic() + 20
                while sent < len(data) and time.monotonic() < end:
                    select.select([], [p.master], [], 0.1)
                    try:
                        sent += os.write(p.master, data[sent:sent + 65536])
                    except BlockingIOError:
                        pass
                return sent == len(data)
            self.wait_for(lambda: (folder / "output.log").exists() and (folder / "output.log").stat().st_size >= 300000,
                          "the output, which the command writes before it reads")  # and the relay is in raw mode
            threading.Thread(target=feed, daemon=True).start()
            self.wait_for(done.exists, "the command to read the whole paste")
            self.wait_for((folder / "exit").exists, "the exit file")
        finally:
            os.close(fd)
        self.ends(p)

    def test_fifo_output_log_falls_back(self):
        folder, ran = self.task_folder(), self.path("ran")
        os.mkfifo(folder / "output.log")
        p = self.pty_wrapper(folder, "n1", sys.executable, "-c", TOUCH, str(ran))
        fd = self.send(folder, "go n1\n")
        try:
            self.wait_for(ran.exists, "the command to run without a log")
            self.wait_for((folder / "exit").exists, "the exit file")
        finally:
            os.close(fd)
        self.ends(p)
        tick = (self.dir / "tasks" / "1" / ".run" / "tick.log").read_text()
        self.assertIn("output.log", tick)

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
                         "agent-exited",
                         {"code": 4, "rejected": "result: not a regular file of at most 16384 bytes"}),
            "invalid": ([["result", "nonsense"], ["exit", 4]], "agent-exited",
                        {"code": 4, "rejected": "result: not JSON"}),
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
