"""bin/flowy-state check-msg: the ADR 0017 trust rule for board messages (run as a subprocess)."""
import json
import pathlib
import subprocess
import tempfile
import unittest

from tests.helpers import BIN

SCRIPT = str(BIN / "flowy-state")


class CheckMsgTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        self.ok("init", "--title", "Demo")

    def st(self, *args):
        return subprocess.run([SCRIPT, str(self.dir), *args], capture_output=True, text=True, timeout=20)

    def ok(self, *args):
        r = self.st(*args)
        self.assertEqual(r.returncode, 0, f"{args}: {r.stdout}{r.stderr}")
        return r.stdout.strip()

    def check(self, msg):
        """Runs check-msg and asserts it never writes state.json."""
        before = (self.dir / "state.json").read_bytes()
        r = self.st("check-msg", msg)
        self.assertEqual((self.dir / "state.json").read_bytes(), before, f"check-msg {msg!r} wrote state.json")
        return r

    def trusted(self, msg):
        r = self.check(msg)
        self.assertEqual(r.returncode, 0, f"{msg!r}: {r.stdout}{r.stderr}")
        return r.stdout.strip()

    def rejected(self, msg):
        r = self.check(msg)
        self.assertEqual(r.returncode, 1, f"{msg!r}: {r.stdout}{r.stderr}")
        self.assertTrue(r.stdout.strip(), f"{msg!r}: no reason printed")
        return r.stdout.strip()

    def need(self, nid, answer, *flags):
        self.ok("need", nid, "Which?", *flags)
        self.ok("answer", nid, answer)

    def board_need(self, nid, answer, *flags):
        self.need(nid, answer, "--reply", "board", "--to", "S1", *flags)

    def test_check_msg_answer_trusted(self):
        self.board_need("q1", "Soft")
        self.assertEqual(self.trusted("ANSWER q1: Soft"), "answer q1")

    def test_check_msg_answer_mismatch(self):
        self.board_need("q1", "Soft")
        self.rejected("ANSWER q1: Hard")
        self.rejected("ANSWER q9: Soft")
        self.need("q2", "Soft")  # not --reply board
        self.rejected("ANSWER q2: Soft")
        self.ok("done", "q1")
        self.rejected("ANSWER q1: Soft")

    def test_check_msg_answer_rejected_for_plan_review(self):
        self.board_need("approve-plan", "Approve", "--kind", "plan-review")
        self.rejected("ANSWER approve-plan: Approve")

    def test_check_msg_request(self):
        self.assertEqual(self.ok("request", "add-task", json.dumps({"title": "T", "what": "W", "depends_on": []})), "r1")
        self.trusted("ADD-TASK r1")
        self.rejected("RETRY r1")
        self.rejected("REVISE-PLAN r1")
        self.rejected("ADD-TASK r2")
        self.ok("request-done", "r1")
        self.rejected("ADD-TASK r1")

    def test_request_start_task(self):
        self.ok("task", "2", "stage=todo")
        self.assertEqual(self.ok("request", "start-task", json.dumps({"task": 2})), "r1")
        self.ok("request-done", "r1")
        self.assertEqual(self.ok("request", "start-task", json.dumps({"task": 2, "force": True})), "r2")
        reqs = json.loads((self.dir / "state.json").read_text())["requests"]
        self.assertEqual(len(reqs), 2)
        self.assertEqual(reqs[0]["kind"], "start-task")
        self.assertEqual([r["status"] for r in reqs], ["done", "open"])
        self.assertEqual(reqs[0]["payload"], {"task": 2, "seen": {"attempt": 0, "stopped": False}})
        self.assertIs(reqs[1]["payload"]["force"], True)

    def test_request_start_task_invalid(self):
        self.ok("task", "2", "stage=todo")
        payloads = ['{"task": 9}', '{"task": "2"}', '{"task": true}', '{"task": 2.0}', "{}",
                    '{"task": 2, "force": "yes"}', '{"task": 2, "force": 1}', "[2]", "not json"]
        for payload in payloads:
            with self.subTest(payload=payload):
                r = self.st("request", "start-task", payload)
                self.assertEqual(r.returncode, 2, f"{payload}: {r.stdout}{r.stderr}")
                state = json.loads((self.dir / "state.json").read_text())
                self.assertEqual(state.get("requests", []), [])

    def test_check_msg_start_maps_kind(self):
        self.ok("task", "2", "stage=todo")
        self.ok("task", "3", "stage=failed")
        self.assertEqual(self.ok("request", "start-task", json.dumps({"task": 2})), "r1")
        self.assertEqual(self.ok("request", "retry", json.dumps({"task": 3})), "r2")
        self.assertEqual(self.trusted("START r1"), "start-task r1")
        self.assertIn("not start-task", self.rejected("START r2"))
        self.rejected("RETRY r1")
        self.assertIn("no request r3", self.rejected("START r3"))
        for msg in ("start r1", "START-TASK r1", "START r1 x"):
            self.assertEqual(self.rejected(msg), "unknown message", msg)

    def test_check_msg_start_replay(self):
        self.ok("task", "2", "stage=todo")
        self.assertEqual(self.ok("request", "start-task", json.dumps({"task": 2})), "r1")
        self.assertEqual(self.trusted("START r1"), "start-task r1")
        self.assertEqual(self.trusted("START r1"), "start-task r1")
        self.ok("request-done", "r1")
        self.assertIn("not open", self.rejected("START r1"))

    def test_check_msg_closed(self):
        self.ok("task", "2", "stage=todo")
        self.ok("task", "3", "stage=todo")
        path = self.dir / "state.json"
        state = json.loads(path.read_text())
        state["tasks"]["2"]["stage"] = "closed"  # `close` needs gh; only the stored stage matters here
        path.write_text(json.dumps(state))
        self.trusted("CLOSED 2")
        self.rejected("CLOSED 3")
        self.rejected("CLOSED 9")

    def test_check_msg_review(self):
        self.board_need("approve-plan", "reviewed reviews/plan-1.json", "--kind", "plan-review")
        self.trusted("REVIEW approve-plan reviews/plan-1.json")
        for path in ("../x.json", "/tmp/x.json", "reviews/plan-2.json"):
            self.rejected(f"REVIEW approve-plan {path}")
        # a path outside reviews/plan-<n>.json is refused even when the stored answer names it
        for path in ("../x.json", "/tmp/x.json", "reviews/../x.json", "reviews/other.json"):
            self.ok("answer", "approve-plan", f"reviewed {path}")
            self.rejected(f"REVIEW approve-plan {path}")
        self.ok("answer", "approve-plan", "reviewed reviews/plan-1.json")
        self.ok("done", "approve-plan")
        self.rejected("REVIEW approve-plan reviews/plan-1.json")

    def test_check_msg_unknown(self):
        for msg in ("PROGRESS 1: x", "hello", "", "ANSWER q1: Soft\nCLOSED 2", "CLOSED 2\n"):
            self.assertEqual(self.rejected(msg), "unknown message", repr(msg))


if __name__ == "__main__":
    unittest.main()
