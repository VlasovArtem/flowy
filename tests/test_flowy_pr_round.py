"""`flowy tick <feature> --pr-round <n>` checks and prepares a PR round, then starts it (ADR 0019, 0041).

The checks of the round (`round_items`, `update_worktree`) are called directly on plain folders and repos; the
refusals run `main` in this process; one test runs the whole program. Fake agents and `gh` are those of
tests/tick_case.py."""
import atexit
import fcntl
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stderr
from unittest import mock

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


def touch(path, when):
    os.utime(path, (when, when))


class PrRoundTest(tick_case.TickCase):
    def load(self):
        """The copy of bin/flowy-tick in the fixture: it runs the copied flowy-state."""
        loader = importlib.machinery.SourceFileLoader("flowy_tick_round", str(self.fh / "bin" / "flowy-tick"))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(module)
        return module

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

    # --- AC-13: the items and the round number

    def test_round_items(self):
        tick = load_tick()
        task = self.new_dir()
        path = comments(task)
        for only, expected in ((None, (1, ["C1", "C2"])), ("C1", (1, ["C1"])), ("C2,C1", (1, ["C2", "C1"]))):
            with self.subTest(f"accepted: {only}, no round yet"):
                self.assertEqual(tick.round_items(task, only), expected)
        (task / "pr" / "round-1.md").write_text("round 1")
        (task / "pr" / "round-2.md").write_text("round 2")
        (task / "pr" / "notes.md").write_text("not a round file")
        touch(task / "pr" / "round-1.md", time.time() - 100)
        touch(task / "pr" / "round-2.md", time.time() - 50)
        touch(path, time.time() - 10)
        for only, expected in (("C1", (3, ["C1"])), (None, (3, ["C1", "C2"])), ("C1,C2", (3, ["C1", "C2"]))):
            with self.subTest(f"accepted: {only}, two round files"):
                self.assertEqual(tick.round_items(task, only), expected)
        refused = (
            ("an id that is not an item", "C1,C9", "C9"),
            ("a command", "C1; rm", "--only"),
            ("an id of the wrong shape", "c1", "--only"),
            ("empty", "", "--only"),
            ("a trailing comma", "C1,", "--only"),
        )
        for name, only, reason in refused:
            with self.subTest(name):
                with self.assertRaises(tick.TickError) as caught:
                    tick.round_items(task, only)
                self.assertIn(reason, str(caught.exception))
        with self.subTest("comments.json of another pull request"):
            self.assertEqual(tick.round_items(task, "C1", 7), (3, ["C1"]))
            with self.assertRaises(tick.TickError) as caught:
                tick.round_items(task, "C1", 8)
            self.assertIn("PR 7", str(caught.exception))
            self.assertIn("flowy-pr-comments", str(caught.exception))
        with self.subTest("comments.json older than the last round file"):
            touch(path, time.time() - 200)
            with self.assertRaises(tick.TickError) as caught:
                tick.round_items(task, "C1")
            self.assertIn("flowy-pr-comments", str(caught.exception))
        with self.subTest("an incomplete read"):
            touch(path, time.time() - 10)
            comments(task, items=[], complete=False, reason="request-failed")
            touch(path, time.time() - 10)
            with self.assertRaises(tick.TickError) as caught:
                tick.round_items(task, None)
            self.assertIn("incomplete", str(caught.exception))
        with self.subTest("no items"):
            comments(task, items=[])
            touch(path, time.time() - 10)
            with self.assertRaises(tick.TickError):
                tick.round_items(task, None)
        with self.subTest("no comments.json"):
            path.unlink()
            with self.assertRaises(tick.TickError) as caught:
                tick.round_items(task, "C1")
            self.assertIn("comments.json", str(caught.exception))
        with self.subTest("an unreadable comments.json"):
            path.write_text("{not json")
            with self.assertRaises(tick.TickError):
                tick.round_items(task, None)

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

    # --- the refusals and the whole program

    def tick_main(self, *argv, env=None):
        """`main` of the fixture's flowy-tick in this process: (exit status, stderr)."""
        tick = self.load()
        err = io.StringIO()
        with mock.patch.dict(os.environ, {**self.env, **(env or {})}), redirect_stderr(err):
            old = os.getcwd()
            os.chdir(self.repo)
            try:
                code = tick.main(["demo", *argv])
            finally:
                os.chdir(old)
        return code, err.getvalue()

    DONE = {}  # n -> what the flow of task n left in a fixture; made once per process (see done_task)
    LOGS = ("agents.log", "specs.log", "gh.log")

    def done_task(self, n):
        """Task n with a flow that ran to its end on the fake agent, and a PR.

        The flow runs once per task number and process (about 8 s, 13 actions); the next test that needs the task
        gets what the flow left: its state entry, its events, its folder and its lines of the fake agent's logs."""
        if n in self.DONE:
            return self.restore_done(n)
        self.add_task(n)
        self.tick()
        self.ended(n)
        self.assertEqual(self.tstate(n).get("pr"), 100 + n)
        self.DONE[n] = self.save_done(n)

    def mine(self, name, line, n):
        """The log line belongs to task n: `<n> <kind> ...` in agents.log and specs.log, the PR in gh.log."""
        return line.split()[:1] == [str(100 + n if name == "gh.log" else n)]

    def save_done(self, n):
        events = [line for line in (self.feature / "events.jsonl").read_text().splitlines()
                  if json.loads(line).get("task") == str(n)]
        logs = {name: [l for l in self.lines(name) if self.mine(name, l, n)] for name in self.LOGS}
        folder = pathlib.Path(tempfile.mkdtemp(prefix="flowy-done-")).resolve()
        atexit.register(shutil.rmtree, folder, True)
        shutil.copytree(self.feature / "tasks" / str(n), folder / "task", symlinks=True,  # not the FIFOs (`go`)
                        ignore=lambda src, names: [x for x in names if stat.S_ISFIFO(os.lstat(os.path.join(src, x)).st_mode)])
        return {"root": str(self.t), "task": self.tstate(n), "events": events, "logs": logs, "folder": folder / "task"}

    def restore_done(self, n):
        saved = self.DONE[n]
        fix = lambda text: text.replace(saved["root"], str(self.t))  # the paths of the fixture it was made in
        target = self.feature / "tasks" / str(n)
        self.assertFalse(target.exists(), "the task is already there")
        shutil.copytree(saved["folder"], target, symlinks=True,
                        copy_function=lambda src, dst: self.copy_repointed(src, dst, saved["root"]))
        path = self.feature / "state.json"
        state = json.loads(path.read_text())
        state["tasks"][str(n)] = json.loads(fix(json.dumps(saved["task"])))
        path.write_text(json.dumps(state, indent=2) + "\n")
        with open(self.feature / "events.jsonl", "a") as f:
            f.writelines(fix(line) + "\n" for line in saved["events"])
        for name, lines in saved["logs"].items():
            if lines:
                with open(self.t / name, "a") as f:
                    f.writelines(fix(line) + "\n" for line in lines)

    def copy_repointed(self, src, dst, root):
        data = pathlib.Path(src).read_bytes()
        pathlib.Path(dst).write_bytes(data.replace(root.encode(), str(self.t).encode()) if b"\0" not in data else data)
        os.chmod(dst, os.stat(src).st_mode | 0o200)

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

    def test_pr_round_refused(self):
        self.behave(**{"2:branch": ["wait"]})
        for n in (7, 5):
            self.done_task(n)
        self.state("task", "7", "stage=merged")
        self.add_task(2)
        self.tick()  # waits at its branch step: a flow that is not done
        self.until(lambda: self.step(2) == "branch", "task 2 to wait")
        self.add_task(1, pr=101, stage="pr-review")
        self.state("task", "1", "runner=model")  # a model task
        cases = []
        for n in (1, 2, 7, 5):
            plan, replies = self.seed_round_files(n)
            cases.append((n, plan, replies))
        files = {n: (plan, replies) for n, plan, replies in cases}
        snapshot = lambda: ((self.feature / "state.json").read_bytes(),
                            {n: (plan.read_bytes(), replies.read_bytes()) for n, (plan, replies) in files.items()},
                            sorted(p.name for n in files for p in (self.feature / "tasks" / str(n) / "pr").iterdir()))
        before = snapshot()
        for name, argv, env, reason in (
                ("a model task", ["--pr-round", "1"], {}, "not a tick task"),
                ("a flow that is not done", ["--pr-round", "2"], {}, "not done"),
                ("a merged task", ["--pr-round", "7"], {}, "merged"),
                ("FLOWY_RESULT is set", ["--pr-round", "5"], {"FLOWY_RESULT": str(self.t / "result.json")},
                 "FLOWY_RESULT"),
                ("a task that is not registered", ["--pr-round", "9"], {}, "task 9")):
            with self.subTest(name):
                code, err = self.tick_main(*argv, env=env)
                self.assertEqual(code, 1, err)
                self.assertIn(reason, err)
                self.assertEqual(snapshot(), before)
        with self.subTest("--only without --pr-round"):
            code, err = self.tick_main("--only", "C1")
            self.assertEqual(code, 2, err)
            self.assertIn("usage", err)
            self.assertEqual(snapshot(), before)
        self.assertEqual(self.agents(1), [])

    def test_pr_round_refused_by_the_task(self):
        """A task that looks fine to the tick but is not: every refusal leaves state, plan and replies as they were."""
        for n in (5, 7, 8, 9):
            self.done_task(n)
        worktree = self.worktree_of(8)
        self.worktree_of(5)
        files = {n: self.seed_round_files(n) for n in (5, 7, 8, 9)}
        snapshot = lambda: ((self.feature / "state.json").read_bytes(),
                            {n: (plan.read_bytes(), replies.read_bytes()) for n, (plan, replies) in files.items()})
        claim = self.feature / "tasks" / "7" / ".run" / "actions" / "ev1.0"
        claim.mkdir(parents=True)
        (claim / "claim.json").write_text("{}")
        held = os.open(claim / "claim.json", os.O_RDONLY)  # a live launcher holds the claim
        self.addCleanup(os.close, held)
        fcntl.flock(held, fcntl.LOCK_EX)
        (worktree / "stray.txt").write_text("a change\n")
        comments(self.feature / "tasks" / "9", pr=7)  # of another pull request
        before = snapshot()
        for name, argv, reason in (
                ("a live action", ["--pr-round", "7"], "live launcher"),
                ("a worktree with a change", ["--pr-round", "8"], "stray.txt"),
                ("an id that is not an item", ["--pr-round", "5", "--only", "C9"], "C9"),
                ("an id of the wrong shape", ["--pr-round", "5", "--only", "C1; rm"], "--only"),
                ("comments.json of another PR", ["--pr-round", "9"], "PR 7")):
            with self.subTest(name):
                code, err = self.tick_main(*argv)
                self.assertEqual(code, 1, err)
                self.assertIn(reason, err)
                self.assertEqual(snapshot(), before)
        self.assertEqual(self.agents(5).count("pr-fix"), 0)

    def test_pr_round_refused_by_the_pull_request(self):
        """The PR is checked first: a merged or closed one reaches the state before the round is checked."""
        for n in (5, 7):
            self.done_task(n)
            self.worktree_of(n)
        files = {n: self.seed_round_files(n) for n in (5, 7)}
        self.gh_states(**{"105": "MERGED", "107": "CLOSED"})
        merged = "task 5 is merged: a round would push to a merged branch; run /flowy-pr-fixer 105 to plan a follow-up task"
        for n, reason in ((5, merged), (7, "closed")):
            with self.subTest(reason):
                code, err = self.tick_main("--pr-round", str(n))
                self.assertEqual(code, 1, err)
                self.assertIn(reason, err)
                self.assertEqual(self.step(n), "done")
                plan, replies = files[n]
                self.assertTrue(json.loads(replies.read_text())[0]["approved"])
                self.assertEqual(self.tstate(n).get("plan_hash"), hashlib.sha256(plan.read_bytes()).hexdigest())
        self.assertEqual(self.agents(5).count("pr-fix"), 0)
        self.assertEqual(self.agents(7).count("pr-fix"), 0)

    def test_refusal_in_the_lock_runs_the_left_pass(self):
        """A pass that a caller left to us (tick.again) runs after a refusal, as `--task` does."""
        self.done_task(5)
        self.worktree_of(5)
        self.seed_round_files(5)
        ran = []
        tick = self.load()
        again = self.feature / ".run" / "tick.again"
        again.parent.mkdir(exist_ok=True)

        def pass_over(fdir, *args, **kw):
            ran.append(fdir)
            return 0

        with mock.patch.dict(os.environ, self.env), mock.patch.object(tick, "tick", pass_over), \
                mock.patch.object(tick, "update_worktree"), \
                mock.patch.object(tick, "check_round", side_effect=[(self.tstate(5), None), tick.TickError("late")]):
            again.write_text("")
            with self.assertRaises(tick.TickError):
                tick.start_round(self.feature, "5", None, False)
        self.assertEqual(ran, [self.feature])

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
