"""Doc tests for the plan sections: consumers, invariants and complexity."""
import re
import unittest

from tests.test_flowy_route import RouteFixture
from tests.test_review_protocol import doc, heading_section

PLAN_FORM = "skills/flowy-feature/forms/1_plan.md"
TASK_FORM = "skills/flowy-feature/forms/task_plan.md"
SKILL = "skills/flowy-feature/SKILL.md"
BRIEFS = ("skills/flowy-task/implementer.md", "skills/flowy-task/tick/implement.md", "agents/implementer.md")


class PlanSectionsDocsTest(unittest.TestCase):
    def assert_all(self, text, expected):
        for item in expected:
            with self.subTest(text=item):
                self.assertIn(item, text)

    def plan_section(self, title):
        return heading_section(doc(PLAN_FORM), title)

    def test_plan_form_consumers(self):
        self.assert_all(self.plan_section("Consumers"), (
            "| Changed item | Writers | Named readers (count) | Expected behaviour |",
            "displays", "recovery", "other languages", "none: <reason>"))
        headings = re.findall(r"^## (.+)$", doc(PLAN_FORM), re.M)
        self.assertLess(headings.index("Decisions"), headings.index("Consumers"))
        self.assertLess(headings.index("Consumers"), headings.index("Risks"))

    def test_plan_form_invariants(self):
        self.assert_all(self.plan_section("Invariants"), (
            "| Invariant | Owning task | Tasks that must keep it | Breaking example | Observable check |",
            "two or more writers", "none: <reason>"))

    def test_plan_form_complexity(self):
        self.assert_all(self.plan_section("Complexity"), (
            "RAISED:", "none: <reason>", "repair pass", "two paths", "more than six states",
            "three or more writers", "`Files` rows", "goal", "cheapest cut", "loses",
            "two or more stored copies", "the goal; what drives the size"))

    def test_task_form_invariants(self):
        self.assert_all(heading_section(doc(TASK_FORM), "Invariants"), (
            "Owns:", "Must keep:", "Adds:", "stored copy, repair pass or send path", "none: <reason>"))

    def test_task_form_test_rules(self):
        self.assert_all(heading_section(doc(TASK_FORM), "Tests first"), (
            "Reuse fixtures and helpers", "Extend an existing test file", "cheapest class",
            "| # | AC | Test (package.Name/sub) | Kind | Scenario | Expected | Action | Cost |",
            "Test budget reason:"))

    def test_approval_shows_flag(self):
        lines = [x for x in doc(SKILL).splitlines() if x.startswith("   - `claude`: show a summary")]
        self.assertEqual(len(lines), 1)
        self.assertIn("the `RAISED:` line of `## Complexity` when there is one", lines[0])

    def test_automation_log_records_flag(self):
        section = heading_section(doc(SKILL), "Automation runs")
        self.assert_all(section, (
            "`complexity` (the `RAISED:` line of `## Complexity`, else `none`)",
            "`approach`", "`tasks`", "`risk`"))

    def test_reviewer_spec_mode(self):
        self.assert_all(heading_section(doc("agents/plan-reviewer.md"), "Spec mode"), (
            "Consumers", "Invariants", "Complexity", "is not raised", "empty or false reason", "Break it",
            "reorder events", "interrupt between writes", "trigger two rules on the same state",
            "shortest failing sequence", "a reader or writer that is missing",
            "without an owning task or an observable check"))

    def test_implementer_briefs_block(self):
        for rel in BRIEFS:
            with self.subTest(brief=rel):
                lines = [x for x in doc(rel).splitlines() if "stored copy, repair pass or send path" in x]
                self.assertEqual(len(lines), 1, f"no blocked rule in {rel}")
                self.assertIn("blocked", lines[0].lower())
                self.assertIn("does not name", lines[0])

    def test_skill_only_points_to_form(self):
        section = heading_section(doc(SKILL), "3. Plan")
        self.assertIn("Fill `## Consumers`, `## Invariants` and `## Complexity` as the form says.", section)
        for text in ("Named readers", "Breaking example", "more than six states"):
            with self.subTest(text=text):
                self.assertNotIn(text, section)

    def test_reviewer_accepts_old_plans(self):
        agent = doc("agents/plan-reviewer.md")
        self.assertIn("not when the plan is already `status: approved`", heading_section(agent, "Spec mode"))
        self.assertIn("only when `1_plan.md` has that section", heading_section(agent, "Tasks mode"))

    def test_readme_describes_sections(self):
        paragraphs = re.split(r"\n\s*\n", doc("README.md"))
        words = ("consumers", "invariants", "complexity", "shown at approval")
        self.assertTrue(any(all(w in p for w in words) for p in paragraphs),
                        f"no paragraph has all of {words}")


class RouteFactsTest(RouteFixture, unittest.TestCase):
    """The plan form carries the two facts the route reads (task 1 of #878): `developer_only:` and `## Paths`."""

    def setUp(self):
        self.build()

    def test_form_carries_route_facts(self):
        import flowy_route
        form = doc(PLAN_FORM)
        facts = re.findall(r"^developer_only:.*$", form.split("\n---\n")[0], re.M)
        self.assertEqual(len(facts), 1, "front matter needs one developer_only line")
        self.assertIn("none", facts[0])
        paths = heading_section(form, "Paths")
        entries = [line for line in paths.splitlines() if re.match(r"- \S", line)]
        self.assertTrue(entries, "## Paths needs an entry line")
        self.assertLessEqual(1 + 1 + len(paths.strip().splitlines()), 6, "the form gains at most 6 lines")
        self.assertLess(form.index("## Paths"), form.index("## Tasks"))
        # the form, filled in the plainest way, is read by the route script
        plan = re.sub(r"^developer_only:.*$", "developer_only: none", form, count=1, flags=re.M)
        plan = re.sub(r"^risk:.*$", "risk: low", plan, count=1, flags=re.M)
        plan = re.sub(r"^budget_usd:.*$", "budget_usd: 2", plan, count=1, flags=re.M)
        plan = plan.replace(paths, "\n".join(re.sub(r"<[^>]*>", "docs/notes.md", e) for e in entries[:1]) + "\n\n")
        plan = plan.replace(heading_section(plan, "Complexity"), "none: one task\n\n")
        self.plan(plan)
        route, rules = flowy_route.route(self.F)
        self.assertEqual((route, rules), ("leader", []))
        self.plan(re.sub(r"^developer_only:.*$", "developer_only: task", plan, count=1, flags=re.M))
        self.assertEqual(flowy_route.route(self.F)[0], "developer")
        self.plan(plan.replace("docs/notes.md", ".claude/settings.json", 1))
        self.assertEqual(flowy_route.route(self.F)[0], "developer")


if __name__ == "__main__":
    unittest.main()
