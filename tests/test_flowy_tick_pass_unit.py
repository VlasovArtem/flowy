"""`flowy tick <feature>`: what a pass claims and starts, the needs `dep-<m>` and `budget`, and picks from requests
(ADR 0026, 0033, 0038, 0040), with runners and agents simulated (tests.tick_world).

Processes, kills, lock contention, `--wait` and the cost read outside the lock stay in the integration modules."""
import fcntl
import hashlib
import json
import os
import subprocess
import unittest
from unittest import mock

from tests.tick_world import World
from tests.state_helper import read_state, write_state

import flowy_statefile  # noqa: E402

DROP, CLOSE = "drop dependency", "close task 2"
RAISE92 = "raise the budget to $92"
TEXT = "do X first"


class PassCase(unittest.TestCase):
    def setUp(self):
        self.fresh()

    def fresh(self):
        self.w = World(self, flow=False)
        self.w.alone()

    def waits_then_stops(self):
        """Every branch waits for its release, then `tests` stops the flow: a short flow."""
        self.w.behave(branch=["wait"], tests=[("blocked", {"text": "stop here", "cause": "scope"})])

    def refused_tick(self, *args):
        return self.w.refused(*args)


class ScheduleTest(PassCase):
    def test_pass_syncs_then_claims(self):
        self.w.behave(branch=["wait"])
        self.w.add_task(1, stage="pr-review", pr=101)
        self.w.add_task(2, depends=[1])
        self.w.gh = {"101": "MERGED"}
        self.assertTrue(self.w.untouched(2))
        self.w.tick()
        self.assertEqual(self.w.task_state(1)["stage"], "merged")
        self.assertTrue(self.w.started(2), self.w.task_state(2))
        self.assertEqual([r.args[-2] for r in self.w.queue], ["2"])

    def test_two_tasks_overlap(self):
        self.w.agterm(cap=2)
        self.w.behave(branch=["wait"])
        for n in (1, 2, 3):
            self.w.add_task(n, stage="todo")
        self.w.tick()
        self.assertEqual(sorted(r.args[-2] for r in self.w.queue), ["1", "2"])
        self.assertTrue(self.w.active(1) and self.w.active(2), self.w.read())
        self.assertTrue(self.w.untouched(3), self.w.task_state(3))

    def test_core_path_one(self):
        self.w.configure(cap=3)  # the harness runtime is the core path: the cap is 1 whatever the setting says
        self.waits_then_stops()
        for n in (1, 2, 3):
            self.w.add_task(n)
        self.w.tick()
        self.assertEqual(len(self.w.queue), 1)
        self.assertTrue(self.w.active(1), self.w.read())
        self.assertTrue(self.w.untouched(2) and self.w.untouched(3), self.w.read())
        self.w.release(1)
        self.w.run_runners()
        self.assertTrue(self.w.started(2), self.w.task_state(2))
        self.assertEqual(self.w.step(1), "blocked")
        self.assertTrue(self.w.untouched(3), self.w.task_state(3))

    def test_task_refused_at_cap_by_live_model_coordinator(self):
        self.w.agterm(cap=1)
        self.w.add_task(1, stage="implementation")  # a model task: no tick runner, no claim
        run = self.w.feature / "tasks" / "1" / ".run"
        run.mkdir(parents=True, exist_ok=True)
        (run / "coordinator.pid").write_text(str(os.getpid()))  # a live process
        self.w.add_task(2)
        before = self.w.task_state(2)
        r = self.w.refused("--task", "2")
        self.assertIn("task 1", r.stderr)
        self.assertIn("1 of 1", r.stderr)
        self.assertEqual(self.w.task_state(2), before)
        (run / "coordinator.pid").unlink()  # the coordinator is gone: the slot is free
        self.w.behave(branch=["wait"])
        self.w.tick("--task", "2")
        self.assertTrue(self.w.started(2), self.w.task_state(2))

    def test_broken_task_does_not_stop_others(self):
        self.w.agterm(cap=2)
        self.w.behave(branch=["wait"])
        self.w.add_task(1)
        self.w.tick()
        self.assertTrue(self.w.started(1))
        run = self.w.run

        def unproven(argv, *args, **kwargs):
            if str(argv[0]).endswith("flowy-action") and argv[1] == "recover" and str(argv[-1]) == "1":
                return subprocess.CompletedProcess(argv, 1, "UNPROVEN\n", "")
            return run(argv, *args, **kwargs)

        self.w.run = unproven
        self.w.add_task(2)
        r = self.w.refused()  # exit 1: task 1 could not be recovered
        self.assertIn("task 1", r.stderr)
        self.assertIn("UNPROVEN", r.stderr)
        self.assertTrue(self.w.started(2), self.w.task_state(2))  # advanced and started all the same

    def test_lost_claim_next_fails_the_pass(self):
        self.w.add_task(2)
        rid = self.w.state("request", "start-task", json.dumps({"task": 2})).stdout.strip()
        run = self.w.run

        def busy(argv, *args, **kwargs):
            if str(argv[0]).endswith("flowy-state") and "claim-next" in [str(a) for a in argv]:
                return subprocess.CompletedProcess(argv, 2, "", "lock busy\n")
            return run(argv, *args, **kwargs)

        self.w.run = busy
        with mock.patch("time.sleep"):
            r = self.w.refused()
        self.assertIn("lock busy", r.stderr)
        request = next(x for x in self.w.read()["requests"] if x["id"] == rid)
        self.assertEqual(request["status"], "open")
        self.assertFalse(self.w.task_state(2).get("attempt"), self.w.task_state(2))

    def test_model_runner_starts_nothing(self):
        self.w.configure(runner=None)
        self.w.add_task(1)
        self.w.add_task(2)
        before = self.w.read()["tasks"]
        self.w.tick()
        self.assertEqual(self.w.read()["tasks"], before)
        self.assertEqual((self.w.specs, self.w.agents), ([], []))


