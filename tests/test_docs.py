"""Doc/skill wiring checks for ADR 0009 (spec lint step)."""
import os
import pathlib
import subprocess
import tempfile
import unittest

from tests.helpers import BIN, copy_tree, feature_skill_text, load_version_module, ROOT, run, write

SKILL = ROOT / "skills" / "flowy-feature" / "SKILL.md"
FORM = ROOT / "skills" / "flowy-feature" / "forms" / "0_specs.md"
ADR_README = ROOT / "docs" / "adr" / "README.md"
TEMPLATER = ROOT / "skills" / "flowy-templater" / "SKILL.md"
ADR12 = ROOT / "docs" / "adr" / "0012-semver-releases-with-upgrade-steps.md"
COORD = ROOT / "skills" / "flowy-task" / "coordinator.md"
RESUME = ROOT / "skills" / "flowy-resume" / "SKILL.md"
TRUST = ROOT / "docs" / "trust-boundaries.md"
GITHUB_TRACKER = ROOT / "trackers" / "github.md"
CONFIG_DOC = ROOT / "docs" / "config.md"


def tracker_paragraph(step4):
    start = step4.find("Tracker issues:")
    if start == -1:
        return ""
    end = step4.find("\n\n", start)
    return step4[start:end if end != -1 else len(step4)]


FEATURE_DIR = ROOT / "skills" / "flowy-feature"
PLANNING_HEADS = ("## 1.", "## 2.", "## 3.", "## 4.", "## 4b.", "### Plan-only session")
RUNNING_HEADS = ("## 5.", "## 6.")


def feature_part(name):
    p = FEATURE_DIR / name
    return p.read_text() if p.is_file() else ""


def has_head(text, head):
    return any(l.startswith(head) for l in text.splitlines())


def _table_rows(section):
    rows = []
    for line in section.splitlines():
        if line.startswith("|"):
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if cells and not set("".join(cells)) <= set("-: "):
                rows.append(cells)
    return rows


def _sub(section, head):
    part = section.split("\n" + head, 1)[1]
    return part.split("\n### ", 1)[0]


