import json
import sys
import unittest

from tests.helpers import BIN

sys.path.insert(0, str(BIN))
import flowy_red  # noqa: E402

PKG = "example.com/m/internal/foo"


def ev(action, test=None, package=PKG, **extra):
    event = {"Time": "2026-01-01T00:00:00Z", "Action": action, "Package": package}
    if test:
        event["Test"] = test
    event.update(extra)
    return json.dumps(event)


def out(test, text, package=PKG):
    return ev("output", test, package, Output=text)


def stream(*lines):
    return "\n".join(lines) + "\n"


def failing(test, text="    foo_test.go:12: expected 1 got 2\n--- FAIL: %s (0.00s)\n", package=PKG):
    return [ev("run", test, package), out(test, text % test if "%s" in text else text, package),
            ev("fail", test, package)]


def passing(test, package=PKG):
    return [ev("run", test, package), out(test, f"--- PASS: {test} (0.00s)\n", package), ev("pass", test, package)]


def judge(planned, *lines, exit_code=1, packages_given=True):
    events = flowy_red.parse_events(stream(*lines))
    result, details = flowy_red.verdict(planned, events, exit_code, packages_given)
    return result, "\n".join(details)


class RedVerdictTest(unittest.TestCase):
    def test_red_ok_go(self):
        lines = failing("TestA") + failing("TestB") + passing("TestOld") + [ev("fail")]
        result, _ = judge(["foo.TestA", "foo.TestB"], *lines)
        self.assertEqual(result, "RED-OK")
        stray, details = judge(["foo.TestA"], *(failing("TestA") + ["test x::y ... ok"]))
        self.assertEqual(stray, "RED-OK")
        self.assertNotIn("x::y", details)

    def test_build_error_new_go(self):
        importpath = f"{PKG} [{PKG}.test]"
        lines = [
            json.dumps({"ImportPath": importpath, "Action": "build-output", "Output": "# example.com/m/internal/foo\n"}),
            json.dumps({"ImportPath": importpath, "Action": "build-output",
                        "Output": "foo_test.go:5:2: undefined: Foo\n"}),
            json.dumps({"ImportPath": importpath, "Action": "build-fail"}),
            ev("fail", FailedBuild=importpath),
        ]
        result, details = judge(["foo.TestA"], *lines)
        self.assertEqual(result, "RED-INVALID build")
        self.assertIn("undefined: Foo", details)

    # AC-1a
    def test_build_failure_marks_adopted_rows(self):
        importpath = f"{PKG} [{PKG}.test]"
        lines = [
            json.dumps({"ImportPath": importpath, "Action": "build-output", "Output": "foo_test.go:5:2: undefined: Foo\n"}),
            json.dumps({"ImportPath": importpath, "Action": "build-fail"}),
            ev("fail", FailedBuild=importpath),
        ]
        events = flowy_red.parse_events(stream(*lines))
        planned = ["foo.TestA", "foo.TestB"]
        kinds = {"foo.TestA": "unit", "foo.TestB": "integration"}
        result, details = flowy_red.verdict(planned, events, 2, adopted={"foo.TestB"}, kinds=kinds)
        self.assertEqual(result, "RED-INVALID build")
        self.assertIn("row unit foo.TestA build", details)
        self.assertIn("row integration foo.TestB build", details)
        self.assertEqual(len([l for l in details if l.startswith("row ")]), 2)
        rows = [tuple(l.split(" ", 3)[1:]) for l in details if l.startswith("row ")]
        build_text = "\n".join(l for l in details if l.startswith("build: "))
        sig = flowy_red.signature(rows, build_text)
        self.assertRegex(sig, r"^[0-9a-f]{16}$")
        self.assertEqual(sig, flowy_red.signature(list(reversed(rows)), build_text))

    # review: an unplanned failing test stays a regress in a shared run
    def test_unplanned_failure_is_regress_in_shared_run(self):
        events = flowy_red.parse_events(stream(*failing("TestA"), *failing("TestB"), *failing("TestOld")))
        planned = ["foo.TestA", "foo.TestB"]
        kinds = {"foo.TestA": "unit", "foo.TestB": "integration"}
        result, _ = flowy_red.verdict(planned, events, 1, adopted={"foo.TestB"}, kinds=kinds)
        self.assertEqual(result, f"RED-INVALID regress {PKG}.TestOld")

    # review: a failure of another kind's row explains the exit and does not hide this run's violations
    def test_ignored_failure_counts_for_exit(self):
        events = flowy_red.parse_events(stream(*passing("TestA"), *failing("TestI")))
        result, details = flowy_red.verdict(["foo.TestA"], events, 1, ignore=["foo.TestI"])
        self.assertEqual(result, "RED-INVALID passes foo.TestA")
        events = flowy_red.parse_events(stream(*failing("TestI")))
        result, _ = flowy_red.verdict(["foo.TestA"], events, 1, ignore=["foo.TestI"])
        self.assertEqual(result, "RED-INVALID missing foo.TestA")

    # review: a package panic before any test errors every row of the shared plan
    def test_pre_test_panic_errors_adopted_rows(self):
        events = flowy_red.parse_events(stream(ev("output", package=PKG, Output="panic: setup died\n"), ev("fail", package=PKG)))
        planned = ["foo.TestA", "foo.TestB"]
        kinds = {"foo.TestA": "unit", "foo.TestB": "integration"}
        result, details = flowy_red.verdict(planned, events, 1, adopted={"foo.TestB"}, kinds=kinds)
        self.assertTrue(result.startswith("RED-INVALID error"), result)
        self.assertIn("row unit foo.TestA error", details)
        self.assertIn("row integration foo.TestB error", details)

    # AC-1a
    def test_signature_ignores_volatile_text(self):
        build = [(("unit", "A", "build"),)]
        with self.subTest("paths"):
            self.assertEqual(flowy_red.signature(build[0], "cannot find /tmp/x1/a.py"),
                             flowy_red.signature(build[0], "cannot find /tmp/y2/a.py"))
        with self.subTest("times"):
            self.assertEqual(flowy_red.signature(build[0], "failed after 0.53s"),
                             flowy_red.signature(build[0], "failed after 1.2s"))
        with self.subTest("numbers"):
            self.assertEqual(flowy_red.signature(build[0], "a.py line 12: undefined Foo"),
                             flowy_red.signature(build[0], "a.py line 40: undefined Foo"))
        with self.subTest("different build text"):
            self.assertNotEqual(flowy_red.signature(build[0], "undefined Foo"),
                                flowy_red.signature(build[0], "undefined Bar"))
        with self.subTest("different reasons"):
            self.assertNotEqual(flowy_red.signature([("unit", "A", "regress")]),
                                flowy_red.signature([("unit", "A", "passes")]))
        with self.subTest("order does not matter"):
            rows = [("unit", "A", "regress"), ("integration", "B", "passes")]
            self.assertEqual(flowy_red.signature(rows), flowy_red.signature(list(reversed(rows))))
        with self.subTest("error rows ignore the text"):
            rows = [("unit", "A", "error")]
            self.assertEqual(flowy_red.signature(rows, "panic: boom 1"), flowy_red.signature(rows, "panic: other 2"))
        with self.subTest("a hex digest"):
            self.assertRegex(flowy_red.signature([("unit", "A", "regress")]), r"^[0-9a-f]{16}$")

    def test_build_error_old_go(self):
        for marker in ("build failed", "setup failed"):
            with self.subTest(marker=marker):
                text = stream("# example.com/m/internal/foo [example.com/m/internal/foo.test]",
                              "foo_test.go:5:2: undefined: Foo",
                              out(None, f"FAIL\t{PKG} [{marker}]\n"),
                              ev("fail"))
                events = flowy_red.parse_events(text)
                result, details = flowy_red.verdict(["foo.TestA"], events, 1)
                self.assertEqual(result, "RED-INVALID build")
                self.assertIn("undefined: Foo", "\n".join(details))

    def test_build_marker_as_plain_line(self):
        text = stream("foo_test.go:5:2: undefined: Foo", f"FAIL\t{PKG} [build failed]", ev("fail"))
        result, details = flowy_red.verdict(["foo.TestA"], flowy_red.parse_events(text), 1)
        self.assertEqual(result, "RED-INVALID build")
        self.assertIn("undefined: Foo", "\n".join(details))

    def test_build_fail_output_in_details(self):
        lines = [json.dumps({"ImportPath": PKG, "Action": "build-fail", "Output": "link error: boom\n"})]
        result, details = judge(["foo.TestA"], *lines)
        self.assertEqual(result, "RED-INVALID build")
        self.assertIn("build: link error: boom", details)

    def test_failed_build_shape(self):
        result, _ = judge(["foo.TestA"], ev("fail", FailedBuild=PKG))
        self.assertEqual(result, "RED-INVALID build")

    def test_new_test_passes(self):
        result, details = judge(["foo.TestX"], *passing("TestX"), exit_code=0)
        self.assertEqual(result, "RED-INVALID passes foo.TestX")
        self.assertIn("passes foo.TestX", details)

    def test_old_test_fails(self):
        lines = failing("TestNew") + failing("TestOld")
        result, details = judge(["foo.TestNew"], *lines)
        self.assertEqual(result, f"RED-INVALID regress {PKG}.TestOld")
        self.assertIn(f"regress {PKG}.TestOld", details)

    def test_missing_and_skipped(self):
        lines = failing("TestFail") + [ev("run", "TestSkip"), ev("skip", "TestSkip")]
        result, details = judge(["foo.TestGone", "foo.TestSkip", "foo.TestFail"], *lines)
        self.assertEqual(result, "RED-INVALID missing foo.TestGone")
        self.assertIn("missing foo.TestGone", details)
        self.assertIn("missing foo.TestSkip", details)
        self.assertNotIn("missing foo.TestFail", details)

    def test_zero_tests(self):
        lines = [out(None, f"?   \t{PKG}\t[no test files]\n"), ev("skip")]
        result, _ = judge(["foo.TestX"], *lines, exit_code=0)
        self.assertEqual(result, "RED-INVALID missing foo.TestX")

    def test_go_panic_is_error(self):
        panic = "panic: runtime error: invalid memory address or nil pointer dereference [recovered]\n"
        lines = [ev("run", "TestX"), out("TestX", panic), ev("fail", "TestX"), ev("fail")]
        result, _ = judge(["foo.TestX"], *lines)
        self.assertEqual(result, "RED-INVALID error foo.TestX")
        lines = [ev("run", "TestX"), out("TestX", "panic: not implemented\n"), ev("fail", "TestX"), ev("fail")]
        result, _ = judge(["foo.TestX"], *lines)
        self.assertEqual(result, "RED-OK")

    def test_panic_before_and_after_fail(self):
        panic = "panic: nil pointer dereference\n"
        before = [ev("run", "TestX"), out("TestX", panic), ev("fail", "TestX"), ev("fail")]
        after = [ev("run", "TestX"), ev("fail", "TestX"), out("TestX", panic), ev("fail")]
        package_level = [ev("run", "TestX"), out(None, panic), out(None, f"FAIL\t{PKG}\t0.01s\n"), ev("fail")]
        for name, lines in (("before", before), ("after", after)):
            with self.subTest(order=name):
                result, _ = judge(["foo.TestX"], *lines)
                self.assertEqual(result, "RED-INVALID error foo.TestX")
        with self.subTest(order="package-level"):
            result, _ = judge(["foo.TestY", "foo.TestX"], *package_level)
            self.assertEqual(result, "RED-INVALID error foo.TestX")

    def test_panic_aborts_package(self):
        lines = [ev("run", "TestA"), out("TestA", "=== RUN   TestA\n"),
                 out(None, "panic: runtime error: nil pointer dereference\n"),
                 out(None, f"FAIL\t{PKG}\t0.01s\n"), ev("fail")]
        result, details = judge(["foo.TestA", "foo.TestB"], *lines)
        self.assertEqual(result, "RED-INVALID error foo.TestA")
        self.assertIn("package aborted by panic; stubs should return errors", details)
        self.assertIn("missing foo.TestB", details)

    def test_parent_of_failing_subtest(self):
        lines = [ev("run", "TestX"), ev("run", "TestX/sub"), out("TestX/sub", "    foo_test.go:9: bad\n"),
                 ev("fail", "TestX/sub"), ev("fail", "TestX"), ev("fail")]
        result, details = judge(["foo.TestX/sub"], *lines)
        self.assertEqual(result, "RED-OK")
        self.assertNotIn("regress", details)

    def test_unparseable_output(self):
        with self.assertRaises(flowy_red.Unreadable):
            flowy_red.parse_events("this is\nplain text\n")

    def test_exit_without_failure(self):
        result, _ = judge(["foo.TestX"], *passing("TestX"), exit_code=1)
        self.assertEqual(result, "RED-UNJUDGED exit 1 without a failing test")

    def test_precedence(self):
        importpath = f"{PKG} [{PKG}.test]"
        lines = (passing("TestP") + failing("TestOld") + failing("TestF") + [
            json.dumps({"ImportPath": importpath, "Action": "build-output", "Output": "x_test.go:1:1: bad\n"}),
            json.dumps({"ImportPath": importpath, "Action": "build-fail"})])
        result, details = judge(["foo.TestP", "foo.TestM", "foo.TestF"], *lines)
        self.assertEqual(result, "RED-INVALID build")
        self.assertIn("passes foo.TestP", details)
        self.assertIn(f"regress {PKG}.TestOld", details)
        self.assertIn("missing foo.TestM", details)

    def test_precedence_without_build(self):
        base = passing("TestP") + failing("TestOld") + failing("TestF")
        planned = ["foo.TestP", "foo.TestM", "foo.TestF"]
        result, details = judge(planned, *base)
        self.assertEqual(result, f"RED-INVALID regress {PKG}.TestOld")
        self.assertIn("passes foo.TestP", details)
        self.assertIn("missing foo.TestM", details)
        result, _ = judge(planned, *(passing("TestP") + failing("TestF")))
        self.assertEqual(result, "RED-INVALID passes foo.TestP")
        result, details = judge(planned, *failing("TestF"))
        self.assertTrue(result.startswith("RED-INVALID missing"))
        self.assertIn("missing foo.TestM", details)

    def test_children_of_planned_test(self):
        lines = [ev("run", "TestX"), ev("run", "TestX/a"), out("TestX/a", "    foo_test.go:9: bad\n"),
                 ev("fail", "TestX/a"), ev("fail", "TestX"), ev("fail")]
        result, details = judge(["foo.TestX"], *lines)
        self.assertEqual(result, "RED-OK")
        self.assertNotIn("regress", details)
        lines = [ev("run", "TestX"), ev("run", "TestX/a"), out("TestX/a", "panic: nil pointer dereference\n"),
                 ev("fail", "TestX/a"), ev("fail", "TestX"), ev("fail")]
        result, details = judge(["foo.TestX"], *lines)
        self.assertEqual(result, "RED-INVALID error foo.TestX")
        self.assertNotIn("regress", details)

    def test_stub_panic_aborts_package(self):
        stub = "panic: not implemented\n"
        package_level = [ev("run", "TestA"), out(None, stub), out(None, f"FAIL\t{PKG}\t0.01s\n"), ev("fail")]
        test_level = [ev("run", "TestA"), out("TestA", stub), ev("fail", "TestA"), ev("fail")]
        for name, lines in (("package", package_level), ("test", test_level)):
            with self.subTest(scope=name):
                result, details = judge(["foo.TestA", "foo.TestB"], *lines)
                self.assertEqual(result, "RED-INVALID missing foo.TestB")
                self.assertIn(flowy_red.ABORTED, details)
                self.assertNotIn("foo.TestA", details)

    def test_package_stub_panic_is_failure(self):
        lines = [ev("run", "TestA"), out(None, "panic: not implemented\n"), ev("fail")]
        result, _ = judge(["foo.TestA"], *lines)
        self.assertEqual(result, "RED-OK")

    def test_unittest_error_is_not_abort(self):
        lines = [ev("run", "TestX"), ev("fail", "TestX", FailureKind="error"), ev("fail")]
        result, details = judge(["foo.TestX", "foo.TestY"], *lines)
        self.assertEqual(result, "RED-INVALID error foo.TestX")
        self.assertIn("missing foo.TestY", details)
        self.assertNotIn(flowy_red.ABORTED, details)

    def test_unfinished_unplanned_test_with_panic(self):
        timeout = out(None, "panic: test timed out after 1s\n")
        cases = {
            "package": failing("TestA") + [ev("run", "TestOld"), timeout, ev("fail")],
            "test": failing("TestA") + [ev("run", "TestOld"), out("TestOld", "panic: boom\n"), ev("fail")],
        }
        for name, lines in cases.items():
            with self.subTest(scope=name):
                result, details = judge(["foo.TestA"], *lines)
                self.assertEqual(result, f"RED-INVALID regress {PKG}.TestOld")

    def test_constants(self):
        self.assertEqual((flowy_red.OK, flowy_red.INVALID, flowy_red.UNJUDGED),
                         ("RED-OK", "RED-INVALID", "RED-UNJUDGED"))

    def test_error_before_regress(self):
        lines = (failing("TestOld") + [ev("run", "TestX"), out("TestX", "panic: boom\n"), ev("fail", "TestX")])
        result, _ = judge(["foo.TestX"], *lines)
        self.assertEqual(result, "RED-INVALID error foo.TestX")

    def test_unittest_error_kind(self):
        lines = [ev("run", "TestX"), ev("fail", "TestX", FailureKind="error"), ev("fail")]
        result, _ = judge(["foo.TestX"], *lines)
        self.assertEqual(result, "RED-INVALID error foo.TestX")
        lines = [ev("run", "TestX"), ev("fail", "TestX", FailureKind="assert"), ev("fail")]
        result, _ = judge(["foo.TestX"], *lines)
        self.assertEqual(result, "RED-OK")

    # AC-8
    def test_duration_lines(self):
        def timed(test, elapsed, package=PKG):
            extra = {} if elapsed is None else {"Elapsed": elapsed}
            return [ev("run", test, package), ev("fail", test, package, **extra)]

        def lines(planned, *evs):
            parsed = flowy_red.parse_events(stream(*[l for group in evs for l in group]))
            return flowy_red.duration_lines(planned, parsed)

        with self.subTest("a: two fast tests"):
            self.assertEqual(lines(["TestA", "TestB"], timed("TestA", 0.4), timed("TestB", 0.6)),
                             ["duration 1.0s total, 2 tests"])
        with self.subTest("b: one slow test"):
            self.assertEqual(lines(["TestA"], timed("TestA", 2.5)),
                             ["duration 2.5s total, 1 tests", "WARN slow test TestA 2.5s (over 2s)"])
        with self.subTest("c: exactly 2.0 s is not slow"):
            names = ["TestA", "TestB", "TestC", "TestD"]
            evs = [timed("TestA", 2.0)] + [timed(n, 2.0) for n in names[1:]]
            self.assertEqual(lines(names, *evs), ["duration 8.0s total, 4 tests"])
        with self.subTest("d: five slow tests, slow total"):
            names = [f"Test{i}" for i in range(5)]
            got = lines(names, *[timed(n, 2.1) for n in names])
            self.assertEqual(got[:1], ["duration 10.5s total, 5 tests"])
            self.assertEqual(got[1:6], [f"WARN slow test {n} 2.1s (over 2s)" for n in names])
            self.assertEqual(got[6:], ["WARN slow total 10.5s (over 10s)"])
        with self.subTest("e: no Elapsed"):
            self.assertEqual(lines(["TestA"], timed("TestA", None)), ["duration unavailable"])
        with self.subTest("f: Go parent counts once"):
            got = lines(["TestA"], timed("TestA", 3.0), timed("TestA/x", 1.5), timed("TestA/y", 1.5))
            self.assertEqual(got, ["duration 3.0s total, 1 tests", "WARN slow test TestA 3.0s (over 2s)"])
        with self.subTest("g: unplanned test is not counted"):
            got = lines(["TestA"], timed("TestA", 0.5), timed("TestOther", 30.0))
            self.assertEqual(got, ["duration 0.5s total, 1 tests"])


