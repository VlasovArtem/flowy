"""`flowy-tick`: the flow, its stages and its refusals, with runners and agents simulated (tests.tick_world).

The real processes, signals and locks between processes stay in test_flowy_tick."""
import fcntl
import hashlib
import json
import subprocess
import unittest

from tests.tick_world import CONFIG, World, flowy_events

FINDING = {"id": "f1", "severity": "major", "text": "bug"}
HAPPY = ["branch", "tests", "red", "commit-tests", "implement", "generate", "check", "gate", "commit", "review",
         "ship", "ci", "final"]


class TickFlowTest(unittest.TestCase):
    def setUp(self):
        self.w = World(self)

    def refused_unchanged(self, *args, says=()):
        before = self.w.snapshot()
        r = self.w.refused(*args)
        self.assertNotIn("not implemented", r.stderr)
        for text in says:
            self.assertIn(text, r.stderr)
        self.assertEqual(self.w.snapshot(), before)
        self.assertEqual(self.w.claims(), [])
        return r

    def final_rows(self):
        rows = [json.loads(line) for line in self.w.state("events").stdout.splitlines()]
        return [row for row in rows if row["id"].startswith("flow-")]

    def test_one_call_reaches_done(self):
        self.w.tick()
        self.assertEqual(self.w.flow()["step"], "done", self.w.task_state())
        self.assertEqual(self.w.agents, HAPPY)

    def test_stage_mapping(self):
        self.w.behave(review=[("review-done", {"findings": [FINDING]})], ci=[("ci-failed", {"text": "boom"}), None])
        self.w.tick()
        self.assertEqual(self.w.flow()["step"], "done", self.w.task_state())
        first_ship = [kind for kind, _ in self.w.stages].index("ship")
        before, after = self.w.stages[:first_ship], self.w.stages[first_ship + 1:]
        for kind, stage in before[1:]:
            want = "ai-review" if kind in ("review", "verify") else "implementation"
            self.assertEqual(stage, want, (kind, self.w.stages))
        self.assertEqual([k for k, _ in before if k in ("verify", "fix")], ["verify", "fix"])
        self.assertIn("fix", [k for k, _ in after])
        self.assertEqual({stage for _, stage in after}, {"pr-review"}, self.w.stages)

    def test_agent_exit_retries_then_fails(self):
        self.w.behave(branch=["none"])
        self.w.tick()
        self.assertEqual(self.w.flow()["step"], "failed")
        self.assertEqual(self.w.agents, ["branch", "branch"])
        self.assertEqual(len(self.w.events("agent-exited")), 2)
        self.assertEqual(self.w.task_state()["stage"], "failed")
        self.assertIn("retry limit", self.w.task_state()["note"])

    def test_pass_is_idempotent(self):
        self.w.behave(branch=["wait"])
        self.w.tick()
        before = self.w.snapshot()
        specs, queued = list(self.w.specs), list(self.w.queue)
        self.w.tick()
        self.w.tick()
        self.assertEqual(self.w.snapshot(), before)
        self.assertEqual((self.w.specs, self.w.queue, len(queued)), (specs, queued, 1))

    def test_closed_task_no_action(self):
        self.w.behave(branch=["wait"])
        self.w.tick()
        self.w.set_task(stage="closed")
        self.w.release()
        self.w.run_runners()
        self.w.tick()
        self.assertEqual((len(self.w.specs), self.w.queue), (1, []))
        self.assertEqual(self.w.task_state()["stage"], "closed")

    def test_start_records_runner_and_launches(self):
        self.w.todo()
        self.w.behave(branch=["wait"])
        self.w.tick("--task", "3")
        task = self.w.task_state()
        plan_hash = hashlib.sha256((self.w.task / "0_plan.md").read_bytes()).hexdigest()
        self.assertEqual((task["runner"], task["attempt"], task["plan_hash"]), ("tick", 1, plan_hash))
        config = task["flow"]["config"]
        self.assertEqual((config["timeout"], config["max_actions"], config["level"]), (3600, 48, "standard"))
        self.assertEqual(config["max_fixes"], 3)
        self.assertEqual(config["checks"], ["lint", "build", "unit"])
        self.assertEqual(config["reviewers"][0], "reviewer")
        self.assertIn("already running", self.w.refused("--task", "3").stderr)
        self.assertEqual((self.w.task_state()["attempt"], len(self.w.queue)), (1, 1))
        self.w.release()
        self.w.run_runners()
        self.assertEqual(self.w.flow()["step"], "done", self.w.task_state())
        self.assertIn("runner=model", self.w.refused("--task", "3").stderr)
        self.assertEqual(self.w.task_state()["attempt"], 1)

    def test_runner_values(self):
        for runner, named in ((None, "model"), ("model", "model"), ("bogus", "bogus")):
            with self.subTest(runner):
                self.w = World(self)
                self.w.todo(runner=runner)
                self.refused_unchanged("--task", "3", says=("engine", named))
                if runner == "bogus":
                    self.assertIn("allowed values: model, tick", self.w.refused("--task", "3").stderr)

    def test_invalid_engine_fails_the_plain_tick_and_the_any_wait(self):
        self.w.todo(runner="bogus")
        before = self.w.snapshot()
        r = self.w.refused()
        self.assertIn("bogus", r.stderr)
        self.assertEqual((self.w.snapshot(), self.w.claims()), (before, []))
        r = self.w.raw_state("wait", "--any", "--timeout", "1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("bogus", r.stderr)

    def test_legacy_planning_runner_starts_with_one_warning(self):
        warning = "planning.runner is deprecated, use engine"
        for args in ((), ("--task", "3")):
            with self.subTest(args):
                self.w = World(self)
                self.w.todo(legacy=True)
                self.w.behave(branch=["wait"])
                r = self.w.tick(*args)
                self.assertEqual(r.stderr.count(warning), 1, r.stderr)
                if args:
                    self.assertEqual((self.w.task_state()["runner"], len(self.w.queue)), ("tick", 1))

    def test_runner_ownership(self):
        self.w.set_task(runner="tick")
        for step in ("branch", "waiting"):
            with self.subTest(step):
                self.w.set_task(flow={**self.w.flow(), "step": step})
                for args in (("attempt", "3"), ("task", "3", "runner=model")):
                    before = self.w.snapshot()
                    r = self.w.raw_state(*args)
                    self.assertNotEqual(r.returncode, 0, (args, r.stdout))
                    self.assertEqual(self.w.snapshot(), before, args)
        self.w.set_task(flow={**self.w.flow(), "step": "branch"})
        self.w.post("blocked", {"text": "no access", "cause": "scope"})
        self.w.state("decide", "3")
        self.assertEqual(self.w.flow()["step"], "blocked")
        self.assertNotEqual(self.w.raw_state("attempt", "3").returncode, 0)  # still a tick task
        self.assertNotEqual(self.w.raw_state("task", "3", "runner=bogus").returncode, 0)
        self.w.state("task", "3", "runner=model")
        self.w.state("attempt", "3")
        self.assertEqual((self.w.task_state()["runner"], self.w.task_state()["attempt"]), ("model", 2))

    def test_refused_task_runs_the_handed_over_pass(self):
        self.w.todo()
        self.w.behave(branch=["wait"])
        self.w.tick("--task", "3")
        event_id = self.w.post("branch-ready", {})
        (self.w.feature / ".run" / "tick.again").touch()  # as a caller that found the lock busy
        self.w.behave(tests=["wait"])
        self.assertIn("already running", self.w.refused("--task", "3").stderr)
        self.assertIn(event_id, self.w.task_state()["handled"])
        self.assertFalse((self.w.feature / ".run" / "tick.again").exists())

    def test_busy_lock_sets_again(self):
        self.w.behave(tests=["wait"])
        event_id = self.w.post("branch-ready", {})
        (self.w.feature / ".run").mkdir(exist_ok=True)
        again = self.w.feature / ".run" / "tick.again"
        with open(self.w.feature / ".run" / "tick.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.w.tick()
            self.assertTrue(again.exists())
            self.assertNotIn(event_id, self.w.task_state().get("handled", []))
            self.assertEqual(self.w.specs, [])
        self.w.tick()
        self.assertIn(event_id, self.w.task_state()["handled"])
        self.assertFalse(again.exists())

    def test_continue_writes_the_plan_hash_first(self):
        self.w.todo()
        self.w.behave(branch=[("blocked", {"text": "no access", "cause": "scope"})])
        self.w.tick("--task", "3")
        self.assertEqual(self.w.flow()["step"], "blocked")
        run = self.w.run

        def refuse_plan_hash(argv, *args, **kwargs):
            if any("plan_hash=" in str(a) for a in argv):
                return subprocess.CompletedProcess(argv, 2, "", "no\n")
            return run(argv, *args, **kwargs)

        self.w.run = refuse_plan_hash
        self.w.refused("--task", "3")
        self.assertEqual((self.w.flow()["step"], self.w.task_state()["attempt"]), ("blocked", 1))

    def test_one_final_row(self):
        self.w.set_task(runner="tick")
        self.assertEqual(self.final_rows(), [])
        self.w.tick()
        (row,) = self.final_rows()
        attempt = self.w.task_state()["attempt"]
        self.assertEqual((row["id"], row["task"], row["attempt"], row["type"], row["status"]),
                         (f"flow-3-{attempt}", "3", attempt, "done", "new"))
        self.assertEqual(row["data"]["pr"], 7)
        self.assertIn("text", row["data"])
        self.w.state("event-done", row["id"])
        self.assertEqual(self.final_rows(), [])
        shown = [json.loads(line) for line in self.w.state("events", "--all").stdout.splitlines()]
        self.assertEqual([(r["id"], r["status"]) for r in shown if r["id"].startswith("flow-")],
                         [(row["id"], "handled")])
        with self.subTest("a blocked task moved to model"):
            self.w = World(self)
            self.w.set_task(runner="tick")
            self.w.post("blocked", {"text": "no access", "cause": "scope"})
            self.w.state("decide", "3")
            (row,) = self.final_rows()
            self.assertEqual((row["id"], row["type"]), ("flow-3-1", "blocked"))
            self.assertIn("no access", row["data"]["text"])
            self.w.state("task", "3", "runner=model")
            self.w.state("attempt", "3")
            self.assertEqual(self.final_rows(), [])

    def test_question_need_and_answer(self):
        self.w.set_task(runner="tick")
        self.w.behave(tests=[("question", {"k": 1, "text": "which one?"}), ("question", {"k": 2, "text": "and then?"}),
                             None], decider=[("decided", {"decision": "ask"})])
        self.w.tick()
        seen = []
        for k, answer in ((1, "use A"), (2, "then B")):
            self.assertEqual(self.w.flow()["step"], "waiting")
            (need,) = self.w.read()["needs"]
            self.assertEqual((need["id"], need["task"], need.get("reply")), (f"tq-3-{k}", "3", "board"))
            self.assertIs(need.get("poll"), True)
            self.assertIn("which one?" if k == 1 else "and then?", need["text"])
            self.w.tick()  # one need per continuation
            self.assertEqual([n["id"] for n in self.w.read()["needs"]], [f"tq-3-{k}"])
            continuation = self.w.flow()["continuation"]["id"]
            seen.append((flowy_events.action_event_id("3", 1, continuation, "answered"), answer))
            self.w.state("answer", f"tq-3-{k}", answer)
            self.w.tick()
            self.assertNotIn(f"tq-3-{k}", [n["id"] for n in self.w.read()["needs"]])
            self.assertIn(seen[-1][0], [e["id"] for e in self.w.events("answered")])
        self.assertEqual(self.w.flow()["step"], "done", self.w.task_state())
        self.assertEqual(self.w.read()["needs"], [])
        self.assertEqual([(e["id"], e["data"]["answer"]) for e in self.w.events("answered")], seen)
        self.assertEqual(self.w.agents.count("tests"), 3)

    def test_action_agent_refused(self):
        self.w.state("need", "q1", "which?", "--task", "3")
        config = json.dumps(CONFIG)
        for args in (("answer", "q1", "A"), ("flow-start", "3", "--config", config), ("flow-continue", "3"),
                     ("decide", "3"), ("done", "q1"), ("need", "q2", "other?"), ("task", "3", "note=x"),
                     ("wait", "q1", "--timeout", "1"), ("claim-next",), ("claim-refuse", "3", "x"),
                     ("request", "start-task", '{"task": 3}'), ("request-done", "r1"), ("sync",), ("3", "sync"),
                     ("event", "--done", "q1", "{}")):
            with self.subTest(args[0]):
                before = self.w.snapshot()
                r = self.w.raw_state(*args, FLOWY_RESULT=str(self.w.t / "result.json"))
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("FLOWY_RESULT", r.stderr)
                self.assertEqual(self.w.snapshot(), before)
        self.w.state("answer", "q1", "A")  # without the variable nothing is refused

    def test_recover_failure_exits_1(self):
        self.w.behave(branch=["wait"])
        run = self.w.run

        def unproven(argv, *args, **kwargs):
            if str(argv[0]).endswith("flowy-action") and argv[1] == "recover":
                return subprocess.CompletedProcess(argv, 1, "UNPROVEN\n", "")
            return run(argv, *args, **kwargs)

        self.w.run = unproven
        self.assertIn("UNPROVEN", self.w.refused().stderr)
        self.assertEqual(len(self.w.queue), 1)

    def test_finished_feature_is_refused(self):
        path = self.w.feature / "state.json"
        for stage in ("released", "closed"):
            with self.subTest(stage):
                state = self.w.read()
                state["stage"] = stage
                path.write_text(json.dumps(state))
                before = path.read_bytes()
                self.assertIn(stage, self.w.refused().stderr)
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(self.w.specs, [])

    def test_launches_without_claim_are_bounded(self):
        for _ in range(3):
            self.w.tick(drain=False)
            self.w.live.clear()  # the runner died before its claim
        self.w.tick(drain=False)
        self.assertEqual(len(self.w.queue), 3)
        (event,) = self.w.events("blocked")
        self.assertIn("without claiming", event["data"]["text"])
        self.assertEqual(self.w.flow()["step"], "blocked")


if __name__ == "__main__":
    unittest.main()
