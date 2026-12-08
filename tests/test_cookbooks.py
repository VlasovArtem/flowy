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


ALLOWED = ("flowy runtime", "flowy-spawn", "flowy-msg", "runtime.md")
DUAL = re.compile(r"agterm\W*(→|->).*harness[^→]*(→|->)")


def skill_lines():
    for path in sorted((ROOT / "skills").rglob("*.md")):
        rel = path.relative_to(ROOT).as_posix()
        for n, line in enumerate(path.read_text().splitlines(), 1):
            yield rel, n, line


class SkillsSinglePathTest(unittest.TestCase):
    def test_skill_agterm_lines(self):
        bad = [f"{r}:{n}" for r, n, l in skill_lines()
               if "agterm" in l and not any(a in l for a in ALLOWED)]
        self.assertEqual(bad, [], "agterm lines without a runtime pointer")

    def test_no_dual_branch(self):
        old = ("`agterm` → follow this file as written. `harness` (agterm not installed or not "
               "inside agterm) → same phases, but run the coordinator brief yourself")
        self.assertRegex(old, DUAL)
        bad = [f"{r}:{n}" for r, n, l in skill_lines() if DUAL.search(l)]
        self.assertEqual(bad, [], "dual agterm/harness branches remain")

    def test_pr_fixer_has_core_path(self):
        text = (ROOT / "skills/flowy-pr-fixer/SKILL.md").read_text()
        self.assertNotIn("Needs agterm", text)
        self.assertIn("docs/runtime.md", text)
        self.assertIn("implementer", text)
        fixer = (ROOT / "skills/flowy-pr-fixer/fixer.md").read_text()
        self.assertIn("`none`", fixer)

    def test_bin_agterm_refs_documented(self):
        readme = (ROOT / "cookbook/agterm/README.md").read_text()
        found = []
        for path in sorted((ROOT / "bin").iterdir()):
            if not path.is_file():
                continue
            try:
                text = path.read_text()
            except UnicodeDecodeError:
                continue
            if "agterm" in text.lower():
                found.append(path.name)
                self.assertIn(f"`{path.name}`", readme, f"{path.name} not documented")
        self.assertTrue(found, "no bin/ file mentions agterm")

    def test_msg_wait_text_unchanged(self):
        text = (ROOT / "skills/flowy-feature/SKILL.md").read_text()
        self.assertIn("Bash timeout 285000; it waits 270 s so the prompt cache stays warm", text)


if __name__ == "__main__":
    unittest.main()
