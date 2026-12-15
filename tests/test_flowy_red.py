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


class MatchTest(unittest.TestCase):
    def test_name_matching(self):
        self.assertTrue(flowy_red.matches("foo.TestX/sub", PKG, "TestX/sub"))
        self.assertTrue(flowy_red.matches("test_x.Class.method", "tests.test_x", "Class.method"))
        self.assertFalse(flowy_red.matches("oo.TestX", PKG, "TestX"))
        self.assertFalse(flowy_red.matches("foo.TestXY", PKG, "TestX"))
