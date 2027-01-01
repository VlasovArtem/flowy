"""`flowy-tick`: the flow, its stages and its refusals, with runners and agents simulated (tests.tick_world).

The real processes, signals and locks between processes stay in test_flowy_tick."""
import fcntl
import hashlib
import json
import subprocess
import sys
import unittest

from tests.tick_world import CONFIG, PLAN, World, flowy_events
from tests.state_helper import write_state

import flowy_scope  # noqa: E402 (tests.tick_world puts bin on sys.path)

FINDING = {"id": "f1", "severity": "major", "text": "bug"}
UNSHIPPED = ("task 3: its work was not shipped from the other device: "
             "ship the task on the other device, or close it and add it again")
HAPPY = ["branch", "tests", "red", "commit-tests", "implement", "generate", "check", "gate", "commit", "review",
         "ship", "ci", "final"]


class TickFlowTest(unittest.TestCase):
    def setUp(self):
        self.w = World(self)

    def refused_unchanged(self, *args, says=()):
        before = self.w.snapshot()
        claims_before = self.w.claims()
        r = self.w.refused(*args)
        self.assertNotIn("not implemented", r.stderr)
        for text in says:
            self.assertIn(text, r.stderr)
        self.assertEqual(self.w.snapshot(), before)
        self.assertEqual(self.w.claims(), claims_before)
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
        self.assertEqual((config["timeout"], config["max_actions"], config["level"]), (3600, 70, "standard"))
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
        """The tick and `wait --any` run from the engine stored in state.json; a bad workspace value fails nothing."""
        self.w.todo(runner="bogus")
        self.w.store_engine("tick")
        self.w.behave(branch=["wait"])
        self.assertEqual(self.w.read()["engine"], "tick")
        r = self.w.tick("--task", "3")
        self.assertNotIn("bogus", r.stderr)
        self.assertEqual((self.w.task_state()["runner"], len(self.w.queue)), ("tick", 1))
        r = self.w.raw_state("wait", "--any", "--timeout", "1")
        self.assertEqual(r.returncode, 124, r.stdout + r.stderr)
        self.assertNotIn("bogus", r.stderr)

    def test_legacy_planning_runner_starts_with_one_warning(self):
        warning = "planning.runner is deprecated, use engine"
        for args in ((), ("--task", "3")):
            with self.subTest(args):
                self.w = World(self)
                self.w.todo(legacy=True)
                self.assertEqual(self.w.read()["engine"], "tick")
                self.w.behave(branch=["wait"])
                r = self.w.tick(*args)
                self.assertEqual(r.stderr.count(warning), 0, r.stderr)  # the tick reads no setting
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

    def stopped_after_ship(self):
        self.w.todo()
        self.w.behave(ci=[("blocked", {"text": "no access", "cause": "scope"}), None])
        self.w.tick("--task", "3")
        self.assertEqual(self.w.flow()["step"], "blocked", self.w.task_state())
        self.assertIn("shipped", [e["type"] for e in self.w.events()])
        self.w.adopt_without_worktree()

    def test_continue_ensures_worktree_first(self):
        self.stopped_after_ship()
        before = self.w.task_state()["attempt"]
        self.w.log_calls.clear()
        self.w.tick("--task", "3")
        kinds = [(k, a) for k, a in self.w.log_calls if k == "task-step" or "flow-continue" in a]
        self.assertEqual(len(self.w.task_steps), 1)
        argv = self.w.task_steps[0]
        self.assertEqual(argv[-4:], ["worktree", "--task-dir", str(self.w.task), "--continue"])
        self.assertEqual([k for k, _ in kinds], ["task-step", "state"])
        self.assertEqual(self.w.task_state()["attempt"], before + 1)
        self.assertEqual(self.w.agents_of(3).count("ship"), 1)
        self.assertEqual(self.w.agents_of(3).count("ci"), 2)
        self.assertEqual(self.w.flow()["step"], "done", self.w.task_state())

    def test_continue_refused_when_worktree_cannot_be_made(self):
        self.stopped_after_ship()
        self.w.continue_answer = (1, f"WORKTREE-BLOCKED {UNSHIPPED}\n", UNSHIPPED + "\n")
        before = self.w.task_state()
        self.w.log_calls.clear()
        r = self.refused_unchanged("--task", "3", says=(UNSHIPPED,))
        self.assertEqual(len(self.w.task_steps), 1)
        self.assertFalse([a for _, a in self.w.log_calls if "flow-continue" in a])
        self.assertEqual(self.w.task_state(), before)
        self.assertEqual(r.returncode, 1)

    def test_runner_makes_missing_worktree_before_the_action(self):
        self.w.behave(implement=["wait"])
        self.w.tick()
        self.assertTrue(self.w.queue)
        self.w.adopt_without_worktree()
        self.w.release()
        self.w.log_calls.clear()
        self.w.run_runners()
        order = [k for k, a in self.w.log_calls if k in ("task-step", "action")]
        self.assertEqual(order[:2], ["task-step", "action"])
        with self.subTest("refused"):
            self.w = World(self)
            self.w.behave(implement=["wait"])
            self.w.tick()
            self.w.adopt_without_worktree()
            self.w.continue_answer = (1, f"WORKTREE-BLOCKED {UNSHIPPED}\n", UNSHIPPED + "\n")
            self.w.release()
            self.w.log_calls.clear()
            self.w.run_runners()
            self.assertEqual([k for k, _ in self.w.log_calls if k == "action"], [])
            self.assertEqual(len(self.w.task_steps), 1)
            self.assertEqual(self.w.flow()["step"], "blocked", self.w.task_state())
            texts = [e["data"]["text"] for e in self.w.events("blocked")]
            self.assertTrue(any(UNSHIPPED in t for t in texts), texts)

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

    SCOPE_PLAN = PLAN + """
## Files
| File | New / changed | What |
|---|---|---|
| `bin/a.py` | changed | the code |

## Steps
1. do it
"""

    def scope_question(self, path, answer, plan=None, key="path"):
        """A tests action asks a scope question; returns (plan before, hash before) once the answer is recorded."""
        plan = self.SCOPE_PLAN if plan is None else plan
        (self.w.task / "0_plan.md").write_text(plan)
        before = hashlib.sha256(plan.encode()).hexdigest()
        self.w.set_task(runner="tick")
        self.w.state("task", "3", f"plan_hash={before}")
        data = {"k": 1, "text": "may I touch it?", "kind": "scope"}
        if path is not None:
            data[key] = path
        self.w.behave(tests=[("question", data), None], decider=[("decided", {"decision": "ask"})])
        self.w.tick()
        self.assertEqual(self.w.flow()["step"], "waiting")
        if answer is not None:
            self.w.state("answer", "tq-3-1", answer)
            self.w.tick()
            self.assertEqual(len(self.w.events("answered")), 1)
        return plan, before

    def plan_now(self):
        data = (self.w.task / "0_plan.md").read_bytes()
        return data.decode(), hashlib.sha256(data).hexdigest()

    def test_scope_answer_adds_row_and_hash(self):
        plan, before = self.scope_question("docs/x.md", "yes")
        text, digest = self.plan_now()
        rows, errors = flowy_scope.parse_scope(text)
        self.assertEqual((rows.get("docs/x.md"), errors), ("changed", []), text)
        self.assertIn("bin/a.py", rows)
        self.assertNotEqual(digest, before)
        self.assertEqual(self.w.task_state()["plan_hash"], digest)

    def test_scope_answer_no_leaves_plan(self):
        for answer in ("no", "yes but no", "use docs/y.md instead"):
            with self.subTest(answer):
                self.w = World(self)
                plan, before = self.scope_question("docs/x.md", answer)
                self.assertEqual(self.plan_now(), (plan, before))
                self.assertEqual(self.w.task_state()["plan_hash"], before)
        self.w = World(self)
        plan, before = self.scope_question(None, "yes")
        self.assertEqual(self.plan_now(), (plan, before))
        self.assertEqual(self.w.task_state()["plan_hash"], before)
        self.w = World(self)  # control: the same question with an approval does change the plan
        plan, before = self.scope_question("docs/x.md", "yes")
        self.assertIn("docs/x.md", self.plan_now()[0])

    def test_scope_need_shows_path_and_bad_path_types(self):
        self.scope_question("docs/x.md", None)
        (need,) = self.w.read()["needs"]
        self.assertIn("docs/x.md", need["text"])
        for bad in (5, ["docs/x.md"]):
            with self.subTest(bad):
                self.w = World(self)
                plan, before = self.scope_question(bad, "yes")
                self.assertEqual(self.plan_now(), (plan, before))
                self.assertEqual(self.w.task_state()["plan_hash"], before)

    def test_scope_answer_existing_or_bad_path(self):
        plan, before = self.scope_question("bin/a.py", None)
        self.w.state("task", "3", "plan_hash=stale")  # a crash after the plan write, before the hash
        self.w.state("answer", "tq-3-1", "yes")
        self.w.tick()
        text, digest = self.plan_now()
        self.assertEqual(text, plan)
        self.assertEqual(text.count("bin/a.py"), 1)
        self.assertEqual(self.w.task_state()["plan_hash"], digest)
        for path in ("../x", "src/*.py", "/abs", "dir/"):
            with self.subTest(path):
                self.w = World(self)
                plan, before = self.scope_question(path, "yes")
                self.assertEqual(self.plan_now(), (plan, before))
                self.assertEqual(self.w.task_state()["plan_hash"], before)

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
                write_state(self.w.feature, state, home=self.w.t)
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

    def test_runner_that_cannot_start_blocks_the_flow(self):
        def no_fork(argv):
            raise OSError("no fork")

        self.w.popen = no_fork
        self.w.call()  # the failure is recorded: the exit status is not what this test is about
        self.assertEqual(self.w.flow()["step"], "blocked", self.w.task_state())
        (event,) = self.w.events("blocked")
        self.assertIn("no fork", event["data"]["text"])

    def test_decider_that_cannot_start_keeps_the_error_in_the_note(self):
        self.w.set_task(runner="tick")
        self.w.behave(tests=[("question", {"k": 1, "text": "which one?"}), None])
        real = self.w.popen

        def no_fork_for_decider(argv):
            if any(a["kind"] == "decider" for a in self.w.flow().get("open", [])):
                raise OSError("no fork for the decider")
            return real(argv)

        self.w.popen = no_fork_for_decider
        self.w.tick()
        self.assertEqual(self.w.flow()["step"], "failed", self.w.task_state())
        self.assertIn("no fork for the decider", self.w.task_state()["note"])


if __name__ == "__main__":
    unittest.main()
