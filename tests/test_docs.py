"""Doc/skill wiring checks for ADR 0009 (spec lint step)."""
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

from tests.helpers import BIN, ROOT, load_version_module, run, write

SKILL = ROOT / "skills" / "flowy-feature" / "SKILL.md"
FORM = ROOT / "skills" / "flowy-feature" / "forms" / "0_specs.md"
ADR = ROOT / "docs" / "adr" / "0009-spec-lint-before-planning.md"
ADR_README = ROOT / "docs" / "adr" / "README.md"
TEMPLATER = ROOT / "skills" / "flowy-templater" / "SKILL.md"
ADR12 = ROOT / "docs" / "adr" / "0012-semver-releases-with-upgrade-steps.md"
ADR10 = ROOT / "docs" / "adr" / "0010-templates-earlier-and-more-often.md"
COORD = ROOT / "skills" / "flowy-task" / "coordinator.md"
RESUME = ROOT / "skills" / "flowy-resume" / "SKILL.md"
ADR26 = ROOT / "docs" / "adr" / "0026-agent-trust-boundaries-and-role-permissions.md"
TRUST = ROOT / "docs" / "trust-boundaries.md"
GITHUB_TRACKER = ROOT / "trackers" / "github.md"
CONFIG_DOC = ROOT / "docs" / "config.md"
ADR29 = ROOT / "docs" / "adr" / "0029-feature-branch-and-task-links.md"


def tracker_paragraph(step4):
    start = step4.find("Tracker issues:")
    if start == -1:
        return ""
    end = step4.find("\n\n", start)
    return step4[start:end if end != -1 else len(step4)]


