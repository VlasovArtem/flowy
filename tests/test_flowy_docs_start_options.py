"""Docs wiring for ADR 0028: the orchestrator honours a start request's `text` and `worktree`."""
import re
import unittest

from tests.helpers import ROOT

FEATURE_SKILL = ROOT / "skills" / "flowy-feature" / "SKILL.md"


class DocsTest(unittest.TestCase):
    def test_skill_resume_honours_run_in(self):
        text = FEATURE_SKILL.read_text(encoding="utf-8")
        start = text.index("then resume in a background Bash call")
        resume = text[start:text.index("Extension point", start)]
        self.assertIn("run_in", resume)
        self.assertIn("checkout", resume)
        self.assertRegex(resume, re.compile(r"(no|not call|don't call|never call|skip)\s+`?flowy-task-step worktree",
                                            re.IGNORECASE))

    def test_start_row_mentions_worktree_and_text(self):
        text = FEATURE_SKILL.read_text(encoding="utf-8")
        rows = [line for line in text.splitlines() if line.startswith("| `START <rid>`")]
        self.assertEqual(len(rows), 1)
        for phrase in ("payload.text", "payload.worktree", "DEV_NOTE"):
            self.assertIn(phrase, rows[0])


if __name__ == "__main__":
    unittest.main()