PLAN = """# Task 1

## Files
| File | New / changed | What |
|---|---|---|
| `foo.TestNotATest` | new | x |

## Tests first
| # | AC | Test (package.Name/sub) | Kind | Scenario | Expected |
|---|---|---|---|---|---|
| 1 | AC-1 | `foo.TestA` | unit | s | e |
| 2 | AC-1 | `foo.Test B/sub case` | Integration | s | e |
| 3 | AC-2 | tests.test_x.Class.method | unit, py | s | e |
| 4 | AC-3 |  | unit | s | e |
| 5 | AC-3 | `foo.TestE2E` | integration test | s | e |

## Steps
1. do
"""


class PlannedTestsTest(unittest.TestCase):
    def test_planned_tests_by_kind(self):
        self.assertEqual(flowy_red.planned_tests(PLAN, "unit"), ["foo.TestA", "tests.test_x.Class.method"])
        self.assertEqual(flowy_red.planned_tests(PLAN, "integration"), ["foo.Test_B/sub_case", "foo.TestE2E"])

    def test_no_section(self):
        self.assertEqual(flowy_red.planned_tests("# Task\n", "unit"), [])


def action_plan(*rows):
    """A plan with an Action column; rows: (name, kind, action)."""
    return ("## Tests first\n| # | AC | Test | Kind | Scenario | Expected | Action | Cost |\n|---|---|---|---|---|---|---|---|\n"
            + "".join(f"| {i} | AC-1 | `{n}` | {k} | a \\| b | e | {a} | unit |\n" for i, (n, k, a) in enumerate(rows, 1)))


