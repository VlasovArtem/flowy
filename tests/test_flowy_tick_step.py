"""Tests for `flowy-tick-step`: script actions that write result files (event-driven coordinator, task 1).

Real processes and Git; the result mapping, red report, name and CI poll decisions are in
test_flowy_tick_step_unit."""
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

from tests.helpers import BIN, clone_fixture, copy_tree, ROOT
from tests.state_helper import write_state
from tests.test_flowy_task_worktree import BRANCH, HAS_YQ, Fixture, git, write_exec
from tests.tick_step_case import (load_step,
                                  AGENT_KINDS,
                                  STRIPPED,
                                  TEST_ONE,
                                  TEST_TWO,
                                  TEST_FILE,
                                  PLAN,
                                  FAKE_SCRIPT,
                                  FAKE_GH,
                                  check_entry,
                                  HEAD,
                                  OTHER_HEAD,
                                  OLD_LINK,
                                  NEW_LINK,
                                  EXTERNAL_LINK,
                                  ci_key,
                                  rerun_record, StepHelpers)

sys.path.insert(0, str(BIN))
import flowy_events  # noqa: E402
import flowy_flow  # noqa: E402
import flowy_tick_report  # noqa: E402


class StepTest(StepHelpers, Fixture, unittest.TestCase):
    """Boundary: the step CLI with real Git, flowy-task-step and a fake gh process.\n\n    The CI verdicts (red log tail, pending polls, flaky rerun) are unit tests (test_flowy_tick_step_unit)."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._template = cls("test_ci_green")
        cls._template.addCleanup = cls.addClassCleanup
        cls._template.make_fixture()
        # flowy-task-step reads 1_plan.md with it
        copy_tree(ROOT / "tui", cls._template.fh / "tui")

    def fresh(self):
        """A copy of the class fixture with its absolute paths repointed."""
        template = self._template
        base = pathlib.Path(tempfile.mkdtemp(prefix="flowy-tickstep-")).resolve()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        root = base / "root"
        clone_fixture(template.t, root)

        def moved(path):
            return root / path.relative_to(template.t)

        self.t = root
        for attr in ("origin", "repo", "fh", "ws_dir", "feature", "task", "worktree_path"):
            setattr(self, attr, moved(getattr(template, attr)))
        self.env = {k: v.replace(str(template.t), str(root)) for k, v in template.env.items()}

    def setUp(self):
        self.fresh()
        self.elsewhere = self.t / "elsewhere"
        self.elsewhere.mkdir()
        self.result_file = self.t / "result.json"
        for name in STRIPPED:
            self.env.pop(name, None)
        fakebin = self.t / "fakebin"
        write_exec(fakebin / "gh", FAKE_GH.format())
        self.env.update(PATH=f"{fakebin}{os.pathsep}{self.env['PATH']}", FLOWY_CI_INTERVAL="0.1")
        self.plan_file = self.task / "0_plan.md"
        self.plan_file.write_text(PLAN)

    # -- helpers
    def make_worktree(self):
        r = subprocess.run([str(self.fh / "bin" / "flowy-task-step"), "worktree", "--task-dir", str(self.task)],
                           cwd=self.elsewhere, env=self.env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.wt = self.worktree_path

    def commit_sources(self, *extra):
        for path in extra:
            (self.wt / path).write_text("extra\n")
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-q", "-m", "work")

    def command(self, kind, *args):
        return [str(self.fh / "bin" / "flowy-tick-step"), kind, "--task-dir", str(self.task), *args]

    def tick(self, kind, *args, env=None):
        self.result_file.unlink(missing_ok=True)
        return subprocess.run(self.command(kind, *args), cwd=self.elsewhere, capture_output=True, text=True,
                              env={**self.env, "FLOWY_RESULT": str(self.result_file), **(env or {})}, timeout=120)

    def fake_scripts(self):
        for name, prefix in (("flowy-task-step", ""), ("flowy-run", "run:")):
            write_exec(self.fh / "bin" / name, FAKE_SCRIPT.format(prefix=prefix))

    # -- CI
    def ci_setup(self, checks):
        self.make_worktree()
        self.state("task", "3", "pr=7")
        (self.t / "checks.json").write_text(json.dumps(checks))

    # -- the CLI
    def test_every_script_kind_has_a_step(self):
        kinds = set(flowy_flow.RESULTS) - AGENT_KINDS
        self.assertTrue(kinds)
        for kind in sorted(kinds):
            with self.subTest(kind):
                r = self.tick(kind, "--help")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn("invalid choice", self.tick(kind).stderr)
        for kind in ("bogus", "implement"):
            with self.subTest(kind):
                r = self.tick(kind)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(kind, r.stderr)
                self.assertFalse(self.result_file.exists())

    # -- commit and ship on real git
    def test_commit_repeated(self):
        self.make_worktree()
        self.write_sources()
        before = git(self.wt, "rev-list", "--count", "HEAD").stdout
        self.assertEqual(self.result("commit")[0], "committed")
        self.assertEqual(self.result("commit")[0], "committed")
        after = git(self.wt, "rev-list", "--count", "HEAD").stdout
        self.assertEqual(int(after), int(before) + 1)
        subject = git(self.wt, "log", "-1", "--format=%s").stdout
        self.assertIn("feat", subject)
        self.assertIn("demo", subject)
        self.assertIn("Demo step", subject)
        self.set_task(flow={"attempt": 0, "step": "commit", "open": [], "round": 1})
        (self.wt / "src" / "app.py").write_text("X = 2\n")
        self.assertEqual(self.result("commit")[0], "committed")
        self.assertIn("apply review fixes", git(self.wt, "log", "-1", "--format=%s").stdout)
        (self.wt / "src" / "app.py").write_text("X = 3\n")
        self.assertEqual(self.result("commit-tests")[0], "committed")
        subject = git(self.wt, "log", "-1", "--format=%s").stdout
        self.assertTrue(subject.startswith("test"), subject)
        self.assertIn("add tests for Demo step", subject)
        self.set_task(flow={"attempt": 4, "step": "commit", "open": [], "pr_round": {"round": 1, "only": []}})
        (self.wt / "src" / "app.py").write_text("X = 4\n")
        count = int(git(self.wt, "rev-list", "--count", "HEAD").stdout)
        self.assertEqual(self.result("commit")[0], "committed")
        subject = git(self.wt, "log", "-1", "--format=%s").stdout
        self.assertTrue(subject.startswith("fix"), subject)
        self.assertIn("address review comments (round 1)", subject)
        self.assertEqual(int(git(self.wt, "rev-list", "--count", "HEAD").stdout), count + 1)
        self.assertEqual(self.result("commit")[0], "committed")  # nothing changed: no second commit
        self.assertEqual(int(git(self.wt, "rev-list", "--count", "HEAD").stdout), count + 1)

    def test_ship_repeated(self):
        self.make_worktree()
        self.write_sources()
        self.commit_sources()
        for _ in range(2):
            kind, data = self.result("ship")
            self.assertEqual((kind, int(data["pr"])), ("shipped", 7))
        self.assertEqual(len(self.lines("created")), 1)
        self.assertEqual(git(self.origin, "rev-parse", BRANCH).stdout, git(self.wt, "rev-parse", "HEAD").stdout)
        self.set_task(pr="7", flow={"attempt": 4, "step": "ship", "open": [], "pr": 7,
                                    "pr_round": {"round": 1, "only": []}})
        (self.wt / "src" / "app.py").write_text("X = 5\n")
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-q", "-m", "round fix")
        kind, data = self.result("ship")
        self.assertEqual((kind, int(data["pr"])), ("shipped", 7))
        calls = [json.loads(line) for line in self.lines("gh.log")]
        self.assertFalse([c for c in calls if c[:2] in (["pr", "edit"], ["pr", "ready"])], calls)
        self.assertEqual(len(self.lines("created")), 1)
        self.assertEqual(git(self.origin, "rev-parse", BRANCH).stdout, git(self.wt, "rev-parse", "HEAD").stdout)

    def test_merge_base_conflicted_then_concluded(self):
        self.make_worktree()
        git(self.wt, "config", "user.name", "T")
        git(self.wt, "config", "user.email", "t@example.com")
        (self.wt / "a.txt").write_text("task\n")
        git(self.wt, "commit", "-qam", "task change")
        # the base changes the same line and adds another file
        (self.repo / "a.txt").write_text("base\n")
        (self.repo / "b.txt").write_text("from base\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "base change")
        git(self.repo, "push", "-q", "origin", "main")
        (self.wt / "scratch.txt").write_text("not part of the merge\n")
        before = git(self.origin, "rev-parse", "--verify", "--quiet", BRANCH, check=False).stdout
        head = git(self.wt, "rev-parse", "HEAD").stdout

        kind, data = self.result("merge-base")
        self.assertEqual(kind, "merge-conflicted", data)
        self.assertEqual(data["files"], ["a.txt"])
        self.assertIn("a.txt", data["text"])
        merging = git(self.wt, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False)
        self.assertEqual(merging.returncode, 0, "the merge stays open for the agent")
        self.assertIn("<<<<<<<", (self.wt / "a.txt").read_text())
        self.assertEqual(git(self.wt, "rev-parse", "HEAD").stdout, head)

        (self.wt / "a.txt").write_text("base and task\n")
        kind, data = self.result("merge-base", "--conclude")
        self.assertEqual(kind, "base-merged", data)
        self.assertEqual(data["text"], "conflict: main merged after resolution")
        parents = git(self.wt, "rev-list", "--parents", "-n", "1", "HEAD").stdout.split()
        self.assertEqual(len(parents), 3, "HEAD is a merge commit")
        self.assertEqual((self.wt / "b.txt").read_text(), "from base\n")
        self.assertEqual(git(self.wt, "ls-files", "scratch.txt").stdout, "")  # the untracked file is not committed
        self.assertTrue((self.wt / "scratch.txt").exists())
        self.assertEqual(git(self.wt, "status", "--porcelain", "--untracked-files=no").stdout, "")
        self.assertNotEqual(git(self.wt, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode, 0)
        after = git(self.origin, "rev-parse", "--verify", "--quiet", BRANCH, check=False).stdout
        self.assertEqual(after, before, "nothing is pushed by the merge")

    def conflict_two_files(self, names=("a.txt", "b.txt")):
        self.make_worktree()
        git(self.wt, "config", "user.name", "T")
        git(self.wt, "config", "user.email", "t@example.com")
        for n in names:
            (self.wt / n).write_text("task\n")
        git(self.wt, "add", "-A")
        git(self.wt, "commit", "-qm", "task change")
        for n in names:
            (self.repo / n).write_text("base\n")
        git(self.repo, "add", "-A")
        git(self.repo, "commit", "-qm", "base change")
        git(self.repo, "push", "-q", "origin", "main")
        return names

    def test_merge_base_conclude_checks_what_is_committed(self):
        with self.subTest("a staged file with markers does not hide the conflict; a staged stray blocks"):
            names = self.conflict_two_files(("caf\u00e9.txt", "b.txt"))
            kind, data = self.result("merge-base")
            self.assertEqual((kind, data["files"]), ("merge-conflicted", sorted(names)), data)  # a non-ASCII path too
            git(self.wt, "add", "b.txt")  # staged with its markers
            (self.wt / names[0]).write_text("both\n")
            kind, data = self.result("merge-base", "--conclude")
            self.assertEqual((kind, data.get("cause")), ("blocked", "conflict"), data)
            self.assertIn("b.txt", data["text"])
            self.assertNotEqual(git(self.wt, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode, 0)
        with self.subTest("a separator left is a marker; a stray staged file is not committed"):
            git(self.wt, "reset", "-q", "--hard")
            kind, data = self.result("merge-base")
            self.assertEqual(kind, "merge-conflicted", data)
            (self.wt / "b.txt").write_text("both\n")
            (self.wt / names[0]).write_text("x\n=======\ny\n")
            kind, data = self.result("merge-base", "--conclude")
            self.assertEqual(kind, "blocked", data)
            self.assertIn(names[0], data["text"])
            kind, data = self.result("merge-base")
            self.assertEqual(kind, "merge-conflicted", data)
            (self.wt / "b.txt").write_text("both\n")
            (self.wt / names[0]).write_text("both\n")
            (self.wt / "scratch.txt").write_text("stray\n")
            git(self.wt, "add", "scratch.txt")
            head = git(self.wt, "rev-parse", "HEAD").stdout
            kind, data = self.result("merge-base", "--conclude")
            self.assertEqual(kind, "blocked", data)
            self.assertIn("scratch.txt", data["text"])
            self.assertEqual(git(self.wt, "rev-parse", "HEAD").stdout, head)  # nothing was committed

    def test_merge_base_leaves_a_foreign_merge_alone(self):
        self.conflict_two_files()
        git(self.wt, "checkout", "-q", "-b", "other", "HEAD~1")
        (self.wt / "a.txt").write_text("other\n")
        git(self.wt, "commit", "-qam", "other")
        git(self.wt, "checkout", "-q", BRANCH)
        git(self.wt, "merge", "--no-commit", "other", check=False)
        self.assertEqual(git(self.wt, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode, 0)
        (self.task / ".run").mkdir(exist_ok=True)
        (self.task / ".run" / "merge-base.json").write_text(json.dumps(
            {"base": "main", "head": "0" * 40, "theirs": "1" * 40, "files": ["a.txt"]}))
        kind, data = self.result("merge-base", "--conclude")
        self.assertEqual((kind, data.get("cause")), ("blocked", "conflict"), data)
        self.assertEqual(git(self.wt, "rev-parse", "-q", "--verify", "MERGE_HEAD", check=False).returncode, 0)

    def test_ci_green(self):
        self.ci_setup([check_entry("lint-job", "pass"), check_entry("unit-job", "pass")])
        self.assertEqual(self.result("ci")[0], "ci-passed")

    def test_final_ok(self):
        self.final_setup()
        self.set_task(pr="7")
        self.assertEqual(self.result("final"), ("final-checked", {"ok": True}))
        result = (self.task / "result.md").read_text()
        self.assertIn("Status: DONE", result)
        self.assertIn("PR: #", result.replace("\u200b", ""))

    def test_final_resets_approved(self):
        self.final_setup()
        self.set_task(pr="7", flow={"attempt": 4, "step": "final", "open": [], "pr": 7,
                                    "pr_round": {"round": 1, "only": []}})
        replies = self.task / "pr" / "replies.json"
        replies.parent.mkdir(exist_ok=True)
        replies.write_text(json.dumps([{"id": "t1", "kind": "thread", "reply_to": 5, "body": "done", "approved": True},
                                       {"id": "t2", "kind": "comment", "body": "", "approved": True}]))
        (self.wt / "stray_file.txt").write_text("left by the fixer\n")
        kind, data = self.result("final")
        self.assertEqual(kind, "blocked")
        self.assertIn("stray_file.txt", data["text"])
        self.assertTrue(all(r["approved"] for r in json.loads(replies.read_text())), "blocked: replies untouched")
        (self.wt / "stray_file.txt").unlink()
        kind, data = self.result("final")  # the fixer left no round file
        self.assertEqual(kind, "blocked")
        self.assertIn("round-1.md", data["text"])
        self.assertTrue(all(r["approved"] for r in json.loads(replies.read_text())), "blocked: replies untouched")
        (self.task / "pr" / "round-1.md").write_text("what the round did\n")
        self.assertEqual(self.result("final"), ("final-checked", {"ok": True}))
        rows = json.loads(replies.read_text())
        self.assertEqual([r["id"] for r in rows], ["t1", "t2"])
        self.assertEqual([r["approved"] for r in rows], [False, False])
        self.assertEqual(rows[0]["body"], "done")

    def test_final_out_of_plan(self):
        self.final_setup("extra_file.txt")
        kind, data = self.result("final")
        self.assertEqual((kind, data["cause"]), ("blocked", "scope"))
        self.assertIn("extra_file.txt", data["text"])

    def test_final_missing_ac(self):
        self.final_setup(plan=PLAN.replace("AC-1, AC-2.", "AC-1, AC-2, AC-3."))
        kind, data = self.result("final")
        self.assertEqual((kind, data["cause"]), ("blocked", "metadata"))
        self.assertIn("AC-3", data["text"])
        self.assertNotIn("AC-1", data["text"])

    def test_missing_test_and_changed_plan(self):
        self.make_worktree()
        self.write_sources(TEST_FILE.replace("def test_two", "def other"))
        with self.subTest("red names the missing test"):
            kind, data = self.result("red")
            self.assertEqual(kind, "red-invalid")
            self.assertIn("test_two", data["reason"])
            self.assertNotIn("test_one", data["reason"])
        with self.subTest("final sees the AC without its test"):
            self.commit_sources()
            kind, data = self.result("final")
            self.assertEqual((kind, data["cause"]), ("blocked", "metadata"))
            self.assertIn("AC-2", data["text"])
        self.set_task(plan_hash=hashlib.sha256(self.plan_file.read_bytes()).hexdigest())
        self.plan_file.write_text(PLAN + "\nedited after the start\n")
        (self.wt / "src" / "app.py").write_text("X = 2\n")
        head = git(self.wt, "rev-parse", "HEAD").stdout
        for step in ("commit", "ship", "final"):
            with self.subTest(step):
                kind, data = self.result(step)
                self.assertEqual((kind, data["cause"]), ("blocked", "scope"))
        self.assertEqual(git(self.wt, "rev-parse", "HEAD").stdout, head)
        self.assertEqual(self.lines("created"), [])

    def test_report_files_and_draft_pr(self):
        self.make_worktree()
        self.write_sources()
        self.commit_sources()
        self.review_history()
        self.assertEqual(self.result("ship")[0], "shipped")
        result = (self.task / "result.md").read_text()
        for expected in ("Demo step", "AC-1", "AC-2", TEST_ONE, TEST_TWO, BRANCH):
            self.assertIn(expected, result)
        review = (self.task / "review.md").read_text()
        self.assertIn("R-3", review)
        create = [a for a in map(json.loads, self.lines("gh.log")) if a[:2] == ["pr", "create"]]
        self.assertEqual(len(create), 1)
        self.assertIn("--draft", create[0])
        self.assertIn("PR: https://github.com/o/r/pull/7 (draft)", result)
        self.assertNotIn("Status: DONE", result)
        self.assertIn("Demo step", create[0][create[0].index("--title") + 1])
        body = (self.t / "pr-body").read_text()
        for expected in ("AC-1", "AC-2", "R-3"):
            self.assertIn(expected, body)
        self.assertRegex(body, r"(?i)validation")
        self.assertRegex(body, r"(?i)review")

    def test_review_report_and_body_safety(self):
        self.make_worktree()
        self.write_sources()
        self.commit_sources()
        self.review_history()
        (self.feature / "findings.jsonl").write_text("\n[1]\n{truncated\n")
        for _ in range(2):
            self.assertEqual(self.result("ship")[0], "shipped")
        review = (self.task / "review.md").read_text()
        for finding in ("R-2", "R-3"):
            self.assertIn(finding, review)
        self.assertNotIn("OTHER-TASK", review)
        rows = self.ledger()
        self.assertEqual(len(rows), 2, rows)
        by_id = {r["note"].split()[0]: r for r in rows}
        self.assertEqual(by_id["R-2"]["status"], "rejected")
        self.assertEqual(by_id["R-3"]["status"], "accepted")
        for row in rows:
            self.assertEqual((str(row["task"]), row["stage"]), ("3", "review"))
            self.assertEqual(row["reviewer"], "security")
        self.assert_inert((self.t / "pr-body").read_text())
        self.assertFalse((self.feature / "cost.md").exists())
        ledger = self.feature / "findings.jsonl"  # flowy-cost.py does not take the broken lines
        ledger.write_text("".join(json.dumps(row) + "\n" for row in self.ledger()))
        r = self.tick("final")
        self.assertEqual(r.stdout.strip(), "final-checked", r.stderr)
        self.assertNotIn("warning", r.stderr)
        self.assertTrue((self.feature / "cost.md").exists())

    def test_commit_type_and_ticket(self):
        self.plan_file.write_text(PLAN.replace("type: feat\n", "").replace("Demo step", "Fix login bug"))
        self.make_worktree()
        (self.feature / "1_plan.md").write_text("---\ntype: bugfix\n---\n")
        self.write_sources()
        self.assertEqual(self.result("commit")[0], "committed")
        self.assertEqual(self.commit_subject(), "fix(demo): demo | Fix login bug")
        with self.subTest("the task issue"):
            self.set_task(issue="12")
            (self.wt / "src" / "app.py").write_text("X = 2\n")
            self.result("commit")
            self.assertEqual(self.commit_subject(), "fix(demo): #12 | Fix login bug")
        with self.subTest("the feature ticket, also in the PR title"):
            state = self.state_file()
            state["ticket"] = "#387"
            write_state(self.feature, state, home=self.t)
            (self.wt / "src" / "app.py").write_text("X = 3\n")
            self.result("commit")
            self.assertEqual(self.commit_subject(), "fix(demo): #387 | Fix login bug")
            title, _ = flowy_tick_report.write_reports(self.task, {})
            self.assertEqual(title, "fix(demo): #387 | Fix login bug")

    def test_status_and_disputed(self):
        confirmed = {"verdict": "CONFIRMED", "path": "a.py:1"}
        self.assertEqual(flowy_tick_report.status(confirmed, {"proof": "a.py:2"}), "accepted")
        self.assertEqual(flowy_tick_report.status({"verdict": "UNSETTLED"}, {"proof": "a.py:2"}), "rejected")
        findings = [{"id": "SETTLED", "severity": "major", "protected": True},
                    {"id": "NO-PATH", "severity": "major"}]
        events = [("review-done", {"findings": findings}),
                  ("verified", {"verdicts": [dict(confirmed, id="SETTLED"), {"id": "NO-PATH", "verdict": "CONFIRMED"}]})]
        (self.feature / "events.jsonl").write_text("".join(
            json.dumps({"task": "3", "type": kind, "data": data}) + "\n" for kind, data in events))
        _, body = flowy_tick_report.write_reports(
            self.task, {"resolutions": [{"id": i, "proof": "a.py:2"} for i in ("SETTLED", "NO-PATH")]})
        disputed = pathlib.Path(body).read_text().split("Disputed findings settled by the fixer:")[1]
        self.assertIn("NO-PATH", disputed)
        self.assertNotIn("SETTLED", disputed)

    def test_minor_follow_ups(self):
        findings = [{"id": "MAJOR", "severity": "major", "text": "major text"},
                    {"id": "DONE", "severity": "minor", "text": "done text"},
                    {"id": "OPEN", "severity": "minor", "file": "a.py", "line": 7, "text": "Closes #1 @x open text"}]
        events = [("review-done", {"findings": findings}),
                  ("verified", {"verdicts": [{"id": "MAJOR", "verdict": "CONFIRMED", "path": "a.py:1"}]}),
                  ("fixed", {"unresolved": [], "minors_fixed": ["DONE", "MAJOR", "UNKNOWN", {}]}),
                  ("fixed", {"unresolved": [], "minors_fixed": "OPEN"})]
        (self.feature / "events.jsonl").write_text("".join(
            json.dumps({"task": "3", "type": kind, "data": data}) + "\n" for kind, data in events))
        _, body = flowy_tick_report.write_reports(self.task, {})
        for path in (pathlib.Path(body), self.task / "result.md"):
            with self.subTest(path.name):
                text = path.read_text()
                self.assertIn("Accepted: 2. Rejected: 0. Dropped: 0. Minor follow-ups: 1.", text)
                self.assertIn("OPEN a.py:7", text)
                self.assertIn("open text", text)
                self.assertNotIn("done text", text)
                self.assertNotIn("Disputed", text)
                self.assert_inert(text)
        self.assertRegex((self.task / "review.md").read_text(), r"\| OPEN \| minor \|.*\| follow-up \|")
        self.assertEqual({r["note"].split()[0]: r["status"] for r in self.ledger()},
                         {"MAJOR": "accepted", "DONE": "accepted", "OPEN": "dropped"})

    # -- the launcher's environment
    def test_children_env(self):
        real = self.fh / "bin" / "flowy-task-step"
        real.rename(real.with_name("flowy-task-step.real"))
        write_exec(real, f"""#!/usr/bin/env python3