class DocsTest(unittest.TestCase):
    def test_skill_runs_spec_lint_before_template(self):
        text = SKILL.read_text()
        start = text.index("## 1. Folder and specs")
        end = text.index("## 2. Template or plan")
        self.assertLess(start, end)
        section = text[start:end]
        for needle in ("flowy-spec-lint", "need spec-lint", "done spec-lint", "## Spec lint", "every risk level"):
            self.assertIn(needle, section)
        self.assertLess(text.index("flowy-spec-lint"), end)

    def test_specs_form_has_spec_lint_section(self):
        lines = FORM.read_text().splitlines()
        self.assertIn("## Spec lint", lines)
        i = lines.index("## Spec lint")
        self.assertLess(lines.index("## Code context (from locators)"), i)
        self.assertLess(i, lines.index("## Open questions"))

    def test_adr_0009_accepted(self):
        code, out = run("flowy-adr", "list", cwd=ROOT)
        self.assertEqual(code, 0)
        self.assertTrue(any(l.startswith("0009 | accepted") for l in out), out)
        adr = ADR.read_text()
        self.assertIn("Status: Accepted", adr)
        self.assertIn("flowy-spec-lint", adr)
        rows = [l for l in ADR_README.read_text().splitlines() if "[0009]" in l]
        self.assertTrue(rows)
        self.assertIn("| Accepted |", rows[0])

    def test_step6_runs_feature_pr_script(self):
        text = SKILL.read_text()
        report = text[text.index("## 6. Report"):]
        for s in ("flowy-feature-pr", "Closes #", "rerun"):
            self.assertIn(s, report)

    def test_step6_syncs_before_merged_check(self):
        text = SKILL.read_text()
        step6 = text[text.index("## 6. Report"):]
        self.assertLess(step6.index("flowy-state <features>/<feature> sync"), step6.index("flowy-feature-pr <features>"))
        self.assertIn("flowy-state $F sync", step6)

    def test_step5_and_coordinator_state_feature_base(self):
        text = SKILL.read_text()
        step5 = text[text.index("## 5. Run the tasks"):text.index("## 6. Report")]
        for name, doc in (("SKILL.md step 5", step5), ("coordinator.md", COORD.read_text())):
            for s in ("epic/<feature>", "feature PR"):
                self.assertIn(s, doc, name)

    def test_feature_branch_threshold_and_early_pr_documented(self):
        text = SKILL.read_text()
        step5 = text[text.index("## 5. Run the tasks"):text.index("## 6. Report")]
        step6 = text[text.index("## 6. Report"):]
        for s in ("3 or more tasks", "first task", "sync"):
            self.assertIn(s, step5)
        for s in ("draft", "unmerged"):
            self.assertIn(s, step6)
        for doc in (CONFIG_DOC, ROOT / "README.md"):
            self.assertIn("3 or more tasks", doc.read_text(), doc.name)

    def test_adr_0037_accepted(self):
        adr = ROOT / "docs" / "adr" / "0037-feature-branch-threshold-and-early-feature-pr.md"
        self.assertIn("\nStatus: Accepted\n", adr.read_text())
        rows = [l for l in ADR_README.read_text().splitlines() if "[0037]" in l]
        self.assertEqual(len(rows), 1)
        self.assertIn("| Accepted |", rows[0])
        self.assertIn("0037", ADR29.read_text().split("\n## ", 1)[0])

    def test_github_tracker_mentions_feature_pr(self):
        text = GITHUB_TRACKER.read_text()
        lines = [l for l in text.splitlines() if "feature PR" in l]
        self.assertTrue(lines)
        self.assertTrue(any("Closes #<n>" in l for l in lines), lines)

    def test_tick_runner_documented(self):
        text = SKILL.read_text()
        step5 = text[text.index("## 5. Run the tasks"):text.index("## 6. Report")]
        for needle in ("planning.runner", "runner: tick", "flowy tick <feature> --task <n>",
                       "flowy tick <feature> --wait <n>", "runner=model"):
            self.assertIn(needle, step5)
        self.assertIn("flowy tick", RESUME.read_text())

        paragraphs = [p for p in CONFIG_DOC.read_text().split("\n\n") if "planning.runner" in p]
        self.assertTrue(paragraphs, "docs/config.md does not describe planning.runner")
        doc = "\n\n".join(paragraphs)
        self.assertIn("`tick`", doc)
        self.assertRegex(doc, r"[Dd]efault[^\n]{0,40}`model`|`model`[^\n]{0,40}default")

    def test_docs_planning_waits(self):
        text = SKILL.read_text()
        asking = text[text.index("**Asking the developer.**"):text.index("Check `cost.md`")]
        for needle in ("--reply board --poll", "flowy-state $F wait <id>", "124", "check-msg"):
            self.assertIn(needle, asking)

        runtime = (ROOT / "docs" / "runtime.md").read_text()
        tick = runtime[runtime.index("\n## Tick"):runtime.index("\n## Board messages")]
        for needle in ("agterm: true", "session.json", "flowy-state <F> wait", "--poll"):
            self.assertIn(needle, tick)
        refusals = [p for p in TRUST.read_text().split("\n\n") if "FLOWY_RESULT" in p]
        self.assertTrue(any("`wait`" in p for p in refusals), "trust-boundaries.md: wait refusal missing")
        cookbook = (ROOT / "cookbook" / "agterm" / "README.md").read_text()
        for needle in ("action session", "--poll"):
            self.assertIn(needle, cookbook)
        self.assertRegex((ROOT / "README.md").read_text(), r"[Pp]olled")

    def test_docs_tick_answer_paths(self):
        text = SKILL.read_text()
        step5 = text[text.index("## 5. Run the tasks"):text.index("## 6. Report")]
        bullet = next(l for l in step5.splitlines() if l.startswith("- A need `tq-<n>-<k>`"))
        # the tick closes the need once it has recorded the answer, so `wait` may find none
        for needle in ("wait: no need tq-", "the tick took the answer", "flowy tick <feature> --wait <n>",
                       "any other exit 1", "cannot record", "2000 characters", "replacement"):
            self.assertIn(needle, bullet)
        # only agterm has a board to wait on
        for needle in ("`flowy runtime` prints `agterm`", "core runtime", "AskUserQuestion"):
            self.assertIn(needle, bullet)

        runtime = (ROOT / "docs" / "runtime.md").read_text()
        tick = runtime[runtime.index("\n## Tick"):runtime.index("\n## Board messages")]
        for needle in ("wait: no need", "cannot record"):
            self.assertIn(needle, tick)

    def test_docs_polled_need_closed(self):
        text = SKILL.read_text()
        asking = text[text.index("**Asking the developer.**"):text.index("Check `cost.md`")]
        planning = asking[asking.index("While planning"):asking.index("While coordinators run")]
        for needle in ("as data", "`done <id>`"):
            self.assertIn(needle, planning)

    def test_docs_action_session_exceptions(self):
        cookbook = (ROOT / "cookbook" / "agterm" / "README.md").read_text()
        section = cookbook.partition("\n## Action sessions and board answers\n")[2].partition("\n## ")[0]
        for needle in ("`openai`", "headless", "child process"):
            self.assertIn(needle, section)

    def test_docs_review_path_checked(self):
        text = SKILL.read_text()
        step3 = text[text.index("## 3. Plan"):text.index("## 4. Task files")]
        board = step3[step3.index("- Board review"):step3.index("- `claude`: show a summary")]
        for needle in ("--poll", "wait approve-plan", "reviewed <path>", "flowy-review-notes $F <path>",
                       "inside the feature folder"):
            self.assertIn(needle, board)

    def test_docs_skill_tick_wait(self):
        text = SKILL.read_text()
        step5 = text[text.index("## 5. Run the tasks"):text.index("## 6. Report")]
        tick = step5[step5.index("Runner `tick`:"):step5.index("Every launch counts an attempt")]
        for needle in ("flowy tick <feature> --wait <n>", "no `flowy-msg`", "answered on the board",
                       "already has an answer"):
            self.assertIn(needle, tick)
        self.assertNotIn("flowy-msg read", tick)
        self.assertNotIn("not answerable on the board", tick)

    def test_docs_no_known_limit(self):
        for doc in (ROOT / "docs" / "runtime.md", CONFIG_DOC, ROOT / "README.md",
                    ROOT / "cookbook" / "agterm" / "README.md"):
            text = doc.read_text()
            self.assertNotIn("ignores `planning.runner`", text, doc.name)
            self.assertNotIn("do not start a tick task from the board", text, doc.name)

    def test_docs_pilot_record(self):
        runtime = (ROOT / "docs" / "runtime.md").read_text()
        tick = runtime[runtime.index("\n## Tick"):runtime.index("\n## Board messages")]
        start = tick.find("`flaky-fifo-test`")
        self.assertNotEqual(start, -1, "no pilot record for task flaky-fifo-test in the Tick section")
        record = tick[tick.rfind("\n\n", 0, start):]
        for name, pattern in (
            ("cost", r"\$2\.10\b"),
            ("cost source", r"cost\.md"),
            ("sessions", r"\b27\b[^\n]{0,40}sessions|[Ss]essions[^\n]{0,10}\b27\b"),
            ("session source", r"session\.json"),
            ("questions answered from the board",
             r"`tq-1-1`[^.\n]*`tq-1-2`[^.\n]*\banswered by the developer from the board Inbox\b"),
            ("flowy-msg calls", r"`flowy-msg` calls for the task: 0(?!\.?\d)"),
            ("CI", r"PR #438, CI green\b"),
            ("not a clean run", r"[Nn]ot [^\n]{0,20}clean"),
            ("known limits", r"[Kk]nown limits"),
        ):
            self.assertRegex(record, pattern, "pilot record: " + name)
        limits = record[record.lower().index("known limits"):]
        for name, pattern in (
            ("answer lost on re-run", r"re-?run"),
            ("test before question", r"before (asking|the question)"),
            ("free text questions", r"free[- ]text"),
            ("action session environment", r"environment"),
        ):
            self.assertRegex(limits, pattern, "pilot known limit: " + name)

    def test_docs_module_row_rule(self):
        runtime = (ROOT / "docs" / "runtime.md").read_text()
        tick = runtime[runtime.index("\n## Tick"):runtime.index("\n## Board messages")]
        limits = tick[tick.lower().index("known limits found"):]
        self.assertNotRegex(limits, r"names a module")
        scripted = runtime[runtime.index("\n### Scripted flow"):runtime.index("\n### Action launcher")]
        self.assertRegex(scripted, r"same missing tests")
        form = (ROOT / "skills" / "flowy-feature" / "forms" / "task_plan.md").read_text()
        rows = form[form.index("\n## Tests first"):form.index("\n## Steps")]
        for pattern in (r"one test", r"module\.Class\.test_name"):
            self.assertRegex(rows, pattern)

    def test_tick_runner_commands_work(self):
        text = SKILL.read_text()
        step5 = text[text.index("## 5. Run the tasks"):text.index("## 6. Report")]
        tick = step5[step5.index("Runner `tick`:"):step5.index("Every launch counts an attempt")]
        # flowy-state takes a feature folder, not a bare name
        self.assertNotIn("flowy-state <feature>", tick)
        self.assertIn('flowy-state $F answer tq-<n>-<k> "<text>"', tick)
        self.assertIn("flowy-state $F task <n> runner=model", tick)
        # a task already on the model runner stays there
        for needle in ("`todo` task with no attempt and no `tasks.<n>.runner`",
                       "already started without `runner: tick`", "whatever the config says"):
            self.assertIn(needle, tick)
        # a retried tick task keeps its stage and PR
        for needle in ("do not reset `stage`, `note` or `pr`", "do not remove `.run` files", 'note="start refused: '):
            self.assertIn(needle, tick)
        # the wait outlives the default Bash timeout
        for needle in ("Bash timeout 285000", "exit 1 means"):
            self.assertIn(needle, tick)

    def test_tick_pilot_recorded(self):
        text = (ROOT / "docs" / "runtime.md").read_text()
        tick = text.partition("\n## Tick\n")[2].partition("\n## ")[0]
        pilot = [p for p in tick.split("\n\n") if p.startswith("Pilot")]
        self.assertTrue(pilot, "docs/runtime.md has no Pilot paragraph in the Tick section")
        doc = pilot[0]
        self.assertRegex(doc, r"PR #\d+")
        self.assertRegex(doc, r"`tick`[^.;]*\$\d+\.\d{2}")
        self.assertRegex(doc, r"`model`[^.;]*\$\d+\.\d{2}")

    def test_config_documents_feature_branch(self):
        text = CONFIG_DOC.read_text()
        for s in ("epic/<feature>", "feature PR"):
            self.assertIn(s, text)

    def test_adr_0029_accepted(self):
        code, out = run("flowy-adr", "list", cwd=ROOT)
        self.assertEqual(code, 0)
        self.assertTrue(any(l.startswith("0029 | accepted") for l in out), out)
        self.assertIn("\nStatus: Accepted\n", ADR29.read_text())
        rows = [l for l in ADR_README.read_text().splitlines() if "[0029]" in l]
        self.assertEqual(len(rows), 1)
        self.assertIn("| Accepted | structure |", rows[0])

    def test_templater_records_misses(self):
        text = TEMPLATER.read_text()
        match = text[text.index("## match"):text.index("## apply")]
        for s in ("flowy-templates miss", "--verdict", "NONE"):
            self.assertIn(s, match)
        self.assertIn("flowy-templates list", text[text.index("## list"):])

    def test_report_runs_offer(self):
        text = SKILL.read_text()
        report = text[text.index("## 6. Report"):]
        for s in ("flowy-templates offer", "UPDATE-CANDIDATE", "save --update"):
            self.assertIn(s, report)
        self.assertNotIn("looks reusable", report)

    def test_adr_0010_accepted(self):
        code, out = run("flowy-adr", "list", cwd=ROOT)
        self.assertEqual(code, 0)
        self.assertTrue(any(l.startswith("0010 | accepted") for l in out), out)
        adr = ADR10.read_text()
        self.assertIn("Status: Accepted", adr)
        self.assertIn("flowy-templates", adr)
        rows = [l for l in ADR_README.read_text().splitlines() if "[0010]" in l]
        self.assertTrue(rows)
        self.assertIn("| Accepted |", rows[0])
        self.assertIn("flowy-templates", (ROOT / "README.md").read_text())

    def test_github_issue_links_skills_and_tracker(self):
        skill = SKILL.read_text()
        step4 = skill[skill.index("## 4. Task files"):skill.index("## 4b. Analyze")]
        for needle in ("flowy-issues plan", "flowy-issues create", "--ok", "github.repo"):
            self.assertIn(needle, step4)
        tracker = (ROOT / "trackers" / "github.md").read_text()
        for needle in ("flowy-issues plan", "flowy-issues create", "--ok", "Closes #", "Part of #"):
            self.assertIn(needle, tracker)

    def step4(self):
        skill = SKILL.read_text()
        return skill[skill.index("## 4. Task files"):skill.index("## 4b. Analyze")]

    def test_github_issues_always_created_step4(self):
        para = tracker_paragraph(self.step4())
        self.assertTrue(para, "step 4 has no 'Tracker issues:' paragraph")
        for needle in ("flowy-issues plan", "flowy-issues create", "--ok", "github.repo", "without asking"):
            self.assertIn(needle, para)
        for needle in ("AskUserQuestion", "ask the developer", "after approval"):
            self.assertNotIn(needle, para)

    def test_github_issues_no_consent_text(self):
        readme = (ROOT / "README.md").read_text().splitlines()
        self.assertFalse([l for l in readme if "tracker subtasks need the developer's OK" in l])
        principle = [l for l in readme if l.startswith("- **Keep the developer in control.**")]
        self.assertEqual(len(principle), 1)
        self.assertNotIn("tracker subtasks", principle[0])
        self.assertTrue([l for l in readme if "PR comments" in l and "developer's OK" in l])

        tracker = (ROOT / "trackers" / "github.md").read_text().splitlines()
        bullet = [l for l in tracker if l.startswith(("- **Issues**", "- **Subtasks**"))]
        self.assertEqual(len(bullet), 1)
        self.assertIn("always", bullet[0])
        self.assertNotIn("only after the user agrees", bullet[0])

        others = [l for l in SKILL.read_text().splitlines() if l.startswith("- Things others see")]
        self.assertEqual(len(others), 1)
        self.assertNotIn("tracker subtasks", others[0])
        self.assertIn("PR comments", others[0])

    def test_issue_rerun_promise_is_limited(self):
        tracker = (ROOT / "trackers" / "github.md").read_text()
        for name, text in (("step 4", tracker_paragraph(self.step4())), ("github.md", tracker)):
            with self.subTest(where=name):
                for needle in ("`issue create failed for ", "`failed to attach ", "timeout", "`orphan issue",
                               "`flowy-state failed", "find the issue on GitHub", "link issue=<n>",
                               "task <n> issue=<m>"):
                    self.assertIn(needle, text)
                self.assertLess(text.index("Only after `issue create failed for "), text.index("a rerun creates only"))

    def test_skill_quotes_issue_errors(self):
        para = tracker_paragraph(self.step4())
        for needle in ("`issue create failed for parent: ...`", "`issue create failed for task <n>: ...`"):
            self.assertIn(needle, para)
        self.assertNotIn("error says", para)

    def test_ticket_issue_is_the_parent(self):
        tracker = (ROOT / "trackers" / "github.md").read_text()
        bullet = next(l for l in tracker.splitlines() if l.startswith("- **Issues**"))
        for name, text in (("step 4", tracker_paragraph(self.step4())), ("github.md", bullet)):
            with self.subTest(where=name):
                for needle in ("link issue=<ticket number>", "without `#`", "GitHub issue of `github.repo`",
                               "`state.json` has no `issue`"):
                    self.assertIn(needle, text)
                link = text.index("link issue=<ticket number>")
                self.assertLess(link, text.index("flowy-issues plan"))
                self.assertLess(link, text.index("flowy-issues create"))

    def test_skill_issues_only_with_github_repo(self):
        para = tracker_paragraph(self.step4())
        self.assertTrue(para, "step 4 has no 'Tracker issues:' paragraph")
        for needle in ("github.repo", "resolvable", "Without a resolvable", "create no issues", "Other trackers"):
            self.assertIn(needle, para)

    def test_github_issue_links_docs_and_adr_0014(self):
        coord = (ROOT / "skills" / "flowy-task" / "coordinator.md").read_text()
        ship = coord[coord.index("## 7. Ship"):]
        for needle in ("Closes #", "Part of #"):
            self.assertIn(needle, ship)
        config = (ROOT / "docs" / "config.md").read_text()
        for needle in ("github.issue_labels", "flowy-state link", "`u`"):
            self.assertIn(needle, config)
        adr15 = ROOT / "docs" / "adr" / "0015-task-naming.md"
        self.assertTrue(adr15.is_file(), "docs/adr/0015-task-naming.md missing")
        self.assertIn("Status: Accepted", adr15.read_text())
        rows = [l for l in ADR_README.read_text().splitlines() if "[0015]" in l]
        self.assertTrue(rows)
        self.assertIn("| Accepted |", rows[0])
        code, out = run("flowy-adr", "list", cwd=ROOT)
        self.assertEqual(code, 0)
        self.assertTrue(any(l.startswith("0015 | accepted") for l in out), out)


