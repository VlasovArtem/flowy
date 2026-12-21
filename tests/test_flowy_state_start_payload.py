"""bin/flowy-state request start-task: the optional text and worktree fields (run as a subprocess)."""
import json
import pathlib
import subprocess
import tempfile
import unittest

from tests.helpers import BIN

SCRIPT = str(BIN / "flowy-state")


class StartPayloadTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        self.st("init", "--title", "Demo")
        self.st("task", "1", "stage=todo")

    def st(self, *args):
        return subprocess.run([SCRIPT, str(self.dir), *args], capture_output=True, text=True, timeout=20)

    def request(self, payload):
        return self.st("request", "start-task", json.dumps(payload) if not isinstance(payload, str) else payload)

    def stored(self):
        return json.loads((self.dir / "state.json").read_text()).get("requests", [])

    def test_valid_text_and_worktree(self):
        payload = {"task": 1, "force": False, "text": "hi", "worktree": False}
        r = self.request(payload)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.stored()[0]["payload"], {**payload, "seen": {"attempt": 0, "stopped": False}})

    def test_text_limits(self):
        r = self.request({"task": 1, "text": "x" * 2000})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.st("request-done", "r1").returncode, 0)
        r = self.request({"task": 1, "text": " " * 5000 + "x" * 2000})  # the limit is on the trimmed text
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_request_refuses_second_open_start(self):
        for n in ("2", "3"):
            self.assertEqual(self.st("task", n, "stage=todo").returncode, 0)
        r = self.request({"task": 2})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        before = self.stored()
        r = self.request({"task": 2, "force": True})
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("start already requested (r1)", r.stderr)
        self.assertEqual(self.stored(), before)
        r = self.request({"task": 3})  # another task
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.st("request-done", "r1").returncode, 0)
        r = self.request({"task": 2})  # the first one is done
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([(q["payload"]["task"], q["status"]) for q in self.stored()],
                         [(2, "done"), (3, "open"), (2, "open")])

    def test_text_over_2000_refused(self):
        r = self.request({"task": 1, "text": "x" * 2001})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("text", r.stderr)
        self.assertEqual(self.stored(), [])

    def test_non_string_text_and_non_bool_worktree_refused(self):
        for payload, word in (({"task": 1, "text": 5}, "text"), ({"task": 1, "text": None}, "text"),
                              ({"task": 1, "worktree": "no"}, "worktree"), ({"task": 1, "worktree": 0}, "worktree")):
            with self.subTest(payload=payload):
                r = self.request(payload)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(word, r.stderr)
        self.assertEqual(self.stored(), [])

    def test_old_payload_still_valid(self):
        r = self.request({"task": 1, "force": True})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.stored()[0]["payload"], {"task": 1, "force": True, "seen": {"attempt": 0, "stopped": False}})

    def test_run_in_field(self):
        for value in ("worktree", "checkout"):
            r = self.st("task", "1", f"run_in={value}")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(json.loads((self.dir / "state.json").read_text())["tasks"]["1"]["run_in"], value)
        r = self.st("task", "1", "run_in=elsewhere")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("run_in", r.stderr)
        self.assertEqual(json.loads((self.dir / "state.json").read_text())["tasks"]["1"]["run_in"], "checkout")


if __name__ == "__main__":
    unittest.main()
