"""Pure request payload decisions used by the board's change-plan dialog."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tui" / "screens"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tui"))
import plan_actions
import plan_requests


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
    def test_open_add_requests(self):
        def req(rid, kind="add-task", status="open", payload=None):
            return {"id": rid, "kind": kind, "status": status, "payload": {"title": rid} if payload is None else payload}

        st = {"requests": [req("r1"), req("r2", status="done"), req("r3", kind="retry"), "junk", None, 5,
                           {"id": "r4", "kind": "add-task", "status": "open", "payload": "x"},
                           {"id": "r5", "kind": "add-task", "status": "open"}, req("r10")]}
        self.assertEqual([r["id"] for r in plan_requests.open_add_requests(st)], ["r1", "r10"])
        self.assertEqual(plan_requests.open_add_requests({}), [])
        self.assertEqual(plan_requests.open_add_requests({"requests": None}), [])


if __name__ == "__main__":
    unittest.main()
