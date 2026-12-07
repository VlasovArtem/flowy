import importlib.util
import unittest
from importlib.machinery import SourceFileLoader

from tests.helpers import BIN


class FlowySetupTest(unittest.TestCase):
    def test_spec_lint_role_rendered(self):
        loader = SourceFileLoader("flowy_setup", str(BIN / "flowy-setup.py"))
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader("flowy_setup", loader))
        loader.exec_module(m)
        self.assertIn("spec_lint", m.DEFAULT_AGENTS)
        self.assertEqual(m.DEFAULT_AGENTS["spec_lint"], ("claude", "claude-haiku-5-5"))
        self.assertIn("spec_lint", m.ROLE_NOTES)
        a = {"name": "t", "repo": "~/r", "trackers": [], "base": "main", "branch": "feature/{slug}",
             "budget": "15", "commands": {}, "agents": dict(m.DEFAULT_AGENTS)}
        lines = m.render_yaml(a).splitlines()
        judge = next(i for i, l in enumerate(lines) if l.startswith("  judge:"))
        sl = next(i for i, l in enumerate(lines) if l.startswith("  spec_lint: {provider: claude, model: "))
        self.assertIn("claude-haiku-5-5", lines[sl])
        self.assertGreater(sl, judge)


if __name__ == "__main__":
    unittest.main()