class ExpectedResultTest(unittest.TestCase):
    """ADR 0058: each planned test has an expected result before the code."""

    def judge(self, plan, *lines, approved=(), exit_code=1):
        own, keep = flowy_red.plan_rows(plan, approved)
        events = flowy_red.parse_events(stream(*lines))
        result, details = flowy_red.verdict(own["unit"] + own["integration"], events, exit_code, keep=keep)
        return result, details

    def test_plan_rows(self):
        plan = action_plan(("foo.TestA", "unit", "`keep`"), ("foo.TestB", "integration", "change: x -> y"),
                           ("foo.TestC", "unit", "keep: proves it"), ("foo.TestC", "unit", "extend"),
                           ("foo.TestD", "unit", "new: keep none"))
        own, keep = flowy_red.plan_rows(plan, ["foo.TestA", "foo.TestB2"])
        self.assertEqual(flowy_red.kept_tests(plan), {"foo.TestA"})
        self.assertEqual(keep, set())  # an approved change of a kept test must fail first
        self.assertEqual(own["integration"], ["foo.TestB", "foo.TestB2"])
        self.assertNotIn("foo.TestB2", own["unit"])
        self.assertEqual(flowy_red.kept_tests(PLAN), set())  # no Action column

    def test_keep_rows(self):
        plan = action_plan(("foo.TestNew", "unit", "new: x"), ("foo.TestOld", "unit", "keep"))
        cases = [("passes", passing("TestOld"), "RED-OK"),
                 ("fails", failing("TestOld"), "RED-INVALID regress foo.TestOld"),
                 ("absent", [], "RED-INVALID missing foo.TestOld"),
                 ("skipped", [ev("run", "TestOld"), ev("skip", "TestOld")], "RED-INVALID missing foo.TestOld"),
                 ("error", [ev("run", "TestOld"), ev("fail", "TestOld", FailureKind="error")], "RED-INVALID error foo.TestOld")]
        for label, lines, expected in cases:
            with self.subTest(label):
                self.assertEqual(self.judge(plan, *failing("TestNew"), *lines)[0], expected)
        with self.subTest("the new test still has to fail"):
            self.assertEqual(self.judge(plan, *passing("TestNew"), *passing("TestOld"), exit_code=0)[0],
                             "RED-INVALID passes foo.TestNew")

    def test_keep_row_with_new_subtest(self):
        plan = action_plan(("foo.TestT", "unit", "keep"), ("foo.TestT/new", "unit", "new: x"))
        lines = [ev("run", "TestT"), *failing("TestT/new"), *passing("TestT/old")]
        self.assertEqual(self.judge(plan, *lines, ev("fail", "TestT"))[0], "RED-OK")
        broken = [ev("run", "TestT"), *failing("TestT/new"), *failing("TestT/old"), ev("fail", "TestT")]
        self.assertEqual(self.judge(plan, *broken)[0], "RED-INVALID regress foo.TestT")

    def test_feature_568(self):
        """The plan that could not go red: one row the old code passes, one contradicted test it does not list."""
        module = "tests.test_flowy_feature_pr"
        name = f"{module}.FeaturePrTest.test_".__add__
        run = [line for test, make in (("body", failing), ("status", failing), ("merged_pr", failing),
                                       ("all_merged", passing), ("first_merge", failing), ("other", passing))
               for line in make(f"FeaturePrTest.test_{test}", package=module)]
        rows = [(name("body"), "integration", "extend"), (name("status"), "integration", "new: x"),
                (name("merged_pr"), "integration", "extend")]
        old = [*rows, (name("all_merged"), "integration", "extend")]
        kept = [*rows, (name("all_merged"), "integration", "keep")]
        first = name("first_merge")
        result, details = self.judge(action_plan(*old), *run)
        self.assertEqual(result, f"RED-INVALID regress {first}")
        self.assertIn(f"passes {name('all_merged')}", details)
        self.assertEqual(self.judge(action_plan(*kept, (first, "integration", "change: Closes -> Part of")), *run)[0],
                         "RED-OK")
        self.assertEqual(self.judge(action_plan(*kept), *run, approved=[first])[0], "RED-OK")
        self.assertEqual(self.judge(action_plan(*kept), *run)[0], f"RED-INVALID regress {first}")


