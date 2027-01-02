"""step(): the life of one task as a pure function (docs/coordinator.md)."""
import ast
import json
import sys
import unittest
from datetime import datetime, timedelta
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import flowy_flow
import flowy_events
import flowy_step
from flowy_step import due_inputs, outbox_done, recover, recovery, step

CASES = json.loads((ROOT / "tests/fixtures/flow/transitions.json").read_text())
NOW = "2026-12-27T14:00:00"
CONFIG = {"timeout": 30, "max_actions": 50, "checks": ["lint", "unit"], "reviewers": ["a", "b"]}
STRIPPED = ("config", "last", "before")


def inp(type_, id_, task="1", attempt=1, **data):
    return {"v": "coord-1", "id": id_, "type": type_, "feature": "f", "task": task, "attempt": attempt,
            "ts": NOW, "data": data}


def result(id_, action, typ, attempt=1, **data):
    return inp("result", id_, attempt=attempt, action=action, type=typ, data=data)


def request(id_, kind, **payload):
    return {"v": "coord-1", "id": id_, "type": "request", "feature": "f", "ts": NOW,
            "data": {"kind": kind, "payload": payload}}


def change(id_, **data):
    return {"v": "coord-1", "id": id_, "type": "state-change", "feature": "f", "ts": NOW, "data": data}


def state_with(flow=None, attempt=0, stage="todo", needs=None, seen=None):
    task = {"stage": stage, "attempt": attempt}
    if flow is not None:
        task["flow"] = dict(flow, config=CONFIG)
    return {"feature": "f", "needs": needs or [], "tasks": {"1": task},
            "coordinator": {"seen": seen or [], "outbox": [], "timers": [], "seq": 0}}


def started():
    """(state, commands) of a task after `start-task`."""
    return step(state_with(), request("req-1", "start-task", task=1, config=CONFIG), NOW)


def flow_of(state):
    return {k: v for k, v in state["tasks"]["1"]["flow"].items() if k not in STRIPPED}


def kinds(commands, type_):
    return [c for c in commands if c["type"] == type_]


class FixtureParityTest(unittest.TestCase):
    def seed(self, case):
        """The state and the input that carry one fixture through step()."""
        task, event, attempt = case["task"], case["event"], case["task"]["attempt"]
        if event["type"] == "claim-next":
            return state_with(None, attempt - 1), request("e", "start-task", task=1, config=case["config"])
        if event["type"] == "pr-round":
            done = {"feature": "f", "task": "1", "attempt": attempt - 1, "step": "done", "open": [], "count": 9,
                    "pr": task["pr"]}
            state = state_with(done, attempt - 1, "pr-review")
            state["tasks"]["1"]["flow"]["config"] = case["config"]
            return state, request("e", "start-task", task=1, pr_round=dict(event["data"]))
        state = state_with(task, attempt, "implementation")
        state["tasks"]["1"]["flow"]["config"] = case["config"]
        if event["type"] == "answered":
            envelope = inp("answer", "e", event["task"], event["attempt"], action=event["action"], k=1,
                           text=event["data"]["answer"])
        else:
            envelope = result("e", event["action"], event["type"], event["attempt"], **event["data"])
            envelope["task"] = event["task"]
        return state, dict(envelope, feature=event["feature"])

    # decide() blocks the flow on these; step() never lets them reach it (the replay rules of section 2)
    IGNORED = ("wrong answer", "repeat answer", "wrong attempt", "wrong action")
    REJECTED = ("wrong feature", "wrong task")

    def test_all_fixtures_match_decide(self):
        self.assertEqual(len(CASES), 106)
        for case in CASES:
            with self.subTest(case["name"]):
                state, event = self.seed(case)
                if case["name"] in self.REJECTED:
                    with self.assertRaises(ValueError):
                        step(state, event, NOW)
                    continue
                if case["name"] in self.IGNORED:
                    new, commands = step(state, event, NOW)
                    self.assertEqual(flow_of(new), case["task"])
                    self.assertEqual([c["type"] for c in commands], ["outcome"] * (event["type"] == "answer"))
                    self.assertIn("refused", new["tasks"]["1"]["flow"]["last"])
                    continue
                new, commands = step(state, event, NOW)
                expected_task = {k: v for k, v in {**case["task"], **case["changes"]}.items()
                                 if k not in case.get("absent", ())}
                if case["event"]["type"] == "claim-next" and "reason" in case["task"]:
                    expected_task = {k: v for k, v in expected_task.items() if k != "reason"}
                self.assertEqual(flow_of(new), expected_task)
                launches = kinds(commands, "launch")
                self.assertEqual([c["id"] for c in launches], [a["id"] for a in case["actions"]])
                for command, action in zip(launches, case["actions"]):
                    self.assertEqual(command["action"], action["id"])
                    self.assertEqual({k: v for k, v in command.items()
                                      if k not in ("id", "type", "task", "attempt", "action")},
                                     {k: v for k, v in action.items() if k not in ("id", "status")})
                before = {a["id"] for a in case["task"]["open"]} - {case["event"]["action"]}
                after = {a["id"] for a in case["changes"].get("open", case["task"]["open"])}
                if case["event"]["type"] in ("claim-next", "pr-round"):
                    before = set()
                self.assertEqual({c["action"] for c in kinds(commands, "stop")}, before - after)
                self.assertEqual(new["tasks"]["1"]["attempt"], case["task"]["attempt"])
                self.assertEqual(new["coordinator"]["seen"], ["e"])

    def test_fixture_replay_is_a_noop(self):
        for case in CASES[::7] + [c for c in CASES if c["name"] in ("pr round", "claim")]:
            if case["name"] in self.REJECTED:
                continue
            with self.subTest(case["name"]):
                state, event = self.seed(case)
                new, _ = step(state, event, NOW)
                again, commands = step(new, event, "2026-12-27T15:00:00")
                self.assertEqual(again, new)
                self.assertEqual(commands, [])


class StartTest(unittest.TestCase):
    def test_start_launches_branch(self):
        state, commands = started()
        task = state["tasks"]["1"]
        self.assertEqual((task["attempt"], task["stage"], task["updated"]), (1, "implementation", NOW))
        self.assertEqual(task["flow"]["step"], "branch")
        self.assertEqual(task["flow"]["config"], CONFIG)
        self.assertEqual(task.get("run"), {"started": NOW})
        self.assertEqual(commands[0], {"id": "req-1.0", "type": "launch", "task": "1", "attempt": 1,
                                       "action": "req-1.0", "kind": "branch", "timeout": 30})
        self.assertEqual(commands[-1], {"id": "req-1.c1", "type": "outcome", "task": "1", "input": "req-1", "ok": True,
                                           "value": "r1"})
        self.assertEqual((state["coordinator"]["seen"], state["coordinator"]["seq"], state["updated"]),
                         (["req-1"], 1, NOW))

    def test_start_takes_config_of_the_coordinator_block(self):
        state = state_with()
        state["coordinator"]["config"] = CONFIG
        new, commands = step(state, request("req-2", "start-task", task=1), NOW)
        self.assertEqual(new["tasks"]["1"]["flow"]["step"], "branch")

    def test_start_failures(self):
        busy, _ = started()
        for name, state, event in (
                ("unknown task", state_with(), request("r", "start-task", task=9, config=CONFIG)),
                ("no config", state_with(), request("r", "start-task", task=1)),
                ("bad config", state_with(), request("r", "start-task", task=1, config={"timeout": 0})),
                ("active flow", busy, request("r", "start-task", task=1, config=CONFIG)),
                ("pr round of a flow that is not done", busy,
                 request("r", "start-task", task=1, pr_round={"round": 1, "only": []}))):
            with self.subTest(name), self.assertRaises(ValueError):
                step(state, event, NOW)

    def test_malformed_feature_requests_are_rejected(self):
        for name, event in (("add-task without a title", request("r", "add-task", what="x", depends_on=[])),
                            ("add-task with a bad dependency", request("r", "add-task", title="t", what="x",
                                                                       depends_on=[7])),
                            ("add-task with a repeated dependency", request("r", "add-task", title="t", what="x",
                                                                            depends_on=[1, 1])),
                            ("revise-plan without text", request("r", "revise-plan")),
                            ("unknown kind", request("r", "frobnicate", task=1))):
            with self.subTest(name), self.assertRaises(ValueError):
                step(state_with(), event, NOW)


class ContinueTest(unittest.TestCase):
    def test_result_continues_the_flow(self):
        state, _ = started()
        new, commands = step(state, result("t1-a1-aa", "req-1.0", "branch-ready"), "2026-12-27T14:05:00")
        self.assertEqual(flow_of(new)["step"], "tests")
        self.assertEqual([(c["type"], c["kind"], c["action"]) for c in commands],
                         [("launch", "tests", "t1-a1-aa.0")])
        self.assertEqual(new["tasks"]["1"]["updated"], "2026-12-27T14:05:00")
        self.assertEqual(new["tasks"]["1"]["flow"]["last"],
                         {"event": "t1-a1-aa", "step": "tests", "actions": ["t1-a1-aa.0"]})

    def test_shipped_sets_the_pr_and_done_sets_the_stage(self):
        flow = {"feature": "f", "task": "1", "attempt": 1, "step": "ship", "count": 3,
                "open": [{"id": "s.0", "kind": "ship", "status": "started", "timeout": 30}]}
        state, commands = step(state_with(flow, 1, "implementation"), result("r1", "s.0", "shipped", pr=44), NOW)
        self.assertEqual(state["tasks"]["1"]["pr"], 44)
        self.assertEqual(commands[0]["kind"], "ci")
        final = {"feature": "f", "task": "1", "attempt": 1, "step": "final", "count": 3, "pr": 44,
                 "open": [{"id": "f.0", "kind": "final", "status": "started", "timeout": 30}]}
        done, commands = step(state_with(final, 1, "implementation"), result("r2", "f.0", "final-checked", ok=True), NOW)
        self.assertEqual((done["tasks"]["1"]["stage"], flow_of(done)["step"], commands), ("pr-review", "done", []))

    def test_siblings_are_stopped_when_the_flow_stops(self):
        flow = {"feature": "f", "task": "1", "attempt": 1, "step": "check", "count": 2,
                "open": [{"id": "c.0", "kind": "check", "name": "lint", "status": "started", "timeout": 30},
                         {"id": "c.1", "kind": "check", "name": "unit", "status": "started", "timeout": 30}]}
        new, commands = step(state_with(flow, 1, "implementation"),
                             result("r1", "c.0", "checks-failed", failed=["unit"]), NOW)
        self.assertEqual(flow_of(new)["step"], "blocked")
        self.assertEqual([(c["type"], c["action"]) for c in commands if c["type"] != "notify"],
                         [("stop", "c.1")])
        self.assertEqual(new["tasks"]["1"]["stage"], "blocked")
        need = kinds(commands, "notify")[0]["need"]
        self.assertEqual(new["needs"], [need])
        self.assertEqual(need["id"], "stop-1-a1")

    def test_invalid_event_data_blocks_the_flow(self):
        state, _ = started()
        flow = {"feature": "f", "task": "1", "attempt": 1, "step": "final", "count": 3,
                "open": [{"id": "f.0", "kind": "final", "status": "started", "timeout": 30}]}
        new, _ = step(state_with(flow, 1), result("r1", "f.0", "final-checked"), NOW)
        self.assertEqual((flow_of(new)["step"], flow_of(new)["reason"]), ("blocked", "invalid event data"))
        self.assertEqual(new["tasks"]["1"]["flow"]["before"], flow)

    def test_stale_and_unknown_results_are_ignored(self):
        state, _ = started()
        for name, event, why in (
                ("old attempt", result("r1", "req-1.0", "branch-ready", attempt=0), "not active"),
                ("closed action", result("r2", "req-1.9", "branch-ready"), "not open")):
            with self.subTest(name):
                new, commands = step(state, event, NOW)
                self.assertEqual(commands, [])
                self.assertEqual(flow_of(new), flow_of(state))
                self.assertIn(why, new["tasks"]["1"]["flow"]["last"]["refused"])
                self.assertEqual(new["coordinator"]["seen"], ["req-1", event["id"]])

    def test_rejected_inputs(self):
        state, _ = started()
        bad = [dict(result("r1", "x", "y"), v="1"), dict(result("r1", "x", "y"), id="a b"),
               dict(result("r1", "x", "y"), type="nope"), dict(result("r1", "x", "y"), data=[]),
               result("r1", "req-1.0", "branch-ready", attempt=-1), inp("result", "r1", task="9", action="a", type="b"),
               inp("result", "r1", action="", type="b"), dict(result("r1", "x", "y"), feature="other"),
               dict(inp("timer", "r1"), data={})]
        for event in bad:
            with self.subTest(event), self.assertRaises(ValueError):
                step(state, event, NOW)


class QuestionTest(unittest.TestCase):
    def flow(self):
        return {"feature": "f", "task": "1", "attempt": 1, "step": "implement", "count": 4,
                "open": [{"id": "i.0", "kind": "implement", "status": "started", "timeout": 30}]}

    def asked(self):
        state, commands = step(state_with(self.flow(), 1, "implementation"),
                               result("q1", "i.0", "question", text="which shape?"), NOW)
        return state, commands

    def waiting(self):
        state, _ = self.asked()
        return step(state, result("d1", "q1.0", "decided", decision="ask", text="which shape?"), NOW)

    def test_question_opens_a_decider(self):
        state, commands = self.asked()
        self.assertEqual(flow_of(state)["step"], "decider")
        self.assertEqual([(c["kind"], c["question"], c["text"]) for c in commands],
                         [("decider", "question", "which shape?")])

    def test_visual_ok_waits_without_a_decider(self):
        options = list(flowy_flow.VISUAL_OK_OPTIONS)
        flow = {"feature": "f", "task": "1", "attempt": 1, "step": "signoff", "count": 4,
                "visual": {"round": 1, "screens": [{"name": "work", "score": 0.0, "max_score": 0.05}]},
                "open": [{"id": "s.0", "kind": "signoff", "status": "started", "timeout": 30}]}
        state, commands = step(state_with(flow, 1, "implementation"),
                               result("q1", "s.0", "question", k=1, kind="visual-ok", text="sign off work"), NOW)
        self.assertEqual(flow_of(state)["step"], "waiting")
        self.assertEqual(kinds(commands, "launch"), [])
        need = {"id": "s.0", "text": "sign off work", "task": "1", "since": NOW, "kind": "visual-ok",
                "reply": "board", "poll": True, "options": options}
        self.assertEqual(kinds(commands, "notify")[0]["need"], need)
        self.assertEqual(state["needs"], [need])
        new, commands = step(state, inp("answer", "a1", action="s.0", k=1, text="Approve"), "2026-12-27T14:30:00")
        launch = kinds(commands, "launch")[0]
        self.assertEqual((launch["kind"], launch.get("signoff_answer")), ("signoff", "Approve"))
        self.assertNotIn("answer", launch)
        self.assertEqual(new["needs"], [])
        with self.subTest("a plain question of the same action goes to a decider"):
            _, commands = step(state_with(flow, 1, "implementation"),
                               result("q2", "s.0", "question", k=1, text="which?"), NOW)
            self.assertEqual([c["kind"] for c in kinds(commands, "launch")], ["decider"])
        with self.subTest("the need op accepts visual-ok and refuses another kind"):
            ok = {"id": "q-1", "text": "sign off", "task": "1", "kind": "visual-ok", "reply": "board"}
            stored, _ = step(state_with(), change("sc-1", op="need", need=ok), NOW)
            self.assertEqual(stored["needs"][0]["kind"], "visual-ok")
            with self.assertRaises(ValueError):
                step(state_with(), change("sc-2", op="need", need=dict(ok, kind="other")), NOW)

    def test_ask_notifies_and_the_answer_resumes(self):
        state, commands = self.waiting()
        self.assertEqual(flow_of(state)["step"], "waiting")
        need = kinds(commands, "notify")[0]["need"]
        self.assertEqual(need, {"id": "i.0", "text": "which shape?", "task": "1", "since": NOW,
                                "kind": "question", "reply": "board"})
        self.assertEqual(state["needs"], [need])
        self.assertEqual(kinds(commands, "launch"), [])
        new, commands = step(state, inp("answer", "a1", action="i.0", k=1, text="the shared one"),
                             "2026-12-27T14:30:00")
        self.assertEqual(flow_of(new)["step"], "implement")
        self.assertEqual(new["needs"], [])
        launch = kinds(commands, "launch")[0]
        self.assertEqual((launch["kind"], launch["answer"], launch["id"]), ("implement", "the shared one", "a1.0"))
        self.assertEqual(kinds(commands, "outcome")[0]["ok"], True)

    def test_unexpected_answers_are_ignored(self):
        state, _ = self.waiting()
        for name, event in (("wrong action", inp("answer", "a1", action="zzz", k=1, text="x")),
                            ("old attempt", inp("answer", "a2", attempt=0, action="i.0", k=1, text="x"))):
            with self.subTest(name):
                new, commands = step(state, event, NOW)
                self.assertEqual(flow_of(new), flow_of(state))
                self.assertEqual([(c["type"], c["ok"]) for c in commands], [("outcome", False)])
                self.assertEqual(new["needs"], state["needs"])
        not_waiting, _ = self.asked()
        new, commands = step(not_waiting, inp("answer", "a3", action="i.0", k=1, text="x"), NOW)
        self.assertEqual(flow_of(new), flow_of(not_waiting))
        self.assertFalse(commands[0]["ok"])

    def test_malformed_answer_is_rejected(self):
        state, _ = self.waiting()
        with self.assertRaises(ValueError):
            step(state, inp("answer", "a1", action="i.0", k=1), NOW)


class StopTest(unittest.TestCase):
    def test_board_stage_stops_the_open_actions(self):
        state, _ = started()
        for stage in ("closed", "blocked", "failed"):
            with self.subTest(stage):
                new, commands = step(state, change("sc-1", op="task", task="1", set={"stage": stage}), NOW)
                task = new["tasks"]["1"]
                self.assertEqual((task["stage"], task["flow"]["step"], task["flow"]["open"]), (stage, "blocked", []))
                ended = [("cleanup", None)] if stage in ("closed", "failed") else []  # a blocked task may go on
                self.assertEqual([(c["type"], c.get("action")) for c in commands],
                                 [("stop", "req-1.0"), ("outcome", None)] + ended)
                self.assertEqual(task["flow"]["before"]["step"], "branch")

    def test_a_round_that_cannot_be_prepared_blocks_with_its_reason(self):
        rnd = {"round": 1, "only": [], "ci": False, "id": "round-1", "checks": []}
        state, commands = step(done_state(), request("r", "start-task", task=1, pr_round=rnd), NOW)
        [launch] = kinds(commands, "launch")
        self.assertEqual(launch["kind"], "pr-fix")
        new, commands = step(state, result("r2", launch["id"], "blocked", attempt=2, text="worktree dirty",
                                           cause="prepare"), NOW)
        task = new["tasks"]["1"]
        self.assertEqual((task["stage"], task["flow"]["step"]), ("blocked", "blocked"))
        need = kinds(commands, "notify")[0]["need"]
        self.assertEqual((need["id"], need["text"]),
                         ("stop-1-a2", "task 1 blocked: PR round not prepared: worktree dirty"))
        self.assertEqual(new["needs"], [need])
        again, commands = step(new, request("req-9", "retry", task=1), NOW)
        self.assertEqual([c["kind"] for c in kinds(commands, "launch")], ["pr-fix"])

    def test_retry_after_a_stop_continues_from_before(self):
        state, _ = started()
        stopped, _ = step(state, change("sc-1", op="task", task="1", set={"stage": "blocked"}), NOW)
        again, commands = step(stopped, request("req-9", "retry", task=1), NOW)
        task = again["tasks"]["1"]
        self.assertEqual((task["attempt"], task["stage"], task["flow"]["step"]), (2, "implementation", "branch"))
        launch = kinds(commands, "launch")[0]
        self.assertEqual((launch["id"], launch["kind"], launch["attempt"]), ("req-9.0", "branch", 2))


    def test_pause_stops_the_flow_and_a_retry_continues_it(self):
        state, _ = started()
        before = flow_of(state)
        new, commands = step(state, change("sc-1", op="pause", task="1"), NOW)
        task = new["tasks"]["1"]
        self.assertEqual([(c["type"], c.get("action")) for c in commands], [("stop", "req-1.0"), ("outcome", None)])
        self.assertTrue(commands[-1]["ok"])
        flow = task["flow"]
        self.assertEqual((flow["step"], flow["paused"], flow["open"], flow["reason"]),
                         ("blocked", True, [], flowy_events.PAUSE_REASON))
        self.assertEqual(flow["before"], before)
        self.assertEqual((task["stage"], task["note"]), ("blocked", flowy_events.PAUSE_REASON))
        later = "2026-12-27T15:30:00"
        again, commands = step(new, request("req-9", "retry", task=1), later)
        task = again["tasks"]["1"]
        self.assertEqual((task["attempt"], task["flow"]["step"], task["note"]), (2, "branch", ""))
        self.assertEqual(task.get("run"), {"started": NOW})
        old = deepcopy(new)
        del old["tasks"]["1"]["run"]
        legacy, _ = step(old, request("req-9", "retry", task=1), later)
        self.assertEqual(legacy["tasks"]["1"].get("run"), {"started": later})
        self.assertNotIn("paused", task["flow"])
        self.assertNotIn("paused", task["flow"].get("before", {}))
        self.assertEqual(kinds(commands, "launch")[0]["id"], "req-9.0")
        waiting = {"feature": "f", "task": "1", "attempt": 1, "step": "waiting", "open": [], "count": 1,
                   "continuation": {"id": "q-1", "kind": "red", "step": "red", "question": 1}}
        done = {"feature": "f", "task": "1", "attempt": 1, "step": "done", "open": [], "count": 1}
        paused, _ = step(state, change("sc-2", op="pause", task="1"), NOW)
        merged, _ = started()
        merged["tasks"]["1"]["stage"] = "merged"
        for name, refused in (("no flow", state_with()), ("waiting", state_with(waiting, 1)),
                              ("done", state_with(done, 1, "pr-review")), ("already paused", paused),
                              ("merged", merged)):
            with self.subTest(name):
                kept = deepcopy(refused)
                new, commands = step(refused, change("sc-3", op="pause", task="1"), NOW)
                commands = [c for c in commands if c["type"] != "wrapup"]
                self.assertEqual([(c["type"], c["ok"]) for c in commands], [("outcome", False)])
                self.assertTrue(commands[0]["reason"])
                self.assertEqual(new["tasks"], kept["tasks"])


