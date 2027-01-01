import json
import os
import pathlib
import subprocess
import unittest
import tempfile
import unittest.mock

from tests.analyze_inproc import run_analyze
from tests.helpers import feature_skill_text, git_repo, run, run_env, write
from tests.test_flowy_route import ELIGIBLE_PLAN, with_fact
from tests.state_helper import write_state

SPECS = "# Specs\n## Acceptance criteria\n- **AC-1** a\n- **AC-2** b\n## Scope\n"
PLAN = """## Tasks
| # | Task | Depends on | Base | Review | Branch |
|---|---|---|---|---|---|
| 1 | one | - | main | fast | b1 |

## AC coverage
| AC | Task | Tests |
|---|---|---|
| AC-1 | 1 | T |
| AC-2 | 1 | T |
"""
TASK = """---
task: 1
branch: b1
base: main
review: fast
---
## Goal
x; ACs covered: AC-1, AC-2
## Files
| File | New / changed | What |
|---|---|---|
| `src/a.py` | changed | x |
## Tests first
| # | AC | Test | Kind | Scenario | Expected | Action | Cost |
|---|---|---|---|---|---|---|---|
| 1 | AC-1 | tests.test_a.T.test_one | unit | s | e | new: x | unit |
| 2 | AC-2 | tests.test_a.T.test_two | unit | s | e | new: x | unit |
"""
FILES = """## Files
| File | New / changed | What |
|---|---|---|
| `src/a.py` | changed | x |
"""


class AnalyzeFixture:
    """A feature folder with one consistent task in the checkout `self.repo`."""

    def build(self, tmp):
        self.tmp = tmp
        self.repo = pathlib.Path(self.tmp.name)
        write(self.repo, "src/a.py", "")
        self.feat = self.repo / "feat"
        write(self.feat, "0_specs.md", SPECS)
        write(self.feat, "1_plan.md", PLAN)
        write(self.feat, "tasks/1/0_plan.md", TASK)
        env = unittest.mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.repo / "xdg-default"),
                                                           "HOME": str(self.repo / "home")})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(self.tmp.cleanup)

    def task_with_rows(self, n, extra=""):
        head = TASK.split("## Tests first")[0]
        rows = "".join(f"| {k} | AC-{1 + k % 2} | tests.test_a.T.test_{k} | unit | s | e | new: x | unit |\n" for k in range(1, n + 1))
        return (head + "## Tests first\n| # | AC | Test | Kind | Scenario | Expected | Action | Cost |\n|---|---|---|---|---|---|---|---|\n"
                + rows + extra)

    def adr_task(self, row, extra=""):
        return TASK.replace("| `src/a.py` | changed | x |\n", "| `src/a.py` | changed | x |\n" + row + "\n" + extra)


