"""`add_scope_row` and `approves` of flowy_scope: an approved scope answer extends the Files table."""
import sys
import unittest

from tests.helpers import BIN

sys.path.insert(0, str(BIN))
import flowy_scope  # noqa: E402

PLAN = """---
task: 3
---

# Task 3

## Files
| File | New / changed | What |
|---|---|---|
| `bin/a.py` | changed | the code |

## Steps
1. do it
"""


class AddScopeRowTest(unittest.TestCase):
    def test_adds_row_once(self):
        new = flowy_scope.add_scope_row(PLAN, "docs/x.md", "approved")
        self.assertIsNotNone(new)
        want = PLAN.replace("| the code |\n", "| the code |\n| docs/x.md | changed | approved |\n")
        self.assertEqual(new, want)
        rows, errors = flowy_scope.parse_scope(new)
        self.assertEqual((rows, errors), ({"bin/a.py": "changed", "docs/x.md": "changed"}, []))
        self.assertEqual(flowy_scope.add_scope_row(new, "docs/x.md", "approved"), new)
        crlf = PLAN.replace("\n", "\r\n")
        self.assertIn("| docs/x.md | changed | approved |\r\n", flowy_scope.add_scope_row(crlf, "docs/x.md", "approved"))

    def test_refuses_bad_paths_and_answers(self):
        for path in ("a/*.py", "../x", "/abs", "dir/", "", "a|b.md", "a b.md", 5, ["x.md"], None):
            with self.subTest(path=path):
                self.assertIsNone(flowy_scope.add_scope_row(PLAN, path, "approved"))
        for answer in ("Ok.", "yes", "Allow!", "approve", "yes!"):
            with self.subTest(answer=answer):
                self.assertIs(flowy_scope.approves(answer), True)
        for answer in ("Yes please", "yes but no", "maybe yes", "no", "", "okay"):
            with self.subTest(answer=answer):
                self.assertIs(flowy_scope.approves(answer), False)


if __name__ == "__main__":
    unittest.main()
