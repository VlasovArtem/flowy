"""Every ADR of this repo has one row in the index, with the same status (instead of one test per ADR)."""
import re
import unittest

from tests.helpers import ROOT, run

ADRS = ROOT / "docs" / "adr"


class AdrIndexTest(unittest.TestCase):
    def test_index_matches_the_adrs(self):
        files = {p.name[:4]: p for p in ADRS.glob("[0-9]*.md")}
        self.assertTrue(files)
        rows = {}
        for line in (ADRS / "README.md").read_text().splitlines():
            m = re.match(r"\| \[(\d{4})\]\(([^)]+)\) \|", line)
            if m:
                self.assertNotIn(m[1], rows, "two index rows")
                rows[m[1]] = (m[2], [c.strip() for c in line.strip().strip("|").split("|")][2])
        self.assertEqual(sorted(rows), sorted(files))
        code, out = run("flowy-adr", "list", "--all", cwd=ROOT)
        self.assertEqual(code, 0)
        listed = dict(line.split(" | ")[:2] for line in out)
        for number, path in sorted(files.items()):
            with self.subTest(adr=number):
                head = path.read_text().split("\n## ", 1)[0]
                status = re.search(r"(?m)^Status: (Proposed|Accepted|Superseded)$", head)
                self.assertTrue(status, "no Status line")
                self.assertEqual(listed[number], status[1].lower())
                link, shown = rows[number]
                self.assertEqual(link, path.name)
                later = re.search(r"Superseded by: (.*)", head)
                has_later = bool(later) and later[1].strip() != "-"
                if status[1] == "Superseded":
                    # a fully superseded ADR names the later ADRs; the index and `flowy-adr list --all` say so
                    self.assertTrue(has_later, "Superseded without Superseded by")
                    numbers = re.findall(r"\d{4}", later[1])
                    self.assertTrue(numbers)
                    for other in numbers:
                        self.assertIn(other, files)
                    self.assertEqual(shown, "Superseded by " + " and ".join(numbers))
                    self.assertEqual(listed[number], "superseded")
                elif has_later:
                    # a partly superseded ADR keeps its own status; the index names the later ones
                    self.assertTrue(shown.startswith("Superseded in part by "), shown)
                    for other in re.findall(r"\d{4}", shown):
                        self.assertIn(other, later[1])
                else:
                    self.assertEqual(shown, status[1])
        superseded = [n for n, p in files.items() if re.search(r"(?m)^Status: Superseded$", p.read_text().split("\n## ", 1)[0])]
        self.assertIn("0036", superseded)
        code, out = run("flowy-adr", "list", cwd=ROOT)
        self.assertEqual(code, 0)
        for number in superseded:
            self.assertFalse([l for l in out if l.startswith(number)], number)
        self.assertIn("0052 | accepted", [" | ".join(l.split(" | ")[:2]) for l in out])
        self.assertIn("0073 | accepted", [" | ".join(l.split(" | ")[:2]) for l in out])


if __name__ == "__main__":
    unittest.main()