class FlowyAnalyzeTest(AnalyzeFixture, unittest.TestCase):
    """Decisions of flowy-analyze, run in process (tests/analyze_inproc.py)."""

    def setUp(self):
        self.build(tempfile.TemporaryDirectory())

    def analyze(self):
        return run_analyze(self.feat, self.repo)

    def analyze_isolated(self, feat, xdg):
        with unittest.mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(xdg)}):
            rc, out = run_analyze(feat, self.repo)
        return rc, out, ""

    ROW1 = "| 1 | AC-1 | tests.test_a.T.test_one | unit | s | e | new: x | unit |"
    ROW2 = "| 2 | AC-2 | tests.test_a.T.test_two | unit | s | e | new: x | unit |"
    OLD_HEAD = "| # | AC | Test | Kind | Scenario | Expected | Action | Cost |\n|---|---|---|---|---|---|---|---|"

    COST_HEAD = "| # | AC | Test | Kind | Scenario | Expected | Action | Cost |\n|---|---|---|---|---|---|---|---|"

    def module_row_repo(self):
        """A repo with a test module, and a task whose Files adds a Python and a Go test file."""
        write(self.repo, "tests/test_a.py", "")
        return TASK.replace("| `src/a.py` | changed | x |\n",
                            "| `src/a.py` | changed | x |\n| `tests/test_a.py` | changed | x |\n"
                            "| `tests/test_new.py` | new | x |\n"
                            "| `internal/foo/foo_test.go` | new | x |\n")

    def rows_about_tests(self, task, name, row=1):
        old = {1: "tests.test_a.T.test_one", 2: "tests.test_a.T.test_two"}[row]
        kind = " | unit | s | e |"
        new = f"{name} | {'integration' if row == 2 else 'unit'} | s | e |"
        write(self.feat, "tasks/1/0_plan.md", task.replace(old + kind, new))
        rc, out = self.analyze()
        return rc, out, [line for line in out if line.startswith("FAIL task ")]

    def assert_one_row_refused(self, rc, out, failed, name):
        self.assertEqual(rc, 1, out)
        self.assertEqual(len(failed), 1, out)
        self.assertTrue(failed[0].startswith("FAIL task 1: "), out)
        for expected in (name, "module.Class.test_name"):
            self.assertIn(expected, failed[0])

    @staticmethod
    def kind_line(row, test, kind):
        return (f"FAIL task 1: 'Tests first' row {row} ({test}) has Kind '{kind}'; "
                "only unit or integration is allowed")

    def fail_lines(self, out):
        return [x for x in out if x.startswith("FAIL task ")]

    def red_task(self, front="", actions=("new: x",)):
        rows = "".join(f"| {i} | AC-{i} | tests.test_a.T.test_{n} | unit | s | e | {a} | unit |\n"
                       for i, (n, a) in enumerate(zip(("one", "two"), actions), 1))
        text = TASK.replace("review: fast\n", "review: fast\n" + front)
        head = text.split("## Tests first")[0]
        return (head + "## Tests first\n| # | AC | Test | Kind | Scenario | Expected | Action | Cost |\n"
                "|---|---|---|---|---|---|---|---|\n" + rows)

    def cost_task(self, c1="unit", c2="unit", extra="", third=None, head=None, rows=None):
        scenario = lambda c: "Boundary: a real CLI process" if c.strip("`").lower() in ("ui", "integration") else "s"
        r1 = f"| 1 | AC-1 | tests.test_a.T.test_one | unit | {scenario(c1)} | e | new: x | {c1} |"
        r2 = f"| 2 | AC-2 | tests.test_a.T.test_two | unit | {scenario(c2)} | e | new: x | {c2} |"
        text = TASK.replace(self.OLD_HEAD, head or self.COST_HEAD).replace(self.ROW1, rows[0] if rows else r1) \
                   .replace(self.ROW2, (rows[1] if rows else r2) + ("\n" + third if third else ""))
        return text + extra

    def test_consistent_feature_passes(self):
        rc, out = self.analyze()
        self.assertEqual(rc, 0, out)
        self.assertEqual(out, ["PASS analyze: 2 ACs, 1 tasks, 0 fail, 0 warn"])

    def test_ac_to_test_map_warns(self):
        def row(n, acs):
            return f"| {n} | {acs} | tests.test_a.T.test_{n} | unit | s | e | new: x | unit |\n"
        def row3(acs):
            return row(3, acs).replace("test_3", "test_three")
        none_warn = "WARN task 1: 'Tests first' row 3 (tests.test_a.T.test_three) names no AC"
        ac1_warn = "WARN task 1: AC-1 has 3 tests in 'Tests first' (more than 2)"
        cases = [
            ("a", "", False, []),
            ("b", row3("-"), False, [none_warn]),
            ("c", row3("AC-1") + row(4, "AC-1").replace("test_4", "test_four"), False, [ac1_warn]),
            ("d", row3("AC-1"), False, []),
            ("e", row3("AC-1, AC-2") + row(4, "AC-1").replace("test_4", "test_four"), False, [ac1_warn]),
            ("f", row3("-"), True, []),
        ]
        for tag, extra, merged, expected in cases:
            with self.subTest(tag):
                write(self.feat, "tasks/1/0_plan.md", TASK + extra)
                state = self.feat / "state.json"
                if merged:
                    write_state(self.feat, {"tasks": {"1": {"stage": "merged"}}})
                elif state.exists():
                    state.unlink()
                rc, out, err = self.analyze_isolated(self.feat, self.repo / "xdg")
                self.assertEqual(rc, 0, out)
                self.assertEqual([x for x in out if x.startswith("WARN task 1:")], expected, out)
                self.assertFalse([x for x in out if x.startswith("FAIL")], out)
                if not expected:
                    self.assertEqual(out, ["PASS analyze: 2 ACs, 1 tasks, 0 fail, 0 warn"])

    def test_new_plan_sections_pass(self):
        sections = """## Consumers
| Changed item | Writers | Named readers (count) | Expected behaviour |
|---|---|---|---|
| 1 | a | b (1) | c |

## Invariants
| Invariant | Owning task | Tasks that must keep it | Breaking example | Observable check |
|---|---|---|---|---|
| AC-9 holds | 1 | 1 | x | y |

## Complexity
RAISED: two paths
| 1 | goal |
| AC-9 | cut |

"""
        write(self.feat, "1_plan.md", PLAN.replace("## Tasks\n", sections + "## Tasks\n"))
        write(self.feat, "tasks/1/0_plan.md",
              TASK + "## Invariants\n- Owns: AC-9 holds\n- Must keep: none\n- Adds: a stored copy\n")
        rc, out = self.analyze()
        self.assertEqual(rc, 0, out)
        self.assertEqual(out, ["PASS analyze: 2 ACs, 1 tasks, 0 fail, 0 warn"])

    def test_reports_each_kind_of_gap(self):
        write(self.feat, "0_specs.md", SPECS.replace("## Scope", "- **AC-3** c\n## Scope"))
        write(self.feat, "1_plan.md", PLAN.replace("| 1 | one | - |", "| 1 | one | 9 |"))
        write(self.feat, "tasks/1/0_plan.md",
              TASK.replace("`src/a.py` | changed", "`src/missing.py` | changed")
                  .replace(FlowyAnalyzeTest.ROW2 + "\n", ""))
        rc, out = self.analyze()
        self.assertEqual(rc, 1)
        for expected in ("1_plan.md: AC-3 missing from the AC coverage table",
                         "task 1: depends on unknown task 9",
                         "task 1: AC-2 has no row in 'Tests first'",
                         "task 1: src/missing.py is marked changed but does not exist in the repo",
                         "AC-3: covered by no task plan (Goal)"):
            self.assertIn(f"FAIL {expected}", out)

    def test_an_ac_named_only_in_a_note_has_no_row(self):
        write(self.feat, "tasks/1/0_plan.md",
              TASK.replace(FlowyAnalyzeTest.ROW2 + "\n", "") + "\nNote: AC-2 has no test here.\n")
        rc, out = self.analyze()
        self.assertEqual(rc, 1)
        self.assertIn("FAIL task 1: AC-2 has no row in 'Tests first'", out)

    def test_plan_base_differs_from_state_warns(self):
        for state_base, feature_branch, warns in (("epic/x", None, True), ("epic/x", "epic/x", False),
                                                  ("main", None, False)):
            with self.subTest(state_base=state_base, feature_branch=feature_branch):
                state = {"tasks": {"1": {"stage": "todo", "base": state_base}}}
                if feature_branch:
                    state["branch"] = feature_branch
                write_state(self.feat, state)
                rc, out = self.analyze()
                self.assertEqual(rc, 0, out)
                found = [x for x in out if x.startswith("WARN task 1:") and "base" in x]
                if warns:
                    self.assertEqual(len(found), 1, out)
                    self.assertIn("epic/x", found[0])
                    self.assertIn("main", found[0])
                else:
                    self.assertEqual(found, [], out)
        write_state(self.feat, {"tasks": {"1": {"stage": "merged", "base": "epic/x"}}})
        rc, out = self.analyze()
        self.assertEqual([x for x in out if "base" in x], [], out)

    def test_plan_base_missing_prints_failure_not_crash(self):
        write_state(self.feat, {"tasks": {"1": {"stage": "todo", "base": "epic/x"}}})
        write(self.feat, "tasks/1/0_plan.md", TASK.replace("base: main\n", ""))
        rc, out = self.analyze()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL task 1: frontmatter 'base' is empty", out)
        self.assertTrue(any(x.startswith("FAIL analyze") or x.startswith("FAIL") for x in out), out)

    def test_plan_base_quoted_and_explicit_stack_mismatch(self):
        write_state(self.feat, {"tasks": {"1": {"stage": "todo", "base": "main"}}})
        write(self.feat, "tasks/1/0_plan.md", TASK.replace("base: main", 'base: "main"'))
        rc, out = self.analyze()
        self.assertEqual([x for x in out if x.startswith("WARN") and "base" in x], [], out)
        state = {"branch": "epic/demo", "tasks": {"1": {"stage": "todo", "base": "epic/demo"}}}
        write_state(self.feat, state)
        write(self.feat, "tasks/1/0_plan.md", TASK.replace("base: main", "base: feature/dep"))
        rc, out = self.analyze()
        self.assertEqual(len([x for x in out if x.startswith("WARN task 1:") and "base" in x]), 1, out)

    def test_dependency_cycle_fails(self):
        plan = PLAN.replace("| 1 | one | - |", "| 1 | one | 2 |").replace(
            "| 1 | one | 2 | main | fast | b1 |", "| 1 | one | 2 | main | fast | b1 |\n| 2 | two | 1 | main | fast | b2 |")
        write(self.feat, "1_plan.md", plan)
        write(self.feat, "tasks/2/0_plan.md", TASK.replace("task: 1", "task: 2"))
        rc, out = self.analyze()
        self.assertEqual(rc, 1)
        self.assertIn("FAIL 1_plan.md: the 'Depends on' column has a cycle", out)

    def test_analyze_fails_refused_rows(self):
        cases = {
            "no Files section": ("", "Files"),
            "empty table": ("## Files\n| File | New / changed | What |\n|---|---|---|\n", "Files"),
            "glob": (FILES.replace("`src/a.py`", "`src/*.py`"), "src/*.py"),
            "two paths in a cell": (FILES.replace("`src/a.py`", "`src/a.py`, `src/b.py`"), "src/b.py"),
            "existing directory": (FILES.replace("`src/a.py`", "`src`"), "src"),
        }
        for name, (files, named) in cases.items():
            write(self.feat, "tasks/1/0_plan.md", TASK.replace(FILES, files))
            for stage in (None, "todo", "implementation", "merged", "released", "closed"):
                with self.subTest(name, stage=stage):
                    state = self.feat / "state.json"
                    state.unlink(missing_ok=True)
                    if stage:
                        write_state(self.feat, {"tasks": {"1": {"stage": stage}}})
                    rc, out = self.analyze()
                    failed = [line for line in out if line.startswith("FAIL ")]
                    if stage in ("merged", "released", "closed"):
                        self.assertEqual((rc, failed), (0, []), out)
                    else:
                        self.assertEqual(rc, 1, out)
                        self.assertTrue(any(x.startswith("FAIL task 1: ") and named in x for x in failed), out)

    def test_refuses_rows_that_name_no_single_test(self):
        task = self.module_row_repo()
        names = ("tests.test_a", "tests.test_new", "test_new", "tests/test_a.py", "tests.test_a.T",
                 "tests.test_a.TestFoo", "tests/test_a.T", "tests/test_a.TestFoo",
                 "internal/foo/foo_test.go", "internal/foo")
        for name, row in [(name, 1) for name in names] + [("tests.test_a", 2)]:
            with self.subTest(name, row=row):
                rc, out, failed = self.rows_about_tests(task, name, row)
                self.assert_one_row_refused(rc, out, failed, name)
                self.assertIn("crate::mod::test", failed[0])
        for name in ("x" * 5000, "tests." + "x" * 5000):
            with self.subTest("long name", start=name[:6]):
                rc, out, failed = self.rows_about_tests(task, name)
                self.assertNotIn("Traceback", "\n".join(out))
                self.assertEqual((rc, failed), (0, []), out[-3:])

    def test_refuses_dotted_package_folders(self):
        task = self.module_row_repo()
        write(self.repo, "tests/fixtures/data.json", "")
        for name in ("tests.fixtures", "internal.foo"):
            with self.subTest(name):
                self.assert_one_row_refused(*self.rows_about_tests(task, name), name)

    def test_refuses_paths_that_look_like_go_tests(self):
        task = self.module_row_repo().replace(
            "| `tests/test_new.py` | new | x |\n",
            "| `tests/test_new.py` | new | x |\n| `Tests/test_b.py` | new | x |\n"
            "| `Examples/foo_test.go` | new | x |\n")
        for name in ("Tests/test_b.py", "Examples/foo_test.go", "Tests"):
            with self.subTest(name):
                self.assert_one_row_refused(*self.rows_about_tests(task, name), name)

    def test_refuses_an_existing_folder_with_nothing_in_files(self):
        write(self.repo, "tests/test_a.py", "")
        task = TASK.replace("| `src/a.py` | changed | x |\n",
                            "| `src/a.py` | changed | x |\n| `tests/test_a.py` | changed | x |\n")
        self.assert_one_row_refused(*self.rows_about_tests(task, "tests"), "tests")

    def test_accepts_go_test_beside_a_python_file_of_the_package_name(self):
        task = self.module_row_repo().replace(
            "| `internal/foo/foo_test.go` | new | x |\n",
            "| `internal/foo/foo_test.go` | new | x |\n| `internal/bar/bar_test.go` | new | x |\n")
        write(self.repo, "internal/foo.py", "")
        write(self.repo, "internal/bar.py", "")
        write(self.repo, "internal/bar/bar.go", "")
        for name in ("internal/foo.TestParse", "internal/bar.TestParse"):
            with self.subTest(name):
                rc, out, failed = self.rows_about_tests(task, name)
                self.assertEqual((rc, failed), (0, []), out)

    def test_accepts_single_test_names(self):
        task = self.module_row_repo()
        for name in ("tests.test_a.T.test_one", "tests.test_a.test_one", "T.test_one", "test_one",
                     "internal/foo.TestParse", "internal/foo.TestParse/reads_a.py", "foo.TestA", "TestA/ok",
                     "`tests.test_a.T.test_one`"):
            with self.subTest(name):
                rc, out, failed = self.rows_about_tests(task, name)
                self.assertEqual((rc, failed), (0, []), out)
        rust = task.replace("| `src/a.py` | changed | x |\n", "| `src/a.py` | changed | x |\n| `app/src/m.rs` | new | x |\n")
        for name in ("app::m::tests::t", "m::t"):
            with self.subTest("Rust " + name):
                rc, out, failed = self.rows_about_tests(rust, name)
                self.assertEqual((rc, failed), (0, []), out)

    def test_refuses_a_test_name_without_its_package(self):
        base = self.module_row_repo()
        write(self.repo, "tests/__init__.py", "")
        write(self.repo, "tests/sub/__init__.py", "")

        def with_files(*rows):
            extra = "".join(f"| `{p}` | {k} | x |\n" for p, k in rows)
            return base.replace("| `src/a.py` | changed | x |\n", "| `src/a.py` | changed | x |\n" + extra)

        def fails(task, name, full):
            rc, out, failed = self.rows_about_tests(task, name)
            self.assertEqual(rc, 1, out)
            self.assertEqual(len(failed), 1, out)
            self.assertTrue(failed[0].startswith("FAIL task 1: "), out)
            self.assertIn(full, failed[0])

        def clean(task, name):
            rc, out, failed = self.rows_about_tests(task, name)
            self.assertEqual((rc, failed), (0, []), out)

        with self.subTest("short name"):
            fails(base, "test_a.T.test_one", "tests.test_a.T.test_one")
        with self.subTest("full id"):
            clean(base, "tests.test_a.T.test_one")
        with self.subTest("nested packages"):
            task = with_files(("tests/sub/test_b.py", "new"))
            for name in ("test_b.T.t", "sub.test_b.T.t"):
                fails(task, name, "tests.sub.test_b.T.t")
        with self.subTest("folder not a package"):
            clean(with_files(("tests/e2e/test_c.py", "new")), "test_c.T.t")
        with self.subTest("new package"):
            fails(with_files(("pkg/__init__.py", "new"), ("pkg/test_d.py", "new")), "test_d.T.t", "pkg.test_d.T.t")
        with self.subTest("not in Files"):
            write(self.repo, "tests/test_e.py", "")
            fails(base, "test_e.T.t", "tests.test_e.T.t")
        with self.subTest("one candidate outside a package"):
            clean(with_files(("scripts/test_a.py", "new")), "test_a.T.test_one")

    def test_refuses_a_test_name_without_its_package(self):
        base = self.module_row_repo()
        write(self.repo, "tests/__init__.py", "")
        write(self.repo, "tests/sub/__init__.py", "")
        write(self.repo, "tests/test_e.py", "")
        write_state(self.feat, {"tasks": {"1": {"stage": "todo"}}})

        def files(*rows):
            extra = "".join(f"| `{r}` | new | x |\n" for r in rows)
            return base.replace("| `src/a.py` | changed | x |\n", "| `src/a.py` | changed | x |\n" + extra)

        def fails(task, name, full):
            rc, out, failed = self.rows_about_tests(task, name)
            self.assertEqual(rc, 1, out)
            self.assertEqual(len(failed), 1, out)
            self.assertTrue(failed[0].startswith("FAIL task 1: "), out)
            self.assertIn(full, failed[0])

        def clean(task, name):
            rc, out, failed = self.rows_about_tests(task, name)
            self.assertEqual((rc, failed), (0, []), out)

        with self.subTest("short name"):
            fails(base, "test_a.T.test_one", "tests.test_a.T.test_one")
        with self.subTest("full id"):
            clean(base, "tests.test_a.T.test_one")
        with self.subTest("nested packages"):
            task = files("tests/sub/test_b.py")
            for name in ("test_b.T.t", "sub.test_b.T.t"):
                fails(task, name, "tests.sub.test_b.T.t")
        with self.subTest("folder not a package"):
            clean(files("tests/e2e/test_c.py"), "test_c.T.t")
        with self.subTest("new package"):
            fails(files("pkg/__init__.py", "pkg/test_d.py"), "test_d.T.t", "pkg.test_d.T.t")
        with self.subTest("not in Files"):
            fails(base, "test_e.T.t", "tests.test_e.T.t")
        with self.subTest("one candidate outside a package"):
            clean(files("scripts/test_a.py"), "test_a.T.test_one")

    def test_test_file_not_in_files(self):
        def with_files(*rows):
            extra = "".join("| `{}` | {} | x |\n".format(*r.split(" | ")) for r in rows)
            return TASK.replace("| `src/a.py` | changed | x |\n", "| `src/a.py` | changed | x |\n" + extra)

        def check(task, name, stage="todo"):
            write_state(self.feat, {"tasks": {"1": {"stage": stage}}})
            task = task.replace("tests.test_a.T.test_two | unit", "T.test_two | unit")
            return self.rows_about_tests(task, name)

        def assert_one(rc, out, failed, expected):
            self.assertEqual(rc, 1, out)
            self.assertEqual(failed, [f"FAIL task 1: {expected}"], out)

        def assert_clean(rc, out, failed):
            self.assertEqual((rc, failed), (0, []), out)

        not_in_files = ("'Tests first' row tests.test_a.T.test_one is in tests/test_a.py, "
                        "which is not in Files")
        with self.subTest("rust row without an .rs Files row"):
            rc, out, failed = check(with_files(), "app::m::tests::t")
            self.assertEqual(rc, 1, out)
            self.assertEqual(failed, ["FAIL task 1: 'Tests first' row app::m::tests::t is a Rust test, "
                                      "and Files has no .rs row"], out)
            rc, out, failed = check(with_files("app/src/m.rs | new"), "app::m::tests::t")
            self.assertEqual((rc, failed), (0, []), out)
        with self.subTest("a: file on disk, not in Files"):
            write(self.repo, "tests/test_a.py", "")
            assert_one(*check(with_files(), "tests.test_a.T.test_one"), not_in_files)
        with self.subTest("b: file on disk and in Files"):
            assert_clean(*check(with_files("tests/test_a.py | changed"), "tests.test_a.T.test_one"))
        with self.subTest("c: new file in Files, not on disk"):
            assert_clean(*check(with_files("tests/test_new.py | new"), "tests.test_new.T.test_x"))
        with self.subTest("d: Files row in a service subfolder"):
            (self.repo / "tests/test_a.py").unlink()
            assert_clean(*check(with_files("svc/tests/test_a.py | new"), "tests.test_a.T.test_one"))
        with self.subTest("e: file nowhere, tests/ is a repo folder"):
            write(self.repo, "tests/other.txt", "")
            assert_one(*check(with_files(), "tests.test_gone.T.test_x"),
                       "'Tests first' row tests.test_gone.T.test_x names a test file that does not exist "
                       "and is not in Files")
        with self.subTest("f: first part is no repo folder"):
            assert_clean(*check(with_files(), "nope.test_gone.T.test_x"))
        with self.subTest("g: Go package on disk, no _test.go row"):
            write(self.repo, "internal/bar/bar.go", "")
            rc, out, failed = check(with_files(), "internal/bar.TestParse")
            self.assertEqual((rc, len(failed)), (1, 1), out)
            for expected in ("internal/bar.TestParse", "internal/bar", "_test.go row"):
                self.assertIn(expected, failed[0])
        with self.subTest("h: Go package with a _test.go row"):
            assert_clean(*check(with_files("internal/bar/bar_test.go | new"), "internal/bar.TestParse"))
        with self.subTest("i: Go sub-test name with a dot, no folder"):
            assert_clean(*check(with_files(), "internal/foo.TestParse/reads_a.py"))
        with self.subTest("j: Go form is checked first"):
            rc, out, failed = check(with_files(), "tests.TestParse")
            self.assertEqual((rc, len(failed)), (1, 1), out)
            self.assertIn("Go package tests", failed[0])
            self.assertIn("_test.go row", failed[0])
            self.assertNotIn("test file", failed[0])
        with self.subTest("m: repo folder named like the package's last part"):
            write(self.repo, "config/x.txt", "")
            assert_clean(*check(with_files("internal/config/config_test.go | new"), "config.TestLoad"))
        with self.subTest("n: Go split with a dotted sub-test name"):
            name = "internal/bar.TestParse/reads_a.py"
            assert_clean(*check(with_files("internal/bar/bar_test.go | new"), name))
            rc, out, failed = check(with_files(), name)
            self.assertEqual((rc, len(failed)), (1, 1), out)
            self.assertIn("Go package internal/bar", failed[0])
        for name in ("test_one", "T.test_one"):
            with self.subTest("k: unplaceable name", name=name):
                assert_clean(*check(with_files(), name))
        write(self.repo, "tests/test_a.py", "")
        for stage in ("merged", "released", "closed"):
            with self.subTest("l: finished task", stage=stage):
                assert_clean(*check(with_files(), "tests.test_a.T.test_one", stage))

    def test_adr_index_rule_silent_cases(self):
        adr = "| `docs/adr/0007-x.md` | new | x |"
        cases = {
            "a: index row present": (adr, "| `docs/adr/README.md` | changed | x |\n", ["docs/adr/README.md"], None),
            "b: no index in the repo": (adr, "", ["docs/adr/0001-y.md"], None),
            "c: no ADR folder": (adr, "", [], None),
            "d: row is changed": ("| `docs/adr/0007-x.md` | changed | x |", "",
                                  ["docs/adr/README.md", "docs/adr/0007-x.md"], None),
            "e: not a numbered ADR": ("| `docs/adr/template.md` | new | x |",
                                      "| `docs/adr/README.md` | new | x |\n", ["docs/adr/0001-y.md"], None),
            "f: merged task": (adr, "", ["docs/adr/README.md"], "merged"),
        }
        for name, (row, extra, files, stage) in cases.items():
            with self.subTest(name):
                for f in ("docs/adr/README.md", "docs/adr/0001-y.md", "docs/adr/0007-x.md"):
                    (self.repo / f).unlink(missing_ok=True)
                for f in files:
                    write(self.repo, f, "")
                (self.feat / "state.json").unlink(missing_ok=True)
                if stage:
                    write_state(self.feat, {"tasks": {"1": {"stage": stage}}})
                write(self.feat, "tasks/1/0_plan.md", self.adr_task(row, extra))
                rc, out = self.analyze()
                self.assertEqual(rc, 0, out)
                self.assertFalse([line for line in out if "the ADR index" in line], out)

    def test_module_row_of_finished_task_is_not_reported(self):
        task = self.module_row_repo()
        for stage in ("merged", "released", "closed", "todo"):
            with self.subTest(stage):
                write_state(self.feat, {"tasks": {"1": {"stage": stage}}})
                rc, out, failed = self.rows_about_tests(task, "tests.test_a")
                if stage == "todo":
                    self.assert_one_row_refused(rc, out, failed, "tests.test_a")
                else:
                    self.assertEqual((rc, failed), (0, []), out)

    def test_analyze_fails_on_home_path(self):
        home = str(self.repo / "home")
        bad = f"see {home}/git/x/a.py\n"
        write(self.feat, "0_specs.md", SPECS + "\n\n" + bad)
        write(self.feat, "1_plan.md", PLAN + "\n\n" + bad)
        write(self.feat, "adr/0001-x.md", "# x\n\n" + bad)
        write(self.feat, "tasks/1/0_plan.md", TASK + "\n" + bad)
        for stage in ("todo", "merged", "released", "closed"):
            with self.subTest(stage):
                write_state(self.feat, {"tasks": {"1": {"stage": stage}}})
                rc, out = self.analyze()
                hits = [x for x in out if "home path" in x]
                self.assertEqual(rc, 1, out)
                for prefix in ("FAIL 0_specs.md:", "FAIL 1_plan.md:", "FAIL adr/0001-x.md:"):
                    self.assertEqual(len([x for x in hits if x.startswith(prefix)]), 1, out)
                task = [x for x in hits if x.startswith("FAIL task 1: tasks/1/0_plan.md:")]
                self.assertEqual(len(task), 1 if stage == "todo" else 0, out)
        with self.subTest("tilde only"):
            for rel, text in (("0_specs.md", SPECS), ("1_plan.md", PLAN), ("tasks/1/0_plan.md", TASK)):
                write(self.feat, rel, text + "\nsee ~/x\n")
            write(self.feat, "adr/0001-x.md", "# x\n\nsee ~/x\n")
            write_state(self.feat, {"tasks": {"1": {"stage": "todo"}}})
            rc, out = self.analyze()
            self.assertEqual([x for x in out if "home path" in x], [], out)

    def test_refuses_tests_first_kinds_other_than_unit_or_integration(self):
        cases = [(k, f"| 1 | AC-1 | tests.test_a.T.test_one | {k} | s | e | new: x | unit |")
                 for k in ("manual", "", "unit test", "integration-only", "unit, integration", "**unit**")]
        cases.append(("", "| 1 | AC-1 | tests.test_a.T.test_one |"))
        for kind, row in cases:
            with self.subTest(kind=kind, row=row):
                (self.feat / "state.json").unlink(missing_ok=True)
                task = TASK.replace(self.ROW1, row)
                if row.count("|") < 8:
                    task = task.replace(self.OLD_HEAD, "| # | AC | Test | Kind | Scenario | Expected |\n|---|---|---|---|---|---|")
                    task = task.replace(self.ROW2, "| 2 | AC-2 | tests.test_a.T.test_two | unit | s | e |")
                write(self.feat, "tasks/1/0_plan.md", task)
                rc, out = self.analyze()
                self.assertEqual(rc, 1, out)
                self.assertEqual(self.fail_lines(out),
                                 [self.kind_line(1, "tests.test_a.T.test_one", kind)], out)

    def test_red_exemption_values(self):
        ok = "red: none\nred_reason: perf\n"
        cases = [("absent", "", True), ("none with reason", ok, True),
                 ("None", "red: None\nred_reason: r\n", False),
                 ("none # x", "red: none # x\nred_reason: r\n", False),
                 ("maybe", "red: maybe\nred_reason: r\n", False),
                 ("empty", "red:\nred_reason: r\n", False),
                 ("none without reason", "red: none\n", False),
                 ("none with empty reason", "red: none\nred_reason:\n", False)]
        for label, front, valid in cases:
            with self.subTest(label):
                (self.feat / "state.json").unlink(missing_ok=True)
                write(self.feat, "tasks/1/0_plan.md", self.red_task(front, ("new: a", "new: b")))
                rc, out = self.analyze()
                fails = [x for x in out if x.startswith("FAIL task 1:") and "red" in x]
                if valid:
                    self.assertEqual((rc, fails), (0, []), out)
                else:
                    self.assertEqual(rc, 1, out)
                    self.assertEqual(len(fails), 1, out)

    def test_all_extend_warns(self):
        warn = "WARN task 1:"
        cases = [("all extend", "", ("extend: a", "extend: b"), True),
                 ("all extend backticks", "", ("`extend`", "`Extend`"), True),
                 ("mixed new", "", ("extend: a", "new: b"), False),
                 ("mixed replace", "", ("replace: a", "extend: b"), False),
                 ("extend and keep", "", ("extend: a", "keep"), False),
                 ("exempt", "red: none\nred_reason: perf\n", ("extend: a", "extend: b"), False)]
        for label, front, actions, expect in cases:
            with self.subTest(label):
                (self.feat / "state.json").unlink(missing_ok=True)
                write(self.feat, "tasks/1/0_plan.md", self.red_task(front, actions))
                rc, out = self.analyze()
                warns = [x for x in out if x.startswith(warn)]
                self.assertEqual(rc, 0, out)
                self.assertEqual(len(warns), 1 if expect else 0, out)
                if expect:
                    self.assertIn("red: none", warns[0])

    def test_all_keep_fails(self):
        for front, code in (("", 1), ("red: none\nred_reason: perf\n", 0)):
            with self.subTest(front):
                (self.feat / "state.json").unlink(missing_ok=True)
                write(self.feat, "tasks/1/0_plan.md", self.red_task(front, ("keep", "`keep`: b")))
                rc, out = self.analyze()
                self.assertEqual(rc, code, out)
                self.assertEqual(any("no test fails first" in x for x in out), bool(code), out)

    def test_red_text_in_forms(self):
        root = pathlib.Path(__file__).resolve().parent.parent / "skills"
        form = (root / "flowy-feature/forms/task_plan.md").read_text()
        front = form.split("---")[1]
        self.assertIn("red: none", front)
        self.assertIn("red_reason", front)
        self.assertTrue([l for l in form.split("## Tests first")[1].splitlines() if "red: none" in l])
        tests = (root / "flowy-task/tick/tests.md").read_text()
        self.assertTrue([l for l in tests.splitlines() if "red: none" in l and "fail" in l], tests)
        skill = feature_skill_text()
        step4 = skill.split("## 4. Task files")[1].split("## 4b")[0]
        self.assertIn("red: none", step4)

    def test_accepts_unit_and_integration_kinds(self):
        pairs = [("Integration", "`unit`"), (" UNIT ", "integration"), ("`integration`", "Unit")]
        for k1, k2 in pairs:
            with self.subTest(k1=k1, k2=k2):
                task = TASK.replace(self.ROW1, self.ROW1.replace("| unit |", f"| {k1} |", 1)) \
                           .replace(self.ROW2, self.ROW2.replace("| unit |", f"| {k2} |", 1))
                write(self.feat, "tasks/1/0_plan.md", task)
                rc, out = self.analyze()
                self.assertEqual((rc, out), (0, ["PASS analyze: 2 ACs, 1 tasks, 0 fail, 0 warn"]))

    def test_reports_one_line_per_refused_kind(self):
        task = TASK.replace(self.ROW1, self.ROW1.replace("| unit |", "| manual |", 1)) \
                   .replace(self.ROW2, self.ROW2.replace("| unit |", "| doc |", 1))
        write(self.feat, "tasks/1/0_plan.md", task)
        rc, out = self.analyze()
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.fail_lines(out), [
            self.kind_line(1, "tests.test_a.T.test_one", "manual"),
            self.kind_line(2, "tests.test_a.T.test_two", "doc")], out)
        task = TASK.replace(self.OLD_HEAD,
                            "| # | AC | Test |\n|---|---|---|") \
                   .replace(self.ROW1, "| 1 | AC-1 | tests.test_a.T.test_one |") \
                   .replace(self.ROW2, "| 2 | AC-2 | tests.test_a.T.test_two |")
        write(self.feat, "tasks/1/0_plan.md", task)
        rc, out = self.analyze()
        self.assertEqual(rc, 1, out)
        self.assertEqual(self.fail_lines(out), [
            self.kind_line(1, "tests.test_a.T.test_one", ""),
            self.kind_line(2, "tests.test_a.T.test_two", "")], out)

    def test_kind_of_finished_task_is_not_reported(self):
        write(self.feat, "tasks/1/0_plan.md", TASK.replace(self.ROW1, self.ROW1.replace("| unit |", "| manual |", 1)))
        states = {s: {"tasks": {"1": {"stage": s}}} for s in ("merged", "released", "closed", "todo")}
        states["missing"] = {"tasks": {}}
        for name, state in states.items():
            with self.subTest(name):
                write_state(self.feat, state)
                rc, out = self.analyze()
                if name in ("todo", "missing"):
                    self.assertEqual(rc, 1, out)
                    self.assertEqual(self.fail_lines(out),
                                     [self.kind_line(1, "tests.test_a.T.test_one", "manual")], out)
                else:
                    self.assertEqual((rc, self.fail_lines(out)), (0, []), out)

    def test_analyze_accepts_path_with_space(self):
        write(self.feat, "tasks/1/0_plan.md", TASK.replace("`src/a.py`", "`src/a b.py`"))
        write(self.repo, "src/a b.py", "")
        rc, out = self.analyze()
        self.assertEqual(rc, 0, out)
        (self.repo / "src/a b.py").unlink()
        rc, out = self.analyze()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL task 1: src/a b.py is marked changed but does not exist in the repo", out)

    def test_analyze_accepts_symlink_to_directory(self):
        (self.repo / "link").symlink_to("src")
        write(self.feat, "tasks/1/0_plan.md", TASK.replace("`src/a.py`", "`link`"))
        rc, out = self.analyze()
        self.assertEqual(rc, 0, out)

    def test_integration_and_ui_rows_name_the_real_interaction(self):
        rows = lambda a, b: (f"| 1 | AC-1 | tests.test_a.T.test_one | integration | {a[0]} | e | new: x | {a[1]} |",
                             f"| 2 | AC-2 | tests.test_a.T.test_two | integration | {b[0]} | e | new: x | {b[1]} |")
        cases = (
            ("valid unit plan", ("s", "unit"), ("s", "unit"), []),
            ("justified integration and ui rows", ("Boundary: a Git fast-forward in a real repo", "integration"),
             ("`Boundary:` the board app key dispatch", "`ui`"), []),
            ("an integration row without a boundary", ("tick spawn", "integration"), ("s", "unit"), ["row 1"]),
            ("a ui row without a boundary", ("s", "unit"), ("click", "ui"), ["row 2"]),
            ("an empty boundary", ("Boundary:", "integration"), ("s", "unit"), ["row 1"]),
            ("a placeholder boundary", ("Boundary: n/a", "integration"), ("Boundary: -", "ui"), ["row 1", "row 2"]),
        )
        for name, a, b, flagged in cases:
            with self.subTest(name):
                write(self.feat, "tasks/1/0_plan.md", self.cost_task(rows=rows(a, b)))
                rc, out = self.analyze()
                warns = [x for x in out if x.startswith("WARN") and "names no real interaction" in x]
                self.assertEqual(rc, 0, out)
                self.assertEqual(len(warns), len(flagged), out)
                for word in flagged:
                    self.assertTrue(any(word in w for w in warns), out)
        with self.subTest("a plan without a Cost column keeps its format"):
            write(self.feat, "tasks/1/0_plan.md", TASK)
            rc, out = self.analyze()
            self.assertFalse([x for x in out if "real interaction" in x], out)
        with self.subTest("a budget reason does not replace the boundary"):
            write(self.feat, "tasks/1/0_plan.md", self.cost_task(rows=rows(("s", "integration"), ("s", "unit")),
                                                                 extra="Test budget reason: one real CLI run\n"))
            rc, out = self.analyze()
            self.assertEqual(len([x for x in out if "real interaction" in x]), 1, out)

    def test_cost_column(self):
        three = "| 3 | AC-1 | tests.test_a.T.test_three | unit | Boundary: the board app | e | new: x | ui |"
        slow = ("FAIL task 1: 3 ui/integration tests in 'Tests first' (limits.slow_tests_per_task 2); "
                "write cheaper tests or add a 'Test budget reason:' line")
        ok = ["PASS analyze: 2 ACs, 1 tasks, 0 fail, 0 warn"]
        xdg = self.repo / "xdg"
        cases = {
            "a": (self.cost_task(), 0, lambda out: self.assertEqual(out, ok)),
            "b": (self.cost_task("`UI`", "integration"), 0, lambda out: self.assertEqual(out, ok)),
            "c": (self.cost_task("ui", "integration", third=three), 1, lambda out: self.assertIn(slow, out)),
            "d": (self.cost_task("ui", "integration", third=three, extra="Test budget reason: one UI flow per screen\n"), 0,
                  lambda out: self.assertIn("WARN task 1: 3 ui/integration tests in 'Tests first' (limits.slow_tests_per_task 2); "
                                            "reason: one UI flow per screen", out)),
            "e": (self.cost_task("ui", "integration", third=three, extra="Test budget reason: n/a\n"), 1,
                  lambda out: self.assertIn(slow + "; the reason 'n/a' is a placeholder", out)),
            "f": (self.cost_task("slow"), 1, lambda out: self.assertIn(
                "FAIL task 1: 'Tests first' row 1 (tests.test_a.T.test_one) has Cost 'slow'; "
                "only unit, integration or ui is allowed", out)),
            "g": (self.cost_task("unit", ""), 1, lambda out: self.assertIn(
                "FAIL task 1: 'Tests first' row 2 (tests.test_a.T.test_two) has Cost ''; "
                "only unit, integration or ui is allowed", out)),
            "j": (self.cost_task(rows=("| 1 | AC-1 | tests.test_a.T.test_one | unit | a\\|b | e\\|f | new: x | unit |",
                                       "| 2 | AC-2 | tests.test_a.T.test_two | unit | s | e | new: x | unit |")), 0,
                  lambda out: self.assertEqual(out, ok)),
            "h": (self.cost_task(head="| # | AC | Test | Kind | Cost | Scenario | Expected | Action |\n|---|---|---|---|---|---|---|---|",
                                 rows=("| 1 | AC-1 | tests.test_a.T.test_one | unit | ui | Boundary: the board app | e | new: x |",
                                       "| 2 | AC-2 | tests.test_a.T.test_two | unit | unit | s | e | new: x |")), 0,
                  lambda out: self.assertEqual(out, ok)),
        }
        for tag, (task, rc_want, check) in cases.items():
            with self.subTest(tag):
                (self.feat / "state.json").unlink(missing_ok=True)
                write(self.feat, "tasks/1/0_plan.md", task)
                rc, out, err = self.analyze_isolated(self.feat, xdg)
                self.assertEqual(rc, rc_want, out)
                check(out)
        with self.subTest("i"):
            write(self.feat, "tasks/1/0_plan.md", self.cost_task("slow"))
            write_state(self.feat, {"tasks": {"1": {"stage": "merged"}}})
            rc, out, err = self.analyze_isolated(self.feat, xdg)
            self.assertFalse([x for x in out if "Cost" in x], out)

    def test_plan_without_cost_column_only_warns(self):
        warn = ("WARN task 1: 'Tests first' has no Cost column (unit, integration or ui); "
                "the slow-test budget is not checked")
        old = TASK.replace(self.OLD_HEAD, "| # | AC | Test | Kind | Scenario | Expected |\n|---|---|---|---|---|---|") \
                  .replace(self.ROW1, "| 1 | AC-1 | tests.test_a.T.test_one | unit | s | e |") \
                  .replace(self.ROW2, "| 2 | AC-2 | tests.test_a.T.test_two | unit | s | e |")
        red = self.red_task("", ("new: a", "new: b")).replace(" | Cost |", " |").replace("|---|---|---|---|---|---|---|---|", "|---|---|---|---|---|---|---|") \
                  .replace("| unit |\n", "\n").replace("e | new: a | unit", "e | new: a |").replace("e | new: b | unit", "e | new: b |")
        for label, task in (("default", old), ("action", red)):
            with self.subTest(label):
                write(self.feat, "tasks/1/0_plan.md", task)
                rc, out = self.analyze()
                self.assertEqual(rc, 0, out)
                self.assertEqual(out, [warn, "PASS analyze: 2 ACs, 1 tasks, 0 fail, 1 warn"])
        with self.subTest("manual kind"):
            write(self.feat, "tasks/1/0_plan.md", old.replace("test_one | unit |", "test_one | manual |"))
            rc, out = self.analyze()
            self.assertEqual(rc, 1, out)
            self.assertEqual(self.fail_lines(out), [self.kind_line(1, "tests.test_a.T.test_one", "manual")], out)