class NeedsTest(PassCase):
    def budget(self, usd):
        self.w.state("init", "--title", "Demo", "--budget", str(usd))

    def cost(self, usd, task=1):
        folder = self.w.feature / "tasks" / str(task) / "cost"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "s1.json").write_text(json.dumps({"session_id": "s1", "step": "branch",
                                                    "models": {"claude-sonnet-5-5": {"usd": usd}}}))

    def dry_run(self):
        r = self.w.raw_state("claim-next", "--dry-run")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return json.loads(r.stdout)

    def closed_dependency(self):
        """Task 1 is closed, task 2 (todo) depends on it."""
        self.w.behave(branch=["wait"])
        self.w.add_task(1)
        self.close_task(1)
        self.w.add_task(2, depends=[1])

    def close_task(self, n):
        dry = self.w.state("close", "--task", str(n), "--dry-run").stdout.splitlines()[-1]
        self.assertTrue(dry.startswith("expect "), dry)
        self.w.state("close", "--task", str(n), "--expect", dry.split()[1])

    def over_budget(self, limit=60, cost=91):
        self.w.behave(branch=["wait"])
        self.w.add_task(2)
        self.budget(limit)
        self.cost(cost)

    def test_closed_dep_need(self):
        self.closed_dependency()
        self.w.tick()
        self.w.tick()
        found = self.w.needs("dep-")
        self.assertEqual([n["id"] for n in found], ["dep-2"], found)
        need = found[0]
        self.assertTrue(need.get("poll"), need)
        self.assertIn(DROP, need["options"])
        self.assertIn(CLOSE, need["options"])
        self.assertNotIn("answer", need)
        self.assertTrue(self.w.untouched(2), self.w.task_state(2))

    def test_drop_dependency_from_plan(self):
        self.w.behave(branch=["wait"])
        self.w.add_task(1)
        self.close_task(1)
        self.w.add_task(2)  # no `depends` in the state: the dependency stands in the plan's table only
        (self.w.feature / "1_plan.md").write_text(
            "# Plan\n\n## Tasks\n\n| # | Title | Depends | Base | Review | Branch |\n|---|---|---|---|---|---|\n"
            "| 1 | One | - | main | standard | b1 |\n| 2 | Two | 1 | main | standard | b2 |\n")
        self.w.tick()
        self.assertTrue(self.w.untouched(2), self.w.task_state(2))
        self.assertIsNotNone(self.w.need("dep-2"))
        self.w.state("answer", "dep-2", DROP)
        self.w.tick()
        self.assertEqual(self.w.task_state(2).get("depends"), [], self.w.task_state(2))
        self.assertTrue(self.w.started(2), self.w.task_state(2))
        self.assertIsNone(self.w.need("dep-2"))

    def test_close_dependent(self):
        self.closed_dependency()
        self.w.tick()
        self.w.state("answer", "dep-2", CLOSE)
        self.w.tick()
        task = self.w.task_state(2)
        self.assertEqual(task["stage"], "closed", task)  # the dry run's hash was the expected one
        self.assertIsNone(self.w.need("dep-2"))
        self.assertTrue(self.w.untouched(2) or not task.get("flow"), task)

    def test_dep_need_raised_once_is_not_planned_again(self):
        self.closed_dependency()
        self.assertEqual(self.dry_run()["needs"], ["dep-2"])
        self.w.tick()
        self.assertIsNotNone(self.w.need("dep-2"))
        self.assertEqual(self.dry_run()["needs"], [])  # open and unanswered: no work

    def test_close_items_emitted_without_a_task_to_start(self):
        self.closed_dependency()
        self.w.tick()
        self.assertIsNotNone(self.w.need("dep-2"))
        self.close_task(2)  # the dependent is closed by hand: no task is left for the tick
        self.assertEqual(self.dry_run()["needs"], ["dep-2"])
        self.w.tick()
        self.assertIsNone(self.w.need("dep-2"), self.w.needs())

    def test_running_dependent_goes_on(self):
        self.w.behave(branch=["wait"])
        self.w.add_task(1)
        self.close_task(1)
        self.w.add_task(2)
        self.w.tick()
        self.assertTrue(self.w.started(2), self.w.task_state(2))
        self.w.state("task", "2", "depends=1")  # the dependency of a running task is closed
        self.w.add_task(3)
        self.w.tick()
        self.assertTrue(self.w.active(2), self.w.task_state(2))
        self.assertEqual(self.w.needs("dep-"), [])
        self.assertEqual(self.w.task_state(3)["stage"], "todo")  # task 2 keeps its slot (cap 1)
        self.assertEqual(len(self.w.queue), 1)

    def test_model_task_dep_need_is_untouched(self):
        self.w.behave(branch=["wait"])
        self.w.add_task(1)
        self.close_task(1)
        self.w.add_task(2, depends=[1])
        self.w.state("task", "1", "runner=model")
        self.w.state("task", "2", "runner=model")
        self.w.state("need", "dep-2", "The orchestrator needs an answer.", "--option", "go on", "--option", "stop")
        for answered in (False, True):
            if answered:
                self.w.state("answer", "dep-2", "go on")
            before = self.w.read()
            self.assertEqual(self.dry_run(), {"picks": [], "requests": [], "needs": []})
            self.w.tick()
            self.assertEqual(self.w.read()["needs"], before["needs"])
            self.assertEqual(self.w.read()["tasks"], before["tasks"])

    def test_over_budget_no_auto_pick(self):
        self.w.agterm(cap=2)
        self.w.behave(branch=["wait"])
        self.w.add_task(1)  # ready
        self.w.add_task(2)  # has a start request
        self.budget(60)
        self.cost(91, task=3)
        self.w.state("request", "start-task", json.dumps({"task": 2}))
        r = self.w.raw_state("claim-next")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([p["task"] for p in json.loads(r.stdout)], [2], r.stdout)

    def test_raise_budget_resumes(self):
        self.over_budget()
        self.w.tick()
        self.w.state("answer", "budget", RAISE92)
        self.w.tick()
        self.assertEqual(self.w.read()["budget_usd"], 92)
        self.assertIsNone(self.w.need("budget"), self.w.needs())
        self.assertTrue(self.w.started(2), self.w.task_state(2))

    def test_unreadable_cost_stops(self):
        self.w.behave(branch=["wait"])
        self.w.add_task(2)
        self.budget(60)
        folder = self.w.feature / "tasks" / "2" / "cost"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "bad.json").write_text("{garbage")
        self.w.tick()
        self.assertTrue(self.w.untouched(2), self.w.task_state(2))
        need = self.w.need("budget")
        self.assertIsNotNone(need, self.w.needs())
        self.assertIn("unreadable", need["text"].lower())

    def test_budget_none_clears(self):
        self.w.behave(branch=["wait"])
        self.w.add_task(2)
        self.budget(60)
        self.cost(91)
        self.w.state("init", "--title", "Demo", "--budget", "none")
        self.assertIsNone(self.w.read()["budget_usd"])
        r = self.w.raw_state("claim-next")
        self.assertEqual([p["task"] for p in json.loads(r.stdout)], [2], r.stdout)  # no stop
        self.budget(60)
        bad = self.w.raw_state("init", "--title", "Demo", "--budget", "x")
        self.assertNotEqual(bad.returncode, 0)
        self.assertEqual(self.w.read()["budget_usd"], 60)

    def test_dry_run_reports_budget_need(self):
        self.over_budget()
        self.assertEqual(self.dry_run()["needs"], ["budget"])
        self.assertEqual(self.dry_run()["picks"], [])
        self.w.tick()
        self.assertIsNotNone(self.w.need("budget"))
        self.assertEqual(self.dry_run()["needs"], [])

    def test_task_option_starts_over_budget(self):
        self.w.behave(branch=["wait"])
        self.w.add_task(1)
        self.budget(60)
        self.cost(91, task=3)
        self.w.tick("--task", "1")
        self.assertTrue(self.w.started(1), self.w.task_state(1))


