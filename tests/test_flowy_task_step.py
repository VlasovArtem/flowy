import json
import os
import pathlib
import stat
import subprocess
import tempfile
import unittest

from tests.helpers import BIN

BRANCH = "feature/demo/3-step"
PLAN = f"""---
task: 3
feature: demo
title: Demo step
branch: {BRANCH}
base: main
review: standard
---

# Task 3
"""


def git(cwd, *args, check=True):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=check)


class TaskStepTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name).resolve()
        self.origin = self.root / "origin.git"
        self.repo = self.root / "repo"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        git(self.repo, "config", "user.name", "T")
        git(self.repo, "config", "user.email", "t@example.com")
        git(self.repo, "config", "commit.gpgsign", "false")
        (self.repo / "a.txt").write_text("one\n")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-q", "-m", "init")
        git(self.repo, "remote", "add", "origin", str(self.origin))
        git(self.repo, "push", "-q", "-u", "origin", "main")
        self.feature = self.root / "features" / "demo"
        self.task = self.feature / "tasks" / "3"
        self.task.mkdir(parents=True)
        (self.task / "0_plan.md").write_text(PLAN)
        (self.feature / "state.md").write_text(
            "# Demo\n\nPhase: running\n\n| Task | Phase | Branch | PR | Validation | Review | Cost |\n"
            "|---|---|---|---|---|---|---|\n| 3 | todo | - | - | - | - | - |\n")
        self.env = {k: v for k, v in os.environ.items() if k not in ("AGTERM_SESSION_ID", "FLOWY_TASK_DIR")}
        self.env["HOME"] = str(self.root)
        self.bindir = self.root / "fakebin"
        self.bindir.mkdir()
        self.env["PATH"] = f"{self.bindir}{os.pathsep}{self.env['PATH']}"
        self.state("init", "--title", "Demo")
        subprocess.run([str(BIN / "flowy-state"), str(self.feature), "task", "3", "stage=todo"],
                       check=True, env=self.env, cwd=self.repo, capture_output=True)

    def state(self, *args):
        subprocess.run([str(BIN / "flowy-state"), str(self.feature), *args], check=True,
                       env=self.env, cwd=self.repo, capture_output=True)

    def task_state(self):
        return json.loads((self.feature / "state.json").read_text())["tasks"]["3"]

    def step(self, *args):
        r = subprocess.run([str(BIN / "flowy-task-step"), *args], cwd=self.repo, env=self.env,
                           capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout, r.stderr

    def fake_gh(self, script):
        p = self.bindir / "gh"
        p.write_text("#!/bin/sh\n" + script)
        p.chmod(p.stat().st_mode | stat.S_IEXEC)

    def current_branch(self):
        return git(self.repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()

    def test_branch_creates_branch_and_sets_implementation(self):
        code, out, err = self.step("branch", "--task-dir", str(self.task), "--repo", str(self.repo))
        self.assertEqual(code, 0, err)
        self.assertTrue(out.startswith("BRANCH-OK"), out)
        self.assertEqual(self.current_branch(), BRANCH)
        t = self.task_state()
        self.assertEqual((t["stage"], t["branch"], t["base"]), ("implementation", BRANCH, "main"))
        self.assertIn("implementation", (self.feature / "state.md").read_text())

    def test_branch_sets_session_from_env(self):
        self.env["AGTERM_SESSION_ID"] = "sess-1"
        code, _, err = self.step("branch", "--task-dir", str(self.task), "--repo", str(self.repo))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.task_state()["session"], "sess-1")

    def test_branch_dirty_tree_sets_blocked(self):
        (self.repo / "a.txt").write_text("changed\n")
        code, out, _ = self.step("branch", "--task-dir", str(self.task), "--repo", str(self.repo))
        self.assertNotEqual(code, 0)
        self.assertIn("BRANCH-BLOCKED", out)
        self.assertEqual(self.current_branch(), "main")
        t = self.task_state()
        self.assertEqual(t["stage"], "blocked")
        self.assertIn("dirty working tree", t["note"])

    def test_branch_failure_sets_blocked(self):
        git(self.repo, "remote", "remove", "origin")
        code, out, _ = self.step("branch", "--task-dir", str(self.task), "--repo", str(self.repo))
        self.assertNotEqual(code, 0)
        self.assertIn("BRANCH-BLOCKED", out)
        t = self.task_state()
        self.assertEqual(t["stage"], "blocked")
        self.assertTrue(t["note"].strip())

    def test_branch_switch_failure_sets_blocked(self):
        code, out, _ = self.step("branch", "--task-dir", str(self.task), "--repo", str(self.repo),
                                 "--base", "nonexistent")
        self.assertNotEqual(code, 0)
        self.assertIn("BRANCH-BLOCKED git switch failed", out)
        self.assertEqual(self.current_branch(), "main")
        t = self.task_state()
        self.assertEqual(t["stage"], "blocked")
        self.assertIn("git switch failed", t["note"])

    def test_branch_rerun_on_existing_branch_is_ok(self):
        for _ in range(2):
            code, out, err = self.step("branch", "--task-dir", str(self.task), "--repo", str(self.repo))
            self.assertEqual(code, 0, err)
            self.assertTrue(out.startswith("BRANCH-OK"), out)
        git(self.repo, "switch", "-q", "main")
        code, out, err = self.step("branch", "--task-dir", str(self.task), "--repo", str(self.repo))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.current_branch(), BRANCH)

    def test_blocked_reports_when_state_write_fails(self):
        (self.repo / "a.txt").write_text("changed\n")
        (self.feature / "state.json").unlink()
        code, out, err = self.step("branch", "--task-dir", str(self.task), "--repo", str(self.repo))
        self.assertEqual(code, 1)
        self.assertIn("BRANCH-BLOCKED", out)
        self.assertIn("could not record blocked", err)

    def _on_task_branch_with_commit(self):
        git(self.repo, "switch", "-q", "-c", BRANCH)
        (self.repo / "b.txt").write_text("two\n")
        git(self.repo, "add", "b.txt")
        git(self.repo, "commit", "-q", "-m", "work")

    def test_ship_pushes_creates_pr_and_sets_pr_review(self):
        self._on_task_branch_with_commit()
        log = self.root / "gh.log"
        self.fake_gh(f'echo "$@" > "{log}"\necho https://github.com/o/r/pull/77\n')
        body = self.root / "body.md"
        body.write_text("body\n")
        code, out, err = self.step("ship", "--task-dir", str(self.task), "--repo", str(self.repo),
                                   "--title", "My title", "--body-file", str(body), "--no-cost")
        self.assertEqual(code, 0, err)
        self.assertIn("SHIP-OK pr=77", out)
        pushed = git(self.origin, "rev-parse", "--verify", f"refs/heads/{BRANCH}", check=False)
        self.assertEqual(pushed.returncode, 0)
        self.assertEqual(log.read_text().strip(),
                         f"pr create --draft --assignee @me --base main --title My title --body-file {body}")
        t = self.task_state()
        self.assertEqual((t["stage"], t["pr"]), ("pr-review", 77))

    def test_ship_push_or_gh_failure_sets_blocked(self):
        self._on_task_branch_with_commit()
        self.fake_gh("echo 'boom: no auth' >&2\nexit 1\n")
        # (a) push fails: remote points nowhere
        git(self.repo, "remote", "set-url", "origin", str(self.root / "missing.git"))
        code, out, _ = self.step("ship", "--task-dir", str(self.task), "--repo", str(self.repo), "--no-cost")
        self.assertNotEqual(code, 0)
        self.assertIn("SHIP-BLOCKED", out)
        t = self.task_state()
        self.assertEqual(t["stage"], "blocked")
        self.assertIn("git push failed", t["note"])
        # (b) push ok, gh fails
        self.state("task", "3", "stage=implementation", "note=")
        git(self.repo, "remote", "set-url", "origin", str(self.origin))
        code, out, _ = self.step("ship", "--task-dir", str(self.task), "--repo", str(self.repo), "--no-cost")
        self.assertNotEqual(code, 0)
        self.assertIn("SHIP-BLOCKED", out)
        t = self.task_state()
        self.assertEqual(t["stage"], "blocked")
        self.assertIn("boom: no auth", t["note"])

    def test_ship_wrong_branch_blocks_before_push(self):
        (self.repo / "c.txt").write_text("unpushed\n")
        git(self.repo, "add", "c.txt")
        git(self.repo, "commit", "-q", "-m", "unpushed on main")
        log = self.root / "gh.log"
        self.fake_gh(f'echo "$@" > "{log}"\necho https://github.com/o/r/pull/77\n')
        before = git(self.origin, "rev-parse", "refs/heads/main").stdout
        code, out, _ = self.step("ship", "--task-dir", str(self.task), "--repo", str(self.repo), "--no-cost")
        self.assertEqual(code, 1)
        self.assertIn("SHIP-BLOCKED wrong branch", out)
        self.assertEqual(git(self.origin, "rev-parse", "refs/heads/main").stdout, before)
        self.assertFalse(log.exists())
        t = self.task_state()
        self.assertEqual(t["stage"], "blocked")
        self.assertIn(BRANCH, t["note"])

    def test_ship_expected_branch_falls_back_to_state_json(self):
        (self.task / "0_plan.md").write_text(PLAN.replace(f"branch: {BRANCH}\n", ""))
        self.state("task", "3", f"branch={BRANCH}")
        self._on_task_branch_with_commit()
        git(self.repo, "switch", "-q", "main")
        self.fake_gh("echo https://github.com/o/r/pull/9\n")
        code, out, _ = self.step("ship", "--task-dir", str(self.task), "--repo", str(self.repo), "--no-cost")
        self.assertEqual(code, 1)
        self.assertIn("SHIP-BLOCKED wrong branch", out)

    def test_ship_records_effective_base(self):
        self._on_task_branch_with_commit()
        self.fake_gh("echo https://github.com/o/r/pull/12\n")
        code, out, err = self.step("ship", "--task-dir", str(self.task), "--repo", str(self.repo),
                                   "--base", "release", "--no-cost")
        self.assertEqual(code, 0, err)
        self.assertEqual(self.task_state()["base"], "release")

    def test_ship_recovers_when_pr_already_exists(self):
        self._on_task_branch_with_commit()
        self.fake_gh("echo 'a pull request for branch \"x\" into branch \"main\" already exists:' >&2\n"
                     "echo https://github.com/o/r/pull/55 >&2\nexit 1\n")
        code, out, err = self.step("ship", "--task-dir", str(self.task), "--repo", str(self.repo), "--no-cost")
        self.assertEqual(code, 0, err)
        self.assertIn("SHIP-OK pr=55", out)
        t = self.task_state()
        self.assertEqual((t["stage"], t["pr"]), ("pr-review", 55))

    def test_ship_rejected_push_note_has_the_reason(self):
        self._on_task_branch_with_commit()
        other = self.root / "other"
        subprocess.run(["git", "clone", "-q", str(self.origin), str(other)], check=True, capture_output=True)
        for k, v in (("user.name", "T"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            git(other, "config", k, v)
        git(other, "switch", "-q", "-c", BRANCH)
        (other / "z.txt").write_text("z\n")
        git(other, "add", "z.txt")
        git(other, "commit", "-q", "-m", "other")
        git(other, "push", "-q", "origin", BRANCH)
        self.fake_gh("exit 1\n")
        code, out, _ = self.step("ship", "--task-dir", str(self.task), "--repo", str(self.repo), "--no-cost")
        self.assertEqual(code, 1)
        self.assertIn("SHIP-BLOCKED git push failed", out)
        note = self.task_state()["note"]
        self.assertTrue("rejected" in note or "failed to push" in note, note)
        self.assertNotRegex(note, r"^git push failed: To ")

    def _close_task(self):
        path = self.feature / "state.json"
        st = json.loads(path.read_text())
        st["tasks"]["3"]["stage"] = "closed"
        path.write_text(json.dumps(st))

    def test_ship_closed_task_has_no_side_effects(self):
        self._on_task_branch_with_commit()
        self._close_task()
        log = self.root / "gh.log"
        self.fake_gh(f'echo "$@" > "{log}"\necho https://github.com/o/r/pull/77\n')
        code, _, err = self.step("ship", "--task-dir", str(self.task), "--repo", str(self.repo),
                                 "--title", "t", "--no-cost")
        self.assertEqual(code, 1)
        self.assertIn("task 3 is closed", err)
        pushed = git(self.origin, "rev-parse", "--verify", f"refs/heads/{BRANCH}", check=False)
        self.assertNotEqual(pushed.returncode, 0)
        self.assertFalse(log.exists())

    def test_branch_closed_task_does_not_switch(self):
        self._close_task()
        code, _, err = self.step("branch", "--task-dir", str(self.task), "--repo", str(self.repo))
        self.assertEqual(code, 1)
        self.assertIn("task 3 is closed", err)
        self.assertEqual(self.current_branch(), "main")

    def test_state_updates_stage_and_note(self):
        code, out, err = self.step("state", "--task-dir", str(self.task), "failed", "tests red")
        self.assertEqual(code, 0, err)
        self.assertIn("STATE-OK", out)
        t = self.task_state()
        self.assertEqual((t["stage"], t["note"]), ("failed", "tests red"))
        code, out, _ = self.step("state", "--task-dir", str(self.task), "blocked", "waiting on API")
        self.assertEqual(code, 0)
        t = self.task_state()
        self.assertEqual((t["stage"], t["note"]), ("blocked", "waiting on API"))
        self.assertIn("blocked", (self.feature / "state.md").read_text())
        before = (self.feature / "state.json").read_text()
        code, _, _ = self.step("state", "--task-dir", str(self.task), "bogus-stage")
        self.assertNotEqual(code, 0)
        self.assertEqual((self.feature / "state.json").read_text(), before)


if __name__ == "__main__":
    unittest.main()
