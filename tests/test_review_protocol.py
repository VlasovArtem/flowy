"""Doc tests for the code review protocol: independent reviewers, one verifier, delta rounds (ADR 0008)."""
import re
import unittest

from tests.helpers import ROOT, feature_skill_text

SKILL = ROOT / "skills" / "flowy-task"
PROTECTED = ("auth bypass", "cross-tenant", "privilege escalation", "data loss")
VERDICTS = ("CONFIRMED", "REFUTED", "UNSETTLED")


def doc(rel):
    if rel == "skills/flowy-feature/SKILL.md":
        return feature_skill_text()
    path = ROOT / rel
    if not path.is_file():
        raise AssertionError(f"missing file {rel}")
    return path.read_text(encoding="utf-8")


def table_row(text, first_cell):
    """The cells after `first_cell` of the table row that starts with it."""
    for line in text.splitlines():
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if line.startswith("|") and cells[0] == first_cell:
            return cells[1:]
    raise AssertionError(f"no table row {first_cell!r}")


def heading_section(text, title):
    """The text under the `## <title>...` heading, up to the next `## ` heading."""
    m = re.search(rf"^## {re.escape(title)}[^\n]*\n(.*?)(?=^## |\Z)", text, re.M | re.S)
    if not m:
        raise AssertionError(f"no section {title!r}")
    return m.group(1)


