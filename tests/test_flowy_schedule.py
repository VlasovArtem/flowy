"""bin/flowy_schedule.py: the scheduling rules of the tick tasks as table tests (no subprocess, no temp dir)."""
import sys
import unittest
from copy import deepcopy
from pathlib import Path

from tests.fakes import request as req, schedule_state as state, task

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import flowy_events
import flowy_schedule

STOPPED_AFTER = "the task stopped after this request: start it again"
ANOTHER = "another start of the task is under way"
DEAD_OPEN = "waits until the dead agent is recorded"
EMPTY = {"picks": [], "close": [], "refuse": [], "waiting": {}}


def go(st, order=(), deps=None, runner="tick", cap=4, live=(), auto=True):
    return flowy_schedule.plan(st, list(order), deps or {}, runner, cap, set(live), auto=auto)


def closes(result):
    return [(c["request"], c["reason"]) if isinstance(c, dict) else (c, None) for c in result["close"]]


def dead_task(step="failed", attempt=1, event_for="a", open_ids=(), task_attempt=None, **extra):
    """A tick task whose flow holds `open_ids` as open actions and whose last event belongs to `event_for`."""
    out = task("implementation", task_attempt or attempt, "tick", step, flow_attempt=attempt)
    out["flow"]["open"] = [{"id": i} for i in open_ids]
    if event_for:
        out["flow"]["last"] = {"event": flowy_events.action_event_id("1", attempt, event_for)}
    out["flow"].update(extra)
    return out


def picks(result):
    return [(p["task"], p["mode"], p["request"]) for p in result["picks"]]