class MatchTest(unittest.TestCase):
    def test_name_matching(self):
        self.assertTrue(flowy_red.matches("foo.TestX/sub", PKG, "TestX/sub"))
        self.assertTrue(flowy_red.matches("test_x.Class.method", "tests.test_x", "Class.method"))
        self.assertFalse(flowy_red.matches("oo.TestX", PKG, "TestX"))
        self.assertFalse(flowy_red.matches("foo.TestXY", PKG, "TestX"))
        self.assertTrue(flowy_red.matches("m::tests::t", "app", "m::tests::t"))
        self.assertTrue(flowy_red.matches("app::m::tests::t", "app", "m::tests::t"))
        self.assertTrue(flowy_red.matches("my_app::m::t", "my-app", "m::t"))
        self.assertFalse(flowy_red.matches("tests::t", "app", "m::other_tests::t"))
        self.assertFalse(flowy_red.matches("m::tests::t", "app", "m::tests::t2"))
        self.assertTrue(flowy_red._in_package("app::m::t", "app"))
        self.assertFalse(flowy_red._in_package("m::t", "zzz"))


def cargo(*lines):
    return "\n".join(lines) + "\n"


def judge_cargo(planned, text, exit_code=101):
    events = flowy_red.parse_events(text)
    result, details = flowy_red.verdict(planned, events, exit_code, True)
    return result, "\n".join(details)


