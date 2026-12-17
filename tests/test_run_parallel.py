"""Tests for tests/run-parallel (ADR 0022): runner behaviour against stub test packages."""
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RUNNER = ROOT / "tests" / "run-parallel"

PASSING = "import unittest\nclass T(unittest.TestCase):\n    def test_ok(self):\n        self.assertTrue(True)\n"


def wait_for(predicate, timeout=20.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


def pid_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class RunParallelTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.pkg = self.tmp / "pkg"
        self.pkg.mkdir()
        (self.pkg / "__init__.py").write_text("")
        self.logs = self.tmp / "logs"

    def module(self, name, body):
        (self.pkg / name).write_text(body)

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items() if k != "GITHUB_ACTIONS"}
        env.update(extra)
        return env

    def args(self, *extra):
        return [str(RUNNER), "--tests-dir", str(self.pkg), "--log-dir", str(self.logs), *extra]

    def run_runner(self, *extra, env=None):
        return subprocess.run(
            self.args(*extra), capture_output=True, text=True, timeout=60, env=env or self.env()
        )

    def test_all_ok(self):
        self.module("test_a.py", PASSING)
        self.module("test_b.py", PASSING)
        r = self.run_runner("-j", "2")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for mod in ("pkg.test_a", "pkg.test_b"):
            lines = [ln for ln in r.stdout.splitlines() if ln.startswith(mod + " ")]
            self.assertEqual(len(lines), 1, r.stdout)
            self.assertRegex(lines[0], r"^%s OK \d+\.\d+s$" % mod.replace(".", r"\."))
        self.assertTrue((self.logs / "test_a.log").is_file())
        self.assertTrue((self.logs / "test_b.log").is_file())

    def test_fail(self):
        self.module(
            "test_a.py",
            "import unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.assertEqual(1, 2)\n",
        )
        r = self.run_runner()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertRegex(r.stdout, r"pkg\.test_a FAIL ")
        self.assertIn(str(self.logs / "test_a.log"), r.stdout)
        self.assertIn("AssertionError", r.stdout)

    def test_import_error_is_error(self):
        self.module("test_a.py", "import no_such_module_xyz\n" + PASSING)
        r = self.run_runner()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertRegex(r.stdout, r"pkg\.test_a ERROR ")

    def test_no_tests_is_error(self):
        self.module("test_a.py", "import unittest\n")
        r = self.run_runner()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertRegex(r.stdout, r"pkg\.test_a ERROR ")

    def test_crash_is_error(self):
        self.module(
            "test_a.py",
            "import os, unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        os._exit(3)\n",
        )
        r = self.run_runner()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertRegex(r.stdout, r"pkg\.test_a ERROR ")

    def test_timeout(self):
        self.module(
            "test_a.py",
            "import time, unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        time.sleep(60)\n",
        )
        start = time.monotonic()
        r = self.run_runner("--timeout", "2")
        self.assertLess(time.monotonic() - start, 10)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertRegex(r.stdout, r"pkg\.test_a TIMEOUT ")

    def test_bad_options(self):
        self.module("test_a.py", PASSING)
        a_file = self.tmp / "afile"
        a_file.write_text("x")
        cases = [
            ["-j", "0"],
            ["-j", "-1"],
            ["-j", "x"],
            ["--timeout", "0"],
            ["--timeout", "nan"],
            ["--budget", "-1"],
        ]
        for extra in cases:
            with self.subTest(extra=extra):
                r = self.run_runner(*extra)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn("usage", r.stderr.lower())
        with self.subTest(extra="log-dir is a file"):
            r = subprocess.run(
                [str(RUNNER), "--tests-dir", str(self.pkg), "--log-dir", str(a_file)],
                capture_output=True, text=True, timeout=60, env=self.env(),
            )
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("usage", r.stderr.lower())

    def test_no_test_files(self):
        r = self.run_runner()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)

    def test_discovers_discover_pattern(self):
        self.module("test_a.py", PASSING)
        self.module("testb.py", PASSING)
        self.module("helper.py", "raise RuntimeError('helper must not run')\n")
        r = self.run_runner()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("pkg.test_a OK", r.stdout)
        self.assertIn("pkg.testb OK", r.stdout)
        self.assertNotIn("helper", r.stdout)

    def test_sigterm_kills_children(self):
        pidfile = self.tmp / "child.pid"
        self.module(
            "test_a.py",
            "import os, time, unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_x(self):\n"
            "        open(%r + '.tmp', 'w').write(str(os.getpid()))\n"
            "        os.rename(%r + '.tmp', %r)\n"
            "        time.sleep(60)\n" % (str(pidfile), str(pidfile), str(pidfile)),
        )
        p = subprocess.Popen(self.args(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=self.env())
        self.addCleanup(p.kill)
        self.addCleanup(p.stdout.close)
        self.assertTrue(wait_for(pidfile.exists), "child never started")
        pid = int(pidfile.read_text())
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=30), 143)
        self.assertTrue(wait_for(lambda: not pid_alive(pid), 5), "child still alive")

    def test_skip_fails(self):
        self.module(
            "test_a.py",
            "import unittest\nclass T(unittest.TestCase):\n    @unittest.skip('no')\n    def test_x(self):\n        pass\n"
            "    def test_y(self):\n        pass\n",
        )
        r = self.run_runner()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertRegex(r.stdout, r"pkg\.test_a SKIP ")

    def test_fail_with_skip_is_fail(self):
        self.module(
            "test_a.py",
            "import unittest\nclass T(unittest.TestCase):\n    @unittest.skip('no')\n    def test_x(self):\n        pass\n"
            "    def test_y(self):\n        self.fail('boom')\n",
        )
        r = self.run_runner()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertRegex(r.stdout, r"pkg\.test_a FAIL ")

    def test_over_budget_warns(self):
        self.module("test_a.py", PASSING)
        with self.subTest(ci=False):
            r = self.run_runner("--budget", "0")
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertRegex(r.stdout, r"WARN pkg\.test_a over budget: ")
            self.assertNotIn("::warning::", r.stdout)
        with self.subTest(ci=True):
            r = self.run_runner("--budget", "0", env=self.env(GITHUB_ACTIONS="true"))
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertRegex(r.stdout, r"::warning::pkg\.test_a took ")

    def test_runner_is_executable(self):
        self.assertTrue(os.access(RUNNER, os.X_OK))

    def test_adr_0022_listed(self):
        adr = (ROOT / "docs" / "adr" / "0022-test-writing-rules.md").read_text()
        self.assertIn("Status: Accepted", adr)
        for n in range(1, 7):
            self.assertRegex(adr, r"(?m)^%d\. " % n)
        readme = (ROOT / "docs" / "adr" / "README.md").read_text()
        self.assertIn(
            "| [0022](0022-test-writing-rules.md) | Write tests that run fast, alone and in parallel | Accepted | quality |",
            readme,
        )


if __name__ == "__main__":
    unittest.main()