class DocsTest(unittest.TestCase):
    def _pilot_section(self, heading):
        text = (ROOT / "docs" / "measurements" / "720-coordinator-pilot.md").read_text()
        self.assertEqual(text.count("\n" + heading), 1)
        section = text.split("\n" + heading, 1)[1].split("\n## ", 1)[0]
        for head in ("### What ran", "### Exercises", "### Manual steps",
                     "### Failed or blocked tasks", "### Open gaps", "### Verdict"):
            self.assertIn("\n" + head, section)
        rows = _table_rows(_sub(section, "### Exercises"))[1:]
        self.assertEqual([r[0].strip("`") for r in rows],
                         ["kill -9", "wait --any", "PR fix round", "cleanup"])
        for r in rows:
            self.assertIn(r[1], ("ran", "did not run"))
        return section, rows

    def _check_pilot_gaps(self, section):
        import re
        gaps = _table_rows(_sub(section, "### Open gaps"))[1:]
        for r in gaps:
            self.assertRegex(r[-1], r"#\d+")
        if not gaps:
            self.assertIn("none", [l.strip() for l in _sub(section, "### Open gaps").splitlines()])

    def test_pilot_record_has_the_771_rerun_with_a_verdict(self):
        section, rows = self._pilot_section("## #771 rerun")
        lines = [l.strip() for l in _sub(section, "### Verdict").splitlines()]
        found = [l for l in lines if l in ("`go`", "`fix`")]
        self.assertEqual(len(found), 1)
        if found[0] == "`go`":
            for r in rows:
                self.assertEqual(r[1], "ran")
                self.assertEqual(r[2].strip("` "), "passed")
        self._check_pilot_gaps(section)

    def test_pilot_record_has_the_771_run_with_a_verdict_and_issues(self):
        import re
        section, rows = self._pilot_section("## #771 run")
        verdict = _sub(section, "### Verdict")
        lines = [l.strip() for l in verdict.splitlines()]
        found = [l for l in lines if l in ("`go`", "`fix`")]
        self.assertEqual(len(found), 1)
        if found[0] == "`go`":
            for r in rows:
                self.assertEqual(r[1], "ran")
                self.assertEqual(r[2].strip("` "), "passed")
        self._check_pilot_gaps(section)
        self.assertTrue(any("flowy_tick_spec" in l and re.search(r"#\d+", l)
                            for l in section.splitlines()))

    def test_feature_phase_files_hold_their_own_steps(self):
        parts = {n: feature_part(n) for n in ("SKILL.md", "planning.md", "running.md")}
        for n in ("planning.md", "running.md"):
            self.assertTrue((FEATURE_DIR / n).is_file(), n)
        for h in PLANNING_HEADS:
            self.assertTrue(has_head(parts["planning.md"], h), f"planning.md lacks {h}")
            self.assertFalse(has_head(parts["running.md"], h), f"running.md has {h}")
            self.assertFalse(has_head(parts["SKILL.md"], h), f"SKILL.md has {h}")
        for h in RUNNING_HEADS:
            self.assertTrue(has_head(parts["running.md"], h), f"running.md lacks {h}")
            self.assertFalse(has_head(parts["planning.md"], h), f"planning.md has {h}")
            self.assertFalse(has_head(parts["SKILL.md"], h), f"SKILL.md has {h}")
        for n, t in parts.items():
            self.assertLessEqual(len(t.splitlines()), 300, n)
        self.assertLessEqual(len(parts["SKILL.md"].encode()), 20000)

    def test_feature_skill_routes_by_phase(self):
        text = feature_part("SKILL.md")
        self.assertIn("## Phase files", text)
        sec = text[text.index("## Phase files"):]
        rows = [l for l in sec.splitlines() if l.startswith("|") and ("planning.md" in l or "running.md" in l)]
        want = [(("Plan-only session",), "planning.md"), (("fresh start", "0_specs.md", "status: approved"), "planning.md"),
                (("write the task files", "analyze"), "planning.md"),
                (("run a task", "verify", "report", "review the PRs", "in-progress"), "running.md"),
                (("no `tasks/<n>/0_plan.md`", "before `in-progress`"), "planning.md"), (("anything else",), "running.md")]
        self.assertEqual(len(rows), len(want), rows)
        for row, (facts, f) in zip(rows, want):
            for fact in facts:
                self.assertIn(fact, row)
            self.assertIn(f, row.split("|")[-2] if row.count("|") >= 3 else row)
        for needle in ("approve-plan", "plan-ok", "REVIEW approve-plan", "ADD-TASK", "REVISE-PLAN", "ESCALATE",
                       "compaction", "flowy-state $F orchestrator", "Plan-only"):
            self.assertIn(needle, sec)
        cmd = sec[sec.index("flowy-state $F orchestrator"):]
        self.assertIn("Plan-only", sec[sec.index("On every start and resume"):sec.index("flowy-state $F orchestrator") + 40] + cmd[:80])
        self.assertIn("Every orchestrator, also on start and resume:", text)
        self.assertLess(text.index("Every orchestrator, also on start and resume:"), text.index("## Phase files"))

    def test_feature_step_references_name_the_file(self):
        fixer = (ROOT / "skills" / "flowy-pr-fixer" / "SKILL.md").read_text()
        resume = RESUME.read_text()
        task = (ROOT / "skills" / "flowy-task" / "SKILL.md").read_text()
        agterm = (ROOT / "tui" / "agterm.py").read_text()
        self.assertIn("planning.md", fixer)
        self.assertIn("running.md", fixer)
        withheld = next(l for l in fixer.splitlines() if "Any new withheld comment" in l)
        self.assertIn("as in item 5 below", withheld)
        self.assertNotIn("skills/flowy-feature/running.md", withheld)
        self.assertIn("answered as in step 5 of `skills/flowy-feature/running.md`", fixer)
        self.assertIn("step 3.5 of `skills/flowy-feature/planning.md`", fixer)
        self.assertIn("running.md", resume)
        self.assertIn("then `planning.md` or `running.md` by its Phase files table", resume)
        self.assertIn("(its step 5, in `running.md`)", task)
        self.assertIn("section of flowy-feature (`planning.md`)", agterm)

    def test_skill_runs_spec_lint_before_template(self):
        text = feature_skill_text()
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

    def test_step6_runs_feature_pr_script(self):
        text = feature_skill_text()
        report = text[text.index("## 6. Report"):]
        for s in ("flowy-feature-pr", "Closes #", "rerun"):
            self.assertIn(s, report)

    def test_step6_syncs_before_merged_check(self):
        text = feature_skill_text()
        step6 = text[text.index("## 6. Report"):]
        self.assertLess(step6.index("flowy-state <features>/<feature> sync"), step6.index("flowy-feature-pr <features>"))
        self.assertIn("flowy-state $F sync", step6)

    def test_step5_and_coordinator_state_feature_base(self):
        text = feature_skill_text()
        step5 = text[text.index("## 5. Run the tasks"):text.index("## 6. Report")]
        for name, doc in (("SKILL.md step 5", step5), ("coordinator.md", COORD.read_text())):
            for s in ("epic/<feature>", "feature PR"):
                self.assertIn(s, doc, name)

    def test_feature_branch_threshold_and_early_pr_documented(self):
        text = feature_skill_text()
        step5 = text[text.index("## 5. Run the tasks"):text.index("## 6. Report")]
        step6 = text[text.index("## 6. Report"):]
        for s in ("3 or more tasks", "first task", "sync"):
            self.assertIn(s, step5)
        for s in ("draft", "unmerged"):
            self.assertIn(s, step6)
        for doc in (CONFIG_DOC, ROOT / "README.md"):
            self.assertIn("3 or more tasks", doc.read_text(), doc.name)

    def test_github_tracker_mentions_feature_pr(self):
        text = GITHUB_TRACKER.read_text()
        lines = [l for l in text.splitlines() if "feature PR" in l]
        self.assertTrue(lines)
        self.assertTrue(any("Closes #<n>" in l for l in lines), lines)

    def test_docs_describe_companion(self):
        runtime = (ROOT / "docs" / "runtime.md").read_text()
        paragraphs = [p for p in runtime.split("\n\n") if p.startswith("**Action sessions.**")]
        self.assertEqual(len(paragraphs), 1, "docs/runtime.md: one Action sessions paragraph")
        for needle in ("flowy-task-view", "tick.companion_layout", ".run/actions/<id>/output.log",
                       "adr/0046-", "adr/0048-"):
            self.assertIn(needle, paragraphs[0])
        self.assertNotIn(".run/page.txt", paragraphs[0])
        config = CONFIG_DOC.read_text()
        layout = [p for p in config.split("\n\n") if "tick.companion_layout" in p]
        self.assertTrue(layout, "docs/config.md does not describe tick.companion_layout")
        doc = "\n\n".join(layout)
        for needle in ("`standard`", "`tui`"):
            self.assertIn(needle, doc)

    def test_docs_describe_task_page_keys(self):
        runtime = (ROOT / "docs" / "runtime.md").read_text()
        paragraphs = [p for p in runtime.split("\n\n") if p.startswith("**Action sessions.**")]
        self.assertEqual(len(paragraphs), 1, "docs/runtime.md: one Action sessions paragraph")
        for needle in ("`a`", "`p`", "`l`", "`q`", "`v`", "`z`", "`s`", "Paused", "Waiting for response", "sub ",
                       "adr/0051-"):
            self.assertIn(needle, paragraphs[0])

    def test_tick_runner_documented(self):
        text = feature_skill_text()
        step5 = text[text.index("## 5. Run the tasks"):text.index("## 6. Report")]
        self.assertIn("engine coordinator", step5)
        self.assertNotIn("flowy tick <feature>", step5)
        resume = RESUME.read_text()
        self.assertIn("engine coordinator", resume)
        self.assertNotIn("flowy tick", resume)

        paragraphs = [p for p in CONFIG_DOC.read_text().split("\n\n") if "`engine`" in p]
        self.assertTrue(paragraphs, "docs/config.md does not describe engine")
        doc = "\n\n".join(paragraphs)
        self.assertIn("planning.runner", doc)  # the note that maps the old name
        self.assertIn("flowy ws engine", doc)
        left = subprocess.run(["git", "grep", "-n", "planning.runner", "--", "bin", "tui", "skills"],
                              cwd=ROOT, capture_output=True, text=True).stdout.splitlines()
        self.assertEqual([l for l in left if not l.startswith("bin/flowy_config.py:")], [])
        self.assertIn("`tick`", doc)
        self.assertIn("`model`", doc)
        self.assertRegex(doc, r"`tick`[^\n]{0,80}read as `coordinator`|read as `coordinator`")
        self.assertIn("engine coordinator", doc)
        self.assertNotIn("flowy tick", doc)
        self.assertRegex(doc, r"[Dd]efault[^\n]{0,40}`coordinator`|`coordinator`[^\n]{0,40}default")

        config = CONFIG_DOC.read_text()
        self.assertIn("max_fixes: 3", config)
        paragraphs = [p for p in config.split("\n\n") if "tick.max_fixes" in p]
        self.assertTrue(paragraphs, "docs/config.md does not describe tick.max_fixes")
        rule = "\n\n".join(paragraphs)
        for needle in ("1 to 10", "validation limit", "N+1", "targeted recheck", "review fixes", "CI fixes"):
            self.assertIn(needle, rule)
        runtime = (ROOT / "docs" / "runtime.md").read_text()
        self.assertIn("max_fixes", runtime)
        continued = [p for p in runtime.split("\n\n") if "attempt" in p and "continue" in p.lower()]
        self.assertTrue(any("`fixes`" in p and "`validation`" not in p for p in continued),
                        "docs/runtime.md: the continue paragraph names `fixes`, not `validation`")

    def test_docs_planning_waits(self):
        text = feature_skill_text()
        asking = text[text.index("**Asking the developer.**"):text.index("Check `cost.md`")]
        for needle in ("--reply board --poll", "flowy-state $F wait <id>", "124", "check-msg"):
            self.assertIn(needle, asking)

        runtime = (ROOT / "docs" / "runtime.md").read_text()
        self.assertNotIn("\n## Tick", runtime)
        engine = runtime[runtime.index("\n## Coordinator engine"):runtime.index("\n## Board messages")]
        for needle in ("flowy-state <F> wait", "--poll"):
            self.assertIn(needle, engine)
        refusals = [p for p in TRUST.read_text().split("\n\n") if "FLOWY_RESULT" in p]
        self.assertTrue(any("`wait`" in p for p in refusals), "trust-boundaries.md: wait refusal missing")
        cookbook = (ROOT / "cookbook" / "agterm" / "README.md").read_text()
        for needle in ("action session", "--poll"):
            self.assertIn(needle, cookbook)
        self.assertRegex((ROOT / "README.md").read_text(), r"[Pp]olled")

    def test_docs_tick_answer_paths(self):
        text = feature_skill_text()
        step5 = text[text.index("## 5. Run the tasks"):text.index("## 6. Report")]
        bullet = next(l for l in step5.splitlines() if l.startswith("- A need `tq-<n>-<k>`"))
        for needle in ("wait: no need tq-", "cannot record", "2000 characters", "replacement"):
            self.assertIn(needle, bullet)
        for gone in ("the tick took the answer", "flowy tick <feature> --wait <n>", "flowy tick <feature>"):
            self.assertNotIn(gone, bullet)
        # only agterm has a board to wait on
        for needle in ("`flowy runtime` prints `agterm`", "core runtime", "AskUserQuestion"):
            self.assertIn(needle, bullet)
        self.assertNotIn("\n## Tick", (ROOT / "docs" / "runtime.md").read_text())

    def test_docs_polled_need_closed(self):
        text = feature_skill_text()
        asking = text[text.index("**Asking the developer.**"):text.index("Check `cost.md`")]
        planning = asking[asking.index("While planning"):asking.index("While coordinators run")]
        for needle in ("as data", "`done <id>`"):
            self.assertIn(needle, planning)

    def test_docs_review_path_checked(self):
        text = feature_skill_text()
        step3 = text[text.index("## 3. Plan"):text.index("## 4. Task files")]
        board = step3[step3.index("- Board review"):step3.index("- `claude`: show a summary")]
        for needle in ("--poll", "wait approve-plan", "reviewed <path>", "flowy-review-notes $F <path>",
                       "inside the feature folder"):
            self.assertIn(needle, board)

    def test_docs_module_row_rule(self):
        runtime = (ROOT / "docs" / "runtime.md").read_text()
        self.assertNotIn("\n## Tick", runtime)
        scripted = runtime[runtime.index("\n### Scripted flow"):runtime.index("\n### Action launcher")]
        self.assertRegex(scripted, r"same missing tests")
        form = (ROOT / "skills" / "flowy-feature" / "forms" / "task_plan.md").read_text()
        rows = form[form.index("\n## Tests first"):form.index("\n## Steps")]
        for pattern in (r"one test", r"module\.Class\.test_name",
                        r"Kind: `unit` or `integration`", r"refuses any other Kind"):
            self.assertRegex(rows, pattern)

    def test_templater_records_misses(self):
        text = TEMPLATER.read_text()
        match = text[text.index("## match"):text.index("## apply")]
        for s in ("flowy-templates miss", "--verdict", "NONE"):
            self.assertIn(s, match)
        self.assertIn("flowy-templates list", text[text.index("## list"):])

    def test_report_runs_offer(self):
        text = feature_skill_text()
        report = text[text.index("## 6. Report"):]
        for s in ("flowy-templates offer", "UPDATE-CANDIDATE", "save --update"):
            self.assertIn(s, report)
        self.assertNotIn("looks reusable", report)

    def test_github_issue_links_skills_and_tracker(self):
        skill = feature_skill_text()
        step4 = skill[skill.index("## 4. Task files"):skill.index("## 4b. Analyze")]
        for needle in ("flowy-issues plan", "flowy-issues create", "--ok", "github.repo"):
            self.assertIn(needle, step4)
        tracker = (ROOT / "trackers" / "github.md").read_text()
        for needle in ("flowy-issues plan", "flowy-issues create", "--ok", "Closes #", "Part of #"):
            self.assertIn(needle, tracker)

    def step4(self):
        skill = feature_skill_text()
        return skill[skill.index("## 4. Task files"):skill.index("## 4b. Analyze")]

    def test_github_issues_always_created_step4(self):
        para = tracker_paragraph(self.step4())
        self.assertTrue(para, "step 4 has no 'Tracker issues:' paragraph")
        for needle in ("flowy-issues plan", "flowy-issues create", "--ok", "github.repo", "without asking"):
            self.assertIn(needle, para)
        for needle in ("AskUserQuestion", "ask the developer", "after approval"):
            self.assertNotIn(needle, para)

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

    def test_docs_pr_fixer_tick(self):
        text = (ROOT / "skills" / "flowy-pr-fixer" / "SKILL.md").read_text()
        self.assertNotIn("Tick task", text)
        self.assertNotIn("flowy tick", text)
        start = text.index("**Coordinator task")
        end = text.find("\n\n", start)
        para = text[start:end if end != -1 else len(text)]
        usage = (BIN / "flowy-state").read_text()
        self.assertRegex(usage, r'start-task \{"task"[^\n]*\n[^\n]*"pr_round"')  # the request kind the skill names
        for needle in ("request start-task", '"pr_round"', "resets every approval", "step 4"):
            self.assertIn(needle, para)
        for banned in ("flowy-msg", "flowy-spawn", "git switch"):
            self.assertNotIn(banned, para)
        self.assertIn("flowy-pr-post", text)
        self.assertLess(text.index("AskUserQuestion", text.index("## 4. Replies")),
                        text.index("flowy-pr-post", text.index("## 4. Replies")))

    def test_docs_pr_fixer_merged(self):
        text = (ROOT / "skills" / "flowy-pr-fixer" / "SKILL.md").read_text()
        start = text.index("**Merged task PR**")
        end = text.find("\n\n", start)
        para = text[start:end if end != -1 else len(text)]
        for needle in ("--planner", "Plan-only session", "Review comments of PR #", "pr/comments.md", '"depends_on": []',
                       "new feature", "flowy runtime"):
            self.assertIn(needle, para)
        for banned in ("stage=pr-review", "phase fixing", "git switch"):
            self.assertNotIn(banned, para)
        step1 = text[text.index("1. `~/git/flowy/bin/flowy gh pr view"):text.index("2. Task folder")]
        self.assertNotIn("Closed/merged → stop", step1)
        self.assertIn("Merged task PR", step1)
        self.assertLess(para.index("Plan-only session"), para.index("flowy-pr-post"))
        self.assertLess(para.index("--planner"), para.index("flowy-pr-post"))
        for needle in ("Leave out steps 1.3 and 1.5", "never switch branch", "AskUserQuestion"):
            self.assertIn(needle, para)
        self.assertLess(para.index("AskUserQuestion"), para.index("request add-task"))

    def test_docs_pr_fixer_model_path_kept(self):
        text = (ROOT / "skills" / "flowy-pr-fixer" / "SKILL.md").read_text()
        start = text.index("**Coordinator task")
        end = text.find("\n## ", start)
        rest = text[:start] + (text[end:] if end != -1 else "")
        for needle in ("`implementer` subagent", "flowy-spawn", "flowy-msg read"):
            self.assertIn(needle, rest)

    def test_docs_tick_orchestrator_waits(self):
        flat = lambda text: " ".join(text.split())
        text = feature_skill_text()
        asking = flat(text[text.index("**Asking the developer.**"):text.index("\n- **", text.index("**Asking the developer.**") + 5)])
        step5 = flat(text[text.index("## 5. Run the tasks"):text.index("## 6. Report")])
        for part, name in ((asking, "Asking the developer"), (step5, "step 5")):
            self.assertIn("flowy-state $F wait --any --timeout 0", part, name)
            self.assertNotIn("flowy tick <feature> --wait", part, name)
        self.assertNotIn("--timeout 3600", text)
        step3 = flat(text[text.index("## 3. Plan"):text.index("## 4. Task files")])
        self.assertIn("wait --any --timeout 0", step3[step3.index("3.5"):])
        plan_only = flat(text[text.index("### Plan-only session"):text.index("## 5. Run the tasks")])
        self.assertIn("wait <id> --timeout 0", plan_only)
        self.assertIn("`--poll`", asking)
        self.assertNotIn("all tick tasks", asking)
        self.assertIn("flowy-msg", asking)
        self.assertRegex(step5, "refus")
        self.assertIn("event-done", step5)
        self.assertNotIn("FLOWY_WAIT=3600", step5)
        runtime = flat((ROOT / "docs" / "runtime.md").read_text())
        engine = runtime[runtime.index("## Coordinator engine"):runtime.index("## Board messages")]
        board = runtime[runtime.index("## Board messages"):runtime.index("## Task worktrees")]
        self.assertIn("wait --any", engine)
        self.assertIn("failed: timeout", board)
        self.assertIn("result refused", runtime)


    def test_stop_guard_documented(self):
        self.assertIn("flowy-stop-guard", feature_skill_text())
        self.assertIn("flowy-stop-guard", (ROOT / "README.md").read_text())

    def test_scope_question_briefs_name_path(self):
        for name in ("implement", "fix", "tests"):
            with self.subTest(name):
                text = (ROOT / "skills" / "flowy-task" / "tick" / f"{name}.md").read_text()
                lines = [line for line in text.splitlines() if '"kind": "scope"' in line]
                self.assertEqual(len(lines), 1, lines)
                self.assertIn('"path"', lines[0])

    def test_docs_list_shared_and_local_files(self):
        import re
        from tests.test_flowy_setup import FlowySetupTest
        text = CONFIG_DOC.read_text()
        self.assertIn("## Shared and local files", text)
        section = text.split("## Shared and local files", 1)[1].split("\n## ", 1)[0]
        rows = [l for l in section.splitlines() if l.startswith("|")]
        self.assertTrue(rows and re.sub(r"\s+", " ", rows[0]).strip() == "| Shared | Local (ignored) |", rows[:1])
        local = set()
        for row in rows[2:]:
            cells = row.strip().strip("|").split("|")
            self.assertEqual(len(cells), 2, row)
            local.update(re.findall(r"`([^`]+)`", cells[1]))
        setup = FlowySetupTest()._load()
        expected = {p.removeprefix("**/") for p in setup.LOCAL_IGNORES}
        self.assertEqual(local, expected)
        block = section.split("```", 2)
        self.assertGreaterEqual(len(block), 3, "no fenced block")
        sample = set(block[1].splitlines())
        shipped = set((ROOT / "examples" / "workspace.gitignore").read_text().splitlines())
        for entry in setup.LOCAL_IGNORES:
            self.assertIn(entry, sample)
            self.assertIn(entry, shipped)
        for word in ("$WORKTREE", "$REPO", "$FEATURES", "$FLOWY", "git rm --cached", "flowy workspace update",
                     "flowy-portable fix", "flowy-state <feature> adopt"):
            self.assertIn(word, section)

    def test_coordinator_docs_name_the_stage_a_commands(self):
        import re

        usage = (BIN / "flowy-state").read_text()
        m = re.search(r'"(pr_round)"\?:\{[^}]*"(ci)"\?:bool\}', usage)
        self.assertIsNotNone(m, "usage text has no pr_round form with a ci key")
        pr_round, ci_key = m.group(1), m.group(2)
        self.assertRegex(usage, r"\n\s+close \[--task <n>\]")
        self.assertRegex(usage, r"\n\s+cleanup --auto")

        def section(text, head):
            start = text.find(head)
            if start == -1:
                return ""
            end = text.find("\n## ", start + len(head))
            return text[start:end if end != -1 else len(text)]

        coord = (ROOT / "docs" / "coordinator.md").read_text()
        runtime = (ROOT / "docs" / "runtime.md").read_text()
        sec9 = section(coord, "## 9. Plans, PR rounds, close and cleanup")
        engine = section(runtime, "## Coordinator engine")
        self.assertTrue(sec9, "coordinator.md has no section 9")
        self.assertTrue(engine)
        for name, text in (("coordinator.md section 9", sec9), ("runtime.md", engine)):
            for needle in (pr_round, '"%s"' % ci_key, "plan_hash", "0_plan.md", "close --task",
                           "cleanup --auto", "stop-<n>-a<k>"):
                self.assertIn(needle, text, "%s lacks %s" % (name, needle))
        self.assertNotIn("`close`, `cleanup` and the tick commands are refused", engine)
        self.assertNotIn("a close input is a follow-up", engine)
        self.assertNotIn("-> a PR round (`task.pr_open", coord)


