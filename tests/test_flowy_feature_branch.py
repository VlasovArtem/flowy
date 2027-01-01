"""bin/flowy-task-step: the feature branch epic/<feature> and base resolution (feature-branch ADR, subprocess tests)."""
import json
import re
import subprocess
import unittest

from tests.helpers import BIN, ROOT
from tests.test_flowy_task_step import (BRANCH, DEPENDENCY, HAS_YQ, REAL_GIT, GitFixtureMixin, git, plan_text,
                                        write_executable)
from tests.state_helper import read_state, write_state

EPIC = "epic/demo"
# these set up their own task count; every other test gets the three tasks a feature branch needs
OWN_TASKS = {"test_three_tasks_create_feature_branch", "test_two_tasks_keep_base",
             "test_recorded_branch_kept_below_threshold",
             "test_started_task_keeps_base_when_third_task_added",
             "test_dependent_task_keeps_base_below_threshold",
             "test_named_feature_branch_ignores_count_and_started_tasks", "test_named_feature_branch_with_main_only_fetch_refspec"}


@unittest.skipUnless(HAS_YQ, "yq is required to read flowy.yaml")
class FeatureBranchTest(GitFixtureMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.github(self._testMethodName != "test_no_github_repo_keeps_base")

    def github(self, on):
        if on:
            self.write_config("git:\n  base: main\n")
            self.state("link", "repo=o/r")
        if self._testMethodName not in OWN_TASKS:
            self.register("1", "2")

    def register(self, *numbers):
        for n in numbers:
            self.state("task", n, "stage=todo")

    def open_task_issue(self):
        """ship on a GitHub feature needs an open task issue."""
        self.state("task", "3", "issue=12")
        self.fake_gh("""case "$1 $2" in "issue view") echo '{"state":"OPEN"}';; """
                     """*) echo https://github.com/o/r/pull/77;; esac\n""")

    def run_branch(self, *args, task=None):
        return self.step("branch", "--task-dir", str(task or self.task), "--repo", str(self.repo), *args)

    def run_worktree(self, *args):
        return self.step("worktree", "--task-dir", str(self.task), "--repo", str(self.repo), *args)

    def origin_ref(self, name):
        r = git(self.origin, "rev-parse", "--verify", "--quiet", f"refs/heads/{name}", check=False)
        return r.stdout.strip() or None

    def feature_state(self):
        return read_state(self.feature, home=self.root)

    def feature_cmd(self, *args):
        r = subprocess.run([str(BIN / "flowy-state"), str(self.feature), "feature", *args], cwd=self.repo,
                           env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def commit_and_push(self, branch, name, start="main"):
        """Publish <branch> as <start> plus one commit; no local branch is left behind."""
        git(self.repo, "switch", "-q", "-c", "tmp-publish", start)
        (self.repo / name).write_text(name + "\n")
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", name)
        git(self.repo, "push", "-q", "origin", f"tmp-publish:refs/heads/{branch}")
        git(self.repo, "switch", "-q", "main")
        git(self.repo, "branch", "-q", "-D", "tmp-publish")

    def local_branches(self):
        return git(self.repo, "for-each-ref", "--format=%(refname)", "refs/heads").stdout.split()

    def sha(self, ref):
        return git(self.repo, "rev-parse", ref).stdout.strip()

    def assert_branch_ok(self, result, base, branch=BRANCH):
        code, out, err = result
        self.assertEqual(code, 0, out + err)
        self.assertIn(f"BRANCH-OK branch={branch} base={base}", out.splitlines())

    def assert_blocked_without_branch(self, result, cause):
        code, out, err = result
        self.assertEqual(code, 1, out + err)
        self.assertTrue(out.startswith("BRANCH-BLOCKED"), out + err)
        self.assertRegex(self.task_state().get("note", ""), cause)
        self.assertNotIn(f"refs/heads/{BRANCH}", self.local_branches())
        self.assertNotIn("branch", self.feature_state())

    def test_worktree_creates_named_feature_branch(self):
        for name in ("plan", "state"):
            with self.subTest(name):
                self.fresh()
                self.github(True)
                self.register("3")
                if name == "plan":
                    self.write_plan(base=EPIC)
                else:
                    self.state("task", "3", f"base={EPIC}")
                self.assertIsNone(self.origin_ref(EPIC))
                code, out, err = self.run_worktree()
                self.assertEqual(code, 0, out + err)
                path = out.strip().splitlines()[-1]
                self.assertIsNotNone(self.origin_ref(EPIC))
                self.assertEqual(self.origin_ref(EPIC), self.origin_ref("main"))
                self.assertEqual(self.feature_state().get("branch"), EPIC)
                self.assertEqual(git(path, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), BRANCH)
                self.assertEqual(git(path, "rev-parse", "HEAD").stdout.strip(), self.origin_ref(EPIC))

    def test_named_feature_branch_with_main_only_fetch_refspec(self):
        self.fresh()
        self.github(True)
        self.write_plan(base=EPIC)
        self.register("3")
        git(self.repo, "config", "remote.origin.fetch", "+refs/heads/main:refs/remotes/origin/main")
        code, out, err = self.run_worktree()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.origin_ref(EPIC), self.origin_ref("main"))
        self.assertEqual(self.feature_state().get("branch"), EPIC)
        code, out, err = self.run_worktree()  # a retry sees the existing epic through the explicit fetch
        self.assertNotIn("BLOCKED", out + err)

    def test_named_feature_branch_ignores_count_and_started_tasks(self):
        for name, others, started in (("one task", (), None), ("task 2 started", ("1", "2"), "2")):
            with self.subTest(name):
                self.fresh()
                self.github(True)
                self.write_plan(base=EPIC)
                self.register("3", *others)
                if started:
                    path = self.feature / "state.json"
                    st = read_state(self.feature, home=self.root)
                    st["tasks"][started]["stage"] = "implementation"
                    write_state(self.feature, st, home=self.root)
                self.assert_branch_ok(self.run_branch(), EPIC)
                self.assertIsNotNone(self.origin_ref(EPIC))
                self.assertEqual(self.origin_ref(EPIC), self.origin_ref("main"))
                self.assertEqual(self.feature_state().get("branch"), EPIC)
        with self.subTest("explicit --base is literal"):
            self.fresh()
            self.github(True)
            self.register("3")
            code, out, err = self.run_branch("--base", EPIC)
            self.assertEqual(code, 1, out + err)
            self.assertTrue(out.startswith("BRANCH-BLOCKED"), out + err)
            self.assertIsNone(self.origin_ref(EPIC))
            self.assertNotIn("branch", self.feature_state())

    def test_three_tasks_create_feature_branch(self):
        self.register("1", "2", "3")
        self.assert_branch_ok(self.run_branch(), EPIC)
        self.assertEqual(self.origin_ref(EPIC), self.origin_ref("main"))
        self.assertEqual(self.feature_state().get("branch"), EPIC)
        self.assertEqual(self.task_state().get("base"), EPIC)

    def test_two_tasks_keep_base(self):
        for name, tasks, closed in (("one", (), ()), ("two", ("1",), ()), ("three, one closed", ("1", "2"), ("1",))):
            with self.subTest(name):
                self.fresh()
                self.github(True)
                self.register("3", *tasks)
                if closed:  # `task` refuses stage=closed, only `close` sets it
                    path = self.feature / "state.json"
                    st = read_state(self.feature, home=self.root)
                    for n in closed:
                        st["tasks"][n]["stage"] = "closed"
                    write_state(self.feature, st, home=self.root)
                self.assert_branch_ok(self.run_branch(), "main")
                self.assertEqual(self.task_state()["base"], "main")
                self.assertIsNone(self.origin_ref(EPIC))
                self.assertNotIn("branch", self.feature_state())

    def test_recorded_branch_kept_below_threshold(self):
        git(self.origin, "update-ref", f"refs/heads/{EPIC}", "refs/heads/main")
        self.feature_cmd(f"branch={EPIC}")
        self.assertEqual(list(self.feature_state()["tasks"]), ["3"])
        self.assert_branch_ok(self.run_branch(), EPIC)
        self.assertEqual(self.task_state()["base"], EPIC)

    def test_started_task_keeps_base_when_third_task_added(self):
        self.register("1")
        self.assert_branch_ok(self.run_branch(), "main")
        self.register("2")
        self.assert_branch_ok(self.run_branch(), "main")
        self.assertIsNone(self.origin_ref(EPIC))
        self.assertNotIn("branch", self.feature_state())

    def test_branch_creates_feature_branch_from_base(self):
        self.assertIsNone(self.origin_ref(EPIC))
        self.assert_branch_ok(self.run_branch(), EPIC)
        self.assertIsNotNone(self.origin_ref(EPIC))
        self.assertEqual(self.origin_ref(EPIC), self.origin_ref("main"))
        self.assertEqual(self.feature_state().get("branch"), EPIC)
        self.assertEqual(self.task_state().get("base"), EPIC)
        self.assertEqual(self.sha(BRANCH), self.origin_ref(EPIC))
        self.assertNotIn(f"refs/heads/{EPIC}", self.local_branches())
        self.assertIn("base: main\n", (self.task / "0_plan.md").read_text())

    def test_branch_reuses_feature_branch_ahead_of_base(self):
        self.commit_and_push(EPIC, "epic.txt")
        before = self.origin_ref(EPIC)
        self.assertNotEqual(before, self.origin_ref("main"))
        self.assert_branch_ok(self.run_branch(), EPIC)
        self.assertEqual(self.origin_ref(EPIC), before)
        self.assertEqual(self.sha(BRANCH), before)
        self.assertEqual(self.feature_state().get("branch"), EPIC)

    def test_branch_blocks_feature_branch_not_based_on_git_base(self):
        tree = git(self.origin, "hash-object", "-w", "-t", "tree", "/dev/null").stdout.strip()
        orphan = git(self.origin, "-c", "user.name=T", "-c", "user.email=t@example.com",
                     "commit-tree", tree, "-m", "orphan").stdout.strip()
        git(self.origin, "update-ref", f"refs/heads/{EPIC}", orphan)
        before = self.refs(self.origin)
        self.assert_blocked_without_branch(self.run_branch(), r"(?i)not based on main")
        self.assertEqual(self.refs(self.origin), before)

    def test_branch_blocks_when_feature_branch_push_fails(self):
        for name, plan_base in (("base main", "main"), ("base named", EPIC)):
            with self.subTest(name):
                self.fresh()
                self.github(True)
                self.write_plan(base=plan_base)
                hook = self.origin / "hooks" / "pre-receive"
                hook.parent.mkdir(exist_ok=True)
                write_executable(hook, 'while read old new ref; do\n'
                                       '  case "$ref" in refs/heads/epic/*) echo "no epics" >&2; exit 1;; esac\n'
                                       'done\n')
                self.assert_blocked_without_branch(self.run_branch(), r"(?i)feature branch.*push")
                self.assertIsNone(self.origin_ref(EPIC))

    def test_branch_tolerates_lost_push_race(self):
        marker = self.root / "raced"
        write_executable(
            self.bindir / "git",
            f'if [ "$1" = "push" ]; then\n'
            f'  case "$*" in *refs/heads/{EPIC}*)\n'
            f'    if [ ! -e "{marker}" ]; then\n'
            f'      : > "{marker}"\n'
            f'      "{REAL_GIT}" -C "{self.origin}" update-ref refs/heads/{EPIC} refs/heads/main\n'
            f'      echo " ! [rejected] {EPIC} (fetch first)" >&2\n'
            f'      exit 1\n'
            f'    fi;;\n'
            f'  esac\n'
            f'fi\n'
            f'exec "{REAL_GIT}" "$@"\n')
        self.assert_branch_ok(self.run_branch(), EPIC)
        self.assertTrue(marker.exists(), "the push of the feature branch was never attempted")
        self.assertEqual(self.feature_state().get("branch"), EPIC)
        self.assertEqual(self.origin_ref(EPIC), self.origin_ref("main"))

    def test_worktree_ensures_feature_branch(self):
        code, out, err = self.run_worktree()
        self.assertEqual(code, 0, out + err)
        path = out.strip().splitlines()[-1]
        self.assertIsNotNone(self.origin_ref(EPIC))
        self.assertEqual(self.origin_ref(EPIC), self.origin_ref("main"))
        self.assertEqual(self.feature_state().get("branch"), EPIC)
        self.assertEqual(git(path, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), BRANCH)
        self.assertEqual(git(path, "merge-base", "--is-ancestor", f"origin/{EPIC}", "HEAD", check=False).returncode, 0)
        self.assertFalse(self.task_state().get("base"))

    def test_ship_targets_recorded_feature_branch(self):
        self.assert_branch_ok(self.run_branch(), EPIC)
        (self.repo / "work.txt").write_text("work\n")
        git(self.repo, "add", "work.txt")
        git(self.repo, "commit", "-q", "-m", "work")
        self.state("task", "3", "base=main")  # ship must resolve the feature branch itself
        self.open_task_issue()
        self.clear_logs()
        code, out, err = self.step("ship", "--task-dir", str(self.task), "--repo", str(self.repo), "--no-cost")
        self.assertEqual(code, 0, out + err)
        created = [line for line in self.calls(self.gh_log) if line.startswith("pr create")]
        self.assertEqual(len(created), 1, created)
        self.assertIn(f"--base {EPIC} ", created[0])
        self.assertEqual(self.task_state()["base"], EPIC)

    def test_dependency_task_keeps_dependency_base(self):
        self.commit_and_push(DEPENDENCY, "dep.txt")
        self.state("task", "2", "stage=todo", f"branch={DEPENDENCY}")
        self.state("task", "3", "depends=2")
        self.write_plan(base=DEPENDENCY)
        self.assert_branch_ok(self.run_branch(), DEPENDENCY)
        self.assertEqual(self.task_state()["base"], DEPENDENCY)
        self.assertIsNone(self.origin_ref(EPIC))
        self.assertNotIn("branch", self.feature_state())

    def test_dependent_task_bases_on_feature_branch(self):
        self.commit_and_push(EPIC, "dep.txt")
        self.state("task", "2", "stage=todo")
        self.state("task", "3", "depends=2")
        self.assert_branch_ok(self.run_branch(), EPIC)
        self.assertEqual(self.task_state()["base"], EPIC)
        self.assertEqual(self.feature_state().get("branch"), EPIC)
        self.assertEqual(self.sha(BRANCH), self.origin_ref(EPIC))
        self.assertEqual(git(self.repo, "merge-base", "--is-ancestor", self.origin_ref(EPIC), BRANCH,
                             check=False).returncode, 0)
        self.assertIn("dep.txt", git(self.repo, "ls-tree", "--name-only", BRANCH).stdout.split())

    def test_dependent_task_keeps_base_below_threshold(self):
        self.register("2", "3")
        self.state("task", "3", "depends=2")
        self.assert_branch_ok(self.run_branch(), "main")
        self.assertEqual(self.task_state()["base"], "main")
        self.assertIsNone(self.origin_ref(EPIC))
        self.assertNotIn("branch", self.feature_state())

    def test_worktree_ensures_feature_branch_for_dependent_task(self):
        self.state("task", "2", "stage=todo")
        self.state("task", "3", "depends=2")
        code, out, err = self.run_worktree()
        self.assertEqual(code, 0, out + err)
        path = out.strip().splitlines()[-1]
        self.assertIsNotNone(self.origin_ref(EPIC))
        self.assertEqual(self.feature_state().get("branch"), EPIC)
        self.assertEqual(git(path, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip(), BRANCH)
        self.assertEqual(git(path, "merge-base", "--is-ancestor", f"origin/{EPIC}", "HEAD", check=False).returncode, 0)

    def test_in_flight_feature_gets_no_feature_branch(self):
        self.state("task", "2", "stage=implementation", "branch=feature/demo/2-x")
        self.assert_branch_ok(self.run_branch(), "main")
        self.assertEqual(self.task_state()["base"], "main")
        self.assertIsNone(self.origin_ref(EPIC))
        self.assertNotIn("branch", self.feature_state())

    def test_registered_base_is_not_rewritten(self):
        self.state("task", "3", "base=main")
        git(self.origin, "update-ref", f"refs/heads/{EPIC}", "refs/heads/main")
        self.feature_cmd(f"branch={EPIC}")
        self.state("task", "3", "stage=todo")
        self.assertEqual(self.task_state()["base"], "main")
        self.assert_branch_ok(self.run_branch(), EPIC)
        self.assertEqual(self.task_state()["base"], EPIC)

    def test_feature_branch_accepted_as_explicit_base(self):
        git(self.origin, "update-ref", f"refs/heads/{EPIC}", "refs/heads/main")
        self.feature_cmd(f"branch={EPIC}")
        self.assert_branch_ok(self.run_branch("--base", EPIC), EPIC)
        self.assertEqual(self.task_state()["base"], EPIC)

    def test_feature_branch_refused_as_task_branch(self):
        self.feature_cmd(f"branch={EPIC}")
        git(self.origin, "update-ref", f"refs/heads/{EPIC}", "refs/heads/main")
        self.write_plan(branch=EPIC)
        common = ["--task-dir", str(self.task), "--repo", str(self.repo)]
        for command, extra in (("branch", []), ("worktree", []), ("ship", ["--no-cost"]),
                               ("commit", ["--type", "feat", "--summary", "x"])):
            with self.subTest(command=command):
                code, out, err = self.step(command, *common, *extra)
                self.assertEqual(code, 1, out + err)
                self.assertTrue(out.startswith(f"{command.upper()}-BLOCKED"), out + err)
                self.assertRegex(out, r"(?i)protected")
        self.assertNotIn(f"refs/heads/{EPIC}", self.local_branches())

    def test_stacked_task_branch_equal_to_feature_branch_is_refused(self):
        self.commit_and_push(DEPENDENCY, "dep.txt")
        self.feature_cmd(f"branch={EPIC}")
        for name in (EPIC, "EPIC/demo"):
            with self.subTest(branch=name):
                (self.task / "0_plan.md").write_text(plan_text(branch=name, base=DEPENDENCY))
                code, out, err = self.run_branch()
                self.assertEqual(code, 1, out + err)
                self.assertTrue(out.startswith("BRANCH-BLOCKED"), out + err)
                self.assertRegex(self.task_state().get("note", ""), r"(?i)protected")
                self.assertNotIn(f"refs/heads/{name}", self.local_branches())

    def test_no_github_repo_keeps_base(self):
        before = self.refs(self.origin)
        self.assert_branch_ok(self.run_branch(), "main")
        self.assertEqual(self.task_state()["base"], "main")
        self.assertEqual(self.refs(self.origin), before)
        self.assertNotIn("branch", self.feature_state())

    def test_feature_branch_and_task_branch_coexist(self):
        self.assert_branch_ok(self.run_branch(), EPIC)
        refs = self.refs(self.repo)
        self.assertIn(f"refs/remotes/origin/{EPIC}", refs)
        self.assertIn(f"refs/heads/{BRANCH}", refs)

    def test_protection_reads_feature_branch_from_state_json(self):
        self.commit_and_push(DEPENDENCY, "dep.txt")
        self.feature_cmd("branch=release/x")
        (self.task / "0_plan.md").write_text(plan_text(branch="release/x", base=DEPENDENCY))
        code, out, err = self.run_branch()
        self.assertEqual(code, 1, out + err)
        self.assertTrue(out.startswith("BRANCH-BLOCKED"), out + err)
        self.assertRegex(self.task_state().get("note", ""), r"(?i)protected")
        self.assertNotIn("refs/heads/release/x", self.local_branches())

    def test_registered_todo_tasks_do_not_block_feature_branch(self):
        for n in ("1", "2", "3"):
            self.state("task", n, "stage=todo", f"branch=feature/demo/{n}-step", "base=main")
        first = self.feature / "tasks" / "1"
        first.mkdir()
        (first / "0_plan.md").write_text(
            plan_text(branch="feature/demo/1-step").replace("task: 3\n", "task: 1\n"))
        self.assert_branch_ok(self.run_branch(task=first), EPIC, branch="feature/demo/1-step")
        self.assertIsNotNone(self.origin_ref(EPIC))
        self.assertEqual(self.feature_state()["tasks"]["1"]["base"], EPIC)

    def test_branch_reuses_feature_branch_when_base_advanced(self):
        git(self.origin, "update-ref", f"refs/heads/{EPIC}", "refs/heads/main")
        before = self.origin_ref(EPIC)
        self.commit_and_push("main", "later.txt")
        self.assertNotEqual(self.origin_ref("main"), before)
        self.assert_branch_ok(self.run_branch(), EPIC)
        self.assertEqual(self.origin_ref(EPIC), before)
        self.assertEqual(self.sha(BRANCH), before)

    def assert_current_task_in_flight(self, field):
        self.state("task", "3", field)
        self.assert_branch_ok(self.run_branch(), "main")
        self.assertIsNone(self.origin_ref(EPIC))
        self.assertNotIn("branch", self.feature_state())

    def test_current_task_with_pr_keeps_base(self):
        self.assert_current_task_in_flight("pr=5")

    def test_current_task_with_worktree_keeps_base(self):
        self.assert_current_task_in_flight(f"worktree={self.root / 'old-worktree'}")

    def test_feature_branch_deleted_on_origin_is_created_again(self):
        self.commit_and_push(EPIC, "epic.txt")
        git(self.repo, "fetch", "-q", "origin")
        self.feature_cmd(f"branch={EPIC}")
        git(self.origin, "update-ref", "-d", f"refs/heads/{EPIC}")
        self.assertIn(f"refs/remotes/origin/{EPIC}", self.refs(self.repo))
        self.assert_branch_ok(self.run_branch(), EPIC)
        self.assertEqual(self.origin_ref(EPIC), self.origin_ref("main"))
        self.assertEqual(self.sha(BRANCH), self.origin_ref("main"))

    def test_feature_branch_push_sends_no_tags(self):
        git(self.repo, "config", "push.followTags", "true")
        git(self.repo, "tag", "-a", "-m", "local", "local-only")
        self.assert_branch_ok(self.run_branch(), EPIC)
        self.assertNotIn("refs/tags/local-only", self.refs(self.origin))

    def test_task_blocked_on_feature_push_does_not_count_as_started(self):
        self.state("task", "1", "stage=todo", "branch=feature/demo/1-step")
        first = self.feature / "tasks" / "1"
        first.mkdir()
        (first / "0_plan.md").write_text(
            plan_text(branch="feature/demo/1-step").replace("task: 3\n", "task: 1\n"))
        hook = self.origin / "hooks" / "pre-receive"
        hook.parent.mkdir(exist_ok=True)
        write_executable(hook, 'exit 1\n')
        code, out, err = self.run_branch(task=first)
        self.assertEqual(code, 1, out + err)
        self.assertEqual(self.feature_state()["tasks"]["1"]["stage"], "blocked")
        hook.unlink()
        self.assert_branch_ok(self.run_branch(), EPIC)

    def test_blocked_task_with_a_task_branch_counts_as_started(self):
        for where in ("local", "origin"):
            with self.subTest(where=where):
                self.fresh()
                self.github(True)
                self.state("task", "2", "stage=blocked", "branch=feature/demo/2-x")
                if where == "local":
                    git(self.repo, "branch", "feature/demo/2-x")
                else:
                    git(self.origin, "update-ref", "refs/heads/feature/demo/2-x", "refs/heads/main")
                self.assert_branch_ok(self.run_branch(), "main")
                self.assertIsNone(self.origin_ref(EPIC))

    def test_gate_resolves_the_same_base_as_ship(self):
        self.write_config("git:\n  base: main\ncommands:\n  generate:\n"
                          "    - {name: gen, run: 'true', when: 'epic*'}\n")
        self.commit_and_push(EPIC, "epic.txt")
        self.assert_branch_ok(self.run_branch(), EPIC)
        self.state("task", "3", "base=main")
        code, out, err = self.step("gate", "--task-dir", str(self.task), "--repo", str(self.repo))
        self.assertEqual(code, 0, out + err)
        self.assertTrue(out.startswith("GATE-OK"), out + err)

    def test_coordinator_commands_pass_no_base(self):
        text = (ROOT / "skills" / "flowy-task" / "coordinator.md").read_text()
        commands = re.findall(r"`(~/git/flowy/bin/flowy-task-step (?:branch|ship) [^`]*)`", text)
        self.assertEqual({c.split()[1] for c in commands}, {"branch", "ship"}, commands)
        for command in commands:
            self.assertNotIn("--base", command)

    def test_worktree_branch_ship_without_base_targets_feature_branch(self):
        code, out, err = self.run_worktree()
        self.assertEqual(code, 0, out + err)
        path = out.strip().splitlines()[-1]
        common = ["--task-dir", str(self.task), "--repo", path]
        self.assert_branch_ok(self.step("branch", *common, "--branch", BRANCH), EPIC)
        (self.root / path / "work.txt").write_text("work\n")
        git(path, "add", "work.txt")
        git(path, "commit", "-q", "-m", "work")
        self.open_task_issue()
        self.clear_logs()
        code, out, err = self.step("ship", *common, "--no-cost")
        self.assertEqual(code, 0, out + err)
        created = [line for line in self.calls(self.gh_log) if line.startswith("pr create")]
        self.assertEqual(len(created), 1, created)
        self.assertIn(f"--base {EPIC} ", created[0])


if __name__ == "__main__":
    unittest.main()
