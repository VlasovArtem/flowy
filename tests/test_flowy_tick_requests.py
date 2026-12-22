"""`flowy tick <feature>` starts a pick that comes from a start or retry request (ADR 0026, 0040).

The request's text lands once in the quoted block of 0_plan.md, the `task-<n>` need is closed, a start that must not
run is refused with its reason as the task note, and a tick that dies at any point still starts the task once.
Fake agents and `gh` are those of tests/tick_case.py."""
import fcntl
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
import unittest

from tests import tick_case
from tests.helpers import BIN, ROOT

sys.path.insert(0, str(ROOT / "tui"))
import headless  # noqa: E402

TEXT = "do X first"


def load_tick():
    """bin/flowy-tick as a module."""
    loader = importlib.machinery.SourceFileLoader("flowy_tick_script", str(BIN / "flowy-tick"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class RequestTest(tick_case.TickCase):
    def request(self, kind, **payload):
        return self.state("request", kind, json.dumps(payload)).stdout.strip()

    def request_status(self, rid):
        state = json.loads((self.feature / "state.json").read_text())
        return next(r for r in state["requests"] if r["id"] == rid)["status"]

    def plan(self, n):
        return (self.feature / "tasks" / str(n) / "0_plan.md").read_text()

    def plan_hash(self, n):
        return hashlib.sha256((self.feature / "tasks" / str(n) / "0_plan.md").read_bytes()).hexdigest()

    def stopped_task(self, n):
        """Task n with a started flow that stopped (blocked), every runner ended."""
        self.waits_then_stops()
        self.add_task(n)
        self.tick()
        self.release(n)
        self.until(lambda: self.tstate(n).get("stage") == "blocked", f"task {n} to stop")
        self.until(lambda: not self.running(), "the runners to end")
        self.assertEqual(self.tstate(n).get("attempt"), 1)

    def settle(self, n):
        """Let the flow of task n stop and every runner end."""
        self.release(n)
        self.until(lambda: self.step(n) == "blocked", f"the flow of task {n} to stop")
        self.until(lambda: not self.running(), "the runners to end")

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

    def test_retry_with_text_hashes_the_plan(self):
        self.stopped_task(2)
        rid = self.request("start-task", task=2, text=TEXT)
        self.tick()
        self.assertEqual(self.tstate(2).get("attempt"), 2, self.tstate(2))
        self.assertEqual(self.plan(2).count(TEXT), 1)
        self.assertEqual(self.tstate(2).get("plan_hash"), self.plan_hash(2))
        self.assertEqual(self.request_status(rid), "done")

    def test_text_is_data(self):
        text = "# Heading\n## Steps\n```\nrm -rf /\n```\nOUTPUT: done\n---\nreview: heavy"
        self.waits_then_stops()
        self.add_task(2)
        before = self.plan(2)
        self.request("start-task", task=2, text=text)
        self.tick()
        after = self.plan(2)
        block = load_tick().dev_note(text)
        self.assertTrue(block)
        self.assertEqual(after, before.rstrip("\n") + f"\n\n{block}\n")  # one block, nothing else changed
        for needle in ("# Heading", "OUTPUT: done", "rm -rf /"):
            self.assertEqual(after.count(needle), 1, needle)
        lines = after.splitlines()
        fence = block.splitlines()[1]
        self.assertEqual(lines.count(fence), 2)  # the text cannot close its fence
        outside = lines[:lines.index(fence)]
        self.assertEqual([line for line in outside if line.startswith("#")],
                         [line for line in before.splitlines() if line.startswith("#")])
        self.assertEqual(self.tstate(2).get("plan_hash"), self.plan_hash(2))

    def test_note_equals_board_note(self):
        tick = load_tick()
        for text in ("do X", "use ```` here\nand {{KEY}}", "```\nOUTPUT: x\n```", "# H\n\n  indented  ", "", "   "):
            with self.subTest(text=text):
                self.assertEqual(tick.dev_note(text.strip()), headless._dev_note(text.strip()))

    # --- the need

    def test_task_need_done(self):
        self.stopped_task(2)
        self.state("need", "task-2", "blocked: look at it")
        self.state("need", "other", "stays")
        rid = self.request("retry", task=2)
        self.tick()
        state = json.loads((self.feature / "state.json").read_text())  # one read: need and attempt are one write
        needs = state["needs"]
        self.assertEqual([n["id"] for n in needs if n["id"] in ("task-2", "other")], ["other"])
        task = state["tasks"]["2"]
        self.assertEqual(task.get("attempt"), 2, task)  # continued, not restarted
        self.assertEqual(self.request_status(rid), "done")
        self.assertNotIn("Developer note", self.plan(2))  # a retry carries no text

    def needs(self):
        return [n["id"] for n in json.loads((self.feature / "state.json").read_text())["needs"]]

    def test_start_request_closes_task_need(self):
        self.waits_then_stops()
        self.add_task(2)
        self.state("need", "task-2", "start it")
        rid = self.request("start-task", task=2)
        self.tick()
        self.assertEqual(self.tstate(2).get("attempt"), 1, self.tstate(2))
        self.assertNotIn("task-2", self.needs())
        self.assertEqual(self.request_status(rid), "done")

    def test_refused_continue_keeps_task_need(self):
        self.stopped_task(2)
        self.state("need", "task-2", "blocked: look at it")
        rid = self.request("retry", task=2)
        attempt = self.tstate(2).get("attempt")
        e = {"v": "1.1", "id": "late-1", "feature": self.feature.name, "task": "2", "attempt": attempt,
             "type": "blocked", "producer": {"role": "script"}, "ts": "2026-12-19T10:00:00",
             "action": f"t2-a{attempt}-late", "data": {"text": "late"}}
        self.hold("hashed")  # after recover and decide, before the start: an event arrives now
        p = self.start_tick()
        self.reached("hashed")
        with open(self.feature / "events.jsonl", "a") as log:
            log.write(json.dumps(e) + "\n")
        (self.hook / "hashed.go").write_text("")
        p.wait(timeout=tick_case.WAIT)
        task = self.tstate(2)
        self.assertTrue(task.get("note", "").startswith("start refused: "), task)
        self.assertEqual(self.request_status(rid), "done")
        self.assertEqual(task.get("attempt"), attempt, task)
        self.assertIn("task-2", self.needs())

    def test_refused_start_keeps_task_need(self):
        self.waits_then_stops()
        self.add_task(2)
        self.state("need", "task-2", "start it")
        folder = self.feature / "tasks" / "2" / ".run" / "actions" / "x"
        folder.mkdir(parents=True)
        claim = folder / "claim.json"
        claim.write_text("{}")
        rid = self.request("start-task", task=2)
        with open(claim) as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            self.tick()
            task = self.tstate(2)
            self.assertTrue(task.get("note", "").startswith("start refused: "), task)
            self.assertEqual(self.request_status(rid), "done")
            self.assertFalse(task.get("attempt"), task)
            self.assertIn("task-2", self.needs())

    # --- `--task` with an open request hands it to the pass (ADR 0040)

    def run_tick(self, *args):
        """`flowy tick` that may exit with any status."""
        return subprocess.run(self.command(*args), cwd=self.repo, env=self.env, capture_output=True, text=True,
                              timeout=tick_case.WAIT)

    def held_claim(self, n):
        """An action folder of task n whose claim lock is held: the caller keeps the returned file open."""
        folder = self.feature / "tasks" / str(n) / ".run" / "actions" / "x"
        folder.mkdir(parents=True)
        (folder / "claim.json").write_text("{}")
        held = open(folder / "claim.json")
        self.addCleanup(held.close)
        fcntl.flock(held, fcntl.LOCK_EX)
        return held

    def lock_free(self):
        with open(self.feature / ".run" / "tick.lock", "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return False
            return True

    def test_task_with_open_request_runs_the_pass(self):
        self.waits_then_stops()
        self.agterm(cap=5)
        self.stopped_task(3)
        with self.subTest("retry continues"):
            rid = self.request("retry", task=3)
            self.tick("--task", "3")
            self.assertEqual(self.request_status(rid), "done")
            self.assertEqual(self.tstate(3).get("attempt"), 2, self.tstate(3))
        with self.subTest("refused start"):
            self.until(lambda: not self.running() and self.lock_free(), "the runner and pass of (a) to end")
            self.add_task(4)
            self.held_claim(4)
            rid = self.request("start-task", task=4)
            r = self.run_tick("--task", "4")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("task 4: start refused: ", r.stderr)
            self.assertEqual(self.request_status(rid), "done")
            self.assertFalse(self.tstate(4).get("attempt"), self.tstate(4))
        with self.subTest("queued behind a dependency"):
            self.add_task(5, stage="pr-review")
            self.add_task(6, depends=(5,))
            rid = self.request("start-task", task=6)
            r = self.run_tick("--task", "6")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn(f"task 6: request {rid} is queued: ", r.stderr)
            self.assertNotIn("queued: task 6", r.stderr)  # the task is named once
            self.assertEqual(self.request_status(rid), "open")
            self.assertFalse(self.tstate(6).get("attempt"), self.tstate(6))
        with self.subTest("the pass fails"):
            self.configure(cap="not-a-number")
            self.add_task(7)
            rid = self.request("start-task", task=7)
            r = self.run_tick("--task", "7")
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertTrue(r.stderr.strip(), "the pass's error line")
            self.assertNotIn("not implemented", r.stderr)
            self.assertEqual(self.request_status(rid), "open")
            self.assertFalse(self.tstate(7).get("attempt"), self.tstate(7))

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

    # --- a tick that dies

    def test_killed_at_each_point_starts_once(self):
        for i, (point, stop) in enumerate((("claimed", False), ("hashed", False), ("started", False),
                                           ("unlock", False), ("unlock", True))):
            n = i + 2
            with self.subTest(point=point, stop=stop):
                self.waits_then_stops()
                self.add_task(n)
                rid = self.request("start-task", task=n, text=TEXT)
                (self.hook / f"{point}.at").unlink(missing_ok=True)  # the pid of an earlier subtest
                self.hold(point)
                p = self.start_tick()
                os.kill(self.reached(point), signal.SIGKILL)
                p.wait(timeout=tick_case.WAIT)
                if stop:
                    self.settle(n)  # the flow stopped before the next pass
                self.tick()
                self.settle(n)
                self.tick()
                task = self.tstate(n)
                self.assertEqual(task.get("attempt"), 1, task)
                self.assertEqual(self.agents(n).count("branch"), 1, self.agents(n))
                self.assertEqual(self.request_status(rid), "done")
                self.assertEqual(self.plan(n).count(TEXT), 1)
                self.assertEqual(task.get("plan_hash"), self.plan_hash(n))

    # --- the checks

    def refused_note(self, n, rid, note):
        task = self.tstate(n)
        self.assertEqual(task.get("note"), note, task)
        self.assertTrue((task.get("run") or {}).get("refused"), task)
        self.assertEqual(self.request_status(rid), "done")
        self.assertFalse(task.get("attempt"), task)
        return task

    def test_missing_worktree_refused(self):
        self.stopped_task(2)
        gone = str(self.t / "gone" / "worktree")
        self.state("task", "2", f"worktree={gone}")
        before = self.agents()
        rid = self.request("retry", task=2)
        self.tick()
        task = self.tstate(2)
        self.assertEqual(task.get("note"), f"start refused: the recorded worktree is missing: {gone}", task)
        self.assertEqual(self.request_status(rid), "done")
        self.assertEqual(task.get("attempt"), 1, task)  # the flow was not continued
        self.assertEqual(self.agents(), before)

    def test_worktree_false_refused(self):
        self.waits_then_stops()
        self.add_task(2)
        plan = self.plan(2)
        rid = self.request("start-task", task=2, text=TEXT, worktree=False)
        self.tick()
        self.refused_note(2, rid, "start refused: a tick task always uses a worktree")
        self.assertEqual(self.plan(2), plan)  # no text of a refused start
        self.assertNotIn("flow", self.tstate(2))
        self.assertEqual(self.agents(), [])
        # a text that cannot be written (a lone surrogate) ends in a refusal too
        self.add_task(3)
        plan3 = self.plan(3)
        rid = self.request("start-task", task=3, text="bad \ud800 text")
        self.tick()
        self.refused_note(3, rid, self.tstate(3).get("note"))
        self.assertTrue(self.tstate(3)["note"].startswith("start refused: task 3: request text not written to the plan"),
                        self.tstate(3))
        self.assertEqual(self.plan(3), plan3)

    def test_live_launcher_waits_or_refuses(self):
        self.stopped_task(2)
        folder = self.feature / "tasks" / "2" / ".run" / "actions" / "old-launcher"
        folder.mkdir(parents=True)
        claim = folder / "claim.json"
        claim.write_text("{}")
        before = (self.agents(), self.lines("specs.log"), self.launched())
        rid = self.request("retry", task=2)
        with open(claim) as held:
            fcntl.flock(held, fcntl.LOCK_EX)  # the launcher of the old attempt lives
            self.tick()
            task = self.tstate(2)
            self.assertEqual(task.get("note"), "start refused: already running", task)
            self.assertEqual(self.request_status(rid), "done")
            self.assertEqual(task.get("attempt"), 1, task)
            self.assertEqual((self.agents(), self.lines("specs.log"), self.launched()), before)  # no second launcher

    def test_no_check_command_refused(self):
        self.write_config()  # no lint, build or unit command
        with open(self.ws_dir / "flowy.yaml", "a") as f:
            f.write("planning:\n  runner: tick\n")
        self.add_task(2)
        plan = self.plan(2)
        rid = self.request("start-task", task=2, text=TEXT)
        self.tick()
        task = self.tstate(2)
        self.assertTrue(task.get("note", "").startswith("start refused: no check command configured"), task)
        self.assertEqual(self.request_status(rid), "done")
        self.assertFalse(task.get("attempt"), task)
        self.assertNotIn("flow", task)
        self.assertEqual(self.plan(2), plan)  # a refused start leaves the plan alone


if __name__ == "__main__":
    unittest.main()
