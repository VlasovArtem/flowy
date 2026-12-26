"""Every brief and assembled action prompt stays within the tool-name table of its profile or action kind (AC-10)."""
import importlib.machinery
import importlib.util
import re
import sys
import unittest

from tests.helpers import BIN, ROOT

sys.path.insert(0, str(BIN))
import flowy_claude_tools  # noqa: E402
import flowy_tick_spec  # noqa: E402

BRIEFS = ROOT / "skills" / "flowy-task"
WRITES = re.compile(r"Result file:|OUTPUT:|\bwrite\b[^\n]*\bto\b", re.I)
AGENT = re.compile(r"\b(use|start|launch|spawn)\b[^.\n]*\bsubagents?\b|\bAgent tool\b", re.I)
SKILL = re.compile(r"~/\.claude/skills/|(?<![\w/])/flowy-[a-z]+")

# what each spawn profile's briefs need beyond what the heuristics find (the heuristics are only a lower bound)
SPAWN = {
    "coordinator": {"coordinator.md": {"Write", "Agent", "Skill", "Bash"}},
    "implementer": {"implementer.md": set()},
    "reviewer": {"reviewer-claude.md": set(), "reviewer-second.md": {"Write"}, "verifier.md": {"Write"}},
}


def action_footer(kind):
    loader = importlib.machinery.SourceFileLoader("flowy_action_briefs", str(BIN / "flowy-action"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module.footer(kind, "/r.json")


def heuristic(text):
    needs = set()
    if WRITES.search(text):
        needs.add("Write")
    if AGENT.search(text):
        needs.add("Agent")
    if SKILL.search(text):
        needs.add("Skill")
    return needs


class BriefToolsTest(unittest.TestCase):
    def check(self, key, kind, name, text, explicit):
        with self.subTest(key=key, brief=name):
            self.assertIn(key, flowy_claude_tools.TABLE)
            needs = explicit | heuristic(text)
            have = set(flowy_claude_tools.TABLE[key])
            self.assertLessEqual(needs, have, f"{name} needs tools outside {key}")
            self.assertNotIn("mcp__", text)
            lean = flowy_claude_tools.lean(kind, key.split(":", 1)[1], [])
            self.assertIsNotNone(lean)
            self.assertEqual(lean["slash"], "Skill" in needs, "slash commands are kept only for a brief with a skill")

    def test_briefs_within_table(self):
        for kind in flowy_tick_spec.AGENT_KINDS:
            brief = (BRIEFS / "tick" / f"{kind}.md").read_text()
            text = brief + "\n" + action_footer(kind)
            self.check(f"action:{kind}", "action", f"tick/{kind}.md", text, {"Write"})
        for profile, briefs in SPAWN.items():
            for name, explicit in briefs.items():
                self.check(f"spawn:{profile}", "spawn", name, (BRIEFS / name).read_text(), explicit)

    def test_heuristics_do_not_fire_on_look_alikes(self):
        self.assertEqual(heuristic("If you run as a subagent, say so. ~/git/flowy/bin/flowy-msg READY"), set())
        self.assertEqual(heuristic("use `a` and `b` subagents"), {"Agent"})
        self.assertEqual(heuristic("run /flowy-validate"), {"Skill"})
