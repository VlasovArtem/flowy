"""`flowy tick <feature>` syncs, advances every flow, claims the next tasks and starts them (ADR 0033, 0040).

Fake agents wait on a release file per task, never on sleep; `gh` and `agtermctl` are fakes (tests/tick_case.py)."""
import fcntl
import json
import os
import re
import subprocess
import sys
import unittest

from tests import tick_case
from tests.helpers import write_exec


class ScheduleTickTest(tick_case.TickCase):
    def started(self, n):
        task = self.tstate(n)
        return task.get("runner") == "tick" and task.get("attempt") == 1 and bool(task.get("flow"))

    # --- the pass

    def test_pass_syncs_then_claims(self):
        self.behave(branch=["wait"])
        self.add_task(1, stage="pr-review", pr=101)
        self.add_task(2, depends=[1])
        self.gh_states(**{"101": "MERGED"})
        self.assertTrue(self.untouched(2))
        self.tick()
        self.assertEqual(self.tstate(1)["stage"], "merged")
        self.assertTrue(self.started(2), self.tstate(2))
        self.until(lambda: self.agents(2) == ["branch"], "the first action of task 2")

    def test_refused_start_noted_once(self):
        self.behave(branch=["wait"])
        self.add_task(1)
        self.add_task(2)
        (self.feature / "tasks" / "1" / "0_plan.md").unlink()
        self.tick()
        self.assertTrue(self.started(2), self.tstate(2))  # pins `again.touch()`: the next task starts in this call
        first = self.tstate(1)
        self.assertTrue(first["note"].startswith("start refused: "), first)
        self.assertTrue(first["run"]["refused"], first)
        self.assertFalse(first.get("attempt"), first)
        self.assertNotIn("flow", first)
        self.tick()
        self.assertEqual(self.tstate(1), first)  # no second try: nothing of the task was written again
        self.assertTrue(self.started(2), self.tstate(2))
        self.until(lambda: self.agents() == ["branch"], "the first action of task 2 only")

    def test_sync_failure_logged(self):
        self.behave(branch=["wait"])
        self.add_task(1, stage="pr-review", pr=101)
        self.add_task(2)
        self.gh_fails()
        self.tick()  # exit 0
        self.assertIn("sync", self.feature_log())
        self.assertEqual(self.tstate(1)["stage"], "pr-review")
        self.assertTrue(self.started(2), self.tstate(2))

    def test_action_passes_do_not_sync(self):
        self.add_task(1, stage="pr-review", pr=101)
        self.add_task(2)
        self.gh_states(**{"101": "OPEN"})
        self.tick()
        self.ended(2)  # every runner ended its action with a pass of its own
        self.assertEqual(self.gh_calls(101), 1)
        self.tick()
        self.assertEqual(self.gh_calls(101), 2)

    # --- the cap

    def test_two_tasks_overlap(self):
        self.agterm(cap=2)
        self.behave(branch=["wait"])
        for n in (1, 2, 3):
            self.add_task(n)
        self.tick()
        self.until(lambda: sorted(self.agents()) == ["branch", "branch"], "two agents at work")
        self.assertTrue(self.active(1) and self.active(2), self.tasks_state())
        self.assertTrue(self.untouched(3), self.tstate(3))

    def test_third_starts_on_free_slot(self):
        self.agterm(cap=2)
        self.waits_then_stops()
        for n in (1, 2, 3):
            self.add_task(n)
        self.tick()
        self.until(lambda: sorted(self.agents()) == ["branch", "branch"], "two agents at work")
        self.assertTrue(self.untouched(3), self.tstate(3))
        self.release(1)  # the flow of task 1 ends; its runner's own pass claims the slot, no command is given
        self.until(lambda: self.started(3), "task 3 to start")
        self.assertTrue(self.active(2), self.tstate(2))
        self.assertEqual(self.step(1), "blocked")

    def test_core_path_one(self):
        self.configure(cap=3)  # the harness runtime is the core path: the cap is 1 whatever the setting says
        self.waits_then_stops()
        for n in (1, 2, 3):
            self.add_task(n)
        self.tick()
        self.until(lambda: self.agents() == ["branch"], "one agent at work")
        self.assertTrue(self.active(1), self.tasks_state())
        self.assertTrue(self.untouched(2) and self.untouched(3), self.tasks_state())
        self.release(1)
        self.until(lambda: self.started(2), "task 2 to start after task 1 ended")
        self.assertEqual(self.step(1), "blocked")
        self.assertTrue(self.untouched(3), self.tstate(3))

    def test_task_refused_at_cap(self):
        self.agterm(cap=2)
        self.behave(branch=["wait"])
        for n in (1, 2, 3):
            self.add_task(n)
        self.tick()
        self.assertTrue(self.started(1) and self.started(2), self.tasks_state())
        self.assertTrue(self.untouched(3))  # the pass left the third alone ...
        before = self.tstate(3)
        r = self.refused("--task", "3")  # ... and `--task` is refused for the cap
        self.assertIn("task 1", r.stderr)
        self.assertIn("task 2", r.stderr)
        self.assertIn("2 of 2", r.stderr)
        self.assertEqual(self.tstate(3), before)

    def test_task_refused_at_cap_by_live_model_coordinator(self):
        self.agterm(cap=1)
        self.add_task(1, stage="implementation")  # a model task: no tick runner, no claim
        run = self.feature / "tasks" / "1" / ".run"
        run.mkdir(parents=True, exist_ok=True)
        (run / "coordinator.pid").write_text(str(os.getpid()))  # a live process
        self.add_task(2)
        before = self.tstate(2)
        r = self.refused("--task", "2")
        self.assertIn("task 1", r.stderr)
        self.assertIn("1 of 1", r.stderr)
        self.assertEqual(self.tstate(2), before)
        (run / "coordinator.pid").unlink()  # the coordinator is gone: the slot is free
        self.behave(branch=["wait"])
        self.tick("--task", "2")
        self.assertTrue(self.started(2), self.tstate(2))

    def test_broken_task_does_not_stop_others(self):
        self.agterm(cap=2)
        self.behave(branch=["wait"])
        self.add_task(1)
        self.tick()
        self.assertTrue(self.started(1))
        script = self.fh / "bin" / "flowy-action"
        guard = 'if __name__ == "__main__":'
        head, _, tail = script.read_text().rpartition(guard)
        write_exec(script, f'{head}{guard}\n    if sys.argv[1:2] == ["recover"] and sys.argv[-1] == "1":\n'
                          f'        sys.exit("UNPROVEN")\n{tail}')
        self.add_task(2)
        r = self.refused()  # exit 1: task 1 could not be recovered
        self.assertIn("task 1", r.stderr)
        self.assertIn("UNPROVEN", r.stderr)
        self.assertTrue(self.started(2), self.tstate(2))  # advanced and started all the same
        self.until(lambda: self.agents(2) == ["branch"], "the first action of task 2")

    def test_model_runner_starts_nothing(self):
        self.configure(runner=None)
        self.add_task(1)
        self.add_task(2)
        before = self.tasks_state()
        self.tick()
        self.assertEqual(self.tasks_state(), before)
        self.assertEqual(self.lines("specs.log"), [])
        self.assertEqual(self.agents(), [])

    # --- the locks

    def test_held_lock_runs_once_more(self):
        self.behave(branch=["wait"])
        self.hold("unlock")
        holder = self.start_tick()
        self.reached("unlock")  # its pass is over, the lock is still held
        self.add_task(2)
        self.state("request", "start-task", json.dumps({"task": 2}))
        self.tick()  # the second pass: busy lock, exit 0
        self.assertTrue(self.again().exists())
        self.assertTrue(self.untouched(2), self.tstate(2))
        (self.hook / "unlock.go").write_text("")
        self.assertEqual(holder.wait(timeout=tick_case.WAIT), 0)
        self.assertTrue(self.started(2), self.tstate(2))
        self.until(lambda: self.agents() == ["branch"], "the task to be started once")
        self.assertFalse(self.again().exists())

    def test_claim_next_lock_busy(self):
        self.behave(branch=["wait"])
        self.add_task(1)
        self.env["FLOWY_STATE_LOCK_TIMEOUT"] = "0.1"
        with open(self.feature / ".state.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.tick()  # exit 0: the pass went on
            self.assertIn("claim-next", self.feature_log())
            self.assertTrue(self.untouched(1), self.tstate(1))
        self.tick()
        self.assertTrue(self.started(1), self.tstate(1))

    # --- the feature wait

    def wait_run(self, seconds, poll=1):
        """`flowy-tick demo --wait` to its end, with the wait of `seconds`."""
        env = {**self.env, "FLOWY_WAIT": str(seconds), "FLOWY_TICK_POLL": str(poll)}
        return subprocess.run(self.command("--wait"), cwd=self.repo, env=env, capture_output=True, text=True,
                              timeout=tick_case.WAIT)

    def reset(self):
        """A new fixture for the next subtest."""
        self.doCleanups()
        self.setUp()

    def test_feature_wait_starts_dependent_after_merge(self):
        self.behave(branch=["wait"])
        self.add_task(1, stage="pr-review", pr=101)
        self.add_task(2, depends=[1])
        self.gh_states(**{"101": "OPEN"})
        self.hold("unlock")
        env = {**self.env, "FLOWY_WAIT": "60", "FLOWY_TICK_POLL": "1"}
        p = subprocess.Popen(self.command("--wait"), cwd=self.repo, env=env, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, start_new_session=True)
        self.procs.append(p)
        self.reached("unlock")  # the first pass is over: task 1 is still open
        self.gh_states(**{"101": "MERGED"})
        (self.hook / "unlock.go").write_text("")
        out, err = p.communicate(timeout=tick_case.WAIT)
        self.assertEqual(p.returncode, 0, out + err)
        lines = out.splitlines()
        self.assertIn("task 1: merged", lines, out)
        self.assertIn("task 2: started", lines, out)
        self.assertLess(lines.index("task 1: merged"), lines.index("task 2: started"))
        self.assertEqual(self.tstate(1)["stage"], "merged")
        self.assertTrue(self.started(2), self.tstate(2))
        self.until(lambda: self.agents(2) == ["branch"], "the first action of task 2")

    def test_feature_wait_ends(self):
        with self.subTest("a: every tick task is merged"):
            for n in (1, 2, 3):
                self.add_task(n, stage="merged")
                self.state("task", str(n), "runner=tick")
            path = self.feature / "state.json"  # `flowy-state task` does not set released or closed
            data = json.loads(path.read_text())
            data["tasks"]["2"]["stage"], data["tasks"]["3"]["stage"] = "released", "closed"
            path.write_text(json.dumps(data))
            r = self.wait_run(60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(r.stdout.strip(), "nothing to wait for")
        with self.subTest("b: a task waits on an open dependency until the limit"):
            self.reset()
            self.behave(branch=["wait"])
            self.add_task(1, stage="pr-review", pr=101)
            self.add_task(2, depends=[1])
            self.gh_states(**{"101": "OPEN"})
            r = self.wait_run(2)
            self.assertEqual(r.returncode, 124, r.stdout + r.stderr)
            self.assertEqual(r.stdout, "")
            self.assertTrue(self.untouched(2), self.tstate(2))
            # a pass is a `gh pr view` of the open PR, or a sync skipped for lack of time
            passes = self.gh_calls(101) + self.feature_log().count("sync: no time left")
            self.assertTrue(1 <= passes <= 1 + 2 // 1, passes)  # no pass after the limit
        with self.subTest("c: a task that cannot be recovered fails the wait; the others still start"):
            self.reset()
            self.agterm(cap=2)
            self.behave(branch=["wait"])
            self.add_task(1)
            self.tick()
            self.assertTrue(self.started(1))
            script = self.fh / "bin" / "flowy-action"
            guard = 'if __name__ == "__main__":'
            head, _, tail = script.read_text().rpartition(guard)
            write_exec(script, f'{head}{guard}\n    if sys.argv[1:2] == ["recover"] and sys.argv[-1] == "1":\n'
                              f'        sys.exit("UNPROVEN")\n{tail}')
            self.add_task(2)
            r = self.wait_run(30)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("task 1", r.stderr)
            self.assertIn("task 2: started", r.stdout.splitlines())  # printed before the failure
        with self.subTest("d: a state that is not JSON"):
            self.reset()
            self.add_task(1)
            (self.feature / "state.json").write_text("{not json")
            r = self.wait_run(5)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("feature state cannot be read", r.stderr)
            self.assertNotIn("Traceback", r.stderr)
        with self.subTest("e: FLOWY_WAIT is not a number"):
            self.reset()
            self.add_task(1)
            r = self.wait_run("x")
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertIn("FLOWY_WAIT", r.stderr)
        with self.subTest("f: a flow that waits for the developer gives no line"):
            self.reset()
            self.add_task(1)
            self.behave(tests=[["question", {"k": 1, "text": "which one?"}]],
                        decider=[["decided", {"decision": "ask"}]])
            self.tick()
            self.until(lambda: [n["id"] for n in json.loads((self.feature / "state.json").read_text())["needs"]]
                       == ["tq-1-1"], "the need tq-1-1")
            self.until(lambda: not self.running(), "the runners to end")
            self.assertEqual(self.step(1), "waiting")
            r = self.wait_run(2)
            self.assertEqual(r.returncode, 124, r.stdout + r.stderr)
            self.assertEqual(r.stdout, "")
        with self.subTest("g: rows older than the call are listed until event-done"):
            self.reset()
            self.agterm(cap=2)
            self.waits_then_stops()
            self.add_task(1)
            self.add_task(2)
            (self.feature / "tasks" / "2" / "0_plan.md").unlink()
            self.tick()
            self.release(1)
            self.until(lambda: self.step(1) == "blocked" and self.tstate(2).get("run", {}).get("refused"),
                       "task 1 blocked and the start of task 2 refused")
            self.until(lambda: not self.running(), "the runners to end")
            r = self.wait_run(60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            (flow_line,) = [l for l in r.stdout.splitlines() if l.startswith("flow-1-1 ")]
            self.assertTrue(flow_line.startswith("flow-1-1 task 1: step: blocked, reason: "), flow_line)
            self.assertTrue(flow_line.endswith("stop here, pr: -"), flow_line)
            refused = re.findall(r"^(start-2-1-[0-9]+) task 2: start refused: .+$", r.stdout, re.M)
            self.assertEqual(len(refused), 1, r.stdout)
            ids = sorted(json.loads(line)["id"] for line in self.state("events").stdout.splitlines())
            self.assertEqual(ids, sorted(["flow-1-1", refused[0]]))
            for row_id in ids:
                self.state("event-done", row_id)
            r = self.wait_run(2)
            self.assertEqual(r.returncode, 124, r.stdout + r.stderr)
            self.assertNotIn("flow-1-1", r.stdout)
            self.assertNotIn("start-2-1-", r.stdout)
        with self.subTest("h: a sync gets at most the time that is left"):
            self.reset()
            self.add_task(1, stage="pr-review", pr=101)
            self.add_task(2, depends=[1])  # a tick task that waits: the wait has something to wait for
            write_exec(self.path_bin / "gh", f"#!{sys.executable}\nimport time\ntime.sleep(3)\n")  # a slow gh
            r = self.wait_run(2)
            self.assertEqual(r.returncode, 124, r.stdout + r.stderr)
            limits = [float(m) for m in re.findall(r"sync: timed out after ([0-9.]+) s", self.feature_log())]
            self.assertTrue(limits, self.feature_log())
            self.assertTrue(all(limit <= 2 for limit in limits), limits)
            self.assertLess(limits[-1], 2, limits)  # what was left of the wait, not the 120 s of a plain pass
            passes = self.gh_calls(101) + self.feature_log().count("sync: no time left")
            self.assertTrue(1 <= passes + len(limits) <= 2, (passes, limits))


if __name__ == "__main__":
    unittest.main()
