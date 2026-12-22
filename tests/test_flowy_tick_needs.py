"""`flowy tick <feature>` raises, applies and closes the needs `dep-<m>` and `budget` (ADR 0038, 0040).

A closed dependency of a task that has not started raises the polled need `dep-<m>`; the budget stop raises `budget`.
Only the exact option text of an answer acts; any other answer asks again. `claim-next` stops automatic picks over
the budget and its dry run reports the work of the pass. Fake agents and `gh` are those of tests/tick_case.py."""
import fcntl
import json
import subprocess
import time
import unittest

from tests import tick_case

DROP, CLOSE = "drop dependency", "close task 2"
KEEP, NOCHECK = "keep it stopped", "start tasks without the budget check"
RAISE92 = "raise the budget to $92"


class NeedsTest(tick_case.TickCase):
    # --- helpers

    def run_state(self, *args):
        """`flowy-state` with no check of the exit status."""
        return subprocess.run([str(self.fh / "bin" / "flowy-state"), str(self.feature), *args], cwd=self.repo,
                              env=self.env, capture_output=True, text=True, timeout=tick_case.WAIT)

    def whole_state(self):
        return json.loads((self.feature / "state.json").read_text())

    def needs(self, prefix=""):
        return [n for n in self.whole_state()["needs"] if n["id"].startswith(prefix)]

    def need(self, need_id):
        found = [n for n in self.needs() if n["id"] == need_id]
        self.assertLessEqual(len(found), 1, found)
        return found[0] if found else None

    def budget(self, usd):
        self.state("init", "--title", "Demo", "--budget", str(usd))

    def cost(self, usd, task=1):
        """A cost snapshot of `usd` under tasks/<task>/cost."""
        folder = self.feature / "tasks" / str(task) / "cost"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "s1.json").write_text(json.dumps({"session_id": "s1", "step": "branch",
                                                    "models": {"claude-sonnet-5-5": {"usd": usd}}}))

    def broken_cost(self, task=1):
        folder = self.feature / "tasks" / str(task) / "cost"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "bad.json").write_text("{garbage")

    def dry_run(self):
        r = self.run_state("claim-next", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def started(self, n):
        task = self.tstate(n)
        return task.get("runner") == "tick" and task.get("attempt") == 1 and bool(task.get("flow"))

    def closed_dependency(self):
        """Task 1 is closed, task 2 (todo) depends on it."""
        self.behave(branch=["wait"])
        self.add_task(1)
        self.close_task(1)
        self.add_task(2, depends=[1])

    def close_task(self, n):
        """`flowy-state close --task <n>` as its dry run asks."""
        dry = self.state("close", "--task", str(n), "--dry-run").stdout.splitlines()[-1]
        self.assertTrue(dry.startswith("expect "), dry)
        self.state("close", "--task", str(n), "--expect", dry.split()[1])

    def over_budget(self, limit=60, cost=91):
        """Budget `limit`, cost `cost`, task 2 ready."""
        self.behave(branch=["wait"])
        self.add_task(2)
        self.budget(limit)
        self.cost(cost)

    # --- dep-<m>

    def test_closed_dep_need(self):
        self.closed_dependency()
        self.tick()
        self.tick()
        found = self.needs("dep-")
        self.assertEqual([n["id"] for n in found], ["dep-2"], found)
        need = found[0]
        self.assertTrue(need.get("poll"), need)
        self.assertIn(DROP, need["options"])
        self.assertIn(CLOSE, need["options"])
        self.assertNotIn("answer", need)
        self.assertTrue(self.untouched(2), self.tstate(2))

    def test_drop_dependency_from_plan(self):
        self.behave(branch=["wait"])
        self.add_task(1)
        self.close_task(1)
        self.add_task(2)  # no `depends` in the state: the dependency stands in the plan's table only
        (self.feature / "1_plan.md").write_text(
            "# Plan\n\n## Tasks\n\n| # | Title | Depends | Base | Review | Branch |\n|---|---|---|---|---|---|\n"
            "| 1 | One | - | main | standard | b1 |\n| 2 | Two | 1 | main | standard | b2 |\n")
        self.tick()
        self.assertTrue(self.untouched(2), self.tstate(2))
        self.assertIsNotNone(self.need("dep-2"))
        self.state("answer", "dep-2", DROP)
        self.tick()
        self.assertEqual(self.tstate(2).get("depends"), [], self.tstate(2))
        self.assertTrue(self.started(2), self.tstate(2))
        self.assertIsNone(self.need("dep-2"))

    def test_close_dependent(self):
        self.closed_dependency()
        self.tick()
        self.state("answer", "dep-2", CLOSE)
        self.tick()
        self.assertEqual(self.tstate(2)["stage"], "closed", self.tstate(2))  # the dry run's hash was the expected one
        self.assertIsNone(self.need("dep-2"))
        self.assertTrue(self.untouched(2) or not self.tstate(2).get("flow"), self.tstate(2))

    def test_inexact_answer_asks_again(self):
        self.closed_dependency()
        self.tick()
        for text in ("drop it", "close task 2 and 3"):
            self.state("answer", "dep-2", text)
            self.tick()
            task = self.tstate(2)
            self.assertEqual(task["stage"], "todo", task)
            self.assertEqual(task.get("depends"), [1], task)
            self.assertTrue(task.get("note"), task)
            need = self.need("dep-2")
            self.assertIsNotNone(need, self.needs())
            self.assertNotIn("answer", need)  # open again: the next answer can be given
            self.assertTrue(need.get("poll"), need)
            self.assertTrue(self.untouched(2), task)

    def test_failed_close_keeps_the_answer(self):
        self.closed_dependency()
        self.tick()
        self.state("task", "2", "pr=42")  # the close goes to gh
        self.state("answer", "dep-2", CLOSE)
        self.gh_fails()
        self.tick()
        self.assertNotEqual(self.tstate(2)["stage"], "closed", self.tstate(2))
        self.assertEqual(self.need("dep-2").get("answer"), CLOSE)
        self.assertTrue(str(self.tstate(2).get("note")).startswith("close failed:"), self.tstate(2))

    def test_dep_need_raised_once_is_not_planned_again(self):
        self.closed_dependency()
        self.assertEqual(self.dry_run()["needs"], ["dep-2"])
        self.tick()
        self.assertIsNotNone(self.need("dep-2"))
        self.assertEqual(self.dry_run()["needs"], [])  # open and unanswered: no work

    def test_close_items_emitted_without_a_task_to_start(self):
        self.closed_dependency()
        self.tick()
        self.assertIsNotNone(self.need("dep-2"))
        self.close_task(2)  # the dependent is closed by hand: no task is left for the tick
        self.assertEqual(self.dry_run()["needs"], ["dep-2"])
        self.tick()
        self.assertIsNone(self.need("dep-2"), self.needs())

    def test_dep_need_closed(self):
        self.closed_dependency()
        self.tick()
        self.assertIsNotNone(self.need("dep-2"))
        self.state("request", "start-task", json.dumps({"task": 2, "force": True}))
        self.tick()
        self.assertTrue(self.started(2), self.tstate(2))
        self.assertIsNone(self.need("dep-2"), self.needs())

    def test_running_dependent_goes_on(self):
        self.behave(branch=["wait"])
        self.add_task(1)
        self.close_task(1)
        self.add_task(2)
        self.tick()
        self.assertTrue(self.started(2), self.tstate(2))
        self.state("task", "2", "depends=1")  # the dependency of a running task is closed
        self.add_task(3)
        self.tick()
        self.assertTrue(self.active(2), self.tstate(2))
        self.assertEqual(self.needs("dep-"), [])
        self.assertTrue(self.untouched(3), self.tstate(3))  # task 2 keeps its slot (cap 1)

    def test_closed_running_task_frees_slot(self):
        self.waits_then_stops()
        self.add_task(1)
        self.tick()
        self.until(lambda: self.agents(1) == ["branch"], "the action of task 1")
        self.add_task(2)
        self.tick()
        self.assertTrue(self.untouched(2), self.tstate(2))  # cap 1: task 1 holds the slot
        self.close_task(1)
        self.release(1)
        self.until(lambda: not self.running(self.launched(1)), "the runners of task 1 to end")  # task 2 may run already
        self.tick()
        self.until(lambda: self.started(2), "task 2 to start")
        self.assertEqual(self.tstate(1)["stage"], "closed")
        self.assertEqual(self.agents(1), ["branch"], self.agents())  # the closed task has no further action

    def test_drop_last_dependency(self):
        self.closed_dependency()
        self.tick()
        self.state("answer", "dep-2", DROP)
        self.tick()
        self.assertEqual(self.tstate(2).get("depends"), [], self.tstate(2))
        self.add_task(5, depends=[1])  # the dependent itself is closed while its need is open
        self.tick()
        self.assertIsNotNone(self.need("dep-5"), self.needs())
        self.close_task(5)
        self.tick()
        self.assertIsNone(self.need("dep-5"), self.needs())

    def test_model_task_dep_need_is_untouched(self):
        self.behave(branch=["wait"])
        self.add_task(1)
        self.close_task(1)
        self.add_task(2, depends=[1])
        self.state("task", "1", "runner=model")
        self.state("task", "2", "runner=model")
        self.state("need", "dep-2", "The orchestrator needs an answer.", "--option", "go on", "--option", "stop")
        for answered in (False, True):
            if answered:
                self.state("answer", "dep-2", "go on")
            before = self.whole_state()
            self.assertEqual(self.dry_run(), {"picks": [], "requests": [], "needs": []})
            self.tick()
            self.assertEqual(self.whole_state()["needs"], before["needs"])
            self.assertEqual(self.whole_state()["tasks"], before["tasks"])

    # --- budget

    def test_over_budget_no_auto_pick(self):
        self.agterm(cap=2)
        self.behave(branch=["wait"])
        self.add_task(1)  # ready
        self.add_task(2)  # has a start request
        self.budget(60)
        self.cost(91, task=3)
        self.state("request", "start-task", json.dumps({"task": 2}))
        r = self.run_state("claim-next")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([p["task"] for p in json.loads(r.stdout)], [2], r.stdout)

    def test_budget_need_once(self):
        self.over_budget()
        for _ in range(3):
            self.tick()
        need = self.need("budget")
        self.assertIsNotNone(need)
        self.assertEqual(len(self.needs("budget")), 1)
        self.assertTrue(need.get("poll"), need)
        self.assertEqual(need["options"], [RAISE92, KEEP])  # the total is known: no way round the check
        self.assertTrue(self.untouched(2), self.tstate(2))
        self.state("answer", "budget", KEEP)
        self.tick()
        self.tick()
        kept = self.need("budget")
        self.assertIsNotNone(kept)
        self.assertEqual(kept.get("answer"), KEEP)  # not asked again
        self.assertEqual(kept["since"], need["since"])
        self.assertEqual(len(self.needs("budget")), 1)
        self.assertTrue(self.untouched(2), self.tstate(2))

    def test_raise_budget_resumes(self):
        self.over_budget()
        self.tick()
        self.state("answer", "budget", RAISE92)
        self.tick()
        self.assertEqual(self.whole_state()["budget_usd"], 92)
        self.assertIsNone(self.need("budget"), self.needs())
        self.assertTrue(self.started(2), self.tstate(2))

    def test_unreadable_cost_stops(self):
        self.behave(branch=["wait"])
        self.add_task(2)
        self.budget(60)
        self.broken_cost(task=2)
        self.tick()
        self.assertTrue(self.untouched(2), self.tstate(2))
        need = self.need("budget")
        self.assertIsNotNone(need, self.needs())
        self.assertIn("unreadable", need["text"].lower())

    def test_budget_none_clears(self):
        self.behave(branch=["wait"])
        self.add_task(2)
        self.budget(60)
        self.cost(91)
        self.state("init", "--title", "Demo", "--budget", "none")
        self.assertIsNone(self.whole_state()["budget_usd"])
        r = self.run_state("claim-next")
        self.assertEqual([p["task"] for p in json.loads(r.stdout)], [2], r.stdout)  # no stop
        self.budget(60)
        bad = self.run_state("init", "--title", "Demo", "--budget", "x")
        self.assertNotEqual(bad.returncode, 0)
        self.assertEqual(self.whole_state()["budget_usd"], 60)

    def test_budget_need_closed_and_asked_again(self):
        self.over_budget()
        self.tick()
        self.state("answer", "budget", KEEP)
        self.tick()
        old = self.need("budget")
        self.assertEqual(old.get("answer"), KEEP)
        self.budget(95)  # raised by hand ...
        self.cost(150)  # ... and the cost passes the new limit (above 1.5 x 95 = 142.5)
        self.tick()
        new = self.need("budget")
        self.assertIsNotNone(new, self.needs())
        self.assertNotIn("answer", new)
        self.assertIn("95", new["text"])
        self.assertNotIn("60", new["text"])
        self.assertEqual(len(self.needs("budget")), 1)
        self.assertTrue(self.untouched(2), self.tstate(2))

    def test_budget_stops_only_above_one_and_a_half(self):
        self.behave(branch=["wait"])
        self.add_task(2)
        self.budget(60)
        for cost, stops in ((70, False), (90, False), (90.01, True)):
            self.cost(cost)
            r = self.run_state("claim-next", "--dry-run")
            self.assertEqual((cost, bool(json.loads(r.stdout)["picks"])), (cost, not stops), r.stdout)

    def test_dry_run_reports_budget_need(self):
        self.over_budget()
        self.assertEqual(self.dry_run()["needs"], ["budget"])
        self.assertEqual(self.dry_run()["picks"], [])
        self.tick()
        self.assertIsNotNone(self.need("budget"))
        self.assertEqual(self.dry_run()["needs"], [])

    def test_task_option_starts_over_budget(self):
        self.behave(branch=["wait"])
        self.add_task(1)
        self.budget(60)
        self.cost(91, task=3)
        self.tick("--task", "1")
        self.assertTrue(self.started(1), self.tstate(1))

    def test_start_without_budget_check(self):
        self.behave(branch=["wait"])
        self.add_task(2)
        self.budget(60)
        self.broken_cost(task=2)
        self.tick()
        self.assertTrue(self.untouched(2), self.tstate(2))
        self.state("answer", "budget", NOCHECK)
        self.tick()
        self.assertIsNone(self.whole_state()["budget_usd"])
        self.assertIsNone(self.need("budget"), self.needs())
        self.assertTrue(self.started(2), self.tstate(2))

    def test_inexact_budget_answer_asks_again(self):
        self.over_budget()
        self.tick()
        self.state("answer", "budget", "yes")
        self.tick()
        self.assertEqual(self.whole_state()["budget_usd"], 60)
        need = self.need("budget")
        self.assertIsNotNone(need, self.needs())
        self.assertNotIn("answer", need)
        self.assertTrue(need.get("poll"), need)
        self.assertTrue(self.untouched(2), self.tstate(2))

    def test_budget_need_closed_when_stop_ends(self):
        self.over_budget()
        self.tick()
        self.assertIsNotNone(self.need("budget"))
        self.state("init", "--title", "Demo", "--budget", "none")
        self.tick()
        self.assertIsNone(self.need("budget"), self.needs())
        self.assertTrue(self.started(2), self.tstate(2))

    def test_cost_read_before_lock(self):
        self.add_task(2)
        self.budget(60)
        marker = self.t / "cost-read"
        (self.fh / "bin" / "flowy-cost.py").unlink()  # the copy is read-only
        (self.fh / "bin" / "flowy-cost.py").write_text(
            "import pathlib, time\n"
            "def summarize(d):\n"
            f"    pathlib.Path({str(marker)!r}).write_text('x')\n"
            "    time.sleep(0.5)\n"
            "    return {'total': 0}\n")
        p = subprocess.Popen([str(self.fh / "bin" / "flowy-state"), str(self.feature), "claim-next"], cwd=self.repo,
                             env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(lambda: p.poll() is None and p.kill())
        end = time.monotonic() + 10
        while not marker.exists() and p.poll() is None and time.monotonic() < end:
            time.sleep(0.01)
        if not marker.exists():
            self.fail("the cost was never read: " + str(p.communicate()))
        self.assertIsNone(p.poll(), "the cost read ended before it was probed")
        with open(self.feature / ".state.lock", "w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises while the state lock is held
            except BlockingIOError:
                self.fail("the state lock is held during the cost read")
        out, err = p.communicate(timeout=tick_case.WAIT)
        self.assertEqual(p.returncode, 0, err)


if __name__ == "__main__":
    unittest.main()