class RequestTest(PassCase):
    def request(self, kind, **payload):
        return self.w.state("request", kind, json.dumps(payload)).stdout.strip()

    def status(self, rid):
        return next(r for r in self.w.read()["requests"] if r["id"] == rid)["status"]

    def plan(self, n):
        return (self.w.feature / "tasks" / str(n) / "0_plan.md").read_text()

    def plan_hash(self, n):
        return hashlib.sha256((self.w.feature / "tasks" / str(n) / "0_plan.md").read_bytes()).hexdigest()

    def stopped_task(self, n):
        """Task n with a started flow that stopped (blocked)."""
        self.waits_then_stops()
        self.w.add_task(n)
        self.w.tick()
        self.w.release(n)
        self.w.run_runners()
        self.assertEqual((self.w.task_state(n)["stage"], self.w.task_state(n).get("attempt")), ("blocked", 1))
        self.w.released.clear()

    def held_claim(self, n):
        """An action folder of task n whose claim lock is held."""
        folder = self.w.feature / "tasks" / str(n) / ".run" / "actions" / "x"
        folder.mkdir(parents=True)
        (folder / "claim.json").write_text("{}")
        held = open(folder / "claim.json")
        self.addCleanup(held.close)
        fcntl.flock(held, fcntl.LOCK_EX)

    def foreign_world(self):
        """Task 3 `todo` with an open start-task request, on a feature taken from another device."""
        self.w.todo()
        rid = self.request("start-task", task=3)
        (self.w.feature / "state.local.json").unlink()
        self.assertTrue(flowy_statefile.is_foreign(self.w.feature))
        return rid

    def test_foreign_feature_starts_nothing(self):
        rid = self.foreign_world()
        line = flowy_statefile.adopt_line(self.w.feature)
        before = self.w.snapshot()
        with self.subTest("plain tick"):
            r = self.w.call()
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(r.stderr.strip().splitlines(), [f"flowy-tick: {line}"])
        for args in (("--task", "3"), ("--pr-round", "3")):
            with self.subTest(args=args):
                r = self.w.call(*args)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(line, r.stderr)
        self.assertEqual(self.w.snapshot(), before)
        self.assertEqual(self.w.claims(), [])
        self.assertEqual(self.w.queue, [])
        self.assertEqual(self.w.events("flow-start"), [])
        self.assertTrue(self.w.untouched(3), self.w.task_state(3))
        self.assertEqual(self.status(rid), "open")
        with self.subTest("--wait stays observational"):
            with mock.patch.dict(self.w.env, {"FLOWY_WAIT": "0"}), mock.patch("time.sleep"):
                r = self.w.call("--wait")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn(line, r.stderr)

    def test_foreign_positive_wait_is_observational(self):
        self.foreign_world()
        line = flowy_statefile.adopt_line(self.w.feature)
        before = self.w.snapshot()
        for args in (("--wait",), ("--wait", "3")):
            with self.subTest(args=args), mock.patch.dict(self.w.env, {"FLOWY_WAIT": "5"}), mock.patch("time.sleep"):
                r = self.w.call(*args)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn(line, r.stderr)
        self.assertEqual(self.w.snapshot(), before)
        self.assertEqual(self.w.claims(), [])

    def test_foreign_claim_refused(self):
        self.foreign_world()
        import flowy_actions
        held = flowy_actions.claim(self.w.feature, "3", "a1")
        self.assertEqual(held, flowy_statefile.adopt_line(self.w.feature))
        self.assertEqual(self.w.claims(), [])

    def test_adopted_todo_task_starts(self):
        self.foreign_world()
        with mock.patch.dict(os.environ, {"HOME": str(self.w.t)}):
            flowy_statefile.adopt(self.w.feature)
            self.assertFalse(flowy_statefile.is_foreign(self.w.feature))
        self.w.behave(branch=["wait"])
        self.w.tick()
        task = self.w.task_state(3)
        self.assertEqual((task.get("attempt"), task.get("runner")), (1, "tick"), task)
        self.assertEqual(self.w.flow()["open"][0]["kind"], "branch", self.w.flow())


    def test_start_text_added_once(self):
        self.waits_then_stops()
        self.w.add_task(2)
        rid = self.request("start-task", task=2, text=TEXT)
        self.w.kill_at("hashed")  # the text and the hash are stored, the flow is not started
        self.assertEqual(self.plan(2).count(TEXT), 1)
        self.assertEqual(self.w.task_state(2).get("plan_hash"), self.plan_hash(2))
        self.assertFalse(self.w.task_state(2).get("flow"), self.w.task_state(2))
        self.w.tick()
        self.assertEqual(self.plan(2).count(TEXT), 1)
        self.assertEqual(self.plan(2).count("Developer note"), 1)
        self.assertEqual(self.w.task_state(2).get("plan_hash"), self.plan_hash(2))
        self.assertEqual(self.w.task_state(2).get("attempt"), 1)
        self.assertEqual(self.status(rid), "done")

    def test_retry_with_text_hashes_the_plan(self):
        self.stopped_task(2)
        rid = self.request("start-task", task=2, text=TEXT)
        self.w.tick()
        self.assertEqual(self.w.task_state(2).get("attempt"), 2, self.w.task_state(2))
        self.assertEqual(self.plan(2).count(TEXT), 1)
        self.assertEqual(self.w.task_state(2).get("plan_hash"), self.plan_hash(2))
        self.assertEqual(self.status(rid), "done")

    def test_task_need_done(self):
        self.stopped_task(2)
        self.w.state("need", "task-2", "blocked: look at it")
        self.w.state("need", "other", "stays")
        rid = self.request("retry", task=2)
        self.w.tick()
        ids = [n["id"] for n in self.w.needs()]
        self.assertEqual([i for i in ids if i in ("task-2", "other")], ["other"])
        self.assertEqual(self.w.task_state(2).get("attempt"), 2)  # continued, not restarted
        self.assertEqual(self.status(rid), "done")
        self.assertNotIn("Developer note", self.plan(2))  # a retry carries no text

    def test_start_request_closes_task_need(self):
        self.waits_then_stops()
        self.w.add_task(2)
        self.w.state("need", "task-2", "start it")
        rid = self.request("start-task", task=2)
        self.w.tick()
        self.assertEqual(self.w.task_state(2).get("attempt"), 1, self.w.task_state(2))
        self.assertIsNone(self.w.need("task-2"))
        self.assertEqual(self.status(rid), "done")

    def test_refused_continue_keeps_task_need(self):
        self.stopped_task(2)
        self.w.state("need", "task-2", "blocked: look at it")
        rid = self.request("retry", task=2)
        attempt = self.w.task_state(2).get("attempt")
        late = {"v": "1.1", "id": "late-1", "feature": "demo", "task": "2", "attempt": attempt, "type": "blocked",
                "producer": {"role": "script"}, "ts": "2026-12-19T10:00:00", "action": f"t2-a{attempt}-late",
                "data": {"text": "late"}}

        def arrive():  # after recover and decide, before the start
            with open(self.w.feature / "events.jsonl", "a") as log:
                log.write(json.dumps(late) + "\n")

        self.w.hooks["hashed"] = arrive
        self.w.call()
        task = self.w.task_state(2)
        self.assertTrue(task.get("note", "").startswith("start refused: "), task)
        self.assertEqual(self.status(rid), "done")
        self.assertEqual(task.get("attempt"), attempt, task)
        self.assertIsNotNone(self.w.need("task-2"))

    def test_refused_start_keeps_task_need(self):
        self.waits_then_stops()
        self.w.add_task(2)
        self.w.state("need", "task-2", "start it")
        self.held_claim(2)
        rid = self.request("start-task", task=2)
        self.w.tick()
        task = self.w.task_state(2)
        self.assertTrue(task.get("note", "").startswith("start refused: "), task)
        self.assertEqual(self.status(rid), "done")
        self.assertFalse(task.get("attempt"), task)
        self.assertIsNotNone(self.w.need("task-2"))

    def test_start_after_dead_agent_continues(self):
        self.w = World(self, flow=True)  # task 3 has a started flow with one open action
        self.w.configure()
        state = self.w.read()
        (action,) = state["tasks"]["3"]["flow"]["open"]
        state["tasks"]["3"]["flow"]["retries"] = {action["kind"]: 1}  # the one relaunch of the step is used
        state["tasks"]["3"]["runner"] = "tick"  # flow-start records no runner; a tick task has one
        write_state(self.w.feature, state, home=self.w.t)
        folder = self.w.feature / "tasks" / "3" / ".run" / "actions" / action["id"]
        folder.mkdir(parents=True)
        (folder / "claim.json").write_text(json.dumps({"task": "3", "attempt": 1, "action": action["id"]}))
        rid = self.request("start-task", task=3)
        seen = next(r for r in self.w.read()["requests"] if r["id"] == rid)["payload"]["seen"]
        self.assertEqual(seen.get("dead"), [action["id"]])
        self.w.post("agent-exited", {"code": 143})  # what `repair` records for the dead agent
        self.w.tick()
        task = self.w.task_state(3)
        self.assertEqual(task.get("attempt"), 2, task)
        self.assertNotEqual(task.get("stage"), "failed", task)
        request = next(r for r in self.w.read()["requests"] if r["id"] == rid)
        self.assertEqual(request["status"], "done")
        self.assertNotIn("closed", request)

    def test_task_with_open_request_runs_the_pass(self):
        self.w.agterm(cap=5)
        self.stopped_task(3)
        self.w.behave(branch=["wait"], tests=[("blocked", {"text": "stop here", "cause": "scope"}), "wait"])
        # attempt 2 waits at `tests`: the flow stays running
        with self.subTest("retry continues"):
            rid = self.request("retry", task=3)
            self.w.tick("--task", "3")
            self.assertEqual(self.status(rid), "done")
            self.assertEqual(self.w.task_state(3).get("attempt"), 2, self.w.task_state(3))
        with self.subTest("start for a running task"):
            rid = self.request("start-task", task=3)
            r = self.w.refused("--task", "3")
            step = self.w.step(3)
            self.assertIn(f"task 3: request {rid} was closed: already running (step {step})", r.stderr)
            self.assertEqual(self.status(rid), "done")
            self.assertEqual(self.w.task_state(3).get("attempt"), 2)
        with self.subTest("refused start"):
            self.w.add_task(4)
            self.held_claim(4)
            rid = self.request("start-task", task=4)
            r = self.w.refused("--task", "4")
            self.assertIn("task 4: start refused: ", r.stderr)
            self.assertEqual(self.status(rid), "done")
            self.assertFalse(self.w.task_state(4).get("attempt"), self.w.task_state(4))
        with self.subTest("queued behind a dependency"):
            self.w.add_task(5, stage="pr-review")
            self.w.add_task(6, depends=(5,))
            rid = self.request("start-task", task=6)
            r = self.w.refused("--task", "6")
            self.assertIn(f"task 6: request {rid} is queued: ", r.stderr)
            self.assertNotIn("queued: task 6", r.stderr)  # the task is named once
            self.assertTrue(r.stderr.strip().endswith(f"task 6: request {rid} is queued: waits for task 5"),
                            r.stderr)  # the stored `waiting`
            self.assertEqual(self.status(rid), "open")
            self.assertFalse(self.w.task_state(6).get("attempt"), self.w.task_state(6))
        with self.subTest("the pass fails"):
            self.w.configure(cap="not-a-number")
            self.w.add_task(7)
            rid = self.request("start-task", task=7)
            r = self.w.refused("--task", "7")
            self.assertTrue(r.stderr.strip(), "the pass's error line")
            self.assertNotIn("not implemented", r.stderr)
            self.assertEqual(self.status(rid), "open")
            self.assertFalse(self.w.task_state(7).get("attempt"), self.w.task_state(7))

    def test_task_start_reports_a_request_closed_by_an_automatic_claim(self):
        self.w.agterm(cap=5)
        self.w.behave(branch=["wait"])
        self.w.add_task(8)
        path = self.w.feature / "state.json"
        data = read_state(self.w.feature)
        data["tasks"]["8"]["run"] = {"attempt": 1, "request": None}  # a claim that survived a crashed tick
        write_state(self.w.feature, data, home=self.w.t)
        rid = self.request("start-task", task=8, text=TEXT)
        r = self.w.refused("--task", "8")
        self.assertIn(f"task 8: request {rid} was closed: another start of the task is under way", r.stderr)
        self.assertEqual(self.w.task_state(8).get("attempt"), 1)  # the automatic pick did start the task

    def test_killed_at_each_point_starts_once(self):
        for point, stop in (("claimed", False), ("hashed", False), ("started", False), ("unlock", False),
                            ("unlock", True)):
            with self.subTest(point=point, stop=stop):
                self.fresh()
                self.waits_then_stops()
                self.w.add_task(2)
                rid = self.request("start-task", task=2, text=TEXT)
                self.w.kill_at(point)
                if stop:  # the flow stopped before the next pass
                    self.w.release(2)
                    self.w.run_runners()
                self.w.tick()
                self.w.release(2)
                self.w.run_runners()
                self.w.tick()
                task = self.w.task_state(2)
                self.assertEqual(task.get("attempt"), 1, task)
                self.assertEqual(self.w.agents_of(2).count("branch"), 1, self.w.agents_of(2))
                self.assertEqual(self.status(rid), "done")
                self.assertEqual(self.plan(2).count(TEXT), 1)
                self.assertEqual(task.get("plan_hash"), self.plan_hash(2))


if __name__ == "__main__":
    unittest.main()