class FlowyAnalyzeBoundaryTest(AnalyzeFixture, unittest.TestCase):
    """Boundary: the CLI process with real Git, yq and flowy-adr."""

    def setUp(self):
        self.build(git_repo())

    def analyze(self):
        return run("flowy-analyze", str(self.feat), cwd=self.repo)

    def make_ws_commands(self, yaml_text):
        ws = self.repo / "ws"
        write(ws, "flowy.yaml", yaml_text)
        feat = ws / "features" / "feat"
        for rel in ("0_specs.md", "1_plan.md", "tasks/1/0_plan.md"):
            write(feat, rel, (self.feat / rel).read_text())
        return feat

    def analyze_isolated(self, feat, xdg):
        env = dict(os.environ, XDG_CONFIG_HOME=str(xdg))
        return run_env("flowy-analyze", str(feat), cwd=self.repo, env=env)

    def test_cli_consistent_feature_passes(self):
        """Boundary: the real CLI process and a real Git repo."""
        rc, out = self.analyze()
        self.assertEqual(rc, 0, out)
        self.assertEqual(out, ["PASS analyze: 2 ACs, 1 tasks, 0 fail, 0 warn"])

    def test_new_test_count_budget(self):
        """Boundary: yq reads the limit from a real workspace flowy.yaml."""
        xdg = self.repo / "xdg"
        base = "FAIL task 1: 3 tests in 'Tests first' (limits.new_tests_per_task 2); write fewer tests or add a 'Test budget reason:' line"
        yaml_text = f"repo: {self.repo}\nlimits:\n  new_tests_per_task: 2\n"
        cases = [
            ("a", 2, "", None, lambda rc, out: self.assertEqual((rc, out[-1]), (0, "PASS analyze: 2 ACs, 1 tasks, 0 fail, 1 warn"))),
            ("b", 3, "", None, lambda rc, out: self.assertEqual(([x for x in out if "tests in 'Tests first'" in x], rc), ([base], 1))),
            ("c", 3, "Test budget reason: shared fixture cannot be split\n", None, lambda rc, out: (
                self.assertEqual(rc, 0, out),
                self.assertIn("WARN task 1: 3 tests in 'Tests first' (limits.new_tests_per_task 2); reason: shared fixture cannot be split", out))),
        ]
        cases.append(("f2", 3, "Test budget reason:\n\n## Steps\n1. x\n", None,
                      lambda rc, out: (self.assertEqual(rc, 1, out),
                                       self.assertIn(base + "; the reason '' is a placeholder", out))))
        for tag, r in (("d", "-"), ("e", "n/a"), ("f", "")):
            cases.append((tag, 3, f"Test budget reason: {r}\n".replace(": \n", ":\n"), None,
                          lambda rc, out, r=r: (self.assertEqual(rc, 1, out),
                                                self.assertIn(base + f"; the reason '{r}' is a placeholder", out))))
        for tag, n, extra, state, check in cases:
            with self.subTest(tag):
                feat = self.make_ws_commands(yaml_text)
                write(feat, "tasks/1/0_plan.md", self.task_with_rows(n, extra))
                rc, out, err = self.analyze_isolated(feat, xdg)
                check(rc, out)
        with self.subTest("g"):
            write(self.feat, "tasks/1/0_plan.md", self.task_with_rows(13))
            rc, out, err = self.analyze_isolated(self.feat, xdg)
            self.assertEqual(rc, 1, out)
            budget = [x for x in out if "limits.new_tests_per_task" in x]
            self.assertEqual(len(budget), 1, out)
            self.assertTrue(budget[0].startswith("FAIL task 1: 13 tests"), budget)
            self.assertIn("limits.new_tests_per_task 12", budget[0])
        with self.subTest("h"):
            feat = self.make_ws_commands(yaml_text)
            write(feat, "tasks/1/0_plan.md", self.task_with_rows(3))
            write_state(feat, {"tasks": {"1": {"stage": "merged"}}})
            rc, out, err = self.analyze_isolated(feat, xdg)
            self.assertFalse([x for x in out if "limits.new_tests_per_task" in x], out)

    def test_invalid_limit_fails_naming_the_key(self):
        """Boundary: yq reads the workspace and the global config files."""
        xdg = self.repo / "xdg"
        with self.subTest("workspace"):
            feat = self.make_ws_commands(f"repo: {self.repo}\nlimits:\n  new_tests_per_task: 0\n")
            rc, out, err = self.analyze_isolated(feat, xdg)
            self.assertEqual(rc, 1, out)
            self.assertEqual(len([x for x in out if x.startswith("FAIL flowy config: invalid limits.new_tests_per_task '0'")]), 1, out)
            self.assertNotIn("Traceback", err)
        with self.subTest("global"):
            write(xdg, "flowy/config.yaml", "limits:\n  new_tests_per_task: abc\n")
            feat = self.make_ws_commands(f"repo: {self.repo}\n")
            rc, out, err = self.analyze_isolated(feat, xdg)
            self.assertEqual(rc, 1, out)
            self.assertEqual(len([x for x in out if x.startswith("FAIL flowy config: invalid limits.new_tests_per_task 'abc'")]), 1, out)
            self.assertNotIn("Traceback", err)

    def test_workspace_commands(self):
        """Boundary: yq and the tracked-script lookup in a real Git repo."""
        subprocess.run(["git", "-C", str(self.repo), "-c", "user.name=t", "-c", "user.email=t@t",
                        "commit", "-q", "--allow-empty", "-m", "i"], check=True)
        marker = self.repo / "marker"
        bad = f"repo: {self.repo}\ncommands:\n  build: \"sh -c 'a && b'\"\n  test_one: touch {marker}\n"
        feat = self.make_ws_commands(bad)
        rc, out = run("flowy-analyze", str(feat), cwd=self.repo)
        self.assertEqual(rc, 1, out)
        found = [x for x in out if x.startswith("FAIL build:")]
        self.assertEqual(found, ["FAIL build: " + found[0][len("FAIL build: "):]], out)
        self.assertIn("use a tracked script (e.g. scripts/build.sh) and put its path in flowy.yaml", found[0])
        self.assertFalse(marker.exists())
        feat = self.make_ws_commands(f"repo: {self.repo}\ncommands:\n  build: make -C {{pkgs}}\n  lint: ''\n")
        rc, out = run("flowy-analyze", str(feat), cwd=self.repo)
        self.assertEqual(rc, 0, out)
        self.assertFalse([x for x in out if x.startswith("FAIL")], out)
        self.assertIn("WARN lint: no command", out)
        feat = self.make_ws_commands(f"repo: {self.repo}\ncommands:\n  build: make -C {{pkgs}}\n")
        rc, out = run("flowy-analyze", str(feat), cwd=self.repo)
        self.assertEqual((rc, out[-1]), (0, "PASS analyze: 2 ACs, 1 tasks, 0 fail, 1 warn"))
        self.assertTrue(out[0].startswith("WARN task 1: red cannot judge rows"), out)
        feat = self.make_ws_commands("repo: [unclosed\ncommands: {\n")
        rc, out = run("flowy-analyze", str(feat), cwd=self.repo)
        # the existing analyze.rules load already FAILs on the unreadable yaml; the new WARN adds no exit change
        self.assertEqual(rc, 1, out)
        self.assertTrue([x for x in out if x.startswith("FAIL flowy.yaml:")], out)
        self.assertTrue([x for x in out if x.startswith("WARN workspace commands not checked: ")], out)

    def test_warns_rows_no_red_run_can_judge(self):
        """Boundary: yq parses the string and mapping forms of commands."""
        prefix = "WARN task 1: red cannot judge rows"
        cases = {
            "no kind has json": ("unit: make test\n", True),
            "unit has json": ("unit:\n    cmd: make test\n    json: make test-json\n", False),
            "only integration has json": ("unit: make test\nintegration:\n    cmd: make it\n    json: make it-json\n", False),
        }
        for name, (cmds, warns) in cases.items():
            with self.subTest(name):
                feat = self.make_ws_commands(f"repo: {self.repo}\ncommands:\n  " + cmds.replace("\n", "\n  ").rstrip() + "\n")
                rc, out = run("flowy-analyze", str(feat), cwd=self.repo)
                self.assertEqual(rc, 0, out)
                found = [x for x in out if x.startswith(prefix)]
                if warns:
                    self.assertEqual(len(found), 1, out)
                    self.assertTrue(found[0].endswith("tests.test_a.T.test_one, tests.test_a.T.test_two"), found)
                else:
                    self.assertEqual(found, [], out)

    def test_new_adr_needs_index(self):
        """Boundary: the real flowy-adr process resolves the ADR folder."""
        write(self.repo, "docs/adr/README.md", "")
        write(self.feat, "tasks/1/0_plan.md", self.adr_task("| `docs/adr/0007-x.md` | new | x |"))
        rc, out = self.analyze()
        self.assertEqual(rc, 1, out)
        self.assertIn("FAIL task 1: docs/adr/0007-x.md is a new ADR but docs/adr/README.md "
                      "(the ADR index) is not in Files", out)
        write(self.feat, "tasks/1/0_plan.md",
              self.adr_task("| `docs/adr/0007-x.md` | new | x |", "| `docs/adr/README.md` | changed | x |\n"))
        rc, out = self.analyze()
        self.assertEqual((rc, out), (0, ["PASS analyze: 2 ACs, 1 tasks, 0 fail, 0 warn"]))

    def test_analyze_fails_ignored_untracked_path(self):
        """Boundary: real Git ignore rules and the index."""
        write(self.repo, ".gitignore", "src/a.py\n")
        rc, out = self.analyze()
        self.assertEqual(rc, 1, out)
        self.assertTrue(any(x.startswith("FAIL task 1: src/a.py") and "ignored" in x for x in out), out)
        write_state(self.feat, {"tasks": {"1": {"stage": "merged"}}})
        rc, out = self.analyze()
        self.assertEqual(rc, 0, out)
        (self.feat / "state.json").unlink()
        subprocess.run(["git", "add", "-f", "src/a.py"], cwd=self.repo, check=True)
        rc, out = self.analyze()
        self.assertEqual(rc, 0, out)

