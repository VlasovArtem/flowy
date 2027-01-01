"""`flowy tick <feature>` starts a pick that comes from a start or retry request (ADR 0026, 0040).

The request's text lands once in the quoted block of 0_plan.md, the `task-<n>` need is closed, a start that must not
run is refused with its reason as the task note, and a tick that dies at any point still starts the task once.
Fake agents and `gh` are those of tests/tick_case.py.

Real processes: a kill after the plan write and the lock race with `--task`. The decisions are in test_flowy_tick_pass_unit (tests.tick_world)."""
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import shutil
import signal
import sys
import subprocess
import time
import unittest

from tests import tick_case
from tests.helpers import BIN, ROOT
from tests.state_helper import read_state

TEXT = "do X first"


class RequestTest(tick_case.TickCase):
    def request(self, kind, **payload):
        return self.state("request", kind, json.dumps(payload)).stdout.strip()

    def request_status(self, rid):
        state = read_state(self.feature)
        return next(r for r in state["requests"] if r["id"] == rid)["status"]

    def plan(self, n):
        return (self.feature / "tasks" / str(n) / "0_plan.md").read_text()

    def plan_hash(self, n):
        return hashlib.sha256((self.feature / "tasks" / str(n) / "0_plan.md").read_bytes()).hexdigest()

    # --- the text

    def test_start_text_added_once(self):
        self.waits_then_stops()
        self.add_task(2)
        rid = self.request("start-task", task=2, text=TEXT)
        self.hold("hashed")
        p = self.start_tick()
        os.kill(self.reached("hashed"), signal.SIGKILL)  # the text and the hash are stored, the flow is not started
        p.wait(timeout=tick_case.WAIT)
        self.assertEqual(self.plan(2).count(TEXT), 1)
        self.assertEqual(self.tstate(2).get("plan_hash"), self.plan_hash(2))
        self.assertFalse(self.tstate(2).get("flow"), self.tstate(2))
        self.tick()
        self.assertEqual(self.plan(2).count(TEXT), 1)
        self.assertEqual(self.plan(2).count("Developer note"), 1)
        self.assertEqual(self.tstate(2).get("plan_hash"), self.plan_hash(2))
        self.assertEqual(self.tstate(2).get("attempt"), 1)
        self.assertEqual(self.request_status(rid), "done")
        self.until(lambda: self.agents(2) == ["branch"], "the first action of task 2")

    # --- the need

    def needs(self):
        return [n["id"] for n in read_state(self.feature)["needs"]]

    def test_start_request_closes_task_need(self):
        self.waits_then_stops()
        self.add_task(2)
        self.state("need", "task-2", "start it")
        rid = self.request("start-task", task=2)
        self.tick()
        self.assertEqual(self.tstate(2).get("attempt"), 1, self.tstate(2))
        self.assertNotIn("task-2", self.needs())
        self.assertEqual(self.request_status(rid), "done")

    # --- `--task` with an open request hands it to the pass (ADR 0040)

    def run_tick(self, *args):
        """`flowy tick` that may exit with any status."""
        return subprocess.run(self.command(*args), cwd=self.repo, env=self.env, capture_output=True, text=True,
                              timeout=tick_case.WAIT)

    def test_task_and_pass_race_one_attempt(self):
        self.waits_then_stops()
        self.agterm(cap=5)
        with self.subTest("the pass holds the lock first"):
            self.add_task(3)
            rid = self.request("start-task", task=3)
            self.hold("hashed")
            p = self.start_tick()
            self.reached("hashed")  # the pass holds the tick lock, the request is claimed
            q = subprocess.Popen(self.command("--task", "3"), cwd=self.repo, env=self.env, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True, start_new_session=True)
            self.procs.append(q)
            time.sleep(0.5)  # --task waits for the lock
            (self.hook / "hashed.go").write_text("")
            p.wait(timeout=tick_case.WAIT)
            out, err = q.communicate(timeout=tick_case.WAIT)
            self.assertEqual(q.returncode, 1, out + err)
            self.assertIn("already running", err)
            self.assertEqual(self.request_status(rid), "done")
            self.assertEqual(self.tstate(3).get("attempt"), 1, self.tstate(3))
        with self.subTest("--task takes the lock first"):
            self.add_task(4)
            rid = self.request("start-task", task=4)
            self.tick("--task", "4")
            self.assertEqual(self.request_status(rid), "done")
            self.assertEqual(self.tstate(4).get("attempt"), 1, self.tstate(4))

    # --- the committed files

    def git(self, cwd, *args):
        return subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args],
                              cwd=cwd, env=self.env, capture_output=True, text=True, check=True)

    def test_no_home_path_in_shared_files_after_run(self):
        self.git(self.ws_dir, "init", "-q")
        shutil.copy2(ROOT / "examples" / "workspace.gitignore", self.ws_dir / ".gitignore")
        self.behave(tests=[["blocked", {"text": f"cannot write {self.repo}/a.txt", "cause": "scope"}], None])
        self.add_task(2)
        self.request("start-task", task=2)
        self.tick()
        self.until(lambda: self.step(2) == "blocked", "task 2 to block")
        self.request("retry", task=2)
        self.tick()
        self.ended(2)
        self.assertIn("ship", self.agents(2))
        self.git(self.ws_dir, "add", "-A")
        self.git(self.ws_dir, "commit", "-q", "-m", "run")
        files = self.git(self.ws_dir, "ls-files", "-z").stdout.split("\0")
        files = [f for f in files if f]
        mine = [f for f in files if f.startswith("features/demo/")]
        self.assertTrue(mine, files)
        found = []
        for f in mine:
            data = (self.ws_dir / f).read_bytes()
            self.assertNotIn(str(self.t).encode(), data, f)
            if b"$REPO/a.txt" in data:
                found.append(f)
        self.assertTrue(found, "the blocked text was not stored with $REPO")
        for f in files:
            parts = f.split("/")
            self.assertFalse(parts[-1] == "state.local.json" or ".run" in parts or "inbox" in parts
                             or "outcome" in parts or f.endswith((".lock", ".tmp"))
                             or ("cost" in parts and f.endswith(".json")), f)
        check = subprocess.run([sys.executable, str(self.fh / "bin" / "flowy-portable"), "check", str(self.feature)],
                               cwd=self.ws_dir, env=self.env, capture_output=True, text=True)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)
        clone = self.t / "device-b" / "ws"
        subprocess.run(["git", "clone", "-q", str(self.ws_dir), str(clone)], check=True, capture_output=True)
        env_b = dict(self.env, HOME=str(self.t / "device-b"))
        show = subprocess.run([sys.executable, str(self.fh / "bin" / "flowy-state"), str(clone / "features" / "demo"),
                               "show"], cwd=clone, env=env_b, capture_output=True, text=True)
        self.assertEqual(show.returncode, 0, show.stdout + show.stderr)
        self.assertNotIn("Traceback", show.stderr)
        self.assertFalse((clone / "features" / "demo" / "state.local.json").exists())

    # --- a tick that dies

    # --- the checks

if __name__ == "__main__":
    unittest.main()
