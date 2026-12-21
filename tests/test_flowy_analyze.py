import json
import pathlib
import subprocess
import unittest

from tests.helpers import git_repo, run, write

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
| # | AC | Test | Kind | Scenario | Expected |
|---|---|---|---|---|---|
| 1 | AC-1 | tests.test_a.T.test_one | unit | s | e |
| 2 | AC-2 | tests.test_a.T.test_two | unit | s | e |
"""
FILES = """## Files
| File | New / changed | What |
|---|---|---|
| `src/a.py` | changed | x |
"""


class FlowyAnalyzeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = git_repo()
        self.repo = pathlib.Path(self.tmp.name)
        write(self.repo, "src/a.py", "")
        self.feat = self.repo / "feat"
        write(self.feat, "0_specs.md", SPECS)
        write(self.feat, "1_plan.md", PLAN)
        write(self.feat, "tasks/1/0_plan.md", TASK)

    def tearDown(self):
        self.tmp.cleanup()

    def analyze(self):
        return run("flowy-analyze", str(self.feat), cwd=self.repo)

    def test_consistent_feature_passes(self):
        rc, out = self.analyze()
        self.assertEqual(rc, 0, out)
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
                  .replace("| 2 | AC-2 | tests.test_a.T.test_two | unit | s | e |\n", ""))
        rc, out = self.analyze()
        self.assertEqual(rc, 1)
        for expected in ("1_plan.md: AC-3 missing from the AC coverage table",
                         "task 1: depends on unknown task 9",
                         "task 1: AC-2 has no row in 'Tests first'",
                         "task 1: src/missing.py is marked changed but does not exist in the repo",
                         "AC-3: covered by no task plan (Goal)"):
            self.assertIn(f"FAIL {expected}", out)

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
                        write(self.feat, "state.json", json.dumps({"tasks": {"1": {"stage": stage}}}))
                    rc, out = self.analyze()
                    failed = [line for line in out if line.startswith("FAIL ")]
                    if stage in ("merged", "released", "closed"):
                        self.assertEqual((rc, failed), (0, []), out)
                    else:
                        self.assertEqual(rc, 1, out)
                        self.assertTrue(any(x.startswith("FAIL task 1: ") and named in x for x in failed), out)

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

    def test_analyze_fails_ignored_untracked_path(self):
        write(self.repo, ".gitignore", "src/a.py\n")
        rc, out = self.analyze()
        self.assertEqual(rc, 1, out)
        self.assertTrue(any(x.startswith("FAIL task 1: src/a.py") and "ignored" in x for x in out), out)
        write(self.feat, "state.json", json.dumps({"tasks": {"1": {"stage": "merged"}}}))
        rc, out = self.analyze()
        self.assertEqual(rc, 0, out)
        (self.feat / "state.json").unlink()
        subprocess.run(["git", "add", "-f", "src/a.py"], cwd=self.repo, check=True)
        rc, out = self.analyze()
        self.assertEqual(rc, 0, out)


if __name__ == "__main__":
    unittest.main()