ROUTE_PLAN = ELIGIBLE_PLAN + """
## AC coverage
| AC | Task | Tests |
|---|---|---|
| AC-1 | 1 | T |
| AC-2 | 1 | T |
"""
AGAIN = "approve the plan again"


class RoutePathsTest(unittest.TestCase):
    """Plan approvals against the route rules (task 1 of #878; ADR 0074): the plan facts and lists of an approved plan."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = pathlib.Path(os.path.realpath(tmp.name))
        self.repo = base / "repo"
        self.feat = base / "ws" / "features" / "f"
        write(self.repo, "src/a.py", "")
        write(self.repo, "bin/flowy-state", "")
        write(self.feat, "0_specs.md", SPECS)
        write(self.feat, "1_plan.md", ROUTE_PLAN)
        write(self.feat, "tasks/1/0_plan.md", TASK)
        env = unittest.mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(base / "xdg"), "HOME": str(base / "home")})
        env.start()
        self.addCleanup(env.stop)

    def record(self, approver="opus", route="leader", need=False, tasks=True):
        st = {"repo": str(self.repo), "needs": [], "tasks": {"1": {"stage": "todo"}} if tasks else {},
              "plan_approval": {"approver": approver, "plan_sha": "x", "route": route, "rules": []}}
        if need:
            st["needs"] = [{"id": "approve-plan", "text": "approve"}]
        write_state(self.feat, st)

    def again(self):
        rc, out = run_analyze(self.feat, self.repo)
        return [line for line in out if line.startswith("FAIL") and AGAIN in line]

    def files_task(self, path):
        return TASK.replace("| `src/a.py` | changed | x |", f"| `{path}` | changed | x |")

    def test_listed_file_needs_literal_path(self):
        write(self.feat, "tasks/1/0_plan.md", self.files_task("bin/flowy-state"))
        self.record(route="plan_approver")
        with self.subTest("Paths lacks the listed file"):
            fails = self.again()
            self.assertEqual(len(fails), 1, fails)
            self.assertIn("bin/flowy-state", fails[0])
        with self.subTest("Paths has only a glob"):
            write(self.feat, "1_plan.md", with_fact(ROUTE_PLAN, "- docs/notes.md", "- bin/*"))
            fails = self.again()
            self.assertEqual(len(fails), 1, fails)
            self.assertIn("bin/flowy-state", fails[0])
        with self.subTest("Paths has the literal path"):
            write(self.feat, "1_plan.md", with_fact(ROUTE_PLAN, "- docs/notes.md", "- bin/flowy-state"))
            self.assertEqual(self.again(), [])
        with self.subTest("a file that no list matches needs no entry"):
            write(self.feat, "tasks/1/0_plan.md", TASK)
            write(self.feat, "1_plan.md", ROUTE_PLAN)
            self.assertEqual(self.again(), [])
        with self.subTest("a developer-list file"):
            write(self.repo, ".claude/settings.json", "")
            write(self.feat, "tasks/1/0_plan.md", self.files_task(".claude/settings.json"))
            fails = self.again()
            self.assertEqual(len(fails), 1, fails)
            self.assertIn(".claude/settings.json", fails[0])
        with self.subTest("a developer approval is not checked"):
            self.record(approver="developer")
            self.assertEqual(self.again(), [])
        with self.subTest("no approval is not checked"):
            write_state(self.feat, {"repo": str(self.repo), "needs": [], "tasks": {"1": {"stage": "todo"}}})
            self.assertEqual(self.again(), [])

    def test_approval_no_longer_fits(self):
        with self.subTest("leader approval of a plan that still fits"):
            self.record()
            self.assertEqual(self.again(), [])
        with self.subTest("recorded leader, route now plan_approver"):
            write(self.feat, "1_plan.md", with_fact(ROUTE_PLAN, "risk: low", "risk: medium"))
            fails = self.again()
            self.assertEqual(len(fails), 1, fails)
        with self.subTest("recorded leader, route now developer"):
            write(self.feat, "1_plan.md", with_fact(ROUTE_PLAN, "developer_only: none", "developer_only: task"))
            self.assertEqual(len(self.again()), 1)
        with self.subTest("recorded plan_approver, route now developer"):
            self.record(route="plan_approver")
            self.assertEqual(len(self.again()), 1)
        with self.subTest("recorded plan_approver, route now plan_approver"):
            write(self.feat, "1_plan.md", with_fact(ROUTE_PLAN, "risk: low", "risk: medium"))
            self.assertEqual(self.again(), [])
        with self.subTest("an open approve-plan need skips the check"):
            self.record(need=True)
            write(self.feat, "1_plan.md", with_fact(ROUTE_PLAN, "risk: low", "risk: medium"))
            self.assertEqual(self.again(), [])
        with self.subTest("a developer approval is not affected"):
            self.record(approver="developer")
            self.assertEqual(self.again(), [])
        with self.subTest("spent budget is not re-checked"):
            self.record()
            write(self.feat, "1_plan.md", ROUTE_PLAN)
            write(self.feat, "cost/s.json", json.dumps({"step": "plan", "session_id": "s", "models": {"m": {"usd": 99}}}))
            self.assertEqual(self.again(), [])


if __name__ == "__main__":
    unittest.main()
