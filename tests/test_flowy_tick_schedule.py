"""`flowy tick <feature>` syncs, advances every flow, claims the next tasks and starts them (ADR 0033, 0040).

Fake agents wait on a release file per task, never on sleep; `gh` and `agtermctl` are fakes (tests/tick_case.py)."""
import json
import os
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


if __name__ == "__main__":
    unittest.main()