class ReviewProtocolDocsTest(unittest.TestCase):
    def test_no_debate_messages(self):
        files = sorted(SKILL.glob("*.md"))
        self.assertTrue(files)
        for f in files:
            with self.subTest(file=f.name):
                text = f.read_text(encoding="utf-8")
                for word in ("PEER-FINDINGS", "PEER-LABELS", "REVIEW-FINAL"):
                    self.assertNotIn(word, text)
                self.assertNotIn("debate", text.lower())

    def test_reviewers_per_level(self):
        text = doc("skills/flowy-task/review.md")
        fast, standard, heavy = table_row(text, "Builtin reviewers")
        self.assertIn("`code_reviewer`", fast)
        for name in ("`code_reviewer`", "`second_reviewer`"):
            self.assertIn(name, standard)
        for name in ("`reviewer_heavy`", "`second_reviewer`", "`security-reviewer`"):
            self.assertIn(name, heavy)
        verifier = table_row(text, "Verifier")
        self.assertEqual(len(verifier), 3)
        for level, cell in zip(("fast", "standard", "heavy"), verifier):
            with self.subTest(level=level):
                self.assertIn("critical/major", cell)

    def test_verifier_brief_and_mode(self):
        brief = doc("skills/flowy-task/verifier.md")
        agent = doc("agents/verifier.md")
        for verdict in VERDICTS:
            with self.subTest(verdict=verdict):
                self.assertIn(verdict, brief)
                self.assertIn(verdict, agent)
        self.assertIn("## Verify mode", agent)
        for token in ("{{TASK_DIR}}", "{{FEATURE_DIR}}", "{{RANGE}}", "{{FINDINGS}}", "{{OUTPUT}}", "END-OF-VERDICTS"):
            with self.subTest(token=token):
                self.assertIn(token, brief)

    def test_verdict_mapping_protected(self):
        section = heading_section(doc("skills/flowy-task/review.md"), "Burden of proof")
        for name in PROTECTED:
            with self.subTest(name=name):
                self.assertIn(name, section.lower())
        self.assertIn("REFUTED alone", section)
        self.assertIn("file:line proof", section)

    def test_no_peer_labeling_note(self):
        text = doc("docs/config.md")
        self.assertNotIn("peer-labeling", text)
        row = next(line for line in text.splitlines() if line.startswith("| `openai` |"))
        self.assertIn("RANGE:", row)
        self.assertIn("ACCEPTED:", row)

    def test_delta_rounds(self):
        text = doc("skills/flowy-task/review.md")
        for word in ("base-of-fixes", "second-findings-r<k>.md", "verdicts-r<k>.md", "at most 3", "BLOCKED",
                     "No new fix commit"):
            with self.subTest(word=word):
                self.assertIn(word, text)

    def test_second_reviewer_without_write_access(self):
        brief = doc("skills/flowy-task/reviewer-second.md")
        self.assertIn("subagent that cannot write files, return exactly those lines as your answer", brief)
        start = heading_section(doc("skills/flowy-task/review.md"), "Start (builtin)")
        self.assertIn("save its answer to the OUTPUT file if it did not write it", start)

    def test_revmux_records_reviewed_commit(self):
        start = heading_section(doc("skills/flowy-task/review.md"), "Start (revmux)")
        self.assertIn("git rev-parse HEAD", start)
        self.assertIn("base-of-fixes", start)

    def test_revmux_failed_round_retries_then_builtin(self):
        start = heading_section(doc("skills/flowy-task/review.md"), "Start (revmux)")
        for text in ("outcome: ok", "r<k>-retry", "same `--range` / `--accepted`",
                     "Never read a report from a failed round", "use the builtin review for the round"):
            with self.subTest(text=text):
                self.assertIn(text, start)

    def test_delta_rounds_write_accepted_file(self):
        text = doc("skills/flowy-task/review.md")
        delta = text.split("### Delta rounds", 1)[1].split("\n## ", 1)[0]
        self.assertIn("write the findings accepted so far to `{{TASK_DIR}}/.run/accepted-r<k>.md`", delta)

    def test_reviewer_agent_files(self):
        self.assertFalse((ROOT / "agents" / "reviewer.md").exists())
        read = "Read, Grep, Glob, Bash"
        expect = {"plan-reviewer": (read, ("Spec mode", "Tasks mode")),
                  "code-reviewer": (read, ("Code mode",)),
                  "verifier": (read + ", Write", ("Verify mode",))}
        for name, (tools, modes) in expect.items():
            with self.subTest(agent=name):
                text = doc(f"agents/{name}.md")
                front = text.split("---")[1]
                fields = dict(line.split(":", 1) for line in front.strip().splitlines() if ":" in line)
                fields = {k.strip(): v.strip() for k, v in fields.items()}
                self.assertEqual(fields.get("name"), name)
                self.assertEqual(fields.get("model"), "sonnet")
                self.assertEqual([t.strip() for t in fields.get("tools", "").split(",")], tools.split(", "))
                found = re.findall(r"^## (\w+ mode)\b", text, re.M)
                self.assertEqual(found, list(modes))
                if name != "verifier":
                    self.assertNotIn("{{OUTPUT}}", text)
                    self.assertNotRegex(text.lower(), r"output file")
        self.assertRegex(doc("agents/verifier.md").lower(), r"output file")

    def test_callers_name_the_new_roles(self):
        review = doc("skills/flowy-task/review.md")
        self.assertRegex(review, r"--role <?(code_reviewer\|reviewer_heavy|reviewer_heavy\|code_reviewer)>?")
        self.assertIn("--role verifier", review)
        feature = doc("skills/flowy-feature/SKILL.md")
        self.assertIn("plan-reviewer", feature)
        self.assertIn("agents.plan_reviewer", feature)
        for rel in ("skills/flowy-task/review.md", "skills/flowy-task/coordinator.md", "skills/flowy-task/SKILL.md",
                    "skills/flowy-feature/SKILL.md", "skills/flowy-feature/planning.md",
                    "skills/flowy-feature/running.md", "docs/runtime.md"):
            text = doc(rel)
            with self.subTest(file=rel):
                self.assertNotIn("--role reviewer ", text)
                self.assertNotIn("--role reviewer\n", text)
                self.assertNotRegex(text, r"`reviewer`\s+(subagents?|agents?)|independent `reviewer`|and `reviewer`")
                self.assertNotRegex(text, r"\| `reviewer`")

    def test_subagent_instructions_pass_role_model(self):
        skills = {
            "skills/flowy-feature/SKILL.md": ("plan_reviewer",),
            "skills/flowy-task/coordinator.md": ("implementer", "verifier"),
            "skills/flowy-task/review.md": ("code_reviewer", "reviewer_heavy", "second_reviewer", "verifier"),
            "skills/flowy-validate/SKILL.md": ("fixer", "escalation"),
            "skills/flowy-pr-fixer/SKILL.md": ("fixer", "escalation"),
        }
        for rel, roles in skills.items():
            text = doc(rel)
            with self.subTest(file=rel):
                for role in roles:
                    self.assertIn(f"agent_model.{role}", text)
                self.assertRegex(text, r"(?i)no output[^\n]*no `model`")
                self.assertRegex(text, r"(?i)non-zero exit[^\n]*not (treat|treated)[^\n]*unset|not treat[^\n]*unset")
                self.assertIn("never an empty string", text)
        for rel in ("skills/flowy-task/review.md", "skills/flowy-validate/SKILL.md", "skills/flowy-pr-fixer/SKILL.md"):
            self.assertIn("opus", doc(rel), rel)
        review = doc("skills/flowy-task/review.md")
        before_builtin = review.split("Start (builtin)")[0]
        self.assertRegex(before_builtin, r"security-reviewer[^\n]*reviewer_heavy|reviewer_heavy[^\n]*security-reviewer")
        feature = doc("skills/flowy-feature/SKILL.md")
        self.assertIn("agents.plan_reviewer", feature)
        self.assertRegex(feature, r"\|\s*high\s*\|[^\n]*\(opus\)")
        for rel in ("docs/config.md", "docs/runtime.md"):
            text = doc(rel)
            with self.subTest(file=rel):
                self.assertIn("agent_model.", text)
                self.assertIn("frontmatter", text)
                self.assertRegex(text, r"(?i)pinned version")

    def test_fixer_agents_and_skill_lines(self):
        for name in ("fixer", "pr-fixer"):
            with self.subTest(agent=name):
                text = doc(f"agents/{name}.md")
                front = text.split("---")[1]
                fields = dict(line.split(":", 1) for line in front.strip().splitlines() if ":" in line)
                fields = {k.strip(): v.strip() for k, v in fields.items()}
                self.assertEqual(fields.get("name"), name)
                self.assertEqual(fields.get("model"), "sonnet")
        callers = {"skills/flowy-task/coordinator.md": "fixer", "skills/flowy-task/review.md": "fixer",
                   "skills/flowy-validate/SKILL.md": "fixer", "skills/flowy-pr-fixer/SKILL.md": "pr-fixer"}
        for rel, name in callers.items():
            with self.subTest(file=rel):
                text = doc(rel)
                self.assertRegex(text, rf"`{name}` subagent")
                self.assertRegex(text, r"(?i)not (available|installed)[^\n]*`implementer`")
        validate = doc("skills/flowy-validate/SKILL.md")
        self.assertNotRegex(validate, r"to an `implementer` subagent")
        pr_fixer = doc("skills/flowy-pr-fixer/SKILL.md")
        self.assertNotRegex(pr_fixer, r"start an `implementer` subagent")

    def test_fixer_has_test_only_mode_for_burden_of_proof(self):
        for rel in ("agents/fixer.md", "skills/flowy-validate/briefs/fixer.md", "skills/flowy-task/review.md"):
            with self.subTest(file=rel):
                text = doc(rel)
                self.assertIn("TEST-ONLY", text)
                self.assertRegex(text, r"(?is)TEST-ONLY.*(original|unchanged)")

    def test_ledger_command_order(self):
        text = doc("skills/flowy-task/review.md")
        self.assertIn("flowy-findings add {{FEATURE_DIR}}", text)

    def test_verifier_step_name(self):
        self.assertIn("--step review-verify", doc("skills/flowy-task/review.md"))

    def test_verifier_failure_unsettled(self):
        text = doc("skills/flowy-task/review.md")
        self.assertIn("3 timeouts", text)
        paragraphs = re.split(r"\n\s*\n", text)
        self.assertTrue(
            any(all(w in p for w in ("missing", "without a code path", "UNSETTLED")) for p in paragraphs),
            "no paragraph maps a missing verdict or one without a code path to UNSETTLED",
        )


if __name__ == "__main__":
    unittest.main()
