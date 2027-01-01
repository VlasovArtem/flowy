"""`flowy-task-step commit`: only the paths in the plan's Files table are committed (ADR 0019)."""
import json
import os
import subprocess
import unittest

from tests import test_flowy_task_step as ts
from tests.helpers import BIN, copy_tree, write
from tests.state_helper import read_state, write_state

FORBIDDEN = {"clean", "stash", "reset", "checkout", "restore"}
ARGS = ("--type", "test", "--scope", "x", "--ticket", "3", "--summary", "s")


class TaskCommitTest(ts.GitFixtureMixin, unittest.TestCase):
    """Boundary: the commit CLI against a real Git index, working tree and hooks."""

    # --- helpers

    def git(self, *args, check=True):
        return ts.git(self.repo, *args, check=check)

    def write(self, rel, text=None):
        return write(self.repo, rel, f"{rel}\n" if text is None else text)

    def read(self, rel):
        return (self.repo / rel).read_text()

    def plan(self, rows, branch=ts.BRANCH):
        """ts.PLAN plus a Files table; rows maps a path (or a raw cell) to its kind."""
        table = "".join(f"| {f'`{p}`' if ' ' in p else p} | {kind} | x |\n" for p, kind in rows.items())
        (self.task / "0_plan.md").write_text(
            ts.plan_text(branch=branch) + "\n## Files\n| File | New / changed | What |\n|---|---|---|\n" + table)

    def start(self, rows, base=None, cli=False):
        """Commit the `base` files on main, write the plan and get onto the task branch.

        `cli` runs the real branch step; else the same result is made with git and a state write, without the
        CLI launch (test_flowy_task_step covers that step)."""
        if base:
            for rel, text in base.items():
                self.write(rel, text)
            self.git("add", "-f", "--", *base)
            self.git("commit", "-q", "-m", "base")
            self.git("push", "-q", "origin", "main")
        self.plan(rows)
        if cli:
            code, out, err = self.step("branch", "--task-dir", str(self.task), "--repo", str(self.repo))
            self.assertEqual(code, 0, out + err)
            return
        self.git("switch", "-q", "-c", ts.BRANCH, "--track", "origin/main")
        self.git("remote", "set-head", "origin", "main")
        path = self.feature / "state.json"
        state = read_state(self.feature, home=self.root)
        state["tasks"]["3"].update(stage="implementation", branch=ts.BRANCH, base="main", note="")
        write_state(self.feature, state, home=self.root)

    def run_commit(self, repo=None):
        return self.step("commit", "--task-dir", str(self.task), "--repo", str(repo or self.repo), *ARGS)

    def head(self):
        return self.git("rev-parse", "HEAD").stdout.strip()

    def cached(self):
        return self.git("diff", "--cached").stdout

    def status(self):
        return self.git("status", "--porcelain", "--untracked-files=all").stdout

    def snapshot(self):
        files = {str(p.relative_to(self.repo)): p.read_bytes() for p in sorted(self.repo.rglob("*"))
                 if p.is_file() and ".git" not in p.relative_to(self.repo).parts}
        return (self.git("symbolic-ref", "--quiet", "HEAD", check=False).stdout, self.head(),
                self.git("ls-files", "--stage").stdout, self.cached(), self.status(), files)

    def committed(self):
        """{(status, path)} of HEAD."""
        out = self.git("show", "--name-status", "--no-renames", "--format=", "-z", "HEAD").stdout
        parts = [p.lstrip("\n") for p in out.split("\0") if p.strip()]
        return set(zip(parts[::2], parts[1::2]))

    def logged_paths(self):
        out = self.git("log", "--name-only", "--format=", "-z", "main..HEAD").stdout
        return {p.lstrip("\n") for p in out.split("\0") if p.strip()}

    def untracked(self):
        out = self.git("ls-files", "--others", "--exclude-standard", "-z").stdout
        return {p for p in out.split("\0") if p}

    def assert_ok(self, result, old, files=None, left=()):
        code, out, err = result
        self.assertEqual(code, 0, out + err)
        lines = out.splitlines()
        self.assertTrue(lines, err)
        self.assertRegex(lines[0], r"^COMMIT-OK sha=[0-9a-f]{4,40} files=\d+$")
        self.assertNotEqual(self.head(), old)
        self.assertEqual(self.git("rev-parse", "HEAD~1").stdout.strip(), old)
        sha, count = (part.split("=")[1] for part in lines[0].split()[1:])
        self.assertTrue(self.head().startswith(sha), out)
        if files is not None:
            self.assertEqual(int(count), files, out)
        self.assertEqual(sorted(lines[1:]), sorted(f"left {p}" for p in left), out)

    def assert_blocked(self, result, *paths):
        code, out, err = result
        self.assertEqual(code, 1, out + err)
        self.assertTrue(out.startswith("COMMIT-BLOCKED "), out + err)
        for path in paths:
            self.assertIn(path, out.splitlines(), out)

    def assert_blocked_untouched(self, *paths, repo=None):
        before = self.snapshot()
        result = self.run_commit(repo)
        self.assert_blocked(result, *paths)
        self.assertEqual(self.snapshot(), before)
        return result[1]

    def hook(self, script, name="pre-commit"):
        hooks = self.repo / ".git" / "hooks"
        hooks.mkdir(exist_ok=True)
        ts.write_executable(hooks / name, script)

    def log_git_calls(self):
        log = self.root / "git-calls.log"
        ts.write_executable(self.bindir / "git", f'echo "$*" >> "{log}"\nexec "{ts.REAL_GIT}" "$@"\n')
        return log

    def assert_no_forbidden_git(self, log):
        calls = log.read_text().splitlines()
        self.assertTrue(calls, "git wrapper saw no call")
        for call in calls:
            args = iter(call.split())
            for arg in args:
                if arg in ("-C", "-c"):
                    next(args, None)
                elif not arg.startswith("-"):
                    self.assertNotIn(arg, FORBIDDEN, call)
                    break

    def side_branch(self, name, rel, text):
        """A branch off HEAD with one commit, then back to the task branch."""
        self.git("switch", "-q", "-c", name)
        self.write(rel, text)
        self.git("add", "--", rel)
        self.git("commit", "-q", "-m", name, "--", rel)
        self.git("switch", "-q", ts.BRANCH)

    # --- AC-1, AC-17

    def test_untracked_before_and_after_branch_stays_out(self):
        self.write("unrelated.txt", "mine\n")
        self.start({"new.py": "new", "other.py": "new"}, cli=True)  # the real branch step
        self.write("later.txt", "later\n")
        for name, left in (("new.py", ("later.txt", "unrelated.txt")), ("other.py", ("later.txt", "unrelated.txt"))):
            self.write(name)
            old = self.head()
            self.assert_ok(self.run_commit(), old, files=1, left=left)
        self.assertEqual(self.logged_paths(), {"new.py", "other.py"})
        self.assertEqual(self.untracked(), {"unrelated.txt", "later.txt"})
        self.assertEqual((self.read("unrelated.txt"), self.read("later.txt")), ("mine\n", "later\n"))

    def test_untracked_outside_scope_is_listed(self):
        self.start({"new.py": "new"})
        self.write("new.py")
        self.write("dir/scratch file.txt")
        old = self.head()
        self.assert_ok(self.run_commit(), old, files=1, left=("dir/scratch file.txt",))
        self.assertEqual(self.committed(), {("A", "new.py")})
        self.assertEqual(self.untracked(), {"dir/scratch file.txt"})

    # --- AC-2, AC-3, AC-16

    def test_staged_outside_scope_blocks_and_keeps_index(self):
        self.start({"new.py": "new"})
        self.write("new.py")
        self.write("out.txt")
        self.write("out side.txt")
        self.git("add", "--", "out.txt", "out side.txt")
        old, cached = self.head(), self.cached()
        self.assert_blocked_untouched("out.txt", "out side.txt")
        self.assertEqual((self.head(), self.cached()), (old, cached))

    def test_tracked_change_outside_scope_blocks(self):
        for name, change in (("edit", lambda: self.write("a.txt", "two\n")),
                             ("delete", lambda: (self.repo / "a.txt").unlink())):
            with self.subTest(name):
                self.fresh()
                self.start({"new.py": "new"})
                self.write("new.py")
                change()
                self.assert_blocked_untouched("a.txt")
                self.assertEqual(self.cached(), "")

    def test_blocked_run_leaves_head_index_worktree(self):
        def bad_row():
            self.plan({"new.py": "new", "src/*.py": "new"})

        def staged_outside():
            self.write("out.txt")
            self.git("add", "out.txt")

        def removal_of_changed_row():
            (self.repo / "kept.py").unlink()

        def directory_row():
            self.write("pkg/mod.py")
            self.plan({"new.py": "new", "pkg": "new"})

        def ignored_row():
            self.write("x.log")
            self.plan({"new.py": "new", "x.log": "new"})

        def content_moved_outside():
            (self.repo / "gone.py").rename(self.repo / "moved.py")

        def merge():
            self.side_branch("side", "merged.py", "merged\n")
            self.plan({"new.py": "new", "merged.py": "new"})
            self.git("merge", "-q", "--no-commit", "--no-ff", "side")

        cases = [bad_row, staged_outside, lambda: self.write("a.txt", "two\n"), removal_of_changed_row,
                 directory_row, ignored_row, content_moved_outside, merge]
        for n, case in enumerate(cases):
            with self.subTest(getattr(case, "__name__", n)):
                self.fresh()
                self.start({"new.py": "new", "kept.py": "changed", "gone.py": "deleted"},
                           base={"kept.py": "kept\n", "gone.py": "gone\n", ".gitignore": "*.log\n"})
                self.write("new.py")
                if case is merge:  # git refuses to merge over staged changes
                    case()
                # a partly staged scope file: a blocked run must keep both versions
                self.write("kept.py", "staged\n")
                self.git("add", "kept.py")
                self.write("kept.py", "unstaged\n")
                if case is not merge:
                    case()
                log = self.log_git_calls()
                self.assert_blocked_untouched()
                self.assert_no_forbidden_git(log)

    def test_blocks_leave_state_json_unchanged(self):
        def wrong_branch():
            self.start({"new.py": "new"})
            self.git("switch", "-q", "-c", "elsewhere")
            self.write("new.py")

        def protected_in_plan():
            self.plan({"new.py": "new"}, branch="main")
            self.write("new.py")

        def scope_block():
            self.start({"new.py": "new"})
            self.write("a.txt", "two\n")

        def workspace_config():
            self.start({"new.py": "new"})
            self.write("new.py")
            (self.root / "flowy.yaml").write_text('git:\n  base: ""\n')

        def repo_not_found():
            self.start({"new.py": "new"})
            return self.root / "nowhere"

        for case in (wrong_branch, protected_in_plan, scope_block, workspace_config, repo_not_found):
            with self.subTest(case.__name__):
                self.fresh()
                repo = case()
                state, old = (self.feature / "state.json").read_bytes(), self.head()  # raw-state-ok
                self.assert_blocked(self.run_commit(repo))
                self.assertEqual((self.feature / "state.json").read_bytes(), state)  # raw-state-ok
                self.assertEqual(self.head(), old)

    def test_hook_failure_restores_index(self):
        for linked in (False, True):
            with self.subTest(linked_worktree=linked):
                self.fresh()
                self.start({"new.py": "new", "a.txt": "changed"})
                if linked:
                    self.git("switch", "-q", "main")
                    worktree = self.root / "worktree"
                    self.git("worktree", "add", "-q", str(worktree), ts.BRANCH)
                self.hook('echo "hook says no" >&2\nexit 1\n')
                if linked:
                    self.repo = worktree
                self.write("new.py")
                self.write("a.txt", "staged\n")
                self.git("add", "a.txt")
                self.write("a.txt", "unstaged\n")
                log = self.log_git_calls()
                out = self.assert_blocked_untouched()
                self.assertIn("hook says no", out)
                self.assert_no_forbidden_git(log)

    def test_hook_added_path_is_rolled_back(self):
        self.start({"new.py": "new"})
        self.write("new.py")
        self.write("outside.txt", "mine\n")
        self.hook("git add outside.txt\n")
        old = self.head()
        log = self.log_git_calls()
        self.assert_blocked_untouched("outside.txt")
        self.assertEqual(self.head(), old)
        self.assertEqual(self.read("outside.txt"), "mine\n")
        self.assert_no_forbidden_git(log)

    # --- AC-4

    def test_commit_hooks_do_not_get_literal_pathspecs(self):
        self.start({"new.py": "new"})
        self.write("new.py")
        self.hook('[ -z "$GIT_LITERAL_PATHSPECS" ] || exit 1\n'
                  '[ -n "$(git diff --cached --name-only -- \'*.py\')" ] || { echo "glob matched nothing"; exit 1; }\n')
        old = self.head()
        self.assert_ok(self.run_commit(), old, files=1)

    def test_hook_removal_of_changed_row_is_rolled_back(self):
        self.start({"edit.py": "changed", "new.py": "new"}, base={"edit.py": "old\n"})
        self.write("edit.py", "new\n")
        self.write("new.py")
        self.hook("git rm --cached -q edit.py\n")
        self.assert_blocked_untouched("edit.py")

    def test_missing_table_blocks(self):
        def no_section():
            (self.task / "0_plan.md").write_text(ts.PLAN)

        def header_only():
            self.plan({})

        def bad_row():
            self.plan({"new.py": "new", "src/*.py": "new"})

        def directory_row():
            self.write("pkg/mod.py")
            self.plan({"new.py": "new", "pkg": "new"})

        def ignored_file():
            self.write("x.log")
            self.plan({"new.py": "new", "x.log": "new"})

        for case, named in ((no_section, None), (header_only, None), (bad_row, "src/*.py"),
                            (directory_row, "pkg"), (ignored_file, "x.log")):
            with self.subTest(case.__name__):
                self.fresh()
                self.start({"new.py": "new"}, base={".gitignore": "*.log\n"})
                self.write("new.py")
                case()
                old = self.head()
                out = self.assert_blocked_untouched()
                if named:
                    self.assertIn(named, out)
                self.assertEqual((self.head(), self.cached()), (old, ""))

    # --- AC-5

    def test_commit_has_exactly_scope_changes(self):
        rows = {"tests/test_new.py": "new", "stub.py": "new", "edit.py": "changed", "gone.py": "deleted",
                "old_name.py": "deleted", "new_name.py": "new", "gen/out.pb": "new", "dir/a b.txt": "new",
                "same.py": "changed"}
        self.start(rows, base={name: f"{name}\n" for name in ("edit.py", "gone.py", "old_name.py", "same.py")})
        for name in ("tests/test_new.py", "stub.py", "gen/out.pb", "dir/a b.txt"):
            self.write(name)
        self.write("edit.py", "edited\n")
        (self.repo / "gone.py").unlink()
        (self.repo / "old_name.py").rename(self.repo / "new_name.py")
        old = self.head()
        self.assert_ok(self.run_commit(), old, files=8)
        self.assertEqual(self.committed(), {
            ("A", "tests/test_new.py"), ("A", "stub.py"), ("M", "edit.py"), ("D", "gone.py"),
            ("D", "old_name.py"), ("A", "new_name.py"), ("A", "gen/out.pb"), ("A", "dir/a b.txt")})
        self.assertEqual(self.status(), "")

    def test_already_staged_mv_and_rm(self):
        with self.subTest("git mv and git rm"):
            self.start({"old.py": "deleted", "renamed.py": "new", "dead.py": "deleted"},
                       base={"old.py": "old\n", "dead.py": "dead\n"})
            self.git("mv", "old.py", "renamed.py")
            self.git("rm", "-q", "dead.py")
            self.write("unrelated.txt")
            old = self.head()
            self.assert_ok(self.run_commit(), old, files=3, left=("unrelated.txt",))
            self.assertEqual(self.committed(), {("D", "old.py"), ("A", "renamed.py"), ("D", "dead.py")})
            self.assertEqual(self.untracked(), {"unrelated.txt"})
        for name in ("kept.py", "kept.log"):  # the second one is ignored once it is untracked
            with self.subTest("git rm --cached", name=name):
                self.fresh()
                self.start({name: "deleted"}, base={name: "kept\n", ".gitignore": "*.log\n"})
                self.git("rm", "-q", "--cached", name)
                old = self.head()
                self.assert_ok(self.run_commit(), old, files=1)
                self.assertEqual(self.committed(), {("D", name)})
                self.assertEqual(self.read(name), "kept\n")

    def test_new_directory_from_subdirectory_repo(self):
        self.start({"newdir/x.py": "new"}, base={"sub/keep": "keep\n"})
        self.write("newdir/x.py")
        old = self.head()
        self.assert_ok(self.run_commit(self.repo / "sub"), old, files=1)
        self.assertEqual(self.committed(), {("A", "newdir/x.py")})

    def test_bracket_path(self):
        self.start({"app/[id]/page.tsx": "new"})
        self.write("app/[id]/page.tsx")
        self.write("app/i/page.tsx")
        old = self.head()
        self.assert_ok(self.run_commit(), old, files=1, left=("app/i/page.tsx",))
        self.assertEqual(self.committed(), {("A", "app/[id]/page.tsx")})
        self.assertEqual(self.untracked(), {"app/i/page.tsx"})

    # --- AC-6

    def test_rename_with_one_side_outside_blocks(self):
        with self.subTest("git mv to an unlisted name"):
            self.start({"old.py": "deleted"}, base={"old.py": "old\n"})
            self.git("mv", "old.py", "moved.py")
            self.assert_blocked_untouched("moved.py")
        with self.subTest("plain mv"):
            self.fresh()
            self.start({"old.py": "deleted"}, base={"old.py": "old\n"})
            (self.repo / "old.py").rename(self.repo / "moved.py")
            self.write("scratch.txt", "content git has never seen\n")
            objects = self.git("count-objects", "-v").stdout
            self.assert_blocked_untouched("old.py", "moved.py")
            self.assertEqual(self.git("count-objects", "-v").stdout, objects)
        with self.subTest("empty files are not a rename"):
            self.fresh()
            self.start({"empty.py": "deleted"}, base={"empty.py": ""})
            (self.repo / "empty.py").unlink()
            self.write("other-empty", "")
            old = self.head()
            self.assert_ok(self.run_commit(), old, files=1, left=("other-empty",))
            self.assertEqual(self.committed(), {("D", "empty.py")})

    def test_removal_needs_deleted_row(self):
        for name, remove in (("unstaged", lambda: (self.repo / "gone.py").unlink()),
                             ("staged", lambda: self.git("rm", "-q", "gone.py"))):
            with self.subTest(name):
                self.fresh()
                self.start({"gone.py": "changed"}, base={"gone.py": "gone\n"})
                remove()
                self.assert_blocked_untouched("gone.py")
                self.plan({"gone.py": "deleted"})
                old = self.head()
                self.assert_ok(self.run_commit(), old, files=1)
                self.assertEqual(self.committed(), {("D", "gone.py")})

    def test_merge_in_progress_blocks(self):
        def merge():
            self.side_branch("side", "clash.py", "side\n")
            self.git("merge", "-q", "--no-commit", "--no-ff", "side")
            return "MERGE_HEAD"

        def conflict(command, *options):
            self.side_branch("side", "clash.py", "side\n")
            self.write("clash.py", "task\n")
            self.git("add", "clash.py")
            self.git("commit", "-q", "-m", "task")
            self.assertNotEqual(self.git(command, *options, "side", check=False).returncode, 0)

        def cherry_pick():
            conflict("cherry-pick")
            return "CHERRY_PICK_HEAD"

        def squash_conflict():  # unmerged entries without an operation head
            conflict("merge", "--squash")

        def rebase():
            conflict("rebase")

        def revert():
            self.write("clash.py", "one\n")
            self.git("add", "clash.py")
            self.git("commit", "-q", "-m", "one")
            self.git("revert", "--no-commit", "HEAD")
            return "REVERT_HEAD"

        for case in (merge, cherry_pick, revert, squash_conflict, rebase):
            with self.subTest(case.__name__):
                self.fresh()
                self.start({"clash.py": "changed", "new.py": "new"})
                self.write("new.py")
                marker = case()
                self.assert_blocked_untouched()
                if marker:
                    self.assertTrue((self.repo / ".git" / marker).exists())

    # --- AC-7, AC-8

    def test_unlisted_generated_file_waits_for_row(self):
        self.start({"a.py": "new"})
        self.write("a.py")
        self.write("gen.pb")
        old = self.head()
        self.assert_ok(self.run_commit(), old, files=1, left=("gen.pb",))
        self.assertEqual(self.committed(), {("A", "a.py")})
        self.plan({"a.py": "new", "gen.pb": "new"})
        old = self.head()
        self.assert_ok(self.run_commit(), old, files=1)
        self.assertEqual(self.committed(), {("A", "gen.pb")})

    def test_subject_from_workspace_template(self):
        self.start({"new.py": "new"})
        self.write("new.py")
        engine = self.root / "engine"
        copy_tree(BIN, engine / "bin")
        write(engine, "workspaces/t/flowy.yaml",
              f'repo: {self.repo}\ngit:\n  commit: "{{ticket}} {{type}}: {{summary}}"\n')
        r = subprocess.run([str(engine / "bin" / "flowy-task-step"), "commit", "--task-dir", str(self.task),
                            "--repo", str(self.repo), *ARGS],
                           cwd=self.root, env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.git("log", "-1", "--format=%s").stdout, "3 test: s\n")

    # --- AC-13, AC-14, AC-15

    def test_nothing_to_commit(self):
        self.start({"new.py": "new", "a.txt": "changed"})
        self.write("outside.txt")
        before = self.snapshot()
        code, out, err = self.run_commit()
        self.assertEqual(code, 0, out + err)
        self.assertEqual(out.splitlines(), ["COMMIT-NONE", "left outside.txt"])
        self.assertEqual(self.snapshot(), before)

    def test_closed_task_commit_has_no_side_effects(self):
        self.start({"new.py": "new"})
        self.write("new.py")
        ts.TaskStepTest._close_task(self)
        state, before = (self.feature / "state.json").read_bytes(), self.snapshot()  # raw-state-ok
        code, out, err = self.run_commit()
        self.assertEqual((code, out), (1, ""), err)
        self.assertIn("task 3 is closed", err)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual((self.feature / "state.json").read_bytes(), state)  # raw-state-ok

    def test_commit_runs_without_terminal(self):
        self.start({"new.py": "new"})
        self.write("new.py")
        self.hook("cat > /dev/null\n")
        # git gives its hooks /dev/null itself, so read the stdin that `git commit` got
        ts.write_executable(self.bindir / "git",
                            f'case " $* " in *" commit "*) cat > /dev/null ;; esac\nexec "{ts.REAL_GIT}" "$@"\n')
        self.assertNotIn("AGTERM_SESSION_ID", self.env)
        old = self.head()
        read_end, write_end = os.pipe()  # never written or closed: a hook that inherits it waits forever
        self.addCleanup(os.close, write_end)
        self.addCleanup(os.close, read_end)
        r = subprocess.run([str(BIN / "flowy-task-step"), "commit", "--task-dir", str(self.task),
                            "--repo", str(self.repo), *ARGS], cwd=self.repo, env=self.env,
                           stdin=read_end, start_new_session=True, capture_output=True, text=True, timeout=30)
        self.assert_ok((r.returncode, r.stdout, r.stderr), old, files=1)


if __name__ == "__main__":
    unittest.main()
