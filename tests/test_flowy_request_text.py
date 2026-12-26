"""Request-note formatting shared by flowy-tick and the board."""
import importlib.machinery
import importlib.util
import sys
import unittest

from tests.helpers import BIN, ROOT

sys.path.insert(0, str(BIN))
sys.path.insert(0, str(ROOT / "tui"))
import headless  # noqa: E402


def load_tick():
    loader = importlib.machinery.SourceFileLoader("flowy_request_text_tick", str(BIN / "flowy-tick"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class RequestTextTest(unittest.TestCase):
    def test_note_equals_board_note(self):
        tick = load_tick()
        for text in ("do X", "use ```` here\nand {{KEY}}", "```\nOUTPUT: x\n```", "# H\n\n  indented  ", "", "   "):
            with self.subTest(text=text):
                self.assertEqual(tick.dev_note(text.strip()), headless._dev_note(text.strip()))


if __name__ == "__main__":
    unittest.main()
