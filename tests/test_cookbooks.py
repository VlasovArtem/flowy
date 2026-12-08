"""Cookbook README structure checks."""
import re
import unittest

from tests.helpers import ROOT

COOKBOOKS = ("agterm", "revmux", "webrev")
HEADINGS = ("What it adds", "Requirements", "Setup", "How it works", "Limits")


def sections(text):
    out, cur = {}, None
    for line in text.splitlines():
        m = re.match(r"^##\s+(.*?)\s*$", line)
        if m:
            cur = m.group(1)
            out[cur] = []
        elif cur is not None:
            out[cur].append(line)
    return out


class CookbookTest(unittest.TestCase):
    def test_readme_sections(self):
        for name in COOKBOOKS:
            path = ROOT / "cookbook" / name / "README.md"
            self.assertTrue(path.is_file(), f"{path} missing")
            secs = sections(path.read_text())
            for h in HEADINGS:
                self.assertIn(h, secs, f"{name}: heading '{h}' missing")
                self.assertTrue(any(l.strip() for l in secs[h]), f"{name}: section '{h}' is empty")


if __name__ == "__main__":
    unittest.main()
