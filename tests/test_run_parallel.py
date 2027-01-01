"""Tests for tests/run-parallel (ADR 0025): runner behaviour against stub test packages."""
import ast
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
RUNNER = ROOT / "tests" / "run-parallel"

BOARD_FILES = ("test_board_screens", "test_board_start", "test_board_phone", "test_board_cleanup")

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

    def test_partitions_together_run_every_file_once_and_each_fails_alone(self):
        for name in "abcde":
            self.module("test_%s.py" % name, PASSING)
        seen = []
        for i in (1, 2, 3):
            r = self.run_runner("--partition", "%d/3" % i)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            seen += [ln.split()[0] for ln in r.stdout.splitlines() if ln.startswith("pkg.") and " OK " in ln]
        self.assertEqual(sorted(seen), ["pkg.test_%s" % c for c in "abcde"])
        self.module("test_c.py", "import unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.fail('boom')\n")
        codes = [self.run_runner("--partition", "%d/3" % i).returncode for i in (1, 2, 3)]
        self.assertEqual(sorted(codes), [0, 0, 1])

    def test_bad_partition_is_rejected(self):
        self.module("test_a.py", PASSING)
        for bad in ("0/2", "3/2", "a", "1/0"):
            with self.subTest(bad=bad):
                self.assertEqual(self.run_runner("--partition", bad).returncode, 2)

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
        lines = r.stdout.splitlines()
        idx = next(i for i, ln in enumerate(lines) if ln.startswith("summary:"))
        self.assertEqual(len(lines), idx + 2, r.stdout)
        failed = lines[idx + 1]
        self.assertRegex(failed, r"^failed: pkg\.test_a \(FAIL\) log: ")
        self.assertIn(str(self.logs / "test_a.log"), failed)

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

    def sleeper_module(self, pidfile):
        """Stub test that records its own and a same-group grandchild's pid, then sleeps."""
        self.module(
            "test_a.py",
            "import os, subprocess, sys, time, unittest\n"
            "class T(unittest.TestCase):\n"
            "    def test_x(self):\n"
            "        g = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])\n"
            "        open(%r + '.tmp', 'w').write('%%d %%d' %% (os.getpid(), g.pid))\n"
            "        os.rename(%r + '.tmp', %r)\n"
            "        time.sleep(60)\n" % (str(pidfile), str(pidfile), str(pidfile)),
        )

    def test_timeout(self):
        pidfile = self.tmp / "child.pid"
        self.sleeper_module(pidfile)
        start = time.monotonic()
        r = self.run_runner("--timeout", "3")
        self.assertLess(time.monotonic() - start, 15)
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertRegex(r.stdout, r"pkg\.test_a TIMEOUT ")
        pids = [int(x) for x in pidfile.read_text().split()]
        self.assertEqual(len(pids), 2)
        for pid in pids:
            self.assertTrue(wait_for(lambda: not pid_alive(pid), 5), "pid %d still alive" % pid)

    def test_passing_test_printing_fake_summary_is_ok(self):
        self.module(
            "test_a.py",
            "import sys, unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n"
            "        sys.stderr.write('Ran 9 tests in 0.0s\\n\\nFAILED (failures=1)\\n')\n",
        )
        r = self.run_runner()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertRegex(r.stdout, r"pkg\.test_a OK ")

    def test_unwritable_log_is_error_and_loop_continues(self):
        self.module("test_a.py", PASSING)
        self.module("test_b.py", PASSING)
        self.logs.mkdir()
        (self.logs / "test_a.log").mkdir()
        r = self.run_runner()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"pkg\.test_a ERROR ")
        self.assertRegex(r.stdout, r"pkg\.test_b OK ")
        self.assertIn("summary:", r.stdout)

    def test_color_env_does_not_break_classification(self):
        self.module("test_a.py", PASSING)
        r = self.run_runner(env=self.env(FORCE_COLOR="1", PYTHON_COLORS="1"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"pkg\.test_a OK ")

    def test_classify_zero_tests_is_error(self):
        import importlib.machinery, importlib.util
        loader = importlib.machinery.SourceFileLoader("run_parallel_mod", str(RUNNER))
        spec = importlib.util.spec_from_loader("run_parallel_mod", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        self.assertEqual(mod.classify("Ran 0 tests in 0.000s\n\nOK\n", 0), "ERROR")
        self.assertEqual(mod.classify("Ran 1 test in 0.000s\n\nOK\n", 0), "OK")
        self.assertEqual(mod.classify("Ran 2 tests in 0.0s\n\nOK (skipped=1)\n", 0), "SKIP")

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
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("no test files selected", r.stderr)

    def test_discovers_discover_pattern(self):
        self.module("test_a.py", PASSING)
        self.module("testb.py", PASSING)
        self.module("helper.py", "raise RuntimeError('helper must not run')\n")
        r = self.run_runner()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("pkg.test_a OK", r.stdout)
        self.assertIn("pkg.testb OK", r.stdout)
        self.assertNotIn("helper", r.stdout)

    def test_scheduling_orders_every_supplied_fixture(self):
        import importlib.machinery, importlib.util
        loader = importlib.machinery.SourceFileLoader("run_parallel_rank", str(RUNNER))
        spec = importlib.util.spec_from_loader("run_parallel_rank", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        ranked = [s for s in mod.SLOW_FIRST if s not in mod.SHARDS]  # a stub has too few tests to split
        self.assertGreaterEqual(len(ranked), 3)
        present = [ranked[2], ranked[0]]  # ranked[1] stays absent; creation order != rank order
        unknown = ["test_b_unknown", "test_a_unknown", "testalpha"]  # incl. a non-underscore name
        # Membership is decided before this function. Scheduling itself must
        # retain every supplied fixture, including files outside SLOW_FIRST.
        started = [p.stem for p in mod.order_files([Path(s + ".py") for s in present + sorted(unknown)])]
        expected = [ranked[0], ranked[2], "test_a_unknown", "test_b_unknown", "testalpha"]
        self.assertEqual(started, expected)
        self.assertEqual(len(started), len(set(started)))
        files = [Path(s + ".py") for s in ("test_a", ranked[1], ranked[0])]
        self.assertEqual([f.stem for f in mod.order_files(files)], [ranked[0], ranked[1], "test_a"])
        # Formerly budget excluded files (sharded ones too) still rank first.
        moved = [n for n in ("test_flowy_tick", "test_flowy_tick_needs", "test_flowy_tick_requests",
                             "test_flowy_tick_schedule", "test_board_screens", "test_board_start",
                             "test_flowy_pr_round", "test_board_actions", "test_flowy_cleanup")]
        self.assertTrue(moved)
        shuffled = [Path("test_a.py")] + [Path(n + ".py") for n in reversed(moved)]
        order = [f.stem for f in mod.order_files(shuffled)]
        self.assertEqual(order[-1], "test_a", order)
        self.assertEqual(order[:-1], sorted(moved, key=mod.SLOW_FIRST.index), order)

    def test_suite_inventories_are_disjoint_and_cover_discovery(self):
        import importlib.machinery, importlib.util
        loader = importlib.machinery.SourceFileLoader("run_parallel_names", str(RUNNER))
        spec = importlib.util.spec_from_loader("run_parallel_names", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        discovered = {p.stem for p in (ROOT / "tests").glob("test*.py")}
        self.assertEqual(set(mod.SUITES), {"unit", "integration"})
        self.assertEqual(mod.UNIT_FILES | mod.INTEGRATION_FILES, discovered)
        self.assertEqual(mod.UNIT_FILES & mod.INTEGRATION_FILES, set(mod.MIXED_UNIT_TESTS))
        self.assertEqual(len(mod.SLOW_FIRST), len(set(mod.SLOW_FIRST)))
        self.assertEqual(set(mod.SLOW_FIRST) - discovered, set())
        self.assertEqual(set(mod.SHARDS) - discovered, set())

    def test_suites_named_targeting_and_all_equivalence(self):
        self.module("test_flowy_schedule.py", PASSING)
        self.module("test_flowy_state_completion.py", PASSING)
        unit = self.run_runner("--suite", "unit")
        self.assertEqual(unit.returncode, 0, unit.stdout + unit.stderr)
        self.assertIn("pkg.test_flowy_schedule OK", unit.stdout)
        self.assertNotIn("test_flowy_state_completion", unit.stdout)
        integration = self.run_runner("--suite", "integration", "test_flowy_state_completion")
        self.assertEqual(integration.returncode, 0, integration.stdout + integration.stderr)
        self.assertIn("summary: OK=1", integration.stdout)
        rejected = self.run_runner("--suite", "unit", "test_flowy_state_completion")
        self.assertEqual(rejected.returncode, 2, rejected.stdout)
        self.assertIn("outside unit suite", rejected.stderr)

        implicit = self.run_runner("-j", "2")
        all_files = self.run_runner("--all", "-j", "2")
        self.assertEqual(implicit.returncode, 0, implicit.stdout + implicit.stderr)
        self.assertEqual(all_files.returncode, 0, all_files.stdout + all_files.stderr)
        def ran(text):
            return sorted(line.split()[0] for line in text.splitlines() if line.startswith("pkg."))
        self.assertEqual(ran(implicit.stdout), ran(all_files.stdout))
        self.assertEqual(ran(implicit.stdout), ["pkg.test_flowy_schedule", "pkg.test_flowy_state_completion"])

    def test_board_files_have_disjoint_shards_covering_every_case(self):
        import importlib.machinery, importlib.util
        loader = importlib.machinery.SourceFileLoader("run_parallel_board", str(RUNNER))
        spec = importlib.util.spec_from_loader("run_parallel_board", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        for stem in BOARD_FILES:
            with self.subTest(stem=stem):
                shard_count = mod.SHARDS.get(stem, 1)
                tests = list(mod.flatten(unittest.defaultTestLoader.loadTestsFromName("tests." + stem)))
                ids = [t.id() for t in tests]
                slices = [[t.id() for t in tests[k - 1::shard_count]] for k in range(1, shard_count + 1)]
                every = [i for sl in slices for i in sl]
                self.assertEqual(len(every), len(set(every)))
                self.assertEqual(sorted(every), sorted(ids))

    def test_sigterm_kills_children(self):
        pidfile = self.tmp / "child.pid"
        self.sleeper_module(pidfile)
        p = subprocess.Popen(self.args(), stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=self.env())
        self.addCleanup(p.kill)
        self.addCleanup(p.stdout.close)
        self.assertTrue(wait_for(pidfile.exists), "child never started")
        pids = [int(x) for x in pidfile.read_text().split()]
        self.assertEqual(len(pids), 2)
        p.send_signal(signal.SIGTERM)
        self.assertEqual(p.wait(timeout=30), 143)
        for pid in pids:
            self.assertTrue(wait_for(lambda: not pid_alive(pid), 5), "pid %d still alive" % pid)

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

    def test_over_budget_fails(self):
        self.module("test_a.py", PASSING)
        with self.subTest(ci=False):
            r = self.run_runner("--budget", "0")
            self.assertEqual(r.returncode, 0, r.stdout)
            self.assertRegex(r.stdout, r"WARN pkg\.test_a over budget")
            self.assertNotIn("::error::", r.stdout)
            self.assertNotIn("failed:", r.stdout)
        with self.subTest(ci=True):
            r = self.run_runner("--budget", "0", env=self.env(GITHUB_ACTIONS="true"))
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertRegex(r.stdout, r"::error::pkg\.test_a took ")
            self.assertIn("failed: pkg.test_a (over budget)", r.stdout)
            self.assertRegex(r.stdout, r"summary:.*over_budget=1")
        with self.subTest(ci=False, failing=True):
            self.module("test_b.py", "import unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.fail('boom')\n")
            r = self.run_runner("--budget", "0")
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertRegex(r.stdout, r"failed: .*pkg\.test_b")
            self.assertNotRegex(r.stdout, r"failed: .*pkg\.test_a")
            self.assertRegex(r.stdout, r"WARN pkg\.test_a over budget")

    def test_json_holds_results_and_seconds(self):
        pkg = self.tmp / "tests"
        pkg.mkdir()
        (pkg / "__init__.py").write_text("")
        (pkg / "test_a.py").write_text(PASSING)
        (pkg / "test_b.py").write_text(
            "import unittest\nclass T(unittest.TestCase):\n    def test_x(self):\n        self.fail('boom')\n")
        base = [str(RUNNER), "--tests-dir", str(pkg), "--log-dir", str(self.tmp / "l1")]
        plain = subprocess.run(base, capture_output=True, text=True, timeout=60, env=self.env())
        out = self.tmp / "out.json"
        r = subprocess.run(base + ["--json", str(out)], capture_output=True, text=True, timeout=60, env=self.env())
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(plain.returncode, 1)
        strip = lambda t: [ln for ln in t.splitlines()
                           if not re.match(r"(logs:|failed:| )|.* (OK|FAIL) |Ran \d+ tests? in ", ln)]
        self.assertEqual(strip(r.stdout), strip(plain.stdout))
        self.assertTrue(out.exists(), "no JSON written")
        data = json.loads(out.read_text())
        self.assertEqual(data["source"], "run")
        self.assertRegex(data["date"], r"^\d{4}-\d\d-\d\d$")
        self.assertEqual(data["results"], {"tests.test_a": "OK", "tests.test_b": "FAIL"})
        self.assertEqual(sorted(data["seconds"]), ["tests.test_a", "tests.test_b"])
        self.assertTrue(all(isinstance(v, float) for v in data["seconds"].values()))
        self.assertEqual(data["over_budget"], [])
        log = self.tmp / "job.log"
        log.write_text(r.stdout)
        out2 = self.tmp / "out2.json"
        r2 = subprocess.run([str(RUNNER), "--from-log", str(log), "--json", str(out2)],
                            capture_output=True, text=True, timeout=60, env=self.env())
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        data2 = json.loads(out2.read_text())
        self.assertEqual(data2["source"], "log")
        self.assertEqual(data2["results"], data["results"])
        # an unwritable FILE fails an otherwise passing run; a tiny budget fills over_budget
        (pkg / "test_b.py").write_text(PASSING)
        r3 = subprocess.run(base + ["--json", str(self.tmp / "missing" / "x.json")],
                            capture_output=True, text=True, timeout=60, env=self.env())
        self.assertEqual(r3.returncode, 1, r3.stdout + r3.stderr)
        self.assertTrue(r3.stderr.strip())
        out4 = self.tmp / "out4.json"
        r4 = subprocess.run(base + ["--budget", "0", "--json", str(out4)],
                            capture_output=True, text=True, timeout=60, env=self.env())
        self.assertEqual(r4.returncode, 0, r4.stdout + r4.stderr)
        d4 = json.loads(out4.read_text())
        self.assertEqual(sorted(d4["over_budget"]), ["tests.test_a", "tests.test_b"])
        self.assertEqual(set(d4["results"].values()), {"OK"})

    def test_budget_for(self):
        import importlib.machinery, importlib.util
        loader = importlib.machinery.SourceFileLoader("run_parallel_budget", str(RUNNER))
        spec = importlib.util.spec_from_loader("run_parallel_budget", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        self.assertEqual(mod.DEFAULT_BUDGET, 90.0)
        for stem in mod.BUDGET_OVERRIDES:
            self.assertTrue((ROOT / "tests" / (stem + ".py")).is_file(), stem)
        cases = (
            ("pkg.test_a", False, 90.0),
            ("pkg.test_a", True, 135.0),
            ("pkg.test_a[2/4]", False, 90.0),
            ("pkg.test_slow", False, 200.0),
            ("pkg.test_slow[1/2]", True, 200.0),
        )
        with mock.patch.object(mod, "BUDGET_OVERRIDES", {"test_slow": 200.0}), \
                mock.patch.object(mod, "CI_BUDGET_FACTOR", 1.5):
            for label, in_ci, want in cases:
                with self.subTest(label=label, ci=in_ci):
                    self.assertEqual(mod.budget_for(label, 90, in_ci), want)

    def test_within_budget_passes(self):
        self.module("test_a.py", PASSING)
        r = self.run_runner()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("over budget", r.stdout)
        self.assertNotIn("over_budget=", r.stdout)
        h = self.run_runner("--help")
        self.assertIn("fail a file or shard over this many seconds", " ".join(h.stdout.split()))

    def test_default_jobs(self):
        import importlib.machinery, importlib.util
        loader = importlib.machinery.SourceFileLoader("run_parallel_jobs", str(RUNNER))
        spec = importlib.util.spec_from_loader("run_parallel_jobs", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        local = ((1, 2), (2, 2), (4, 3), (8, 7), (11, 10), (64, 16), (None, 2))
        ci = ((1, 2), (4, 8), (8, 16), (11, 16), (64, 16), (None, 2))
        for in_ci, cases in ((False, local), (True, ci)):
            for cpus, jobs in cases:
                with self.subTest(ci=in_ci, cpus=cpus), mock.patch.object(
                    mod.os, "cpu_count", return_value=cpus
                ), mock.patch.dict(os.environ):
                    os.environ.pop("GITHUB_ACTIONS", None)
                    if in_ci:
                        os.environ["GITHUB_ACTIONS"] = "true"
                    self.assertEqual(mod.default_jobs(), jobs)

    def test_default_run_includes_the_full_discovery(self):
        import importlib.machinery, importlib.util
        loader = importlib.machinery.SourceFileLoader("run_parallel_default", str(RUNNER))
        spec = importlib.util.spec_from_loader("run_parallel_default", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        stem = "test_flowy_tick"
        mod.SHARDS = {}  # the stub runs as one plain file, whatever the real sharding of the stem
        self.module("test_a.py", PASSING)
        self.module(stem + ".py", PASSING)

        def run(*extra):
            out = io.StringIO()
            argv = ["run-parallel", "--tests-dir", str(self.pkg), "--log-dir", str(self.logs), *extra]
            with mock.patch.object(sys, "argv", argv), mock.patch.dict(os.environ), contextlib.redirect_stdout(out):
                os.environ.pop("GITHUB_ACTIONS", None)
                code = mod.main()
            return code, out.getvalue()

        code, out = run()
        self.assertEqual(code, 0, out)
        self.assertIn("pkg.test_a OK", out)
        self.assertIn("pkg.%s OK" % stem, out)
        self.assertNotIn("NOT RUN", out)
        code, out = run("--all")
        self.assertEqual(code, 0, out)
        self.assertIn("pkg.%s OK" % stem, out)
        self.assertNotIn("NOT RUN", out)

    def test_named_files_only(self):
        for name in ("test_a.py", "test_b.py", "test_stub_b.py"):
            self.module(name, PASSING)
        r = self.run_runner("pkg.test_a", "tests/test_stub_b.py")  # a path form
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("summary: OK=2", r.stdout)
        self.assertNotIn("test_b", r.stdout)
        r = self.run_runner("pkg.test_a", "test_nope")
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("test_nope", r.stderr)

    def test_split_file_runs_each_test_once(self):
        ran = self.tmp / "ran"
        body = "import unittest\nclass T(unittest.TestCase):\n" + "".join(
            "    def test_%d(self):\n        open(%r, 'a').write('%d\\n')\n        self.assertNotEqual(%d, FAILING)\n" % (i, str(ran), i, i)
            for i in range(24))
        for failing, code in ((-1, 0), (6, 1)):
            with self.subTest(failing=failing):
                ran.unlink(missing_ok=True)
                self.module("test_flowy_tick.py", body + "FAILING = %d\n" % failing)
                r = self.run_runner("test_flowy_tick")
                self.assertEqual(r.returncode, code, r.stdout + r.stderr)
                self.assertEqual(sorted(ran.read_text().split()), sorted(str(i) for i in range(24)))
                self.assertIn("pkg.test_flowy_tick[1/4] ", r.stdout)

    def test_runner_is_executable(self):
        self.assertTrue(os.access(RUNNER, os.X_OK))

    def test_adr_0025_listed(self):
        adr = (ROOT / "docs" / "adr" / "0025-test-writing-rules.md").read_text()
        self.assertIn("Status: Accepted", adr)
        for n in range(1, 7):
            self.assertRegex(adr, r"(?m)^%d\. " % n)
        readme = (ROOT / "docs" / "adr" / "README.md").read_text()
        self.assertIn(
            "| [0025](0025-test-writing-rules.md) | Write tests that run fast, alone and in parallel | Accepted | quality |",
            readme,
        )


def load_runner():
    loader = importlib.machinery.SourceFileLoader("run_parallel_report", str(RUNNER))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


GOOD_LOG = (
    "2027-01-01T06:00:00.1000000Z logs: /tmp/flowy-tests-x\n"
    "2027-01-01T06:00:01.0000000Z \x1b[32mtests.test_a OK 1.5s\x1b[0m\n"
    "2027-01-01T06:00:02.0000000Z tests.test_board[1/2] OK 20.0s\n"
    "2027-01-01T06:00:03.0000000Z tests.test_b FAIL 131.5s\n"
    "2027-01-01T06:00:03.1000000Z FAIL: test_x (tests.test_b.T.test_x)\n"
    "2027-01-01T06:00:03.2000000Z   log: /tmp/flowy-tests-x/test_b.log\n"
    "2027-01-01T06:00:03.3000000Z tests.test_nested OK 0.1s\n"
    "2027-01-01T06:00:03.4000000Z summary: OK=3\n"
    "2027-01-01T06:00:03.5000000Z Ran 1 test\n"
    "2027-01-01T06:00:04.0000000Z ##[error]tests.test_a took 95.0s, over the 90s budget\n"
    "2027-01-01T06:00:04.1000000Z ##[error]tests.test_board[1/2] took 99.0s, over the 90s budget\n"
    "2027-01-01T06:00:05.0000000Z summary: FAIL=1, OK=2, over_budget=2\n"
    "2027-01-01T06:00:05.1000000Z failed: tests.test_b (FAIL) log: /tmp/x\n"
)


class ReportTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.mod = load_runner()

    def main(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        code = 0
        with mock.patch.object(sys, "argv", [str(RUNNER), *argv]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = self.mod.main() or 0
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def from_log(self, text, name="job.log"):
        log = self.tmp / name
        log.write_text(text, encoding="utf-8")
        dest = self.tmp / "out.json"
        code, out, err = self.main("--from-log", str(log), "--json", str(dest))
        return code, out, err, dest

    def test_json_written_on_failure_and_unwritable_file_exits_1(self):
        results = {"tests.test_a": "FAIL"}
        dest = self.tmp / "r.json"
        dest.write_text("old")
        self.assertTrue(self.mod.write_report(str(dest), "run", results, {"tests.test_a": 1.25}, ["tests.test_a"]))
        self.assertNotEqual(dest.read_text(), "old")
        data = json.loads(dest.read_text())
        self.assertEqual(data["results"], results)
        self.assertEqual(data["over_budget"], ["tests.test_a"])
        self.assertEqual(data["source"], "run")
        self.assertIsInstance(data["seconds"]["tests.test_a"], float)
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["r.json"])
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            self.assertFalse(self.mod.write_report(str(self.tmp / "no" / "r.json"), "run", results, {}, []))
            self.assertFalse(self.mod.write_report(str(self.tmp), "run", results, {}, []))
        self.assertTrue(err.getvalue().strip())
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), ["r.json"])
        log = self.tmp / "job.log"
        log.write_text(GOOD_LOG)
        code, _, err = self.main("--from-log", str(log), "--json", str(self.tmp / "no" / "r.json"))
        self.assertEqual(code, 1)
        self.assertTrue(err.strip())
        # a usage error writes no FILE
        usage = self.tmp / "usage.json"
        code, _, _ = self.main("--json", str(usage), "--partition", "0/2")
        self.assertEqual(code, 2)
        self.assertFalse(usage.exists())

    def test_from_log_reads_a_ci_log(self):
        forms = {
            "api": GOOD_LOG,
            "view": re.sub(r"(?m)^(\S+Z) ", lambda m: "job\tTest step\t%s " % m.group(1), GOOD_LOG),
        }
        for form, text in forms.items():
            with self.subTest(form=form):
                code, out, err, dest = self.from_log(text, form + ".log")
                self.assertEqual(code, 0, out + err)
                self.assertTrue(dest.exists(), "no JSON written")
                data = json.loads(dest.read_text())
                self.assertEqual(data["source"], "log")
                self.assertEqual(data["results"], {"tests.test_a": "OK", "tests.test_board[1/2]": "OK",
                                                   "tests.test_b": "FAIL"})
                self.assertEqual(data["seconds"], {"tests.test_a": 1.5, "tests.test_board[1/2]": 20.0,
                                                   "tests.test_b": 131.5})
                self.assertEqual(sorted(data["over_budget"]), ["tests.test_a", "tests.test_board[1/2]"])
                self.assertNotIn("tests.test_nested", data["results"])
        results, seconds, over = self.mod.parse_log(GOOD_LOG)
        self.assertEqual(len(results), 3)
        self.assertEqual(len(over), 2)

    def test_from_log_refuses_cut_or_inconsistent_log(self):
        ok = "tests.test_a OK 1.0s\nsummary: OK=1\n"
        cases = {
            "no summary": "tests.test_a OK 1.0s\n",
            "no result line": "summary: OK=1\n",
            "duplicate name": "tests.test_a OK 1.0s\ntests.test_a OK 1.0s\nsummary: OK=2\n",
            "counts differ": "tests.test_a OK 1.0s\nsummary: OK=2\n",
            "result differs": "tests.test_a FAIL 1.0s\nsummary: OK=1\n",
            "budget lines differ": ok.replace("summary: OK=1", "summary: OK=1, over_budget=1"),
            "unexpected budget line": "tests.test_a OK 1.0s\n::error::tests.test_a took 95.0s, over the 90s budget\nsummary: OK=1\n",
        }
        for name, text in cases.items():
            with self.subTest(name):
                code, out, err, dest = self.from_log(text)
                self.assertEqual(code, 1, out + err)
                self.assertIn("unknown: ", out + err)
                self.assertFalse(dest.exists())
        with self.subTest("missing file"):
            dest = self.tmp / "m.json"
            code, out, err = self.main("--from-log", str(self.tmp / "nope.log"), "--json", str(dest))
            self.assertEqual(code, 1)
            self.assertIn("unknown: ", out + err)
            self.assertFalse(dest.exists())
        with self.subTest("control"):
            code, out, err, dest = self.from_log(ok)
            self.assertEqual(code, 0, out + err)
            self.assertTrue(dest.exists())

    def test_from_log_option_combinations_are_usage_errors(self):
        log = self.tmp / "job.log"
        log.write_text(GOOD_LOG)
        dest = str(self.tmp / "o.json")
        combos = {
            "no json": ["--from-log", str(log)],
            "name": ["--from-log", str(log), "--json", dest, "tests.test_a"],
            "suite": ["--from-log", str(log), "--json", dest, "--suite", "unit"],
            "all": ["--from-log", str(log), "--json", dest, "--all"],
            "partition": ["--from-log", str(log), "--json", dest, "--partition", "1/2"],
        }
        for name, argv in combos.items():
            with self.subTest(name):
                code, _, _ = self.main(*argv)
                self.assertEqual(code, 2)
                self.assertFalse(Path(dest).exists())


class BoardTestIdsTest(unittest.TestCase):
    """Regrouping board tests into shared app sessions must keep every test ID (AC-11); ast only, no Textual."""

    def found_ids(self, stems=BOARD_FILES):
        ids, repeated = set(), []
        for stem in stems:
            tree = ast.parse((ROOT / "tests" / (stem + ".py")).read_text(encoding="utf-8"))
            for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
                labels = []
                for fn in ast.walk(cls):
                    if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name.startswith("test"):
                        ids.add("tests.%s.%s.%s" % (stem, cls.name, fn.name))
                    if (isinstance(fn, ast.Call) and isinstance(fn.func, ast.Attribute) and fn.func.attr == "case"
                            and isinstance(fn.func.value, ast.Name) and fn.func.value.id == "self"
                            and fn.args and isinstance(fn.args[0], ast.Constant) and isinstance(fn.args[0].value, str)):
                        labels.append(fn.args[0].value)
                        ids.add("tests.%s.%s.%s" % (stem, cls.name, fn.args[0].value))
                repeated += ["%s.%s.%s" % (stem, cls.name, x) for x in set(labels) if labels.count(x) > 1]
        return ids, repeated

    def test_original_ids_still_present(self):
        frozen = (ROOT / "tests" / "fixtures" / "board_test_ids.txt").read_text(encoding="utf-8").split()
        self.assertGreaterEqual(len(frozen), 179)
        self.assertEqual(len(frozen), len(set(frozen)))
        helpers = ast.parse((ROOT / "tests" / "board_case.py").read_text(encoding="utf-8"))
        module_fns = {n.name for n in helpers.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        board_case = [n for n in helpers.body if isinstance(n, ast.ClassDef) and n.name == "BoardCase"]
        methods = {n.name for c in board_case for n in c.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef))}
        self.assertIn("case", methods, "BoardCase.case() missing")
        self.assertLessEqual({"reset_to_root", "write_workspaces"}, module_fns)
        ids, repeated = self.found_ids()
        self.assertEqual(repeated, [], "case labels used twice in one class")
        # an integration case replaced by a unit case is recorded as `old new` and the new one must exist
        moved = dict(line.split() for line in
                     (ROOT / "tests" / "fixtures" / "board_test_ids_moved.txt").read_text(encoding="utf-8").splitlines())
        unit_ids, _ = self.found_ids(("test_board_start_unit",))
        self.assertEqual(sorted(i for i, new in moved.items() if new not in unit_ids), [], "moved to a missing test")
        self.assertEqual(sorted(set(frozen) - ids - set(moved)), [], "board test IDs lost")
        self.assertEqual(sorted(set(moved) & ids), [], "moved IDs still in the integration files")


if __name__ == "__main__":
    unittest.main()
