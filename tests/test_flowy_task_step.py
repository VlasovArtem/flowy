import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from tests.helpers import BIN, clone_fixture, copy_tree, write_exec
from tests.state_inproc import run_state
from tests.state_helper import read_state, write_state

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


OTHER = "feature/demo/other"
DEPENDENCY = "feature/demo/2-dep"
REAL_GIT = shutil.which("git")
HAS_YQ = shutil.which("yq") is not None
REMEDY = r"(?i)\b(fix|set|correct|switch|check|remove|repair|add|rename|align|use|pass)\b"


def git(cwd, *args, check=True):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=check)


def plan_text(branch=BRANCH, base="main", title="Demo step"):
    """PLAN with the given frontmatter values; None drops the line."""
    text = PLAN
    for key, old, new in (("branch", BRANCH, branch), ("base", "main", base), ("title", "Demo step", title)):
        text = text.replace(f"{key}: {old}\n", "" if new is None else f"{key}: {new}\n")
    return text


def write_executable(path, script):
    write_exec(path, "#!/bin/sh\n" + script)


class GitFixtureMixin:
    """Git fixture built once per class; `fresh()` gives each test or case its own copy."""

    @staticmethod
    def _build(root):
        origin, repo = root / "origin.git", root / "repo"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        git(repo, "config", "user.name", "T")
        git(repo, "config", "user.email", "t@example.com")
        git(repo, "config", "commit.gpgsign", "false")
        (repo / "a.txt").write_text("one\n")
        git(repo, "add", "a.txt")
        git(repo, "commit", "-q", "-m", "init")
        git(repo, "remote", "add", "origin", str(origin))
        git(repo, "push", "-q", "-u", "origin", "main")
        feature = root / "features" / "demo"
        task = feature / "tasks" / "3"
        task.mkdir(parents=True)
        (task / "0_plan.md").write_text(PLAN)
        (feature / "state.md").write_text(
            "# Demo\n\nPhase: running\n\n| Task | Phase | Branch | PR | Validation | Review | Cost |\n"
            "|---|---|---|---|---|---|---|\n| 3 | todo | - | - | - | - | - |\n")
        env, bindir = GitFixtureMixin._env(root)
        bindir.mkdir()
        write_executable(bindir / "git",
                         f'if [ "$1" = "push" ]; then echo "$*" >> "${{0%/*}}/../push-calls.log"; fi\n'
                         f'exec "{REAL_GIT}" "$@"\n')
        write_executable(bindir / "gh", f'echo "$*" >> "${{0%/*}}/../gh-calls.log"\necho https://github.com/o/r/pull/77\n')
        subprocess.run([str(BIN / "flowy-state"), str(feature), "init", "--title", "Demo"], check=True,
                       env=env, cwd=repo, capture_output=True)
        subprocess.run([str(BIN / "flowy-state"), str(feature), "task", "3", "stage=todo"],
                       check=True, env=env, cwd=repo, capture_output=True)
        (root / "push-calls.log").unlink(missing_ok=True)
        (root / "gh-calls.log").unlink(missing_ok=True)

    @staticmethod
    def _env(root):
        env = {k: v for k, v in os.environ.items() if k not in ("AGTERM_SESSION_ID", "FLOWY_TASK_DIR")}
        env["HOME"] = str(root)
        bindir = root / "fakebin"
        env["PATH"] = f"{bindir}{os.pathsep}{env['PATH']}"
        env.pop("FLOWY_WS", None)
        return env, bindir

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        tmpl = pathlib.Path(tempfile.mkdtemp(prefix="flowy-taskstep-")).resolve()
        cls.addClassCleanup(shutil.rmtree, tmpl, ignore_errors=True)
        cls._template = tmpl / "root"
        cls._template.mkdir()
        cls._build(cls._template)

    def setUp(self):
        self.fresh()

    def fresh(self):
        base = pathlib.Path(tempfile.mkdtemp(prefix="flowy-taskstep-")).resolve()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        root = base / "root"
        clone_fixture(self._template, root)
        self.root = root
        self.origin = root / "origin.git"
        self.repo = root / "repo"
        self.feature = root / "features" / "demo"
        self.task = self.feature / "tasks" / "3"
        self.env, self.bindir = self._env(root)
        self.push_log = root / "push-calls.log"
        self.gh_log = root / "gh-calls.log"

    def state(self, *args):
        """Setup call of flowy-state, in this process (tests.state_inproc); the commands under test stay processes."""
        r = run_state(self.feature, *args, env=self.env)
        if r.returncode:
            raise subprocess.CalledProcessError(r.returncode, r.args, r.stdout, r.stderr)

    def task_state(self):
        return read_state(self.feature, home=self.root)["tasks"]["3"]

    def step(self, *args):
        r = subprocess.run([str(BIN / "flowy-task-step"), *args], cwd=self.repo, env=self.env,
                           capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout, r.stderr

    def fake_gh(self, script):
        write_executable(self.bindir / "gh", 'echo "$*" >> "${0%/*}/../gh-calls.log"\n' + script)

    def clear_logs(self):
        self.push_log.unlink(missing_ok=True)
        self.gh_log.unlink(missing_ok=True)

    def calls(self, log):
        return log.read_text().splitlines() if log.exists() else []

    def write_plan(self, **values):
        (self.task / "0_plan.md").write_text(plan_text(**values))

    def write_config(self, text):
        (self.root / "flowy.yaml").write_text("engine: model\n" + text)

    def set_state_branch(self, value):
        path = self.feature / "state.json"
        st = read_state(self.feature, home=self.root)
        st["tasks"]["3"]["branch"] = value
        write_state(self.feature, st, home=self.root)

    def refs(self, repo):
        out = git(repo, "show-ref").stdout
        return {name: sha for sha, name in (line.split() for line in out.splitlines())}

    def head_sha(self):
        return git(self.repo, "rev-parse", "HEAD").stdout.strip()


class TaskStepTest(GitFixtureMixin, unittest.TestCase):
    def local_snapshot(self):
        return (git(self.repo, "symbolic-ref", "--quiet", "HEAD", check=False).stdout, self.head_sha(),
                self.refs(self.repo), git(self.repo, "status", "--porcelain", "--untracked-files=no").stdout)

    def commit(self, name):
        (self.repo / name).write_text(name + "\n")
        git(self.repo, "add", name)
        git(self.repo, "commit", "-q", "-m", name)

    def publish(self, branch):
        """Create <branch> with its own commit, push it and return to main."""
        git(self.repo, "switch", "-q", "-c", branch)
        self.commit(branch.replace("/", "-") + ".txt")
        git(self.repo, "push", "-q", "origin", branch)
        git(self.repo, "switch", "-q", "main")

    def run_branch(self, *args):
        return self.step("branch", "--task-dir", str(self.task), "--repo", str(self.repo), *args)

    def run_ship(self, *args):
        return self.step("ship", "--task-dir", str(self.task), "--repo", str(self.repo), "--no-cost", *args)

    def assert_blocked(self, prefix, result, cause):
        code, out, err = result
        self.assertEqual(code, 1, out + err)
        self.assertTrue(out.startswith(f"{prefix}-BLOCKED"), out + err)
        for late in ("git switch failed", "git push failed", "wrong branch"):
            self.assertNotIn(late, out)
        t = self.task_state()
        self.assertEqual(t["stage"], "blocked")
        self.assertRegex(t["note"], cause)
        self.assertRegex(t["note"], REMEDY)

    def assert_setup_blocked(self, args, cause):
        # a ref only origin has: it shows up locally if setup fetched before blocking
        git(self.origin, "update-ref", "refs/heads/remote-only", "refs/heads/main")
        before, remote = self.local_snapshot(), self.refs(self.origin)
        self.clear_logs()
        self.assert_blocked("BRANCH", self.run_branch(*args), cause)
        self.assertEqual(self.local_snapshot(), before)
        self.assertEqual(self.refs(self.origin), remote)
        self.assertEqual((self.calls(self.push_log), self.calls(self.gh_log)), ([], []))

    def assert_ship_blocked(self, args, cause):
        before, remote = self.local_snapshot(), self.refs(self.origin)
        self.clear_logs()
        self.assert_blocked("SHIP", self.run_ship(*args), cause)
        self.assertEqual(self.local_snapshot(), before)
        self.assertEqual(self.refs(self.origin), remote)
        self.assertEqual((self.calls(self.push_log), self.calls(self.gh_log)), ([], []))

    def previous_branch_history(self):
        """Give @{-1} something to expand to."""
        git(self.repo, "switch", "-q", "-c", "previous")
        git(self.repo, "switch", "-q", "main")

    def current_branch(self):
        return git(self.repo, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()

    def test_state_setup_call_leaves_the_process_unchanged(self):
        """`state()` runs flowy-state in this process: nothing of it may outlive the call."""
        before = (dict(os.environ), os.getcwd(), list(sys.argv), list(sys.path))
        self.state("task", "3", "note=setup")
        self.assertEqual(self.task_state()["note"], "setup")
        self.assertEqual((dict(os.environ), os.getcwd(), list(sys.argv), list(sys.path)), before)
        with self.assertRaises(subprocess.CalledProcessError):
            self.state("task", "99", "stage=nonsense")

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

    def test_branch_continue_keeps_dirty_tree(self):
        cases = [("own branch, second attempt", BRANCH, 2, True), ("own branch, first attempt", BRANCH, 1, False),
                 ("other branch, second attempt", "main", 2, False)]
        for name, on, attempts, ok in cases:
            with self.subTest(name):
                self.fresh()
                git(self.repo, "switch", "-q", "-c", BRANCH)
                git(self.repo, "switch", "-q", on)
                for _ in range(attempts):
                    self.state("attempt", "3")
                (self.repo / "a.txt").write_text("changed\n")
                code, out, err = self.run_branch()
                self.assertEqual(self.current_branch(), on)
                self.assertEqual((self.repo / "a.txt").read_text(), "changed\n")
                if ok:
                    self.assertEqual(code, 0, out + err)
                    self.assertTrue(out.startswith("BRANCH-OK"), out)
                    self.assertEqual(self.task_state()["stage"], "implementation")
                else:
                    self.assertEqual(code, 1, out + err)
                    self.assertIn("BRANCH-BLOCKED", out)
                    self.assertIn("dirty working tree", self.task_state()["note"])

    def test_start_gate_refusal_keeps_a_closed_pr_out(self):
        for n in ("1", "2"):
            self.state("task", n, "stage=todo")
        for note, pr in (("PR #7 closed unmerged", None), ("waits for review", 7)):
            with self.subTest(note):
                self.state("task", "3", "depends=1,2", "pr=7", f"note={note}")
                code, out, err = self.step("start-gate", "--task-dir", str(self.task))
                self.assertEqual(code, 1, out + err)
                self.assertIn("START-GATE-REFUSED", out)
                self.assertEqual(str(self.task_state().get("pr") or ""), str(pr or ""))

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

    def test_branch_rejects_unsafe_metadata_without_checkout(self):
        bad_names = ("bad..name", "HEAD", "refs/heads/x", "-x", "@{-1}")
        cases = [("missing branch", {"branch": None}, None, [], r"(?i)branch"),
                 ("missing base", {"base": None}, None, [], r"(?i)base"),
                 ("blank CLI branch", {}, None, ["--branch", ""], r"(?i)branch"),
                 ("non-string state branch", {"branch": None}, 5, [], r"(?i)branch"),
                 ("CLI conflicts with plan", {}, None, ["--branch", OTHER], r"(?i)branch"),
                 ("state conflicts with plan", {}, OTHER, [], r"(?i)branch")]
        for name in bad_names:
            cases.append((f"plan branch {name}", {"branch": name}, None, [], r"(?i)branch"))
            cases.append((f"CLI branch {name}", {"branch": None}, None, [f"--branch={name}"], r"(?i)branch"))
        for label, plan, state_branch, args, cause in cases:
            with self.subTest(label):
                self.fresh()
                self.previous_branch_history()
                self.write_plan(**plan)
                if state_branch is not None:
                    self.set_state_branch(state_branch)
                self.assert_setup_blocked(args, cause)
        with self.subTest("unwritable state"):
            self.fresh()
            self.write_plan(branch="bad..name")
            (self.feature / "state.json").unlink()
            code, out, err = self.run_branch()
            self.assertEqual(code, 1, out + err)
            self.assertIn("BRANCH-BLOCKED", out)
            self.assertIn("could not record blocked", err)
            self.assertEqual(self.current_branch(), "main")
        for label, plan_branch, state_branch, args in (("plan only", BRANCH, None, []),
                                                       ("state only", None, BRANCH, []),
                                                       ("CLI only", None, None, ["--branch", BRANCH])):
            with self.subTest(label):
                self.fresh()
                self.write_plan(branch=plan_branch)
                if state_branch:
                    self.set_state_branch(state_branch)
                code, out, err = self.run_branch(*args)
                self.assertEqual(code, 0, out + err)
                self.assertEqual(self.current_branch(), BRANCH)

    def test_ship_rejects_unsafe_metadata_before_push(self):
        cases = [("no branch", {"branch": None}, None),
                 ("no branch and no title", {"branch": None, "title": None}, None),
                 ("non-string state branch", {"branch": None}, 5),
                 ("state conflicts with plan", {}, OTHER)]
        for name in ("bad..name", "HEAD", "refs/heads/x", "-x", "@{-1}"):
            cases.append((f"plan branch {name}", {"branch": name}, None))
            cases.append((f"state branch {name}", {"branch": None}, name))
        for label, plan, state_branch in cases:
            with self.subTest(label):
                self.fresh()
                self.previous_branch_history()
                self._on_task_branch_with_commit()
                self.write_plan(**plan)
                if state_branch is not None:
                    self.set_state_branch(state_branch)
                args = [] if "no title" in label else ["--title", "t"]
                self.assert_ship_blocked(args, r"(?i)branch")
        for label, plan_branch, state_branch in (("plan only", BRANCH, None), ("state only", None, BRANCH)):
            with self.subTest(label):
                self.fresh()
                self._on_task_branch_with_commit()
                self.write_plan(branch=plan_branch)
                if state_branch:
                    self.set_state_branch(state_branch)
                code, out, err = self.run_ship("--title", "t")
                self.assertEqual(code, 0, out + err)
                self.assertEqual(self.refs(self.origin)[f"refs/heads/{BRANCH}"], self.head_sha())

    def test_workspace_protection_survives_base_override(self):
        config = "git:\n  base: trunk\n  integration: develop\n"
        cases = [("main to main", None, "main", "main", []),
                 ("dependency is task and base", None, DEPENDENCY, DEPENDENCY, []),
                 ("dependency is task and --base", None, DEPENDENCY, "main", ["--base", DEPENDENCY]),
                 ("configured base", config, "trunk", "main", ["--base", OTHER]),
                 ("configured integration", config, "develop", "main", ["--base", OTHER])]
        for label, workspace, branch, base, args in cases:
            for command in ("branch", "ship"):
                with self.subTest(label, command=command):
                    if workspace and not HAS_YQ:
                        self.skipTest("yq is required")
                    self.fresh()
                    for name in (OTHER, DEPENDENCY, "trunk", "develop"):
                        self.publish(name)
                    if workspace:
                        self.write_config(workspace)
                        self.env["FLOWY_WS"] = "some-other-workspace"
                    self.write_plan(branch=branch, base=base)
                    cause = rf"(?i)(?=.*protect)(?=.*{re.escape(branch)})"
                    if command == "branch":
                        git(self.repo, "switch", "-q", "-c", "start")
                        self.assert_setup_blocked(args, cause)
                    else:
                        git(self.repo, "switch", "-q", branch)
                        self.commit("unpushed.txt")
                        self.assert_ship_blocked(["--title", "t", *args], cause)

    def test_workspace_config_errors_block(self):
        def unreadable():
            self.write_config("git:\n  base: main\n")
            (self.root / "flowy.yaml").chmod(0)

        cases = [("malformed YAML", lambda: self.write_config("git: [unclosed\n")),
                 ("config is a directory", lambda: (self.root / "flowy.yaml").mkdir()),
                 ("no git section", lambda: self.write_config("name: demo\n")),
                 ("no git.base", lambda: self.write_config("git:\n  integration: develop\n")),
                 ("invalid git.base", lambda: self.write_config("git:\n  base: bad..name\n")),
                 ("invalid git.integration",
                  lambda: self.write_config("git:\n  base: main\n  integration: refs/heads/x\n"))]
        if os.geteuid() != 0:
            cases.append(("unreadable file", unreadable))
        cause = r"(?i)flowy\.yaml|config|workspace|git\.(base|integration)"
        for label, arrange in cases:
            for command in ("branch", "ship"):
                with self.subTest(label, command=command):
                    if not HAS_YQ:
                        self.skipTest("yq is required")
                    self.fresh()
                    if command == "ship":
                        self._on_task_branch_with_commit()
                    arrange()
                    if command == "branch":
                        self.assert_setup_blocked([], cause)
                    else:
                        self.assert_ship_blocked(["--title", "t"], cause)
        for command in ("branch", "ship"):
            with self.subTest("absent config, main task with --base override", command=command):
                self.fresh()
                self.publish(OTHER)
                self.write_plan(branch="main")
                if command == "branch":
                    git(self.repo, "switch", "-q", "-c", "start")
                    self.assert_setup_blocked(["--base", OTHER], r"(?i)protect")
                else:
                    self.commit("unpushed.txt")
                    self.assert_ship_blocked(["--title", "t", "--base", OTHER], r"(?i)protect")
        with self.subTest("valid config without integration"):
            if not HAS_YQ:
                self.skipTest("yq is required")
            self.fresh()
            self.write_config("git:\n  base: trunk\n")
            code, out, err = self.run_branch()
            self.assertEqual(code, 0, out + err)
            self.commit("work.txt")
            code, out, err = self.run_ship("--title", "t")
            self.assertEqual(code, 0, out + err)
            self.assertIn("SHIP-OK pr=77", out)

    def assert_protected(self, command, branch, args=()):
        self.write_plan(branch=branch)
        if command == "branch":
            git(self.repo, "switch", "-q", "-c", "start")
            self.assert_setup_blocked(list(args), r"(?i)protect")
        else:
            self.commit("unpushed.txt")
            self.assert_ship_blocked(["--title", "t", *args], r"(?i)protect")

    def test_protection_ignores_case(self):
        cases = [("main without config", None, "Main", []),
                 ("base override", None, "Feature/Demo/Other", ["--base", OTHER]),
                 ("configured base", "git:\n  base: trunk\n", "TRUNK", []),
                 ("configured integration", "git:\n  base: main\n  integration: Develop\n", "develop", [])]
        for label, workspace, branch, args in cases:
            for command in ("branch", "ship"):
                with self.subTest(label, command=command):
                    if workspace and not HAS_YQ:
                        self.skipTest("yq is required")
                    self.fresh()
                    if workspace:
                        self.write_config(workspace)
                    self.assert_protected(command, branch, args)

    @unittest.skipUnless(HAS_YQ, "yq is required")
    def test_numeric_workspace_branches_are_read_as_text(self):
        cases = [("integer base", "git:\n  base: 2026\n", "2026"),
                 ("float integration", "git:\n  base: main\n  integration: 2.0\n", "2.0"),
                 ("hex base keeps its text", "git:\n  base: 0x1A  # release\n", "0x1A"),
                 ("zero base", "git:\n  base: 0\n", "0")]
        for label, workspace, name in cases:
            for command in ("branch", "ship"):
                with self.subTest(label, command=command):
                    self.fresh()
                    self.write_config(workspace)
                    self.assert_protected(command, name)
            with self.subTest(label, command="other branch"):
                self.fresh()
                self.write_config(workspace)
                code, out, err = self.run_branch()
                self.assertEqual(code, 0, out + err)

    @unittest.skipUnless(HAS_YQ, "yq is required")
    def test_non_scalar_workspace_branches_block(self):
        cases = ["git:\n  base: {a: b}\n", "git:\n  base: [main]\n", "git:\n  base: true\n",
                 "git:\n  base: false\n", "git:\n  base: main\n  integration: false\n",
                 "git:\n  base: main\n  integration: []\n"]
        for workspace in cases:
            with self.subTest(workspace):
                self.fresh()
                self.write_config(workspace)
                self.assert_setup_blocked([], r"git\.(base|integration)")

    @unittest.skipUnless(HAS_YQ, "yq is required")
    def test_duplicate_workspace_git_keys_block(self):
        cases = [("integration", "git:\n  base: main\n  integration: develop\n  integration: release\n"),
                 ("base", "git:\n  base: develop\n  base: main\n")]
        for key, workspace in cases:
            for command in ("branch", "ship"):
                with self.subTest(key, command=command):
                    self.fresh()
                    self.write_config(workspace)
                    if command == "branch":
                        self.assert_setup_blocked([], rf"duplicate.*{key}")
                    else:
                        self._on_task_branch_with_commit()
                        self.assert_ship_blocked(["--title", "t"], rf"duplicate.*{key}")

    def test_unusable_repo_dir_is_named(self):
        for label in ("missing", "a-file"):
            for command in ("branch", "ship"):
                with self.subTest(label, command=command):
                    self.fresh()
                    repo = self.root / label
                    if label == "a-file":
                        repo.write_text("x\n")
                    args = ["--title", "t", "--no-cost"] if command == "ship" else []
                    code, out, err = self.step(command, "--task-dir", str(self.task), "--repo", str(repo), *args)
                    self.assertEqual(code, 1, out + err)
                    self.assertTrue(out.startswith(f"{command.upper()}-BLOCKED"), out + err)
                    note = self.task_state()["note"]
                    self.assertIn(str(repo).replace(str(self.root), "~"), note)
                    self.assertIn("--repo", note)
                    self.assertNotIn("invalid branch name", note)

    def test_ship_rechecks_checkout_on_resume(self):
        cases = [("detached HEAD", lambda: git(self.repo, "switch", "-q", "--detach"), re.escape(BRANCH)),
                 ("another branch", lambda: git(self.repo, "switch", "-q", "main"), re.escape(BRANCH)),
                 ("conflicting metadata", lambda: self.set_state_branch(OTHER), r"(?i)branch")]
        for label, change, cause in cases:
            with self.subTest(label):
                self.fresh()
                code, out, err = self.run_branch()
                self.assertEqual(code, 0, out + err)
                self.commit("work.txt")
                change()
                before, remote = self.local_snapshot(), self.refs(self.origin)
                self.clear_logs()
                code, out, err = self.run_ship("--title", "t")
                self.assertEqual(code, 1, out + err)
                self.assertTrue(out.startswith("SHIP-BLOCKED"), out + err)
                t = self.task_state()
                self.assertEqual(t["stage"], "blocked")
                self.assertRegex(t["note"], cause)
                self.assertEqual(self.local_snapshot(), before)
                self.assertEqual(self.refs(self.origin), remote)
                self.assertEqual((self.calls(self.push_log), self.calls(self.gh_log)), ([], []))

    def _tag_with_follow_tags(self):
        git(self.repo, "config", "push.followTags", "true")
        git(self.repo, "tag", "-a", "-m", "local only", "local-tag")

    def test_ship_stacked_branch_targets_dependency(self):
        self.publish(DEPENDENCY)
        self.write_plan(base=DEPENDENCY)
        code, out, err = self.run_branch()
        self.assertEqual(code, 0, out + err)
        self.commit("work.txt")
        before = self.refs(self.origin)
        self.fake_gh("echo https://github.com/o/r/pull/78\n")
        self.clear_logs()
        code, out, err = self.run_ship()
        self.assertEqual(code, 0, out + err)
        self.assertIn("SHIP-OK pr=78", out)
        self.assertEqual(self.refs(self.origin), {**before, f"refs/heads/{BRANCH}": self.head_sha()})
        self.assertEqual(self.calls(self.gh_log),
                         [f"pr create --draft --assignee @me --base {DEPENDENCY} "
                          "--title Demo step --body "])
        upstream = git(self.repo, "rev-parse", "--abbrev-ref", f"{BRANCH}@{{upstream}}").stdout.strip()
        self.assertEqual(upstream, f"origin/{BRANCH}")
        t = self.task_state()
        self.assertEqual((t["stage"], t["pr"], t["base"]), ("pr-review", 78, DEPENDENCY))

    def test_ship_revalidates_after_pr_failure(self):
        self._on_task_branch_with_commit()
        self._tag_with_follow_tags()
        before = self.refs(self.origin)
        self.fake_gh("echo 'boom: no auth' >&2\nexit 1\n")
        code, out, err = self.run_ship()
        self.assertEqual(code, 1, out + err)
        self.assertIn("SHIP-BLOCKED gh pr create failed", out)
        self.assertIn("boom: no auth", self.task_state()["note"])
        pushed = {**before, f"refs/heads/{BRANCH}": self.head_sha()}
        self.assertEqual(self.refs(self.origin), pushed)

        git(self.repo, "switch", "-q", "main")
        self.clear_logs()
        code, out, err = self.run_ship()
        self.assertEqual(code, 1, out + err)
        self.assertIn("SHIP-BLOCKED wrong branch", out)
        self.assertEqual((self.calls(self.push_log), self.calls(self.gh_log)), ([], []))
        self.assertEqual(self.refs(self.origin), pushed)

        git(self.repo, "switch", "-q", BRANCH)
        local = self.refs(self.repo)
        self.fake_gh("echo 'a pull request for this branch already exists:' >&2\n"
                     "echo https://github.com/o/r/pull/79 >&2\nexit 1\n")
        code, out, err = self.run_ship()
        self.assertEqual(code, 0, out + err)
        self.assertIn("SHIP-OK pr=79", out)
        t = self.task_state()
        self.assertEqual((t["stage"], t["pr"]), ("pr-review", 79))
        self.assertEqual(self.refs(self.origin), pushed)
        self.assertEqual(self.refs(self.repo), local)

    def test_ship_pushes_creates_pr_and_sets_pr_review(self):
        self._on_task_branch_with_commit()
        self._tag_with_follow_tags()
        before = self.refs(self.origin)
        log = self.root / "gh.log"
        self.fake_gh(f'echo "$@" > "{log}"\necho https://github.com/o/r/pull/77\n')
        body = self.root / "body.md"
        body.write_text("body\n")
        code, out, err = self.step("ship", "--task-dir", str(self.task), "--repo", str(self.repo),
                                   "--title", "My title", "--body-file", str(body), "--no-cost")
        self.assertEqual(code, 0, err)
        self.assertIn("SHIP-OK pr=77", out)
        self.assertEqual(self.refs(self.origin), {**before, f"refs/heads/{BRANCH}": self.head_sha()})
        self.assertEqual(self.calls(self.push_log),
                         [f"push --no-follow-tags -u origin refs/heads/{BRANCH}:refs/heads/{BRANCH}"])
        self.assertEqual(log.read_text().strip(),
                         f"pr create --draft --assignee @me --base main "
                         f"--title My title --body-file {body}")
        upstream = git(self.repo, "rev-parse", "--abbrev-ref", f"{BRANCH}@{{upstream}}").stdout.strip()
        self.assertEqual(upstream, f"origin/{BRANCH}")
        t = self.task_state()
        self.assertEqual((t["stage"], t["pr"]), ("pr-review", 77))

    CONTRACT_SUMMARY = {
        "level": "heavy", "round": "r1", "outcome": "degraded", "reason": "",
        "missing": [{"name": "adversarial", "provider": "codex", "model": "gpt-6.2-sol",
                     "lenses": ["adversarial"], "reason": "usage-limit",
                     "detail": "codex failed: ERROR: ...", "resets": "8:20 PM"}],
        "fallback": {"outcome": "ok", "model": "claude/sonnet:high", "lenses": ["adversarial"],
                     "round_dir": "x"}}

    def _write_summary(self, **over):
        run = self.task / ".run"
        run.mkdir(exist_ok=True)
        (run / "revmux-r1.json").write_text(json.dumps({**self.CONTRACT_SUMMARY, **over}))

    def test_ship_heavy_degraded_blocks_until_accepted(self):
        self._on_task_branch_with_commit()
        (self.task / "0_plan.md").write_text(PLAN.replace("review: standard", "review: heavy"))
        self._write_summary()
        copy = self.root / "body-copy.md"
        self.fake_gh('while [ $# -gt 0 ]; do\n'
                     f'  if [ "$1" = "--body-file" ]; then cp "$2" "{copy}"; fi\n'
                     '  shift\ndone\necho https://github.com/o/r/pull/77\n')
        code, out, err = self.step("ship", "--task-dir", str(self.task), "--repo", str(self.repo),
                                   "--title", "My title", "--no-cost")
        self.assertNotEqual(code, 0, out + err)
        self.assertIn("SHIP-BLOCKED", out)
        self.assertEqual((self.calls(self.push_log), self.calls(self.gh_log)), ([], []))
        code, out, err = self.step("accept-review", "--task-dir", str(self.task),
                                   "--text", "accept the single-provider review")
        self.assertEqual(code, 0, out + err)
        self.assertIn("ACCEPT-OK digest=", out)
        accepted = json.loads((self.task / ".run" / "review-accepted.json").read_text())
        self.assertRegex(accepted["digest"], r"^[0-9a-f]{64}$")
        self.assertEqual(accepted["text"], "accept the single-provider review")
        code, out, err = self.step("ship", "--task-dir", str(self.task), "--repo", str(self.repo),
                                   "--title", "My title", "--no-cost")
        self.assertEqual(code, 0, out + err)
        self.assertIn("SHIP-OK pr=77", out)
        create = [c for c in self.calls(self.gh_log) if c.startswith("pr create")]
        self.assertEqual(len(create), 1)
        self.assertIn("--draft", create[0])
        self.assertIn("--body-file", create[0])
        body = copy.read_text()
        self.assertEqual(body.count("<!-- flowy:review-gap -->"), 1)
        self.assertIn("adversarial (codex, gpt-6.2-sol) missing; filled by claude/sonnet:high.", body)

    def test_ship_aborts_when_newer_attempt_blocks_while_waiting_for_input(self):
        self._on_task_branch_with_commit()
        self._write_summary(level="standard")
        self.fake_gh("echo https://github.com/o/r/pull/77\n")
        proc = subprocess.Popen([str(BIN / "flowy-task-step"), "ship", "--task-dir", str(self.task),
                                 "--repo", str(self.repo), "--title", "My title", "--body-file", "-", "--no-cost"],
                                cwd=self.repo, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        try:
            time.sleep(2)  # ship is past its gate and waits for stdin
            run = self.task / ".run"
            newer = run / "revmux-r1-retry.json"
            newer.write_text(json.dumps({**self.CONTRACT_SUMMARY, "outcome": "paused"}))
            os.utime(newer, (4102444800, 4102444800))
            out, err = proc.communicate("body\n", timeout=60)
        finally:
            proc.kill()
        self.assertNotEqual(proc.returncode, 0, out + err)
        self.assertIn("SHIP-BLOCKED", out)
        self.assertEqual((self.calls(self.push_log), self.calls(self.gh_log)), ([], []))

    def test_ship_existing_pr_gets_review_section_once(self):
        self._on_task_branch_with_commit()
        self._write_summary(level="standard")
        live = self.root / "live-body.md"
        live.write_text("Existing text\n\n## Visual check\n\nshot\n")
        self.fake_gh('case "$2" in\n'
                     "  create) echo 'a pull request for branch \"x\" already exists:' >&2\n"
                     "          echo https://github.com/o/r/pull/55 >&2; exit 1;;\n"
                     f'  view) python3 -c \'import json,sys; print(json.dumps({{"body": open(sys.argv[1]).read()}}))\' "{live}";;\n'
                     '  edit) while [ $# -gt 0 ]; do\n'
                     f'          if [ "$1" = "--body-file" ]; then cp "$2" "{live}"; fi; shift; done;;\n'
                     "esac\n")
        for _ in range(2):
            code, out, err = self.step("ship", "--task-dir", str(self.task), "--repo", str(self.repo),
                                       "--title", "My title", "--no-cost")
            self.assertEqual(code, 0, out + err)
            self.assertIn("SHIP-OK pr=55", out)
            body = live.read_text()
            self.assertEqual(body.count("<!-- flowy:review-gap -->"), 1, body)
            self.assertIn("adversarial (codex, gpt-6.2-sol) missing; filled by claude/sonnet:high.", body)
            self.assertTrue(body.startswith("Existing text\n"))
            self.assertIn("## Visual check\n\nshot\n", body)
        self.assertTrue(any(c.startswith("pr edit") for c in self.calls(self.gh_log)))

    def test_ship_marks_ai_approved_plan(self):
        self._on_task_branch_with_commit()
        path = self.feature / "state.json"
        st = read_state(self.feature, home=self.root)
        st.pop("github_repo", None)
        st["plan_approval"] = {"need": "approve-plan", "answer": "approved by claude-opus-5-5",
                               "ts": "2026-01-01T00:00:00Z", "approver": "claude-opus-5-5"}
        write_state(self.feature, st, home=self.root)
        copy = self.root / "body-copy.md"
        self.fake_gh('while [ $# -gt 0 ]; do\n'
                     f'  if [ "$1" = "--body-file" ]; then cp "$2" "{copy}"; fi\n'
                     '  shift\ndone\necho https://github.com/o/r/pull/77\n')
        body = self.root / "body.md"
        body.write_text("body")
        code, out, err = self.step("ship", "--task-dir", str(self.task), "--repo", str(self.repo),
                                   "--title", "My title", "--body-file", str(body), "--no-cost")
        self.assertEqual(code, 0, err)
        self.assertIn("SHIP-OK pr=77", out)
        self.assertEqual(copy.read_text(), "body\n\nPlan approved by claude-opus-5-5, not by a human")
        self.assertEqual(body.read_text(), "body")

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

    def reship_without_url(self, found):
        """`pr create` says the PR exists but prints no URL; `pr list` answers `found`."""
        self._on_task_branch_with_commit()
        self.fake_gh('if [ "$2" = create ]; then\n'
                     "  echo 'GraphQL: A pull request already exists for o:x. (createPullRequest)' >&2; exit 1\n"
                     f"fi\necho '{found}'\n")
        return self.step("ship", "--task-dir", str(self.task), "--repo", str(self.repo), "--no-cost")

    def test_reship_existing_pr_without_url(self):
        code, out, err = self.reship_without_url('[{"number": 55, "url": "https://github.com/o/r/pull/55"}]')
        self.assertEqual(code, 0, out + err)
        self.assertIn("SHIP-OK pr=55", out)
        t = self.task_state()
        self.assertEqual((t["stage"], t["pr"]), ("pr-review", 55))
        words = self.calls(self.gh_log)[-1].split()
        self.assertEqual(words[:2], ["pr", "list"])
        for flag, value in (("--head", BRANCH), ("--base", "main"), ("--state", "open")):
            self.assertEqual(words[words.index(flag) + 1], value)

    def test_reship_existing_pr_not_found_blocks(self):
        code, out, err = self.reship_without_url("[]")
        self.assertEqual(code, 1, out + err)
        self.assertIn("SHIP-BLOCKED no PR URL", out)
        self.assertNotEqual(self.task_state()["stage"], "pr-review")

    def test_reship_pr_list_failure_blocks_with_its_reason(self):
        self._on_task_branch_with_commit()
        self.fake_gh('if [ "$2" = create ]; then\n'
                     "  echo 'GraphQL: A pull request already exists for o:x. (createPullRequest)' >&2; exit 1\n"
                     "fi\necho 'HTTP 401: Bad credentials' >&2; exit 1\n")
        code, out, err = self.step("ship", "--task-dir", str(self.task), "--repo", str(self.repo), "--no-cost")
        self.assertEqual(code, 1, out + err)
        self.assertIn("SHIP-BLOCKED gh pr list failed: HTTP 401: Bad credentials", out)

    def test_open_pr_url_splits_the_owner_and_skips_a_fork(self):
        import importlib.machinery, importlib.util, unittest.mock
        loader = importlib.machinery.SourceFileLoader("flowy_task_step_mod", str(BIN / "flowy-task-step"))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(mod)
        found = [{"url": f"https://github.com/o/r/pull/{n}", "headRepositoryOwner": {"login": login}}
                 for n, login in ((1, "fork"), (2, "Acme"))]
        answer = subprocess.CompletedProcess([], 0, json.dumps(found), "")
        with unittest.mock.patch.object(mod, "gh_task", return_value=answer) as gh:
            url = mod.open_pr_url({}, self.repo, f"acme:{BRANCH}", "main")
        self.assertEqual(url, "https://github.com/o/r/pull/2")
        cmd = gh.call_args.args[1]
        self.assertEqual(cmd[cmd.index("--head") + 1], BRANCH)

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

    def test_fixture_copy_is_independent(self):
        template_origin = self._template / "origin.git"
        template_refs = self.refs(template_origin)
        self.publish("feature/demo/extra")
        (self.feature / "state.json").write_text('{"edited": true}')  # raw-state-ok
        old_root = self.root
        self.fresh()
        self.assertNotEqual(self.root, old_root)
        self.assertEqual(self.refs(template_origin), template_refs)
        self.assertNotIn("edited", (self.feature / "state.json").read_text())  # raw-state-ok
        self.assertEqual(read_state(self.feature, home=self.root)["repo"], str(self.repo))
        self.assertEqual(git(self.repo, "remote", "get-url", "origin").stdout.strip(), str(self.origin))
        subprocess.run(["gh", "probe"], env=self.env, check=True, capture_output=True)
        git_wrapper = subprocess.run([str(self.bindir / "git"), "push", "--dry-run", "origin", "main"], cwd=self.repo,
                                     env=self.env, capture_output=True, text=True)
        self.assertEqual(git_wrapper.returncode, 0, git_wrapper.stderr)
        self.assertEqual(self.gh_log.read_text(), "probe\n")
        self.assertEqual(self.push_log.read_text(), "push --dry-run origin main\n")
        for log in ("gh-calls.log", "push-calls.log"):
            self.assertFalse((self._template / log).exists(), log)

    def test_fixture_cleanup(self):
        roots = []
        for _ in range(2):
            self.fresh()
            roots.append(self.root.parent)
        self.doCleanups()
        for r in roots:
            self.assertFalse(r.exists(), r)
        self.assertTrue(self._template.exists())


    def _close_task(self):
        path = self.feature / "state.json"
        st = read_state(self.feature, home=self.root)
        st["tasks"]["3"]["stage"] = "closed"
        write_state(self.feature, st, home=self.root)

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
        before = (self.feature / "state.json").read_text()  # raw-state-ok
        code, _, _ = self.step("state", "--task-dir", str(self.task), "bogus-stage")
        self.assertNotEqual(code, 0)
        self.assertEqual((self.feature / "state.json").read_text(), before)  # raw-state-ok

    # --- workspace GitHub credential

    def register_workspace(self, token_cmd=True):
        """Copy the engine, register workspace `owner` (repo = self.repo) and a stale `stale` one, move the feature into
        `owner`, and replace the fake git/gh with logging ones. Returns the copied flowy-task-step."""
        home = self.root / "flowyhome"
        if not home.exists():
            copy_tree(BIN, home / "bin")
            for name in ("owner", "stale"):
                (home / "workspaces" / name / "features").mkdir(parents=True)
            stale_repo = self.root / "stale-repo"
            stale_repo.mkdir()
            git(stale_repo, "init", "-q", "-b", "main")
            write_executable(self.root / "owner-token.sh",
                             f'n=$(cat "{self.root}/count" 2>/dev/null || echo 0); n=$((n+1)); echo $n > "{self.root}/count"\n'
                             f'if [ "$(cat "{self.root}/fail-at" 2>/dev/null)" = "$n" ]; then\n'
                             "  echo SENSITIVE-OUT; echo SENSITIVE-ERR >&2; exit 1\nfi\n"
                             'echo "tok-owner-$n"\n')
            write_executable(self.root / "stale-token.sh", "echo tok-stale-1\n")
            (home / "workspaces" / "stale" / "flowy.yaml").write_text(
                f"repo: {stale_repo}\nengine: model\ngithub:\n  token_cmd: {self.root}/stale-token.sh\n")
            shutil.move(str(self.feature), str(home / "workspaces" / "owner" / "features" / "demo"))
            self.feature = home / "workspaces" / "owner" / "features" / "demo"
            self.task = self.feature / "tasks" / "3"
            write_state(self.feature, read_state(self.feature, home=self.root), home=self.root)  # the folder moved
            write_executable(self.bindir / "git",
                             f'if [ "$1" = "push" ]; then echo "$*|$KEEP|$GH_TOKEN" >> "{self.push_log}"; fi\n'
                             f'exec "{REAL_GIT}" "$@"\n')
            write_executable(self.bindir / "gh",
                             f'echo "$GH_TOKEN|$(pwd -P)|$*" >> "{self.gh_log}"\n'
                             'case "$SHIP_GH" in\n'
                             '  exists) echo "a pull request for branch \\"x\\" already exists:" >&2; '
                             'echo https://github.com/o/r/pull/79 >&2; exit 1;;\n'
                             '  leak) echo "out $GH_TOKEN"; echo "boom $GH_TOKEN" >&2; exit 1;;\n'
                             '  fail) echo "boom: no auth" >&2; exit 1;;\n'
                             "esac\necho https://github.com/o/r/pull/77\n")
        github = f"github:\n  token_cmd: {self.root}/owner-token.sh\n" if token_cmd else ""
        (home / "workspaces" / "owner" / "flowy.yaml").write_text(f"repo: {self.repo}\nengine: model\ngit:\n  base: main\n{github}")
        self.env.update(KEEP="kept", GH_HOST="github.com", FLOWY_WS="stale", GH_TOKEN="")
        return home / "bin" / "flowy-task-step"

    def ship_from_elsewhere(self, script, **extra):
        outside = self.root / "outside"
        outside.mkdir(exist_ok=True)
        r = subprocess.run([str(script), "ship", "--task-dir", str(self.task), "--repo", str(self.repo), "--no-cost"],
                           cwd=outside, env={**self.env, **extra}, capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout, r.stderr

    def gh_entries(self):
        return [line.split("|", 2) for line in self.calls(self.gh_log)]

    @unittest.skipUnless(HAS_YQ, "yq is required")
    def test_ship_uses_workspace_token_and_preserves_pr_recovery(self):
        self._on_task_branch_with_commit()
        # unconfigured workspace: native argv, no head override, no credential
        script = self.register_workspace(token_cmd=False)
        code, out, err = self.ship_from_elsewhere(script, SHIP_GH="fail")
        self.assertEqual(code, 1, out + err)
        (token, cwd, argv), = self.gh_entries()
        self.assertEqual((token, cwd), ("", str(self.repo)))
        self.assertEqual(argv.rstrip(), "pr create --draft --assignee @me --base main --title Demo step --body")
        self.state("task", "3", "stage=implementation", "note=")
        self.clear_logs()

        # configured: the owner's credential, in the selected checkout, with an explicit published head
        script = self.register_workspace(token_cmd=True)
        code, out, err = self.ship_from_elsewhere(script, SHIP_GH="exists")
        self.assertEqual(code, 0, out + err)
        self.assertIn("SHIP-OK pr=79", out)
        t = self.task_state()
        self.assertEqual((t["stage"], t["pr"]), ("pr-review", 79))
        (token, cwd, argv), = self.gh_entries()
        self.assertEqual(token, "tok-owner-1")
        self.assertNotIn("stale", token)
        self.assertEqual(cwd, str(self.repo))
        words = argv.split()
        self.assertEqual(words[:2], ["pr", "create"])
        self.assertIn("--draft", words)
        self.assertEqual(words[words.index("--assignee") + 1], "@me")
        self.assertEqual(words[words.index("--base") + 1], "main")
        head = words[words.index("--head") + 1]
        self.assertEqual(head, BRANCH)  # the fixture's origin is a local path: no owner to qualify with
        self.assertNotIn("tok-owner", argv)
        # git push keeps the caller's environment and never sees the workspace credential
        (push,) = self.calls(self.push_log)
        self.assertTrue(push.endswith("|kept|"), push)
        self.assertNotIn("tok-", push)

    def test_published_head_qualifies_github_origins_with_the_push_owner(self):
        import importlib.machinery, importlib.util, unittest.mock
        loader = importlib.machinery.SourceFileLoader("flowy_task_step_mod", str(BIN / "flowy-task-step"))
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(mod)
        fake_ssh = self.root / "sshbin"
        fake_ssh.mkdir()
        write_executable(fake_ssh / "ssh", "echo hostname github.com\n")
        env = {**os.environ, "PATH": f"{fake_ssh}{os.pathsep}{os.environ['PATH']}"}
        cases = [("https://github.com/acme/repo.git", "acme"),
                 ("git@github.com:acme/repo.git", "acme"),
                 ("ssh://git@github.com:22/acme/repo.git", "acme"),
                 ("ssh://git@ssh.github.com:443/acme/repo.git", "acme"),
                 ("git@github-work:acme/repo.git", "acme"),  # ssh alias resolving to github.com
                 ("https://gitlab.example.com/acme/repo.git", None),
                 (str(self.origin), None)]
        for url, owner in cases:
            with self.subTest(url=url), unittest.mock.patch.dict(os.environ, env):
                git(self.repo, "remote", "set-url", "origin", "https://github.com/fetch-owner/repo.git")
                git(self.repo, "remote", "set-url", "--push", "origin", url)
                want = f"{owner}:{BRANCH}" if owner else BRANCH
                self.assertEqual(mod.published_head(self.repo, BRANCH), want)

    @unittest.skipUnless(HAS_YQ, "yq is required")
    def test_ship_blocked_note_is_safe_when_token_lookup_fails(self):
        self._on_task_branch_with_commit()
        script = self.register_workspace(token_cmd=True)
        (self.root / "fail-at").write_text("1")
        code, out, err = self.ship_from_elsewhere(script)
        self.assertEqual(code, 1, out + err)
        self.assertIn("SHIP-BLOCKED", out)
        t = self.task_state()
        self.assertEqual(t["stage"], "blocked")
        self.assertRegex(t["note"], r"owner")
        self.assertRegex(t["note"], r"token_cmd")
        for text in (t["note"], out, err, (self.feature / "state.md").read_text()):
            self.assertNotIn("SENSITIVE", text)
        self.assertEqual(self.gh_entries(), [])
        # gh echoing the credential on failure: the note, output and state stay clean
        (self.root / "fail-at").unlink()
        self.state("task", "3", "stage=implementation", "note=")
        code, out, err = self.ship_from_elsewhere(script, SHIP_GH="leak")
        self.assertEqual(code, 1, out + err)
        t = self.task_state()
        self.assertEqual(t["stage"], "blocked")
        for text in (t["note"], out, err, (self.feature / "state.json").read_text(),  # raw-state-ok
                     (self.feature / "state.md").read_text()):
            self.assertNotRegex(text, r"tok-owner")


if __name__ == "__main__":
    unittest.main()