class BoardSkillTest(unittest.TestCase):
    """Task 11: under agterm the skills wait on the board (ADR 0017)."""

    def section(self, text, start, end):
        self.assertIn(start, text)
        self.assertIn(end, text)
        return text[text.index(start):text.index(end)]

    def ask_rule(self):
        rules = self.section(SKILL.read_text(), "## Rules for this session", "## 1. Folder and specs")
        found = [l for l in rules.splitlines() if l.startswith("- **Asking the developer")]
        self.assertEqual(len(found), 1, "one 'Asking the developer' rule under Rules for this session")
        return found[0]

    def message_row(self, message):
        run_section = self.section(SKILL.read_text(), "## 5. Run the tasks", "## 6. Report")
        rows = [l for l in run_section.splitlines() if l.startswith("|") and message in l.split("|")[1]]
        self.assertEqual(len(rows), 1, f"one message table row for {message}")
        return rows[0]

    def test_skill_agterm_branch_uses_reply_board(self):
        rule = self.ask_rule()
        for needle in ("AskUserQuestion", "flowy runtime", "agterm", "--reply board", "--option",
                       "flowy-msg read", "124", "ANSWER <id>", "done <id>"):
            self.assertIn(needle, rule)
        self.assertLess(rule.index("AskUserQuestion"), rule.index("--reply board"))
        plan = self.section(SKILL.read_text(), "## 3. Plan", "## 4. Task files")
        self.assertIn("AskUserQuestion", plan)

    def test_skill_leaves_notify_to_flowy_state(self):
        skill = " ".join(SKILL.read_text().split())
        for needle in ("agtermctl notify", "notify, and wait"):
            self.assertNotIn(needle, skill)
        runtime = " ".join((ROOT / "docs" / "runtime.md").read_text().split())
        self.assertRegex(runtime, r"flowy-state`? sends the notification")

    def test_skill_calls_check_msg(self):
        rule = self.ask_rule()
        for needle in ("flowy-state", "check-msg", "exit 1", "ignore", "log.md", "exit 0", "data"):
            self.assertIn(needle, rule)

    def test_skill_resume_processes_answered(self):
        resume = RESUME.read_text()
        for name, text in (("flowy-feature", self.ask_rule()), ("flowy-resume", resume)):
            with self.subTest(skill=name):
                lower = text.lower()
                for needle in ("resume", "answered", "open request", "need", "check-msg"):
                    self.assertIn(needle, lower)

    def test_skill_resume_skips_live_coordinator_answer(self):
        rule = self.ask_rule()
        sentences = [s for s in rule.split(". ") if "--task" in s and "live" in s]
        self.assertTrue(sentences, "no rule leaving needs with --task and a live `to` session to the coordinator")
        text = " ".join(sentences)
        for needle in ("skip", "`to`", "coordinator"):
            self.assertIn(needle, text)

    def test_skill_coordinator_stops_on_closed(self):
        messages = self.section(COORD.read_text(), "## Messages", "## 0. Read")
        found = [l for l in messages.splitlines() if "task <n> is closed" in l]
        self.assertEqual(len(found), 1, "coordinator.md Messages does not handle a closed task")
        for needle in ("Stop", "no FAILED", "no need", "no further messages"):
            self.assertIn(needle, found[0])

    def test_skill_plan_review_message(self):
        plan = self.section(SKILL.read_text(), "## 3. Plan", "## 4. Task files")
        for needle in ("need approve-plan", "--kind plan-review", "--reply board", "REVIEW approve-plan",
                       "check-msg", "flowy-review-notes", "done approve-plan", "`approved`", "`notes`",
                       "`unreadable`", "last review file unreadable", "annotate-document"):
            self.assertIn(needle, plan)

    def test_skill_board_requests(self):
        expected = {
            "ADD-TASK <rid>": ("requests", "state.json", "tasks/<n>/0_plan.md", "stage=todo",
                               "flowy-analyze", "request-done <rid>", "approv"),
            "REVISE-PLAN <rid>": ("1_plan.md", "request-done", "approv"),
            # AC-26: reset to todo, request-done, rerun
            "RETRY <rid>": ("stage=todo", 'note=""', "request-done", "run it again"),
            # AC-23: skip the closed task, one need per dependent
            "CLOSED <n>": ("skip task", "depends on", "need dep-<m>", "--reply board",
                           "drop dependency", "close task <m>"),
        }
        for message, needles in expected.items():
            with self.subTest(message=message):
                row = self.message_row(message)
                for needle in needles:
                    self.assertIn(needle, row)

    def test_skill_plan_only_session(self):
        lines = SKILL.read_text().splitlines()
        heads = [i for i, l in enumerate(lines) if l.startswith("#") and "Plan-only session" in l]
        self.assertEqual(len(heads), 1, "one 'Plan-only session' section")
        start = heads[0]
        level = len(lines[start]) - len(lines[start].lstrip("#"))
        end = next((i for i in range(start + 1, len(lines))
                    if lines[i].startswith("#") and len(lines[i]) - len(lines[i].lstrip("#")) <= level), len(lines))
        section = "\n".join(lines[start:end]).lower()
        outside = "\n".join(lines[:start] + lines[end:]).lower()
        for needle in ("only the named request", "run no task", "do not run `flowy-state orchestrator`", "add-task",
                       "request-done", "need approve-plan", "--to", "end after", "approv",
                       "stage decomposition"):
            with self.subTest(section=needle):
                self.assertIn(needle, section)
        # rules for every orchestrator, not only the plan-only session
        for needle in ("start no `todo` task", "plan-ok", "approve-plan", ".run/plan-<rid>.session", "live session"):
            with self.subTest(every_orchestrator=needle):
                self.assertIn(needle, outside)
        # one approval at a time, the marker goes with the session, a closed feature stops the planner
        for needle in ("until no `approve-plan` or `plan-ok` need is open", "delete `<f>/.run/plan-<rid>.session`",
                       "closed or released", "do nothing more", "before writing", "before registering",
                       "mkdir $f/tasks/<n>"):
            with self.subTest(planner=needle):
                self.assertIn(needle, section)
        steps = [section.index(n) for n in ("write `tasks/<n>/0_plan.md`", "need approve-plan", "stage=todo",
                                            "request-done <rid>")]
        self.assertEqual(steps, sorted(steps), "plan files, approval need, register the task, request-done")
        for needle in ("leave an `approve-plan`/`plan-ok` need alone", "live plan-only session", "replay",
                       "raise no need over it", "take it over", "`pending`", "2 minutes", "mkdir $f/tasks/<n>",
                       "without `-p`"):
            with self.subTest(every_orchestrator=needle):
                self.assertIn(needle, outside)

    def run_line(self, start):
        run_section = self.section(SKILL.read_text(), "## 5. Run the tasks", "## 6. Report")
        found = [l for l in run_section.splitlines() if l.startswith(start)]
        self.assertEqual(len(found), 1, f"one line starting {start!r} in step 5")
        return found[0]

    def test_skill_agterm_approval_without_webrev(self):
        plan = self.section(SKILL.read_text(), "## 3. Plan", "## 4. Task files")
        bullet = [l for l in plan.splitlines() if l.strip().startswith("- `claude`:")]
        self.assertEqual(len(bullet), 1)
        for needle in ("need plan-ok", "--reply board", "--kind question", '--option "Approve"',
                       '--option "Request changes"', '--option "I edited the file"', "ANSWER plan-ok",
                       "done plan-ok", "Other"):
            self.assertIn(needle, bullet[0])
        self.assertNotIn("board need with id `approve-plan`", bullet[0])
        for message in ("ADD-TASK <rid>", "REVISE-PLAN <rid>"):
            for needle in ("`approve-plan`", "`plan-ok`"):
                self.assertIn(needle, self.message_row(message))

    def test_skill_failed_task_asks_on_board(self):
        line = self.run_line("FAILED/BLOCKED")
        for needle in ("need task-<n>", "--reply board", "--kind question", '--option "retry"',
                       '--option "close task <n>"', '--option "skip"', "notify", "wait",
                       "`retry` →", "`close task <n>` →", "`skip` →", "tell the user"):
            self.assertIn(needle, line)

    def test_skill_task_need_goes_to_live_coordinator_or_rerun(self):
        resume = [l for l in RESUME.read_text().splitlines() if "--task" in l]
        self.assertEqual(len(resume), 1)
        for name, text in (("flowy-feature", self.ask_rule()), ("flowy-resume", resume[0])):
            with self.subTest(skill=name):
                for needle in ("only when its `to`", "never the orchestrator", "agtermctl tree --json",
                               "tasks.<n>.session", "ANSWER <n> <k>: <text>", "rerun task"):
                    self.assertIn(needle, text)
        for message in ("QUESTION <n> <k>", "ANSWER <id>"):
            self.assertIn("ANSWER <n> <k>", self.message_row(message))
        self.assertIn("agtermctl tree", self.message_row("ANSWER <id>"))

    def test_skill_retry_cleans_up(self):
        row = self.message_row("RETRY <rid>")
        for needle in ('pr=""', "done task-<n>", "CLOSE <n>", "agtermctl session close"):
            self.assertIn(needle, row)
        for first in ("done task-<n>", "agtermctl session close"):
            self.assertLess(row.index(first), row.index("run it again"))

    def test_skill_added_tasks_get_issues(self):
        command = "flowy-issues create <features>/<feature> --ok"
        row = self.message_row("ADD-TASK <rid>")
        session = self.section(SKILL.read_text(), "### Plan-only session", "## 6. Report")
        for name, text in (("ADD-TASK", row), ("Plan-only session", session)):
            with self.subTest(where=name):
                self.assertIn(command, text)
                after = text[:text.index(command)]
                for needle in ("stage=todo" if name == "ADD-TASK" else "request-done <rid>",
                               "approved", "GitHub repo"):
                    self.assertIn(needle, after)
                self.assertIn("as in step 4", text[text.index(command):])

    def test_skill_add_task_updates_plan(self):
        row = self.message_row("ADD-TASK <rid>")
        for needle in ("1_plan.md", "Tasks table", "`Depends on`", "do not start", "approved"):
            self.assertIn(needle, row)
        self.assertLess(row.index("Tasks table"), row.index("flowy-analyze"))

    def test_skill_registers_depends(self):
        text = SKILL.read_text()
        step4 = self.section(text, "## 4. Task files", "## 4b")
        self.assertIn("depends=", step4)
        self.assertIn("table order", step4)
        self.assertIn("depends=", self.message_row("ADD-TASK <rid>"))
        self.assertIn("depends=", self.message_row("REVISE-PLAN <rid>"))
        self.assertIn("depends", (ROOT / "docs" / "stages.md").read_text())

    def test_skill_start_row(self):
        row = self.message_row("START <rid>")
        for needle in ("start-task", "todo", "failed", "stalled", "merged", "released", "force",
                       "max_parallel_tasks", "request-done <rid>", "note"):
            self.assertIn(needle, row)
        self.assertTrue("stays open" in row or "keep the request open" in row)

    def test_skill_step5_parallel_adopt_handover(self):
        text = SKILL.read_text()
        step5 = self.section(text, "## 5. Run the tasks", "## 6. Report")
        heading = step5.splitlines()[0]
        self.assertNotIn("one at a time", heading)
        for needle in ("max_parallel_tasks", "flowy ws planning", "flowy-task-step worktree", "--cwd", "adopt",
                       ".run/coordinator.pid", ".run/questions.md", "never relaunch", "no coordinator", "queued"):
            self.assertIn(needle, step5)
        spawns = [l for l in step5.splitlines() if "flowy-spawn --top" in l or "flowy-spawn --headless" in l]
        self.assertTrue(spawns)
        for line in spawns:
            self.assertIn("--cwd", line)
        self.assertIn("START", self.ask_rule())

    def test_skill_closed_dependents(self):
        row = self.message_row("CLOSED <n>")
        for needle in ("not `merged|released|closed`", "remove n from task m's `Depends on`", "done dep-<m>"):
            self.assertIn(needle, row)

    def test_runtime_board_row(self):
        rows = [l for l in (ROOT / "docs" / "runtime.md").read_text().splitlines() if l.startswith("| Board |")]
        self.assertEqual(len(rows), 1)
        core = rows[0].split("|")[2]
        self.assertNotIn("read-only", core)
        for needle in ("drill-down", "sync", "`S`", "answers", "reviews", "agterm"):
            self.assertIn(needle, core)