class RetryTest(unittest.TestCase):
    def test_retry_of_a_running_flow_stops_its_actions(self):
        state, _ = started()
        new, commands = step(state, request("req-2", "retry", task=1), NOW)
        self.assertEqual([(c["type"], c.get("action")) for c in commands if c["type"] != "outcome"],
                         [("stop", "req-1.0"), ("launch", "req-2.0")])
        self.assertEqual(new["tasks"]["1"]["attempt"], 2)
        self.assertEqual(flow_of(new)["attempt"], 2)

    def test_retry_of_a_blocked_flow_clears_the_stop_need(self):
        flow = {"feature": "f", "task": "1", "attempt": 1, "step": "final", "count": 3,
                "open": [{"id": "f.0", "kind": "final", "status": "started", "timeout": 30}]}
        blocked, _ = step(state_with(flow, 1), result("r1", "f.0", "final-checked", ok=False), NOW)
        self.assertEqual([n["id"] for n in blocked["needs"]], ["stop-1-a1"])
        new, commands = step(blocked, request("req-3", "retry", task=1), NOW)
        self.assertEqual(new["needs"], [])
        self.assertEqual(kinds(commands, "launch")[0]["kind"], "final")

    def test_retry_failures(self):
        done = {"feature": "f", "task": "1", "attempt": 1, "step": "done", "open": [], "count": 1}
        for name, state, event in (
                ("no flow", state_with(), request("r", "retry", task=1)),
                ("done flow", state_with(done, 1), request("r", "retry", task=1)),
                ("closed task", state_with(done, 1, "closed"), request("r", "retry", task=1)),
                ("unknown task", state_with(), request("r", "retry", task=7))):
            with self.subTest(name), self.assertRaises(ValueError):
                step(state, event, NOW)


class BoardStageTest(unittest.TestCase):
    def test_task_fields_and_stamp(self):
        state = state_with(None, 0, "todo")
        new, commands = step(state, change("sc-1", op="task", task="1", set={"stage": "pr-review", "pr": 721}), NOW)
        task = new["tasks"]["1"]
        self.assertEqual((task["stage"], task["pr"], task["updated"]), ("pr-review", 721, NOW))
        self.assertEqual(commands, [{"id": "sc-1.c0", "type": "outcome", "task": "1", "input": "sc-1", "ok": True}])

    def test_an_unregistered_task_is_created_with_todo_and_the_stamps(self):
        new, commands = step(state_with(), change("sc-1", op="task", task="2", set={
            "title": "two", "branch": "b2", "depends": ["1"], "flowy_version": "1.2"}), NOW)
        self.assertEqual(new["tasks"]["2"], {"stage": "todo", "created": NOW, "updated": NOW, "title": "two",
                                             "branch": "b2", "depends": [1], "flowy_version": "1.2"})
        self.assertEqual(commands[-1]["ok"], True)
        new, _ = step(state_with(), change("sc-2", op="task", task="3", set={"title": "t"}), NOW)
        self.assertEqual((new["tasks"]["3"]["stage"], "attempt" in new["tasks"]["3"]), ("todo", False))

    def test_pr_and_issue_are_cleared_by_an_empty_string(self):
        state = state_with()
        state["tasks"]["1"].update(pr=7, issue=3, title="t")
        new, _ = step(state, change("sc-1", op="task", task="1", set={"pr": "", "issue": ""}), NOW)
        self.assertEqual(sorted(new["tasks"]["1"]), ["attempt", "stage", "title", "updated"])
        with self.assertRaises(ValueError):
            step(state, change("sc-2", op="task", task="1", set={"pr": "x"}), NOW)

    def test_an_accepted_request_names_its_id_in_the_outcome(self):
        state = feature_state({1: {}}, stage="todo")
        state["coordinator"]["seq"] = 6
        _, commands = step(state, request("req-1", "revise-plan", text="more"), NOW)
        self.assertEqual(commands[-1]["value"], "r7")
        _, commands = step(state, change("sc-1", op="stage", stage="planning"), NOW)
        self.assertNotIn("value", commands[-1])

    def test_feature_stage_and_phase(self):
        new, _ = step(state_with(), change("sc-1", op="stage", stage="in-progress"), NOW)
        new, _ = step(new, change("sc-2", op="phase", phase="running"), NOW)
        self.assertEqual((new["stage"], new["phase"]), ("in-progress", "running"))

    def test_failures(self):
        for name, event in (
                ("unknown stage", change("s", op="task", task="1", set={"stage": "weird"})),
                ("unknown key", change("s", op="task", task="1", set={"flow": {}})),
                ("empty set", change("s", op="task", task="1", set={})),
                ("task number is not a number", change("s", op="task", task="x", set={"stage": "todo"})),
                ("new task without a valid value", change("s", op="task", task="8", set={"stage": "weird"})),
                ("bad feature stage", change("s", op="stage", stage="weird")),
                ("bad phase", change("s", op="phase", phase="weird")),
                ("op of the feature level", change("s", op="need", need={}))):
            with self.subTest(name), self.assertRaises(ValueError):
                step(state_with(), event, NOW)


class CleanupEmissionTest(unittest.TestCase):
    def cleanups(self, commands):
        return [(c["type"], c["task"], c["what"]) for c in commands if c["type"] == "cleanup"]

    def test_a_task_that_ends_emits_exactly_one_session_cleanup(self):
        for name, ending in (("merged", lambda s: step(s, pr_state("pr-1-44-aa", "merged", "passed"), NOW)),
                             ("pr closed", lambda s: step(s, pr_state("pr-1-44-aa", "closed", "passed"), NOW)),
                             ("board closed", lambda s: step(s, change("sc-1", op="task", task="1",
                                                                       set={"stage": "closed"}), NOW)),
                             ("board released", lambda s: step(s, change("sc-1", op="task", task="1",
                                                                         set={"stage": "released"}), NOW))):
            with self.subTest(name):
                state, _ = started()
                state["tasks"]["1"]["pr"] = 44
                new, commands = ending(state)
                self.assertEqual(self.cleanups(commands), [("cleanup", "1", "session")])
                self.assertEqual(len([c for c in new["coordinator"]["outbox"] if c["type"] == "cleanup"]), 1)

    def test_a_pr_poll_timer_emits_a_merged_cleanup_while_one_is_owed(self):
        def polled(task1, **extra):
            state = feature_state({1: dict({"pr": 41, "attempt": 1}, **task1),
                                   2: {"pr": 44, "attempt": 1, "stage": "pr-review"}}, **extra)
            state["coordinator"]["pr_poll"] = 120
            armed, _ = step(state, change("sc-1", op="sync"), NOW)
            [event] = [e for e in due_inputs(armed, at(120)) if e["data"]["kind"] == "pr-poll"]
            return step(armed, event, at(120))[1]

        def merged(commands):
            return [(c["task"], c["what"]) for c in commands if c["type"] == "cleanup" and c["what"] == "merged"]

        for name, task1, want in (("missing", {"stage": "merged"}, [("1", "merged")]),
                                  ("pending", {"stage": "merged", "cleanup": {"status": "pending"}}, [("1", "merged")]),
                                  ("blocked", {"stage": "merged", "cleanup": {"status": "blocked"}}, [("1", "merged")]),
                                  ("released", {"stage": "released"}, [("1", "merged")]),
                                  ("done", {"stage": "merged", "cleanup": {"status": "done"}}, []),
                                  ("off", {"stage": "merged", "cleanup": {"status": "off"}}, []),
                                  ("closed", {"stage": "closed"}, [])):
            with self.subTest(name):
                self.assertEqual(merged(polled(task1)), want)

    def test_a_task_that_is_terminal_already_emits_none(self):
        state, _ = started()
        state["tasks"]["1"]["stage"] = "merged"
        new, commands = step(state, change("sc-1", op="task", task="1", set={"stage": "released"}), NOW)
        self.assertEqual(self.cleanups(commands), [])

    def test_a_live_task_between_actions_emits_none(self):
        state, commands = started()
        self.assertEqual(self.cleanups(commands), [])
        new, commands = step(state, change("sc-1", op="task", task="1", set={"stage": "blocked"}), NOW)
        self.assertEqual(self.cleanups(commands), [])
        new, commands = step(state, change("sc-2", op="task", task="1", set={"note": "x"}), NOW)
        self.assertEqual(self.cleanups(commands), [])


class ReplayTest(unittest.TestCase):
    def test_every_handled_input_is_a_noop_the_second_time(self):
        state, _ = started()
        events = [result("r1", "req-1.0", "branch-ready"), change("sc-1", op="stage", stage="in-progress"),
                  request("req-2", "retry", task=1), result("r-stale", "nope", "x")]
        for event in events:
            with self.subTest(event["id"]):
                state, first = step(state, event, NOW)
                again, commands = step(state, event, "2027-01-01T00:00:00")
                self.assertEqual((again, commands), (state, []))

    def test_replay_after_a_crash_keeps_the_saved_state(self):
        state, commands = started()
        self.assertTrue(commands)
        seen = deepcopy(state)
        again, commands = step(seen, request("req-1", "start-task", task=1, config=CONFIG), NOW)
        self.assertEqual((again, commands), (seen, []))

    def test_seen_keeps_the_last_500(self):
        state = state_with(seen=[f"i{n}" for n in range(500)])
        new, _ = step(state, change("sc-1", op="stage", stage="todo"), NOW)
        self.assertEqual((len(new["coordinator"]["seen"]), new["coordinator"]["seen"][0],
                          new["coordinator"]["seen"][-1]), (500, "i1", "sc-1"))

    def test_a_replay_is_checked_before_the_input_is_trusted(self):
        with self.assertRaises(ValueError):
            step(state_with(seen=["x"]), dict(change("x", op="stage", stage="todo"), v="9"), NOW)


