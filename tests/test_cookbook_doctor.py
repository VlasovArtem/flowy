import re
import unittest

from tests.helpers import BIN

ROOT = BIN.parent
TOKENS = {
    "agterm": ["agtermctl", "AGTERM_ENABLED=1"],
    "revmux": ["revmux", "FLOWY_REVMUX_BIN"],
    "webrev": ["scripts/webrev.py", "FLOWY_ANNOTATE", "annotate-document"],
}


def requirements(name):
    text = (ROOT / "cookbook" / name / "README.md").read_text()
    m = re.search(r"^## Requirements\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    return m.group(1) if m else None


class CookbookDoctorTest(unittest.TestCase):
    def test_readme_requirements_match_doctor(self):
        for name, tokens in TOKENS.items():
            with self.subTest(cookbook=name):
                section = requirements(name)
                self.assertIsNotNone(section, f"{name} README has no Requirements section")
                for token in tokens:
                    self.assertIn(token, section)


if __name__ == "__main__":
    unittest.main()
