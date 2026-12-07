import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.helpers import BIN

SCRIPT = BIN / "flowy-fresh-guard.py"


def run(prompt, transcript, cwd=None, raw=None):
    stdin = raw if raw is not None else json.dumps({"prompt": prompt, "transcript_path": str(transcript)})
    return subprocess.run(["python3", "-I", str(SCRIPT)], input=stdin, capture_output=True, text=True, cwd=cwd, timeout=10)


class FreshGuardTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def transcript(self, *lines):
        p = self.dir / "t.jsonl"
        p.write_text("\n".join(l if isinstance(l, str) else json.dumps(l) for l in lines) + "\n")
        return p

    def assertBlocked(self, r):
        self.assertEqual(r.returncode, 0)
        out = json.loads(r.stdout)
        self.assertEqual(out["decision"], "block")
        self.assertIn("/clear", out["reason"])

    def assertAllowed(self, r):
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")

    def test_clean_transcript_allowed(self):
        t = self.transcript({"type": "user"}, {"type": "attachment"})
        self.assertAllowed(run("/flowy-feature x", t))

    def test_dirty_transcript_blocked(self):
        t = self.transcript({"type": "user"}, {"type": "assistant"})
        self.assertBlocked(run("/flowy-feature x", t))
        self.assertBlocked(run("/flowy-feature", t))

    def test_compact_summary_blocked(self):
        t = self.transcript({"type": "user", "isCompactSummary": True})
        self.assertBlocked(run("/flowy-feature x", t))

    def test_other_prompt_allowed(self):
        t = self.transcript({"type": "user"}, {"type": "assistant"})
        for p in ("hello", "/flowy-task 1", "/flowy-featurex", "/flowy-feature-x"):
            with self.subTest(prompt=p):
                self.assertAllowed(run(p, t))

    def test_errors_fail_open(self):
        for r in (run("", "", raw="not json"),
                  run("/flowy-feature x", self.dir / "missing.jsonl"),
                  run("/flowy-feature x", self.dir)):  # a directory: unreadable as a file
            self.assertAllowed(r)
            self.assertNotEqual(r.stderr.strip(), "")
            self.assertEqual(len(r.stderr.strip().splitlines()), 1)
            self.assertTrue(r.stderr.startswith("flowy-fresh-guard:"))

    def test_missing_transcript_path_key_allowed(self):
        r = run(None, None, raw=json.dumps({"prompt": "/flowy-feature x"}))
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout, "")

    def test_non_dict_json_lines_skipped(self):
        t = self.transcript("[1]", '"x"', "null", {"type": "assistant"})
        self.assertBlocked(run("/flowy-feature x", t))

    def test_marker_line_2_blocked(self):
        t = self.transcript("garbage {", {"type": "assistant"})
        self.assertBlocked(run("/flowy-feature x", t))

    def test_runs_isolated_from_other_cwd(self):
        other = self.dir / "elsewhere"
        other.mkdir()
        dirty = self.transcript({"type": "assistant"})
        self.assertBlocked(run("/flowy-feature x", dirty, cwd=other))
        clean = self.dir / "c.jsonl"
        clean.write_text(json.dumps({"type": "user"}) + "\n")
        self.assertAllowed(run("/flowy-feature x", clean, cwd=other))


if __name__ == "__main__":
    unittest.main()
