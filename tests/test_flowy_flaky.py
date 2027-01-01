"""bin/flowy-flaky: tests that failed in attempt 1 of a CI run and passed on a rerun (fake gh, no network)."""
import contextlib
import importlib.util
import io
import os
import pathlib
import re
import subprocess
import tempfile
import unittest
from datetime import date, timedelta
from importlib.machinery import SourceFileLoader
from unittest import mock

from tests.helpers import BIN, ROOT

TS = "2027-01-01T06:08:29.8748059Z "
LINK = "https://github.com/o/r/actions/runs/%d"


def load():
    loader = SourceFileLoader("flowy_flaky_under_test", str(BIN / "flowy-flaky"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def cp(out="", rc=0, err=""):
    return subprocess.CompletedProcess(["gh"], rc, out, err)


def log(lines):
    return "".join(TS + ln + "\n" for ln in lines)


def fail_lines(mod="tests.test_x", tid="tests.test_x.C.test_a", kind="FAIL"):
    return ["##[group]Run tests/run-parallel --suite unit", f"{mod} {kind} 131.5s", "  log: /tmp/x.log",
            f"{kind}: test_a ({tid})", "FAILED (failures=1)", "tests.test_ok OK 3.0s",
            "summary: FAIL=1, OK=34", f"failed: {mod} ({kind}) log: /tmp/x.log"]


OK_LINES = ["##[group]Run tests/run-parallel --suite unit", "tests.test_a OK 1.0s", "summary: OK=35"]


class FakeGH:
    """runs: list of run dicts; jobs: {(run, attempt): list | value}; logs: {job id: str | value | callable}."""

    def __init__(self, runs, jobs=None, logs=None, total=None, list_result=None):
        self.runs = runs
        self.jobs = jobs or {}
        self.logs = logs or {}
        self.total = len(runs) if total is None else total
        self.list_result = list_result
        self.calls = []

    @staticmethod
    def _value(v):
        if isinstance(v, BaseException):
            raise v
        return v

    def __call__(self, args):
        self.calls.append(list(args))
        path = args[1]
        if "/actions/workflows/ci.yml/runs" in path:
            if self.list_result is not None:
                v = self._value(self.list_result)
                return v if isinstance(v, subprocess.CompletedProcess) else cp(v)
            page = int(re.search(r"page=(\d+)", path).group(1))
            import json
            return cp(json.dumps({"total_count": self.total, "workflow_runs": self.runs[(page - 1) * 100:page * 100]}))
        m = re.search(r"/actions/runs/(\d+)/attempts/(\d+)/jobs", path)
        if m:
            import json
            v = self._value(self.jobs[(int(m.group(1)), int(m.group(2)))])
            return v if isinstance(v, subprocess.CompletedProcess) else cp(json.dumps({"total_count": len(v), "jobs": v}))
        m = re.search(r"/actions/jobs/(\d+)/logs", path)
        if m:
            v = self.logs[int(m.group(1))]
            if callable(v):
                return v(args)
            v = self._value(v)
            return v if isinstance(v, subprocess.CompletedProcess) else cp(v)
        raise AssertionError(f"unexpected gh call {args}")

    def log_calls(self):
        return [c for c in self.calls if "/logs" in c[1]]


def flaky_run(fake_parts, rid, attempt, lines, name="unit"):
    """Register run rid: attempt 1 failed, the last attempt passed (job ids rid*10+n); lines = log of attempt 1."""
    runs, jobs, logs = fake_parts
    runs.append({"id": rid, "run_attempt": attempt, "html_url": LINK % rid})
    for n in range(1, attempt + 1):
        jobs[(rid, n)] = [{"id": rid * 10 + n, "name": name, "conclusion": "failure" if n < attempt else "success"}]
    logs[rid * 10 + 1] = log(lines)


def build(specs):
    parts = ([], {}, {})
    for s in specs:
        flaky_run(parts, *s)
    return FakeGH(*parts)


def run_main(argv, gh):
    mod = load()
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = mod.main(list(argv), gh=gh)
        except SystemExit as e:
            code = e.code
    return code, out.getvalue(), err.getvalue()


def report(out):
    """{id: (runs, [links])} of the id lines; unknown lines and `ok` are not ids."""
    found = {}
    for ln in out.splitlines():
        m = re.match(r"^(.+?)  runs=(\d+)  (.*)$", ln)
        if m:
            found[m.group(1)] = (int(m.group(2)), m.group(3).split())
    return found


def unknowns(out):
    return [ln for ln in out.splitlines() if ln.startswith("unknown:")]


class FlakyTest(unittest.TestCase):
    def test_failed_then_passed_job_is_listed_with_count_and_links(self):
        many = ["##[group]Run tests/run-parallel --suite unit",
                "tests.test_x FAIL 131.5s", "  log: /tmp/x.log",
                "FAIL: test_a (tests.test_x.C.test_a)", "FAILED (failures=1)",
                "tests.test_t TIMEOUT 600.0s", "  log: /tmp/t.log",
                "tests.test_o OK 400.0s",
                "tests.test_p FAIL 5.0s", "  log: /tmp/p.log",
                "FAIL: test_one (tests.test_p.C.test_one)", "FAILED (failures=3)",
                "tests.test_s FAIL 5.0s", "  log: /tmp/s.log",
                "FAIL: test_sub (tests.test_s.C.test_sub) (i=1)",
                "FAIL: test_sub (tests.test_s.C.test_sub) (i=2)", "FAILED (failures=2)",
                "summary: FAIL=4, OK=30, over_budget=1",
                "failed: tests.test_x (FAIL) log: /tmp/x.log",
                "failed: tests.test_t (TIMEOUT) log: /tmp/t.log",
                "failed: tests.test_o (over budget)",
                "failed: tests.test_p (FAIL) log: /tmp/p.log",
                "failed: tests.test_s (FAIL) log: /tmp/s.log"]
        fake = build([(101, 2, fail_lines()), (102, 3, many)])
        code, out, _ = run_main(["--since", "2026-12-01"], fake)
        self.assertEqual(code, 1, out)
        found = report(out)
        self.assertEqual(found["tests.test_x.C.test_a"], (2, [LINK % 101, LINK % 102]))
        self.assertEqual(found["tests.test_t"], (1, [LINK % 102]))
        self.assertEqual(found["tests.test_o (over budget)"], (1, [LINK % 102]))
        self.assertEqual(found["tests.test_p"], (1, [LINK % 102]))
        self.assertEqual(found["tests.test_p.C.test_one"], (1, [LINK % 102]))
        self.assertEqual(found["tests.test_s.C.test_sub"], (1, [LINK % 102]))
        self.assertNotIn("tests.test_s", found)
        self.assertNotIn("tests.test_o", found)
        self.assertNotIn("tests.test_x", found)
        self.assertEqual(unknowns(out), [])
        self.assertIn("created=>=2026-12-01", fake.calls[0][1])
        fake2 = build([])
        code, out, _ = run_main([], fake2)
        self.assertEqual(code, 0, out)
        want = {(date.today() - timedelta(days=30)).isoformat(), (date.today() - timedelta(days=30, hours=-1)).isoformat()}
        self.assertTrue(any(f"created=>={d}" in fake2.calls[0][1] for d in want), fake2.calls[0])

    def test_always_failing_single_attempt_and_lint_failures_not_listed(self):
        parts = ([], {}, {})
        runs, jobs, logs = parts
        runs += [{"id": 201, "run_attempt": 2, "html_url": LINK % 201},
                 {"id": 202, "run_attempt": 1, "html_url": LINK % 202},
                 {"id": 203, "run_attempt": 2, "html_url": LINK % 203}]
        jobs[(201, 1)] = [{"id": 2011, "name": "unit", "conclusion": "failure"}]
        jobs[(201, 2)] = [{"id": 2012, "name": "unit", "conclusion": "failure"}]
        logs[2011] = log(fail_lines())
        logs[2012] = log(fail_lines())
        jobs[(203, 1)] = [{"id": 2031, "name": "lint", "conclusion": "failure"},
                          {"id": 2033, "name": "ci", "conclusion": "failure"}]
        jobs[(203, 2)] = [{"id": 2032, "name": "lint", "conclusion": "success"},
                          {"id": 2034, "name": "ci", "conclusion": "success"}]
        logs[2031] = log(OK_LINES)
        logs[2033] = log(["##[group]Run echo aggregate", "needs failed"])
        fake = FakeGH(*parts)
        code, out, _ = run_main(["--since", "2026-12-01"], fake)
        self.assertEqual(code, 0, out)
        self.assertIn("ok (3 runs read)", out)
        self.assertEqual(report(out), {})
        fetched = {int(re.search(r"/jobs/(\d+)/logs", c[1]).group(1)) for c in fake.log_calls()}
        self.assertLessEqual(fetched, {2031, 2033})
        self.assertFalse([c for c in fake.calls if "/runs/202/" in c[1]], fake.calls)

    def test_unreadable_source_prints_unknown(self):
        good_runs = [{"id": 301, "run_attempt": 2, "html_url": LINK % 301}]
        gh_err = load().flowy_github.GitHubError
        cases = []
        cases.append(("run list fails", FakeGH([], list_result=cp("", 1, "boom")), "unknown: run list"))
        cases.append(("run list invalid json", FakeGH([], list_result="{not json"), "unknown: run list"))
        cases.append(("run list raises", FakeGH([], list_result=gh_err("no workspace")), "unknown: run list"))
        cases.append(("cut off", FakeGH(good_runs, total=5, jobs={(301, 1): [], (301, 2): []}), "unknown: run list: cut off"))
        cases.append(("attempt jobs fail", FakeGH(good_runs, jobs={(301, 1): cp("", 1, "HTTP 500"), (301, 2): []}),
                      "unknown: " + LINK % 301))
        jobs = {(301, 1): [{"id": 3011, "name": "unit", "conclusion": "failure"}],
                (301, 2): [{"id": 3012, "name": "unit", "conclusion": "success"}]}
        for label, res in (("log expired", cp("", 1, "HTTP 410: logs expired")),
                           ("log raises GitHubError", gh_err("bad")),
                           ("log decode error", UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")),
                           ("log timeout", subprocess.TimeoutExpired("gh", 120))):
            cases.append((label, FakeGH(good_runs, jobs=jobs, logs={3011: res}), "unknown: " + LINK % 301))
        for label, fake, prefix in cases:
            with self.subTest(label):
                code, out, _ = run_main(["--since", "2026-12-01"], fake)
                self.assertEqual(code, 3, out)
                lines = unknowns(out)
                self.assertTrue(lines and all(ln.startswith(prefix) for ln in lines), out)
                self.assertFalse([ln for ln in out.splitlines() if ln.startswith("ok")], out)
                self.assertTrue(all("\n" not in ln and len(ln) < 400 for ln in lines))

        def picky(args):
            if "--allow-escape-sequences" in args:
                return cp("", 1, "unknown flag: --allow-escape-sequences")
            return cp(log(fail_lines()))
        fake = FakeGH(good_runs, jobs=jobs, logs={3011: picky})
        code, out, _ = run_main(["--since", "2026-12-01"], fake)
        self.assertEqual(code, 1, out)
        self.assertIn("tests.test_x.C.test_a", report(out))
        self.assertEqual(unknowns(out), [])
        calls = fake.log_calls()
        self.assertEqual(len(calls), 2)
        self.assertIn("--allow-escape-sequences", calls[0])
        self.assertNotIn("--allow-escape-sequences", calls[1])

    def test_log_without_summary_is_unknown(self):
        fake = build([(401, 2, ["##[group]Run tests/run-parallel --suite unit", "tests.test_a OK 1.0s"])])
        code, out, _ = run_main(["--since", "2026-12-01"], fake)
        self.assertEqual(code, 3, out)
        self.assertTrue(any(ln.startswith("unknown: " + LINK % 401) for ln in out.splitlines()), out)
        self.assertEqual(report(out), {})
        self.assertFalse([ln for ln in out.splitlines() if ln.startswith("ok")], out)

    def test_exit_codes(self):
        nothing = lambda: build([(501, 2, OK_LINES)])
        found = lambda: build([(502, 2, fail_lines())])
        both = lambda: build([(503, 2, fail_lines()), (504, 2, ["##[group]Run tests/run-parallel", "x"])])
        unknown = lambda: build([(505, 2, ["##[group]Run tests/run-parallel", "x"])])
        for label, mk, argv, want in (("nothing", nothing, ["--since", "2026-12-01"], 0),
                                      ("found", found, ["--since", "2026-12-01"], 1),
                                      ("found plus unknown", both, ["--since", "2026-12-01"], 1),
                                      ("unknown only", unknown, ["--since", "2026-12-01"], 3),
                                      ("bad date", lambda: build([]), ["--since", "bad"], 2),
                                      ("zero runs", lambda: build([]), ["--since", "2026-12-01"], 0)):
            with self.subTest(label):
                fake = mk()
                code, out, _ = run_main(argv, fake)
                self.assertEqual(code, want, out)
                if label == "found plus unknown":
                    self.assertTrue(report(out) and unknowns(out), out)
                if label == "zero runs":
                    self.assertIn("ok (0 runs read)", out)
                if label == "nothing":
                    self.assertIn("ok (1 runs read)", out)
                if label == "bad date":
                    self.assertEqual(fake.calls, [])

    def test_only_valid_ids_are_printed(self):
        lines = ["##[group]Run tests/run-parallel --suite unit",
                 "failed: tests.test_fake (FAIL) log: /tmp/f.log",
                 "summary: FAIL=1, OK=1",
                 "tests.test_other OK 1.0s",
                 "FAIL: t (tests.test_other.C.t;HOSTILE2)",
                 "tests.test_x FAIL 5.0s", "  log: /tmp/x.log",
                 "\x1b[31mFAIL: test_a (tests.test_x.C.test_a)\x1b[0m",
                 "FAIL: test_b (tests.test_x.C.b;rm_-rf_HOSTILE)",
                 "FAILED (failures=2)",
                 "summary: FAIL=1, OK=34",
                 "failed: tests.test_x (FAIL) log: /tmp/x.log"]
        fake = build([(601, 2, lines)])
        code, out, _ = run_main(["--since", "2026-12-01"], fake)
        self.assertEqual(code, 1, out)
        self.assertIn("tests.test_x.C.test_a", report(out))
        self.assertNotIn("HOSTILE", out)
        self.assertNotIn("\x1b", out)
        self.assertNotIn("tests.test_fake", out)
        self.assertNotIn("tests.test_other", out)
        bad = [ln for ln in unknowns(out) if "id not printable" in ln]
        self.assertEqual(bad, ["unknown: " + LINK % 601 + ": id not printable"])

        # default gh: run_gh from the script's repo root, read calls only, no redirecting variables
        mod = load()
        inner = build([(602, 2, fail_lines())])
        seen = []

        def fake_run_gh(args, **kw):
            seen.append((list(args), kw, dict(os.environ)))
            return inner(args)

        other = tempfile.mkdtemp()
        old = os.getcwd()
        out_io = io.StringIO()
        try:
            os.chdir(other)
            with mock.patch.dict(os.environ, {"FLOWY_WS": "elsewhere", "GH_REPO": "x/y"}), \
                    mock.patch.object(mod.flowy_github, "run_gh", fake_run_gh), \
                    contextlib.redirect_stdout(out_io):
                code = mod.main(["--since", "2026-12-01"])
        finally:
            os.chdir(old)
        self.assertEqual(code, 1, out_io.getvalue())
        self.assertTrue(seen)
        for args, kw, env in seen:
            self.assertEqual(pathlib.Path(kw["cwd"]).resolve(), ROOT.resolve())
            self.assertIs(kw.get("allow_standalone"), True)
            self.assertEqual(args[0], "api")
            for bad_flag in ("-X", "--method", "-f", "-F", "--field", "--raw-field", "--input"):
                self.assertNotIn(bad_flag, args)
            self.assertNotIn("FLOWY_WS", env)
            self.assertNotIn("GH_REPO", env)


if __name__ == "__main__":
    unittest.main()