class ScheduleTest(unittest.TestCase):
    def test_dependency_gate_keeps_tick_task_unpicked_until_parent_merges(self):
        tasks = {1: task("implementation"), 2: task("todo")}
        blocked = go(state(tasks), order=[2], deps={2: [1]})
        ready = go(state({1: task("merged"), 2: task("todo")}), order=[2], deps={2: [1]})

        self.assertEqual(picks(blocked), [])
        self.assertEqual(picks(ready), [(2, "start", None)])

    def test_requests_first_then_plan_order(self):
        st = state({1: task(), 2: task(), 3: task(), 4: task("blocked", 1, "tick", "blocked")},
                   requests=[req("r1", "start-task", 2), req("r2", "retry", 4, {"attempt": 1, "stopped": True})])
        before = deepcopy(st)
        result = go(st, order=[3, 1, 2, 4])
        self.assertEqual(picks(result), [(2, "start", "r1"), (4, "continue", "r2"), (3, "start", None),
                                         (1, "start", None)])
        self.assertEqual((result["close"], result["refuse"], result["waiting"]), ([], [], {}))
        self.assertEqual(st, before)

    def test_queue_gate_stage(self):
        for stage in ("planning", "decomposition", "in-progress"):
            with self.subTest(stage=stage):
                bare = go(state({1: task(), 2: task()}, stage=stage), order=[1, 2])
                self.assertEqual(picks(bare), [(1, "start", None), (2, "start", None)] if stage == "in-progress" else [])
                asked = go(state({1: task()}, stage=stage, requests=[req("r1", "start-task", 1)]), order=[1])
                self.assertEqual(picks(asked), [(1, "start", "r1")])

    def test_dependencies(self):
        for dep_stage in ("todo", "pr-review", "merged", "released", "closed", "unknown"):
            with self.subTest(dep=dep_stage):
                tasks = {2: task()} if dep_stage == "unknown" else {1: task(dep_stage), 2: task()}
                dep = 9 if dep_stage == "unknown" else 1
                result = go(state(tasks), order=[2], deps={2: [dep]})
                self.assertEqual(picks(result), [(2, "start", None)] if dep_stage in ("merged", "released") else [])
        with self.subTest("all of several"):
            tasks = {1: task("merged"), 2: task("pr-review"), 3: task()}
            self.assertEqual(picks(go(state(tasks), order=[3], deps={3: [1, 2]})), [])
            tasks[2] = task("released")
            self.assertEqual(picks(go(state(tasks), order=[3], deps={3: [1, 2]})), [(3, "start", None)])

    def test_force_skips_dependency(self):
        for force in (True, False):
            with self.subTest(force=force):
                st = state({1: task(), 2: task()}, requests=[req("r1", "start-task", 2, force=force)])
                result = go(st, order=[2], deps={2: [1]})
                if force:
                    self.assertEqual(picks(result), [(2, "start", "r1")])
                    self.assertEqual(result["waiting"], {})
                else:
                    self.assertEqual(picks(result), [])
                    self.assertEqual(result["waiting"], {"r1": "waits for task 1"})
                    self.assertEqual((result["close"], result["refuse"]), ([], []))

    def test_approval_blocks_todo(self):
        for need in ("approve-plan", "plan-ok"):
            with self.subTest(need=need):
                st = state({1: task(), 2: task(), 3: task(run={"attempt": 1, "request": "r2"}),
                            4: task("blocked", 1, "tick", "blocked")},
                           needs=[need, "other"],
                           requests=[req("r1", "start-task", 2), req("r2", "start-task", 3),
                                     req("r3", "retry", 4, {"attempt": 1, "stopped": True})])
                result = go(st, order=[1, 2, 3, 4])
                self.assertEqual(picks(result), [(4, "continue", "r3")])
                self.assertEqual(result["waiting"], {"r1": "waits for the plan approval"})
                self.assertEqual((result["close"], result["refuse"]), ([], []))
        with self.subTest("other needs do not block"):
            self.assertEqual(picks(go(state({1: task()}, needs=["tq-1-1"]), order=[1])), [(1, "start", None)])
        with self.subTest("an open plan review blocks without a need"):
            st = state({1: task(), 2: task(), 3: task(run={"attempt": 1, "request": "r2"}),
                        4: task("blocked", 1, "tick", "blocked")},
                       requests=[req("r1", "start-task", 2), req("r2", "start-task", 3),
                                 req("r3", "retry", 4, {"attempt": 1, "stopped": True})])
            st["away_review"] = {"open": True, "rounds": [{"n": 1, "status": "open"}]}
            result = go(st, order=[1, 2, 3, 4])
            self.assertEqual(picks(result), [(4, "continue", "r3")])
            self.assertEqual(result["waiting"], {"r1": "waits for the plan approval"})
            self.assertEqual((result["close"], result["refuse"]), ([], []))

    def test_request_outcomes(self):
        stopped = {"attempt": 1, "stopped": True}
        dead = {"attempt": 1, "stopped": False, "dead": ["a"]}
        closed_pr = "PR #12 closed unmerged"
        rows = [
            ("model task", {1: task(runner="model")}, "start-task", None, dict(), EMPTY),
            ("todo is picked", {1: task()}, "start-task", None, dict(), dict(picks=[(1, "start", "r1")])),
            ("todo skips the stage rule", {1: task()}, "start-task", None, dict(stage="planning"),
             dict(picks=[(1, "start", "r1")])),
            ("todo waits for a dependency", {1: task(), 2: task()}, "start-task", None, dict(deps={1: [2]}),
             dict(waiting={"r1": "waits for task 2"})),
            ("todo waits for the approval", {1: task()}, "start-task", None, dict(needs=["approve-plan"]),
             dict(waiting={"r1": "waits for the plan approval"})),
            ("open claim of the request", {1: task(run={"attempt": 1, "request": "r1"})}, "start-task", None,
             dict(), dict(picks=[(1, "start", "r1")])),
            ("flow done", {1: task("pr-review", 1, "tick", "done")}, "retry", stopped, dict(),
             dict(refuse=[{"request": "r1", "task": 1, "reason": "the flow is done", "keep_note": False}])),
            ("merged", {1: task("merged", 1, "tick")}, "start-task", None, dict(),
             dict(refuse=[{"request": "r1", "task": 1, "reason": "the task is merged", "keep_note": False}])),
            ("released", {1: task("released", 1, "tick")}, "start-task", None, dict(),
             dict(refuse=[{"request": "r1", "task": 1, "reason": "the task is released", "keep_note": False}])),
            ("closed", {1: task("closed", 1, "tick")}, "retry", None, dict(),
             dict(refuse=[{"request": "r1", "task": 1, "reason": "the task is closed", "keep_note": False}])),
            ("closed PR with a done flow", {1: task("failed", 1, "tick", "done", note=closed_pr)}, "retry", stopped,
             dict(), dict(refuse=[{"request": "r1", "task": 1, "reason": closed_pr, "keep_note": True}])),
            ("todo continuation waits for the approval", {1: task("todo", 1, "tick", "blocked")}, "retry", stopped,
             dict(needs=["plan-ok"]), dict(waiting={"r1": "waits for the plan approval"})),
            ("todo continuation without a need", {1: task("todo", 1, "tick", "blocked")}, "retry", stopped, dict(),
             dict(picks=[(1, "continue", "r1")])),
            ("closed PR", {1: task("failed", 1, "tick", "failed", note=closed_pr)}, "retry", stopped, dict(),
             dict(refuse=[{"request": "r1", "task": 1, "reason": closed_pr, "keep_note": True}])),
            ("failed with another note", {1: task("failed", 1, "tick", "failed", note="PR #12 closed unmerged!")},
             "retry", stopped, dict(), dict(picks=[(1, "continue", "r1")])),
            ("blocked, stopped before", {1: task("blocked", 1, "tick", "blocked")}, "retry", stopped, dict(),
             dict(picks=[(1, "continue", "r1")])),
            ("failed, stopped before", {1: task("failed", 1, "tick", "failed")}, "start-task", stopped, dict(),
             dict(picks=[(1, "continue", "r1")])),
            ("retry without seen", {1: task("blocked", 1, "tick", "blocked")}, "retry", None, dict(),
             dict(picks=[(1, "continue", "r1")])),
            ("start without seen on a stopped flow", {1: task("blocked", 1, "tick", "blocked")}, "start-task", None,
             dict(), dict(close=[("r1", STOPPED_AFTER)])),
            ("running", {1: task("implementation", 1, "tick", "red")}, "start-task", None, dict(),
             dict(close=[("r1", "already running (step red)")])),
            ("waiting for an answer", {1: task("implementation", 1, "tick", "waiting")}, "retry", stopped, dict(),
             dict(close=[("r1", "it waits for an answer")])),
            ("stopped only after the request", {1: task("blocked", 1, "tick", "blocked")}, "retry",
             {"attempt": 1, "stopped": False}, dict(), dict(close=[("r1", STOPPED_AFTER)])),
            ("seen an older attempt", {1: task("blocked", 2, "tick", "blocked")}, "retry", stopped, dict(),
             dict(close=[("r1", STOPPED_AFTER)])),
            ("open claim of another request", {1: task(run={"attempt": 1, "request": "r9"})}, "start-task", None,
             dict(), dict(picks=[(1, "start", "r9")], close=[("r1", ANOTHER)])),
            ("(a) death of the seen agent ended the flow", {1: dead_task("failed")}, "start-task", dead, dict(),
             dict(picks=[(1, "continue", "r1")])),
            ("(a2) the death was a budget cap", {1: dead_task("failed", reason="budget cap reached")}, "start-task",
             dead, dict(), dict(close=[("r1", STOPPED_AFTER)])),
            ("(b) seen attempt 1, task attempt 2", {1: dead_task("failed", 1, task_attempt=2)}, "start-task", dead,
             dict(), dict(close=[("r1", STOPPED_AFTER)])),
            ("(c) open flow, dead action still open", {1: dead_task("red", open_ids=["a"])}, "start-task", dead,
             dict(), dict(waiting={"r1": DEAD_OPEN})),
            ("(d) open flow, another action open", {1: dead_task("red", open_ids=["b"])}, "start-task", dead,
             dict(), dict(close=[("r1", "its agent had died: step red runs again")])),
            ("(e) waiting flow with the dead action open", {1: dead_task("waiting", open_ids=["a"])}, "start-task",
             dead, dict(), dict(waiting={"r1": DEAD_OPEN})),
            ("(f) waiting flow, nothing dead", {1: dead_task("waiting")}, "start-task", None, dict(),
             dict(close=[("r1", "it waits for an answer")])),
            ("(g) running without dead", {1: dead_task("red", open_ids=["a"])}, "start-task", {"attempt": 1},
             dict(), dict(close=[("r1", "already running (step red)")])),
            ("(h) blocked stage without a flow", {1: task("blocked", 1, "tick")}, "start-task", None, dict(),
             dict(close=[("r1", "not started: the task has no flow to continue")])),
        ]
        for name, tasks, kind, seen, extra, want in rows:
            with self.subTest(name):
                st = state(tasks, stage=extra.get("stage", "in-progress"), needs=extra.get("needs", ()),
                           requests=[req("r1", kind, 1, seen)])
                result = go(st, order=[], deps=extra.get("deps"))
                expected = {**EMPTY, **want, "picks": []}
                self.assertEqual(picks(result), want.get("picks", []))
                self.assertEqual(closes(result), want.get("close", []))
                self.assertEqual({k: v for k, v in result.items() if k not in ("picks", "close")},
                                 {k: v for k, v in expected.items() if k not in ("picks", "close")})
        with self.subTest("(j) two requests with the same seen"):
            st = state({1: dead_task("failed")}, requests=[req("r1", "start-task", 1, dead),
                                                           req("r2", "start-task", 1, dead)])
            result = go(st)
            self.assertEqual(picks(result), [(1, "continue", "r1")])
            self.assertEqual(closes(result), [("r2", ANOTHER)])
        with self.subTest("closed PR asked twice"):
            one = task("failed", 1, "tick", "failed", note=closed_pr)
            first = go(state({1: one}, requests=[req("r1", "retry", 1, stopped)]))
            self.assertEqual(first["refuse"][0]["keep_note"], True)
            after = dict(one)
            if not first["refuse"][0]["keep_note"]:
                after["note"] = f"start refused: {first['refuse'][0]['reason']}"
            second = go(state({1: after}, requests=[req("r1", "retry", 1, stopped, status="done"),
                                                    req("r2", "retry", 1, stopped)]))
            self.assertEqual(second["refuse"], [{"request": "r2", "task": 1, "reason": closed_pr, "keep_note": True}])
            self.assertEqual((second["picks"], second["close"], second["waiting"]), ([], [], {}))

    def test_request_while_running_never_continues(self):
        cases = {
            "live agent, then blocked": (dead_task("blocked", event_for="b"), {"attempt": 1, "stopped": False}),
            "dead agent, then paused": (dead_task("blocked", event_for="a", paused=True),
                                        {"attempt": 1, "stopped": False, "dead": ["a"]}),
            "dead agent, then blocked by the relaunched one": (dead_task("blocked", event_for="b"),
                                                               {"attempt": 1, "stopped": False, "dead": ["a"]}),
        }
        for name, (t, seen) in cases.items():
            with self.subTest(name):
                result = go(state({1: t}, requests=[req("r1", "start-task", 1, seen)]), order=[1])
                self.assertEqual(closes(result), [("r1", STOPPED_AFTER)])
                self.assertEqual(result["picks"], [])

    def test_cap_counts_running(self):
        running = {1: task("implementation", 1, "tick", "red"), 2: task("implementation", 1, "model")}
        todo = {3: task(), 4: task(), 5: task(), 6: task()}
        waiting = {7: task("implementation", 1, "tick", "waiting")}
        claim = {8: task("blocked", 1, "tick", "blocked", run={"attempt": 2})}
        cases = [
            ("cap 1", 1, running, []),
            ("cap 2", 2, running, []),
            ("cap 3", 3, running, [(3, "start", None)]),
            ("waiting counts", 4, {**running, **waiting}, [(3, "start", None)]),
            ("claim counts once", 5, {**running, **waiting, **claim},
             [(8, "continue", None), (3, "start", None)]),
            ("claim at the cap", 4, {**running, **waiting, **claim}, [(8, "continue", None)]),
        ]
        for name, cap, tasks, want in cases:
            with self.subTest(name):
                result = go(state({**tasks, **todo}), order=[3, 4, 5, 6], cap=cap, live=[2])
                self.assertEqual(picks(result), want)
        with self.subTest("a request that does not fit stays open"):
            st = state({**running, 3: task()}, requests=[req("r1", "start-task", 3)])
            result = go(st, order=[3], cap=2, live=[2])
            self.assertEqual((picks(result), result["close"], result["refuse"]), ([], [], []))
            self.assertEqual(result["waiting"], {"r1": "queued: 2 of 2 running"})
        with self.subTest("running"):
            tasks = {**running, **waiting, **claim, **todo}
            self.assertEqual(flowy_schedule.running(tasks_dict(tasks), "tick", {2}), [1, 2, 7, 8])
            self.assertEqual(flowy_schedule.running(tasks_dict(tasks), "tick", set()), [1, 7, 8])

    def test_live_model_coordinator_blocks_then_admits_requested_task(self):
        st = state({1: task("implementation", 1, "model"), 2: task()},
                   requests=[req("r2", "start-task", 2)])
        before = deepcopy(st)

        blocked = go(st, order=[2], cap=1, live=[1], auto=False)
        self.assertEqual(blocked["waiting"], {"r2": "queued: 1 of 1 running"})
        self.assertEqual((blocked["picks"], blocked["close"], blocked["refuse"]), ([], [], []))
        self.assertEqual(st, before)

        admitted = go(st, order=[2], cap=1, live=[], auto=False)
        self.assertEqual(picks(admitted), [(2, "start", "r2")])
        self.assertEqual(st, before)

    def test_merged_waiting_frees_slot(self):
        ended = {1: task("merged", 1, "tick", "waiting"), 2: task("released", 1, "tick", "waiting"),
                 3: task("closed", 1, "tick", "waiting")}
        self.assertEqual(flowy_schedule.running(tasks_dict(ended), "tick", set()), [])
        result = go(state({**ended, 4: task(), 5: task()}), order=[4, 5], cap=2)
        self.assertEqual(picks(result), [(4, "start", None), (5, "start", None)])

    def test_invalid_cap(self):
        for bad in (0, -1, 1.5, True, "two"):
            for runtime in ("agterm", "harness"):
                with self.subTest(value=bad, runtime=runtime):
                    with self.assertRaises(ValueError) as caught:
                        flowy_schedule.parse_cap(bad, runtime)
                    self.assertIn("planning.max_parallel_tasks", str(caught.exception))
        for value, runtime, want in ((None, "agterm", 2), (3, "agterm", 3), (1, "agterm", 1), (3, "harness", 1),
                                     (None, "harness", 1), (3, "", 1)):
            with self.subTest(value=value, runtime=runtime):
                self.assertEqual(flowy_schedule.parse_cap(value, runtime), want)

    def test_open_claim_returned(self):
        started = "2026-12-21T10:00:00Z"
        tasks = {1: task(run={"attempt": 1, "started": started}),
                 2: task("blocked", 1, "tick", "blocked", run={"attempt": 2, "started": started, "request": "r2"}),
                 3: task(), 4: task(),
                 5: task(run={"attempt": 1, "started": started, "refused": "no plan"})}
        requests = [req("r2", "retry", 2, {"attempt": 1, "stopped": True}), req("r3", "start-task", 4)]
        result = go(state(tasks, requests=requests), order=[3, 5], cap=3)
        self.assertEqual(picks(result), [(1, "start", None), (2, "continue", "r2"), (4, "start", "r3")])
        self.assertEqual([p["attempt"] for p in result["picks"]], [1, 2, 1])
        self.assertEqual((result["close"], result["refuse"]), ([], []))
        self.assertEqual(result["waiting"], {})
        with self.subTest("a refused claim is not open"):
            self.assertIsNone(flowy_schedule.open_claim(tasks[5], "tick"))
            self.assertEqual(flowy_schedule.open_claim(tasks[1], "tick")["attempt"], 1)
            self.assertEqual(flowy_schedule.open_claim(tasks[2], "tick")["request"], "r2")
            self.assertNotIn(5, [p["task"] for p in go(state(tasks), order=[5], cap=10)["picks"]])
        with self.subTest("a started claim is not open"):
            done = task("implementation", 2, "tick", "red", run={"attempt": 2, "started": started})
            self.assertIsNone(flowy_schedule.open_claim(done, "tick"))

    def test_claim_of_model_task_not_open(self):
        model = task(runner="model", run={"attempt": 1, "started": "t"})
        self.assertIsNone(flowy_schedule.open_claim(model, "tick"))
        result = go(state({1: model}), order=[1])
        self.assertEqual(result, EMPTY)
        self.assertEqual(flowy_schedule.running(tasks_dict({1: model}), "tick", set()), [])
        self.assertIsNone(flowy_schedule.open_claim(task(run={"attempt": 1}), "model"))

    def test_model_tasks_ignored(self):
        for runner in ("model", None):
            with self.subTest(runner=runner):
                st = state({1: task(), 2: task(runner="model"), 3: task("blocked", 1, "model", "blocked")},
                           requests=[req("r1", "start-task", 1), req("r2", "start-task", 2),
                                     req("r3", "retry", 3, {"attempt": 1, "stopped": True})])
                self.assertEqual(go(st, order=[1, 2, 3], runner=runner), EMPTY)
        for stage in ("closed", "released"):
            with self.subTest(feature=stage):
                st = state({1: task(), 2: task("merged", 1, "tick")}, stage=stage,
                           requests=[req("r1", "start-task", 1), req("r2", "start-task", 2)])
                self.assertEqual(go(st, order=[1]), EMPTY)
        with self.subTest("is_tick_task"):
            self.assertTrue(flowy_schedule.is_tick_task(task(), "tick"))
            self.assertFalse(flowy_schedule.is_tick_task(task(), "model"))
            self.assertFalse(flowy_schedule.is_tick_task(task(), None))
            self.assertTrue(flowy_schedule.is_tick_task(task(runner="tick"), None))
            self.assertFalse(flowy_schedule.is_tick_task(task(runner="model"), "tick"))
            self.assertFalse(flowy_schedule.is_tick_task(task("blocked", 1), "tick"))
            self.assertFalse(flowy_schedule.is_tick_task(task(attempt=1), "tick"))

    def test_terminal_task_with_open_claim(self):
        for stage in ("merged", "released", "closed"):
            with self.subTest(stage=stage):
                ended = task(stage, 1, "tick", run={"attempt": 2, "request": "r1"})
                self.assertIsNone(flowy_schedule.open_claim(ended, "tick"))
                st = state({1: ended, 2: task()}, requests=[req("r1", "retry", 1)])
                result = go(st, order=[2], cap=1)
                self.assertEqual(picks(result), [(2, "start", None)])
                self.assertEqual(result["refuse"], [{"request": "r1", "task": 1, "reason": f"the task is {stage}",
                                                     "keep_note": False}])
                self.assertEqual((result["close"], result["waiting"]), ([], {}))

    def test_non_numeric_task_keys(self):
        tasks = {"1": task(), "3a": task("implementation", 1, "model"), "3b": task(runner="tick"),
                 "x": task("merged", 1, "tick")}
        self.assertEqual(flowy_schedule.running(tasks, "tick", {"3a"}), ["3a"])
        self.assertEqual(flowy_schedule.running(tasks, "tick", set()), [])
        result = go(state({}) | {"tasks": tasks}, order=[1], cap=2, live=["3a"])
        self.assertEqual(picks(result), [(1, "start", None)])
        result = go(state({}) | {"tasks": tasks}, order=[1], cap=1, live=["3a"])
        self.assertEqual(picks(result), [])

    def test_mixed_feature_model_request_untouched(self):
        st = state({1: task("blocked", 1, "model", "blocked"), 2: task()},
                   requests=[req("r1", "retry", 1, {"attempt": 1, "stopped": True})])
        result = go(st, order=[2])
        self.assertEqual(picks(result), [(2, "start", None)])
        self.assertEqual((result["close"], result["refuse"], result["waiting"]), ([], [], {}))

    def test_branch_step_stop_holds_automatic_picks(self):
        def stopped_task(step, before="branch", paused=False):
            t = task("implementation", 1, "tick", step)
            if before:
                t["flow"]["before"] = {"step": before}
            if paused:
                t["flow"]["paused"] = True
            return t
        rows = [("blocked in branch", stopped_task("blocked"), False),
                ("failed in branch", stopped_task("failed"), False),
                ("paused in branch", stopped_task("blocked", paused=True), True),
                ("stopped in implement", stopped_task("blocked", "implement"), True),
                ("stopped without before", stopped_task("failed", None), True)]
        for name, stuck, picked in rows:
            with self.subTest(name):
                result = go(state({1: stuck, 2: task(), 3: task()}), order=[2, 3], cap=4)
                self.assertEqual(picks(result), [(2, "start", None), (3, "start", None)] if picked else [])

    def test_branch_step_stop_keeps_requests_and_claims(self):
        def stuck(stage="implementation", step="blocked"):
            t = task(stage, 1, "tick", step)
            t["flow"]["before"] = {"step": "branch"}
            return t
        todo = {2: task(), 3: task(), 4: task()}
        stopped = {"attempt": 1, "stopped": True}
        rows = [("start-task request", {1: stuck(), **todo}, [req("r1", "start-task", 2)], [(2, "start", "r1")]),
                ("open claim", {1: stuck(), 2: task(run={"attempt": 1, "started": "2026-12-21T10:00:00Z"}),
                                3: task(), 4: task()}, [], [(2, "start", None)]),
                ("retry request", {1: stuck(), **todo}, [req("r1", "retry", 1, stopped)], [(1, "continue", "r1")]),
                ("flow step branch again", {1: stuck(step="branch"), **todo}, [],
                 [(2, "start", None), (3, "start", None), (4, "start", None)]),
                ("task closed", {1: stuck("closed"), **todo}, [],
                 [(2, "start", None), (3, "start", None), (4, "start", None)])]
        for name, tasks, requests, expected in rows:
            with self.subTest(name):
                result = go(state(tasks, requests=requests), order=[2, 3, 4], cap=4)
                self.assertEqual(picks(result), expected)

    def test_without_requests_when_not_automatic(self):
        st = state({1: task(), 2: task()}, requests=[req("r1", "start-task", 2)])
        self.assertEqual(picks(go(st, order=[1, 2], auto=False)), [(2, "start", "r1")])


