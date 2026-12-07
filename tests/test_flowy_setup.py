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

    def _load(self):
        loader = SourceFileLoader("flowy_setup2", str(BIN / "flowy-setup.py"))
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader("flowy_setup2", loader))
        loader.exec_module(m)
        return m

    def test_zsh_completion_block_and_idempotence(self):
        import tempfile, pathlib, os
        m = self._load()
        with tempfile.TemporaryDirectory() as d:
            os.environ["ZDOTDIR"] = d
            try:
                rc = pathlib.Path(d) / ".zshrc"
                rc.write_text("export A=1")
                if m.shutil.which("zsh"):
                    self.assertEqual(m.completion_pending(), rc)
                m.install_completion(rc)
                text = rc.read_text()
                self.assertTrue(text.startswith("export A=1\n"))
                self.assertIn("fpath=(", text)
                self.assertIn("compdef _flowy flowy", text)
                self.assertEqual(text.count(m.COMPLETION_MARK), 1)
                self.assertIsNone(m.completion_pending())
                self.assertTrue(list(pathlib.Path(d).glob(".zshrc.bak-flowy-*")))
            finally:
                del os.environ["ZDOTDIR"]

    def test_fresh_guard_hook_registered(self):
        src = (BIN / "flowy-setup.py").read_text()
        self.assertEqual(src.count('add_hook("UserPromptSubmit", None, f"python3 -I {fl}/bin/flowy-fresh-guard.py"'), 1)
        self.assertIn('check("fresh-guard hook", "flowy-fresh-guard.py" in cmds', src)


if __name__ == "__main__":
    unittest.main()
