"""bin/flowy-state wait --timeout 0 as a real process: its locked record and the end with its parent (ADR 0065).

Own module: test_flowy_state_wait is a unit file and tests/unit_guard.py blocks Popen there."""
import os
import pathlib
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from tests.helpers import BIN

sys.path.insert(0, str(BIN))
import flowy_waiters  # noqa: E402

SCRIPT = str(BIN / "flowy-state")


def until(check, seconds):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        value = check()
        if value:
            return value
        time.sleep(0.05)
    return check()


def gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    try:  # a zombie of ours counts as gone
        done, _ = os.waitpid(pid, os.WNOHANG)
        return done == pid
    except ChildProcessError:
        return False


class WaitProcessTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.fdir = pathlib.Path(self._tmp.name) / "f"
        self.fdir.mkdir()
        self.env = {k: v for k, v in os.environ.items() if not k.startswith(("AGTERM_", "FLOWY_"))}
        subprocess.run([sys.executable, SCRIPT, str(self.fdir), "init", "--title", "Demo"], env=self.env,
                       check=True, capture_output=True)
        self.pids = []
        self.addCleanup(self.kill_all)

    def kill_all(self):
        for pid in self.pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass

    def command(self):
        return f"{shlex.quote(sys.executable)} {shlex.quote(SCRIPT)} {shlex.quote(str(self.fdir))} wait --any --timeout 0"

    def live_pids(self):
        return [w["pid"] for w in flowy_waiters.waiters(self.fdir)]

    def test_unlimited_wait_real_process(self):
        with self.subTest("record while it runs, none after kill -9"):
            proc = subprocess.Popen(self.command(), shell=True, env=self.env, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE)
            self.pids.append(proc.pid)
            pids = until(self.live_pids, 10)
            self.assertTrue(pids, "the running wait has a live record")
            self.assertEqual(len(pids), 1)
            for pid in pids:
                self.pids.append(pid)
            self.assertIsNone(proc.poll(), "an unlimited wait does not end by itself")
            for pid in pids:
                os.kill(pid, signal.SIGKILL)
            proc.wait(timeout=5)
            self.assertEqual(self.live_pids(), [], "a killed waiter does not count, though its file may remain")
        with self.subTest("ends when its parent shell ends"):
            err = self.fdir / "wait.err"
            shell = subprocess.Popen(["sh", "-c", f"{self.command()} 2>{shlex.quote(str(err))} & echo $!; wait"],
                                     env=self.env, stdout=subprocess.PIPE, text=True)
            self.pids.append(shell.pid)
            child = int(shell.stdout.readline())
            self.pids.append(child)
            self.assertEqual(until(self.live_pids, 10), [child])
            os.kill(shell.pid, signal.SIGKILL)
            shell.wait(timeout=5)
            started = time.monotonic()
            self.assertTrue(until(lambda: gone(child), 4), "the wait ended with its parent")
            self.assertLess(time.monotonic() - started, 3)
            self.assertTrue(err.read_text().strip(), "the reason is on stderr")
            self.assertEqual(self.live_pids(), [])


if __name__ == "__main__":
    unittest.main()
