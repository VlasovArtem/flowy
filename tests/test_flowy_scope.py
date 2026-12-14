import sys
import unittest

from tests.helpers import BIN

sys.path.insert(0, str(BIN))
import flowy_scope  # noqa: E402

HEAD = "# Task\n\n## Files\n| File | New / changed | What |\n|---|---|---|\n"


def plan(*cells, kind="new"):
    return HEAD + "".join(f"| {cell} | {kind} | x |\n" for cell in cells)


class ParseScopeTest(unittest.TestCase):
    def assert_refused(self, cell, quoted):
        rows, errors = flowy_scope.parse_scope(plan(cell, "ok.py"))
        self.assertEqual(rows, {"ok.py": "new"}, errors)
        self.assertEqual(len(errors), 1, errors)
        self.assertIn(quoted, errors[0])

    def test_refused_rows(self):
        bad = ["src/*.py", "a?.txt", "src/", "a.py, b.py", "the config files", "/etc/x", "../x",
               "a b.txt", "a/../b.py", "./x.py", "a//b.py", "src/./new.py", "."]
        for cell in bad:
            with self.subTest(cell=cell):
                self.assert_refused(cell, cell)
        # backticks do not make a path literal
        for path in ("src/*.py", "a?.txt", "src/", "/etc/x", "../x", "./x.py", "a//b.py", "src/./new.py"):
            with self.subTest(backticked=path):
                self.assert_refused(f"`{path}`", path)
        for cell in ("`a.py`, `b.py`", "`a.py` (new)", "the `a.py`"):
            with self.subTest(cell=cell):
                self.assert_refused(cell, "a.py")
        for cell in ("", "``"):
            with self.subTest(empty=cell):
                rows, errors = flowy_scope.parse_scope(plan(cell, "ok.py"))
                self.assertEqual(rows, {"ok.py": "new"}, errors)
                self.assertEqual(len(errors), 1, errors)

    def test_accepted_rows(self):
        cells = {"[id].tsx": "[id].tsx", "`app/[id]/page.tsx`": "app/[id]/page.tsx", "{a}.txt": "{a}.txt",
                 "`dir/a b.txt`": "dir/a b.txt", "plain/path.py": "plain/path.py", ".gitignore": ".gitignore"}
        rows, errors = flowy_scope.parse_scope(plan(*cells))
        self.assertEqual(errors, [])
        self.assertEqual(rows, {path: "new" for path in cells.values()})

    def test_kind_is_lower_case_and_duplicate_row_is_allowed(self):
        rows, errors = flowy_scope.parse_scope(plan("a.py", "a.py", kind="Deleted"))
        self.assertEqual(errors, [])
        self.assertEqual(rows, {"a.py": "deleted"})

    def test_only_the_first_table_of_the_files_section(self):
        other = "| File | Kind |\n|---|---|\n| other.py | new |\n"
        text = f"## Before\n{other}\n{plan('a.py')}\n{other}\n## After\n{other}"
        self.assertEqual(flowy_scope.parse_scope(text), ({"a.py": "new"}, []))

    def test_only_an_exact_files_heading_is_the_scope(self):
        other = "| File | Kind |\n|---|---|\n| other.py | new |\n"
        for heading in ("## Filesystem", "## Files outside scope", "## files"):
            with self.subTest(heading):
                text = f"{heading}\n{other}\n{plan('a.py')}"
                self.assertEqual(flowy_scope.parse_scope(text), ({"a.py": "new"}, []))
                rows, errors = flowy_scope.parse_scope(f"{heading}\n{other}")
                self.assertEqual(rows, {})
                self.assertTrue(errors)
        self.assertEqual(flowy_scope.parse_scope(f"## Files \t\n{other}"), ({"other.py": "new"}, []))

    def test_missing_or_empty_table_is_an_error(self):
        for name, text in (("empty plan", ""), ("no section", "# Task\n"), ("no table", "## Files\nnone\n"),
                           ("header only", HEAD),
                           ("table in a later section", "## Files\n\n## Tests\n| File | Kind |\n|---|---|\n| a | new |\n")):
            with self.subTest(name):
                rows, errors = flowy_scope.parse_scope(text)
                self.assertEqual(rows, {})
                self.assertTrue(errors)


if __name__ == "__main__":
    unittest.main()
