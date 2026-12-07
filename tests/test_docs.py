"""Doc/skill wiring checks for ADR 0009 (spec lint step)."""
import unittest

from tests.helpers import ROOT, run

SKILL = ROOT / "skills" / "flowy-feature" / "SKILL.md"
FORM = ROOT / "skills" / "flowy-feature" / "forms" / "0_specs.md"
ADR = ROOT / "docs" / "adr" / "0009-spec-lint-before-planning.md"
ADR_README = ROOT / "docs" / "adr" / "README.md"


class DocsTest(unittest.TestCase):
    def test_skill_runs_spec_lint_before_template(self):
        text = SKILL.read_text()
        start = text.index("## 1. Folder and specs")
        end = text.index("## 2. Template or plan")
        self.assertLess(start, end)
        section = text[start:end]
        for needle in ("flowy-spec-lint", "need spec-lint", "done spec-lint", "## Spec lint", "every risk level"):
            self.assertIn(needle, section)
        self.assertLess(text.index("flowy-spec-lint"), end)

    def test_specs_form_has_spec_lint_section(self):
        lines = FORM.read_text().splitlines()
        self.assertIn("## Spec lint", lines)
        i = lines.index("## Spec lint")
        self.assertLess(lines.index("## Code context (from locators)"), i)
        self.assertLess(i, lines.index("## Open questions"))

    def test_adr_0009_accepted(self):
        code, out = run("flowy-adr", "list", cwd=ROOT)
        self.assertEqual(code, 0)
        self.assertTrue(any(l.startswith("0009 | accepted") for l in out), out)
        adr = ADR.read_text()
        self.assertIn("Status: Accepted", adr)
        self.assertIn("flowy-spec-lint", adr)
        rows = [l for l in ADR_README.read_text().splitlines() if "[0009]" in l]
        self.assertTrue(rows)
        self.assertIn("| Accepted |", rows[0])


if __name__ == "__main__":
    unittest.main()
