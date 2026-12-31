"""Rule-based route of a plan approval (task 1 of #878; ADR 0074): `leader`, `plan_approver`, `developer`."""
import os
import pathlib
import shutil
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN

if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))
from tests.state_helper import write_state
import flowy_route  # noqa: E402
from flowy_links import YamlLoadError  # noqa: E402

# the unit guard forbids the yq subprocess: what yq returns for each flowy.yaml text of these tests
YQ = {
    "routing:\n  sensitive_paths:\n    - '*notes*'\n": {"routing": {"sensitive_paths": ["*notes*"]}},
    "routing:\n  sensitive_paths: []\n  developer_paths: []\n": {"routing": {"sensitive_paths": [], "developer_paths": []}},
    "routing:\n  developer_paths:\n    - 'docs/*'\n": {"routing": {"developer_paths": ["docs/*"]}},
    "routing:\n  sensitive_paths: nope\n": {"routing": {"sensitive_paths": "nope"}},
    "routing:\n  developer_paths: 5\n": {"routing": {"developer_paths": 5}},
    "routing:\n  sensitive_paths:\n    - ''\n": {"routing": {"sensitive_paths": [""]}},
    "routing:\n  developer_paths:\n    - 1\n": {"routing": {"developer_paths": [1]}},
    "routing:\n  sensitive_paths:\n    - [a]\n": {"routing": {"sensitive_paths": [["a"]]}},
    "routing: nope\n": {"routing": "nope"},
}


def fake_yq(path):
    text = pathlib.Path(path).read_text().removeprefix("name: ws\n")
    if text not in YQ:
        raise YamlLoadError("failed to parse " + str(path))
    return YQ[text]

ELIGIBLE_PLAN = """---
feature: f
type: feature
risk: low
developer_only: none
budget_usd: 2
---

# Plan: demo

## Open questions
- settled (answer: yes)

## Decisions
| # | Decision | Why | ADR |
|---|---|---|---|
| D1 | one choice | reason | - |

## Complexity
none: one task, no stored copies.

## Paths
- docs/notes.md

## Tasks
| # | Task | Depends on | Base | Review | Branch |
|---|---|---|---|---|---|
| 1 | one | - | main | fast | b1 |
"""


def with_fact(plan, old, new):
    assert old in plan, old
    return plan.replace(old, new, 1)


