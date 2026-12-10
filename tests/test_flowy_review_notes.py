"""bin/flowy-review-notes: the outcome of a plan review file (run as a subprocess)."""
import json
import pathlib
import subprocess
import tempfile
import unittest

from tests.helpers import BIN

SCRIPT = str(BIN / "flowy-review-notes")


def review(*files):
    """Review file JSON from (file, annotations) pairs."""
    return json.dumps({"files": [{"file": f, "annotations": a} for f, a in files], "submitted": "2026-12-10T10:00:00"})


APPROVED = review(("1_plan.md", ""))


class ReviewNotesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.dir = self.root / "feature"
        (self.dir / "reviews").mkdir(parents=True)

    def put(self, text, path="reviews/plan-1.json"):
        p = self.dir / path  # an absolute path replaces self.dir
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def notes(self, path="reviews/plan-1.json"):
        return subprocess.run([SCRIPT, str(self.dir), str(path)], capture_output=True, text=True, timeout=20)

    def assert_unreadable(self, path="reviews/plan-1.json", label=""):
        r = self.notes(path)
        self.assertEqual(r.returncode, 2, f"{label or path}: {r.stdout}{r.stderr}")
        self.assertRegex(r.stdout.strip(), r"^unreadable: \S", label or str(path))

    def test_review_notes_approved(self):
        self.put(review(("1_plan.md", ""), ("adr/0016-x.md", "  ")))
        r = self.notes()
        self.assertEqual((r.stdout.strip(), r.returncode), ("approved", 0), r.stderr)

    def test_review_notes_with_notes(self):
        note = "## 1_plan.md:3 ( )\nsplit"
        for files in ([("1_plan.md", note)], [("1_plan.md", ""), ("adr/0016-x.md", note)]):
            self.put(review(*files))
            r = self.notes()
            self.assertEqual((r.stdout.strip(), r.returncode), ("notes", 1), f"{files}: {r.stderr}")

    def test_review_notes_unreadable(self):
        self.assert_unreadable("reviews/plan-9.json", "missing file")
        bad = {
            "bad JSON": "{not json",
            "not an object": "[]",
            "no files": "{}",
            "files not a list": json.dumps({"files": {"file": "1_plan.md", "annotations": ""}}),
            "entry not a dict": json.dumps({"files": ["1_plan.md"]}),
            "annotations missing": json.dumps({"files": [{"file": "1_plan.md"}]}),
            "annotations not a string": json.dumps({"files": [{"file": "1_plan.md", "annotations": None}]}),
            "file not a string": json.dumps({"files": [{"file": "1_plan.md", "annotations": ""},
                                                       {"file": 1, "annotations": ""}]}),
            "unexpected file": review(("1_plan.md", ""), ("0_specs.md", "")),
            "adr traversal": review(("1_plan.md", ""), ("adr/../x.md", "")),
        }
        for label, text in bad.items():
            with self.subTest(label):
                self.put(text)
                self.assert_unreadable(label=label)

    def test_review_notes_path_outside(self):
        # every target holds an approvable review, so only the path check can refuse it
        self.put(APPROVED, self.root / "x.json")
        self.put(APPROVED, "x.json")
        absolute = self.put(APPROVED, self.root / "abs" / "plan-1.json")
        self.put(APPROVED, "reviews/other.json")
        self.put(APPROVED, "plan-1.json")
        (self.dir / "reviews" / "plan-3.json").symlink_to(absolute)
        for path in ("../x.json", str(absolute), "reviews/other.json", "plan-1.json", "reviews/plan-3.json"):
            with self.subTest(path):
                self.assert_unreadable(path)

    def test_review_notes_empty_files(self):
        for label, text in (("empty", review()), ("no 1_plan.md", review(("adr/0016-x.md", "")))):
            with self.subTest(label):
                self.put(text)
                self.assert_unreadable(label=label)


if __name__ == "__main__":
    unittest.main()