import json, os, sys
with open({str(self.t / "env.log")!r}, "a") as f:
    f.write(json.dumps([sys.argv[1], [n for n in {STRIPPED!r} if n in os.environ]]) + "\\n")
os.execv({str(real) + ".real"!r}, [{str(real) + ".real"!r}, *sys.argv[1:]])
""")
        launcher = {"FLOWY_AGENT_SESSION": "agent-1", "AGTERM_SESSION_ID": "session-1", "FLOWY_STATE_HOOK": "off"}
        self.assertEqual(self.result("branch", env=launcher)[0], "branch-ready")
        calls = [json.loads(l) for l in self.lines("env.log")]
        self.assertEqual([c[0] for c in calls], ["worktree", "branch"])
        self.assertEqual([c[1] for c in calls], [[], []])
        task = self.task_state()
        self.assertEqual(task["stage"], "implementation")
        self.assertEqual(task["worktree"], str(self.worktree_path))
        self.assertFalse(task.get("session"))
        self.assertEqual(git(self.repo, "symbolic-ref", "HEAD").stdout.strip(), "refs/heads/main")

    def test_script_output_reaches_result(self):
        """Boundary: the step CLI runs flowy-task-step and flowy-run as processes and reads their output."""
        self.make_worktree()
        self.write_sources()
        self.fake_scripts()
        self.script(red=("RED-INVALID build\nbuild: app.py:3 undefined\nlog /p/red.log", 1),
                    run_lint=("FAIL: lint (exit 1, 2s) full log: /p/lint.log\nx.py:1:1: bad", 1))
        kind, data = self.result("red")
        self.assertEqual(kind, "red-invalid")
        self.assertIn("undefined", data["reason"])
        self.assert_worktree_repo("red")
        kind, data = self.result("check", "--name", "lint")
        self.assertEqual((kind, data["failed"]), ("checks-failed", ["lint"]))
        self.assertEqual(self.calls("run:lint")[0]["cwd"], str(self.wt))


if __name__ == "__main__":
    unittest.main()
