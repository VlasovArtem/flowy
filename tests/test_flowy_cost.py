import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.helpers import BIN, write


def snap(sid, spawn, usd, model="claude-sonnet-5-5"):
    t = {"input": 10, "output": 5, "cache_read": 0, "cache_write_5m": 0, "cache_write_1h": 0, "usd": usd}
    return json.dumps({"session_id": sid, "spawn": spawn, "step": "review", "models": {model: t}, "usd": usd or 0})


def render(d):
    subprocess.run([str(BIN / "flowy-cost.py"), "render", str(d)], check=True, capture_output=True)
    return (Path(d) / "cost.md").read_text()


class FlowyCostTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name) / "feat"

    def tearDown(self):
        self.tmp.cleanup()

    def ledger(self, *entries):
        write(self.d, "tasks/1/.run/sessions.jsonl", "".join(json.dumps(e) + "\n" for e in entries))

    def test_spawned_session_without_snapshot_is_untracked(self):
        self.ledger({"spawn": "a-1", "name": "rev-a", "step": "review", "provider": "claude", "model": "m"},
                    {"spawn": "b-1", "name": "rev-b", "step": "review", "provider": "codex", "model": "gpt"})
        write(self.d, "tasks/1/cost/s1.json", snap("s1", "a-1", 1.5))
        md = render(self.d)
        self.assertIn("untracked (codex)", md)
        self.assertNotIn("untracked (claude)", md)
        self.assertIn("1 session(s) not counted", md)

    def test_unpriced_model_is_not_zero(self):
        write(self.d, "tasks/1/cost/s1.json", snap("s1", None, None, model="gpt-9"))
        md = render(self.d)
        self.assertIn("unpriced", md)
        self.assertIn("1 session(s) not counted", md)

    def test_complete_run_has_no_warning(self):
        self.ledger({"spawn": "a-1", "name": "rev-a", "step": "review", "provider": "claude", "model": "m"},
                    {"spawn": "x-1", "name": "tests", "step": "validate", "provider": "exec", "model": ""})
        write(self.d, "tasks/1/cost/s1.json", snap("s1", "a-1", 1.5))
        md = render(self.d)
        self.assertNotIn("not counted", md)
        self.assertIn("API-equivalent total", md)


if __name__ == "__main__":
    unittest.main()
