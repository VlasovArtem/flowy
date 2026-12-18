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

    def test_headless_snippets_record_coordinator_pid(self):
        text = FEATURE_SKILL.read_text(encoding="utf-8")
        spawns = [b for b in re.findall(r"```sh\n(.*?)```", text, re.DOTALL) if "flowy-spawn --headless" in b]
        self.assertEqual(len(spawns), 2)  # launch and resume
        for block in spawns:
            self.assertRegex(block, re.compile(
                r"flowy-spawn --headless [^\n]* &\necho \$! > \$T/\.run/coordinator\.pid\nwait \$!\n"))

    def test_checkout_resume_waits_for_other_coordinators(self):
        text = FEATURE_SKILL.read_text(encoding="utf-8")
        adopt = next(line for line in text.splitlines() if line.startswith("Adopt board-started"))
        start = text.index("then resume in a background Bash call")
        for part in (adopt, text[start:text.index("```sh", start)]):
            self.assertIn("waits while any other coordinator runs", part)

    def test_verify_done_resume_names_the_repo_for_checkout(self):
        text = FEATURE_SKILL.read_text(encoding="utf-8")
        verify = next(line for line in text.splitlines() if line.startswith("Verify a DONE"))
        self.assertIn("in its worktree (the repo when `tasks.<n>.run_in` is `checkout`)", verify)

    def test_adr_0028_header_and_index(self):
        adr = ROOT / "docs" / "adr"
        head = (adr / "0028-optional-worktree-and-start-options.md").read_text(encoding="utf-8").split("## Context")[0]
        for needle in ("Date: 2026-12-18", "Feature: 243_improve-task-page", "Supersedes: 0023 (in part",
                       "0018 (in part", "| Superseded by: -"):
            self.assertIn(needle, head)
        row = next(line for line in (adr / "README.md").read_text(encoding="utf-8").splitlines()
                   if line.startswith("| [0023]"))
        self.assertIn("0028", row)

    def test_coordinator_brief_ends_with_dev_note(self):
        brief = ROOT / "skills" / "flowy-task" / "coordinator.md"
        self.assertTrue(brief.read_text(encoding="utf-8").rstrip().endswith("{{DEV_NOTE}}"))


if __name__ == "__main__":
    unittest.main()