class RouteFixture:
    """`self.ws/features/f` with an eligible plan; `self.repo` is the checkout the state names."""

    def build(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = pathlib.Path(os.path.realpath(tmp.name))
        self.ws = base / "ws"
        self.repo = base / "repo"
        self.F = self.ws / "features" / "f"
        self.F.mkdir(parents=True)
        self.repo.mkdir()
        (self.ws / "flowy.yaml").write_text("name: ws\n")
        (self.F / "0_specs.md").write_text("# Specs\n\n## Open questions\n- none (answer: n/a)\n")
        self.plan(ELIGIBLE_PLAN)
        patch = mock.patch.object(flowy_route, "load_yaml_json", side_effect=fake_yq)
        patch.start()
        self.addCleanup(patch.stop)
        env = mock.patch.dict(os.environ, {"HOME": str(base / "home")})
        env.start()
        self.addCleanup(env.stop)
        write_state(self.F, {"repo": str(self.repo)})

    def plan(self, text):
        (self.F / "1_plan.md").write_text(text)

    def yaml(self, text):
        (self.ws / "flowy.yaml").write_text("name: ws\n" + text)

    def grant(self, budget=100.0):
        return {"id": "g1", "workspace": str(self.ws), "budget_usd": budget, "cost_baseline": 0, "scopes": ["approve-plans"]}

    def route(self, grant=None, **kw):
        return flowy_route.route(self.F, grant, **kw)


class RouteTest(RouteFixture, unittest.TestCase):
    def setUp(self):
        self.build()

    def rules_text(self, rules):
        return " ".join(str(r) for r in rules)

    def test_same_inputs_same_route(self):
        g = self.grant()
        first, second = self.route(g), self.route(g)
        self.assertEqual(first, second)
        self.assertEqual(first[0], "leader", first)
        self.assertEqual(self.route(), self.route())
        self.plan(with_fact(ELIGIBLE_PLAN, "risk: low", "risk: high"))
        self.assertEqual(self.route(g), self.route(g))
        self.assertEqual(self.route(g)[0], "plan_approver")
        self.assertTrue(self.route(g)[1])

    def test_leader_needs_every_rule(self):
        route, rules = self.route()
        self.assertEqual((route, rules), ("leader", []))
        two_rows = with_fact(ELIGIBLE_PLAN, "| 1 | one | - | main | fast | b1 |\n",
                             "| 1 | one | - | main | fast | b1 |\n| 2 | two | 1 | main | fast | b2 |\n")
        cases = {
            "risk medium": with_fact(ELIGIBLE_PLAN, "risk: low", "risk: medium"),
            "risk missing": with_fact(ELIGIBLE_PLAN, "risk: low\n", ""),
            "two tasks": two_rows,
            "no task row": with_fact(ELIGIBLE_PLAN, "| 1 | one | - | main | fast | b1 |\n", ""),
            "complexity raised": with_fact(ELIGIBLE_PLAN, "none: one task", "RAISED: two copies"),
            "complexity missing": with_fact(ELIGIBLE_PLAN, "## Complexity\nnone: one task, no stored copies.\n\n", ""),
            "paths missing": with_fact(ELIGIBLE_PLAN, "## Paths\n- docs/notes.md\n\n", ""),
            "paths empty": with_fact(ELIGIBLE_PLAN, "- docs/notes.md\n", ""),
            "paths wildcard": with_fact(ELIGIBLE_PLAN, "- docs/notes.md", "- docs/*.md"),
            "paths dot slash": with_fact(ELIGIBLE_PLAN, "- docs/notes.md", "- ./docs/notes.md"),
            "paths prose line": with_fact(ELIGIBLE_PLAN, "- docs/notes.md", "- docs/notes.md\nsee also docs/other.md"),
            "paths absolute": with_fact(ELIGIBLE_PLAN, "- docs/notes.md", "- /etc/passwd"),
            "paths sensitive": with_fact(ELIGIBLE_PLAN, "- docs/notes.md", "- bin/flowy_state.py"),
            "developer_only missing": with_fact(ELIGIBLE_PLAN, "developer_only: none\n", ""),
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.plan(text)
                route, rules = self.route()
                self.assertNotEqual(route, "leader", name)
                self.assertTrue(rules, name)
        with self.subTest("paths name an existing directory"):
            (self.repo / "docs").mkdir()
            self.plan(with_fact(ELIGIBLE_PLAN, "- docs/notes.md", "- docs"))
            self.assertNotEqual(self.route()[0], "leader")
        with self.subTest("plan unreadable"):
            (self.F / "1_plan.md").unlink()
            self.assertNotEqual(self.route()[0], "leader")
        with self.subTest("plan is a directory"):
            (self.F / "1_plan.md").mkdir()
            self.assertNotEqual(self.route()[0], "leader")
        with self.subTest("a literal file that exists is fine"):
            shutil.rmtree(self.F / "1_plan.md")
            (self.repo / "docs").mkdir(exist_ok=True)
            (self.repo / "docs" / "notes.md").write_text("")
            self.plan(ELIGIBLE_PLAN)
            self.assertEqual(self.route()[0], "leader")

    def test_open_decision_markers(self):
        self.assertEqual(self.route()[0], "leader")
        cases = {
            "plan question open": with_fact(ELIGIBLE_PLAN, "- settled (answer: yes)", "- which one?"),
            "plan question open beside answered": with_fact(ELIGIBLE_PLAN, "- settled (answer: yes)",
                                                            "- settled (answer: yes)\n- which one?"),
            "decision OPEN": with_fact(ELIGIBLE_PLAN, "| D1 | one choice |", "| D1 | OPEN: which one |"),
        }
        for name, text in cases.items():
            with self.subTest(name):
                self.plan(text)
                self.assertNotEqual(self.route()[0], "leader", name)
        self.plan(ELIGIBLE_PLAN)
        with self.subTest("specs question open"):
            (self.F / "0_specs.md").write_text("# Specs\n\n## Open questions\n- unanswered thing\n")
            self.assertNotEqual(self.route()[0], "leader")
        with self.subTest("specs question answered"):
            (self.F / "0_specs.md").write_text("# Specs\n\n## Open questions\n- thing (answer: yes)\n")
            self.assertEqual(self.route()[0], "leader")
        with self.subTest("adr draft"):
            (self.F / "adr").mkdir()
            (self.F / "adr" / "0074-x.md").write_text("# ADR\n")
            self.assertNotEqual(self.route()[0], "leader")
        with self.subTest("adr folder without a markdown file"):
            (self.F / "adr" / "0074-x.md").unlink()
            (self.F / "adr" / "notes.txt").write_text("x")
            self.assertEqual(self.route()[0], "leader")

    def test_developer_rules_and_budget(self):
        for value in ("task", "some", "yes", ""):
            with self.subTest(developer_only=value):
                self.plan(with_fact(ELIGIBLE_PLAN, "developer_only: none", f"developer_only: {value}"))
                route, rules = self.route()
                self.assertEqual(route, "developer")
                self.assertIn("developer_only", self.rules_text(rules))
        with self.subTest("developer_only missing"):
            self.plan(with_fact(ELIGIBLE_PLAN, "developer_only: none\n", ""))
            route, rules = self.route()
            self.assertEqual(route, "developer")
            self.assertIn("developer_only", self.rules_text(rules))
        for path in (".claude/settings.json", "pkg/.claude/settings.local.json", "bin/permissions.py"):
            with self.subTest(path=path):
                self.plan(with_fact(ELIGIBLE_PLAN, "- docs/notes.md", f"- {path}"))
                self.assertEqual(self.route()[0], "developer")
        self.plan(ELIGIBLE_PLAN)
        with self.subTest("grant with room"):
            self.assertEqual(self.route(self.grant(100.0))[0], "leader")
        with self.subTest("grant remainder below the plan budget"):
            route, rules = self.route(self.grant(1.0))
            self.assertEqual(route, "developer")
            self.assertIn("budget", self.rules_text(rules))
        with self.subTest("grant remainder zero"):
            route, rules = self.route(self.grant(0))
            self.assertEqual(route, "developer")
            self.assertIn("budget", self.rules_text(rules))
        with self.subTest("grant budget unreadable"):
            g = self.grant()
            g["budget_usd"] = "lots"
            self.assertEqual(self.route(g)[0], "developer")
        with self.subTest("no grant skips the grant part"):
            self.assertEqual(self.route(None)[0], "leader")
        with self.subTest("budget_usd missing"):
            self.plan(with_fact(ELIGIBLE_PLAN, "budget_usd: 2\n", ""))
            route, rules = self.route()
            self.assertEqual(route, "developer")
            self.assertIn("budget", self.rules_text(rules))
        with self.subTest("budget_usd not a number"):
            self.plan(with_fact(ELIGIBLE_PLAN, "budget_usd: 2", "budget_usd: lots"))
            self.assertEqual(self.route()[0], "developer")
        self.plan(ELIGIBLE_PLAN)
        with self.subTest("feature spent the budget"):
            (self.F / "cost").mkdir()
            (self.F / "cost" / "s.json").write_text(
                '{"step": "plan", "session_id": "s", "models": {"m": {"usd": 3, "input": 1}}}')
            total, why = flowy_route.feature_cost(self.F)
            self.assertIsNone(why)
            self.assertGreaterEqual(total, 2)
            route, rules = self.route()
            self.assertEqual(route, "developer")
            self.assertIn("budget", self.rules_text(rules))
        with self.subTest("feature cost unreadable"):
            (self.F / "cost" / "s.json").write_text("{not json")
            route, rules = self.route()
            self.assertEqual(route, "developer")
            self.assertIn("budget", self.rules_text(rules))
            total, why = flowy_route.feature_cost(self.F)
            self.assertIsNone(total)
            self.assertTrue(why)
        with self.subTest("budget=False skips the budget rule"):
            route, rules = self.route(budget=False)
            self.assertNotIn("budget", self.rules_text(rules))
            self.assertEqual(route, "leader")

    def test_configured_lists(self):
        self.assertTrue(flowy_route.listed("bin/flowy-state", ["*state*"]))
        self.assertTrue(flowy_route.listed("a/b/c/state.py", ["*state*"]))  # `*` crosses `/`
        self.assertFalse(flowy_route.listed("docs/notes.md", ["*state*", "*perm*"]))
        self.assertFalse(flowy_route.listed("bin/flowy-state", []))
        self.assertTrue(flowy_route.listed(".claude/settings.json", [".claude/settings*.json"]))
        self.assertFalse(flowy_route.listed("BIN/State", ["*state*"]))  # case sensitive
        with self.subTest("defaults block leader"):
            for path in ("bin/flowy-state", "docs/config.md", "db/schema.sql", "x/flowy.yaml", "src/auth.py",
                         "a/settings.local.json", "db/migrations/1.sql"):
                self.plan(with_fact(ELIGIBLE_PLAN, "- docs/notes.md", f"- {path}"))
                self.assertEqual(self.route()[0], "plan_approver", path)
        with self.subTest("sensitive_paths replaces the defaults"):
            self.yaml("routing:\n  sensitive_paths:\n    - '*notes*'\n")
            self.plan(with_fact(ELIGIBLE_PLAN, "- docs/notes.md", "- bin/flowy-state"))
            self.assertEqual(self.route()[0], "leader")
            self.plan(ELIGIBLE_PLAN)
            self.assertEqual(self.route()[0], "plan_approver")
        with self.subTest("empty list matches nothing"):
            self.yaml("routing:\n  sensitive_paths: []\n  developer_paths: []\n")
            self.plan(with_fact(ELIGIBLE_PLAN, "- docs/notes.md", "- .claude/settings.json"))
            self.assertEqual(self.route()[0], "leader")
        with self.subTest("developer_paths replaces the defaults"):
            self.yaml("routing:\n  developer_paths:\n    - 'docs/*'\n")
            self.plan(ELIGIBLE_PLAN)
            self.assertEqual(self.route()[0], "developer")
            self.plan(with_fact(ELIGIBLE_PLAN, "- docs/notes.md", "- .claude/settings.json"))
            self.assertNotEqual(self.route()[0], "developer")
        for key, text in (
                ("sensitive_paths", "routing:\n  sensitive_paths: nope\n"),
                ("developer_paths", "routing:\n  developer_paths: 5\n"),
                ("sensitive_paths", "routing:\n  sensitive_paths:\n    - ''\n"),
                ("developer_paths", "routing:\n  developer_paths:\n    - 1\n"),
                ("sensitive_paths", "routing:\n  sensitive_paths:\n    - [a]\n"),
                ("routing", "routing: nope\n")):
            with self.subTest(text=text):
                self.yaml(text)
                self.plan(ELIGIBLE_PLAN)
                route, rules = self.route()
                self.assertEqual(route, "developer")
                self.assertIn("routing", self.rules_text(rules))
                if key != "routing":
                    self.assertIn(key, self.rules_text(rules))
        with self.subTest("flowy.yaml unreadable"):
            (self.ws / "flowy.yaml").write_text("name: [unclosed\n")
            self.assertEqual(self.route()[0], "developer")
        with self.subTest("no flowy.yaml keeps the defaults"):
            (self.ws / "flowy.yaml").unlink()
            self.plan(ELIGIBLE_PLAN)
            self.assertEqual(self.route()[0], "leader")
            self.plan(with_fact(ELIGIBLE_PLAN, "- docs/notes.md", "- bin/flowy-state"))
            self.assertEqual(self.route()[0], "plan_approver")
        with self.subTest("flowy.yaml without routing keeps the defaults"):
            self.yaml("")
            self.plan(ELIGIBLE_PLAN)
            self.assertEqual(self.route()[0], "leader")
