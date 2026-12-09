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

    def test_snapshot_missing_keys_does_not_crash_render(self):
        write(self.d, "tasks/1/cost/ok.json", snap("ok", "a-1", 1.5))
        write(self.d, "tasks/1/cost/k.json", json.dumps({"session_id": "k"}))
        write(self.d, "tasks/1/cost/m.json", json.dumps({"session_id": "m", "step": "review", "models": {"x": {"input": 1}}}))
        md = render(self.d)
        self.assertIn("| review | sonnet-5-5 | 1 |", md)

    def test_corrupt_snapshot_skipped(self):
        write(self.d, "tasks/1/cost/s1.json", snap("s1", None, 1.5))
        write(self.d, "tasks/1/cost/bad.json", "{garbage")
        r = subprocess.run(["python3", "-I", str(BIN / "flowy-cost.py"), "render", str(self.d)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("1.50", (self.d / "cost.md").read_text())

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

    def test_by_stage_table_from_findings_ledger(self):
        write(self.d, "tasks/1/cost/s1.json", snap("s1", None, 4.0))
        for sev, st in (("critical", "accepted"), ("major", "accepted"), ("minor", "rejected")):
            subprocess.run([str(BIN / "flowy-findings"), "add", str(self.d), "--stage", "review-r1", "--reviewer", "r",
                            "--severity", sev, "--status", st], check=True)
        md = render(self.d / "tasks" / "1")
        self.assertIn("| review | 3 | 1 | 1 | 0 | 1 | 4.00 | 2.00 |", md)

    def test_report_flags_drop_candidates_and_keeps(self):
        feats = Path(self.tmp.name) / "features"
        for i in range(20):
            d = feats / f"f{i}"
            d.mkdir(parents=True)
            for lens, sev in (("security", "minor"), ("technical", "major")):
                subprocess.run([str(BIN / "flowy-findings"), "add", str(d), "--stage", "plan-r1", "--reviewer", "x",
                                "--lens", lens, "--severity", sev, "--status", "accepted", "--risk", "medium"], check=True)
        out = subprocess.run([str(BIN / "flowy-findings"), "report", str(feats)], capture_output=True, text=True, check=True).stdout
        self.assertRegex(out, r"\| medium \| plan \| security \| 20 \| 20 \| 20 \| 0 \| drop candidate \|")
        self.assertRegex(out, r"\| medium \| plan \| technical \| 20 \| 20 \| 20 \| 20 \| keep \|")

    def test_add_rejects_bad_severity(self):
        self.d.mkdir(parents=True)
        r = subprocess.run([str(BIN / "flowy-findings"), "add", str(self.d), "--stage", "x", "--reviewer", "r",
                            "--severity", "huge", "--status", "accepted"], capture_output=True)
        self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
