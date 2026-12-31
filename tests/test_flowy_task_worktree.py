"""Tests for `flowy-task-step worktree` (one git worktree per task) and `flowy-spawn --cwd` (feature 224, task 4)."""
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

from tests.helpers import BIN, copy_tree, ROOT, write_exec
from tests.state_helper import read_state, write_state

BRANCH = "feature/demo/3-step"
HAS_YQ = shutil.which("yq") is not None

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


class Fixture:
    """Flowy home T/flowy with workspace ws, repo T/repo (pushed to T/origin.git) and feature demo with task 3."""

    def make_fixture(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = pathlib.Path(tmp.name).resolve()
        self.origin = self.t / "origin.git"
        self.repo = self.t / "repo"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True)
        for k, v in (("user.name", "T"), ("user.email", "t@example.com"), ("commit.gpgsign", "false")):
            git(self.repo, "config", k, v)
        (self.repo / "a.txt").write_text("one\n")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-q", "-m", "init")
        git(self.repo, "remote", "add", "origin", str(self.origin))
        git(self.repo, "push", "-q", "-u", "origin", "main")

        self.fh = self.t / "flowy"
        copy_tree(BIN, self.fh / "bin")
        copy_tree(ROOT / "adapters", self.fh / "adapters")
        shutil.copy2(ROOT / "pricing.json", self.fh / "pricing.json")
        self.ws_dir = self.fh / "workspaces" / "ws"
        self.write_config()
        self.feature = self.ws_dir / "features" / "demo"
        self.task = self.feature / "tasks" / "3"
        self.task.mkdir(parents=True)
        (self.task / "0_plan.md").write_text(PLAN)
        self.env = {k: v for k, v in os.environ.items() if k not in ("AGTERM_SESSION_ID", "FLOWY_TASK_DIR")}
        self.env.update(HOME=str(self.t), FLOWY_WS="ws")
        self.env.pop("FLOWY_RUNTIME", None)
        r = subprocess.run([str(self.fh / "bin" / "flowy-state"), str(self.feature), "init", "--title", "Demo"],
                           cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.state("task", "3", "stage=todo", "title=Step")
        sp = self.feature / "state.json"  # the plan approval the guard needs before a flow starts
        st = read_state(self.feature, home=self.t)
        st["plan_approval"] = {"need": "plan-ok", "answer": "Approve", "ts": "t"}
        write_state(self.feature, st, home=self.t)
        self.worktree_path = self.t / "flowy" / "workspaces" / ".worktrees" / "ws-demo-3"

    def write_config(self, generate=None, extra_steps=()):
        lines = [f"repo: {self.repo}", "git:", "  base: main", "agents:", "  coordinator:",
                 "    provider: claude", "    model: claude-sonnet-5-5", "    effort: high"]
        if generate or extra_steps:
            lines += ["commands:", "  generate:"]
        if generate:
            lines += ["    - name: gen", f"      run: {json.dumps(generate)}"]
        lines += list(extra_steps)
        self.ws_dir.mkdir(parents=True, exist_ok=True)
        (self.ws_dir / "flowy.yaml").write_text("\n".join(lines) + "\n")

    def state(self, *args):
        r = subprocess.run([str(self.fh / "bin" / "flowy-state"), str(self.feature), *args],
                           cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def task_state(self):
        return read_state(self.feature, home=self.t)["tasks"]["3"]

    def worktree_list(self, repo=None):
        out = git(repo or self.repo, "worktree", "list", "--porcelain").stdout
        return [pathlib.Path(l.split(" ", 1)[1]).resolve() for l in out.splitlines() if l.startswith("worktree ")]


@unittest.skipUnless(HAS_YQ, "yq is required")
class WorktreeTest(Fixture, unittest.TestCase):
    def setUp(self):
        self.make_fixture()
        self.elsewhere = self.t / "elsewhere"
        self.elsewhere.mkdir()

    def step(self, *args, cwd=None):
        r = subprocess.run([str(self.fh / "bin" / "flowy-task-step"), *args], cwd=cwd or self.elsewhere,
                           env=self.env, capture_output=True, text=True, timeout=120)
        return r

    def worktree(self, *extra):
        return self.step("worktree", "--task-dir", str(self.task), *extra)

    def set_plan_branch(self, branch):
        (self.task / "0_plan.md").write_text(PLAN.replace(BRANCH, branch))

    def test_worktree_creates_and_records(self):
        self.write_config("touch generated.txt")
        r = self.worktree()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        w = self.worktree_path
        self.assertEqual(r.stdout, f"{w}\n")
        self.assertEqual(git(w, "symbolic-ref", "HEAD").stdout.strip(), f"refs/heads/{BRANCH}")
        self.assertEqual(git(w, "rev-parse", "HEAD").stdout, git(self.repo, "rev-parse", "origin/main").stdout)
        self.assertTrue((w / "generated.txt").exists())
        t = self.task_state()
        self.assertEqual(pathlib.Path(t["worktree"]).resolve(), w.resolve())
        self.assertEqual(t["stage"], "todo")
        self.assertEqual(git(self.repo, "symbolic-ref", "HEAD").stdout.strip(), "refs/heads/main")

    def test_worktree_existing_branch(self):
        git(self.repo, "switch", "-q", "-c", BRANCH)
        (self.repo / "b.txt").write_text("b\n")
        git(self.repo, "add", "b.txt")
        git(self.repo, "commit", "-q", "-m", "extra")
        tip = git(self.repo, "rev-parse", BRANCH).stdout
        git(self.repo, "switch", "-q", "main")
        r = self.worktree()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(git(self.worktree_path, "rev-parse", "HEAD").stdout, tip)
        self.assertEqual(git(self.worktree_path, "symbolic-ref", "HEAD").stdout.strip(), f"refs/heads/{BRANCH}")

    def test_worktree_idempotent(self):
        self.write_config("echo x >> gen.log")
        first = self.worktree()
        self.assertEqual(first.returncode, 0, first.stdout + first.stderr)
        mine = self.worktree_path / "mine.txt"
        mine.write_text("mine\n")
        second = self.worktree()
        self.assertEqual(second.returncode, 0, second.stdout + second.stderr)
        self.assertEqual(first.stdout, second.stdout)
        self.assertEqual((self.worktree_path / "gen.log").read_text(), "x\n")
        self.assertEqual(mine.read_text(), "mine\n")
        self.assertEqual(self.worktree_list().count(self.worktree_path.resolve()), 1)

    def assert_blocked(self, r, *needles):
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("WORKTREE-BLOCKED"), r.stdout + r.stderr)
        for n in needles:
            self.assertIn(str(n), r.stdout)
        t = self.task_state()
        self.assertNotIn("worktree", t)
        self.assertEqual(t["stage"], "todo")

    def test_worktree_wrong_branch_fails(self):
        w = self.worktree_path
        def reset():
            if w.exists():
                shutil.rmtree(w)
            git(self.repo, "worktree", "prune")

        with self.subTest("plain directory"):
            self.addCleanup(reset)
            w.mkdir(parents=True)
            (w / "keep.txt").write_text("keep\n")
            try:
                self.assert_blocked(self.worktree(), w)
                self.assertEqual(sorted(p.name for p in w.iterdir()), ["keep.txt"])
            finally:
                reset()
        with self.subTest("worktree on another branch"):
            git(self.repo, "worktree", "add", "-q", "-b", "other", str(w))
            try:
                self.assert_blocked(self.worktree(), w)
            finally:
                git(self.repo, "worktree", "remove", "--force", str(w))
        with self.subTest("branch checked out in another worktree"):
            x = self.t / "x"
            git(self.repo, "worktree", "add", "-q", str(x), "-b", BRANCH, "origin/main")
            self.assert_blocked(self.worktree(), x.resolve())
            self.assertFalse(w.exists())

    def test_worktree_refuses_protected_branch(self):
        self.set_plan_branch("main")
        r = self.worktree()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("WORKTREE-BLOCKED protected branch", r.stdout)
        self.assertFalse(self.worktree_path.exists())
        t = self.task_state()
        self.assertNotIn("worktree", t)
        self.assertEqual(t["stage"], "todo")

    def test_worktree_refuses_closed_task(self):
        path = self.feature / "state.json"
        st = read_state(self.feature, home=self.t)
        st["tasks"]["3"]["stage"] = "closed"
        write_state(self.feature, st, home=self.t)
        r = self.worktree()
        self.assertEqual(r.returncode, 1)
        self.assertIn("task 3 is closed", r.stderr)
        self.assertFalse(self.worktree_path.exists())

    def test_worktree_generate_failure_removes(self):
        self.write_config("exit 1")
        r = self.worktree()
        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(self.worktree_path.exists())
        self.assertNotIn(self.worktree_path.resolve(), self.worktree_list())
        self.assertNotIn("worktree", self.task_state())
        self.write_config("touch generated.txt")
        r = self.worktree()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((self.worktree_path / "generated.txt").exists())

    def test_worktree_deleted_dir_is_recreated(self):
        self.write_config("echo x >> gen.log")
        self.assertEqual(self.worktree().returncode, 0)
        shutil.rmtree(self.worktree_path)
        r = self.worktree()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, f"{self.worktree_path}\n")
        self.assertTrue(self.worktree_path.is_dir())
        self.assertEqual(git(self.worktree_path, "symbolic-ref", "HEAD").stdout.strip(), f"refs/heads/{BRANCH}")
        self.assertEqual((self.worktree_path / "gen.log").read_text(), "x\n")
        self.assertEqual(self.worktree_list().count(self.worktree_path.resolve()), 1)

    def test_worktree_skips_pkgs_only_generate_step(self):
        self.write_config("touch generated.txt", extra_steps=["    - name: gogen", "      pkgs: [./...]"])
        r = self.worktree()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((self.worktree_path / "generated.txt").exists())

    def test_branch_step_in_worktree(self):
        r = self.worktree()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        (self.worktree_path / "untracked.txt").write_text("u\n")
        r = self.step("branch", "--task-dir", str(self.task), "--repo", str(self.worktree_path))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.strip(), f"BRANCH-OK branch={BRANCH} base=main")
        self.assertEqual(self.task_state()["stage"], "implementation")
        self.assertEqual(git(self.repo, "symbolic-ref", "HEAD").stdout.strip(), "refs/heads/main")

    def test_state_hook_branch_from_worktree(self):
        self.state("task", "3", f"branch={BRANCH}")
        r = self.worktree()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        log = self.t / "hook-state.log"
        stub = write_exec(self.t / "stub-state", f'#!/bin/sh\necho "$@" >> "{log}"\n')
        env = {k: v for k, v in self.env.items() if k != "FLOWY_WS"}
        env.update(FLOWY_HOOK_FLOWY=str(self.fh / "bin" / "flowy"), FLOWY_HOOK_STATE=str(stub))
        payload = {"hook_event_name": "PostToolUse", "tool_name": "Bash", "cwd": str(self.worktree_path),
                   "tool_input": {"command": "git push"}}
        h = subprocess.run(["python3", str(self.fh / "bin" / "flowy-state-hook.py")], input=json.dumps(payload),
                           env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(h.returncode, 0, h.stderr)
        self.assertEqual(log.read_text().split(), [str(self.feature), "sync"])


@unittest.skipUnless(HAS_YQ, "yq is required")
class SpawnCwdTest(Fixture, unittest.TestCase):
    def setUp(self):
        self.make_fixture()
        self.stubs = self.t / "stubs"
        self.stubs.mkdir()
        for tool in ("yq", "python3", "git"):
            (self.stubs / tool).symlink_to(shutil.which(tool))
        self.env = {"PATH": f"{self.stubs}:/usr/bin:/bin", "HOME": str(self.t), "FLOWY_WS": "ws",
                    "FLOWY_RUNTIME": "harness"}
        self.brief = self.task / "brief.md"
        self.brief.write_text("Coordinate task 3.\n")
        self.w = self.worktree_path  # deeper than T/repo: a --cwd-relative FLOWY_TASK_DIR would not resolve
        self.w.mkdir(parents=True)
        self.relative_task = os.path.relpath(self.task, self.repo)
        self.claude = write_exec(self.t / "fake_bins" / "claude", "#!/bin/sh\nexit 0\n")

    def spawn(self, *args, env=None):
        e = {**self.env, "FLOWY_TASK_DIR": self.relative_task, "FLOWY_CLAUDE_BIN": str(self.claude), **(env or {})}
        return subprocess.run([str(self.fh / "bin" / "flowy-spawn"), *args], cwd=self.repo, env=e,
                              capture_output=True, text=True, timeout=60)

    def headless(self, *args):
        return self.spawn("--headless", "--name", "demo#3", "--step", "task-coordinator",
                          "--model", "claude-sonnet-5-5", *args)

    def launch_script(self):
        return (self.task / ".run" / "launch-demo_3.sh").read_text()

    def rows(self):
        text = (self.task / ".run" / "sessions.jsonl").read_text()
        return [json.loads(l) for l in text.splitlines() if l.strip()]

    def test_cwd_flag_sessions_jsonl(self):
        r = self.headless("--brief", str(self.brief), "--cwd", str(self.w))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(pathlib.Path(self.rows()[-1]["cwd"]).resolve(), self.w.resolve())
        script = self.launch_script()
        self.assertIn(f"cd {self.w.resolve()}", script)
        self.assertNotIn(f"cd {self.repo.resolve()}", script)
        exported = [l for l in script.splitlines() if l.startswith("export FLOWY_TASK_DIR=")]
        self.assertEqual(len(exported), 1, script)
        value = exported[0].split("=", 1)[1].split(" ", 1)[0]
        self.assertTrue(value.startswith("/"), exported[0])
        self.assertEqual(pathlib.Path(value).resolve(), self.task.resolve())

    def test_cwd_flag_with_resume(self):
        r = self.headless("--brief", str(self.brief), "--cwd", str(self.w))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        sid = (self.task / ".run" / "coordinator.session").read_text().strip()
        rows = len(self.rows())
        r = self.headless("--resume", sid, "--prompt", "x", "--cwd", str(self.w))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(f"cd {self.w.resolve()}", self.launch_script())
        self.assertEqual(len(self.rows()), rows)
        self.assertEqual((self.task / ".run" / "coordinator.session").read_text().strip(), sid)

    def test_cwd_flag_dry_run_and_top(self):
        dry = ["--dry-run", "--name", "demo#3", "--step", "task-coordinator", "--model", "claude-sonnet-5-5",
               "--brief", str(self.brief)]
        r = self.spawn(*dry, "--cwd", str(self.w))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"cd {self.w.resolve()}", r.stdout)
        r = self.spawn(*dry)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"cd {self.repo.resolve()}", r.stdout)
        self.assertNotIn(f"cd {self.w.resolve()}", r.stdout)

        log = self.t / "agterm.log"
        write_exec(self.stubs / "agtermctl",
                   f'#!/bin/sh\nprintf \'%s\\n\' "$*" >> "{log}"\necho \'{{"result":{{"id":"S1"}}}}\'\n')
        live = {"FLOWY_RUNTIME": "agterm", "AGTERM_SESSION_ID": "S0", "AGTERM_ENABLED": "1"}
        for extra in ([], ["--top"]):
            with self.subTest(extra=extra):
                log.unlink(missing_ok=True)
                r = self.spawn("--name", "demo#3", "--step", "task-coordinator", "--model", "claude-sonnet-5-5",
                               "--brief", str(self.brief), "--cwd", str(self.w), *extra, env=live)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                argv = log.read_text().split()
                self.assertEqual(pathlib.Path(argv[argv.index("--cwd") + 1]).resolve(), self.w.resolve())

        r = self.spawn(*dry, "--cwd", str(self.t / "missing"))
        self.assertEqual(r.returncode, 2)
        self.assertIn("flowy-spawn: --cwd", r.stderr)
        self.assertIn("is not a directory", r.stderr)


if __name__ == "__main__":
    unittest.main()
