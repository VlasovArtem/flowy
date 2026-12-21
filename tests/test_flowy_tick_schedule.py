"""`flowy tick <feature>` syncs, advances every flow, claims the next tasks and starts them (ADR 0033, 0040).

Fake agents wait on a release file per task, never on sleep; `gh` and `agtermctl` are fakes (tests/tick_case.py)."""
import fcntl
import json
import os
import subprocess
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


if __name__ == "__main__":
    unittest.main()
