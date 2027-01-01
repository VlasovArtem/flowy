"""Docs and skills wiring for ADR 0013: one canonical stages table, scripts over prose state updates."""
import importlib.util
import contextlib
import io
import os
import re
import sys
import unittest
from unittest import mock
from importlib.machinery import SourceFileLoader

from tests.helpers import ROOT, feature_skill_text

STAGES_DOC = ROOT / "docs" / "stages.md"
FEATURE_SKILL = ROOT / "skills" / "flowy-feature" / "SKILL.md"
COORDINATOR = ROOT / "skills" / "flowy-task" / "coordinator.md"
PR_FIXER = ROOT / "skills" / "flowy-pr-fixer" / "SKILL.md"
TASK_FORM = ROOT / "skills" / "flowy-feature" / "forms" / "task_plan.md"
TEMPLATER = ROOT / "skills" / "flowy-templater" / "SKILL.md"
COMMIT = "flowy-task-step commit --task-dir {{TASK_DIR}} --repo"


def load_state_module():
    path = str(ROOT / "bin" / "flowy-state")
    loader = SourceFileLoader("flowy_state_docs", path)
    spec = importlib.util.spec_from_loader("flowy_state_docs", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def section(text, start, end=None):
    i = text.index(start)
    j = text.index(end, i + len(start)) if end else len(text)
    return text[i:j]


def table_first_column(text):
    rows = [ln for ln in text.splitlines() if ln.startswith("|")][2:]
    return [m.group(1) for m in (re.match(r"\|\s*`([^`]+)`", ln) for ln in rows) if m]


class DocsTest(unittest.TestCase):
    def test_stages_doc_matches_flowy_state(self):
        self.assertTrue(STAGES_DOC.exists(), "docs/stages.md is missing")
        text = STAGES_DOC.read_text()
        mod = load_state_module()
        for heading, names in (("## Feature stages", mod.FEATURE_STAGES), ("## Task stages", mod.TASK_STAGES),
                               ("## Feature phases", mod.PHASES)):
            body = section(text, heading, "\n## ")
            documented = table_first_column(body)
            self.assertEqual(sorted(documented), sorted(names), f"{heading} table differs from bin/flowy-state")
        for needle in ("state.json", "flowy-state", "sync", "SessionEnd", "state.md"):
            self.assertIn(needle, text)

    def test_stages_doc_states_open_pr_precedence(self):
        text = STAGES_DOC.read_text()
        self.assertIn("## Open PR precedence", text)
        body = section(text, "## Open PR precedence", "\n## ")
        for needle in ("blocked", "failed", "stalled", "ai-review", "merged", "PR #N closed unmerged",
                       "stage=pr-review note="):
            with self.subTest(needle):
                self.assertIn(needle, body)

    def test_feature_skill_fixes_session_and_step_6(self):
        text = feature_skill_text()
        self.assertIsNone(re.search(r"flowy-state\s+\S+\s+session=", text), "invalid flowy-state session= call")
        short = section(text, "**Short context**", "Cost tracking for this session")
        self.assertIn("flowy-state $F orchestrator <printed id>", short)
        self.assertIn("docs/stages.md", text)
        report = section(text, "## 6. Report")
        self.assertRegex(report, r"flowy-state <features>/<feature> sync")
        self.assertRegex(report, r"flowy-state <features>/<feature> phase waiting-review")
        self.assertNotIn("Set `state.md` → `waiting-review`", report)

    def test_coordinator_and_pr_fixer_use_scripts(self):
        coord = COORDINATOR.read_text()
        self.assertIn("flowy-task-step branch --task-dir {{TASK_DIR}} --repo", coord)
        self.assertIn("flowy-task-step ship --task-dir {{TASK_DIR}} --repo", coord)
        self.assertIn("flowy-task-step state --task-dir {{TASK_DIR}} ai-review", coord)
        self.assertIn("flowy-task-step ship --task-dir {{TASK_DIR}}", coord)
        self.assertIn("flowy-task-step state --task-dir {{TASK_DIR}} failed", coord)
        self.assertNotIn("update the task's row in {{FEATURE_DIR}}/state.md", coord)
        for placeholder in ("{{TASK_DIR}}", "{{FEATURE_DIR}}", "{{N}}", "{{BRANCH}}", "{{BASE}}", "{{REVIEW}}", "{{ORCH}}"):
            self.assertIn(placeholder, coord)
        fixer = PR_FIXER.read_text()
        self.assertIn("flowy-state <feature-dir> phase fixing", fixer)
        self.assertNotIn("Update `state.md` (phase `fixing`)", fixer)

    def test_skills_run_portable_fix_before_commit(self):
        for path in (FEATURE_SKILL, COORDINATOR, PR_FIXER):
            with self.subTest(path.name):
                text = path.read_text()
                self.assertIn("flowy-portable fix", text)
                self.assertIn("python3 ~/git/flowy/bin/flowy-portable fix", text)
        self.assertIn("flowy-portable fix {{FEATURE_DIR}}", COORDINATOR.read_text())

    def test_coordinator_branch_safety(self):
        coord = COORDINATOR.read_text()
        branch = section(coord, "## 1. Branch", "## 2.")
        ship = section(coord, "## 7. Ship", "## Never")
        for text, token, command in ((branch, "BRANCH-BLOCKED", "flowy-task-step branch"),
                                     (ship, "SHIP-BLOCKED", "flowy-task-step ship")):
            with self.subTest(token):
                self.assertIn(token, text)
                self.assertIn(command, text)
                self.assertRegex(text, r"(?i)\bstop\b")
                self.assertRegex(text, r"(?i)\b(preserve|keep)\b[^.\n]{0,60}\breason\b")
                self.assertRegex(text, r"(?i)\b(correct|fix)\b[^.\n]{0,80}\b(metadata|checkout)\b")
                self.assertRegex(text, r"(?i)\b(retry|rerun)\b[^.\n]{0,80}(wrapper|flowy-task-step)")
                self.assertRegex(text, r"(?i)\bnever\b[^.\n]{0,60}(push[^.\n]{0,30}(manually|by hand)|git push)")
        self.assertIn("origin/{{BASE}}", branch)
        self.assertRegex(branch, r"(?i)stacked")
        self.assertRegex(ship, r"(?i)\bresum")
        self.assertRegex(ship, r"(?i)\bonly (after|on|when)\b[^.\n]{0,40}(success|SHIP-OK)[^\n]{0,120}\bsync\b")

    def test_coordinator_ship_verifies_task_link(self):
        ship = section(COORDINATOR.read_text(), "## 7. Ship", "## Never")
        self.assertIn("Closes #", ship)
        self.assertIn("Part of #", ship)
        self.assertRegex(ship, r"(?i)ship[^.\n]{0,80}(verif|check)[^.\n]{0,80}issue")

    def test_coordinator_commits_only_through_step(self):
        coord = COORDINATOR.read_text()
        self.assertNotIn("git add", coord)
        self.assertNotIn("git commit", coord)
        for start, end, summary in (("## 3. RED", "## 4.", "failing tests for task {{N}}"),
                                    ("## 5. Validate", "## 6.", "<task summary>"),
                                    ("## 6. Review", "## 7.", "review fixes")):
            with self.subTest(start):
                body = section(coord, start, end)
                self.assertIn(COMMIT, body)
                self.assertIn(summary, body)

    def test_docs_describe_resume_after_scope_change(self):
        coord = " ".join(COORDINATOR.read_text().split())
        self.assertIn("After the developer approves the change to the Files table, run the same commit command again.",
                      coord)

    def test_coordinator_checks_left_files(self):
        coord = " ".join(COORDINATOR.read_text().split())
        for phrase in ("Check every `left` line: a file that is task work means the plan's Files table is incomplete, "
                       "so `ESCALATE` before the next phase.",
                       "On `COMMIT-BLOCKED` for a path the plan does not list, `ESCALATE` with the printed paths.",
                       "You never edit the Files table.",
                       "Never stage, commit, clean, stash or reset by hand."):
            with self.subTest(phrase):
                self.assertIn(phrase, coord)

    def test_orchestrator_needs_approval_for_new_paths(self):
        rows = [ln for ln in feature_skill_text().splitlines() if ln.startswith("| `ESCALATE <n>: <what>`")]
        self.assertEqual(len(rows), 1)
        self.assertIn("a path missing from the task's Files table: add the row only after the developer approves it "
                      "(`need`)", rows[0])

    def test_task_plan_form_defines_files_notation(self):
        form = TASK_FORM.read_text()
        above = " ".join(section(form, "## Files", "| File |").split())
        for phrase in ("One literal repo-relative file path per row, in backticks when it has a space; "
                       "no globs or directories.",
                       "Kind: `new`, `changed` or `deleted`.",
                       "A rename is two rows (old `deleted`, new `new`).",
                       "Generated files are listed like any other.",
                       "Only these paths can be committed.",
                       "flowy-analyze",
                       "ADR index"):
            with self.subTest(phrase):
                self.assertIn(phrase, above)

    def test_templater_apply_fills_files(self):
        apply = " ".join(section(TEMPLATER.read_text(), "## apply", "## save").split())
        self.assertIn("Fill the **Files** table with every file the task creates, changes or deletes, "
                      "generated ones included", apply)

    def test_linked_workspaces_documented_in_skills_forms_and_config(self):
        config_doc = (ROOT / "docs" / "config.md").read_text()
        feature_skill = feature_skill_text()
        specs_form = (ROOT / "skills" / "flowy-feature" / "forms" / "0_specs.md").read_text()
        plan_form = (ROOT / "skills" / "flowy-feature" / "forms" / "1_plan.md").read_text()
        resume_skill = (ROOT / "skills" / "flowy-resume" / "SKILL.md").read_text()

        for needle in ("linked_workspaces", "flowy-linked", "linked-context.json", "flowy doctor", "flowy resume"):
            self.assertIn(needle, config_doc)

        for needle in ("flowy-linked", "linked-context.json", "Linked workspace context", "Cross-service follow-ups"):
            self.assertIn(needle, feature_skill)

        self.assertIn("## Linked workspace context", specs_form)
        self.assertLess(specs_form.index("## Code context (from locators)"), specs_form.index("## Linked workspace context"))
        self.assertLess(specs_form.index("## Linked workspace context"), specs_form.index("## Spec lint"))
        for needle in ("workspace", "sha", "path"):
            self.assertIn(needle, specs_form.lower())

        self.assertIn("## Cross-service follow-ups", plan_form)
        self.assertLess(plan_form.index("## Risks"), plan_form.index("## Cross-service follow-ups"))
        self.assertLess(plan_form.index("## Cross-service follow-ups"), plan_form.index("## Tasks"))

        for needle in ("linked_context", "linked-context.json", "flowy-linked context"):
            self.assertIn(needle, resume_skill)

    def test_config_docs_json_key(self):
        text = (ROOT / "docs" / "config.md").read_text()
        for needle in ("commands.unit.json", "commands.integration.json", "go test -json", "{pkgs}",
                       "RED-OK", "RED-INVALID <build|error|regress|passes|missing> [name]", "RED-UNJUDGED"):
            with self.subTest(needle):
                self.assertIn(needle, text)

    def test_config_docs_analyze_rules(self):
        text = (ROOT / "docs" / "config.md").read_text()
        for needle in ("## Analyze rules", "analyze.rules", "when", "need", "{dir}", "{name}",
                       "level: fail", "fnmatch"):
            with self.subTest(needle):
                self.assertIn(needle, text)

    # AC-13
    def test_coordinator_red_phase(self):
        body = section(COORDINATOR.read_text(), "## 3. RED", "## 4.")
        for token in ("flowy-task-step red", "RED-INVALID", "RED-UNJUDGED", "flowy-judge", COMMIT,
                      "failing tests for task {{N}}"):
            with self.subTest(token):
                self.assertIn(token, body)
        self.assertLess(body.find("RED-UNJUDGED"), body.find("flowy-judge"))
        self.assertLess(body.find("flowy-task-step red"), body.find("flowy-judge"))
        self.assertRegex(" ".join(body.split()), r"(?i)stubs\b[^.\n]{0,40}\breturn[^.\n]{0,20}\berrors?\b")

    def test_skill_start_row_continues(self):
        skill = feature_skill_text()
        row = next(ln for ln in skill.splitlines() if ln.startswith("| `START <rid>`"))
        for needle in ("continue-note", "CONTINUE_NOTE", "`implementation`", "`ai-review`", "`blocked`", "`failed`",
                       "`stalled`", "done task-<n>", "questions.prev.md", "coordinator.pid", "q-<n>-<k>",
                       "closed unmerged"):
            with self.subTest(needle):
                self.assertIn(needle, row)
        self.assertNotIn("as the `RETRY` row does", row)
        self.assertNotIn("stage=todo", row)
        adopt = next(ln for ln in skill.splitlines() if ln.startswith("Adopt board-started"))
        self.assertRegex(adopt, r"never relaunch such a task[^.]*\bSTART\b")
        fills = [block for block in re.findall(r"```sh\n(.*?)```", skill, re.S) if "fill.sh" in block]
        self.assertEqual(len(fills), 2)
        for block in fills:
            self.assertIn('"CONTINUE_NOTE=$CONTINUE_NOTE"', block)
            self.assertIn("continue-note --task-dir $T", block)
            self.assertLess(block.index("attempt <n>"), block.index("continue-note"))
            self.assertLess(block.index("continue-note"), block.index("fill.sh"))
        self.assertIn("CONTINUE_NOTE", (ROOT / "skills" / "flowy-task" / "SKILL.md").read_text())

        coord = COORDINATOR.read_text()
        self.assertEqual(coord.count("{{CONTINUE_NOTE}}"), 1)
        self.assertLess(coord.index("{{CONTINUE_NOTE}}"), coord.index("{{DEV_NOTE}}"))
        self.assertTrue(coord.rstrip().endswith("{{DEV_NOTE}}"))
        branch = section(coord, "## 1. Branch", "## 2.")
        self.assertRegex(branch, r"(?i)\bcontinue\b[^\n]{0,120}\bkeep\b")
        self.assertRegex(coord, r"(?i)\bskip\b[^.\n]{0,40}\bfinished\b")
        self.assertRegex(coord, r"no second PR while the `Continue:` block names a PR")
        self.assertRegex(coord, r"`PR: -`[^\n]{0,80}\(phase 7\)[^\n]{0,40}\bmust run\b")
        self.assertRegex(row, r"start refused[^|]*?closed unmerged[^|]*?pr=\\?\"\\?\"")

    def test_skill_retry_has_no_continue_note(self):
        skill = feature_skill_text()
        row = next(ln for ln in skill.splitlines() if ln.startswith("| `RETRY <rid>`"))
        self.assertIn('`CONTINUE_NOTE=""`', row)
        self.assertRegex(row, r"rm -f[^`]*questions\.prev\.md")
        for block in [b for b in re.findall(r"```sh\n(.*?)```", skill, re.S) if "fill.sh" in b]:
            self.assertRegex(block, r'continue-note[^\n]*#[^\n]*RETRY[^\n]*CONTINUE_NOTE=""')
        failed = next(ln for ln in skill.splitlines() if ln.startswith("FAILED/BLOCKED (or headless exit"))
        self.assertRegex(failed, r'`retry` \u2192[^.]*CONTINUE_NOTE=""')



    # resume-agent-flags AC-11
    def test_docs_name_flags(self):
        config_doc = section((ROOT / "docs" / "config.md").read_text(), "\n## Resume a feature\n", "\n## ")
        resume_skill = (ROOT / "skills" / "flowy-resume" / "SKILL.md").read_text()
        for name, text in (("docs/config.md", config_doc), ("flowy-resume skill", resume_skill)):
            for flag in ("--agent", "--planner-agent", "--orchestrator-agent", "--list-agents"):
                with self.subTest(doc=name, flag=flag):
                    self.assertRegex(text, re.escape(flag) + r"(?![\w-])")
            with self.subTest(doc=name, default="--agent"):
                self.assertRegex(text, r"(?i)--planner-agent[^\n]{0,200}?\bdefaults?\b[^\n]{0,40}?--agent(?![\w-])")
            with self.subTest(doc=name, alias="--orchestrator-agent"):
                self.assertRegex(text, r"(?i)--orchestrator-agent[^\n]{0,120}?\b(old|alias)\b|\b(old|alias)\b[^\n]{0,120}?--orchestrator-agent")

    # AC-9b
    def test_resume_skill_non_claude_coordinator_delegation(self):
        text = (ROOT / "skills" / "flowy-resume" / "SKILL.md").read_text()
        bullet = next((ln for ln in text.splitlines() if ln.startswith("- ") and "flowy-spawn --headless" in ln), "")
        for token in ("non-Claude", "do not run", "harness's own delegation", "flowy-task-step report", "event-done"):
            with self.subTest(token):
                self.assertIn(token, bullet)

    def test_resume_skill_planner_exits_for_non_claude_execution(self):
        text = (ROOT / "skills" / "flowy-resume" / "SKILL.md").read_text()
        bullet = next((ln for ln in text.splitlines() if ln.startswith("- ") and "planning resume" in ln), "")
        for token in ("every provider", "`run task 1`", "exit the planning CLI", "never hand over",
                      "Do not continue `/flowy-feature`"):
            with self.subTest(token):
                self.assertIn(token, bullet)
        self.assertNotIn("non-Claude", bullet)

    def test_completion_orchestrator_agent(self):
        text = (ROOT / "completions" / "_flowy").read_text()
        resume = section(text, "\n    resume)", ";;")
        for flag in ("--agent", "--orchestrator-agent"):
            with self.subTest(flag):
                self.assertRegex(resume, rf"'{flag}=\[[^\]]+\]:[^:']+:_flowy_resume_agents'")

    def test_completion_away(self):
        text = (ROOT / "completions" / "_flowy").read_text()
        sys.path.insert(0, str(ROOT / "bin"))
        try:
            spec = importlib.util.spec_from_file_location("flowy_away_docs", ROOT / "bin" / "flowy_away.py")
            away = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(away)
        finally:
            sys.path.remove(str(ROOT / "bin"))
        self.assertIn("'away:", text)
        case = section(text, "\n    away)", ";;")
        described = re.findall(r"'([a-z-]+):[^']+'", case)
        subs = [d for d in described if d in ("on", "off", "status", "check")]
        self.assertEqual(sorted(subs), ["check", "off", "on", "status"])
        self.assertEqual(len(described), 4, described)
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"COLUMNS": "200"}), contextlib.redirect_stdout(out):
            with self.assertRaises(SystemExit) as cm:
                away.main(["on", "--help"])
        self.assertEqual(cm.exception.code, 0)
        helped = set(re.findall(r"--[a-z][a-z-]*", out.getvalue())) - {"--help"}
        offered = set(re.findall(r"'(--[a-z][a-z-]*)\[", case))
        self.assertTrue(helped)
        self.assertEqual(offered, helped)
        for scope in away.SCOPES:
            with self.subTest(scope):
                self.assertRegex(case, rf"\b{re.escape(scope)}\b")

    def test_readme_away_mode(self):
        sys.path.insert(0, str(ROOT / "bin"))
        try:
            spec = importlib.util.spec_from_file_location("flowy_away_docs2", ROOT / "bin" / "flowy_away.py")
            away = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(away)
        finally:
            sys.path.remove(str(ROOT / "bin"))
        readme = (ROOT / "README.md").read_text()
        self.assertIn("\n### Away mode", readme)
        self.assertLess(readme.index("\n## Usage"), readme.index("\n### Away mode"))
        body = section(readme, "### Away mode", "\n## ")
        self.assertLess(readme.index("### Away mode"), readme.index("\n## Board"))
        self.assertNotRegex(body, r"(?m)^#{1,3} (?!Away mode)")
        for cmd in ("flowy away on --for 8h --budget 5 --approve-plans", "flowy away status", "flowy away off"):
            with self.subTest(cmd):
                self.assertIn(cmd, body)
        for link in ("docs/trust-boundaries.md", "docs/adr/0073-away-mode-grant.md",
                     "docs/adr/0074-rule-based-routing-of-plan-approvals.md"):
            with self.subTest(link):
                self.assertIn(link, body)
                self.assertTrue((ROOT / link).is_file())
        self.assertRegex((ROOT / "docs" / "trust-boundaries.md").read_text(), r"(?m)^## Away grants")
        bullets = [ln for ln in body.splitlines() if ln.startswith("- ")]
        self.assertTrue(any("https://github.com/VlasovArtem/flowy/issues/872" in b for b in bullets))
        for token in ("--merge", f"{away.MAX_HOURS}h", "security boundary"):
            with self.subTest(token):
                self.assertTrue(any(token in b for b in bullets), token)

    # AC-9
    def test_design_guide_is_linked_from_config(self):
        config = (ROOT / "docs" / "config.md").read_text()
        self.assertTrue((ROOT / "docs" / "design.md").is_file(), "docs/design.md is missing")
        self.assertRegex(config, r"(?m)^## Design\b")
        self.assertIn("](design.md)", config)


if __name__ == "__main__":
    unittest.main()