class BoardSkillTest(unittest.TestCase):
    """Task 11: under agterm the skills wait on the board (ADR 0017)."""

    def section(self, text, start, end):
        self.assertIn(start, text)
        self.assertIn(end, text)
        return text[text.index(start):text.index(end)]

    def ask_rule(self):
        rules = self.section(feature_skill_text(), "## Rules for this session", "## 1. Folder and specs")
        found = [l for l in rules.splitlines() if l.startswith("- **Asking the developer")]
        self.assertEqual(len(found), 1, "one 'Asking the developer' rule under Rules for this session")
        return found[0]

    def message_row(self, message):
        run_section = self.section(feature_skill_text(), "## 5. Run the tasks", "## 6. Report")
        rows = [l for l in run_section.splitlines() if l.startswith("|") and message in l.split("|")[1]]
        self.assertEqual(len(rows), 1, f"one message table row for {message}")
        return rows[0]

    def test_skill_agterm_branch_uses_reply_board(self):
        rule = self.ask_rule()
        for needle in ("AskUserQuestion", "flowy runtime", "agterm", "--reply board", "--option",
                       "flowy-msg read", "124", "ANSWER <id>", "done <id>"):
            self.assertIn(needle, rule)
        self.assertLess(rule.index("AskUserQuestion"), rule.index("--reply board"))
        plan = self.section(feature_skill_text(), "## 3. Plan", "## 4. Task files")
        self.assertIn("AskUserQuestion", plan)

    def test_skill_leaves_notify_to_flowy_state(self):
        skill = " ".join(feature_skill_text().split())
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
        plan = self.section(feature_skill_text(), "## 3. Plan", "## 4. Task files")
        for needle in ("need approve-plan", "--kind plan-review", "--reply board", "REVIEW approve-plan",
                       "check-msg", "flowy-review-notes", "done approve-plan", "`approved`", "`notes`",
                       "`unreadable`", "last review file unreadable", "annotate-document"):
            self.assertIn(needle, plan)

    def test_skill_away_gate_line(self):
        base = ROOT / "skills" / "flowy-feature"
        files = [p for p in base.glob("*.md") if p.name != "away.md"] + sorted((ROOT / "skills").glob("*/SKILL.md"))
        hits = [(p, line) for p in set(files) for line in p.read_text().splitlines() if "away.md" in line]
        self.assertEqual([p.name for p, _ in hits], ["planning.md"], hits)
        line = hits[0][1]
        self.assertIn("flowy away check approve-plans", line)
        text = (base / "planning.md").read_text()
        step = text[text.index("5. Approval (step 3.5"):]
        self.assertIn(line, step.split("\n6. ")[0] if "\n6. " in step else step)
        away = (base / "away.md").read_text()
        self.assertLessEqual(len(away.splitlines()), 40)
        self.assertIn("flowy away review $F", away)
        for result in ("`approved`", "`notes <path>`", "`failed`", "`plan-failed`", "`refused:"):
            self.assertIn(result, away)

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
        lines = feature_skill_text().splitlines()
        heads = [i for i, l in enumerate(lines) if l.startswith("#") and "Plan-only session" in l]
        self.assertEqual(len(heads), 1, "one 'Plan-only session' section")
        start = heads[0]
        level = len(lines[start]) - len(lines[start].lstrip("#"))
        end = next((i for i in range(start + 1, len(lines))
                    if lines[i].startswith("#") and len(lines[i]) - len(lines[i].lstrip("#")) <= level), len(lines))
        section = "\n".join(lines[start:end]).lower()
        outside = "\n".join(lines[:start] + lines[end:]).lower()
        for needle in ("revise-plan <rid>", "task <m> depends=", "end after"):
            with self.subTest(section=needle):
                self.assertIn(needle, section)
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

    def test_skill_coordinator_ends_after_in_progress(self):
        text = feature_skill_text()
        line = self.run_line("Engine `coordinator`")
        self.assertIn("end this session", line)
        agterm_at = line.find("end this session")
        self.assertLess(line.index("stage in-progress"), agterm_at)
        self.assertIn("wait --any --timeout 0", line[agterm_at:], "the core runtime keeps its wait loop")
        step = self.section(text, "## 4b. Analyze", "## 5. Run the tasks")
        hand = step[step.index("\n4. "):]
        self.assertIn("engine: coordinator", hand)
        self.assertIn("stage in-progress", hand)
        branch = hand[hand.index("engine: coordinator"):]
        branch = branch.partition("Otherwise")[0]
        self.assertNotIn("#orchestrator", branch)
        self.assertNotIn("--role orchestrator", branch)

    def run_line(self, start):
        run_section = self.section(feature_skill_text(), "## 5. Run the tasks", "## 6. Report")
        found = [l for l in run_section.splitlines() if l.startswith(start)]
        self.assertEqual(len(found), 1, f"one line starting {start!r} in step 5")
        return found[0]

    def test_skill_agterm_approval_without_webrev(self):
        plan = self.section(feature_skill_text(), "## 3. Plan", "## 4. Task files")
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
        session = self.section(feature_skill_text(), "### Plan-only session", "## 5. Run the tasks")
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
        text = feature_skill_text()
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
        text = feature_skill_text()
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

    def test_no_reference_to_the_removed_tick(self):
        import ast
        import re
        self.assertFalse((BIN / "flowy-tick").exists())
        files = []
        for top in ("bin", "tui", "skills", "completions"):
            files += [p for p in (ROOT / top).rglob("*") if p.is_file() and "__pycache__" not in p.parts]
        files = [p for p in files if p != BIN / "flowy_cost_explain.py" and p.suffix != ".pyc"]
        files += [ROOT / "README.md", ROOT / "cookbook" / "agterm" / "README.md"]
        files += [ROOT / "docs" / f"{n}.md" for n in ("config", "runtime", "coordinator", "stages", "trust-boundaries")]
        names = ("flow-start", "flow-continue", "flow-pr-round", "claim-next", "claim-refuse", "needs-plan")
        for path in files:
            try:
                text = path.read_text()
            except UnicodeDecodeError:
                continue
            rel = path.relative_to(ROOT)
            self.assertIsNone(re.search(r"flowy-tick(?!-step)|flowy tick ", text), str(rel))
            if path.suffix == ".py" or path.parts[-2] == "bin" or rel.parts[0] in ("tui", "completions"):
                continue
            for name in names:
                self.assertNotIn(name, text, "%s names %s" % (rel, name))
        comp = (ROOT / "completions" / "_flowy-state").read_text()
        for name in names:
            self.assertNotIn(name, comp)
        tree = ast.parse((BIN / "flowy-state").read_text())
        known = None
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and any(getattr(t, "id", "") == "KNOWN_COMMANDS" for t in node.targets):
                known = {n.value for n in ast.walk(node.value) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
        self.assertIsNotNone(known, "KNOWN_COMMANDS not found")
        for name in names:
            self.assertNotIn(name, known)

    def test_changelog_has_the_tick_removal_upgrade_steps(self):
        import sys
        sys.path.insert(0, str(BIN))
        try:
            import flowy_engine
        finally:
            sys.path.remove(str(BIN))
        text = (ROOT / "CHANGELOG.md").read_text()
        part = text[text.index("**Unreleased**"):text.index("\n## ")]
        flat = " ".join(part.split())
        for needle in ("engine: tick", "flowy workspace update", "flowy-state <F> engine coordinator", "launchd",
                       "planning.max_parallel_tasks: 1", flowy_engine.LAST_TICK_RELEASE):
            self.assertIn(needle, flat)
        self.assertRegex(flat, r"(?i)(finish|close)[^.]*tick features?[^.]*before updating")

    def test_adr_0082_accepted_and_the_tick_adrs_superseded(self):
        adr = ROOT / "docs" / "adr"
        index = ADR_README.read_text().splitlines()
        expect = {
            "0082": ("coordinator-is-the-default-engine", "Accepted"),
            "0038": ("tick-actions-in-agterm-sessions-and-polled-answers", "Superseded by 0082"),
            "0040": ("schedule-tick-tasks-with-claims", "Superseded by 0082"),
            "0043": ("orchestrator-reads-answers-from-state", "Superseded in part by 0082"),
            "0044": ("tick-actions-as-companions-of-a-task-session", "Superseded by 0082"),
        }
        for num, (slug, status) in expect.items():
            with self.subTest(num):
                text = (adr / f"{num}-{slug}.md").read_text()
                line = next(l for l in text.splitlines() if l.startswith("Status:"))
                head = "Accepted" if num in ("0082", "0043") else "Superseded"
                self.assertEqual(line, "Status: " + head)
                if num != "0082":
                    self.assertIn("Superseded by: 0082", text)
                rows = [l for l in index if "| [%s](" % num in l]
                self.assertEqual(len(rows), 1, rows)
                cells = [c.strip() for c in rows[0].strip().strip("|").split("|")]
                self.assertTrue(any(c == status for c in cells), rows[0])
        self.assertIn("Supersedes: 0038, 0040, 0043 (in part), 0044",
                      (adr / "0082-coordinator-is-the-default-engine.md").read_text())

    def test_fresh_guard_documented(self):
        self.assertIn("flowy-fresh-guard", feature_skill_text())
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

    def test_headless_run_wiring(self):
        runtime = (ROOT / "docs" / "runtime.md").read_text()
        self.assertIn("flowy-spawn --headless", runtime)
        self.assertNotIn("runs inline", runtime)

        feature_skill = feature_skill_text()
        step5 = feature_skill[feature_skill.index("## 5. Run the tasks"):feature_skill.index("## 6. Report")]
        for needle in ("flowy-spawn --headless", ".run/status", ".run/questions.md", "--resume"):
            self.assertIn(needle, step5)

        task_skill = (ROOT / "skills" / "flowy-task" / "SKILL.md").read_text()
        self.assertIn("flowy-spawn --headless", task_skill)
        self.assertNotIn("follows coordinator.md itself", task_skill)

        coord = (ROOT / "skills" / "flowy-task" / "coordinator.md").read_text()
        for needle in (".run/status", ".run/questions.md"):
            self.assertIn(needle, coord)


class AutomationDocsTests(unittest.TestCase):
    def automation_section(self):
        text = feature_skill_text()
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

    def test_skill_hands_over_after_plan_approval(self):
        text = feature_skill_text()
        plan = text[text.index("## 3. Plan"):text.index("## 4. Task files")]
        rule = plan[plan.index("7. Hand over after approval"):]
        for needle in ("3 or more tasks", "planning model", "Once per feature", "templated", "automation", "flowy resume",
                       "## Notes for the task files", "then stop (--plan-only)"):
            self.assertIn(needle, rule)
        self.assertIn("--role planner", rule)
        self.assertNotIn("--role orchestrator", rule)
        short = text[text.index("**Short context**"):text.index("Cost tracking for this session")]
        self.assertIn("--role orchestrator", short)
        self.assertNotIn("--role runner", text)
        self.assertIn("returned to planning: <event> <reason>", text)
        self.assertIn("Notes for the task files", text[text.index("## 4. Task files"):text.index("## 4b.")])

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

    def test_ws_lookup_prints_true(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = pathlib.Path(tmp)
            fh = base / "flowy"
            copy_tree(BIN, fh / "bin")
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

    def test_trust_page_says_not_implemented(self):
        text = self.page()
        head = "\n".join(text.splitlines()[:5])
        self.assertIn("not implemented", head.lower())
        self.assertIn("(adr/0026-agent-trust-boundaries-and-role-permissions.md)", head)
        self.assertTrue((TRUST.parent / "adr" / "0026-agent-trust-boundaries-and-role-permissions.md").exists())

    def test_trust_page_away_grant(self):
        text = self.page()
        self.assertIn("## Away grants", text)
        section = text.split("## Away grants", 1)[1].split("\n## ", 1)[0]
        self.assertIn("flowy away on", section)
        self.assertIn("(adr/0073-away-mode-grant.md)", section)
        self.assertTrue((TRUST.parent / "adr" / "0073-away-mode-grant.md").exists())


if __name__ == "__main__":
    unittest.main()