HEADER = "     Running unittests src/lib.rs (target/debug/deps/app-1a2b)"


def section(path, *body):
    return ["failures:", "", f"---- {path} stdout ----", *body, "", "failures:", f"    {path}", "",
            "test result: FAILED. 0 passed; 1 failed; 0 ignored"]


class CargoParseTest(unittest.TestCase):
    def test_cargo_verdicts(self):
        text = cargo(HEADER, "running 4 tests",
                     "test m::tests::a ... FAILED", "test m::tests::b ... ok", "test m::tests::c ... ignored",
                     "test m::tests::boom - should panic ... FAILED", "",
                     "failures:", "", "---- m::tests::a stdout ----",
                     "thread 'm::tests::a' panicked at src/m.rs:3:5:", "assertion failed: x", "",
                     "failures:", "    m::tests::a", "    m::tests::boom", "",
                     "test result: FAILED. 1 passed; 2 failed; 1 ignored")
        with self.subTest("red"):
            result, _ = judge_cargo(["m::tests::a", "m::tests::boom"], text)
            self.assertEqual(result, "RED-OK")
        ok_text = cargo(HEADER, "running 2 tests", "test m::tests::b ... ok", "test m::tests::c ... ignored",
                        "", "test result: ok. 1 passed; 0 failed; 1 ignored")
        for planned, expected in (("m::tests::b", "RED-INVALID passes m::tests::b"),
                                  ("m::tests::c", "RED-INVALID missing m::tests::c"),
                                  ("m::tests::zz", "RED-INVALID missing m::tests::zz")):
            with self.subTest(planned=planned):
                result, _ = judge_cargo([planned], ok_text, exit_code=0)
                self.assertEqual(result, expected)

    def test_cargo_panics(self):
        for message in ("assertion failed: x == 1", "not yet implemented", "not implemented",
                        "called `Option::unwrap()` on a `None` value", "panic: x"):
            with self.subTest(message=message):
                text = cargo(HEADER, "test m::tests::a ... FAILED",
                             *section("m::tests::a", "thread 'm::tests::a' panicked at src/m.rs:3:5:", message))
                result, _ = judge_cargo(["m::tests::a"], text)
                self.assertEqual(result, "RED-OK")
        with self.subTest("fatal"):
            text = cargo(HEADER, "running 1 test", "",
                         "thread 'm::tests::a' has overflowed its stack",
                         "fatal runtime error: stack overflow")
            result, _ = judge_cargo(["m::tests::a"], text, exit_code=134)
            self.assertEqual(result, "RED-INVALID error m::tests::a")

    def test_cargo_build_error(self):
        texts = (
            cargo("   Compiling app v0.1.0", "error[E0425]: cannot find value `x` in this scope",
                  " --> src/lib.rs:3:5", "",
                  "error: could not compile `app` (lib test) due to 1 previous error"),
            cargo("could not compile"),
        )
        for i, text in enumerate(texts):
            with self.subTest(i=i):
                result, details = judge_cargo(["m::tests::a"], text, exit_code=101)
                self.assertEqual(result, "RED-INVALID build")
                self.assertIn("build: ", details)
                if i == 0:
                    self.assertIn("cannot find value", details)

    def test_cargo_several_blocks(self):
        text = cargo(
            "     Running unittests src/lib.rs (target/debug/deps/app-11)", "running 4 tests",
            "test common::t ... ok", "test only::ok ... ok", "test only::ign ... ignored",
            "test result: ok. 2 passed; 0 failed; 1 ignored", "",
            "     Running tests/ui.rs (target/debug/deps/ui-22)", "running 3 tests",
            "test common::t ... FAILED", "test only::ok ... ok", "test ui::case ... ok",
            "test only::ign ... ignored",
            *section("common::t", "thread 'common::t' panicked at tests/ui.rs:1:1:", "boom"),
            "   Doc-tests app", "running 1 test", "test src/lib.rs - f (line 3) ... ok",
            "test result: ok. 1 passed; 0 failed")
        with self.subTest("any failed"):
            result, _ = judge_cargo(["common::t"], text)
            self.assertEqual(result, "RED-OK")
        with self.subTest("details"):
            _, details = judge_cargo(["common::t", "only::ok", "only::ign"], text)
            self.assertIn("passes only::ok", details)
            self.assertIn("missing only::ign", details)
        with self.subTest("package"):
            events = flowy_red.parse_events(text.replace("test common::t ... FAILED", "test common::t ... ok"))
            result, _ = flowy_red.verdict(["ui::case"], events, 0, True)
            self.assertEqual(result, "RED-INVALID passes ui::case")
            pkgs = {e["Package"] for e in events.events if e.get("Test") == "ui::case"}
            self.assertEqual(pkgs, {"ui"})
            pkgs = {e["Package"] for e in events.events if e.get("Test") == "src/lib.rs - f (line 3)"}
            self.assertEqual(pkgs, {"app"})

    def test_cargo_bare_name_abort(self):
        text = cargo(HEADER, "test t ... FAILED", "fatal runtime error: stack overflow")
        result, details = judge_cargo(["t"], text)
        self.assertEqual(result, "RED-INVALID error t", details)

    def test_cargo_captured_json_stdout(self):
        text = cargo(HEADER, "test m::t ... FAILED",
                     *section("m::t", "thread 'm::t' panicked at src/m.rs:1:1:", '{"Action":"save"}'))
        result, _ = judge_cargo(["m::t"], text)
        self.assertEqual(result, "RED-OK")

    def test_cargo_nested_runner_in_section(self):
        text = cargo(HEADER, "test m::t ... FAILED",
                     *section("m::t", "     Running target/debug/deps/nested-ab", "SIGSEGV"))
        result, details = judge_cargo(["m::t"], text)
        self.assertEqual(result, "RED-OK", details)

    def test_cargo_header_forms_and_suffixes(self):
        for header in ("     Running target/debug/deps/x-0a1b", "     Running tests/ui.rs (target/debug/deps/ui-0a1b)"):
            events = flowy_red.parse_events(cargo(header, "test m::t ... ok"))
            self.assertIn(header.split("deps/")[1].split("-")[0], {e.get("Package") for e in events.events})
        events = flowy_red.parse_events(cargo(HEADER, "test m::t ... ignored, not now"))
        result, _ = flowy_red.verdict(["m::t"], events, 0, True)
        self.assertEqual(result, "RED-INVALID missing m::t")
        result, details = judge_cargo(["m::t"], cargo(HEADER, "test m::t ... FAILED", "SIGSEGV: invalid memory"))
        self.assertEqual(result, "RED-INVALID error m::t", details)

    def test_cargo_zero_tests(self):
        text = cargo("     Running unittests src/lib.rs (target/debug/deps/app-11)", "", "running 0 tests", "",
                     "test result: ok. 0 passed; 0 failed; 0 ignored",
                     "     Running tests/ui.rs (target/debug/deps/ui-22)", "", "running 0 tests", "",
                     "test result: ok. 0 passed; 0 failed; 0 ignored")
        events = flowy_red.parse_events(text)
        result, _ = flowy_red.verdict(["m::tests::a"], events, 0, True)
        self.assertEqual(result, "RED-INVALID missing m::tests::a")

    def test_unknown_format(self):
        with self.assertRaises(flowy_red.Unreadable):
            flowy_red.parse_events("make: *** [all] Error 1\n")
