"""`flowy tick <feature> --pr-round <n>` checks and prepares a PR round, then starts it (ADR 0019, 0041).

`update_worktree` runs on real repositories; one test runs the whole program. Refusals, ordering and the
writes of the round are unit cases (test_flowy_pr_round_unit). Fake agents and `gh` are those of
tests/tick_case.py."""
import hashlib
import json
import pathlib
import shutil
import subprocess
import tempfile
import unittest

from tests import tick_case
from tests.test_flowy_task_worktree import BRANCH, git
from tests.test_flowy_tick_requests import load_tick

ITEMS = [{"id": "thread-1", "kind": "thread"}, {"id": "review-2", "kind": "review"}]


def comments(path, items=ITEMS, **over):
    """pr/comments.json of a task folder."""
    (path / "pr").mkdir(parents=True, exist_ok=True)
    data = {"complete": True, "reason": None, "pr": 7, "items": items, "withheld": []}
    data.update(over)
    (path / "pr" / "comments.json").write_text(json.dumps(data))
    return path / "pr" / "comments.json"


class PrRoundTest(tick_case.TickCase):
    def configure(self, runner="tick", cap=None):
        """One check command: a flow that ends is all these tests need, and every action costs a second."""
        super().configure(runner, cap, checks=("unit",))

    def add_task(self, n, *args, **kw):
        """The plan asks for a fast review (one reviewer): a flow with fewer actions."""
        super().add_task(n, *args, **kw)
        plan = self.feature / "tasks" / str(n) / "0_plan.md"
        plan.write_text(plan.read_text().replace("review: standard", "review: fast"))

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
        tick = load_tick()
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
            with self.assertRaises(tick.TickError):
                tick.update_worktree(str(worktree), BRANCH)
            self.assertEqual(git(worktree, "rev-parse", "HEAD").stdout, before)
        with self.subTest("the worktree has a change"):
            origin, worktree, other = self.clones()
            self.push_commit(other, "b.txt")
            (worktree / "a.txt").write_text("changed\n")
            before = git(worktree, "rev-parse", "HEAD").stdout
            with self.assertRaises(tick.TickError) as caught:
                tick.update_worktree(str(worktree), BRANCH)
            self.assertIn("a.txt", str(caught.exception))
            self.assertEqual(git(worktree, "rev-parse", "HEAD").stdout, before)
            self.assertEqual((worktree / "a.txt").read_text(), "changed\n")
        with self.subTest("an untracked file, inside a new folder"):
            origin, worktree, other = self.clones()
            (worktree / "newdir").mkdir()
            (worktree / "newdir" / "new.txt").write_text("x\n")
            with self.assertRaises(tick.TickError) as caught:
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
            with self.assertRaises(tick.TickError):
                tick.update_worktree(str(worktree), BRANCH)
            self.assertEqual((worktree / "secret.txt").read_text(), "mine\n")
            self.assertEqual(git(worktree, "rev-parse", "HEAD").stdout, before)

    # --- the whole program (the refusals are unit cases of test_flowy_pr_round_unit)

    def done_task(self, n):
        """Task n with a flow that ran to its end on the fake agent, and a PR."""
        self.add_task(n)
        self.tick()
        self.ended(n)
        self.assertEqual(self.tstate(n).get("pr"), 100 + n)

    def worktree_of(self, n):
        """A real worktree of task n on its branch, at the commit of origin; recorded in the state."""
        path = self.t / f"wt-{n}"
        branch = f"{BRANCH}-{n}"
        git(self.repo, "worktree", "add", "-q", "-b", branch, str(path), "origin/main")
        git(path, "push", "-q", "-u", "origin", branch)
        self.state("task", str(n), f"worktree={path}", f"branch={branch}")
        return path

    def seed_round_files(self, n, text="PLAN"):
        task = self.feature / "tasks" / str(n)
        comments(task, pr=100 + n)
        replies = task / "pr" / "replies.json"
        replies.write_text(json.dumps([{"id": "thread-1", "kind": "thread", "reply_to": 5, "body": "done",
                                        "approved": True}]))
        return task / "0_plan.md", replies

    def test_round_starts_and_ends(self):
        self.behave(**{"2:branch": ["wait"]})
        self.done_task(1)
        worktree = self.worktree_of(1)
        self.add_task(2)
        self.tick()  # takes the one slot (cap 1) and waits
        self.until(lambda: self.step(2) == "branch", "task 2 to wait")
        self.add_task(4)  # ready, but the cap is taken
        self.tick()
        self.assertTrue(self.untouched(4), self.tstate(4))
        plan, replies = self.seed_round_files(1)
        plan.write_text(plan.read_text().rstrip("\n") + "\n| `src/extra.py` | new | a row added after done |\n")
        digest = hashlib.sha256(plan.read_bytes()).hexdigest()
        self.assertNotEqual(self.tstate(1).get("plan_hash"), digest)
        origin = git(self.repo, "remote", "get-url", "origin").stdout.strip()
        other = self.t / "other-clone"  # a push of the developer while the task was done
        subprocess.run(["git", "clone", "-q", origin, str(other)], check=True, capture_output=True)
        for k, v in (("user.name", "T"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            git(other, "config", k, v)
        git(other, "checkout", "-q", f"{BRANCH}-1")
        self.push_commit(other, "pushed.txt", f"{BRANCH}-1")
        head = git(other, "rev-parse", "HEAD").stdout
        self.assertNotEqual(git(worktree, "rev-parse", "HEAD").stdout, head)
        attempt = self.tstate(1)["attempt"]
        self.tick("--pr-round", "1", "--only", "C2", "--escalate")
        self.until(lambda: (self.tstate(1).get("flow") or {}).get("pr_round") and self.step(1) == "done",
                   "the round to end")
        self.assertEqual(self.tstate(1)["flow"]["pr_round"], {"round": 1, "only": ["C2"]})
        self.assertEqual(self.tstate(1)["stage"], "pr-review")
        self.assertEqual(self.tstate(1)["plan_hash"], digest)
        self.assertEqual(self.tstate(1)["attempt"], attempt + 1)
        self.assertIn("pr-fix", self.agents(1))
        rows = json.loads(replies.read_text())
        self.assertEqual([r["approved"] for r in rows], [False])
        self.assertEqual(rows[0]["body"], "done")
        self.assertEqual(git(worktree, "rev-parse", "HEAD").stdout, head)  # fast-forwarded to the push
        self.assertTrue((worktree / "pushed.txt").is_file())
        self.assertTrue((self.feature / "tasks" / "1" / "pr" / "round-1.md").is_file())
        self.assertTrue(self.untouched(4), self.tstate(4))  # the round did not free a slot for it
        self.assertEqual(self.step(2), "branch")
        self.release(2)
