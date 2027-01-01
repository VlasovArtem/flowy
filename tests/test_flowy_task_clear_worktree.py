"""Tests for `flowy-task-step clear-worktree` (remove a finished task's git worktree, keep its branch)."""
import json
import os
import shutil
import subprocess
import unittest

from tests.test_flowy_task_worktree import BRANCH, HAS_YQ, Fixture, git
from tests.state_helper import read_state, write_state


@unittest.skipUnless(HAS_YQ, "yq is required")
class ClearTest(Fixture, unittest.TestCase):
    def setUp(self):
        self.make_fixture()
        self.elsewhere = self.t / "elsewhere"
        self.elsewhere.mkdir()
        self.w = self.worktree_path

    def add_worktree(self, stage="merged"):
        git(self.repo, "worktree", "add", "-q", "-b", BRANCH, str(self.w), "origin/main")
        self.record(self.w, stage)

    def record(self, path, stage="merged"):
        self.state("task", "3", f"worktree={path}")
        self.set_stage(stage)

    def set_stage(self, stage):
        # flowy-state refuses `stage=closed` (only `close` sets it), so write the file
        f = self.feature / "state.json"
        data = read_state(self.feature)
        data["tasks"]["3"]["stage"] = stage
        write_state(self.feature, data, home=self.t)  # the engine runs under it

    def clear(self, *extra):
        return subprocess.run([str(self.fh / "bin" / "flowy-task-step"), "clear-worktree", "--task-dir",
                               str(self.task), *extra], cwd=self.elsewhere, env=self.env, capture_output=True,
                              text=True, timeout=120)

    def assert_cleared(self, r, stage="merged"):
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(self.w.exists())
        self.assertNotIn(self.w.resolve(), self.worktree_list())
        task = self.task_state()
        self.assertFalse(task.get("worktree"))
        self.assertEqual(task["stage"], stage)
        git(self.repo, "show-ref", "--verify", "--quiet", f"refs/heads/{BRANCH}")  # raises if deleted

    def assert_refused(self, r, before, needle):
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(needle, r.stdout + r.stderr)
        self.assertEqual(self.task_state(), before)

    def test_merged_removes_and_clears_state_keeps_branch(self):
        self.add_worktree()
        self.assert_cleared(self.clear())

    def test_todo_stage_refused(self):
        self.add_worktree("todo")
        before = self.task_state()
        self.assert_refused(self.clear(), before, "todo")
        self.assertTrue(self.w.is_dir())

    def test_closed_task_allowed(self):
        self.add_worktree("closed")
        self.assert_cleared(self.clear(), "closed")

    def test_dirty_worktree_refused_without_force(self):
        self.add_worktree()
        (self.w / "mine.txt").write_text("mine\n")
        before = self.task_state()
        r = self.clear()
        self.assert_refused(r, before, "dirty")
        self.assertIn("CLEAR-BLOCKED dirty", r.stdout)
        self.assertEqual((self.w / "mine.txt").read_text(), "mine\n")

    def test_force_removes_dirty(self):
        self.add_worktree()
        (self.w / "mine.txt").write_text("mine\n")
        self.assert_cleared(self.clear("--force"))

    def test_missing_path_prunes_and_clears(self):
        self.add_worktree()
        shutil.rmtree(self.w)
        r = self.clear()
        self.assert_cleared(r)
        self.assertIn("missing", r.stdout)

    def test_path_not_a_worktree_of_repo_refused(self):
        other = self.t / "other"
        other.mkdir()
        (other / "keep.txt").write_text("keep\n")
        self.record(other)
        before = self.task_state()
        for extra in ((), ("--force",)):
            with self.subTest(extra=extra):
                self.assert_refused(self.clear(*extra), before, "not a worktree")
                self.assertEqual((other / "keep.txt").read_text(), "keep\n")

    def test_clean_submodule_refusal_offers_force(self):
        self.add_worktree()
        lib = self.t / "lib"
        git(self.t, "init", "-q", str(lib))
        for k, v in (("user.name", "T"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            git(lib, "config", k, v)
        git(lib, "commit", "-q", "--allow-empty", "-m", "lib")
        git(self.w, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(lib), "lib")
        git(self.w, "commit", "-q", "-m", "add lib")
        before = self.task_state()
        r = self.clear()
        self.assert_refused(r, before, "submodules")
        self.assertTrue(r.stdout.startswith("CLEAR-BLOCKED dirty"), r.stdout)
        self.assertTrue(self.w.is_dir())
        self.assert_cleared(self.clear("--force"))

    def test_failure_with_force_is_an_error(self):
        self.add_worktree()
        git(self.repo, "worktree", "lock", str(self.w))
        before = self.task_state()
        r = self.clear("--force")
        self.assert_refused(r, before, "git worktree remove failed")
        self.assertNotIn("CLEAR-BLOCKED", r.stdout)
        self.assertTrue(self.w.is_dir())

    @unittest.skipIf(os.geteuid() == 0, "root ignores directory permissions")
    def test_partial_removal_reports_residual_path(self):
        self.add_worktree()
        kept = self.w / "kept"
        kept.mkdir()
        (kept / "f.txt").write_text("f\n")
        git(self.w, "add", "kept/f.txt")
        git(self.w, "commit", "-q", "-m", "add f")
        kept.chmod(0o500)
        self.addCleanup(lambda: kept.exists() and kept.chmod(0o700))
        before = self.task_state()
        r = self.clear()
        self.assert_refused(r, before, "partially removed")
        self.assertIn(str(self.w.resolve()), r.stderr)
        self.assertNotIn("CLEAR-BLOCKED", r.stdout)
        self.assertNotIn(self.w.resolve(), self.worktree_list())
        self.assertTrue((kept / "f.txt").exists())

    def test_no_recorded_worktree_noop(self):
        self.set_stage("merged")
        before = self.task_state()
        r = self.clear()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("no worktree", r.stdout)
        self.assertEqual(self.task_state(), before)


if __name__ == "__main__":
    unittest.main()
