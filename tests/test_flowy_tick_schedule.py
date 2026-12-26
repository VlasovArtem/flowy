"""`flowy tick <feature>` syncs, advances every flow, claims the next tasks and starts them (ADR 0033, 0040).

Fake agents wait on a release file per task, never on sleep; `gh` and `agtermctl` are fakes (tests/tick_case.py).

Real processes: sync, parallel tasks, the held lock and `--wait`. The decisions are in test_flowy_tick_pass_unit (tests.tick_world)."""
import json
import subprocess
import unittest

from tests import tick_case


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
