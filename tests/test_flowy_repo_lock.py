"""bin/flowy-task-step: one repository lock around fetch, feature branch creation and `git worktree add`."""
import fcntl
import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from tests.test_flowy_task_worktree import BRANCH, HAS_YQ, PLAN, Fixture, git, write_exec
from tests.state_helper import read_state

HOLDER = """
import fcntl, sys, time
f = open(sys.argv[1], "a")
fcntl.flock(f, fcntl.LOCK_EX)
print("held", flush=True)
time.sleep(60)
"""


@unittest.skipUnless(HAS_YQ, "yq is required")
class RepoLockTest(Fixture, unittest.TestCase):
    def setUp(self):
        self.make_fixture()
        self.elsewhere = self.t / "elsewhere"
        self.elsewhere.mkdir()
        self.lock_path = self.repo / ".git" / "flowy-repo.lock"
        self.holder = None

    def tearDown(self):
        if self.holder and self.holder.poll() is None:
            self.holder.kill()
            self.holder.wait()

    def step(self, name, task=None, env=None):
        return subprocess.run([str(self.fh / "bin" / "flowy-task-step"), name, "--task-dir", str(task or self.task)],
                              cwd=self.elsewhere, env=env or self.env, capture_output=True, text=True, timeout=120)

    def hold_lock(self):
        self.holder = subprocess.Popen([sys.executable, "-c", HOLDER, str(self.lock_path)],
                                       stdout=subprocess.PIPE, text=True)
        self.assertEqual(self.holder.stdout.readline().strip(), "held")

    def lock_is_free(self):
        with open(self.lock_path, "a") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            return True

    def short_wait_env(self):
        return {**self.env, "FLOWY_REPO_LOCK_TIMEOUT": "0.3"}

    def use_feature_branch(self):
        """A GitHub feature with three open tasks: the first step creates epic/demo on origin."""
        self.state("link", "repo=o/r")
        self.state("task", "1", "stage=todo")
        self.state("task", "2", "stage=todo")

    def add_task_dir(self, n):
        task = self.feature / "tasks" / str(n)
        task.mkdir(parents=True, exist_ok=True)
        (task / "0_plan.md").write_text(PLAN.replace("task: 3", f"task: {n}").replace(BRANCH, f"feature/demo/{n}-step"))
        return task

    def slow_fetch_git(self, extra=""):
        """A git that sleeps 0.5 s on fetch, so unlocked steps overlap."""
        real = subprocess.run(["which", "git"], capture_output=True, text=True, env=self.env).stdout.strip()
        write_exec(self.t / "fakebin" / "git",
                   f'#!/bin/sh\nif [ "$1" = "fetch" ]; then {extra} fi\nexec "{real}" "$@"\n')
        self.env["PATH"] = f"{self.t / 'fakebin'}{os.pathsep}{self.env['PATH']}"

    def test_parallel_worktree_steps(self):
        self.use_feature_branch()
        task2 = self.add_task_dir(2)
        fetch_log = self.t / "fetch.log"
        self.slow_fetch_git(f'echo "start $$" >> {fetch_log}; sleep 0.5; echo "end $$" >> {fetch_log};')
        results = {}

        def go(n, task):
            results[n] = self.step("worktree", task)

        threads = [threading.Thread(target=go, args=(3, self.task)), threading.Thread(target=go, args=(2, task2))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        for n, r in results.items():
            self.assertEqual(r.returncode, 0, f"task {n}: {r.stdout}{r.stderr}")
        events = [line.split()[0] for line in fetch_log.read_text().splitlines()]
        self.assertGreaterEqual(len(events), 4)  # a fetch per step, none overlapping the other's
        self.assertEqual(events, ["start", "end"] * (len(events) // 2))
        trees = {p for p in self.worktree_list() if p.parent.name == ".worktrees"}
        self.assertEqual({p.name for p in trees}, {"ws-demo-3", "ws-demo-2"})
        heads = git(self.origin, "for-each-ref", "--format=%(refname)", "refs/heads/epic").stdout.split()
        self.assertEqual(heads, ["refs/heads/epic/demo"])
        self.assertEqual(read_state(self.feature).get("branch"), "epic/demo")
        for n, base in ((3, "epic/demo"), (2, "epic/demo")):
            path = self.t / "flowy" / "workspaces" / ".worktrees" / f"ws-demo-{n}"
            self.assertEqual(git(path, "rev-parse", "HEAD").stdout, git(self.origin, "rev-parse", base).stdout)

    def test_repo_lock_timeout(self):
        self.hold_lock()
        env = self.short_wait_env()
        before = git(self.repo, "for-each-ref").stdout
        start = time.monotonic()
        r = self.step("worktree", env=env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("WORKTREE-BLOCKED"), r.stdout + r.stderr)
        self.assertIn("repository lock busy", r.stdout)
        self.assertLess(time.monotonic() - start, 10)
        self.assertFalse(self.worktree_path.exists())
        r = self.step("branch", env=env)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("BRANCH-BLOCKED"), r.stdout + r.stderr)
        self.assertEqual(self.task_state()["stage"], "blocked")
        self.assertIn("repository lock busy", self.task_state()["note"])
        self.assertEqual(git(self.repo, "for-each-ref").stdout, before)
        self.assertEqual(git(self.repo, "symbolic-ref", "HEAD").stdout.strip(), "refs/heads/main")

    def test_dead_holder(self):
        self.hold_lock()
        self.holder.send_signal(signal.SIGKILL)
        self.holder.wait()
        start = time.monotonic()
        r = self.step("worktree")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertLess(time.monotonic() - start, 30)
        self.assertTrue(self.worktree_path.is_dir())

    def test_generate_runs_without_the_lock(self):
        probe = self.t / "probe.py"
        probe.write_text(
            "import fcntl, subprocess, pathlib\n"
            "d = subprocess.run(['git', 'rev-parse', '--path-format=absolute', '--git-common-dir'],"
            " capture_output=True, text=True, check=True).stdout.strip()\n"
            "f = open(pathlib.Path(d) / 'flowy-repo.lock', 'a')\n"
            "try:\n"
            "    fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "    pathlib.Path(%r).write_text('got')\n"
            "except BlockingIOError:\n"
            "    pathlib.Path(%r).write_text('busy')\n" % (str(self.t / "probe.out"), str(self.t / "probe.out")))
        self.write_config(f"{sys.executable} {probe}")
        r = self.step("worktree")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.t / "probe.out").read_text(), "got")

    def test_children_do_not_keep_the_lock(self):
        pidfile = self.t / "sleeper.pid"
        self.slow_fetch_git(f"sleep 0.5; sleep 30 >/dev/null 2>&1 </dev/null & echo $! > {pidfile};")

        def kill_sleeper():
            if pidfile.exists():
                try:
                    os.kill(int(pidfile.read_text()), signal.SIGKILL)
                except (ProcessLookupError, ValueError):
                    pass

        self.addCleanup(kill_sleeper)
        r = self.step("worktree")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(pidfile.exists())
        os.kill(int(pidfile.read_text()), 0)  # the sleeper is still alive
        self.assertTrue(self.lock_is_free())
