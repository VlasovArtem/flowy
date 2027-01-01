"""Tests for `flowy-task-step start-gate` and the shared base resolver (feature 243, task 4)."""
import importlib.machinery
import importlib.util
import json
import subprocess
import sys
import unittest
from unittest import mock

from tests.helpers import copy_tree
from tests.test_flowy_task_worktree import BRANCH, HAS_YQ, PLAN, ROOT, Fixture, git, write_exec
from tests.state_helper import read_state, write_state

import flowy_statefile  # noqa: E402

REFUSAL = "multiple dependencies not supported yet"


@unittest.skipUnless(HAS_YQ, "yq is required")
class GateTest(Fixture, unittest.TestCase):
    def setUp(self):
        self.make_fixture()
        copy_tree(ROOT / "tui", self.fh / "tui")
        for n in ("1", "2"):
            self.state("task", n, "stage=merged", f"title=dep{n}")

    def step(self, cmd, *args):
        return subprocess.run([str(self.fh / "bin" / "flowy-task-step"), cmd, "--task-dir", str(self.task), *args],
                              cwd=self.t, env=self.env, capture_output=True, text=True, timeout=60)

    def assert_passes(self):
        r = self.step("start-gate")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(REFUSAL, self.task_state().get("note") or "")

    def assert_refused(self, *args):
        before = self.task_state()
        r = self.step("start-gate", *args)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(REFUSAL, r.stderr)
        after = self.task_state()
        self.assertIn(REFUSAL, after.get("note") or "")
        for key in ("note", "updated"):
            before.pop(key, None)
            after.pop(key, None)
        self.assertEqual(after, before)

    def plan_table(self, depends="", base=""):
        (self.feature / "1_plan.md").write_text(
            "# Plan\n\n## Tasks\n\n| # | Title | Depends on | Base | Review | Branch |\n|---|---|---|---|---|---|\n"
            f"| 3 | Step | {depends} | {base} | standard | {BRANCH} |\n")

    def frontmatter_base(self, base):
        line = f"base: {base}\n" if base else ""
        (self.task / "0_plan.md").write_text(PLAN.replace("base: main\n", line))

    def git_base(self, name):
        config = self.ws_dir / "flowy.yaml"
        line = f"  base: {name}\n" if name else "  integration: main\n"
        config.write_text(config.read_text().replace("  base: main\n", line))

    def push_branch(self, name):
        """origin/<name> with one commit of its own; returns its sha."""
        git(self.repo, "switch", "-q", "-c", name, "main")
        (self.repo / f"{name}.txt").write_text(name)
        git(self.repo, "add", f"{name}.txt")
        git(self.repo, "commit", "-q", "-m", name)
        git(self.repo, "push", "-q", "origin", name)
        sha = git(self.repo, "rev-parse", "HEAD").stdout.strip()
        git(self.repo, "switch", "-q", "main")
        git(self.repo, "branch", "-q", "-D", name)
        return sha

    def test_two_distinct_deps_refused(self):
        self.frontmatter_base("")
        self.plan_table(base="main")  # a base that a passing gate would fill
        self.state("task", "3", "depends=1,2")
        self.assert_refused()
        self.assertFalse(self.task_state().get("base"))

    def test_two_distinct_deps_from_plan_table_refused(self):
        self.plan_table(depends="1, 2")
        self.assert_refused()

    def test_duplicate_dep_counts_once(self):
        self.plan_table(depends="1, 1")
        self.assert_passes()

    def test_unresolved_dep_not_counted(self):
        self.plan_table(depends="1, 9")
        self.assert_passes()

    def test_unset_base_filled_from_plan(self):
        self.git_base("trunk")
        for source in ("table", "frontmatter"):
            with self.subTest(source):
                self.state("task", "3", "base=")
                self.frontmatter_base("main" if source == "frontmatter" else "")
                self.plan_table(base="main" if source == "table" else "")
                self.assert_passes()
                self.assertEqual(self.task_state().get("base"), "main")

    def test_set_base_kept(self):
        self.plan_table(base="main")
        self.state("task", "3", "base=dev")
        self.assert_passes()
        self.assertEqual(self.task_state()["base"], "dev")

    def test_falls_back_to_git_base(self):
        self.git_base("trunk")
        self.frontmatter_base("")
        self.assert_passes()
        self.assertEqual(self.task_state().get("base"), "trunk")

    def test_unresolvable_base_refused_with_note(self):
        self.git_base("")
        self.frontmatter_base("")
        r = self.step("start-gate")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        task = self.task_state()
        self.assertIn("base", task.get("note") or "")
        self.assertFalse(task.get("base"))
        self.assertEqual(task["stage"], "todo")
        self.assertFalse((self.task / ".run").exists())

    def test_applies_without_ticket(self):
        for issue in ("", "7"):
            with self.subTest(issue=issue):
                self.state("task", "3", f"issue={issue}", "base=", "note=", "depends=")
                self.assert_passes()
                self.assertEqual(self.task_state().get("base"), "main")
                self.state("task", "3", "depends=1,2")
                self.assert_refused()

    def test_force_does_not_bypass(self):
        self.state("task", "3", "depends=1,2")
        self.assert_refused("--force")

    def test_closed_task_refused_without_state_change(self):
        path = self.feature / "state.json"  # flowy-state only closes through `close`
        state = read_state(self.feature, home=self.t)
        state["tasks"]["3"]["stage"] = "closed"
        write_state(self.feature, state, home=self.t)
        before = self.task_state()
        r = self.step("start-gate")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("task 3 is closed", r.stderr)
        self.assertEqual(self.task_state(), before)

    def test_gate_ship_commit_default_base_is_the_resolved_one(self):
        loader = importlib.machinery.SourceFileLoader("flowy_task_step", str(self.fh / "bin" / "flowy-task-step"))
        script = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        with mock.patch.object(sys, "path", list(sys.path)), mock.patch.object(sys, "dont_write_bytecode", True):
            loader.exec_module(script)
        self.state("task", "3", "base=dev")
        ctx = script.resolve_context(self.task)

        class Seen(Exception):
            pass

        calls = {"gate": ("check_gate", 1, lambda base: script.cmd_gate(ctx, base)),
                 "ship": ("resolve_branches", 2, lambda base: script.cmd_ship(ctx, "t", None, "", base, None, False)),
                 "commit": ("resolve_branches", 2, lambda base: script.cmd_commit(ctx, "feat", "", "", "s"))}
        for name, (target, index, call) in calls.items():
            def capture(*args, _index=index, **kwargs):
                raise Seen(args[_index])

            with self.subTest(name), mock.patch.object(script, target, side_effect=capture), \
                    mock.patch.object(sys, "stdout"):
                with self.assertRaises(Seen) as caught:
                    call(None)
                self.assertEqual(caught.exception.args[0], "dev")
                if name != "commit":  # commit takes no --base
                    with self.assertRaises(Seen) as caught:
                        call("other")
                    self.assertEqual(caught.exception.args[0], "other")

    def test_plan_table_base_wins_over_frontmatter(self):
        self.plan_table(base="dev")
        self.assert_passes()
        self.assertEqual(self.task_state().get("base"), "dev")

    def test_yq_failure_reported_as_such(self):
        self.frontmatter_base("")
        write_exec(self.t / "fake" / "yq", "#!/bin/sh\necho broken >&2\nexit 1\n")
        self.env["PATH"] = f"{self.t / 'fake'}:{self.env['PATH']}"
        r = self.step("start-gate")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("workspace config: yq failed", r.stderr)
        self.assertNotIn("no base branch", r.stderr)
        r = self.step("branch")
        self.assertIn("BRANCH-BLOCKED workspace config", r.stdout, r.stderr)

    def test_unregistered_task_refused_without_creating_it(self):
        other = self.feature / "tasks" / "4"
        other.mkdir()
        (other / "0_plan.md").write_text(PLAN.replace("task: 3", "task: 4"))
        r = subprocess.run([str(self.fh / "bin" / "flowy-task-step"), "start-gate", "--task-dir", str(other)],
                           cwd=self.t, env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("START-GATE-REFUSED task 4 is not registered", r.stdout)
        self.assertIn("task 4 is not registered", r.stderr)
        self.assertNotIn("4", read_state(self.feature)["tasks"])

    def test_foreign_feature_refuses_start_steps(self):
        (self.feature / "state.local.json").unlink()
        self.assertTrue(flowy_statefile.is_foreign(self.feature))
        line = flowy_statefile.adopt_line(self.feature)
        before = self.task_state()
        steps = (("start-gate",), ("branch",), ("worktree",),
                 ("commit", "--type", "feat", "--summary", "x"), ("ship",))
        for args in steps:
            with self.subTest(args[0]):
                r = self.step(*args)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(line, r.stderr)
                if args[0] == "start-gate":
                    self.assertIn(f"START-GATE-REFUSED {line}", r.stdout)
                self.assertFalse(self.worktree_path.exists())
                self.assertEqual(self.task_state(), before)
        r = self.step("state", "implementation")  # a read-side step still works
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(line, r.stderr)

    def test_refusal_prints_result_line(self):
        self.state("task", "3", "depends=1,2")
        r = self.step("start-gate")
        self.assertIn(f"START-GATE-REFUSED {REFUSAL}", r.stdout)
        self.assertIn(REFUSAL, r.stderr)

    def test_worktree_unaffected_by_two_merged_deps(self):
        self.state("task", "3", "depends=1,2")
        r = self.step("worktree")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(REFUSAL, self.task_state().get("note") or "")

    def test_branch_and_worktree_use_state_base_first(self):
        sha = self.push_branch("dev")
        self.state("task", "3", "base=dev")
        with self.subTest("worktree"):
            r = self.step("worktree")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            head = git(self.worktree_path, "rev-parse", "HEAD").stdout.strip()
            git(self.repo, "worktree", "remove", "--force", str(self.worktree_path))
            git(self.repo, "branch", "-q", "-D", BRANCH)
            self.assertEqual(head, sha)
        with self.subTest("branch"):
            r = self.step("branch")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("base=dev", r.stdout)
            self.assertEqual(git(self.repo, "rev-parse", "HEAD").stdout.strip(), sha)


if __name__ == "__main__":
    unittest.main()
