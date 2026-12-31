"""Doc checks for cost tracking of Codex and agy sessions (feature 73, AC-14)."""
import subprocess
import sys
import unittest

from tests.helpers import BIN, ROOT

README = ROOT / "README.md"
DOCS = ROOT / "docs"
ADR7 = DOCS / "adr" / "0007-measure-cost-and-finding-yield.md"


def section(text, heading):
    """Body of one `## heading` section; fails the test if the heading is gone."""
    lines = text.splitlines()
    start = lines.index(f"## {heading}") + 1
    end = next((i for i in range(start, len(lines)) if lines[i].startswith("## ")), len(lines))
    return "\n".join(lines[start:end])


class CostDocsTest(unittest.TestCase):
    def test_docs_mention_cost_flags(self):
        corpus = "\n".join(p.read_text() for p in [README, *sorted(DOCS.glob("*.md"))])
        for needle in ("--sessions", "--json", "partial", "API-equivalent"):
            with self.subTest(needle=needle):
                self.assertIn(needle, corpus)

        status = section(README.read_text(), "Status")
        for needle in ("render --sessions", "render --json"):
            with self.subTest(readme_status=needle):
                self.assertIn(needle, status)
        self.assertNotIn("Codex cost is not yet parsed", status)

        adr = ADR7.read_text()
        impl = section(adr, "Implementation status").splitlines()
        done = " ".join(l for l in impl if l.startswith("- Done:"))
        still_open = " ".join(l for l in impl if l.startswith("- Open:"))
        for reader in ("Codex", "agy"):
            with self.subTest(reader=reader):
                self.assertIn(reader, done)
                self.assertNotIn(f"{reader} session", still_open)
        self.assertIn("120 s", section(adr, "Decision"))

    def test_docs_mention_explain(self):
        readme = [l for l in README.read_text().splitlines() if "flowy-cost.py" in l and "explain" in l]
        self.assertTrue(readme, "README: no flowy-cost.py line names explain")
        config = section((DOCS / "config.md").read_text(), "Cost (`cost.md`)")
        self.assertRegex(config, r"flowy-cost\.py explain")
        usage = subprocess.run([sys.executable, str(BIN / "flowy-cost.py")], capture_output=True, text=True).stderr
        self.assertRegex(usage, r"flowy-cost\.py.*explain <")

    def test_docs_mention_explain_wakeups(self):
        config = section((DOCS / "config.md").read_text(), "Cost (`cost.md`)")
        for needle in ("wake-up", "task-notification", "peer", "50,000", "text-only"):
            with self.subTest(needle=needle):
                self.assertIn(needle, config)

    def test_skill_prints_phase_binds(self):
        skill = (ROOT / "skills" / "flowy-feature" / "SKILL.md").read_text()
        for step in ("specs", "plan", "decompose", "orchestrator"):
            with self.subTest(step=step):
                self.assertRegex(skill, rf'echo "FLOWY-BIND=<features>/<feature> step={step}"')
        self.assertTrue(any("flowy-spawn" in line and "--step decompose" in line for line in skill.splitlines()))

    def test_docs_state_bind_rule(self):
        config = section((DOCS / "config.md").read_text(), "Cost (`cost.md`)")
        for needle in ("**What a session is charged for.**", "first request", "FLOWY-BIND", "Left out", "before_bind"):
            with self.subTest(config=needle):
                self.assertIn(needle, config)
        hook = next(line for line in README.read_text().splitlines() if "FLOWY-BIND=" in line)
        self.assertIn("first request", hook)
        skill = (ROOT / "skills" / "flowy-feature" / "SKILL.md").read_text()
        self.assertIn("from its first request", skill)
        self.assertNotIn("counting only usage after that line", skill)


if __name__ == "__main__":
    unittest.main()