class NeedsRulesTest(unittest.TestCase):
    """flowy_schedule.needs, budget_stop and need_key: the rules of the needs `dep-<m>` and `budget`."""

    def test_dependency_need_answers_and_closure(self):
        st = state({1: task("closed"), 2: task()})
        deps = {2: [1]}
        first = flowy_schedule.needs(st, deps, "tick", None)
        self.assertEqual([(item["id"], item["do"]) for item in first], [("dep-2", "raise")])
        text = first[0]["text"]
        options = first[0]["options"]
        st["needs"] = [{"id": "dep-2", "text": text, "options": options, "poll": True}]
        self.assertEqual(flowy_schedule.needs(st, deps, "tick", None), [])  # an open need is raised once

        for answer, action in ((flowy_schedule.DROP_OPTION, "drop"), ("close task 2", "close")):
            with self.subTest(answer=answer):
                st["needs"][0]["answer"] = answer
                expected = {"id": "dep-2", "do": "apply", "act": action, "task": 2}
                if action == "drop":
                    expected["depends"] = []
                self.assertEqual(flowy_schedule.needs(st, deps, "tick", None), [expected])

        st["needs"][0]["answer"] = "close task 2 and 3"
        retried = flowy_schedule.needs(st, deps, "tick", None)
        self.assertEqual([(item["id"], item["do"]) for item in retried], [("dep-2", "again")])
        self.assertIn("asked again", retried[0]["note"])

        st["tasks"]["2"]["stage"] = "closed"
        self.assertEqual(flowy_schedule.needs(st, deps, "tick", None), [{"id": "dep-2", "do": "close"}])

    def test_budget_stop_boundary(self):
        for cost, stops in ((70, False), (90, False), (90.01, True), (95, True)):
            with self.subTest(cost=cost):
                reason = flowy_schedule.budget_stop(60, {"total": cost})
                self.assertEqual(reason is not None, stops)
                if stops:
                    self.assertIn("above 1.5 x the budget", reason)
        self.assertIsNone(flowy_schedule.budget_stop(None, {"total": 1000}))
        self.assertIn("unreadable", flowy_schedule.budget_stop(60, {"error": "x"}))
        self.assertIn("not read", flowy_schedule.budget_stop(60, None))

    def test_need_key(self):
        self.assertEqual(flowy_schedule.need_key("A. Cost so far: $9. Limits: x"), "A.")
        self.assertEqual(flowy_schedule.need_key("A. Read error: boom. Limits: x"), "A.")
        self.assertTrue(flowy_schedule.LIMITS.startswith("Limits:"))

    def test_budget_need_identity_ignores_the_error(self):
        st = state({2: task()})
        st["budget_usd"] = 60
        first = flowy_schedule.needs(st, {}, "tick", {"error": "a.json: bad"})
        self.assertEqual([(i["id"], i["do"]) for i in first], [("budget", "raise")])
        st["needs"] = [{"id": "budget", "text": first[0]["text"], "options": first[0]["options"], "poll": True}]
        self.assertEqual(flowy_schedule.needs(st, {}, "tick", {"error": "b.json: other"}), [])
        self.assertEqual([i["do"] for i in flowy_schedule.needs(st, {}, "tick", {"total": 100})], ["again"])

    def test_budget_options(self):
        st = state({2: task()})
        st["budget_usd"] = 60
        known = flowy_schedule.needs(st, {}, "tick", {"total": 91})[0]
        self.assertEqual(known["options"], ["raise the budget to $92", flowy_schedule.KEEP_OPTION])
        self.assertIn("without a known price", known["text"])
        bad = flowy_schedule.needs(st, {}, "tick", {"error": "x"})[0]
        self.assertEqual(bad["options"], [flowy_schedule.FREE_OPTION, flowy_schedule.KEEP_OPTION])

    def test_budget_answers(self):
        """The answer of a raised budget need: an offered option acts, a kept stop waits, anything else asks again."""
        st = state({2: task()})
        st["budget_usd"] = 60
        cost = {"total": 91}
        asked = flowy_schedule.needs(st, {}, "tick", cost)[0]
        raise_option = "raise the budget to $92"
        for answer, expected in ((raise_option, [("apply", "92")]),
                                 (flowy_schedule.KEEP_OPTION, []),
                                 (None, []),
                                 ("yes", [("again", None)]),  # not an offered option: asked again, nothing applied
                                 ("raise the budget to $5", [("again", None)]),
                                 (flowy_schedule.FREE_OPTION, [("again", None)])):  # not offered when the cost is known
            with self.subTest(answer=answer):
                st["needs"] = [{"id": "budget", "text": asked["text"], "options": asked["options"], "poll": True,
                                **({} if answer is None else {"answer": answer})}]
                work = flowy_schedule.needs(st, {}, "tick", cost)
                self.assertEqual([(i["do"], i.get("budget")) for i in work], expected)

    def test_budget_not_raised_when_nothing_would_start(self):
        for stage, needs in (("planning", ()), ("in-progress", ("approve-plan",)), ("in-progress", ("plan-ok",))):
            with self.subTest(stage=stage, needs=needs):
                st = state({2: task()}, stage=stage, needs=needs)
                st["budget_usd"] = 60
                self.assertEqual(flowy_schedule.needs(st, {}, "tick", {"total": 100}), [])
        st = state({2: task()})
        st["budget_usd"] = 60
        self.assertEqual(len(flowy_schedule.needs(st, {}, "tick", {"total": 100})), 1)

    def test_drop_keeps_the_other_dependencies(self):
        st = state({1: task("closed"), 2: task(), 4: task("merged")})
        st["needs"] = [{"id": "dep-2", "text": "Task 2 depends on task 1, which is closed. Drop the dependency or "
                                              "close task 2.", "answer": flowy_schedule.DROP_OPTION}]
        items = flowy_schedule.needs(st, {2: [1, 4]}, "tick", None)
        self.assertEqual(items, [{"id": "dep-2", "do": "apply", "act": "drop", "task": 2, "depends": [4]}])

    def test_model_task_dep_need_is_left_alone(self):
        text = "Task 2 depends on task 1, which is closed. Drop the dependency or close task 2."
        for answer in ({}, {"answer": "drop dependency"}):
            with self.subTest(answer=answer):
                st = state({1: task("closed", runner="model"), 2: task(runner="model")})
                st["needs"] = [{"id": "dep-2", "text": text, **answer}, {"id": "dep-9", "text": "x"},
                               {"id": "budget", "text": "x"}]
                st["budget_usd"] = 60
                for runner in ("tick", "model"):
                    self.assertEqual(flowy_schedule.needs(st, {2: [1]}, runner, {"total": 1}), [])

    def test_mixed_feature_closes_only_tick_needs(self):
        st = state({1: task("closed", runner="model"), 2: task(runner="model"), 3: task("closed", runner="tick"),
                    4: task(runner="tick", attempt=1, step="red")})
        st["needs"] = [{"id": "dep-2"}, {"id": "dep-4"}, {"id": "dep-7"}]
        items = flowy_schedule.needs(st, {2: [1]}, "model", None)
        self.assertEqual(items, [{"id": "dep-4", "do": "close"}])
        st["needs"] = [{"id": "dep-2", "answer": "drop dependency"}, {"id": "dep-3"}]
        items = flowy_schedule.needs(st, {2: [1]}, "model", None)
        self.assertEqual(items, [{"id": "dep-3", "do": "close"}])

    def test_started_task_without_runner_is_a_models_under_planning_tick(self):
        for stage, step in (("todo", None), ("implementation", None), ("blocked", "blocked")):
            with self.subTest(stage=stage):
                st = state({1: task("closed", 1), 2: task(stage, 1, step=step)})
                st["needs"] = [{"id": "dep-2", "text": "x", "answer": "drop dependency"}]
                self.assertEqual(flowy_schedule.needs(st, {2: [1]}, "tick", None), [])

    def test_closed_never_started_task_without_runner_still_closes_its_need(self):
        st = state({1: task("closed", 1, "tick"), 2: task("closed")})
        st["needs"] = [{"id": "dep-2", "text": "x"}]
        self.assertEqual(flowy_schedule.needs(st, {2: [1]}, "tick", None), [{"id": "dep-2", "do": "close"}])

    def test_dependency_need_of_a_zero_padded_key_is_not_raised(self):
        st = state({1: task("closed")})
        st["tasks"]["02"] = task()
        self.assertEqual(flowy_schedule.needs(st, {2: [1]}, "tick", None), [])


def tasks_dict(tasks):
    return {str(n): t for n, t in tasks.items()}


if __name__ == "__main__":
    unittest.main()