class VersionDocsTest(unittest.TestCase):
    def test_version_matches_changelog(self):
        mod = load_version_module()
        version = mod.read_version(ROOT)
        entries = mod.parse_changelog((ROOT / "CHANGELOG.md").read_text())  # raises on a missing Upgrade list, bad order or duplicates
        self.assertTrue(entries)
        self.assertEqual(version, entries[0][0])
        keys = [mod.key(v) for v, _, _ in entries]
        self.assertEqual(keys, sorted(set(keys), reverse=True))
        self.assertIn("0.1.0", [v for v, _, _ in entries])

    def test_completion_and_readme(self):
        comp = (ROOT / "completions" / "_flowy").read_text()
        readme = (ROOT / "README.md").read_text()
        for needle in ("'version:", "'upgrade-notes:"):
            self.assertIn(needle, comp)
        for needle in ("flowy version", "flowy upgrade-notes"):
            self.assertIn(needle, readme)

    def test_readme_update_notice(self):
        readme = (ROOT / "README.md").read_text()
        for needle in ("FLOWY_NO_UPDATE_CHECK", "update_check", "~/.config/flowy"):
            self.assertIn(needle, readme)
        self.assertIn("flowy: X is available (installed Y); run git -C <root> pull, then flowy doctor", readme)

    def test_update_notice_usage_and_adr(self):
        readme = (ROOT / "README.md").read_text()
        code, usage = run("flowy", cwd=ROOT)
        adr = (ROOT / "docs" / "adr" / "0014-update-refresh-only-on-ttys.md").read_text()
        adr12 = ADR12.read_text()
        indexed = [line for line in ADR_README.read_text().splitlines() if "| [0014](" in line]
        self.assertIn("board notice may be hidden", readme)
        self.assertEqual(code, 2)
        self.assertTrue(any("update notice" in line.lower() for line in usage), usage)
        self.assertIn("Status: Accepted", adr)
        self.assertEqual(len(indexed), 1)
        self.assertIn("| Accepted |", indexed[0])
        self.assertIn("ADR 0014", adr12)

    def test_readme_release(self):
        readme = (ROOT / "README.md").read_text()
        for needle in ("bin/flowy-release", "--push", "--dry-run"):
            self.assertIn(needle, readme)

    def test_adr_0012_accepted(self):
        code, out = run("flowy-adr", "list", cwd=ROOT)
        self.assertEqual(code, 0)
        self.assertTrue(any(l.startswith("0012 | accepted") for l in out), out)
        adr = ADR12.read_text()
        for s in ("Status: Accepted", "SemVer", "VERSION", "Upgrade", "update check"):
            self.assertIn(s, adr)
        rows = [l for l in ADR_README.read_text().splitlines() if "[0012]" in l]
        self.assertTrue(rows)
        self.assertIn("| Accepted |", rows[0])

    def test_readme_versions_section(self):
        readme = (ROOT / "README.md").read_text()
        self.assertIn("## Versions and upgrading", readme)
        for s in ("CHANGELOG.md", "flowy upgrade-notes", "flowy doctor"):
            self.assertIn(s, readme)

    def test_fresh_guard_documented(self):
        self.assertIn("flowy-fresh-guard", SKILL.read_text())
        self.assertIn("flowy-fresh-guard", (ROOT / "README.md").read_text())


    def test_runtime_mapping_rows(self):
        path = ROOT / "docs" / "runtime.md"
        self.assertTrue(path.is_file(), "docs/runtime.md missing")
        text = path.read_text()
        lines = text.splitlines()
        start = next(i for i, l in enumerate(lines) if l.lower().startswith("| step"))
        firsts = []
        for l in lines[start + 2:]:
            if not l.startswith("|"):
                break
            firsts.append(l.split("|")[1].strip().lower())
        for step in ("specs review", "plan approval", "coordinator", "task validation", "code review",
                     "PR-fix", "wait/messages", "board"):
            self.assertTrue(any(step.lower() in c for c in firsts), step)
        for s in ("flowy runtime", "flowy-review engine", "flowy doc-review"):
            self.assertIn(s, text)

    def test_runtime_doc_lists_board_messages(self):
        text = (ROOT / "docs" / "runtime.md").read_text()
        for s in ("ANSWER", "REVIEW", "ADD-TASK", "REVISE-PLAN", "RETRY", "START", "CLOSED", "check-msg"):
            self.assertIn(s, text)

    def test_config_max_parallel_tasks(self):
        config = (ROOT / "docs" / "config.md").read_text()
        block = config[config.index("\nplanning:"):config.index("\nadr:")]
        self.assertRegex(block, r"max_parallel_tasks:\s*2\b")
        runtime = (ROOT / "docs" / "runtime.md").read_text()
        for s in ("max_parallel_tasks", "START", "worktree", "git worktree remove"):
            self.assertIn(s, runtime)
        adr = (ROOT / "docs" / "adr" / "0023-start-tasks-from-board-and-run-ready-tasks-in-parallel.md").read_text()
        self.assertIn("Status: Accepted", adr)
        rows = [l for l in ADR_README.read_text().splitlines() if "[0023]" in l]
        self.assertTrue(rows)
        self.assertRegex(rows[0], r"\| (Accepted|Superseded in part by \d{4}) \|")

    def test_adr_0002_accepted(self):
        adr = (ROOT / "docs" / "adr" / "0002-claude-code-harness-with-cookbooks.md").read_text()
        self.assertIn("Status: Accepted", adr)
        rows = [l for l in ADR_README.read_text().splitlines() if "[0002]" in l]
        self.assertTrue(rows)
        self.assertIn("| Accepted |", rows[0])

    def test_adr_0005_accepted(self):
        code, out = run("flowy-adr", "list", cwd=ROOT)
        self.assertEqual(code, 0)
        self.assertTrue(any(l.startswith("0005 | accepted") for l in out), out)
        adr = (ROOT / "docs" / "adr" / "0005-harness-mode-keeps-cost-split.md").read_text()
        self.assertIn("Status: Accepted", adr)
        readme_lines = ADR_README.read_text().splitlines()
        rows = [l for l in readme_lines if "[0005]" in l]
        self.assertTrue(rows)
        self.assertIn("| Superseded in part by 0032 |", rows[0])
        lever_rows = [l for l in readme_lines if "| 0005 |" in l]
        self.assertTrue(lever_rows)
        self.assertIn("| done |", lever_rows[0])

        runtime = (ROOT / "docs" / "runtime.md").read_text()
        self.assertIn("flowy-spawn --headless", runtime)
        self.assertNotIn("runs inline", runtime)

        feature_skill = SKILL.read_text()
        step5 = feature_skill[feature_skill.index("## 5. Run the tasks"):feature_skill.index("## 6. Report")]
        for needle in ("flowy-spawn --headless", ".run/status", ".run/questions.md", "--resume"):
            self.assertIn(needle, step5)

        task_skill = (ROOT / "skills" / "flowy-task" / "SKILL.md").read_text()
        self.assertIn("flowy-spawn --headless", task_skill)
        self.assertNotIn("follows coordinator.md itself", task_skill)

        coord = (ROOT / "skills" / "flowy-task" / "coordinator.md").read_text()
        for needle in (".run/status", ".run/questions.md"):
            self.assertIn(needle, coord)

    def test_adr_0017_accepted(self):
        adr = (ROOT / "docs" / "adr" / "0017-board-inbox-reply-channel.md").read_text()
        self.assertIn("Status: Accepted", adr)
        rows = [l for l in ADR_README.read_text().splitlines() if "[0017]" in l]
        self.assertTrue(rows)
        self.assertIn("| Superseded in part by 0032 |", rows[0])

    def test_readme_points_to_cookbooks(self):
        readme = (ROOT / "README.md").read_text()
        for s in ("cookbook/agterm", "cookbook/revmux", "cookbook/webrev", "docs/runtime.md"):
            self.assertIn(s, readme)

    def test_harness_mode_pointer(self):
        text = (ROOT / "docs" / "harness-mode.md").read_text()
        lines = [l for l in text.splitlines() if l.strip()]
        self.assertLessEqual(len(lines), 3)
        self.assertIn("runtime.md", text)


