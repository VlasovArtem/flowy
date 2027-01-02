"""bin/flowy_claude_tools.py: the explicit tool-name table of lean Claude sessions (ADR 0052, AC-6)."""
import json
import sys
import unittest

from tests.helpers import BIN, ROOT

sys.path.insert(0, str(BIN))
import flowy_claude_tools as tools  # noqa: E402
import flowy_tick_spec  # noqa: E402

FIXTURE = json.loads((ROOT / "tests" / "fixtures" / "claude-tools.json").read_text())


class ToolTableTest(unittest.TestCase):
    def test_table_entries(self):
        for kind in flowy_tick_spec.AGENT_KINDS:
            with self.subTest(kind):
                self.assertIn(f"action:{kind}", tools.TABLE)
                self.assertIn("Write", tools.TABLE.get(f"action:{kind}", []))
                self.assertEqual((tools.lean("action", kind, []) or {}).get("tools"),
                                 ",".join(tools.TABLE.get(f"action:{kind}", ["<none>"])))
        self.assertEqual((tools.lean("action", "decider", []) or {}).get("tools"), "Read,Grep,Glob,Write")
        self.assertIn("Write", tools.TABLE.get("spawn:reviewer", []))
        for name in ("Agent", "Skill", "Bash", "TaskStop", "Monitor"):
            self.assertIn(name, tools.TABLE.get("spawn:coordinator", []))
        self.assertTrue(tools.TABLE, "the table is empty")
        for key, names in tools.TABLE.items():
            for name in names:
                self.assertIn(name, FIXTURE["tools"], f"{key}: {name} is not a tool of CLI {FIXTURE['cli_version']}")
        self.assertIsNone(tools.lean("spawn", "custom", []))
        need = tools.lean("need", "orchestrator", []) or {}
        self.assertEqual((need.get("tools"), need.get("slash"), need.get("mcp")), ("Read,Grep,Glob", False, False))
        for name in ("Write", "Edit", "Bash", "Agent", "Skill"):
            self.assertNotIn(name, tools.TABLE.get("need:orchestrator", []))
        self.assertEqual(tools.CACHE_5M_KINDS, ("decider", "tests", "review", "verify"))

    def test_exceptions(self):
        coordinator = tools.lean("spawn", "coordinator", []) or {}
        self.assertTrue(coordinator, "coordinator has an entry")
        self.assertTrue(coordinator.get("slash"), "its brief loads skills")
        self.assertFalse(coordinator.get("mcp"))
        self.assertTrue(coordinator.get("tools"))
        with_mcp = tools.lean("spawn", "implementer", ["mcp__x__y"]) or {}
        self.assertTrue(with_mcp.get("mcp"))
        self.assertFalse(with_mcp.get("slash"))
        self.assertTrue(with_mcp.get("tools"))
        plain = tools.lean("spawn", "implementer", ["Bash(git *)"]) or {}
        self.assertEqual((plain.get("slash"), plain.get("mcp")), (False, False))
        self.assertEqual(plain.get("tools"), ",".join(tools.TABLE.get("spawn:implementer", ["<none>"])))
