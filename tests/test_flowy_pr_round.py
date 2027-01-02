"""`bin/flowy_pr_round.py` brings a worktree to the PR branch head (ADR 0019, 0041).

`update_worktree` runs on real repositories. Refusals, ordering and the writes of the round are unit cases
(test_flowy_pr_round_unit)."""
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.helpers import BIN
from tests.test_flowy_task_worktree import BRANCH, git

sys.path.insert(0, str(BIN))
import flowy_pr_round  # noqa: E402


class PrRoundTest(unittest.TestCase):
    def new_dir(self):
        folder = pathlib.Path(tempfile.mkdtemp(prefix="flowy-round-")).resolve()
        self.addCleanup(lambda: shutil.rmtree(folder, ignore_errors=True))
        return folder

    # --- AC-13: the worktree

    def clones(self):
        """(origin, worktree, other clone): a local origin with the branch, and two clones of it."""
        base = self.new_dir()
        origin = base / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)

        def clone(name):
            path = base / name
            subprocess.run(["git", "clone", "-q", str(origin), str(path)], check=True, capture_output=True)
            for k, v in (("user.name", "T"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
                git(path, "config", k, v)
            return path

        seed = clone("seed")
        (seed / "a.txt").write_text("one\n")
        git(seed, "add", "-A")
        git(seed, "commit", "-q", "-m", "init")
        git(seed, "push", "-q", "origin", "HEAD:main")
        git(seed, "checkout", "-q", "-b", BRANCH)
        git(seed, "push", "-q", "-u", "origin", BRANCH)
        worktree, other = clone("worktree"), clone("other")
        for path in (worktree, other):
            git(path, "checkout", "-q", BRANCH)
        return origin, worktree, other

    def push_commit(self, clone, name, branch=BRANCH):
        (clone / name).write_text(name + "\n")
        git(clone, "add", "-A")
        git(clone, "commit", "-q", "-m", name)
        git(clone, "push", "-q", "origin", branch)

    def test_worktree_behind_and_diverged(self):
        tick = flowy_pr_round
        with self.subTest("origin has one commit more"):
            origin, worktree, other = self.clones()
            self.push_commit(other, "b.txt")
            tick.update_worktree(str(worktree), BRANCH)
            self.assertEqual(git(worktree, "rev-parse", "HEAD").stdout, git(other, "rev-parse", "HEAD").stdout)
            self.assertTrue((worktree / "b.txt").is_file())
            tick.update_worktree(str(worktree), BRANCH)  # nothing to do: no error
        with self.subTest("both differ"):
            origin, worktree, other = self.clones()
            self.push_commit(other, "b.txt")
            (worktree / "c.txt").write_text("c\n")
            git(worktree, "add", "-A")
            git(worktree, "commit", "-q", "-m", "local")
            before = git(worktree, "rev-parse", "HEAD").stdout
            with self.assertRaises(tick.RoundError):
                tick.update_worktree(str(worktree), BRANCH)
            self.assertEqual(git(worktree, "rev-parse", "HEAD").stdout, before)
        with self.subTest("the worktree has a change"):
            origin, worktree, other = self.clones()
            self.push_commit(other, "b.txt")
            (worktree / "a.txt").write_text("changed\n")
            before = git(worktree, "rev-parse", "HEAD").stdout
            with self.assertRaises(tick.RoundError) as caught:
                tick.update_worktree(str(worktree), BRANCH)
            self.assertIn("a.txt", str(caught.exception))
            self.assertEqual(git(worktree, "rev-parse", "HEAD").stdout, before)
            self.assertEqual((worktree / "a.txt").read_text(), "changed\n")
        with self.subTest("an untracked file, inside a new folder"):
            origin, worktree, other = self.clones()
            (worktree / "newdir").mkdir()
            (worktree / "newdir" / "new.txt").write_text("x\n")
            with self.assertRaises(tick.RoundError) as caught:
                tick.update_worktree(str(worktree), BRANCH)
            self.assertIn("newdir/new.txt", str(caught.exception))
        with self.subTest("the base is fetched too"):
            origin, worktree, other = self.clones()
            git(other, "checkout", "-q", "main")
            self.push_commit(other, "m.txt", "main")
            tick.update_worktree(str(worktree), BRANCH)
            self.assertEqual(git(worktree, "rev-parse", "origin/main").stdout, git(other, "rev-parse", "HEAD").stdout)
        with self.subTest("an ignored file that origin adds is never overwritten"):
            origin, worktree, other = self.clones()
            (other / ".gitignore").write_text("secret.txt\n")
            self.push_commit(other, "keep.txt")
            git(worktree, "pull", "-q", "--ff-only", "origin", BRANCH)
            (worktree / "secret.txt").write_text("mine\n")  # ignored here
            (other / "secret.txt").write_text("theirs\n")
            git(other, "add", "-f", "secret.txt")
            git(other, "commit", "-q", "-m", "track the secret")
            git(other, "push", "-q", "origin", BRANCH)
            before = git(worktree, "rev-parse", "HEAD").stdout
            with self.assertRaises(tick.RoundError):
                tick.update_worktree(str(worktree), BRANCH)
            self.assertEqual((worktree / "secret.txt").read_text(), "mine\n")
            self.assertEqual(git(worktree, "rev-parse", "HEAD").stdout, before)