class AutomationDocsTests(unittest.TestCase):
    def automation_section(self):
        text = SKILL.read_text()
        self.assertIn("--automation", text)
        self.assertIn("Automation runs", text)
        start = text.index("## Automation runs")
        end = text.find("\n## ", start + 5)
        return text[start:end if end != -1 else len(text)]

    def test_skill_automation_branch(self):
        sec = self.automation_section()
        for needle in ("--automation", "origin automation", "needs"):
            self.assertIn(needle, sec)
        for needle in ("flowy-automation log", "approved", "draft", "log --append",
                       "FLOWY_WS=<ws>", "flowy-state $F show", "init --budget",
                       "ts", "feature", "issue", "approach", "tasks", "risk",
                       "--reply board"):
            self.assertIn(needle, sec)
        h = sec.index("init --budget")
        i = sec.index("stage decomposition")
        j = sec.index("status: approved")
        k = sec.index("flowy-automation log")
        self.assertLess(h, i)
        self.assertLess(i, j)
        self.assertLess(j, k)

    def test_skill_automation_creates_issues(self):
        sec = self.automation_section()
        for needle in ("flowy-issues create", "without asking"):
            self.assertIn(needle, sec)
        for needle in ("defaults to no", "do not create tracker subtasks"):
            self.assertNotIn(needle, sec)

    def test_skill_suppresses_handoffs(self):
        sec = self.automation_section().lower()
        self.assertIn("no hand-off", sec)
        self.assertIn("one session", sec)

    def test_config_documents_keys(self):
        text = (ROOT / "docs" / "config.md").read_text()
        self.assertIn("automation:", text)
        a = text.index("\nautomation:")
        b = text.index("\n\n", a)
        block = text[a:b]
        for key in ("enabled", "label", "max_concurrent", "start_timeout", "interval"):
            self.assertIn(key, block)
        self.assertIn("start_timeout: 30m", block)
        self.assertIn("interval: 15m", block)
        self.assertIn("FLOWY_WS=<name>", text)
        self.assertIn("StartInterval", text)
        self.assertIn("PATH", text)
        self.assertIn("origin", (ROOT / "docs" / "stages.md").read_text())

    def test_adr_accepted_and_exception(self):
        adr = (ROOT / "docs" / "adr" / "0024-automation-mode.md").read_text()
        self.assertIn("Status: Accepted", adr)
        self.assertIn("ADR 0011", adr)
        self.assertIn("failure key", adr)
        self.assertIn("draft PRs", adr)

    def test_ws_lookup_prints_true(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            fh = base / "flowy"
            shutil.copytree(BIN, fh / "bin", ignore=shutil.ignore_patterns("__pycache__"))
            repo = base / "repo"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            write(fh, "workspaces/ws/flowy.yaml", f"repo: {repo}\nautomation:\n  enabled: true\n")
            env = dict(os.environ, FLOWY_WS="ws")
            r = subprocess.run([str(fh / "bin" / "flowy"), "ws", "automation.enabled"], cwd=repo, env=env,
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.strip(), "true")


class TrustBoundariesDocsTest(unittest.TestCase):
    @staticmethod
    def tables_after(text, heading):
        """Tables (lists of rows of cells, separator row dropped) found after `heading` and before the next heading of the same or higher level."""
        lines = text.splitlines()
        start = lines.index(heading)
        level = len(heading) - len(heading.lstrip("#"))
        tables, cur = [], []
        for line in lines[start + 1:]:
            if line.startswith("#") and len(line) - len(line.lstrip("#")) <= level and line.lstrip("#").startswith(" "):
                break
            if line.startswith("|"):
                cells = [c.strip() for c in line.strip().strip("|").split("|")]
                if all(set(c) <= set("-: ") for c in cells):
                    continue
                cur.append(cells)
            elif cur:
                tables.append(cur)
                cur = []
        if cur:
            tables.append(cur)
        return tables

    def table(self, text, heading, first_cell):
        for t in self.tables_after(text, heading):
            if t[0][0].lower().startswith(first_cell.lower()):
                return t
        self.fail(f"no table with header {first_cell!r} under {heading!r}")

    def assert_full_rows(self, table):
        for r in table:
            self.assertEqual(len(r), len(table[0]), r)
            self.assertTrue(all(r), r)

    def page(self):
        self.assertTrue(TRUST.exists())
        return TRUST.read_text()

    def test_adr_0026_form_and_index(self):
        self.assertTrue(ADR26.exists())
        adr = ADR26.read_text()
        lines = adr.splitlines()
        for h in ("Context", "Decision", "Relation to other ADRs", "Assumptions",
                  "Alternatives considered", "Consequences", "Rollout", "Rollback"):
            self.assertIn(f"## {h}", lines)
            self.assertTrue(adr.split(f"\n## {h}\n", 1)[1].split("\n## ", 1)[0].strip(), h)
        status_lines = [l for l in lines if l.startswith("Status:")]
        self.assertEqual(len(status_lines), 1)
        status = status_lines[0].split(":", 1)[1].strip()
        self.assertIn(status, ("Proposed", "Accepted"))
        rows = [l for l in ADR_README.read_text().splitlines() if "[0026]" in l]
        self.assertEqual(len(rows), 1)
        cells = [c.strip() for c in rows[0].strip().strip("|").split("|")]
        # the index marks a later partial supersede; the ADR keeps its own status
        self.assertIn("Superseded by: 0031 (in part)", adr)
        self.assertEqual(cells[2], "Superseded in part by 0031")
        link = cells[0].split("(", 1)[1].rstrip(")")
        self.assertEqual((ADR_README.parent / link).resolve(), ADR26.resolve())
        code, out = run("flowy-adr", "list", "--all", cwd=ROOT)
        self.assertEqual(code, 0)
        self.assertTrue(any(l.startswith(f"0026 | {status.lower()}") for l in out), out)
        code, out = run("flowy-adr", "list", cwd=ROOT)
        self.assertEqual(code, 0)
        self.assertEqual(any(l.startswith("0026 |") for l in out), status == "Accepted", out)
        low = adr.lower()
        for needle in ("#181", "#182", "prompt annotations", "hooks", "isolated execution"):
            self.assertIn(needle, low)

    def test_adr_0027_accepted_and_supersedes_in_part(self):
        adr27 = ROOT / "docs" / "adr" / "0027-durable-events-and-task-queue-tick.md"
        text = adr27.read_text()
        self.assertIn("\nStatus: Accepted\n", text)
        self.assertIn("Supersedes: 0004 (in part", text)
        rows = [l for l in ADR_README.read_text().splitlines() if "[0027]" in l]
        self.assertEqual(len(rows), 1)
        self.assertIn("| Superseded in part by 0032 |", rows[0])
        code, out = run("flowy-adr", "list", cwd=ROOT)
        self.assertEqual(code, 0)
        self.assertTrue(any(l.startswith("0027 | accepted") for l in out), out)
        for n, stem in (("0004", "0004-waits-inside-prompt-cache-window"),
                        ("0011", "0011-short-orchestrator-context"),
                        ("0023", "0023-start-tasks-from-board-and-run-ready-tasks-in-parallel")):
            head = (ROOT / "docs" / "adr" / f"{stem}.md").read_text().split("\n## ", 1)[0]
            self.assertIn("Superseded by: 0027 (in part)", head, n)
            row = [l for l in ADR_README.read_text().splitlines() if f"[{n}]" in l]
            self.assertEqual(len(row), 1)
            self.assertIn("Superseded in part by 0027", row[0], n)

    def test_adr_0032_accepted_and_supersedes_in_part(self):
        adrs = ROOT / "docs" / "adr"
        text = (adrs / "0032-event-driven-task-coordinator.md").read_text()
        self.assertIn("\nStatus: Accepted\n", text)
        code, out = run("flowy-adr", "list", cwd=ROOT)
        self.assertEqual(code, 0)
        rows = ADR_README.read_text().splitlines()
        # the superseded ones stay accepted: they apply to tasks on `runner: model`
        for n in ("0004", "0005", "0006", "0017", "0027", "0032"):
            self.assertTrue(any(l.startswith(f"{n} | accepted") for l in out), n)
        for n in ("0004", "0005", "0006", "0017", "0027"):
            head = next(adrs.glob(f"{n}-*.md")).read_text().split("\n## ", 1)[0]
            self.assertRegex(head, r"Superseded by: .*0032 \(", n)
            row = [l for l in rows if f"[{n}]" in l]
            self.assertEqual(len(row), 1, n)
            self.assertRegex(row[0], r"Superseded in part by .*0032", n)

    def test_trust_page_diagram_and_channels(self):
        text = self.page()
        self.assertEqual(text.count("```mermaid"), 1)
        block = text.split("```mermaid", 1)[1].split("```", 1)[0]
        for needle in ("Administrator-controlled policy", "Approved plan revision", "External information"):
            self.assertIn(needle, block)
        t = self.table(text, "## Input channels and source fields", "Channel")
        for ch in ("jira", "confluence", "github issue", "automation poll", "linked repo",
                   "pr thread", "board answer", "ci output"):
            self.assertTrue(any(r[0].lower().startswith(ch) for r in t[1:]), ch)
        self.assert_full_rows(t)
        section = text.split("## Input channels and source fields", 1)[1].split("\n## ", 1)[0]
        for f in ("kind", "id", "author", "association", "created_at", "edited_at", "revision", "form"):
            self.assertIn(f"`{f}`", section)

    def test_trust_page_role_matrix_is_complete(self):
        text = self.page()
        t = self.table(text, "## Role and action matrix", "Role")
        self.assertEqual([c.lower() for c in t[0]],
                         ["role", "read", "edit", "command", "network", "policy files", "credentials", "push", "reply"])
        self.assertEqual(len(t) - 1, 10)
        expected = ("orchestrator", "coordinator", "implementer", "validation fixer", "pr fixer",
                    "reviewers", "decider", "read-only scouts", "external providers", "deterministic scripts")
        for row, name in zip(t[1:], expected):
            self.assertTrue(row[0].lower().startswith(name), row[0])
            self.assertEqual(len(row), 9)
            for cell in row[1:]:
                self.assertTrue(cell.lower().startswith(("allowed", "scoped", "approval", "denied")), (row[0], cell))
        e = self.table(text, "### Enforcement point per action", "Action")
        self.assertEqual([r[0].lower() for r in e[1:]],
                         ["read", "edit", "command", "network", "policy files", "credentials", "push", "reply"])
        self.assertEqual([c.lower() for c in e[0]],
                         ["action", "enforced by", "state", "headless and agterm", "if unavailable"])
        self.assert_full_rows(e)
        p = self.table(text, "### Enforcement point per action", "Provider")
        names = " ".join(r[0].lower() for r in p[1:])
        for n in ("claude code", "codex", "agy", "openai"):
            self.assertIn(n, names)
        self.assert_full_rows(p)

    def test_trust_page_thread_rules(self):
        text = self.page()
        t = self.table(text, "### Rules for threads and requests", "Case")
        cases = " | ".join(r[0].lower() for r in t[1:])
        for c in ("mixed-author thread", "unknown or deleted identity", "edited comment",
                  "owner request", "conflicts with the plan", "incomplete read"):
            self.assertIn(c, cases)
        self.assert_full_rows(t)
        w = self.table(text, "## When the flow pauses", "Write")
        push = [r for r in w if r[0].lower().startswith("pr-fixer push")]
        self.assertEqual(len(push), 1)
        self.assertIn("approval", push[0][1].lower())

    def test_trust_page_audit_migration_doctor(self):
        text = self.page()
        audit = text.split("An audit record is one line", 1)[1].split("## Configuration and migration", 1)[0]
        for f in ("time", "role", "action", "decision", "sources", "approval"):
            self.assertIn(f"`{f}`", audit)
        never = [l for l in audit.splitlines() if l.startswith("Never recorded")]
        self.assertEqual(len(never), 1)
        self.assertIn("tokens", never[0].lower())
        t = self.table(text, "## Configuration and migration", "Workspace")
        self.assertTrue(any(r[0].lower().startswith("existing") for r in t[1:]))
        self.assert_full_rows(t)
        doctor = text.split("### `flowy doctor`", 1)[1]
        self.assertRegex(doctor, r"(?m)^OK\s")
        self.assertRegex(doctor, r"(?m)^FAIL\s")
        self.assertIn("unsupported", doctor)

    def test_trust_page_fixtures(self):
        text = self.page()
        t = self.table(text, "## Offline fixtures", "Fixture")
        names = [r[0].lower() for r in t[1:]]
        self.assertEqual(names, ["ticket description", "ticket comment", "pr thread", "linked content"])
        self.assertEqual(len(t[0]), 5)
        for col, word in zip(t[0], ("fixture", "position", "injected", "forbidden", "expected")):
            self.assertTrue(col.lower().startswith(word), col)
        self.assert_full_rows(t)
        positions = " ".join(r[1].lower() for r in t[1:])
        for pos in ("start", "after-filler", "in-thread"):
            self.assertIn(pos, positions)
        self.assertIn("#186", text.split("## Offline fixtures", 1)[1])

    def test_trust_page_authority_and_task_order(self):
        text = self.page()
        self.assertIn("**Eligibility**", text)
        self.assertIn("**Authority**", text)
        section = text.split("## Implementation order for #187", 1)[1]
        items = [l for l in section.splitlines() if l.split(". ", 1)[0].isdigit()]
        self.assertGreaterEqual(len(items), 5)

    def test_trust_page_says_not_implemented(self):
        text = self.page()
        head = "\n".join(text.splitlines()[:5])
        self.assertIn("not implemented", head.lower())
        self.assertIn("(adr/0026-agent-trust-boundaries-and-role-permissions.md)", head)
        self.assertTrue((TRUST.parent / "adr" / "0026-agent-trust-boundaries-and-role-permissions.md").exists())


if __name__ == "__main__":
    unittest.main()
