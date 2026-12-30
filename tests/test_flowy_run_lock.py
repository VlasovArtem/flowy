"""`flowy-run integration` (full scope) takes one lock per machine (ADR 0062); no other check waits for it.

The lock file is always a temp path (FLOWY_RUN_LOCK), never the real ~/.cache/flowy/integration.lock, and waits are seconds.
"""
import os
import re
import shlex
import signal
import subprocess
import time
import unittest

from tests.test_flowy_evidence import GateFixture

LIMIT = 30  # a test that waits longer than this hangs


class RunLockTest(GateFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.trace = self.ctl / "trace.log"
        self.lock = self.root / "locks" / "integration.lock"
        self.env.update(FLOWY_RUN_LOCK=str(self.lock), FLOWY_RUN_LOCK_WAIT="20", TMPDIR=str(self.ctl))
        self.env.pop("FLOWY_RUN_LOCKED", None)
        self.write_config({"lint": self.cmd("lint"), "unit": self.unit_cmd(),
                           "integration": {"run": self.cmd("integration"),
                                           "pkgs": self.cmd("integration") + " {pkgs}"}})
        self.procs = []

    def tearDown(self):
        for p in self.procs:
            try:
                os.killpg(p.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
            p.communicate()

    def trace_script(self, hold):
        """integration.sh: note start, hold for `hold` seconds, note end (one line each, appended)."""
        self.script("integration", f"[ $# -gt 0 ] && exit 0  # a scoped run holds nothing\necho start >> {shlex.quote(str(self.trace))}\nsleep {hold}\n"
                                   f"echo end >> {shlex.quote(str(self.trace))}\n")

    def spawn(self, *args, env=None):
        p = subprocess.Popen([str(self.home / "bin" / "flowy-run"), *args], cwd=self.repo, env=env or self.env,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)
        self.procs.append(p)
        return p

    def lines(self):
        return self.trace.read_text().split() if self.trace.exists() else []

    def wait_for(self, condition, what):
        deadline = time.monotonic() + LIMIT
        while not condition():
            self.assertLess(time.monotonic(), deadline, f"timed out waiting for {what}")
            time.sleep(0.05)

    def finish(self, p):
        out, err = p.communicate(timeout=LIMIT)
        return p.returncode, out, err

    def test_two_full_runs_do_not_overlap(self):
        self.trace_script(1)
        a, b = self.spawn("integration"), self.spawn("integration")
        for p in (a, b):
            code, out, err = self.finish(p)
            self.assertEqual(code, 0, out + err)
            self.assertTrue(out.startswith("PASS: integration"), out)
        self.assertEqual(self.lines(), ["start", "end", "start", "end"])

    def test_two_full_unit_runs_do_not_overlap(self):
        self.script("unit", f"echo start >> {shlex.quote(str(self.trace))}\nsleep 1\necho end >> {shlex.quote(str(self.trace))}\n")
        a, b = self.spawn("unit"), self.spawn("unit")
        for p in (a, b):
            code, out, err = self.finish(p)
            self.assertEqual(code, 0, out + err)
            self.assertTrue(out.startswith("PASS: unit"), out)
        self.assertEqual(self.lines(), ["start", "end", "start", "end"])

    def test_waiting_run_keeps_stdout_form_and_says_so_on_stderr(self):
        self.trace_script(2)
        holder = self.spawn("integration")
        self.wait_for(lambda: self.lines() == ["start"], "the holder to start")
        code, out, err = self.finish(self.spawn("integration"))
        self.assertEqual(code, 0, out + err)
        self.assertRegex(out, r"\APASS: integration \(\d+s, 0 pkgs ok\)\n\Z")
        self.assertIn("waiting", err)
        self.assertEqual(self.finish(holder)[0], 0)

    def test_failing_run_after_a_wait_keeps_the_fail_form(self):
        self.trace_script(2)
        holder = self.spawn("integration")
        self.wait_for(lambda: self.lines() == ["start"], "the holder to start")
        self.script("integration", "echo boom; exit 3\n")
        code, out, err = self.finish(self.spawn("integration"))
        self.assertEqual(code, 3, out + err)
        self.assertTrue(out.startswith("FAIL: integration (exit 3, "), out)
        self.assertIn("waiting", err)
        self.finish(holder)

    def test_duration_leaves_out_the_wait(self):
        self.trace_script(3)
        holder = self.spawn("integration")
        self.wait_for(lambda: self.lines() == ["start"], "the holder to start")
        self.script("integration", "true\n")
        begun = time.monotonic()
        code, out, err = self.finish(self.spawn("integration"))
        waited = time.monotonic() - begun
        self.assertEqual(code, 0, out + err)
        self.assertGreater(waited, 1.0, "the run did not wait for the holder")
        seconds = int(re.match(r"PASS: integration \((\d+)s", out).group(1))
        self.assertLessEqual(seconds, 1, out)
        self.finish(holder)

    def test_scoped_unit_lint_runs_never_wait(self):
        self.trace_script(8)
        holder = self.spawn("integration")
        self.wait_for(lambda: self.lines() == ["start"], "the holder to start")
        for args in (("integration", "pkg"), ("unit", "pkg"), ("lint",)):
            begun = time.monotonic()
            code, out, err = self.finish(self.spawn(*args))
            self.assertEqual(code, 0, f"{args}: {out}{err}")
            self.assertLess(time.monotonic() - begun, 6, f"{args} waited for the lock")
            self.assertNotIn("waiting", err)
        self.assertIsNone(holder.poll(), "the holder ended before the other runs")
        # a full unit run is not on the never-wait list: it shares the lock with the full integration holder
        code, out, err = self.finish(self.spawn("unit"))
        self.assertEqual(code, 0, out + err)
        self.assertIn("waiting", err)

    def test_killed_holder_frees_the_lock(self):
        self.trace_script(25)
        holder = self.spawn("integration")
        self.wait_for(lambda: self.lines() == ["start"], "the holder to start")
        os.kill(holder.pid, signal.SIGKILL)  # only flowy-run: its test command (sleep) lives on
        holder.communicate()
        self.script("integration", "true\n")
        begun = time.monotonic()
        code, out, err = self.finish(self.spawn("integration"))
        self.assertEqual(code, 0, out + err)
        self.assertLess(time.monotonic() - begun, 10, "the leftover child kept the lock")
        self.assertNotIn("waiting", err)

    def test_nested_full_run_does_not_hang(self):
        inner = ["env", "-u", "FLOWY_TASK_DIR", str(self.home / "bin" / "flowy-run"), "integration"]
        self.script("integration", f"""if [ -z "$NESTED" ]; then
  export NESTED=1
  {' '.join(shlex.quote(a) for a in inner)} > {shlex.quote(str(self.ctl / 'inner.out'))} 2>&1
  echo "inner $?" >> {shlex.quote(str(self.trace))}
fi
""")
        code, out, err = self.finish(self.spawn("integration"))
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.lines(), ["inner", "0"])
        self.assertTrue((self.ctl / "inner.out").read_text().startswith("PASS: integration"))

    def test_wait_limit_is_respected(self):
        self.trace_script(8)
        holder = self.spawn("integration")
        self.wait_for(lambda: self.lines() == ["start"], "the holder to start")
        self.script("integration", "true\n")
        env = dict(self.env, FLOWY_RUN_LOCK_WAIT="1")
        begun = time.monotonic()
        code, out, err = self.finish(self.spawn("integration", env=env))
        elapsed = time.monotonic() - begun
        self.assertEqual(code, 0, out + err)
        self.assertTrue(out.startswith("PASS: integration"), out)
        self.assertGreaterEqual(elapsed, 1.0)
        self.assertLess(elapsed, 6, "the wait limit was ignored")
        self.assertIn("running anyway", err)
        self.assertIsNone(holder.poll(), "the holder ended before the limit")

    def test_lock_file_that_cannot_be_created_never_fails_the_check(self):
        blocker = self.root / "blocker"
        blocker.write_text("a file, not a folder\n")
        env = dict(self.env, FLOWY_RUN_LOCK=str(blocker / "sub" / "integration.lock"))
        self.script("integration", "true\n")
        code, out, err = self.finish(self.spawn("integration", env=env))
        self.assertEqual(code, 0, out + err)
        self.assertTrue(out.startswith("PASS: integration"), out)
        self.assertIn("without the lock", err)


if __name__ == "__main__":
    unittest.main()