class PurityTest(unittest.TestCase):
    def test_no_io_and_no_mutation(self):
        state, _ = started()
        events = [result("r1", "req-1.0", "branch-ready"), request("req-2", "retry", task=1),
                  change("sc-1", op="task", task="1", set={"stage": "closed"}),
                  result("r-bad", "nope", "x")]
        for event in events:
            with self.subTest(event["id"]), ExitStack() as stack:
                before = deepcopy((state, event))
                for target in ("builtins.open", "io.open", "subprocess.Popen", "time.time", "time.sleep",
                               "random.random", "socket.socket", "os.stat"):
                    stack.enter_context(patch(target, side_effect=AssertionError(target)))
                first = step(state, event, NOW)
                self.assertEqual(first, step(state, event, NOW))
                self.assertEqual((state, event), before)
                self.assertIsNot(first[0], state)

    def test_returned_state_shares_nothing_with_the_input(self):
        state, _ = started()
        new, _ = step(state, result("r-x", "nope", "x"), NOW)
        new["tasks"]["1"]["flow"]["open"].clear()
        self.assertTrue(state["tasks"]["1"]["flow"]["open"])

    def test_module_imports_nothing_that_does_io(self):
        tree = ast.parse((ROOT / "bin/flowy_step.py").read_text())
        names = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                names |= {a.name.split(".")[0] for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                names.add((node.module or "").split(".")[0])
        self.assertEqual(names, {"re", "copy", "datetime", "hashlib", "flowy_flow", "flowy_schedule",
                                 "flowy_feature_pr_state"})

    def test_decide_is_still_the_decider(self):
        self.assertTrue(callable(flowy_flow.decide))


# --- the feature level: scheduling, requests, timers, PR state, state changes, recovery, errors

def feature_state(tasks, **extra):
    """A feature in progress; `tasks` is {n: task fields}, every task is a todo task unless it says otherwise."""
    state = {"feature": "f", "stage": "in-progress", "needs": [], "requests": [],
             "tasks": {str(n): dict({"stage": "todo", "attempt": 0}, **fields) for n, fields in tasks.items()},
             "coordinator": {"seen": [], "outbox": [], "timers": [], "seq": 0, "config": CONFIG}}
    state.update(extra)
    return state


def poke(state, id_="sc-poke", now=NOW):
    """Any input: scheduling runs after every one."""
    return step(state, change(id_, op="phase", phase="running"), now)


def launched(commands):
    return sorted((c["task"], c["kind"]) for c in kinds(commands, "launch"))


def stage_of(state, n):
    return state["tasks"][str(n)]["stage"]


class SchedulingTest(unittest.TestCase):
    def test_automatic_picks_follow_the_cap_and_the_order(self):
        state = feature_state({1: {}, 2: {}, 3: {}})
        new, commands = poke(state)
        self.assertEqual(launched(commands), [("1", "branch"), ("2", "branch")])
        self.assertEqual([stage_of(new, n) for n in (1, 2, 3)], ["implementation", "implementation", "todo"])
        self.assertEqual([new["tasks"][n]["attempt"] for n in "123"], [1, 1, 0])
        self.assertEqual(len({c["id"] for c in commands}), len(commands))  # two tasks, no id twice

    def test_the_cap_comes_from_the_coordinator_block(self):
        for cap, want in ((1, 1), (3, 3), (0, 1), ("x", 1)):  # a bad cap is the safe 1
            with self.subTest(cap):
                state = feature_state({1: {}, 2: {}, 3: {}})
                state["coordinator"]["cap"] = cap
                self.assertEqual(len(kinds(poke(state)[1], "launch")), want)

    def test_a_free_slot_starts_the_next_task(self):
        state, _ = poke(feature_state({1: {}, 2: {}, 3: {}}))
        new, commands = step(state, change("sc-2", op="task", task="1", set={"stage": "closed"}), NOW)
        self.assertEqual(launched(commands), [("3", "branch")])

    def test_dependencies_must_be_merged_or_released(self):
        for dep_stage, started in (("todo", False), ("implementation", False), ("merged", True), ("released", True)):
            with self.subTest(dep_stage):
                state = feature_state({1: {"stage": dep_stage, "attempt": 1}, 2: {"depends": [1]}})
                _, commands = poke(state)
                self.assertEqual(launched(commands), [("2", "branch")] if started else [])

    def test_a_merge_starts_the_dependent_task_in_the_same_step(self):
        state, commands = poke(feature_state({1: {}, 2: {"depends": [1]}}))
        self.assertEqual(launched(commands), [("1", "branch")])
        new, commands = step(state, change("sc-2", op="task", task="1", set={"stage": "merged"}), NOW)
        self.assertEqual(launched(commands), [("2", "branch")])

    def test_a_closed_dependency_raises_a_need(self):
        state = feature_state({1: {"stage": "closed"}, 2: {"depends": [1]}})
        new, commands = poke(state)
        self.assertEqual(launched(commands), [])
        self.assertEqual([n["id"] for n in new["needs"]], ["dep-2"])
        self.assertEqual(kinds(commands, "notify")[0]["need"]["id"], "dep-2")
        _, again = poke(new, "sc-poke2")
        self.assertEqual(kinds(again, "notify"), [])  # asked once
        done, commands = step(new, change("sc-a", op="answer", id="dep-2", text="drop dependency"), NOW)
        self.assertEqual((done["tasks"]["2"]["depends"], launched(commands), done["needs"]),
                         ([], [("2", "branch")], []))  # applied and started by the answer itself

    def test_a_close_task_answer_is_asked_again_and_not_applied_by_the_coordinator(self):
        state = feature_state({1: {"stage": "closed"}, 2: {"depends": [1]}})
        new, _ = poke(state)
        self.assertEqual([n["id"] for n in new["needs"]], ["dep-2"])
        done, commands = step(new, change("sc-a", op="answer", id="dep-2", text="close task 2"), NOW)
        self.assertEqual(stage_of(done, 2), "todo")
        self.assertEqual(launched(commands), [])
        need = next(n for n in done["needs"] if n["id"] == "dep-2")
        self.assertNotIn("answer", need)
        self.assertNotIn("answered", need)
        self.assertIn("flowy-state", done["tasks"]["2"].get("note", ""))
        self.assertIn("answer", done["tasks"]["2"].get("note", ""))

    def test_an_open_plan_approval_stops_automatic_picks(self):
        for need_id in ("approve-plan", "plan-ok"):
            with self.subTest(need_id):
                state = feature_state({1: {}}, needs=[{"id": need_id, "text": "ok?", "task": None, "since": NOW}])
                new, commands = poke(state)
                self.assertEqual(launched(commands), [])
                state["needs"] = []
                self.assertEqual(launched(poke(state)[1]), [("1", "branch")])

    def test_automatic_picks_need_a_feature_in_progress(self):
        for stage in ("todo", "planning", "release-ready", "closed"):
            with self.subTest(stage):
                self.assertEqual(launched(poke(feature_state({1: {}}, stage=stage))[1]), [])

    def test_the_budget_stops_automatic_picks_not_requests(self):
        for cost, stopped in (({"total": 15.0}, False), ({"total": 15.5}, True), ({"error": "no reader"}, True),
                              (None, True)):
            with self.subTest(cost):
                state = feature_state({1: {}, 2: {}}, budget_usd=10)
                state["coordinator"]["cost"] = cost
                new, commands = poke(state)
                self.assertEqual(launched(commands), [] if stopped else [("1", "branch"), ("2", "branch")])
                self.assertEqual([n["id"] for n in new["needs"]], ["budget"] if stopped else [])
                if stopped:
                    new, commands = step(new, request("req-1", "start-task", task=2), NOW)
                    self.assertEqual(launched(commands), [("2", "branch")])  # a request is the developer's choice

    def test_a_budget_answer_is_applied(self):
        state = feature_state({1: {}}, budget_usd=10)
        state["coordinator"]["cost"] = {"total": 20.0}
        new, _ = poke(state)
        option = new["needs"][0]["options"][0]
        self.assertEqual(option, "raise the budget to $21")
        done, commands = step(new, change("sc-a", op="answer", id="budget", text=option), NOW)
        self.assertEqual((done["budget_usd"], done["needs"], launched(commands)), (21.0, [], [("1", "branch")]))

    def test_requests_wait_for_a_slot_and_start_in_order(self):
        state = feature_state({1: {}, 2: {}, 3: {}}, stage="todo")
        state["coordinator"]["cap"] = 1
        state, commands = step(state, request("req-1", "start-task", task=1), NOW)
        self.assertEqual(launched(commands), [("1", "branch")])
        self.assertEqual(commands[0]["id"], "req-1.0")
        for rid in ("req-2", "req-3"):
            state, commands = step(state, request(rid, "start-task", task=int(rid[-1])), NOW)
            self.assertEqual(launched(commands), [])
        self.assertEqual([(r["id"], r["status"]) for r in state["requests"]],
                         [("r1", "done"), ("r2", "open"), ("r3", "open")])
        self.assertEqual(state["requests"][1]["waiting"], "queued: 1 of 1 running")
        state, commands = step(state, change("sc-1", op="task", task="1", set={"stage": "closed"}), NOW)
        self.assertEqual(launched(commands), [("2", "branch")])  # the older request first
        self.assertEqual([r["status"] for r in state["requests"]], ["done", "done", "open"])

    def test_schedule_stores_the_closed_reason(self):
        state, _ = poke(feature_state({1: {}}))  # task 1 runs: its flow is at the branch step
        state["requests"].append({"id": "r9", "kind": "start-task", "payload": {"task": 1}, "status": "open",
                                  "waiting": "queued: 1 of 1 running"})
        new, commands = poke(state, "sc-poke2")
        by_id = {r["id"]: r for r in new["requests"]}
        self.assertEqual(by_id["r9"]["status"], "done")
        self.assertEqual(by_id["r9"].get("closed"), "already running (step branch)")
        self.assertNotIn("waiting", by_id["r9"])
        self.assertEqual(launched(commands), [])

    def test_a_request_waits_for_its_dependencies_unless_forced(self):
        state = feature_state({1: {}, 2: {"depends": [1]}}, stage="todo")
        waiting, commands = step(state, request("req-1", "start-task", task=2), NOW)
        self.assertEqual((launched(commands), waiting["requests"][0]["waiting"]), ([], "waits for task 1"))
        forced, commands = step(state, request("req-2", "start-task", task=2, force=True), NOW)
        self.assertEqual(launched(commands), [("2", "branch")])
        merged, commands = step(waiting, change("sc-1", op="task", task="1", set={"stage": "merged"}), NOW)
        self.assertEqual(launched(commands), [("2", "branch")])

    def test_a_request_waits_for_the_plan_approval(self):
        state = feature_state({1: {}}, stage="todo", needs=[{"id": "approve-plan", "text": "ok?", "task": None,
                                                              "since": NOW}])
        waiting, commands = step(state, request("req-1", "start-task", task=1), NOW)
        self.assertEqual((launched(commands), waiting["requests"][0]["waiting"]),
                         ([], "waits for the plan approval"))

    def test_a_request_for_a_started_task_is_rejected(self):
        state, _ = poke(feature_state({1: {}}))
        with self.assertRaises(ValueError):
            step(state, request("req-1", "start-task", task=1), NOW)

    def test_a_retry_of_a_stopped_flow_waits_for_a_slot(self):
        state, _ = poke(feature_state({1: {}, 2: {}}))
        state["coordinator"]["cap"] = 1
        state, _ = step(state, change("sc-1", op="task", task="1", set={"stage": "blocked"}), NOW)
        self.assertEqual(stage_of(state, 2), "implementation")
        waiting, commands = step(state, request("req-1", "retry", task=1), NOW)
        self.assertEqual((launched(commands), waiting["requests"][0]["status"]), ([], "open"))
        freed, commands = step(waiting, change("sc-2", op="task", task="2", set={"stage": "closed"}), NOW)
        self.assertEqual((launched(commands), freed["tasks"]["1"]["attempt"]), ([("1", "branch")], 2))

    def test_tasks_with_an_unusual_key_are_never_picked(self):
        state = feature_state({"3a": {}, "01": {}})
        self.assertEqual(launched(poke(state)[1]), [])


class RequestRecordTest(unittest.TestCase):
    def test_requests_are_recorded_with_the_sequence_number(self):
        state = feature_state({1: {}}, stage="todo")
        state["coordinator"]["seq"] = 6
        state, commands = step(state, request("req-1", "add-task", title="t", what="w", depends_on=[1]), NOW)
        self.assertEqual(state["requests"], [{"id": "r7", "kind": "add-task", "status": "open", "since": NOW,
                                              "payload": {"title": "t", "what": "w", "depends_on": [1]}}])
        self.assertEqual([(c["type"], c["ok"]) for c in commands], [("outcome", True)])
        state, _ = step(state, request("req-2", "revise-plan", text="more tests"), NOW)
        self.assertEqual([(r["id"], r["kind"]) for r in state["requests"]], [("r7", "add-task"),
                                                                              ("r8", "revise-plan")])
        done, commands = step(state, change("sc-1", op="request-done", rid="r7"), NOW)
        self.assertEqual([r["status"] for r in done["requests"]], ["done", "open"])
        _, commands = step(done, change("sc-2", op="request-done", rid="r99"), NOW)
        self.assertFalse(commands[0]["ok"])


class OutboxTest(unittest.TestCase):
    def test_commands_are_stored_in_the_outbox_with_the_state(self):
        state, commands = started()
        self.assertEqual(state["coordinator"]["outbox"], commands)
        new, more = step(state, result("t1-a1-aa", "req-1.0", "branch-ready"), NOW)
        self.assertEqual(new["coordinator"]["outbox"], commands + more)
        again, none = step(new, result("t1-a1-aa", "req-1.0", "branch-ready"), NOW)
        self.assertEqual((again, none), (new, []))  # a replay adds nothing to the outbox

    def test_done_commands_leave_the_outbox(self):
        state, commands = started()
        left = outbox_done(state, [commands[0]["id"]])
        self.assertEqual(left["coordinator"]["outbox"], commands[1:])
        self.assertEqual(state["coordinator"]["outbox"], commands)  # the argument is not changed
        self.assertEqual(outbox_done(left, ["nope"]), left)


def at(seconds, base=NOW):
    return (datetime.fromisoformat(base) + timedelta(seconds=seconds)).isoformat()


def poll_state(fact=120, **extra):
    state = feature_state({1: {"pr": 7, "stage": "pr-review"}, 2: {"pr": 8, "stage": "merged"}}, **extra)
    if fact is not None:
        state["coordinator"]["pr_poll"] = fact
    return state


def poll_timers(state):
    return [t for t in state["coordinator"]["timers"] if t.get("kind") == "pr-poll"]


class TimerTest(unittest.TestCase):
    def test_each_open_action_has_an_action_timeout(self):
        state, _ = started()
        self.assertEqual(state["coordinator"]["timers"],
                         [{"id": "to-req-1.0", "due": "2026-12-27T14:00:30", "kind": "action-timeout", "task": "1",
                           "action": "req-1.0"}])
        new, _ = step(state, result("t1-a1-aa", "req-1.0", "branch-ready"), "2026-12-27T14:05:00")
        self.assertEqual([(t["id"], t["due"]) for t in new["coordinator"]["timers"]],
                         [("to-t1-a1-aa.0", "2026-12-27T14:05:30")])  # the closed action's timer is gone
        stopped, _ = step(new, change("sc-1", op="task", task="1", set={"stage": "closed"}), NOW)
        self.assertEqual(stopped["coordinator"]["timers"], [])

    def test_timers_follow_the_clock_given_to_step(self):
        for now, due in (("2026-12-27T23:59:50", "2026-12-28T00:00:20"), ("2026-12-27T14:00:00.250000",
                                                                         "2026-12-27T14:00:30.250000")):
            with self.subTest(now):
                self.assertEqual(started_at(now)["coordinator"]["timers"][0]["due"], due)

    def test_due_timers_become_inputs(self):
        state, _ = started()
        self.assertEqual(due_inputs(state, "2026-12-27T14:00:29"), [])
        [event] = due_inputs(state, "2026-12-27T14:00:30")
        self.assertEqual(event, {"v": "coord-1", "id": "timer-to-req-1.0-20261227140030", "type": "timer", "feature": "f",
                                 "task": "1", "ts": "2026-12-27T14:00:30",
                                 "data": {"timer": "to-req-1.0", "kind": "action-timeout"}})

    def test_a_timer_that_is_due_again_gets_a_new_input_id_and_fires_again(self):
        state, _ = started()
        [first] = due_inputs(state, "2026-12-27T14:00:30")
        again = deepcopy(state)
        again["coordinator"]["timers"][0]["due"] = "2026-12-27T14:05:30"  # the re-added timer of the same action
        again["coordinator"]["seen"].append(first["id"])  # the first firing was handled
        [second] = due_inputs(again, "2026-12-27T14:06:00")
        self.assertNotEqual(first["id"], second["id"])
        self.assertLessEqual(len(second["id"]), 100)
        new, commands = step(again, second, "2026-12-27T14:06:00")
        self.assertEqual(new["coordinator"]["timers"] and new["coordinator"]["timers"][0]["due"] != "2026-12-27T14:05:30", True)
        self.assertIn(("stop", "req-1.0"), [(c["type"], c["action"]) for c in commands if c["type"] == "stop"])

    def test_the_timeout_recovers_a_flow_stuck_on_an_unknown_result(self):
        state, _ = started()
        lost, commands = step(state, result("t1-a1-zz", "req-1.9", "branch-ready"), NOW)  # ignored, no signal
        self.assertEqual((commands, flow_of(lost)["step"]), ([], "branch"))
        [event] = due_inputs(lost, "2026-12-27T14:01:00")
        new, commands = step(lost, event, "2026-12-27T14:01:00")
        self.assertEqual([(c["type"], c["action"]) for c in commands if c["type"] != "outcome"],
                         [("stop", "req-1.0"), ("launch", "timer-to-req-1.0-20261227140030.0")])
        self.assertEqual(flow_of(new)["retries"], {"branch": 1})
        self.assertEqual([t["id"] for t in new["coordinator"]["timers"]], ["to-timer-to-req-1.0-20261227140030.0"])
        again, _ = step(new, due_inputs(new, "2026-12-27T14:02:00")[0], "2026-12-27T14:02:00")
        self.assertEqual(flow_of(again)["step"], "failed")  # the second timeout fails it: a retry limit
        self.assertEqual(again["tasks"]["1"]["stage"], "failed")

    def test_a_timer_of_a_closed_action_or_a_missing_timer_changes_nothing(self):
        state, _ = started()
        moved, _ = step(state, result("t1-a1-aa", "req-1.0", "branch-ready"), NOW)
        stale = due_inputs(state, "2026-12-27T14:01:00")[0]
        new, commands = step(moved, stale, "2026-12-27T14:01:00")
        self.assertEqual(commands, [])
        self.assertEqual(flow_of(new), flow_of(moved))
        self.assertEqual(new["coordinator"]["timers"], moved["coordinator"]["timers"])

    def test_a_wake_timer_is_consumed_and_scheduling_runs(self):
        state = feature_state({1: {}})
        state["coordinator"]["timers"] = [{"id": "wake-1", "due": NOW, "kind": "wake", "task": "1"}]
        event = dict(inp("timer", "timer-wake-1", timer="wake-1", kind="wake"))
        new, commands = step(state, event, NOW)
        self.assertEqual((launched(commands), [t["kind"] for t in new["coordinator"]["timers"]]),
                         ([("1", "branch")], ["action-timeout"]))

    def test_malformed_timer_inputs_are_rejected(self):
        state, _ = started()
        for data in ({}, {"timer": "x"}, {"timer": "x", "kind": "other"}, {"timer": 3, "kind": "wake"}):
            with self.subTest(data), self.assertRaises(ValueError):
                step(state, dict(inp("timer", "timer-x"), data=data), NOW)

    def test_a_pr_poll_timer_is_armed_while_a_task_pr_is_open(self):
        want = [{"id": "pr-poll", "kind": "pr-poll", "due": at(120)}]
        new, _ = step(poll_state(), change("sc-1", op="sync"), NOW)
        self.assertEqual(poll_timers(new), want)
        self.assertNotIn("task", poll_timers(new)[0])
        later, _ = step(new, change("sc-2", op="sync"), at(50))
        self.assertEqual(poll_timers(later), want)  # a later step keeps the same due
        for name, state, expect in (
                ("every PR ended", feature_state({1: {"pr": 7, "stage": "merged"}, 2: {"pr": 8, "stage": "closed"}},
                                                 ), []),
                ("no fact", poll_state(None), []),
                ("zero", poll_state(0), want), ("text", poll_state("60"), want), ("bool", poll_state(True), want),
                ("held", poll_state(approval_required=True), want)):
            with self.subTest(name):
                if name == "every PR ended":
                    state["coordinator"]["pr_poll"] = 120
                    state["coordinator"]["timers"] = [{"id": "pr-poll", "kind": "pr-poll", "due": at(60)}]
                got, _ = step(state, change("sc-1", op="sync"), NOW)
                self.assertEqual(poll_timers(got), expect)
        state = poll_state(60)
        self.assertEqual(poll_timers(step(state, change("sc-1", op="sync"), NOW)[0])[0]["due"], at(60))

    def test_a_due_pr_poll_polls_each_open_pr_and_arms_again(self):
        state = feature_state({1: {"pr": 7, "stage": "pr-review"}, 2: {"pr": 8, "stage": "merged"},
                               4: {"pr": 9, "stage": "testing"}})
        state["coordinator"]["pr_poll"] = 120
        armed, _ = step(state, change("sc-1", op="sync"), NOW)
        self.assertEqual(due_inputs(armed, at(119)), [])
        events = due_inputs(armed, at(120))
        self.assertEqual(len(events), 1)
        [event] = events
        self.assertEqual(event["data"], {"timer": "pr-poll", "kind": "pr-poll", "due": at(120)})
        self.assertNotIn("task", event)
        new, commands = step(armed, event, at(120))
        self.assertEqual([(c["task"], c["pr"]) for c in kinds(commands, "poll-pr")], [("1", 7), ("4", 9)])
        self.assertEqual(poll_timers(new), [{"id": "pr-poll", "kind": "pr-poll", "due": at(240)}])
        self.assertNotIn(event["id"], new["coordinator"]["seen"])
        self.assertEqual(new["coordinator"]["seq"], armed["coordinator"]["seq"] + 1)
        again, more = step(new, event, at(121))  # the replay carries the old due
        self.assertEqual(kinds(more, "poll-pr"), [])
        self.assertEqual(poll_timers(again), poll_timers(new))

    def test_a_poll_that_brought_nothing_is_tried_again_and_a_merge_starts_the_dependent_task(self):
        flow = {"feature": "f", "task": "1", "attempt": 1, "step": "done", "open": [], "count": 9, "pr": 7}
        state = feature_state({1: {"pr": 7, "stage": "pr-review", "attempt": 1, "flow": dict(flow, config=CONFIG)},
                               2: {"depends": [1]}})
        state["coordinator"]["pr_poll"] = 120
        armed, _ = step(state, change("sc-1", op="sync"), NOW)
        firing = due_inputs(armed, at(120))
        self.assertEqual(len(firing), 1)
        [first] = firing
        one, commands = step(armed, first, at(120))
        self.assertEqual([(c["task"], c["pr"]) for c in kinds(commands, "poll-pr")], [("1", 7)])
        firing = due_inputs(one, at(240))
        self.assertEqual(len(firing), 1)
        [second] = firing
        self.assertNotEqual(first["id"], second["id"])  # gh failed: no pr-state came
        two, commands = step(one, second, at(240))
        self.assertEqual([(c["task"], c["pr"]) for c in kinds(commands, "poll-pr")], [("1", 7)])
        self.assertEqual(len(poll_timers(two)), 1)
        merged, commands = step(two, pr_state("pr-1-7-aa", "merged", "passed", pr=7), at(250))
        self.assertEqual((stage_of(merged, 1), launched(commands)), ("merged", [("2", "branch")]))
        self.assertEqual(poll_timers(merged), [])

    def test_pr_poll_firings_do_not_push_other_ids_out_of_seen(self):
        state = feature_state({1: {"pr": 7, "stage": "pr-review"}})
        state["coordinator"]["pr_poll"] = 120
        state, _ = step(state, change("sc-old", op="sync"), NOW)
        self.assertIn("sc-old", state["coordinator"]["seen"])
        clock = 0
        for _ in range(flowy_step.SEEN_MAX + 1):
            clock += 120
            events = due_inputs(state, at(clock))
            self.assertEqual(len(events), 1)
            state, _ = step(state, events[0], at(clock))
        self.assertIn("sc-old", state["coordinator"]["seen"])
        again, commands = step(state, change("sc-old", op="sync"), at(clock))
        self.assertEqual((again, commands), (state, []))


def started_at(now):
    return step(state_with(), request("req-1", "start-task", task=1, config=CONFIG), now)[0]


def done_state(**task):
    flow = {"feature": "f", "task": "1", "attempt": 1, "step": "done", "open": [], "count": 9, "pr": 44}
    state = state_with(flow, 1, "pr-review")
    state["tasks"]["1"].update(pr=44, **task)
    return state


def pr_state(id_, state="open", ci="pending", unresolved=0, head="abc", pr=44, **extra):
    return dict(inp("pr-state", id_, pr=pr, state=state, head=head, ci=ci, unresolved=unresolved), **extra)


class PrStateTest(unittest.TestCase):
    def test_a_merged_pull_request_merges_the_task(self):
        new, commands = step(done_state(), pr_state("pr-1-44-aa", "merged", "passed"), NOW)
        self.assertEqual((stage_of(new, 1), new["tasks"]["1"]["updated"],
                          [(c["type"], c["what"]) for c in commands if c["type"] != "wrapup"]),
                         ("merged", NOW, [("cleanup", "session")]))
        self.assertEqual(new["tasks"]["1"]["pr_state"],
                         {"head": "abc", "state": "merged", "ci": "passed", "unresolved": 0})

    def test_a_merge_ends_a_flow_that_still_runs(self):
        state, _ = started()
        state["tasks"]["1"]["pr"] = 44
        new, commands = step(state, pr_state("pr-1-44-aa", "merged", "passed"), NOW)
        self.assertEqual((stage_of(new, 1), flow_of(new)["step"], flow_of(new)["open"]), ("merged", "done", []))
        self.assertEqual([(c["type"], c.get("action")) for c in commands if c["type"] != "wrapup"],
                         [("stop", "req-1.0"), ("cleanup", None)])
        self.assertEqual([t for t in new["coordinator"]["timers"] if t["kind"] != "wrapup"], [])

    def test_a_merge_starts_a_dependent_task(self):
        state = feature_state({1: {"pr": 44, "attempt": 1, "stage": "pr-review",
                                   "flow": {"feature": "f", "task": "1", "attempt": 1, "step": "done", "open": [],
                                            "count": 1, "pr": 44, "config": CONFIG}},
                               2: {"depends": [1]}})
        new, commands = step(state, pr_state("pr-1-44-aa", "merged", "passed"), NOW)
        self.assertEqual(launched(commands), [("2", "branch")])

    def test_a_merge_updates_the_feature_pr_in_the_background_when_it_has_work(self):
        state = done_state()
        state.update(branch="feature/x", github_repo="o/r")
        new, commands = step(state, pr_state("pr-1-44-aa", "merged", "passed"), NOW)
        self.assertEqual([(c["type"], c["task"]) for c in commands if c["type"] != "wrapup"],
                         [("feature-pr", "1"), ("cleanup", "1")])
        self.assertEqual([c for c in new["coordinator"]["outbox"] if c["type"] != "wrapup"],
                         [c for c in commands if c["type"] != "wrapup"])
        for name, extra in (("no feature branch", {"github_repo": "o/r"}), ("no repo", {"branch": "b"}),
                            ("feature released", {"branch": "b", "github_repo": "o/r", "stage": "released"})):
            with self.subTest(name):
                bare = done_state()
                bare.update(extra)
                self.assertEqual(kinds(step(bare, pr_state("pr-1-44-aa", "merged", "passed"), NOW)[1], "feature-pr"), [])
        new, commands = step(state, pr_state("pr-1-44-bb", ci="failed"), NOW)  # an open PR changes nothing for it
        self.assertEqual(kinds(commands, "feature-pr"), [])

    def test_a_task_issue_that_is_not_a_number_does_not_break_the_merge(self):
        state = done_state(issue="abc")  # every task shipped and a PR recorded: the rule reads the issues
        state.update(branch="feature/x", github_repo="o/r", pr=5, pr_issues="")
        new, commands = step(state, pr_state("pr-1-44-aa", "merged", "passed"), NOW)
        self.assertEqual((stage_of(new, 1), kinds(commands, "feature-pr")), ("merged", []))

    def test_a_closed_pull_request_fails_the_task_by_the_existing_rule(self):
        new, commands = step(done_state(), pr_state("pr-1-44-aa", "closed"), NOW)
        self.assertEqual((stage_of(new, 1), new["tasks"]["1"]["note"]), ("failed", "PR #44 closed unmerged"))
        need = {"id": "stop-1-a1", "task": "1", "since": NOW, "text": "task 1 failed: PR #44 closed unmerged",
                "reply": "board", "options": ["close task 1", "leave it"]}
        self.assertEqual([{k: v for k, v in n.items() if k != "why"} for n in new["needs"]], [need])
        self.assertEqual([c["need"] for c in kinds(commands, "notify")], new["needs"])
        self.assertEqual(len(kinds(commands, "notify")), 1)

    def test_a_ci_change_on_a_closed_pull_request_raises_no_second_stop(self):
        first, _ = step(done_state(), pr_state("pr-1-44-aa", "closed"), NOW)
        second, commands = step(first, pr_state("pr-1-44-bb", "closed", "passed"), "2027-01-01T00:05:00")
        self.assertEqual((second["needs"], kinds(commands, "notify")), (first["needs"], []))

    def assert_no_round(self, state, commands, attempt=1):
        task = state["tasks"]["1"]
        self.assertEqual([c for c in kinds(commands, "launch") if c["kind"] == "pr-fix"], [])
        self.assertEqual(task["attempt"], attempt)
        self.assertNotIn("pr_round", task.get("flow") or {})
        self.assertNotIn("pr_open", task)

    def test_a_pr_observation_never_starts_a_round(self):
        with self.subTest("failed CI"):
            new, commands = step(done_state(), pr_state("pr-1-44-aa", ci="failed"), NOW)
            self.assert_no_round(new, commands)
            self.assertEqual(new["tasks"]["1"]["pr_state"]["ci"], "failed")
        with self.subTest("unresolved threads"):
            new, commands = step(done_state(), pr_state("pr-1-44-aa", unresolved=2), NOW)
            self.assert_no_round(new, commands)
            self.assertEqual(new["tasks"]["1"]["pr_state"]["unresolved"], 2)
        flow = {"feature": "f", "task": "1", "attempt": 1, "step": "final", "count": 3, "pr": 44,
                "open": [{"id": "f.0", "kind": "final", "status": "started", "timeout": 30}]}
        with self.subTest("failed CI while the flow runs, then the flow is done"):
            state = state_with(flow, 1, "implementation")
            state["tasks"]["1"]["pr"] = 44
            state, commands = step(state, pr_state("pr-1-44-aa", ci="failed"), NOW)
            self.assertEqual(commands, [])
            self.assertEqual(state["tasks"]["1"]["pr_state"]["ci"], "failed")
            state, commands = step(state, result("r2", "f.0", "final-checked", ok=True), NOW)
            self.assertEqual(flow_of(state)["step"], "done")
            self.assert_no_round(state, commands)
            _, commands = poke(state, "sc-later")
            self.assertEqual(kinds(commands, "launch"), [])
        with self.subTest("a budget over its cost, then raised"):
            state = done_state()
            state.update(budget_usd=10.0, stage="in-progress")
            state["tasks"]["2"] = {"stage": "todo", "attempt": 0}
            state["coordinator"] = {"cost": {"total": 20.0}}
            state, commands = step(state, pr_state("pr-1-44-aa", ci="failed"), NOW)
            self.assert_no_round(state, commands)
            state, commands = step(state, change("sc-b", op="budget", budget=100), NOW)
            self.assert_no_round(state, commands)
        for name, stop in (("paused", change("sc-1", op="pause", task="1")),
                           ("blocked by the board", change("sc-1", op="task", task="1", set={"stage": "blocked"}))):
            with self.subTest(name + " then retried"):
                state = state_with(flow, 1, "implementation")
                state["tasks"]["1"]["pr"] = 44
                state, _ = step(state, pr_state("pr-1-44-aa", ci="failed"), NOW)
                state, _ = step(state, stop, NOW)
                self.assertEqual(state["tasks"]["1"]["stage"], "blocked")
                state, commands = step(state, request("req-9", "retry", task=1), NOW)
                [launch] = kinds(commands, "launch")
                state, commands = step(state, result("r2", launch["id"], "final-checked", attempt=2, ok=True), NOW)
                self.assertEqual([c for c in kinds(commands, "launch") if c["kind"] == "pr-fix"], [])
                self.assertNotIn("pr_round", flow_of(state))
                self.assertNotIn("pr_open", state["tasks"]["1"])

    def test_a_requested_round_keeps_its_ci_flag_id_and_checks(self):
        rnd = {"round": 1, "only": [], "ci": True, "id": "round-1", "checks": ["unit"]}
        new, commands = step(done_state(), request("r", "start-task", task=1, pr_round=dict(rnd)), NOW)
        [launch] = kinds(commands, "launch")
        self.assertEqual((launch["kind"], launch["round"], launch["attempt"]), ("pr-fix", 1, 2))
        self.assertEqual(flow_of(new)["pr_round"], rnd)
        self.assertNotIn("run", done_state()["tasks"]["1"])
        self.assertEqual(new["tasks"]["1"].get("run"), {"started": NOW})
        with self.subTest("a finished task keeps its run.started"):
            state = done_state()
            state["tasks"]["1"]["run"] = {"started": "2026-12-01T00:00:00", "x": 1}
            kept, _ = step(state, request("r", "start-task", task=1, pr_round=dict(rnd)), NOW)
            self.assertEqual(kept["tasks"]["1"].get("run"), {"started": "2026-12-01T00:00:00", "x": 1})
        with self.subTest("a request without the keys stores only round and only"):
            new, _ = step(done_state(), request("r", "start-task", task=1, pr_round={"round": 1, "only": []}), NOW)
            self.assertEqual(flow_of(new)["pr_round"], {"round": 1, "only": []})
        bad = {"ci not a bool": {"ci": "yes"}, "id not a name": {"id": "a b"}, "id not a string": {"id": 5},
               "checks not a list": {"checks": "unit"}, "checks not strings": {"checks": ["unit", 3]},
               "too many checks": {"checks": [f"c{k}" for k in range(21)]}}
        for name, over in bad.items():
            with self.subTest(name), self.assertRaises(ValueError):
                step(done_state(), request("r", "start-task", task=1, pr_round={**rnd, **over}), NOW)

    def test_a_checked_round_request_is_refused_when_the_task_moved_on(self):
        rnd = {"round": 1, "only": [], "attempt": 1, "pr": 44}
        flow = flow_of(done_state())
        cases = {"another attempt": {**rnd, "attempt": 2}, "another pr": {**rnd, "pr": 99}}
        for name, bad in cases.items():
            with self.subTest(name), self.assertRaises(ValueError):
                step(done_state(), request("r", "start-task", task=1, pr_round=bad), NOW)
        for stage in ("merged", "closed"):
            with self.subTest(stage), self.assertRaises(ValueError):
                state = done_state()
                state["tasks"]["1"]["stage"] = stage
                step(state, request("r", "start-task", task=1, pr_round=dict(rnd, pr=flow.get("pr"))), NOW)

    def test_nothing_to_fix_changes_only_the_stored_observation(self):
        for ci, unresolved in (("pending", 0), ("passed", 0), ("none", 0)):
            with self.subTest(ci):
                new, commands = step(done_state(), pr_state("pr-1-44-aa", ci=ci, unresolved=unresolved), NOW)
                self.assertEqual((commands, stage_of(new, 1), new["tasks"]["1"]["attempt"]), ([], "pr-review", 1))
                self.assertEqual(new["tasks"]["1"]["pr_state"]["ci"], ci)

    def test_an_observation_equal_to_the_stored_one_is_ignored(self):
        state = done_state(pr_state={"head": "abc", "state": "open", "ci": "failed", "unresolved": 0})
        new, commands = step(state, pr_state("pr-1-44-new-id", ci="failed"), NOW)
        self.assertEqual(commands, [])
        self.assertEqual(new["tasks"], state["tasks"])  # not even `updated` moves
        self.assertEqual(new["coordinator"]["seen"], ["pr-1-44-new-id"])
        changed, commands = step(state, pr_state("pr-1-44-id2", ci="failed", head="other"), NOW)
        self.assertEqual(kinds(commands, "launch"), [])
        self.assertEqual(changed["tasks"]["1"]["pr_state"]["head"], "other")
        self.assertEqual(changed["tasks"]["1"]["attempt"], 1)

    def test_init_applies_the_config_and_the_budget_in_one_transition(self):
        state = state_with()
        state["budget_usd"] = 1.0
        state["coordinator"] = {"cost": {"total": 5.0}}
        state, _ = step(state, change("sc-i", op="init", budget=None, config=CONFIG), NOW)
        self.assertIsNone(state["budget_usd"])

    def test_other_pull_requests_and_stale_attempts_are_ignored(self):
        for name, event in (("other pr", pr_state("pr-1-45-aa", ci="failed", pr=45)),
                            ("old attempt", dict(pr_state("pr-1-44-aa", ci="failed"), attempt=0))):
            with self.subTest(name):
                new, commands = step(done_state(), event, NOW)
                self.assertEqual((commands, new["tasks"]["1"]["attempt"], new["tasks"]["1"].get("pr_state")),
                                 ([], 1, None))
                self.assertEqual(new["coordinator"]["seen"], [] if name == "old attempt" else [event["id"]])

    def test_malformed_observations_are_rejected(self):
        for name, event in (("state", pr_state("p", "weird")), ("ci", pr_state("p", ci="red")),
                            ("pr", pr_state("p", pr="x")), ("unresolved", pr_state("p", unresolved=-1)),
                            ("head", pr_state("p", head="")), ("unknown task", dict(pr_state("p"), task="9")),
                            ("no task", {k: v for k, v in pr_state("p").items() if k != "task"})):
            with self.subTest(name), self.assertRaises(ValueError):
                step(done_state(), event, NOW)


def merge_input(id_, head="h1", **over):
    data = dict(pr=44, state="open", head=head, ci="passed", unresolved=0, base="epic/x", draft=True, review="")
    data.update(over)
    event = inp("pr-state", id_, **{k: v for k, v in data.items() if v is not ...})
    return event


def merge_state(**task):
    state = done_state(finished={"attempt": 1, "open": []}, **task)
    state["branch"] = "epic/x"
    state["coordinator"]["merge_task_prs"] = True
    return state


def merges(commands):
    return [{k: c[k] for k in ("task", "pr", "head", "base")} for c in kinds(commands, "merge-pr")]


class MergeRuleTest(unittest.TestCase):
    def test_a_qualifying_pr_gets_one_merge_command_per_head(self):
        first = merge_input("pr-1-44-aa")
        state, commands = step(merge_state(), first, NOW)
        self.assertEqual(merges(commands), [{"task": "1", "pr": 44, "head": "h1", "base": "epic/x"}])
        self.assertEqual(state["tasks"]["1"]["merge"], {"head": "h1", "ts": NOW})
        again, commands = step(state, merge_input("pr-1-44-bb"), NOW)  # a CI rerun on the same head
        self.assertEqual(merges(commands), [])
        newer, commands = step(again, merge_input("pr-1-44-cc", head="h2"), NOW)
        self.assertEqual(merges(commands), [{"task": "1", "pr": 44, "head": "h2", "base": "epic/x"}])
        _, commands = step(newer, first, NOW)  # a replay of the first input
        self.assertEqual(merges(commands), [])

    def test_each_missing_fact_or_condition_means_no_merge(self):
        def setting(value):
            def edit(state):
                if value is ...:
                    del state["coordinator"]["merge_task_prs"]
                else:
                    state["coordinator"]["merge_task_prs"] = value
            return edit

        def flow(**over):
            return lambda state: state["tasks"]["1"]["flow"].update(over)

        def task_field(**over):
            return lambda state: state["tasks"]["1"].update(over)

        def add(key, value):
            return lambda state: state.setdefault(key, []).append(value)

        def req(kind, **payload):
            return add("requests", {"id": "r9", "kind": kind, "payload": dict(task=1, **payload), "status": "open",
                                    "since": NOW})

        def drop_finished(state):
            del state["tasks"]["1"]["finished"]

        open_action = {"id": "x.0", "kind": "check", "name": "lint", "status": "started", "timeout": 30}
        cases = [("setting false", setting(False), {}), ("setting absent", setting(...), {}),
                 ("no feature branch", lambda s: s.update(branch=""), {}),
                 ("base is main", lambda s: None, {"base": "main"}),
                 ("base missing", lambda s: None, {"base": ...}), ("draft missing", lambda s: None, {"draft": ...}),
                 ("review missing", lambda s: None, {"review": ...}),
                 ("flow not done", flow(step="blocked", reason="x"), {}), ("stage", task_field(stage="in-progress"), {}),
                 ("open action", flow(open=[open_action]), {}),
                 ("open start-task", req("start-task"), {}), ("open retry", req("retry"), {}),
                 ("open pr round", req("start-task", pr_round={"round": 1}), {}),
                 ("need of the task", add("needs", {"id": "stop-1-a1", "task": "1", "since": NOW, "text": "x",
                                                    "reply": "board", "options": []}), {}),
                 ("ci pending", lambda s: None, {"ci": "pending"}), ("ci failed", lambda s: None, {"ci": "failed"}),
                 ("ci none", lambda s: None, {"ci": "none"}), ("unresolved", lambda s: None, {"unresolved": 1}),
                 ("changes requested", lambda s: None, {"review": "CHANGES_REQUESTED"}),
                 ("finished missing", drop_finished, {}),
                 ("finished of another attempt", task_field(finished={"attempt": 2, "open": []}), {}),
                 ("finished with an open finding", task_field(finished={"attempt": 1, "open": ["F1"]}), {}),
                 ("review limit", task_field(review_limit=True), {}),
                 ("closed", lambda s: None, {"state": "closed"})]
        for name, edit, over in cases:
            with self.subTest(name):
                state = merge_state()
                edit(state)
                new, commands = step(state, merge_input("pr-1-44-aa", **over), NOW)
                self.assertEqual(merges(commands), [])
                self.assertNotIn("merge", new["tasks"]["1"])
        for key, bad in (("base", ""), ("base", 3), ("draft", "yes"), ("review", 1), ("review", "x" * 41)):
            with self.subTest(bad=key), self.assertRaises(ValueError):
                step(merge_state(), merge_input("pr-1-44-aa", **{key: bad}), NOW)
        new, _ = step(done_state(), merge_input("pr-1-44-aa", base=..., draft=..., review=...), NOW)
        self.assertEqual(new["tasks"]["1"]["pr_state"], {"head": "h1", "state": "open", "ci": "passed", "unresolved": 0})

    def test_a_task_held_by_a_close_is_not_merged(self):
        state = merge_state()
        state["coordinator"]["closing"] = {"1": {"since": NOW, "stopped": False}}
        new, commands = step(state, merge_input("pr-1-44-aa"), NOW)
        self.assertEqual(merges(commands), [])
        self.assertNotIn("merge", new["tasks"]["1"])

    def test_a_flow_or_record_without_strict_values_is_not_merged(self):
        def edit(fn):
            state = merge_state()
            fn(state["tasks"]["1"])
            return state
        cases = {"open missing": lambda t: t["flow"].pop("open"),
                 "flow attempt bool": lambda t: t["flow"].update(attempt=True) or t.update(attempt=1),
                 "finished attempt bool": lambda t: t.update(finished={"attempt": True, "open": []}),
                 "finished open false": lambda t: t.update(finished={"attempt": 1, "open": False})}
        for name, fn in cases.items():
            with self.subTest(name):
                _, commands = step(edit(fn), merge_input("pr-1-44-aa"), NOW)
                self.assertEqual(merges(commands), [])

    def test_a_head_tried_once_is_not_tried_again_after_another_head(self):
        state, commands = step(merge_state(), merge_input("pr-1-44-aa"), NOW)
        state, _ = step(state, merge_input("pr-1-44-bb", head="h2"), NOW)
        state, commands = step(state, merge_input("pr-1-44-cc", head="h1"), NOW)  # back to h1, another updatedAt
        self.assertEqual([c for c in merges(commands) if c["head"] == "h1"], [])
        self.assertEqual(state["tasks"]["1"]["merge_tried"], ["h1", "h2"])

    def test_the_flow_end_records_open_findings_and_the_review_limit(self):
        major = {"id": "M1", "severity": "major", "status": "accepted"}
        minor = {"id": "m1", "severity": "minor", "status": "accepted"}
        final = {"feature": "f", "task": "1", "attempt": 1, "step": "final", "count": 3, "pr": 44,
                 "unresolved": [major, minor],
                 "open": [{"id": "f.0", "kind": "final", "status": "started", "timeout": 30}]}
        state = state_with(final, 1, "implementation")
        new, _ = step(state, result("r2", "f.0", "final-checked", ok=True), NOW)
        self.assertEqual(new["tasks"]["1"].get("finished"), {"attempt": 1, "open": ["M1"]})
        want, _ = flowy_flow.decide(deepcopy(final), {"v": "1.1", "id": "r2.0", "feature": "f", "task": "1",
                                                      "attempt": 1, "type": "final-checked",
                                                      "producer": {"role": "coordinator"}, "ts": NOW,
                                                      "action": "f.0", "data": {"ok": True}}, CONFIG)
        self.assertEqual(flow_of(new)["step"], want["step"])
        fix = {"feature": "f", "task": "1", "attempt": 1, "step": "fix", "count": 3, "reviewed": True,
               "open": [{"id": "x.0", "kind": "fix", "status": "started", "timeout": 30, "issues": [major]}]}
        stopped, _ = step(state_with(fix, 1, "implementation"), result("r3", "x.0", "fixed", unresolved=["M1"]), NOW)
        self.assertTrue(flow_of(stopped)["reason"].startswith("review limit"))
        self.assertIs(stopped["tasks"]["1"].get("review_limit"), True)
        back, _ = step(stopped, request("req-9", "retry", task=1), NOW)
        self.assertIs(back["tasks"]["1"].get("review_limit"), True)


class StateChangeTest(unittest.TestCase):
    def test_need_answer_and_done(self):
        need = {"id": "q-1", "text": "which db?", "task": "1", "options": ["a", "b"], "reply": "board",
                "to": "s1"}
        state, commands = step(state_with(), change("sc-1", op="need", need=need), NOW)
        self.assertEqual(state["needs"], [dict(need, since=NOW)])
        self.assertEqual(kinds(commands, "notify")[0]["need"], dict(need, since=NOW))
        again, _ = step(state, change("sc-2", op="need", need=dict(need, text="which one?")), NOW)
        self.assertEqual([n["text"] for n in again["needs"]], ["which one?"])  # same id: replaced
        answered, commands = step(state, change("sc-3", op="answer", id="q-1", text="a"), "2026-12-27T15:00:00")
        self.assertEqual((answered["needs"][0]["answer"], answered["needs"][0]["answered"]),
                         ("a", "2026-12-27T15:00:00"))
        self.assertTrue(commands[0]["ok"])
        sent, _ = step(answered, change("sc-4", op="answer", id="q-1", delivery="failed", reason="no pane"), NOW)
        self.assertEqual((sent["needs"][0]["delivery"], sent["needs"][0]["delivery_error"]), ("failed", "no pane"))
        resent, _ = step(sent, change("sc-5", op="answer", id="q-1", delivery="sent"), NOW)
        self.assertEqual("delivery_error" in resent["needs"][0], False)
        done, _ = step(answered, change("sc-6", op="done", id="q-1"), NOW)
        self.assertEqual(done["needs"], [])

    def test_event_done_records_the_id_once(self):
        state = state_with(stage="merged")
        first, commands = step(state, change("sc-1", op="event-done", task="1", event="e-1"), NOW)
        self.assertEqual(first["tasks"]["1"].get("handled"), ["e-1"])
        self.assertTrue([c for c in commands if c["type"] == "outcome"][-1]["ok"])
        second, commands = step(first, change("sc-2", op="event-done", task="1", event="e-1"), NOW)
        self.assertEqual(second["tasks"]["1"].get("handled"), ["e-1"])
        self.assertTrue(commands[-1]["ok"])
        for name, data in (("unknown task", {"task": "9", "event": "e-1"}), ("empty id", {"task": "1", "event": ""})):
            with self.subTest(name), self.assertRaises(ValueError):
                step(state, change("sc-3", op="event-done", **data), NOW)

    def test_a_polled_need_keeps_its_first_answer(self):
        need = {"id": "q-1", "text": "x", "task": None, "poll": True, "reply": "board"}
        state, _ = step(state_with(), change("sc-1", op="need", need=need), NOW)
        state, _ = step(state, change("sc-2", op="answer", id="q-1", text="first"), NOW)
        new, commands = step(state, change("sc-3", op="answer", id="q-1", text="second"), NOW)
        self.assertEqual((new["needs"][0]["answer"], commands[0]["ok"]), ("first", False))

    def test_an_answer_for_no_need_is_refused_in_the_outcome(self):
        _, commands = step(state_with(), change("sc-1", op="answer", id="nope", text="x"), NOW)
        self.assertEqual([(c["type"], c["ok"]) for c in commands], [("outcome", False)])

    def test_budget_sets_budget_usd_and_refuses_a_value_that_is_not_a_number(self):
        state = feature_state({1: {}})
        state["coordinator"]["cost"] = {"total": 20.0}
        try:
            new, commands = step(state, change("sc-b1", op="budget", budget=10), NOW)
        except ValueError as e:
            self.fail(f"op budget refused: {e}")
        self.assertEqual(new["budget_usd"], 10.0)
        self.assertEqual([n["id"] for n in new["needs"]], ["budget"])
        self.assertEqual(launched(commands), [])
        try:
            new, commands = step(new, change("sc-b2", op="budget", budget=None), NOW)
        except ValueError as e:
            self.fail(f"op budget refused: {e}")
        self.assertIsNone(new["budget_usd"])
        self.assertEqual(new["needs"], [])
        self.assertEqual(launched(commands), [("1", "branch")])
        for name, data in (("string", {"budget": "10"}), ("bool", {"budget": True}),
                           ("nan", {"budget": float("nan")}), ("missing", {})):
            with self.subTest(name), self.assertRaises(ValueError):
                step(state, change("sc-b3", op="budget", **data), NOW)

    def test_release(self):
        state = feature_state({1: {"stage": "merged"}, 2: {"stage": "released"}, 3: {"stage": "closed"}})
        new, commands = step(state, change("sc-1", op="release"), NOW)
        self.assertEqual((new["stage"], [stage_of(new, n) for n in (1, 2, 3)], commands[-1]["ok"]),
                         ("released", ["released", "released", "closed"], True))
        for name, tasks in (("a task still runs", {1: {"stage": "merged"}, 2: {"stage": "implementation"}}),
                            ("nothing to release", {1: {"stage": "closed"}})):
            with self.subTest(name):
                new, commands = step(feature_state(tasks, stage="release-ready"), change("sc-1", op="release"), NOW)
                self.assertEqual((new["stage"], commands[-1]["ok"]), ("release-ready", False))

    def test_sync_polls_the_pull_requests_that_are_still_open(self):
        state = feature_state({1: {"pr": 7, "stage": "pr-review"}, 2: {"pr": 8, "stage": "merged"},
                               3: {"stage": "implementation"}, 4: {"pr": 9, "stage": "testing"}})
        _, commands = step(state, change("sc-1", op="sync"), NOW)
        self.assertEqual([(c["task"], c["pr"]) for c in kinds(commands, "poll-pr")], [("1", 7), ("4", 9)])

    def test_a_restart_polls_the_pull_requests_that_are_not_merged(self):
        state = feature_state({1: {"pr": 7, "stage": "pr-review"}, 2: {"pr": 8, "stage": "merged"},
                               3: {"stage": "implementation"}, 4: {"pr": 9, "stage": "testing"},
                               5: {"pr": 10, "stage": "closed"}})
        new, commands = recover(state, {}, NOW)
        polls = kinds(commands, "poll-pr")
        self.assertEqual([(c["task"], c["pr"]) for c in polls], [("1", 7), ("4", 9)])
        self.assertEqual(new["coordinator"]["outbox"], commands)
        again, _ = recover(new, {}, NOW)  # the outbox still holds them: no duplicate ids
        self.assertEqual(again["coordinator"]["outbox"], commands)
        self.assertEqual(recover(feature_state({1: {"stage": "pr-review"}}), {}, NOW)[1], [])  # no PR yet

    def test_a_failed_feature_pr_update_is_asked_again_by_a_restart_and_by_sync(self):
        state = feature_state({1: {"stage": "merged", "pr": 7}, 2: {"stage": "todo"}}, branch="feature/x",
                              github_repo="o/r")
        new, commands = recover(state, {}, NOW)  # the helper failed before: nothing in the outbox, state unchanged
        self.assertEqual([(c["type"], c["id"]) for c in kinds(commands, "feature-pr")],
                         [("feature-pr", "recover-feature-pr")])
        self.assertEqual(len(kinds(new["coordinator"]["outbox"], "feature-pr")), 1)
        _, commands = step(state, change("sc-1", op="sync"), NOW)
        self.assertEqual([c["task"] for c in kinds(commands, "feature-pr")], ["1"])
        done = feature_state({1: {"stage": "merged"}, 2: {"stage": "merged"}}, branch="b", github_repo="o/r",
                             pr=5, pr_issues="")
        self.assertEqual(kinds(recover(done, {}, NOW)[1], "feature-pr"), [])  # nothing left to do
        bad = feature_state({1: {"stage": "merged", "issue": "x"}}, branch="b", github_repo="o/r", pr=5,
                            pr_issues="")
        self.assertEqual(kinds(recover(bad, {}, NOW)[1], "feature-pr"), [])

    def test_feature_link_and_orchestrator(self):
        state = feature_state({})
        state, _ = step(state, change("sc-1", op="feature", set={"branch": "feature/x", "pr": 5, "pr_issues": "1,2"}),
                        NOW)
        self.assertEqual((state["branch"], state["pr"], state["pr_issues"]), ("feature/x", 5, "1,2"))
        state, _ = step(state, change("sc-2", op="feature", set={"pr": ""}), NOW)
        self.assertNotIn("pr", state)
        state, _ = step(state, change("sc-3", op="link", issue=720, repo="o/r"), NOW)
        self.assertEqual((state["issue"], state["github_repo"]), (720, "o/r"))
        new, commands = step(state, change("sc-4", op="link", issue=721), NOW)
        self.assertEqual((new["issue"], commands[-1]["ok"]), (720, False))  # another issue needs force
        new, commands = step(state, change("sc-5", op="link", issue=721, force=True), NOW)
        self.assertEqual((new["issue"], commands[-1]["ok"]), (721, True))
        state, _ = step(state, change("sc-6", op="orchestrator", session="s1", pane="p1"), NOW)
        self.assertEqual((state["orchestrator"], state["orchestrator_since"]), ({"session": "s1", "pane": "p1"}, NOW))

    def test_malformed_changes_are_rejected(self):
        for name, event in (("need without id", change("s", op="need", need={"text": "x"})),
                            ("need with a bad id", change("s", op="need", need={"id": "a b", "text": "x"})),
                            ("need without text", change("s", op="need", need={"id": "a"})),
                            ("answer without text", change("s", op="answer", id="a")),
                            ("answer with a bad delivery", change("s", op="answer", id="a", delivery="maybe")),
                            ("done without id", change("s", op="done")),
                            ("request-done with a bad id", change("s", op="request-done", rid="x")),
                            ("feature key", change("s", op="feature", set={"stage": "x"})),
                            ("feature empty", change("s", op="feature", set={})),
                            ("link nothing", change("s", op="link")),
                            ("link repo", change("s", op="link", repo="nope")),
                            ("orchestrator", change("s", op="orchestrator")),
                            ("unknown op", change("s", op="frobnicate"))):
            with self.subTest(name), self.assertRaises(ValueError):
                step(state_with(), event, NOW)

    def held_state(self):
        """Task 1 runs (PR 44, one open action + its timer); task 2 waits with an open start request (cap 1)."""
        state = feature_state({1: {}, 2: {}}, stage="todo")
        state["coordinator"]["cap"] = 1
        state, _ = step(state, request("req-1", "start-task", task=1), NOW)
        state["tasks"]["1"]["pr"] = 44
        state, commands = step(state, request("req-2", "start-task", task=2), NOW)
        self.assertEqual(launched(commands), [])
        return state

    def hold(self, state, tasks=("1", "2"), feature=False, id_="ch-1"):
        return step(state, change(id_, op="close-hold", tasks=list(tasks), feature=feature), NOW)

    def test_close_hold_stops_actions_and_holds_scheduling_without_a_stage_change(self):
        state = self.held_state()
        self.assertEqual(len(state["coordinator"]["timers"]), 1)
        held, commands = self.hold(state)
        self.assertEqual([(c["type"], c.get("action")) for c in commands if c["type"] != "outcome"],
                         [("stop", "req-1.0")])
        self.assertEqual([stage_of(held, 1), stage_of(held, 2)], ["implementation", "todo"])
        flow = held["tasks"]["1"]["flow"]
        self.assertEqual((flow["step"], flow["reason"], flow["open"]), ("blocked", "closing", []))
        self.assertEqual(flow["before"]["step"], "branch")
        self.assertEqual(set(held["coordinator"]["closing"]), {"1", "2"})
        self.assertEqual(held["coordinator"]["timers"], [])
        self.assertEqual(held["needs"], [])
        after, commands = poke(held, "sc-poke1")
        self.assertEqual(launched(commands), [])
        waiting = [r for r in after["requests"] if r["payload"].get("task") == 2]
        self.assertEqual([(r["status"], r.get("waiting")) for r in waiting], [("open", "closing")])
        observed, commands = step(after, pr_state("pr-1-44-aa", "closed"), NOW)
        task = observed["tasks"]["1"]
        self.assertEqual(task["pr_state"]["state"], "closed")
        self.assertEqual((task["stage"], observed["needs"]), ("implementation", []))
        self.assertEqual(launched(commands), [])
        for name, event in (("start 2", request("req-3", "start-task", task=2)),
                            ("retry 1", request("req-4", "retry", task=1)),
                            ("round 1", request("req-5", "retry", task=1, pr_round={"round": 1, "only": []})),
                            ("start round 1", request("req-6", "start-task", task=1,
                                                      pr_round={"round": 1, "only": []}))):
            with self.subTest(name):
                new, commands = step(after, event, NOW)
                n = str(event["data"]["payload"]["task"])
                self.assertEqual(launched(commands), [])
                self.assertEqual([(c["ok"], c.get("reason")) for c in kinds(commands, "outcome")],
                                 [(False, f"task {n} is being closed")])
                self.assertEqual(len(new["requests"]), len(after["requests"]))

    def test_close_records_closed_and_a_release_or_rerun_leaves_no_hold(self):
        held, _ = self.hold(self.held_state())
        ids = iter(range(100))

        def go(state, **data):
            return step(state, change(f"c-{next(ids)}", **data), NOW)

        new, commands = go(held, op="close", tasks=["1", "2"], feature=False, task="1", reason="r")
        self.assertEqual([stage_of(new, 1), stage_of(new, 2)], ["closed", "closed"])
        self.assertEqual(new["tasks"]["1"]["close_reason"], "r")
        self.assertEqual(new["stage"], "closed")  # derive_feature_stage: every task is closed
        self.assertNotIn("closing", new["coordinator"])
        self.assertEqual([c["what"] for c in kinds(commands, "cleanup")], ["session"])
        new, _ = go(held, op="close", tasks=["1", "2"], feature=True, reason="r")
        self.assertEqual((new["stage"], new["close_reason"]), ("closed", "r"))
        self.assertNotIn("closing", new["coordinator"])
        released, commands = go(held, op="close-release", tasks=["1", "2"], reason="close failed: x")
        self.assertNotIn("closing", released["coordinator"])
        task = released["tasks"]["1"]
        self.assertEqual((task["stage"], task["flow"]["reason"]), ("blocked", "close failed: x"))
        self.assertIn("close failed: x", task["note"])
        self.assertEqual(stage_of(released, 2), "implementation")  # the release itself schedules
        self.assertEqual(launched(commands), [("2", "branch")])
        after, commands = poke(released, "sc-poke1")
        retried, commands = step(after, request("req-9", "retry", task=1), NOW)
        self.assertNotIn("the flow from before the stop is not stored", json.dumps(commands))
        self.assertEqual([c["ok"] for c in kinds(commands, "outcome")], [True])
        again, _ = go(go(self.held_state(), op="close-hold", tasks=["1", "2"], feature=False)[0],
                      op="close-hold", tasks=["1", "2"], feature=False)
        rerun, _ = go(again, op="close", tasks=["1", "2"], feature=False, task="1", reason="r")
        self.assertEqual([stage_of(rerun, 1), stage_of(rerun, 2)], ["closed", "closed"])
        self.assertNotIn("closing", rerun["coordinator"])
        direct, _ = go(self.held_state(), op="close", tasks=["1"], feature=False, task="1", reason="r")
        self.assertEqual(stage_of(direct, 1), "closed")
        self.assertNotIn("closing", direct["coordinator"])
        closed_feature = dict(self.held_state(), stage="closed")
        for name, state, data in (("closed feature", closed_feature, {"tasks": ["1"], "feature": False}),
                                  ("unknown task", self.held_state(), {"tasks": ["9"], "feature": False}),
                                  ("no tasks", self.held_state(), {"tasks": [], "feature": False})):
            with self.subTest(name):
                new, commands = go(state, op="close-hold", **data)
                self.assertEqual([c["ok"] for c in kinds(commands, "outcome")], [False])
                self.assertEqual(new["tasks"], state["tasks"])
                self.assertNotIn("closing", new["coordinator"])
        merged = feature_state({1: {"stage": "merged"}, 2: {"stage": "merged"}})
        held_all, commands = go(merged, op="close-hold", tasks=[], feature=True)
        self.assertEqual([c["ok"] for c in kinds(commands, "outcome")], [True])
        done, commands = go(held_all, op="close", tasks=[], feature=True, reason="r")
        self.assertEqual([c["ok"] for c in kinds(commands, "outcome")], [True])
        self.assertEqual((done["stage"], stage_of(done, 1), stage_of(done, 2)), ("closed", "merged", "merged"))
        for pr, want in (("closed", "failed"), ("merged", "merged")):
            with self.subTest(pr):
                observed, _ = step(held, pr_state("pr-1-44-aa", pr), NOW)
                self.assertEqual(stage_of(observed, 1), "implementation")
                out, _ = go(observed, op="close-release", tasks=["1", "2"], reason="close failed: x")
                self.assertEqual(stage_of(out, 1), want)
                self.assertNotIn("closing", out["coordinator"])
                if pr == "closed":
                    self.assertEqual(out["tasks"]["1"]["note"], "PR #44 closed unmerged")
                    self.assertEqual([n["id"] for n in out["needs"]], [f"stop-1-a{out['tasks']['1']['attempt']}"])

    def test_a_hold_is_bound_to_the_planned_prs_and_the_open_need(self):
        state = self.held_state()  # task 1 has PR 44, task 2 none
        for prs in ({"1": None, "2": None}, {"1": 45}):
            with self.subTest(prs=prs):
                new, commands = step(state, change("ch-p", op="close-hold", tasks=["1", "2"], feature=False, prs=prs), NOW)
                self.assertEqual([c["ok"] for c in kinds(commands, "outcome")], [False])
                self.assertNotIn("closing", new["coordinator"])
        new, commands = step(state, change("ch-q", op="close-hold", tasks=["1"], feature=False, prs={"1": 44}), NOW)
        self.assertEqual([c["ok"] for c in kinds(commands, "outcome")], [True])
        new, commands = step(state, change("ch-n", op="close-hold", tasks=["2"], feature=False, need="dep-2"), NOW)
        self.assertEqual([c["ok"] for c in kinds(commands, "outcome")], [False])  # the need is gone or answered

    def test_a_release_applies_only_a_pr_state_seen_during_the_hold(self):
        state = self.held_state()
        state["tasks"]["1"]["pr_state"] = {"head": "a", "state": "closed", "ci": "pass", "unresolved": 0}
        held, _ = self.hold(state)
        out, _ = step(held, change("cr-1", op="close-release", tasks=["1", "2"], reason="close failed: x"), NOW)
        self.assertNotEqual(stage_of(out, 1), "failed")
        self.assertEqual(out["needs"], [])

    def test_the_cleanup_record_sets_statuses_and_clears_only_the_named_worktree(self):
        state = feature_state({1: {"stage": "merged", "worktree": "/w/1", "cleanup": {"status": "old"}},
                               2: {"stage": "merged", "worktree": "/w/2-new"},
                               3: {"stage": "implementation", "cleanup": "stale"}})
        data = {"feature": {"status": "F"}, "tasks": {"1": {"status": "A"}, "2": {"status": "B"}, "3": {"status": "C"}}, "worktrees": {"1": "/w/1", "2": "/w/2"}}
        new, commands = step(state, change("cl-1", op="cleanup", **data), NOW)
        self.assertEqual([c["ok"] for c in kinds(commands, "outcome")], [True])
        self.assertEqual(new["cleanup"], {"status": "F"})
        task1, task2, task3 = (new["tasks"][n] for n in "123")
        self.assertEqual((task1["cleanup"], task1["worktree"]), ({"status": "A"}, ""))
        self.assertEqual((task2["cleanup"], task2["worktree"]), ({"status": "B"}, "/w/2-new"))
        self.assertNotIn("cleanup", task3)
        again, commands = step(new, change("cl-1", op="cleanup", **data), NOW)
        self.assertEqual((again, commands), (new, []))
        with self.assertRaises(ValueError):
            step(state, change("cl-2", op="cleanup", **dict(data, feature=["F"])), NOW)
        with self.assertRaises(ValueError):  # a record is an object, never a string
            step(state, change("cl-3", op="cleanup", **dict(data, tasks={"1": "A"})), NOW)


SESSION = {"on": True, "timeout": 900}
STAMP = "20261227140000"  # the digits of NOW
OPTIONS = ["retry", "close task 1", "leave it"]


def checking(fact=SESSION, **extra):
    """Task 1 with two checks open and the need-session fact (the loop hands it over; it is never saved)."""
    flow = {"feature": "f", "task": "1", "attempt": 1, "step": "check", "count": 2,
            "open": [{"id": "c.0", "kind": "check", "name": "lint", "status": "started", "timeout": 30},
                     {"id": "c.1", "kind": "check", "name": "unit", "status": "started", "timeout": 30}]}
    state = state_with(flow, 1, "implementation")
    if fact is not None:
        state["coordinator"]["need_session"] = dict(fact)
    state.update(extra)
    return state


def fail_checks(state, now=NOW):
    return step(state, result("r1", "c.0", "checks-failed", failed=["unit"]), now)


def need_result(id_, need="stop-1-a1", since=NOW, task="1", **data):
    event = inp("need-result", id_, task=task, need=need, since=since, **data)
    del event["attempt"]
    return event


def one(test, items):
    test.assertEqual(len(items), 1)
    return items[0]


def need_of(state, nid="stop-1-a1"):
    return next((n for n in state["needs"] if n["id"] == nid), None)


def session_timers(state):
    return [t for t in state["coordinator"]["timers"] if t.get("kind") == "need-session"]


def bookkeeping_only(old, new):
    """`new` differs from `old` in `seen`, `seq` and `updated` only."""
    def bare(state):
        state = deepcopy(state)
        state.pop("updated", None)
        state["coordinator"].pop("seen", None)
        state["coordinator"].pop("seq", None)
        return state
    return bare(old) == bare(new)


def owned_stop(cap=1):
    """Task 1 stopped with an owned need, task 2 running and the cap full (a retry has to wait)."""
    state, _ = fail_checks(checking())
    running = {"feature": "f", "task": "2", "attempt": 1, "step": "branch", "count": 1, "config": CONFIG,
               "open": [{"id": "x.0", "kind": "branch", "status": "started", "timeout": 30}]}
    state["tasks"]["2"] = {"stage": "implementation", "attempt": 1, "flow": running}
    state["coordinator"]["cap"] = cap
    state, _ = step(state, change("sc-0", op="phase", phase="running"), NOW)
    return state


class NeedSessionTest(unittest.TestCase):
    def test_a_stop_raise_starts_one_need_session(self):
        new, commands = fail_checks(checking())
        cmd = one(self, kinds(commands, "need-session"))
        sid = f"ns-stop-1-a1-{STAMP}"
        self.assertEqual(cmd, {"id": sid, "type": "need-session", "task": "1", "need": "stop-1-a1", "since": NOW,
                               "timeout": 900})
        need = need_of(new)
        self.assertEqual(need["owner"], {"since": NOW, "started": NOW, "timeout": 900})
        self.assertNotIn("reply", need)
        self.assertEqual(kinds(commands, "notify"), [])
        self.assertEqual(session_timers(new), [{"id": sid, "due": "2026-12-27T14:15:00", "kind": "need-session",
                                                "task": "1", "need": "stop-1-a1", "since": NOW}])
        self.assertEqual(new["tasks"]["1"]["need_sessions"], 1)
        self.assertEqual(len(kinds(new["coordinator"]["outbox"], "need-session")), 1)
        again, more = step(new, result("r1", "c.0", "checks-failed", failed=["unit"]), NOW)
        self.assertEqual((again, more), (new, []))
        new["coordinator"]["timers"].append({"id": "w1", "due": NOW, "kind": "wake", "task": "1"})
        woken, more = step(new, inp("timer", "timer-w1", timer="w1", kind="wake"), NOW)
        self.assertEqual(kinds(more, "need-session") + kinds(more, "notify"), [])
        self.assertEqual(len(session_timers(woken)), 1)
        self.assertEqual(len(kinds(woken["coordinator"]["outbox"], "need-session")), 1)
        self.assertEqual(woken["tasks"]["1"]["need_sessions"], 1)
        with self.subTest("two stops in one input"):
            self.two_stops_in_one_input()

    def two_stops_in_one_input(self):
        state = checking()
        state["tasks"]["2"] = {"stage": "todo", "attempt": 0, "depends": "x"}  # a bad depends blocks it at once
        new, commands = fail_checks(state)
        session = one(self, kinds(commands, "need-session"))
        self.assertEqual((session["task"], session["need"]), ("1", "stop-1-a1"))
        notify = one(self, kinds(commands, "notify"))
        self.assertEqual((notify["task"], notify["need"]["id"]), ("2", "stop-2-a0"))
        self.assertEqual(need_of(new, "stop-2-a0"), notify["need"])
        self.assertEqual(len({c["id"] for c in commands}), len(commands))
        outbox = new["coordinator"]["outbox"]
        self.assertEqual([c["id"] for c in outbox], [c["id"] for c in commands])
        self.assertEqual(len(kinds(outbox, "need-session")), 1)

    def straight(self, state, event, options, why=None):
        new, commands = step(state, event, NOW)
        self.assertEqual(kinds(commands, "need-session"), [])
        self.assertEqual(session_timers(new), [])
        need = need_of(new, "stop-1-a1") or need_of(new, "stop-1-a0")
        self.assertIsNotNone(need)
        self.assertNotIn("owner", need)
        self.assertEqual((need.get("reply"), need.get("options")), ("board", options))
        self.assertTrue(need.get("why"), "the reason is in the why field")
        if why:
            self.assertEqual(need["why"], why)
        self.assertEqual([c["need"] for c in kinds(commands, "notify") if c["need"]["id"] == need["id"]], [need])
        self.assertNotIn(need["why"], need["text"])  # the text stays as raised
        return new, need

    def test_stops_that_go_straight_to_the_developer(self):
        check = result("r1", "c.0", "checks-failed", failed=["unit"])
        with self.subTest("PR closed unmerged"):
            state = done_state()
            state["coordinator"]["need_session"] = dict(SESSION)
            _, need = self.straight(state, pr_state("pr-1-44-aa", "closed"), ["close task 1", "leave it"])
            self.assertEqual(need["text"], "task 1 failed: PR #44 closed unmerged")
        with self.subTest("bad depends before any start"):
            state = feature_state({1: {"depends": "x"}})
            state["coordinator"]["need_session"] = dict(SESSION)
            new, need = self.straight(state, change("sc-1", op="phase", phase="running"), ["close task 1", "leave it"])
            self.assertEqual(need["id"], "stop-1-a0")
        with self.subTest("an open budget need"):
            state = checking(budget_usd=5, needs=[{"id": "budget", "text": "Task starts are stopped", "task": None,
                                                   "since": NOW, "reply": "board"}])
            state["coordinator"]["cost"] = {"error": "no cost"}
            self.straight(state, check, OPTIONS)
        with self.subTest("a cost above the budget stop"):
            state = checking(budget_usd=1)
            state["coordinator"]["cost"] = {"total": 5}
            self.straight(state, check, OPTIONS)
        with self.subTest("a held plan approval"):
            self.straight(checking(approval_required=True), check, OPTIONS)
        with self.subTest("developer required"):
            flow = {"feature": "f", "task": "1", "attempt": 1, "step": "implement", "count": 4,
                    "open": [{"id": "a", "kind": "implement", "status": "pending", "timeout": 30}]}
            state = state_with(flow, 1, "implementation")
            state["coordinator"]["need_session"] = dict(SESSION)
            new, _ = self.straight(state, result("r1", "a", "blocked", cause="metadata", text="approved"), OPTIONS)
            self.assertEqual(flow_of(new)["reason"], "developer required")
        with self.subTest("a third stop after two sessions"):
            state = checking()
            state["tasks"]["1"]["need_sessions"] = 2
            new, _ = self.straight(state, check, OPTIONS)
            self.assertEqual(new["tasks"]["1"]["need_sessions"], 2)
        with self.subTest("a provider that cannot limit the tools"):
            fact = {"on": False, "why": "provider codex cannot limit tools"}
            new, _ = self.straight(checking(fact), check, OPTIONS, why="provider codex cannot limit tools")
            self.assertNotIn("need_sessions", new["tasks"]["1"])
        with self.subTest("a stop with no flow offers retry only when it can start again"):
            self.no_flow_offers_retry_only_when_startable()

    def no_flow_offers_retry_only_when_startable(self):
        state = feature_state({1: {}})
        state["coordinator"]["need_session"] = dict(SESSION)
        state["coordinator"]["plans"] = {"1": {"hash": "h", "error": "bad plan config"}}  # the start is refused
        new, commands = poke(state)
        need = need_of(new, "stop-1-a0")
        self.assertEqual((need.get("reply"), need.get("options")), ("board", ["close task 1", "leave it"]))
        self.assertEqual(kinds(commands, "need-session"), [])
        self.assertEqual(len(kinds(commands, "notify")), 1)

    def test_sessions_need_off_sends_the_stop_to_the_developer(self):
        fact = {"on": False, "why": "sessions.need is off"}
        new, commands = fail_checks(checking(fact))
        self.assertEqual(kinds(commands, "need-session"), [])
        need = need_of(new)
        self.assertEqual((need.get("reply"), need.get("options"), need.get("why")), ("board", OPTIONS, "sessions.need is off"))
        self.assertTrue(need["text"].startswith("task 1 blocked:"))
        self.assertNotIn("sessions.need is off", need["text"])
        self.assertEqual([c["need"] for c in kinds(commands, "notify")], [need])
        self.assertEqual(session_timers(new), [])

    def test_the_decision_of_a_need_session_is_applied(self):
        base = owned_stop()
        self.assertEqual(len(session_timers(base)), 1)
        with self.subTest("retry with a note waits for a free slot"):
            new, commands = step(base, need_result("nr-1", decision="retry", note="rerun lint"), NOW)
            req = one(self, new.get("requests") or [])
            self.assertEqual((req["kind"], req["status"]), ("retry", "open"))
            self.assertEqual(req["payload"], {"task": 1, "need": "stop-1-a1", "note": "rerun lint",
                                              "seen": {"stopped": True, "attempt": 1}})
            self.assertTrue(req["waiting"].startswith("queued"))
            need = need_of(new)
            self.assertEqual(need["owner"]["decision"], "retry")
            self.assertNotIn("reply", need)
            self.assertEqual(kinds(commands, "notify"), [])
            self.assertEqual(session_timers(new), [])
        for name, cost in (("over the budget", {"total": 5}), ("an unreadable cost", {"error": "no cost"})):
            with self.subTest(f"retry {name}"):
                state = deepcopy(base)
                state["budget_usd"] = 1
                state["coordinator"]["cost"] = cost
                new, commands = step(state, need_result("nr-2", decision="retry", note="again"), NOW)
                self.assertEqual(new.get("requests") or [], [])
                self.escalated(new, commands)
                self.assertIn("retry not queued", need_of(new)["text"])
        with self.subTest("escalate"):
            new, commands = step(base, need_result("nr-3", decision="escalate", reason="plan edit: step 3"), NOW)
            self.escalated(new, commands)
            self.assertIn("plan edit: step 3", need_of(new)["text"])
            self.assertTrue(need_of(new)["text"].startswith("task 1 blocked:"))
        with self.subTest("the timer of the session"):
            due = one(self, [i for i in due_inputs(base, at(900)) if i["data"]["kind"] == "need-session"])
            new, commands = step(base, due, at(900))
            self.escalated(new, commands)
            self.assertIn("need session timed out after 900 s", need_of(new)["text"])
            late, more = step(new, need_result("nr-4", decision="retry"), at(901))
            self.assertTrue(bookkeeping_only(new, late))
            self.assertEqual((more, late.get("requests") or []), ([], []))
        for name, event in (("a need that is gone", need_result("nr-5", need="stop-1-a9", decision="retry")),
                            ("another since", need_result("nr-6", since="2026-12-27T13:00:00", decision="retry"))):
            with self.subTest(name):
                new, commands = step(base, event, NOW)
                self.assertTrue(bookkeeping_only(base, new))
                self.assertEqual((commands, new.get("requests") or []), ([], []))

    def test_a_result_written_after_the_deadline_escalates(self):
        base = owned_stop()
        late = dict(need_result("nr-late", decision="retry", note="x"), ts=at(901))
        new, commands = step(base, late, at(950))
        self.assertEqual(new.get("requests") or [], [])
        self.escalated(new, commands)
        self.assertIn("after its time limit", need_of(new)["text"])
        ok = dict(need_result("nr-ok", decision="retry", note="x"), ts=at(899))
        new, _ = step(base, ok, at(950))
        self.assertEqual(len(new.get("requests") or []), 1)

    def test_a_timeout_above_a_day_is_no_session(self):
        state, _ = fail_checks(checking())
        self.assertFalse(flowy_step._need_fact({"coordinator": {"need_session": {"on": True, "timeout": 86401}}})["on"])
        self.assertFalse(flowy_step._need_fact({"coordinator": {"need_session": {"on": True, "timeout": 10 ** 12}}})["on"])

    def escalated(self, new, commands):
        need = need_of(new)
        self.assertEqual((need.get("reply"), need.get("options")), ("board", OPTIONS))
        self.assertTrue(need.get("owner", {}).get("ended"))
        self.assertEqual(session_timers(new), [])
        self.assertEqual([c["need"] for c in kinds(commands, "notify")], [need])


class StopAnswerTest(unittest.TestCase):
    def escalated(self):
        state, _ = fail_checks(checking())
        state, _ = step(state, need_result("nr-1", decision="escalate", reason="a person decides"), NOW)
        return state

    def answer(self, state, text, id_="a-1", nid="stop-1-a1"):
        return step(state, change(id_, op="answer", id=nid, text=text), NOW)

    def test_answers_to_stop_needs(self):
        flow_stop = self.escalated()
        for text, note in (("retry", None), ("please rerun lint", "please rerun lint")):
            with self.subTest(f"flow stop: {text}"):
                new, commands = self.answer(flow_stop, text)
                req = one(self, new.get("requests") or [])
                want = {"task": 1, "need": "stop-1-a1", "seen": {"stopped": True, "attempt": 1}}
                self.assertEqual(req["payload"], dict(want, **({"note": note} if note else {})))
                self.assertEqual((req["status"], new["tasks"]["1"]["attempt"]), ("done", 2))
                self.assertIsNone(need_of(new))
                self.assertEqual(len(kinds(commands, "launch")), 2)
        with self.subTest("flow stop: leave it"):
            new, commands = self.answer(flow_stop, "leave it")
            self.assertIsNone(need_of(new))
            self.assertEqual((new["tasks"]["1"]["stage"], new.get("requests") or []), ("blocked", []))
            self.assertEqual(kinds(commands, "launch"), [])
        with self.subTest("flow stop: close task"):
            new, _ = self.answer(flow_stop, "close task 1")
            need = need_of(new)
            self.assertNotIn("answer", need)
            self.assertEqual(need.get("reply"), "board")
            self.assertEqual(new["tasks"]["1"]["note"], "close task 1: answer through flowy-state, "
                                                        "which closes the PR and issue")
        with self.subTest("flow stop: retry while the task is being closed"):
            state = deepcopy(flow_stop)
            state["coordinator"]["closing"] = {"1": {"since": NOW, "stopped": []}}
            new, commands = self.answer(state, "retry")
            self.assertEqual((kinds(commands, "launch"), new["tasks"]["1"]["attempt"]), ([], 1))
        with self.subTest("flow stop: refused retry"):
            state = deepcopy(flow_stop)
            state["coordinator"]["plans"] = {"1": {"hash": "h", "error": "bad plan config"}}
            new, commands = self.answer(state, "retry")
            need = need_of(new)
            self.assertNotIn("answer", need)
            self.assertNotIn("applied", need)
            self.assertEqual((need.get("reply"), need.get("options")), ("board", OPTIONS))
            self.assertIn("retry not started", need["text"])
            self.assertIn("bad plan config", need["text"])
            self.assertEqual([c["need"] for c in kinds(commands, "notify")], [need])
            self.assertEqual(kinds(commands, "launch"), [])
        closed, _ = step(done_state(), pr_state("pr-1-44-aa", "closed"), NOW)
        self.assertEqual(need_of(closed).get("options"), ["close task 1", "leave it"])
        for text in ("retry", "xyz"):
            with self.subTest(f"closed PR: {text}"):
                new, commands = self.answer(closed, text)
                need = need_of(new)
                self.assertNotIn("answer", need)
                self.assertEqual(need.get("options"), ["close task 1", "leave it"])
                self.assertIn("not one of the options", need["text"] + need.get("why", ""))
                self.assertEqual([c["need"] for c in kinds(commands, "notify")], [need])
                self.assertEqual(new.get("requests") or [], [])
        with self.subTest("closed PR: leave it"):
            new, _ = self.answer(closed, "leave it")
            self.assertEqual((need_of(new), new["tasks"]["1"]["stage"]), (None, "failed"))
        with self.subTest("a stop with no flow"):
            self.answers_to_a_stop_with_no_flow()
        with self.subTest("request ids are never repeated"):
            self.request_ids_are_never_repeated()

    def no_flow(self, plan_error=False):
        need = {"id": "stop-1-a0", "task": "1", "since": NOW, "reply": "board", "options": list(OPTIONS),
                "text": "task 1 blocked: depends is not a list of task numbers", "why": "no stored flow to resume"}
        state = feature_state({1: {"stage": "blocked", "note": "depends is not a list of task numbers", "depends": []},
                               2: {"stage": "implementation", "attempt": 1}}, needs=[need])
        state["tasks"]["2"]["flow"] = {"feature": "f", "task": "2", "attempt": 1, "step": "branch", "count": 1,
                                       "config": CONFIG, "open": [{"id": "x.0", "kind": "branch",
                                                                   "status": "started", "timeout": 30}]}
        state["coordinator"]["cap"] = 1  # the restarted task waits for a slot
        if plan_error:
            state["coordinator"]["plans"] = {"1": {"hash": "h", "error": "bad plan config"}}
        return state

    def answers_to_a_stop_with_no_flow(self):
        with self.subTest("it can start again"):
            new, commands = self.answer(self.no_flow(), "retry", nid="stop-1-a0")
            task = new["tasks"]["1"]
            self.assertEqual((task["stage"], task["note"]), ("todo", ""))
            req = one(self, new.get("requests") or [])
            self.assertEqual((req["kind"], req["payload"], req["status"]),
                             ("start-task", {"task": 1, "need": "stop-1-a0"}, "open"))
            self.assertIsNone(need_of(new, "stop-1-a0"))
        with self.subTest("it cannot start"):
            new, commands = self.answer(self.no_flow(plan_error=True), "retry", nid="stop-1-a0")
            need = need_of(new, "stop-1-a0")
            self.assertNotIn("answer", need)
            self.assertEqual(need.get("options"), ["close task 1", "leave it"])
            self.assertEqual([c["need"] for c in kinds(commands, "notify")], [need])
            self.assertEqual(new.get("requests") or [], [])
            self.assertEqual(new["tasks"]["1"]["stage"], "blocked")

    def request_ids_are_never_repeated(self):
        state = self.escalated()
        seq = state["coordinator"]["seq"]
        state.setdefault("requests", []).append({"id": f"r{seq + 5}", "kind": "revise-plan", "payload": {"text": "x"},
                                                 "status": "open", "since": NOW})
        new, _ = self.answer(state, "retry")
        self.assertEqual([r["id"] for r in new["requests"]], [f"r{seq + 5}", f"r{seq + 6}"])
        later, _ = step(new, request("req-add", "add-task", title="T", what="W", depends_on=[]), NOW)
        self.assertEqual([r["id"] for r in later["requests"]], [f"r{seq + 5}", f"r{seq + 6}", f"r{seq + 7}"])
        replay, commands = self.answer(new, "retry")
        self.assertEqual((replay, commands), (new, []))


class RecoveryTest(unittest.TestCase):
    def running(self):
        """Task 1 with two parallel checks open: c.0 (lint) and c.1 (unit)."""
        flow = {"feature": "f", "task": "1", "attempt": 1, "step": "check", "count": 2,
                "open": [{"id": "c.0", "kind": "check", "name": "lint", "status": "started", "timeout": 30},
                         {"id": "c.1", "kind": "check", "name": "unit", "status": "started", "timeout": 30}]}
        return state_with(flow, 1, "implementation")

    def test_decisions_by_process_facts(self):
        state = self.running()
        alive = {"claim": True, "alive": True, "result": None, "age": 10}
        for name, facts, want in (
                ("no claim", {"claim": False, "alive": False, "result": None, "age": 0}, "relaunch"),
                ("no facts", None, "relaunch"),
                ("alive in time", alive, "leave"),
                ("alive at the timeout", dict(alive, age=30), "stop"),
                ("alive past the timeout", dict(alive, age=99), "stop"),
                ("dead with a result", dict(alive, alive=False, result={"type": "checks-passed", "data": {}}),
                 "record"),
                ("dead without a result", dict(alive, alive=False), "record")):
            with self.subTest(name):
                got = recovery(state, {"c.0": facts, "c.1": {"claim": True, "alive": True, "result": None,
                                                              "age": 0}} if facts else {"c.1": alive})
                self.assertEqual([(d["task"], d["action"], d["decision"]) for d in got],
                                 [("1", "c.0", want), ("1", "c.1", "leave")])

    def test_an_owned_need_is_not_started_again_and_its_deadline_holds(self):
        state, _ = fail_checks(checking())
        before = deepcopy(state)
        new, commands = recover(state, {}, NOW)
        self.assertEqual(kinds(commands, "need-session"), [])
        self.assertEqual(session_timers(new), session_timers(before))
        self.assertEqual(len(session_timers(new)), 1)
        self.assertEqual(need_of(new)["owner"], need_of(before)["owner"])
        self.assertEqual(len(kinds(new["coordinator"]["outbox"], "need-session")), 1)
        due = one(self, [i for i in due_inputs(new, at(900)) if i["data"]["kind"] == "need-session"])
        late, more = step(new, due, at(900))
        need = need_of(late)
        self.assertEqual((need.get("reply"), need.get("options")), ("board", OPTIONS))
        self.assertTrue(need.get("owner", {}).get("ended"))
        self.assertEqual(session_timers(late), [])
        self.assertEqual([c["need"] for c in kinds(more, "notify")], [need])

    def test_recovery_looks_only_at_active_flows_and_open_actions(self):
        state = self.running()
        state["tasks"]["1"]["stage"] = "closed"
        self.assertEqual(recovery(state, {}), [])
        done = done_state()
        self.assertEqual(recovery(done, {}), [])
        self.assertEqual(recovery(state_with(), {}), [])

    def test_a_restart_arms_the_pr_poll_timer(self):
        want = [{"id": "pr-poll", "kind": "pr-poll", "due": at(120)}]
        new, commands = recover(poll_state(), {}, NOW)
        self.assertEqual(poll_timers(new), want)
        self.assertIn("recover-poll-1-7", [c["id"] for c in commands])
        stored = poll_state()
        stored["coordinator"]["timers"] = [{"id": "pr-poll", "kind": "pr-poll", "due": at(-30)}]
        kept, _ = recover(stored, {}, NOW)
        self.assertEqual(poll_timers(kept), [{"id": "pr-poll", "kind": "pr-poll", "due": at(-30)}])
        self.assertEqual(len(due_inputs(kept, NOW)), 1)  # it fires at once
        held_new, _ = recover(poll_state(approval_required=True), {}, NOW)
        self.assertEqual(poll_timers(held_new), want)
        bare, _ = recover(poll_state(None), {}, NOW)
        self.assertEqual(poll_timers(bare), [])

    def test_a_missing_claim_launches_again_with_the_same_id(self):
        state = self.running()
        new, commands = recover(state, {"c.1": {"claim": True, "alive": True, "result": None, "age": 1}}, NOW)
        self.assertEqual(commands, [{"id": "c.0", "type": "launch", "task": "1", "attempt": 1, "action": "c.0",
                                     "kind": "check", "name": "lint", "timeout": 30}])
        self.assertEqual(new["coordinator"]["outbox"], commands)
        self.assertEqual(flow_of(new), flow_of(state))
        again, more = recover(new, {"c.1": {"claim": True, "alive": True, "result": None, "age": 1}}, NOW)
        self.assertEqual((again["coordinator"]["outbox"], more), (commands, commands))  # one entry per id

    def test_a_timed_out_process_is_stopped(self):
        state = self.running()
        facts = {"c.0": {"claim": True, "alive": True, "result": None, "age": 31},
                 "c.1": {"claim": True, "alive": True, "result": None, "age": 1}}
        new, commands = recover(state, facts, NOW)
        self.assertEqual([(c["type"], c["task"], c["action"]) for c in commands], [("stop", "1", "c.0")])
        self.assertEqual(flow_of(new), flow_of(state))

    def test_a_result_that_was_not_recorded_is_recorded(self):
        state = self.running()
        facts = {"c.0": {"claim": True, "alive": False, "result": {"type": "checks-passed", "data": {}}, "age": 5},
                 "c.1": {"claim": True, "alive": True, "result": None, "age": 1}}
        new, commands = recover(state, facts, "2026-12-27T14:10:00")
        self.assertEqual([a["id"] for a in flow_of(new)["open"]], ["c.1"])
        self.assertEqual(new["coordinator"]["seen"], ["recover-c.0"])
        self.assertEqual(new["coordinator"]["seq"], 1)
        again, more = recover(new, facts, "2026-12-27T14:11:00")
        self.assertEqual((again, more), (new, []))  # the action is closed now: nothing left to decide

    def test_a_dead_process_without_a_result_is_an_exit(self):
        state = self.running()
        facts = {"c.0": {"claim": True, "alive": False, "result": None, "age": 5, "code": 137},
                 "c.1": {"claim": True, "alive": True, "result": None, "age": 1}}
        new, commands = recover(state, facts, NOW)
        self.assertEqual(flow_of(new)["retries"], {"check": 1})
        relaunch = [c for c in kinds(commands, "launch")]
        self.assertEqual([(c["kind"], c["name"]) for c in relaunch], [("check", "lint")])

    def test_recovery_does_not_change_its_inputs(self):
        state, facts = self.running(), {"c.0": {"claim": True, "alive": False, "result": None, "age": 1}}
        before = deepcopy((state, facts))
        recover(state, facts, NOW)
        recovery(state, facts)
        self.assertEqual((state, facts), before)


class TaskErrorTest(unittest.TestCase):
    def test_a_broken_stored_flow_blocks_only_its_task(self):
        state = feature_state({1: {"attempt": 1, "stage": "implementation",
                                   "flow": {"feature": "f", "task": "1", "attempt": 1, "step": "branch", "count": 1,
                                            "open": [{"id": "a.0", "kind": "branch", "status": "started",
                                                      "timeout": 30}], "config": CONFIG}},
                               2: {"attempt": 1, "stage": "implementation",
                                   "flow": {"task": "2", "attempt": 1, "step": "tests", "count": 1,
                                            "open": [{"id": "b.0", "kind": "tests", "status": "started",
                                                      "timeout": 30}], "config": CONFIG}}})
        event = dict(result("t2-a1-aa", "b.0", "tests-written"), task="2")
        new, commands = step(state, event, NOW)
        task = new["tasks"]["2"]
        self.assertEqual((task["stage"], task["flow"]["step"]), ("blocked", "blocked"))
        self.assertEqual(new["tasks"]["1"], state["tasks"]["1"])
        [need] = new["needs"]
        self.assertEqual((need["id"], need["task"]), ("stop-2-a1", "2"))
        self.assertIn("stored flow of task 2", need["text"])
        self.assertEqual([(c["type"], c["task"]) for c in commands], [("stop", "2"), ("notify", "2")])
        self.assertEqual(new["coordinator"]["seen"], ["t2-a1-aa"])
        again, none = step(new, event, NOW)
        self.assertEqual((again, none), (new, []))

    def test_a_task_that_cannot_start_is_blocked_and_the_others_start(self):
        state = feature_state({1: {}, 2: {}})
        del state["coordinator"]["config"]
        # task 1 is requested with its own config; the automatic pick of task 2 has none to start with
        state, commands = step(state, request("req-1", "start-task", task=1, config=CONFIG), NOW)
        self.assertEqual(launched(commands), [("1", "branch")])
        self.assertEqual((stage_of(state, 1), stage_of(state, 2)), ("implementation", "blocked"))
        self.assertIn("no flow config", state["tasks"]["2"]["note"])
        self.assertEqual([n["id"] for n in state["needs"]], ["stop-2-a0"])
        self.assertEqual(state["tasks"]["1"]["flow"]["step"], "branch")

    def test_garbage_is_still_rejected(self):
        state = feature_state({1: {}})
        for event in (dict(change("s", op="phase", phase="running"), v="9"), change("s", op="phase", phase="x"),
                      inp("result", "r", task="9", action="x", type="y")):
            with self.subTest(event), self.assertRaises(ValueError):
                step(state, event, NOW)


class TaskValuesTest(unittest.TestCase):
    def test_bad_task_values_are_rejected_and_the_next_input_still_works(self):
        state = feature_state({1: {}, 2: {}})
        for name, values in (("depends not a list", {"depends": 3}), ("depends text", {"depends": ["x"]}),
                             ("depends bool", {"depends": [True]}), ("pr text", {"pr": "x"}),
                             ("issue zero", {"issue": 0}), ("stage number", {"stage": 5}),
                             ("runner", {"runner": "other"}), ("run_in", {"run_in": "elsewhere"}),
                             ("title with a line break", {"title": "a\nb"}), ("title number", {"title": 3}),
                             ("long note", {"note": "x" * 2001})):
            with self.subTest(name), self.assertRaises(ValueError):
                step(state, change("sc-bad", op="task", task="1", set=values), NOW)
        new, _ = step(state, change("sc-ok", op="task", task="1", set={"depends": ["2", 3], "runner": "tick",
                                                                       "issue": 4}), NOW)
        self.assertEqual((new["tasks"]["1"]["depends"], new["tasks"]["1"]["issue"]), ([2, 3], 4))
        _, commands = poke(state, "sc-next")  # nothing was stored: the feature goes on
        self.assertEqual(launched(commands), [("1", "branch"), ("2", "branch")])

    def test_a_bad_stored_dependency_list_blocks_only_that_task(self):
        state = feature_state({1: {"depends": 3}, 2: {}})
        new, commands = poke(state)
        self.assertEqual((stage_of(new, 1), stage_of(new, 2)), ("blocked", "implementation"))
        self.assertEqual(launched(commands), [("2", "branch")])
        self.assertEqual([n["id"] for n in new["needs"]], ["stop-1-a0"])
        again, commands = poke(new, "sc-again")  # blocked once: no second need, no error
        self.assertEqual([n["id"] for n in again["needs"]], ["stop-1-a0"])

    def test_a_block_of_another_task_does_not_change_the_reply(self):
        flow = {"feature": "f", "task": "1", "attempt": 1, "step": "waiting", "count": 4, "open": [],
                "continuation": {"id": "i.0", "kind": "implement", "status": "started", "timeout": 30},
                "question": "question", "config": CONFIG}
        state = feature_state({1: {"attempt": 1, "stage": "implementation", "flow": flow}, 2: {}})
        del state["coordinator"]["config"]  # task 2 cannot start
        new, commands = step(state, inp("answer", "a1", action="i.0", k=1, text="yes"), NOW)
        self.assertEqual(stage_of(new, 2), "blocked")
        self.assertEqual(new["tasks"]["1"]["flow"]["step"], "implement")
        [outcome] = kinds(commands, "outcome")
        self.assertEqual((outcome["task"], outcome["ok"]), ("1", True))
        self.assertEqual([c["task"] for c in kinds(commands, "notify")], ["2"])

    def test_without_a_cost_automatic_starts_stop_when_a_budget_is_set(self):
        state = feature_state({1: {}}, budget_usd=5)
        new, commands = poke(state)
        self.assertEqual((launched(commands), [n["id"] for n in new["needs"]]), ([], ["budget"]))
        state["coordinator"]["cost"] = {"total": 1.0}
        self.assertEqual(launched(poke(state)[1]), [("1", "branch")])
        self.assertEqual(launched(poke(feature_state({1: {}}))[1]), [("1", "branch")])  # no budget: no check


class RecoveryFactsTest(unittest.TestCase):
    def running(self):
        return RecoveryTest().running()

    GONE = {"claim": True, "alive": False, "result": None, "age": 5}

    def decide(self, **facts):
        rows = recovery(self.running(), {"c.0": dict(self.GONE, **facts),
                                         "c.1": {"claim": True, "alive": True, "result": None, "age": 1}})
        return rows[0]

    def test_decisions_for_the_extra_facts(self):
        for name, facts, decision, extra in (
                ("unproven group", {"unproven": True}, "leave", {}),
                ("unproven even with a result", {"unproven": True, "result": {"type": "checks-passed"}}, "leave", {}),
                ("pending result", {"pending": True}, "leave", {}),
                ("capped", {"capped": True, "code": 2}, "record",
                 {"type": "agent-exited", "data": {"code": 2, "budget_cap": True}}),
                ("capped wins over a result", {"capped": True, "result": {"type": "checks-passed", "data": {}}},
                 "record", {"type": "agent-exited", "data": {"code": None, "budget_cap": True}}),
                ("refused", {"refused": "schema", "code": 1}, "record",
                 {"type": "agent-exited", "data": {"code": 1, "rejected": "schema"}}),
                ("already recorded", {"recorded": True}, "leave", {}),
                ("result", {"result": {"type": "checks-passed"}}, "record",
                 {"type": "checks-passed", "data": {}})):
            with self.subTest(name):
                row = self.decide(**facts)
                self.assertEqual(row["decision"], decision)
                for key, value in extra.items():
                    self.assertEqual(row[key], value)

    def test_a_claim_of_a_closed_action_is_only_cleaned_up(self):
        facts = {"gone.0": {"claim": True, "alive": False, "task": "1", "result": None, "age": 1},
                 "c.0": {"claim": True, "alive": True, "result": None, "age": 1},
                 "c.1": {"claim": True, "alive": True, "result": None, "age": 1}}
        rows = recovery(self.running(), facts)
        self.assertEqual([(r["action"], r["decision"], r.get("cleanup")) for r in rows],
                         [("c.0", "leave", None), ("c.1", "leave", None), ("gone.0", "leave", True)])
        new, commands = recover(self.running(), facts, NOW)
        self.assertEqual(commands, [])  # a live task between actions keeps its parent session
        over = self.running()
        over["tasks"]["1"]["flow"]["step"] = "done"
        self.assertEqual([(c["type"], c["task"], c["what"]) for c in recover(over, facts, NOW)[1]],
                         [("cleanup", "1", "session")])
        over["tasks"]["1"]["flow"]["step"] = "branch"
        over["tasks"]["1"]["stage"] = "merged"
        self.assertEqual([c["type"] for c in recover(over, facts, NOW)[1]], ["cleanup"])

    def test_malformed_facts_are_rejected(self):
        state = self.running()
        for name, facts in (("not an object", []), ("entry not an object", {"c.0": 3}),
                            ("result without a type", {"c.0": dict(self.GONE, result={"data": {}})}),
                            ("result data", {"c.0": dict(self.GONE, result={"type": "x", "data": []})}),
                            ("result not an object", {"c.0": dict(self.GONE, result="x")}),
                            ("claim not a bool", {"c.0": {"claim": "yes"}}),
                            ("age", {"c.0": dict(self.GONE, age="old")}),
                            ("code", {"c.0": dict(self.GONE, code="x")}),
                            ("refused", {"c.0": dict(self.GONE, refused=3)})):
            with self.subTest(name):
                with self.assertRaises(ValueError):
                    recovery(state, facts)
                with self.assertRaises(ValueError):
                    recover(state, facts, NOW)

    def test_recovery_ends_for_an_ended_flow_and_records_each_action_once(self):
        state = self.running()
        state["tasks"]["1"]["flow"]["step"] = "blocked"  # ended, yet actions are listed
        facts = {"c.0": dict(self.GONE), "c.1": dict(self.GONE)}
        rows = recovery(state, facts)  # nothing to record or launch: the claims are only cleaned up
        self.assertEqual([(r["decision"], r.get("cleanup")) for r in rows], [("leave", True)] * 2)
        self.assertEqual(recover(state, facts, NOW)[1], [])
        calls = []

        def stuck(state, event, now):  # a step that does not close the action
            calls.append(event["id"])
            return deepcopy(state), []
        with patch("flowy_step.step", stuck):
            recover(self.running(), {"c.0": dict(self.GONE), "c.1": dict(self.GONE)}, NOW)
        self.assertEqual(calls, ["recover-c.0", "recover-c.1"])


class IdsAndClockTest(unittest.TestCase):
    def test_timer_input_ids_stay_within_the_id_rule(self):
        import flowy_step
        long_id = "a" * 95 + ".0"
        state = feature_state({})
        state["coordinator"]["timers"] = [{"id": f"to-{long_id}", "due": NOW, "kind": "action-timeout",
                                           "task": "1", "action": long_id},
                                          {"id": "wake-1", "due": NOW, "kind": "wake", "task": "1"}]
        events = due_inputs(state, NOW)
        self.assertEqual([e["id"] for e in events][1], "timer-wake-1-20261227140000")
        for event in events:
            self.assertTrue(flowy_step.ID_RE.fullmatch(event["id"]), event["id"])
        self.assertEqual(events[0]["data"]["timer"], f"to-{long_id}")  # the data keeps the whole id
        self.assertEqual(events, due_inputs(state, NOW))  # deterministic
        self.assertNotEqual(events[0]["id"], due_inputs(dict(state, coordinator=dict(
            state["coordinator"], timers=[dict(state["coordinator"]["timers"][0], id="to-" + "a" * 95 + ".1")])),
            NOW)[0]["id"])
        new, _ = step(state, events[0], NOW)  # and the input is understood
        self.assertEqual([t["id"] for t in new["coordinator"]["timers"]], ["wake-1"])

    def test_recover_ids_stay_within_the_id_rule(self):
        import flowy_step
        action = "b" * 98 + ".0"
        flow = {"feature": "f", "task": "1", "attempt": 1, "step": "branch", "count": 1,
                "open": [{"id": action, "kind": "branch", "status": "started", "timeout": 30}]}
        facts = {action: {"claim": True, "alive": False, "result": {"type": "branch-ready", "data": {}}, "age": 1}}
        new, _ = recover(state_with(flow, 1, "implementation"), facts, NOW)
        self.assertTrue(all(flowy_step.ID_RE.fullmatch(i) for i in new["coordinator"]["seen"]))

    def test_the_clock_must_be_naive(self):
        aware = "2026-12-27T14:00:00+00:00"
        with self.assertRaises(ValueError):
            step(state_with(), change("sc-1", op="phase", phase="running"), aware)
        with self.assertRaises(ValueError):
            due_inputs(state_with(), aware)
        state, _ = started()
        state["coordinator"]["timers"][0]["due"] = aware  # a stored due that is not naive still fires
        self.assertEqual(len(due_inputs(state, NOW)), 1)


class FlowEventsTest(unittest.TestCase):
    """`events` of step and recover: the flow events of the accepted results and answers (task 3 of #720)."""

    def test_only_an_accepted_result_or_answer_gives_an_event(self):
        state, _ = started()
        waiting, _ = QuestionTest().waiting()
        broken = feature_state({2: {"attempt": 1, "stage": "implementation",
                                    "flow": {"task": "2", "attempt": 1, "step": "tests", "count": 1,
                                             "open": [{"id": "b.0", "kind": "tests", "status": "started",
                                                       "timeout": 30}], "config": CONFIG}}})
        accepted, _ = step(state, result("t1-a1-aa", "req-1.0", "branch-ready"), NOW)
        cases = (
            ("accepted result", state, result("t1-a1-aa", "req-1.0", "branch-ready"),
             [{"v": "1.1", "id": "t1-a1-aa", "task": "1", "attempt": 1, "type": "branch-ready",
               "action": "req-1.0", "data": {}, "producer": {"role": "coordinator"}, "ts": NOW}]),
            ("accepted answer", waiting, inp("answer", "a1", action="i.0", k=1, text="the shared one"),
             [{"id": "a1", "task": "1", "attempt": 1, "type": "answered", "action": "i.0",
               "data": {"answer": "the shared one"}}]),
            ("another attempt", state, result("r1", "req-1.0", "branch-ready", attempt=0), []),
            ("action not open", state, result("r2", "req-1.9", "branch-ready"), []),
            ("answer nothing waits for", state, inp("answer", "a2", action="i.0", k=1, text="x"), []),
            ("replay", accepted, result("t1-a1-aa", "req-1.0", "branch-ready"), []),
            ("request", state, request("req-2", "retry", task=1), []),
            ("state-change", state, change("sc-1", op="stage", stage="in-progress"), []),
            ("broken stored flow", broken, dict(result("t2-a1-aa", "b.0", "tests-written"), task="2"), []))
        for name, before, event, want in cases:
            with self.subTest(name):
                out = []
                got = step(before, event, NOW, events=out)
                self.assertEqual(got, step(before, event, NOW))
                self.assertEqual(len(out), len(want), out)
                for have, expected in zip(out, want):
                    self.assertEqual({k: have.get(k) for k in expected}, expected)
        with self.subTest("without events"):
            self.assertEqual(step(state, result("t1-a1-aa", "req-1.0", "branch-ready"), NOW),
                             step(state, result("t1-a1-aa", "req-1.0", "branch-ready"), NOW, events=[]))

    def test_recover_gives_the_event_of_each_recorded_result(self):
        state = RecoveryTest().running()
        facts = {"c.0": {"claim": True, "alive": False, "result": {"type": "checks-passed", "data": {}}, "age": 5},
                 "c.1": {"claim": True, "alive": True, "result": None, "age": 1}}
        out = []
        got = recover(state, facts, NOW, events=out)
        self.assertEqual(got, recover(state, facts, NOW))
        self.assertEqual([(e["id"], e["type"], e["action"]) for e in out],
                         [("recover-c.0", "checks-passed", "c.0")])
        self.assertIs(out[0]["data"].get("recovered"), True)


class PlanFactTest(unittest.TestCase):
    """`coordinator.plans`: facts the coordinator read from each task's 0_plan.md (task 1 of #771)."""

    @staticmethod
    def level(config, level, reviewers):
        return dict(config, level=level, reviewers=reviewers)

    def plans_state(self, plans, tasks=None, **extra):
        state = feature_state(tasks or {1: {}, 2: {}}, **extra)
        state["coordinator"]["plans"] = plans
        return state

    def test_a_start_takes_the_config_and_hash_of_the_task_plan(self):
        fast, heavy = self.level(CONFIG, "fast", ["a"]), self.level(CONFIG, "heavy", ["a", "b", "c"])
        plans = {"1": {"hash": "h1", "config": fast}, "2": {"hash": "h2", "config": heavy}}
        with self.subTest("the request for task 1"):
            new, _ = step(self.plans_state(plans), request("req-1", "start-task", task=1), NOW)
            new, _ = step(new, change("sc-1", op="phase", phase="running"), NOW)
            task = new["tasks"]["1"]
            self.assertEqual((task["flow"]["config"], task.get("plan_hash")), (fast, "h1"))
        with self.subTest("the automatic pick of 2"):
            new, _ = poke(self.plans_state(plans))
            self.assertEqual((new["tasks"]["2"]["flow"]["config"], new["tasks"]["2"].get("plan_hash")), (heavy, "h2"))
            self.assertEqual((new["tasks"]["1"]["flow"]["config"], new["tasks"]["1"].get("plan_hash")), (fast, "h1"))
        with self.subTest("the payload config wins, the hash is stored"):
            state = self.plans_state(plans, {1: {}})
            state["coordinator"]["cap"] = 1
            new, _ = step(state, request("req-2", "start-task", task=1, config=CONFIG), NOW)
            new, _ = step(new, change("sc-2", op="phase", phase="running"), NOW)
            task = new["tasks"]["1"]
            self.assertEqual((task["flow"]["config"], task.get("plan_hash")), (CONFIG, "h1"))
        with self.subTest("no entry for the task"):
            new, _ = poke(self.plans_state({"2": {"hash": "h2", "config": heavy}}))
            task = new["tasks"]["1"]
            self.assertEqual(task["flow"]["config"], CONFIG)
            self.assertNotIn("plan_hash", task)

    def test_a_plan_that_cannot_give_a_config_refuses_the_request_and_blocks_a_pick(self):
        error = "unknown review level bogus in the task plan"
        plans = {"1": {"hash": "h1", "error": error}}
        with self.subTest("the request is refused"):
            state = self.plans_state(plans, {1: {}}, stage="todo")
            with self.assertRaisesRegex(ValueError, "unknown review level bogus"):
                step(state, request("req-1", "start-task", task=1), NOW)
        with self.subTest("the automatic pick blocks the task"):
            new, commands = poke(self.plans_state(plans, {1: {}}))
            task = new["tasks"]["1"]
            self.assertEqual(task["stage"], "blocked")
            self.assertEqual([n["id"] for n in new["needs"]], ["stop-1-a0"])
            self.assertIn("unknown review level bogus", task["note"])
            self.assertEqual(kinds(commands, "launch"), [])

    def test_a_retry_and_a_pr_round_take_the_fresh_plan_config_and_hash(self):
        heavy = self.level(CONFIG, "heavy", ["a", "b", "c"])
        blocked = {"feature": "f", "task": "1", "attempt": 1, "step": "blocked", "count": 1, "open": [],
                   "before": {"feature": "f", "task": "1", "attempt": 1, "step": "branch", "count": 1, "open": []}}
        done = {"feature": "f", "task": "1", "attempt": 1, "step": "done", "open": [], "count": 9, "pr": 44}
        cases = (("retry", blocked, "implementation", request("req-1", "retry", task=1)),
                 ("pr round", done, "pr-review",
                  request("req-2", "start-task", task=1, pr_round={"round": 1, "only": []})))
        for name, flow, stage, event in cases:
            for fresh in (True, False):
                with self.subTest(name, plans=fresh):
                    state = state_with(flow, 1, stage)
                    state["tasks"]["1"]["plan_hash"] = "old"
                    if fresh:
                        state["coordinator"]["plans"] = {"1": {"hash": "h2", "config": heavy}}
                    new, _ = step(state, event, NOW)
                    task = new["tasks"]["1"]
                    self.assertEqual((task["flow"]["config"], task.get("plan_hash")),
                                     (heavy, "h2") if fresh else (CONFIG, "old"))

    def test_a_retry_with_other_reviewers_reviews_again_with_all_of_them(self):
        fast = self.level(CONFIG, "fast", ["a"])
        heavy = self.level(CONFIG, "heavy", ["a", "b", "c"])
        review = {"kind": "review", "name": "a", "id": "old.0", "status": "pending", "timeout": 30}
        flow = {"feature": "f", "task": "1", "attempt": 1, "step": "blocked", "count": 3, "open": [], "config": fast,
                "before": {"feature": "f", "task": "1", "attempt": 1, "step": "review", "count": 3, "round": 1,
                           "open": [review]}}
        state = state_with(flow, 1, "blocked")
        state["tasks"]["1"]["flow"]["config"] = fast
        state["coordinator"]["plans"] = {"1": {"hash": "h2", "config": heavy}}
        new, commands = step(state, request("req-1", "retry", task=1), NOW)
        launched = [c["name"] for c in kinds(commands, "launch")]
        self.assertEqual(sorted(launched), ["a", "b", "c"])
        self.assertEqual(sorted(a["name"] for a in new["tasks"]["1"]["flow"]["open"]), ["a", "b", "c"])
        self.assertEqual(new["tasks"]["1"]["flow"]["count"], 3)

    def test_a_start_request_with_worktree_false_is_refused_with_a_reason(self):
        state = state_with()
        state["coordinator"]["config"] = CONFIG
        with self.assertRaisesRegex(ValueError, "a coordinator task always uses a worktree"):
            step(state, request("req-1", "start-task", task=1, worktree=False), NOW)
        new, _ = step(state, request("req-2", "start-task", task=1, worktree=True), NOW)
        self.assertIn(new["tasks"]["1"]["stage"], ("todo", "implementation"))  # a free task is scheduled at once
        new, _ = step(new, change("sc-1", op="phase", phase="running"), NOW)
        started_state, _ = started()
        with self.subTest("a running flow"), self.assertRaisesRegex(ValueError, "always uses a worktree"):
            step(started_state, request("req-3", "start-task", task=1, worktree=False), NOW)

    def test_an_approved_scope_answer_renews_the_plan_hash(self):
        flow = {"feature": "f", "task": "1", "attempt": 1, "step": "implement", "count": 4,
                "open": [{"id": "i.0", "kind": "implement", "status": "started", "timeout": 30}]}
        state, _ = step(state_with(flow, 1, "implementation"),
                        result("q1", "i.0", "question", kind="scope", path="docs/x.md", text="may I?"), NOW)
        state, _ = step(state, result("d1", "q1.0", "decided", decision="ask", text="may I?"), NOW)
        self.assertEqual(flow_of(state)["step"], "waiting")
        state["tasks"]["1"]["plan_hash"] = "old"
        for name, plans, want in (("marked", {"1": {"hash": "h2", "scope": "i.0"}}, "h2"),
                                  ("no mark", {"1": {"hash": "h2"}}, "old"),
                                  ("another action", {"1": {"hash": "h2", "scope": "i.9"}}, "old")):
            with self.subTest(name):
                given = deepcopy(state)
                given["coordinator"]["plans"] = plans
                new, _ = step(given, inp("answer", "a1", action="i.0", k=1, text="yes"), NOW)
                self.assertEqual(flow_of(new)["step"], "implement")
                self.assertEqual(new["tasks"]["1"].get("plan_hash"), want)


def wrap_task(stage="pr-review", pr=44, n="2", **extra):
    flow = {"feature": "f", "task": n, "attempt": 1, "step": "done", "open": [], "count": 1, "pr": pr, "config": CONFIG}
    return dict({"stage": stage, "attempt": 1, "pr": pr, "flow": flow}, **extra)


def wrap_state(**top):
    """Task 1 is merged, task 2 waits for its merge."""
    return feature_state({1: {"stage": "merged", "attempt": 1, "pr": 41}, 2: wrap_task()}, **top)


def last_merge(state=None, id_="pr-2-44-aa", now=NOW):
    return step(state or wrap_state(), pr_state(id_, "merged", "passed", task="2"), now)


def wrapups(commands):
    return [c for c in commands if c["type"] == "wrapup"]


def wrap_timers(state):
    return [t for t in state["coordinator"]["timers"] if t["kind"] == "wrapup"]


def wrap_due(state, now):
    return [e for e in due_inputs(state, now) if e["data"]["kind"] == "wrapup"]


def wrap_result(id_, sig, attempt, ok, **extra):
    return change(id_, op="wrapup", signature=sig, attempt=attempt, ok=ok, **extra)


class WrapupTest(unittest.TestCase):
    def test_the_last_merge_starts_one_wrapup_after_the_session_cleanup(self):
        new, commands = last_merge()
        self.assertEqual([c["type"] for c in commands], ["cleanup", "wrapup"])
        self.assertEqual([c["what"] for c in commands if c["type"] == "cleanup"], ["session"])
        [cmd] = wrapups(commands)
        self.assertRegex(cmd["signature"], r"^[0-9a-f]{16}$")
        self.assertEqual(cmd["attempt"], 1)
        self.assertEqual(new["coordinator"]["wrapup"], {"signature": cmd["signature"], "attempts": 1, "status": "running"})
        self.assertEqual(wrap_timers(new), [{"id": f"wrapup-{cmd['signature']}-1", "kind": "wrapup", "task": cmd["task"],
                                             "due": at(flowy_step.WRAPUP_TIMEOUT)}])
        with self.subTest("feature PR wanted"):
            _, with_pr = last_merge(wrap_state(branch="feature/x", github_repo="o/r"))
            self.assertEqual([c["type"] for c in with_pr], ["feature-pr", "cleanup", "wrapup"])
        with self.subTest("a task is still todo"):
            state = feature_state({1: {"stage": "merged", "attempt": 1, "pr": 41}, 2: wrap_task(), 3: {}})
            new3, commands3 = last_merge(state)
            self.assertEqual((wrapups(commands3), "wrapup" in new3["coordinator"], wrap_timers(new3)), ([], False, []))
        with self.subTest("a replay"):
            again, more = step(new, pr_state("pr-2-44-aa", "merged", "passed", task="2"), NOW)
            self.assertEqual((more, again["coordinator"]["wrapup"]), ([], new["coordinator"]["wrapup"]))
            _, more = poke(new, "sc-poke-2")
            self.assertEqual(wrapups(more), [])
        with self.subTest("feature released"):
            released, commands4 = last_merge(wrap_state(stage="released"))
            self.assertEqual((wrapups(commands4), "wrapup" in released["coordinator"]), ([], False))

    def test_a_result_ends_retries_or_gives_up_after_five(self):
        started_, commands = last_merge()
        self.assertEqual(len(wrapups(commands)), 1)
        sig = wrapups(commands)[0]["signature"]
        with self.subTest("ok"):
            new, out = step(started_, wrap_result("sc-w1", sig, 1, True, report="report.md"), NOW)
            self.assertEqual(new["coordinator"]["wrapup"]["status"], "done")
            self.assertEqual(wrap_timers(new), [])
            [note] = kinds(out, "notify")
            self.assertTrue(note["title"])
            self.assertIn("report.md", note["need"]["text"])
            self.assertEqual(note["need"]["id"], f"wrapup-{sig}")
        with self.subTest("failed, then retried from its own timer"):
            failed, out = step(started_, wrap_result("sc-w2", sig, 1, False, reason="x"), NOW)
            self.assertEqual((failed["coordinator"]["wrapup"]["status"], failed["coordinator"]["wrapup"]["reason"]),
                             ("waiting", "x"))
            self.assertEqual([t["due"] for t in wrap_timers(failed)], [at(flowy_step.WRAPUP_RETRY)])
            self.assertEqual(kinds(out, "notify"), [])
            self.assertEqual(wrap_due(failed, at(flowy_step.WRAPUP_RETRY - 1)), [])
            [event] = wrap_due(failed, at(flowy_step.WRAPUP_RETRY))
            again, out = step(failed, event, at(flowy_step.WRAPUP_RETRY))
            [cmd] = wrapups(out)
            self.assertEqual((cmd["signature"], cmd["attempt"]), (sig, 2))
            self.assertEqual((again["coordinator"]["wrapup"]["status"], again["coordinator"]["wrapup"]["attempts"]),
                             ("running", 2))
        with self.subTest("a timeout counts as a failure"):
            [event] = wrap_due(started_, at(flowy_step.WRAPUP_TIMEOUT))
            late, out = step(started_, event, at(flowy_step.WRAPUP_TIMEOUT))
            self.assertEqual(late["coordinator"]["wrapup"]["status"], "waiting")
            self.assertIn(str(flowy_step.WRAPUP_TIMEOUT), late["coordinator"]["wrapup"]["reason"])
            self.assertEqual(len(wrap_timers(late)), 1)
        with self.subTest("five failures"):
            state, clock, out = started_, 0, commands
            for attempt in range(1, flowy_step.WRAPUP_MAX + 1):
                self.assertEqual([c["attempt"] for c in wrapups(out)], [attempt])
                state, out = step(state, wrap_result(f"sc-f{attempt}", sig, attempt, False, reason="boom"), at(clock))
                if attempt < flowy_step.WRAPUP_MAX:
                    self.assertEqual(state["coordinator"]["wrapup"]["status"], "waiting")
                    clock += flowy_step.WRAPUP_RETRY
                    [event] = wrap_due(state, at(clock))
                    state, out = step(state, event, at(clock))
            self.assertEqual(state["coordinator"]["wrapup"]["status"], "failed")
            self.assertEqual(state["coordinator"]["wrapup"]["reason"], "boom")
            self.assertEqual((wrap_timers(state), wrapups(out)), ([], []))
            [note] = kinds(out, "notify")
            self.assertIn("boom", note["need"]["text"])
        with self.subTest("a stale result"):
            for bad in (("0" * 16, 1), (sig, 2)):
                new, out = step(started_, wrap_result("sc-s" + str(bad[1]), *bad, True), NOW)
                self.assertEqual(new["coordinator"]["wrapup"], started_["coordinator"]["wrapup"])
                self.assertEqual(wrap_timers(new), wrap_timers(started_))
                self.assertEqual((kinds(out, "notify"), wrapups(out)), ([], []))
                self.assertIn("sc-s" + str(bad[1]), new["coordinator"]["seen"])
                self.assertEqual([c.get("ok") for c in kinds(out, "outcome")], [True])

    def test_a_done_wrapup_is_not_rerun_and_a_later_task_runs_it_again(self):
        started_, commands = last_merge()
        self.assertEqual(len(wrapups(commands)), 1)
        sig = wrapups(commands)[0]["signature"]
        done, _ = step(started_, wrap_result("sc-w1", sig, 1, True, report="report.md"), NOW)
        synced, out = step(done, change("sc-sync", op="sync"), at(10))
        self.assertEqual((wrapups(out), kinds(out, "notify")), ([], []))
        recovered, out = recover(done, {}, at(20))
        self.assertEqual((wrapups(out), kinds(out, "notify")), ([], []))
        self.assertEqual(recovered["coordinator"]["wrapup"], done["coordinator"]["wrapup"])
        added, out = step(done, change("sc-t3", op="task", task="3", set={"title": "later"}), at(30))
        self.assertEqual(wrapups(out), [])
        added["tasks"]["3"].update(wrap_task(n="3", pr=45))
        added["tasks"]["3"]["stage"] = "pr-review"
        final, out = step(added, pr_state("pr-3-45-aa", "merged", "passed", pr=45, task="3"), at(40))
        [cmd] = wrapups(out)
        self.assertNotEqual(cmd["signature"], sig)
        self.assertEqual(cmd["attempt"], 1)
        self.assertEqual(final["coordinator"]["wrapup"],
                         {"signature": cmd["signature"], "attempts": 1, "status": "running"})



class WrapupGuardTest(unittest.TestCase):
    """A wrap-up whose set of merged tasks changed, or whose plan approval is missing again, is dropped; attempts
    of one signature are never numbered twice."""

    def started(self):
        new, commands = last_merge()
        [cmd] = wrapups(commands)
        return new, cmd["signature"]

    def test_a_task_added_while_a_wrapup_runs_drops_it_and_its_result(self):
        started_, sig = self.started()
        added, out = step(started_, change("sc-t3", op="task", task="3", set={"title": "later"}), at(10))
        self.assertEqual((added["coordinator"]["wrapup"]["status"], wrap_timers(added), wrapups(out)),
                         ("dropped", [], []))
        late, out = step(added, wrap_result("sc-w1", sig, 1, True, report="report.md"), at(20))
        self.assertEqual((kinds(out, "notify"), late["coordinator"]["wrapup"]["status"]), ([], "dropped"))

    def test_an_obsolete_timer_or_result_starts_nothing(self):
        started_, sig = self.started()
        failed, _ = step(started_, wrap_result("sc-w1", sig, 1, False, reason="x"), NOW)
        [event] = wrap_due(failed, at(flowy_step.WRAPUP_RETRY))
        for name, base in (("waiting timer", failed), ("running result", started_)):
            with self.subTest(name):
                changed = deepcopy(base)
                changed["tasks"]["3"] = {"stage": "implementation", "attempt": 1}  # no step has seen it yet
                if name == "waiting timer":
                    new, out = step(changed, event, at(flowy_step.WRAPUP_RETRY))
                else:
                    new, out = step(changed, wrap_result("sc-w2", sig, 1, True, report="report.md"), NOW)
                self.assertEqual((wrapups(out), kinds(out, "notify")), ([], []))
                self.assertEqual((new["coordinator"]["wrapup"]["status"], wrap_timers(new)), ("dropped", []))

    def test_a_missing_plan_approval_holds_the_wrapup_and_the_approval_restarts_it(self):
        self.assertIn("wrapup", flowy_step.HELD)
        held_state, commands = last_merge(wrap_state(approval_required=True))
        self.assertEqual((wrapups(commands), "wrapup" in held_state["coordinator"]), ([], False))
        started_, sig = self.started()
        started_["approval_required"] = True
        held_, out = poke(started_, "sc-poke-h")
        self.assertEqual((held_["coordinator"]["wrapup"]["status"], wrap_timers(held_), wrapups(out)),
                         ("dropped", [], []))
        held_["plan_approval"] = {"by": "dev"}
        approved, out = poke(held_, "sc-poke-a")
        [cmd] = wrapups(out)
        self.assertEqual((cmd["signature"], cmd["attempt"]), (sig, 2))
        self.assertEqual(approved["coordinator"]["wrapup"]["status"], "running")

    def test_a_set_that_comes_back_keeps_its_retry_count_and_new_result_ids(self):
        started_, sig = self.started()
        failed, _ = step(started_, wrap_result("sc-w1", sig, 1, False, reason="x"), NOW)
        added, _ = step(failed, change("sc-t3", op="task", task="3", set={"title": "later"}), at(10))
        added["tasks"]["3"].update(wrap_task(n="3", pr=45))
        other, out = step(added, pr_state("pr-3-45-aa", "merged", "passed", pr=45, task="3"), at(20))
        [cmd] = wrapups(out)
        self.assertEqual((cmd["attempt"], other["coordinator"]["wrapup_history"][sig]["attempts"]), (1, 1))
        other["tasks"]["3"]["stage"] = "closed"  # closed unmerged: the first set is back
        back, out = poke(other, "sc-poke-b")
        [cmd] = wrapups(out)
        self.assertEqual((cmd["signature"], cmd["attempt"]), (sig, 2))
        done, out = step(back, wrap_result(f"wrapup-{sig}-2", sig, 2, True, report="report.md"), at(30))
        self.assertEqual(done["coordinator"]["wrapup"]["status"], "done")
        self.assertEqual(len(kinds(out, "notify")), 1)

    def test_a_set_whose_attempts_are_used_up_fails_when_it_comes_back(self):
        state, sig = self.started()
        for attempt in range(1, flowy_step.WRAPUP_MAX):
            state, _ = step(state, wrap_result(f"wrapup-{sig}-{attempt}", sig, attempt, False, reason="x"), at(attempt))
            [event] = wrap_due(state, at(attempt + flowy_step.WRAPUP_RETRY))
            state, out = step(state, event, at(attempt + flowy_step.WRAPUP_RETRY))
            [cmd] = wrapups(out)
        self.assertEqual(cmd["attempt"], flowy_step.WRAPUP_MAX)
        added, _ = step(state, change("sc-t3", op="task", task="3", set={"title": "later"}), at(1000))
        self.assertEqual(added["coordinator"]["wrapup"]["status"], "dropped")
        added["tasks"]["3"]["stage"] = "closed"  # closed unmerged while the fifth attempt ran: the set is back
        back, out = poke(added, "sc-poke-c", at(1010))
        self.assertEqual((wrapups(out), wrap_timers(back)), ([], []))
        self.assertEqual(back["coordinator"]["wrapup"]["status"], "failed")
        [note] = kinds(out, "notify")
        self.assertIn(f"after {flowy_step.WRAPUP_MAX} attempts", note["need"]["text"])
        again, out = poke(back, "sc-poke-d", at(1020))
        self.assertEqual((wrapups(out), kinds(out, "notify")), ([], []))

    def test_a_done_set_that_comes_back_is_not_run_again(self):
        started_, sig = self.started()
        done, _ = step(started_, wrap_result(f"wrapup-{sig}-1", sig, 1, True, report="report.md"), at(5))
        moved, out = step(done, change("sc-pr45", op="task", task="2", set={"pr": 45}), at(10))
        self.assertEqual(len(wrapups(out)), 1)  # another set: its own wrap-up
        back, out = step(moved, change("sc-pr44", op="task", task="2", set={"pr": 44}), at(20))
        self.assertEqual((wrapups(out), kinds(out, "notify")), ([], []))
        self.assertEqual((back["coordinator"]["wrapup"]["signature"], back["coordinator"]["wrapup"]["status"]),
                         (sig, "done"))

    def test_attempt_numbers_never_repeat_after_many_other_sets(self):
        started_, sig = self.started()
        state = started_
        for k in range(25):
            state, _ = step(state, change(f"sc-pr{k}", op="task", task="2", set={"pr": 100 + k}), at(10 + k))
        back, out = step(state, change("sc-pr44", op="task", task="2", set={"pr": 44}), at(50))
        [cmd] = wrapups(out)
        self.assertEqual((cmd["signature"], cmd["attempt"]), (sig, 2))
        done, out = step(back, wrap_result(f"wrapup-{sig}-2", sig, 2, True, report="report.md"), at(60))
        self.assertEqual((done["coordinator"]["wrapup"]["status"], len(kinds(out, "notify"))), ("done", 1))


if __name__ == "__main__":
    unittest.main()
