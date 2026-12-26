"""The unit boundary guard (tests/unit_guard.py) rejects real subprocesses, network calls and sleeps in fixtures
and test bodies; mocked calls pass; the same code runs for real without the guard (the integration suite).

Each case runs a throwaway test module in a child Python, as `run-parallel --suite unit` does, so this file is an
integration test: it starts processes on purpose."""
import importlib.machinery
import importlib.util
import os
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path

TESTS = Path(__file__).resolve().parent

MODULE = """
import os, socket, subprocess, time, unittest
from unittest import mock

class Case(unittest.TestCase):
{body}
"""

BODIES = {
    "subprocess in a test body": "def test_x(self):\n    subprocess.run(['true'])",
    "Popen in a test body": "def test_x(self):\n    subprocess.Popen(['true'])",
    "os.system in a test body": "def test_x(self):\n    os.system('true')",
    "network in a test body": "def test_x(self):\n    socket.create_connection(('127.0.0.1', 9))",
    "DNS in a test body": "def test_x(self):\n    socket.getaddrinfo('localhost', 80)",
    "sleep in a test body": "def test_x(self):\n    time.sleep(0)",
    "subprocess in setUp": "def setUp(self):\n    subprocess.check_output(['true'])\ndef test_x(self):\n    pass",
    "subprocess in setUpClass": "@classmethod\ndef setUpClass(cls):\n    subprocess.call(['true'])\ndef test_x(self):\n    pass",
    "sleep in a fixture helper": "def helper(self):\n    time.sleep(0)\ndef setUp(self):\n    self.helper()\ndef test_x(self):\n    pass",
}

MOCKED = """def test_x(self):
    with mock.patch.object(subprocess, 'run') as run, mock.patch.object(time, 'sleep') as sleep, \\
            mock.patch.object(socket, 'create_connection') as conn, mock.patch.object(os, 'system') as system:
        subprocess.run(['true']); time.sleep(5); socket.create_connection(('h', 1)); os.system('true')
    self.assertEqual((run.call_count, sleep.call_count, conn.call_count, system.call_count), (1, 1, 1, 1))"""


def load_run_parallel():
    loader = importlib.machinery.SourceFileLoader("run_parallel_guard_under_test", str(TESTS / "run-parallel"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class UnitGuardTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="flowy-unit-guard-test-")
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.guard = self.tmp / "guard"
        self.guard.mkdir()
        (self.guard / "sitecustomize.py").write_bytes((TESTS / "unit_guard.py").read_bytes())

    def module(self, name, body):
        (self.tmp / f"{name}.py").write_text(MODULE.format(body=textwrap.indent(textwrap.dedent(body), "    ")))
        return name

    def run_child(self, name, guarded=True):
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "FLOWY_UNIT_GUARD_FILE")}
        marks = self.tmp / f"{name}.guard"
        if guarded:
            env.update(PYTHONPATH=str(self.guard), FLOWY_UNIT_GUARD_FILE=str(marks))
        proc = subprocess.run([sys.executable, "-m", "unittest", name], cwd=self.tmp, env=env,
                              capture_output=True, text=True, timeout=60)
        return proc, (marks.read_text().split() if marks.exists() else [])

    def test_real_boundaries_are_blocked_in_bodies_and_fixtures(self):
        for label, body in BODIES.items():
            with self.subTest(label):
                proc, marks = self.run_child(self.module("m_" + str(abs(hash(label))), body))
                self.assertNotEqual(proc.returncode, 0, proc.stderr)
                self.assertIn("unit boundary guard blocked", proc.stderr)
                self.assertTrue(marks, "nothing recorded")

    def test_mocked_calls_pass_and_record_nothing(self):
        proc, marks = self.run_child(self.module("mocked", MOCKED))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(marks, [])

    def test_the_same_calls_run_for_real_without_the_guard(self):
        proc, marks = self.run_child(self.module("real", BODIES["subprocess in a test body"]), guarded=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        proc, _ = self.run_child(self.module("real_sleep", BODIES["sleep in a test body"]), guarded=False)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def test_a_worker_that_only_starts_and_tests_is_not_flagged(self):
        """The worker bootstrap (interpreter start, unittest import and discovery) makes no recorded call."""
        proc, marks = self.run_child(self.module("plain", "def test_x(self):\n    self.assertTrue(True)"))
        self.assertEqual((proc.returncode, marks), (0, []), proc.stderr)

    def test_run_one_marks_a_guard_violation_as_error_and_a_clean_module_ok(self):
        rp = load_run_parallel()
        rp.script_store = str(self.tmp)
        self.module("bad", BODIES["subprocess in a test body"])
        self.module("good", MOCKED)
        results = {}
        for name in ("bad", "good"):
            label, result, _, log = rp.run_one(name, str(self.tmp), self.tmp / f"{name}.log", 60,
                                               unit_guard_dir=str(self.guard))
            results[name] = (result, Path(log).read_text())
        self.assertEqual(results["good"][0], rp.OK, results["good"][1])
        self.assertEqual(results["bad"][0], rp.ERROR)
        self.assertIn("UNIT BOUNDARY GUARD VIOLATIONS", results["bad"][1])


if __name__ == "__main__":
    unittest.main()
