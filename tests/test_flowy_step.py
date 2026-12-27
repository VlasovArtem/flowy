"""step(): the life of one task as a pure function (docs/coordinator.md)."""
import ast
import json
import sys
import unittest
from contextlib import ExitStack
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "bin"))
import flowy_flow
from flowy_step import step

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
        self.assertEqual(len(CASES), 84)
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
                expected_task = {**case["task"], **case["changes"]}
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
        self.assertEqual(commands[0], {"id": "req-1.0", "type": "launch", "task": "1", "attempt": 1,
                                       "action": "req-1.0", "kind": "branch", "timeout": 30})
        self.assertEqual(commands[-1], {"id": "req-1.c1", "type": "outcome", "task": "1", "input": "req-1", "ok": True})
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

    def test_feature_level_requests_are_not_here(self):
        for kind in ("add-task", "revise-plan"):
            with self.subTest(kind), self.assertRaises(ValueError):
                step(state_with(), request("r", kind), NOW)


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
                self.assertEqual([(c["type"], c.get("action")) for c in commands],
                                 [("stop", "req-1.0"), ("outcome", None)])
                self.assertEqual(task["flow"]["before"]["step"], "branch")

    def test_retry_after_a_stop_continues_from_before(self):
        state, _ = started()
        stopped, _ = step(state, change("sc-1", op="task", task="1", set={"stage": "blocked"}), NOW)
        again, commands = step(stopped, request("req-9", "retry", task=1), NOW)
        task = again["tasks"]["1"]
        self.assertEqual((task["attempt"], task["stage"], task["flow"]["step"]), (2, "implementation", "branch"))
        launch = kinds(commands, "launch")[0]
        self.assertEqual((launch["id"], launch["kind"], launch["attempt"]), ("req-9.0", "branch", 2))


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

    def test_feature_stage_and_phase(self):
        new, _ = step(state_with(), change("sc-1", op="stage", stage="in-progress"), NOW)
        new, _ = step(new, change("sc-2", op="phase", phase="running"), NOW)
        self.assertEqual((new["stage"], new["phase"]), ("in-progress", "running"))

    def test_failures(self):
        for name, event in (
                ("unknown stage", change("s", op="task", task="1", set={"stage": "weird"})),
                ("unknown key", change("s", op="task", task="1", set={"flow": {}})),
                ("empty set", change("s", op="task", task="1", set={})),
                ("unknown task", change("s", op="task", task="8", set={"stage": "todo"})),
                ("bad feature stage", change("s", op="stage", stage="weird")),
                ("bad phase", change("s", op="phase", phase="weird")),
                ("op of the feature level", change("s", op="need", need={}))):
            with self.subTest(name), self.assertRaises(ValueError):
                step(state_with(), event, NOW)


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
        self.assertEqual(names, {"re", "copy", "flowy_flow"})

    def test_decide_is_still_the_decider(self):
        self.assertTrue(callable(flowy_flow.decide))


if __name__ == "__main__":
    unittest.main()
