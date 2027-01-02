"""Pure request payload decisions used by the board's change-plan dialog."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tui" / "screens"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tui"))
import agterm
import plan_actions
import plan_requests
from screens import change_plan, request
from tests.test_board_deliver import snapshot
from tests.state_helper import write_state


class RequestPayloadTest(unittest.TestCase):
    def test_add_payload_strips_fields_and_sorts_dependencies(self):
        self.assertEqual(plan_actions.request_payload("add", title=" Show linked ", what=" … ", depends=[4, 2]),
                         ({"title": "Show linked", "what": "…", "depends_on": [2, 4]}, ""))

    def test_add_requires_title_and_description(self):
        for title, what, message in (("", "…", "title is required"), ("  ", "…", "title is required"),
                                     ("Show linked", "", "what is required"),
                                     ("Show linked", " \n ", "what is required")):
            with self.subTest(title=title, what=what):
                self.assertEqual(plan_actions.request_payload("add", title=title, what=what), ({}, message))

    def test_revise_requires_and_strips_text(self):
        self.assertEqual(plan_actions.request_payload("revise", text=" \n "), ({}, "text is required"))
        self.assertEqual(plan_actions.request_payload("revise", text=" split task 3 "),
                         ({"text": "split task 3"}, ""))

    def test_unknown_mode_is_rejected(self):
        with self.assertRaisesRegex(ValueError, "unknown change-plan mode"):
            plan_actions.request_payload("close")


class OpenAddRequestsTest(unittest.TestCase):
    def test_open_plan_requests(self):
        def req(rid, kind="add-task", status="open", payload=None):
            return {"id": rid, "kind": kind, "status": status, "payload": {"title": rid} if payload is None else payload}

        st = {"requests": [req("r1"), req("r2", kind="revise-plan", payload={"text": "x"}), req("r3", status="done"),
                           req("r4", kind="retry"), "junk", None, 5,
                           {"id": "r5", "kind": "revise-plan", "status": "open"},
                           {"id": "r6", "kind": "add-task", "status": "open", "payload": "x"}]}
        self.assertEqual([r["id"] for r in plan_requests.open_plan_requests(st)], ["r1", "r2"])
        self.assertEqual(plan_requests.open_plan_requests({}), [])
        self.assertEqual(plan_requests.open_plan_requests({"requests": None}), [])

    def test_request_summary(self):
        add = {"id": "r1", "kind": "add-task", "payload": {"title": " Show   linked ", "what": "…"}}
        revise = {"id": "r2", "kind": "revise-plan", "payload": {"text": "split task 3"}}
        blank = {"id": "r3", "kind": "revise-plan", "payload": {"text": ""}}
        self.assertEqual(plan_requests.request_summary(add), ("Show linked", "…"))
        self.assertEqual(plan_requests.request_summary(revise), ("revise plan", "split task 3"))
        self.assertEqual(plan_requests.request_summary(blank), ("revise plan", ""))


class RequestActionsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fdir = Path(tmp.name) / "feat"
        (self.fdir / ".run").mkdir(parents=True)

    def state(self, stage="in-progress", status="open", disk_status=None, kind="add-task"):
        """Write state.json (request r1 with disk_status or status) and return the board's st (status)."""
        def build(state):
            return {"feature": "feat", "stage": stage,
                    "requests": [{"id": "r1", "kind": kind, "status": state,
                                  "payload": {"text": "split task 3"} if kind == "revise-plan"
                                  else {"title": "Show linked", "what": "…"}}]}
        write_state(self.fdir, build(disk_status or status))
        return {**build(status), "_dir": self.fdir, "_ws": "wsx", "repo": "/r"}

    def marker(self, text, age=0):
        path = self.fdir / ".run" / "plan-r1.session"
        path.write_text(f"{text}\n")
        then = time.time() - age
        os.utime(path, (then, then))

    def test_start_planning(self):
        cases = (("open", {}, True, (True, "r1: planning started"), True),
                 ("planner fails", {"plan": (None, "spawn boom")}, True,
                  (False, "r1: planner not started: spawn boom"), True),
                 ("done on disk", {"disk_status": "done"}, True, (False, "r1 is no longer open"), False),
                 ("released", {"stage": "released"}, True,
                  (False, "feature is released: its plan cannot change"), False),
                 ("pending marker", {"marker": "pending"}, True, (False, "r1: a session plans it"), False),
                 ("no agterm", {}, False, (False, "needs agterm"), False),
                 ("revise-plan", {"kind": "revise-plan"}, True, (True, "r1: planning started"), True),
                 ("revise-plan, live marker", {"kind": "revise-plan", "marker": "pending"}, True,
                  (False, "r1: a session plans it"), False))
        for name, extra, has, want, called in cases:
            with self.subTest(name):
                (self.fdir / ".run" / "plan-r1.session").unlink(missing_ok=True)
                kind = extra.get("kind", "add-task")
                st = self.state(stage=extra.get("stage", "in-progress"), disk_status=extra.get("disk_status"),
                                kind=kind)
                if "marker" in extra:
                    self.marker(extra["marker"])
                with mock.patch.object(agterm, "plan_request", return_value=extra.get("plan", ("S9", ""))) as plan, \
                        mock.patch.object(agterm, "live_snapshot", return_value=({}, True)), \
                        mock.patch.object(agterm, "has_agterm", return_value=has):
                    self.assertEqual(request.start_planning(st, "r1"), want)
                if called:
                    plan.assert_called_once()
                    self.assertEqual(plan.call_args.args[1], "r1")
                    self.assertEqual(plan.call_args.kwargs.get("kind"), kind)
                else:
                    plan.assert_not_called()

    def test_withdraw(self):
        done = subprocess.CompletedProcess([], 0, "", "")
        failed = subprocess.CompletedProcess([], 1, "", "boom\n")
        timeout = subprocess.TimeoutExpired("flowy-state", 60)
        cases = (("open", {}, done, (True, "r1 withdrawn"), True),
                 ("released", {"stage": "released"}, done, (True, "r1 withdrawn"), True),
                 ("exit 1", {}, failed, (False, "r1 not withdrawn: boom"), True),
                 ("timeout", {}, timeout, (False, "r1 not withdrawn: timeout"), True),
                 ("already done", {"disk_status": "done"}, done, (False, "r1 is no longer open"), False),
                 ("live planner", {"marker": "S2"}, done, (False, "r1: a session plans it"), False))
        for name, extra, result, want, called in cases:
            with self.subTest(name):
                (self.fdir / ".run" / "plan-r1.session").unlink(missing_ok=True)
                st = self.state(stage=extra.get("stage", "in-progress"), disk_status=extra.get("disk_status"))
                if "marker" in extra:
                    self.marker(extra["marker"], age=600)
                kwargs = {"side_effect": result} if isinstance(result, BaseException) else {"return_value": result}
                with mock.patch.object(agterm, "run_flowy_state", **kwargs) as state, \
                        mock.patch.object(agterm, "live_snapshot", return_value=(snapshot("S2"), True)):
                    self.assertEqual(request.withdraw(st, "r1"), want)
                if called:
                    state.assert_called_once()
                    self.assertEqual(state.call_args.args[1:], ("request-done", "r1"))
                else:
                    state.assert_not_called()

    def test_send_request_coordinator_planner(self):
        st = {"feature": "feat", "engine": "coordinator", "_ws": "wsx", "_dir": self.fdir}
        payload = {"title": "Show linked", "what": "…"}
        ok, boom = ("S9", ""), (None, "spawn boom")
        cases = (("add-task", "add-task", False, True, "", ok, ("r1", "", True), True),
                 ("add-task, new session", "add-task", True, True, "", ok, ("r1", "", True), True),
                 ("planner fails", "add-task", False, True, "", boom, ("r1", "spawn boom", False), True),
                 ("no agterm", "add-task", False, False, "", ok, ("r1", "", True), False),
                 ("revise-plan", "revise-plan", False, True, "", ok, ("r1", "", True), True),
                 ("revise-plan, planner fails", "revise-plan", False, True, "", boom, ("r1", "spawn boom", False),
                  True),
                 ("revise-plan, no agterm", "revise-plan", False, False, "", ok, ("r1", "", True), False),
                 ("coordinator fails, planner starts", "add-task", False, True, "coord boom", ok,
                  ("r1", "", True), True))
        for name, kind, new, has, coordinator, plan_result, want, planned in cases:
            with self.subTest(name), \
                    mock.patch.object(change_plan, "record_request", return_value=("r1", "")), \
                    mock.patch.object(agterm, "start_coordinator", return_value=coordinator) as start, \
                    mock.patch.object(agterm, "plan_request", return_value=plan_result) as plan, \
                    mock.patch.object(agterm, "has_agterm", return_value=has):
                self.assertEqual(change_plan.send_request(st, kind, payload, new), want)
                start.assert_called_once()
                if planned:
                    plan.assert_called_once()
                    self.assertEqual(plan.call_args.args[1], "r1")
                    self.assertEqual(plan.call_args.kwargs.get("kind"), kind)
                else:
                    plan.assert_not_called()


if __name__ == "__main__":
    unittest.main()
