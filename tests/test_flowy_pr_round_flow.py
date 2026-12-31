"""flowy-state flow-pr-round: a PR round is a new attempt of a finished flow that begins with pr-fix (ADR 0041)."""
import fcntl
import json
import unittest

from tests.test_flowy_events import EventCase, REPO_NAME
from tests import test_flowy_flow_state as flow_state
from tests.state_helper import write_state

import flowy_events  # noqa: E402  (tests.test_flowy_flow_state puts bin/ on the path)

CFG = dict(flow_state.CONFIG, checks=["lint"], reviewers=["a"])
OLD_EVENT = "old-final"
KEPT = {"feature", "task", "attempt", "step", "open", "count", "pr", "reviewed", "pr_round", "config", "last"}


# FlowStateTest's helpers are borrowed; importing the module (not the class) keeps its tests out of this file.
class PrRoundFlowTest(EventCase):
    task = flow_state.FlowStateTest.task
    flow = flow_state.FlowStateTest.flow
    open_actions = flow_state.FlowStateTest.open_actions
    action = flow_state.FlowStateTest.action
    make = flow_state.FlowStateTest.make
    decide = flow_state.FlowStateTest.decide
    step = flow_state.FlowStateTest.step
    logged = flow_state.FlowStateTest.logged
    action_events = flow_state.FlowStateTest.action_events
    refuse_both = flow_state.FlowStateTest.refuse_both

    def setUp(self):
        super().setUp()
        self.patch_state(github_repo=REPO_NAME)

    # helpers

    def done_flow(self, **over):
        flow = {"feature": "feat", "task": "1", "attempt": 3, "step": "done", "open": [], "count": 9, "pr": 7,
                "reviewed": True, "missing_tests": ["t.one"], "findings": [{"id": "F1", "severity": "major"}],
                "unresolved": [], "failures": ["lint"], "round": 1, "fixes": 2, "retries": {"check": 1},
                "config": CFG, "last": {"event": OLD_EVENT, "step": "done", "actions": []}}
        flow.update(over)
        return {k: v for k, v in flow.items() if v is not None}

    def finished(self, flow=None, **task):
        """Task 1 with a finished flow of attempt 3 and its decision line already logged (no repair write)."""
        self.patch_task("1", runner="tick", stage="pr-review", attempt=3, flow=flow or self.done_flow(), **task)
        line = {"v": "1.1", "type": "decision", "id": f"decision-{OLD_EVENT}", "feature": "feat", "task": "1",
                "attempt": 3, "event": OLD_EVENT, "step": "done", "actions": [], "ts": "2026-12-19T10:00:00"}
        with open(self.dir / "events.jsonl", "a") as log:
            log.write(json.dumps(line) + "\n")

    def round(self, *args, n="1"):
        return self.cmd("flow-pr-round", n, *args)

    def start_round(self, *args):
        self.finished()
        r = self.round("--round", "1", *args)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    # AC-13

    def test_pr_round_starts_attempt(self):
        self.patch_state(requests=[{"id": "r1", "kind": "retry", "status": "open", "payload": {"task": "1"}}])
        self.finished()
        r = self.round("--round", "2", "--only", "C1,C3", "--escalate")
        self.assertEqual(r.returncode, 0, r.stderr)
        actions = json.loads(r.stdout)
        event = flowy_events.action_event_id("1", 4, "pr-round")
        self.assertEqual([(a["kind"], a["round"], a["only"], a["escalate"], a["status"]) for a in actions],
                         [("pr-fix", 2, ["C1", "C3"], True, "pending")])
        self.assertEqual(actions[0]["id"], f"{event}.0")
        task, flow = self.task(), self.flow()
        self.assertEqual((task["attempt"], flow["attempt"], flow["step"], flow["count"]), (4, 4, "pr-fix", 1))
        self.assertEqual(flow["open"], actions)
        self.assertEqual((flow["pr"], flow["reviewed"], flow["config"]), (7, True, CFG))
        self.assertEqual(flow["pr_round"], {"round": 2, "only": ["C1", "C3"]})
        self.assertLessEqual(set(flow), KEPT)
        for gone in ("missing_tests", "findings", "unresolved", "failures", "round", "fixes", "validation", "retries",
                     "before", "reason"):
            self.assertNotIn(gone, flow)
        self.assertEqual(flow["last"], {"event": event, "step": "pr-fix", "actions": [f"{event}.0"]})
        lines = [e for e in self.logged() if e.get("event") == event]
        self.assertEqual([(e["type"], e["step"], e["attempt"]) for e in lines], [("decision", "pr-fix", 4)])
        self.assertEqual(self.state()["requests"][0]["status"], "done")
        with self.subTest("no ids, no escalation"):
            self.finished()
            [action] = json.loads(self.round("--round", "1").stdout)
            self.assertEqual((action["round"], action["only"], action["escalate"]), (1, [], False))
            self.assertEqual(self.flow()["pr_round"], {"round": 1, "only": []})

    def test_pr_round_refusals(self):
        def stage(value):
            return lambda: self.patch_task("1", stage=value)

        def drop_flow():
            st = self.state()
            del st["tasks"]["1"]["flow"]
            write_state(self.dir, st)

        def replace(**over):
            return lambda: self.finished(self.done_flow(**over))

        running = {"id": "x.0", "kind": "check", "name": "lint", "status": "pending", "timeout": 30}
        cases = {
            "model task": (lambda: self.patch_task("1", runner="model"), "1", ["--round", "1"]),
            "no flow": (drop_flow, "1", ["--round", "1"]),
            "flow running": (replace(step="check", open=[running], count=1), "1", ["--round", "1"]),
            "blocked": (replace(step="blocked", reason="developer required"), "1", ["--round", "1"]),
            "failed": (replace(step="failed", reason="retry limit"), "1", ["--round", "1"]),
            "no pr": (replace(pr=None), "1", ["--round", "1"]),
            "merged": (stage("merged"), "1", ["--round", "1"]),
            "released": (stage("released"), "1", ["--round", "1"]),
            "closed": (stage("closed"), "1", ["--round", "1"]),
            "closed unmerged": (lambda: self.patch_task("1", stage="failed", note="PR #7 closed unmerged"),
                                "1", ["--round", "1"]),
            "unknown task": (lambda: None, "9", ["--round", "1"]),
            "round zero": (lambda: None, "1", ["--round", "0"]),
            "round negative": (lambda: None, "1", ["--round", "-1"]),
            "round not a number": (lambda: None, "1", ["--round", "x"]),
            "empty id": (lambda: None, "1", ["--round", "1", "--only", "C1,,C2"]),
            "id with a space": (lambda: None, "1", ["--round", "1", "--only", "C 1"]),
            "id with a slash": (lambda: None, "1", ["--round", "1", "--only", "../C1"]),
        }
        for name, (setup, n, args) in cases.items():
            with self.subTest(name):
                self.finished()
                setup()
                before = self.snapshot()
                r = self.round(*args, n=n)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertRegex(r.stderr, r"^flowy-state: flow-pr-round: \S")
                self.assertNotIn("Traceback", r.stderr)
                self.assertEqual(r.stdout, "")
                self.assertEqual(self.snapshot(), before)

    def test_pr_round_refused_while_alive(self):
        self.finished()
        folder = self.dir / "tasks" / "1" / ".run" / "actions" / "old.0"
        folder.mkdir(parents=True)
        claim = folder / "claim.json"
        claim.write_text("{}")
        before = self.snapshot()
        with open(claim) as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            r = self.round("--round", "1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("live launcher", r.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_stopped_round_continues(self):
        [fix] = self.start_round("--only", "C2")
        self.step("pr-fixed", fix["id"], {"changed": True})
        self.step("generated", self.action("generate"))
        check = self.action("check")
        decider = self.step("blocked", check, {"text": "stuck"})[0]["id"]
        self.step("decided", decider, {"decision": "allow"})
        stopped = self.flow()
        self.assertEqual(stopped["step"], "blocked")
        self.assertEqual(stopped["pr_round"], {"round": 1, "only": ["C2"]})
        step = stopped["before"]["step"]
        attempt = self.task()["attempt"]
        actions = json.loads("\n".join(self.ok("flow-continue", "1")))
        flow = self.flow()
        self.assertEqual((flow["attempt"], self.task()["attempt"]), (attempt + 1, attempt + 1))
        self.assertEqual(flow["step"], step)
        self.assertEqual(flow["open"], actions)
        self.assertEqual(flow["pr_round"], {"round": 1, "only": ["C2"]})
        self.assertEqual((flow["pr"], flow["reviewed"]), (7, True))

    def test_action_agent_refused_pr_round(self):
        self.finished()
        self.env = dict(self.env, FLOWY_RESULT=str(self.dir / "result.json"))
        before = self.snapshot()
        r = self.round("--round", "1")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("FLOWY_RESULT", r.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_event_type_refused(self):
        self.start_round()
        e = self.make("pr-round", "pr-round", {"round": 1, "only": [], "escalate": False})
        err = self.refuse_both(e, "type")
        self.assertIn("pr-round", err)
        self.assertEqual([x["type"] for x in self.action_events()], [])

    # AC-14

    def run_round(self, *kinds_and_data):
        """Feed `(type, data)` pairs to the first open action; returns the kinds of the actions opened."""
        opened = []
        for typ, data in kinds_and_data:
            actions = self.step(typ, self.open_actions()[0]["id"], data) or []
            opened += [a["kind"] for a in actions]
        return opened

    def test_round_runs_to_done_without_review(self):
        [fix] = self.start_round()
        kinds = [fix["kind"]]
        events = [("pr-fixed", {"changed": True}), ("generated", {}), ("checks-failed", {"failed": ["lint"]}),
                  ("fixed", {"unresolved": []}), ("checks-passed", {"result": "ok"}),
                  ("checks-passed", GATE_OK), ("committed", {}), ("shipped", {"pr": 7}), ("ci-passed", {}),
                  ("final-checked", {"ok": True})]
        kinds += self.run_round(*events)
        self.assertEqual(kinds, ["pr-fix", "generate", "check", "fix", "check", "gate", "commit", "ship", "ci",
                                 "final"])
        self.assertNotIn("review", kinds)
        flow = self.flow()
        self.assertEqual((flow["step"], flow["open"], flow["pr"]), ("done", [], 7))
        self.assertEqual(flow["pr_round"], {"round": 1, "only": []})

    def test_round_limits(self):
        with self.subTest("checks fail three times"):
            [fix] = self.start_round()
            self.step("pr-fixed", fix["id"], {"changed": True})
            opened = self.run_round(("generated", {}), ("checks-failed", {"failed": ["lint"]}),
                                    ("fixed", {"unresolved": []}), ("checks-passed", {"result": "ok"}),
                                    ("checks-failed", {"failed": ["lint"]}), ("fixed", {"unresolved": []}),
                                    ("checks-passed", {"result": "ok"}), ("checks-failed", {"failed": ["lint"]}))
            self.assertEqual(opened.count("fix"), 3)  # the third failed round still gets its fix
            flow = self.flow()
            self.assertEqual((flow["step"], flow["fixes"]), ("fix", 3))
            self.run_round(("fixed", {"unresolved": []}), ("checks-passed", {"result": "ok"}),
                           ("checks-failed", {"failed": ["lint"]}))
            flow = self.flow()
            self.assertEqual(flow["fixes"], 3)
            self.assertEqual((flow["step"], flow["reason"], flow["open"]), ("failed", "validation limit: lint", []))
        with self.subTest("the agent ends twice without a result"):
            self.fresh()
            self.patch_state(github_repo=REPO_NAME)
            [fix] = self.start_round()
            retry = self.step("agent-exited", fix["id"], {"code": 1})
            self.assertEqual([a["kind"] for a in retry], ["pr-fix"])
            self.assertEqual((retry[0]["round"], retry[0]["only"], retry[0]["escalate"]), (1, [], False))
            self.assertEqual(self.step("agent-exited", retry[0]["id"], {"code": 1}), [])
            flow = self.flow()
            self.assertEqual((flow["step"], flow["reason"], flow["open"]), ("failed", "retry limit", []))


GATE_OK = {"result": "GATE-OK"}


if __name__ == "__main__":
    unittest.main()
