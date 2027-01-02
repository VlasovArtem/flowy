"""bin/flowy-feature-pr: open or reuse the draft feature PR (subprocess, fake gh, bare-repo origin)."""
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest

from tests.helpers import BIN, copy_tree, write_exec
from tests.state_helper import read_state, write_state

# data-driven from gh.json: {"view": {n: state}, "list": [n], "fail_create": count, "fail_edit": count,
# "fail_ready": count,
# "draft": bool, "next": n}; every call is logged to gh.log, the body of each `pr create` / `pr edit`
# is kept in body.md
FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE_DIR"]
args = sys.argv[1:]
with open(os.path.join(d, "gh.log"), "a") as f:
    f.write(json.dumps(args) + "\\n")
path = os.path.join(d, "gh.json")
cfg = json.load(open(path))
def keep_body():
    with open(args[args.index("--body-file") + 1]) as src, open(os.path.join(d, "body.md"), "w") as dst:
        dst.write(src.read())

def fail(key, message):
    if cfg[key]:
        cfg[key] -= 1
        with open(path, "w") as f:
            json.dump(cfg, f)
        print(message, file=sys.stderr)
        sys.exit(1)

if args[:2] == ["pr", "view"]:
    state = cfg["view"].get(args[2])
    if state is None and int(args[2]) in cfg["list"] + [cfg["next"]]:
        state = "OPEN"
    if state is None:
        sys.exit("not found")
    print(json.dumps({"state": state, "headRefOid": cfg["head"], "isDraft": cfg["draft"],
                      "body": cfg.get("body", "")}))
elif args[:2] == ["pr", "list"]:
    print(json.dumps([{"number": n, "isCrossRepository": n in cfg["forks"], "isDraft": cfg["draft"]}
                      for n in cfg["list"]]))
elif args[:2] == ["pr", "create"]:
    keep_body()
    fail("fail_create", cfg["create_error"])
    print("https://github.com/o/r/pull/%d" % cfg["next"])
elif args[:2] == ["pr", "edit"]:
    keep_body()
    if cfg.get("merge_all_on_edit"):
        st = json.load(open(cfg["merge_all_on_edit"]))
        for t in st["tasks"].values():
            t["stage"] = "merged"
        json.dump(st, open(cfg["merge_all_on_edit"], "w"))
    fail("fail_edit", "pull request edit failed: boom")
elif args[:2] == ["pr", "ready"]:
    fail("fail_ready", "pull request ready failed: boom")
elif args[0] == "api":
    fail("fail_api", "api failed: boom")
else:
    sys.exit(1)
"""


from tests.helpers import BIN as _BIN  # noqa: E402
import sys as _sys  # noqa: E402

_sys.path.insert(0, str(_BIN))
from flowy_feature_pr_state import needs_run  # noqa: E402


class FeaturePrFixture:
    """A copied engine with a workspace, a fake gh and a repo with a bare origin."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name).resolve()
        # a registered workspace of a copied engine, so the shared gh runner resolves the owner
        home = self.root / "flowyhome"
        copy_tree(BIN, home / "bin")
        self.script = str(home / "bin" / "flowy-feature-pr")
        self.fake = self.root / "fake"
        self.fake.mkdir()
        gh = self.fake / "gh"
        write_exec(gh, FAKE_GH)
        (self.fake / "flowy").symlink_to(home / "bin" / "flowy")
        self.gh()

        self.origin = self.root / "origin.git"
        self.repo = self.root / "repo"
        self.git(self.root, "init", "-q", "--bare", "-b", "main", str(self.origin))
        self.git(self.root, "init", "-q", "-b", "main", str(self.repo))
        self.git(self.repo, "remote", "add", "origin", str(self.origin))
        self.git(self.repo, "-c", "user.name=t", "-c", "user.email=t@e.x", "commit", "-q", "--allow-empty", "-m", "i")
        self.git(self.repo, "push", "-q", "origin", "main")

        ws = home / "workspaces" / "ws"
        self.fdir = ws / "features" / "f"
        self.fdir.mkdir(parents=True)
        (ws / "flowy.yaml").write_text(f"repo: {self.repo}\nengine: model\ngithub:\n  repo: o/r\ngit:\n  base: main\n")

    # helpers
    def git(self, cwd, *args):
        env = dict(os.environ, HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1")
        subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, timeout=30)

    def push_branch(self):
        self.git(self.repo, "push", "-q", "origin", "main:refs/heads/epic/f")

    def gh(self, view=None, found=(), fail_create=0, number=42, head="", forks=(), draft=True, fail_edit=0, fail_ready=0,
           fail_api=0, create_error="pull request create failed: boom", body=""):
        cfg = {"view": view or {}, "list": list(found), "fail_create": fail_create, "next": number, "head": head,
               "forks": list(forks), "draft": draft, "fail_edit": fail_edit, "fail_ready": fail_ready,
               "fail_api": fail_api, "create_error": create_error, "body": body}
        (self.fake / "gh.json").write_text(json.dumps(cfg))

    def tasks(self):
        return {"1": {"stage": "merged", "issue": 11}, "2": {"stage": "merged", "issue": 12}}

    def write_state(self, tasks=None, drop=(), **fields):
        st = {"feature": "f", "title": "Feature F", "stage": "release-ready", "repo": str(self.repo),
              "github_repo": "o/r", "branch": "epic/f", "issue": 10, "needs": [],
              "tasks": tasks or self.tasks()}
        st.update(fields)
        for k in drop:
            del st[k]
        write_state(self.fdir, st)

    def state(self):
        return read_state(self.fdir)

    def env(self, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GH_", "GIT_", "FLOWY_", "FAKE_"))}
        env.update(PATH=f"{self.fake}{os.pathsep}{env['PATH']}", HOME=str(self.root), FAKE_DIR=str(self.fake),
                   FLOWY_NOTIFY="off", GIT_CONFIG_NOSYSTEM="1")
        env.update(extra)
        return env

    def run_pr(self):
        return subprocess.run([self.script, str(self.fdir)], cwd=self.root, env=self.env(), capture_output=True,
                              text=True, timeout=60)

    def calls(self, sub=None):
        p = self.fake / "gh.log"
        calls = [json.loads(line) for line in p.read_text().splitlines()] if p.exists() else []
        return [c for c in calls if sub is None or c[:2] == ["pr", sub]]

    def body_lines(self):
        return [l for l in (self.fake / "body.md").read_text().splitlines() if l.strip()]

    def assert_ok(self, r):
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def assert_failed(self, r):
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("FEATURE-PR-FAILED", r.stdout)

    def assert_skipped(self, r):
        self.assert_ok(r)
        self.assertIn("FEATURE-PR-SKIP", r.stdout)

    def head_sha(self):
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, check=True, capture_output=True,
                              text=True, timeout=30).stdout.strip()


@unittest.skipUnless(shutil.which("yq"), "yq is required")
class FeaturePrTest(FeaturePrFixture, unittest.TestCase):
    PART_OF_BODY = "Part of #10\n- [x] #11\n- [x] #12\n- [ ] #13\n"

    def partly_merged(self, merged=1):
        return {str(n): {"stage": "merged" if n <= merged else "pr-review", "issue": 10 + n} for n in (1, 2, 3)}

    def assert_readied(self, number, issues="10,11,12"):
        [edit] = self.calls("edit")
        self.assertEqual(edit[2], str(number))
        self.assertEqual(edit[edit.index("-R") + 1], "o/r")
        [ready] = self.calls("ready")
        self.assertEqual(ready[2], str(number))
        self.assertNotIn("--undo", ready)
        self.assertEqual(self.state().get("pr_issues"), issues)

    # tests
    def test_opens_draft_pr_and_records_number(self):
        self.push_branch()
        self.write_state()
        r = self.run_pr()
        self.assert_ok(r)
        self.assertIn("FEATURE-PR-OK #42", r.stdout)
        [create] = self.calls("create")
        self.assertIn("--draft", create)
        for flag, value in (("-R", "o/r"), ("--base", "main"), ("--head", "epic/f"), ("--title", "f")):
            self.assertEqual(create[create.index(flag) + 1], value, flag)
        st = self.state()
        self.assertEqual(st["pr"], 42)
        self.assertEqual(st["stage"], "release-ready")
        self.assert_readied(42)

    def test_body_closes_parent_and_open_task_issues(self):
        self.push_branch()
        self.write_state(dict(self.tasks(), **{"3": {"stage": "closed", "issue": 13}}))
        self.assert_ok(self.run_pr())
        self.assertEqual(self.body_lines(), ["Closes #10", "Closes #11", "Closes #12"])
        # one of two tasks merged: Part of, a checklist, no Closes
        (self.fake / "body.md").unlink()
        self.state_path_reset()
        self.write_state({"1": {"stage": "merged", "issue": 11}, "2": {"stage": "pr-review", "issue": 12}},
                         stage="in-progress")
        self.gh()
        self.assert_ok(self.run_pr())
        self.assertEqual(self.body_lines(), ["Part of #10", "- [x] #11", "- [ ] #12"])
        self.assertNotIn("Closes", (self.fake / "body.md").read_text())

    def test_body_names_ai_plan_approver(self):
        self.push_branch()
        self.write_state(plan_approval={"need": "approve-plan", "answer": "approved by claude-opus-5-5",
                                        "ts": "2026-01-01T00:00:00Z", "approver": "claude-opus-5-5"})
        self.assert_ok(self.run_pr())
        self.assertEqual(self.body_lines(), ["Closes #10", "Closes #11", "Closes #12",
                                             "Plan approved by claude-opus-5-5, not by a human"])

    def state_path_reset(self):
        (self.fdir / "state.json").unlink()
        (self.fake / "gh.log").unlink(missing_ok=True)

    def test_no_parent_issue_body(self):
        self.push_branch()
        self.write_state(drop=("issue",))
        self.assert_ok(self.run_pr())
        self.assertEqual(self.body_lines(), ["Closes #11", "Closes #12"])

    def test_reuses_recorded_pr(self):
        self.push_branch()
        self.gh(view={"7": "OPEN"})
        self.write_state(pr=7)
        r = self.run_pr()
        self.assert_ok(r)
        self.assertIn("FEATURE-PR-OK #7", r.stdout)
        self.assertEqual(self.calls("create"), [])
        self.assertEqual(self.state()["pr"], 7)
        self.assert_readied(7)

    def test_reuses_merged_pr_after_branch_deleted(self):
        self.gh(view={"7": "MERGED"}, head=self.head_sha())
        self.write_state(pr=7)
        r = self.run_pr()
        self.assert_ok(r)
        self.assertIn("FEATURE-PR-OK #7", r.stdout)
        self.assertEqual(self.calls("create"), [])
        self.assertEqual(self.state().get("pr_issues"), "10,11,12")

    def test_reuses_merged_pr_when_branch_unchanged(self):
        self.push_branch()
        self.gh(view={"7": "MERGED"}, head=self.head_sha())
        self.write_state(pr=7)
        r = self.run_pr()
        self.assert_ok(r)
        self.assertIn("FEATURE-PR-OK #7", r.stdout)
        self.assertEqual(self.calls("create"), [])
        self.assertEqual(self.calls("edit") + self.calls("ready"), [])
        self.assertEqual(self.state().get("pr_issues"), "10,11,12")

    def test_merged_pr_with_new_commits_opens_a_new_one(self):
        old = self.head_sha()
        self.git(self.repo, "-c", "user.name=t", "-c", "user.email=t@e.x", "commit", "-q", "--allow-empty", "-m", "l")
        self.push_branch()
        self.gh(view={"7": "MERGED"}, head=old)
        self.write_state(pr=7, pr_issues="10,11")
        r = self.run_pr()
        self.assert_ok(r)
        self.assertEqual(len(self.calls("create")), 1)
        self.assertEqual(self.state()["pr"], 42)
        self.assert_readied(42)

    def test_ignores_fork_pr_found_by_head(self):
        self.push_branch()
        self.gh(found=[9], forks=[9])
        self.write_state()
        self.assert_ok(self.run_pr())
        self.assertEqual(len(self.calls("create")), 1)
        self.assertEqual(self.state()["pr"], 42)

    def test_unset_git_base_reported(self):
        self.push_branch()
        (self.fdir.parent.parent / "flowy.yaml").write_text(f"repo: {self.repo}\nengine: model\ngithub:\n  repo: o/r\n")
        self.write_state()
        r = self.run_pr()
        self.assert_failed(r)
        self.assertIn("git.base is not set", r.stdout)

    def test_git_base_lookup_error_reported(self):
        self.push_branch()
        write_exec(self.root / "flowyhome" / "bin" / "flowy", "#!/bin/sh\necho 'flowy: boom' >&2\nexit 1\n")
        self.write_state()
        r = self.run_pr()
        self.assert_failed(r)
        self.assertIn("flowy: boom", r.stdout)
        self.assertNotIn("not set", r.stdout)

    def test_closed_recorded_pr_opens_a_new_one(self):
        self.push_branch()
        self.gh(view={"7": "CLOSED"})
        self.write_state(pr=7)
        r = self.run_pr()
        self.assert_ok(r)
        self.assertEqual(len(self.calls("create")), 1)
        self.assertEqual(self.state()["pr"], 42)

    def test_reuses_open_pr_found_by_head(self):
        self.push_branch()
        self.gh(found=[9])
        self.write_state()
        r = self.run_pr()
        self.assert_ok(r)
        self.assertIn("FEATURE-PR-OK #9", r.stdout)
        [lookup] = self.calls("list")
        self.assertEqual(lookup[lookup.index("--head") + 1], "epic/f")
        self.assertEqual(self.calls("create"), [])
        self.assertEqual(self.state()["pr"], 9)
        self.assert_readied(9)

    def test_create_failure_keeps_stage_and_rerun_retries(self):
        self.push_branch()
        self.gh(fail_create=1)
        self.write_state()
        r = self.run_pr()
        self.assert_failed(r)
        self.assertIn("boom", r.stdout)
        st = self.state()
        self.assertNotIn("pr", st)
        self.assertEqual(st["stage"], "release-ready")
        r = self.run_pr()
        self.assert_ok(r)
        self.assertEqual(self.state()["pr"], 42)

    def test_deleted_feature_branch_fails(self):
        self.write_state()
        r = self.run_pr()
        self.assert_failed(r)
        self.assertIn("epic/f", r.stdout)
        self.assertEqual(self.calls("create"), [])
        self.assertEqual(self.state()["stage"], "release-ready")

    def test_first_merge_opens_draft(self):
        self.push_branch()
        self.write_state(self.partly_merged(), stage="in-progress")
        r = self.run_pr()
        self.assert_ok(r)
        self.assertIn("FEATURE-PR-OK #42", r.stdout)
        self.assertTrue(r.stdout.strip().endswith("draft"), r.stdout)
        [create] = self.calls("create")
        self.assertIn("--draft", create)
        self.assertEqual(self.body_lines(), ["Part of #10", "- [x] #11", "- [ ] #12", "- [ ] #13"])
        self.assertEqual(self.calls("ready"), [])
        st = self.state()
        self.assertEqual(st["pr"], 42)
        self.assertNotIn("pr_issues", st)

    def test_no_merged_task_skips(self):
        self.push_branch()
        self.write_state(self.partly_merged(0), stage="in-progress")
        self.assert_skipped(self.run_pr())
        self.assertEqual(self.calls("create"), [])
        self.assertNotIn("pr", self.state())

    def test_no_commits_between_skips(self):
        self.push_branch()
        self.gh(fail_create=1, create_error="GraphQL: No commits between main and epic/f (createPullRequest)")
        self.write_state(self.partly_merged(), stage="in-progress")
        self.assert_skipped(self.run_pr())
        self.assertEqual(len(self.calls("create")), 1)
        self.assertNotIn("pr", self.state())

    def test_open_pr_with_unmerged_tasks_unchanged(self):
        self.push_branch()
        self.gh(view={"7": "OPEN"}, body=self.PART_OF_BODY)
        self.write_state(self.partly_merged(2), stage="in-progress", pr=7)
        before = (self.fdir / "state.json").read_bytes()  # raw-state-ok
        r = self.run_pr()
        self.assert_ok(r)
        self.assertIn("FEATURE-PR-OK #7", r.stdout)
        self.assertTrue(r.stdout.strip().endswith("draft"), r.stdout)
        for sub in ("create", "edit", "ready"):
            self.assertEqual(self.calls(sub), [], sub)
        self.assertEqual((self.fdir / "state.json").read_bytes(), before)  # raw-state-ok

    def closed_and_added(self):
        return {"1": {"stage": "merged", "issue": 11}, "2": {"stage": "closed", "issue": 12},
                "3": {"stage": "merged", "issue": 13}}

    def test_all_merged_edits_body_and_readies(self):
        self.push_branch()
        self.gh(view={"7": "OPEN"})
        self.write_state(self.closed_and_added(), pr=7)
        r = self.run_pr()
        self.assert_ok(r)
        self.assertIn("FEATURE-PR-OK #7", r.stdout)
        self.assertFalse(r.stdout.strip().endswith("draft"), r.stdout)
        self.assertEqual(self.body_lines(), ["Closes #10", "Closes #11", "Closes #13"])
        self.assertNotIn("Part of", (self.fake / "body.md").read_text())
        self.assert_readied(7, "10,11,13")

    def test_ready_pr_is_not_readied_again(self):
        self.push_branch()
        self.gh(view={"7": "OPEN"}, draft=False)
        self.write_state(pr=7)
        self.assert_ok(self.run_pr())
        self.assertEqual(len(self.calls("edit")), 1)
        self.assertEqual(self.calls("ready"), [])
        self.assertEqual(self.state().get("pr_issues"), "10,11,12")

    def test_edit_failure_then_rerun(self):
        self.push_branch()
        self.gh(view={"7": "OPEN"}, fail_edit=1)
        self.write_state(pr=7)
        r = self.run_pr()
        self.assert_failed(r)
        self.assertIn("boom", r.stdout)
        self.assertNotIn("pr_issues", self.state())
        self.assertEqual(self.calls("ready"), [])
        self.assert_ok(self.run_pr())
        self.assertEqual(len(self.calls("ready")), 1)
        self.assertEqual(self.state().get("pr_issues"), "10,11,12")

    def test_ready_failure_then_rerun(self):
        self.push_branch()
        self.gh(view={"7": "OPEN"}, fail_ready=1)
        self.write_state(pr=7)
        r = self.run_pr()
        self.assert_failed(r)
        self.assertIn("boom", r.stdout)
        self.assertNotIn("pr_issues", self.state())
        self.assert_ok(self.run_pr())
        self.assertEqual(len(self.calls("ready")), 2)
        self.assertEqual(self.state().get("pr_issues"), "10,11,12")

    def test_merged_pr_with_unmerged_task_skips(self):
        self.push_branch()
        self.gh(view={"7": "MERGED"}, head=self.head_sha())
        self.write_state(self.partly_merged(2), stage="in-progress", pr=7)
        r = self.run_pr()
        self.assert_skipped(r)
        self.assertIn("#7 is merged and tasks are unmerged", r.stdout)
        self.assertEqual(self.calls("create"), [])
        self.assertEqual(self.state()["pr"], 7)
        needs = [n for n in self.state().get("needs", []) if n["id"] == "feature-pr-merged-7"]
        self.assertEqual(len(needs), 1)
        self.assertIn("#10, #11, #12, #13", needs[0]["text"])
        self.assertTrue(needs[0]["text"].endswith("#10, #11, #12, #13"))
        self.assert_skipped(self.run_pr())
        self.assertEqual([n["id"] for n in self.state().get("needs", [])], ["feature-pr-merged-7"])
        self.assertEqual(self.state()["pr"], 7)
        self.assertEqual(self.calls("create"), [])

    def statuses(self):
        return [c for c in self.calls_all() if c[0] == "api"]

    def calls_all(self):
        p = self.fake / "gh.log"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def test_status_pending_then_success(self):
        self.push_branch()
        sha = self.head_sha()
        self.gh(view={"7": "OPEN"})
        self.write_state(self.partly_merged(2), stage="in-progress", pr=7)
        self.assert_ok(self.run_pr())
        calls = self.statuses()
        self.assertEqual(len(calls), 1)
        call = calls[0]
        self.assertIn(f"repos/o/r/statuses/{sha}", call)
        self.assertIn("state=pending", call)
        self.assertIn("context=flowy/feature-complete", call)
        self.write_state(pr=7)
        self.assert_ok(self.run_pr())
        calls = self.statuses()
        self.assertEqual(len(calls), 2)
        last = calls[-1]
        self.assertIn(f"repos/o/r/statuses/{sha}", last)
        self.assertIn("state=success", last)
        self.assertIn("context=flowy/feature-complete", last)
        # a failing status write is ignored
        self.gh(view={"7": "OPEN"}, fail_api=1)
        r = self.run_pr()
        self.assert_ok(r)
        self.assertIn("FEATURE-PR-OK #7", r.stdout)

    def test_needs_run_recorded_pr_with_unmerged_tasks(self):
        st = {"branch": "epic/f", "github_repo": "o/r", "pr": 7, "needs": [],
              "tasks": {"1": {"stage": "merged", "issue": 11}, "2": {"stage": "pr-review", "issue": 12}}}
        self.assertTrue(needs_run(st))
        st["needs"] = [{"id": "feature-pr-merged-7", "text": "x"}]
        self.assertFalse(needs_run(st))
        st["needs"] = [{"id": "feature-pr-merged-8", "text": "x"}]
        self.assertTrue(needs_run(st))

    def test_merged_pr_with_pr_issues_set_raises_need(self):
        self.push_branch()
        self.gh(view={"7": "MERGED"}, head=self.head_sha())
        self.write_state(self.partly_merged(2), stage="in-progress", pr=7, pr_issues="10,11,12")
        self.assert_skipped(self.run_pr())
        self.assertEqual([n["id"] for n in self.state()["needs"]], ["feature-pr-merged-7"])
        self.assertEqual(self.state()["needs"][0]["text"].split("reopen ")[1], "#10, #11, #12")
        self.assertEqual(self.state()["pr"], 7)

    def write_plan(self, rows=("1", "2", "3")):
        lines = ["# Plan: F", "", "## Tasks", "", "| # | Title |", "|---|---|"]
        lines += [f"| {n} | Task {n} |" for n in rows]
        (self.fdir / "1_plan.md").write_text("\n".join(lines) + "\n")

    def test_partial_plan_body_keeps_parent_open(self):
        self.push_branch()
        self.write_plan()
        self.write_state()
        self.assert_ok(self.run_pr())
        self.assertEqual(self.body_lines(), ["Part of #10", "Closes #11", "Closes #12"])
        self.assertNotIn("Closes #10", (self.fake / "body.md").read_text())
        self.assert_readied(42, "11,12")

    def test_fenced_tasks_heading_and_later_table_are_ignored(self):
        self.push_branch()
        (self.fdir / "1_plan.md").write_text(
            "# Plan\n\n```md\n## Tasks\n```\n\n## Tasks\n\n| # | Title |\n|---|---|\n| 1 | A |\n| 2 | B |\n"
            "| 3 | C |\n\n| # | Other |\n|---|---|\n| 9 | X |\n")
        self.write_state()
        self.assert_ok(self.run_pr())
        self.assertEqual(self.body_lines(), ["Part of #10", "Closes #11", "Closes #12"])

    def test_unreadable_plan_with_unmerged_task_still_undoes_ready(self):
        self.push_branch()
        (self.fdir / "1_plan.md").write_bytes(b"\xff\xfe## Tasks\n")
        self.gh(view={"7": "OPEN"}, draft=False, body=self.PART_OF_BODY)
        self.write_state(self.partly_merged(2), stage="in-progress", pr=7, pr_issues="11,12")
        self.assert_ok(self.run_pr())
        [ready] = self.calls("ready")
        self.assertIn("--undo", ready)
        self.assertFalse(self.state().get("pr_issues"))

    def test_unmerged_task_undoes_partial_ready_pr(self):
        self.push_branch()
        self.gh(view={"7": "OPEN"}, draft=False, body="Part of #10\nCloses #11\nCloses #12\n")
        self.write_state(self.partly_merged(2), stage="in-progress", pr=7, pr_issues="11,12")
        self.assert_ok(self.run_pr())
        [ready] = self.calls("ready")
        self.assertIn("--undo", ready)
        [edit] = self.calls("edit")
        self.assertEqual(edit[2], "7")
        self.assertEqual((self.fake / "body.md").read_text().strip(), self.PART_OF_BODY.strip())
        self.assertFalse(self.state().get("pr_issues"))

    def test_fully_registered_plan_closes_parent(self):
        self.push_branch()
        self.write_plan(("1", "2"))
        self.write_state()
        self.assert_ok(self.run_pr())
        self.assertEqual(self.body_lines(), ["Closes #10", "Closes #11", "Closes #12"])
        self.assert_readied(42, "10,11,12")

    def test_needs_run_accepts_task_only_issues(self):
        st = {"branch": "epic/f", "github_repo": "o/r", "pr": 7, "needs": [], "issue": 10,
              "tasks": {"1": {"stage": "merged", "issue": 11}, "2": {"stage": "merged", "issue": 12}}}
        for recorded, expected in (("11,12", False), ("10,11,12", False), ("11", True), ("", True)):
            with self.subTest(pr_issues=recorded):
                self.assertIs(needs_run(dict(st, pr_issues=recorded)), expected)

    def test_merged_partial_pr_raises_no_need(self):
        self.push_branch()
        self.write_plan()
        self.gh(view={"7": "MERGED"}, head=self.head_sha())
        tasks = {"1": {"stage": "merged", "issue": 11}, "2": {"stage": "merged", "issue": 12},
                 "3": {"stage": "todo", "issue": 13}}
        self.write_state(tasks, stage="in-progress", pr=7, pr_issues="11,12")
        r = self.run_pr()
        self.assert_skipped(r)
        self.assertEqual(self.state().get("needs"), [])
        self.assertEqual(self.state()["pr_issues"], "11,12")
        self.assertEqual(self.state()["pr"], 7)
        # a recorded task that is not shipped: the need lists the recorded issues
        tasks["2"]["stage"] = "pr-review"
        self.write_state(tasks, stage="in-progress", pr=7, pr_issues="11,12")
        self.assert_skipped(self.run_pr())
        [need] = self.state()["needs"]
        self.assertEqual(need["id"], "feature-pr-merged-7")
        self.assertEqual(need["text"].split("reopen ")[1], "#11, #12")

    def test_skip_paths_publish_status(self):
        self.push_branch()
        sha = self.head_sha()
        # merged PR, head unchanged, task unmerged: pending on every run
        self.gh(view={"7": "MERGED"}, head=sha)
        self.write_state(self.partly_merged(2), stage="in-progress", pr=7)
        self.assert_skipped(self.run_pr())
        self.assert_skipped(self.run_pr())
        calls = self.statuses()
        self.assertEqual(len(calls), 2)
        for call in calls:
            self.assertIn("state=pending", call)
            self.assertIn(f"repos/o/r/statuses/{sha}", call)
        # direct run before the first merge
        (self.fake / "gh.log").unlink()
        self.write_state(self.partly_merged(0), stage="in-progress")
        self.assert_skipped(self.run_pr())
        calls = self.statuses()
        self.assertEqual(len(calls), 1)
        self.assertIn("state=pending", calls[0])
        self.assertIn("description=a task is unmerged", calls[0])

    def test_status_written_on_create_path(self):
        self.push_branch()
        self.write_state(self.partly_merged(), stage="in-progress")
        self.assert_ok(self.run_pr())
        calls = self.statuses()
        self.assertEqual(len(calls), 1)
        self.assertIn("state=pending", calls[0])
        self.assertIn("description=a task is unmerged", calls[0])

    def test_edit_failure_on_reopen_keeps_marker_and_publishes_pending(self):
        self.push_branch()
        self.gh(view={"7": "OPEN"}, draft=False, fail_edit=1, body="Closes #10\n")
        self.write_state(self.partly_merged(2), stage="in-progress", pr=7, pr_issues="10,11,12")
        self.assert_failed(self.run_pr())
        self.assertEqual(self.state().get("pr_issues"), "10,11,12")
        calls = self.statuses()
        self.assertEqual(len(calls), 1)
        self.assertIn("state=pending", calls[0])
        self.gh(view={"7": "OPEN"}, draft=True)
        self.assert_ok(self.run_pr())
        self.assertFalse(self.state().get("pr_issues"))
        self.assertEqual(self.body_lines(), ["Part of #10", "- [x] #11", "- [x] #12", "- [ ] #13"])

    def test_status_uses_tasks_merged_during_the_run(self):
        self.push_branch()
        self.gh(view={"7": "OPEN"})
        self.write_state(self.partly_merged(2), stage="in-progress", pr=7)
        cfg = json.loads((self.fake / "gh.json").read_text())
        cfg["merge_all_on_edit"] = str(self.fdir / "state.json")
        (self.fake / "gh.json").write_text(json.dumps(cfg))
        self.assert_ok(self.run_pr())
        calls = self.statuses()
        self.assertEqual(len(calls), 1)
        self.assertIn("state=success", calls[0])

    def test_adopted_pr_is_readied(self):
        self.push_branch()
        self.gh(found=[9])
        self.write_state()
        r = self.run_pr()
        self.assert_ok(r)
        self.assertIn("FEATURE-PR-OK #9", r.stdout)
        self.assertEqual(self.calls("create"), [])
        self.assertEqual(self.state()["pr"], 9)
        self.assert_readied(9)

    def test_missing_branch_fails(self):
        self.write_state(self.partly_merged(), stage="in-progress")
        r = self.run_pr()
        self.assert_failed(r)
        self.assertIn("epic/f", r.stdout)
        self.assertEqual(self.calls("create"), [])
        self.assertNotIn("pr", self.state())

    def test_unmerged_task_undoes_ready(self):
        self.push_branch()
        for draft, undone in ((False, 1), (True, 0)):
            with self.subTest(draft=draft):
                (self.fake / "gh.log").unlink(missing_ok=True)
                self.gh(view={"7": "OPEN"}, draft=draft, body=self.PART_OF_BODY)
                self.write_state(self.partly_merged(2), stage="in-progress", pr=7, pr_issues="10,11,12")
                self.assert_ok(self.run_pr())
                ready = self.calls("ready")
                self.assertEqual(len(ready), undone, ready)
                for call in ready:
                    self.assertEqual(call[2], "7")
                    self.assertIn("--undo", call)
                self.assertEqual(self.calls("create") + self.calls("edit"), [])
                self.assertFalse(self.state().get("pr_issues"))
                self.assertEqual(self.state()["pr"], 7)

    def test_unmerged_task_with_finished_pr_only_clears(self):
        self.push_branch()
        for pr_state in ("MERGED", "CLOSED"):
            with self.subTest(pr_state=pr_state):
                (self.fake / "gh.log").unlink(missing_ok=True)
                self.gh(view={"7": pr_state})
                self.write_state(self.partly_merged(2), stage="in-progress", pr=7, pr_issues="10,11,12")
                self.assert_ok(self.run_pr())
                for sub in ("create", "edit", "ready"):
                    self.assertEqual(self.calls(sub), [], sub)
                self.assertFalse(self.state().get("pr_issues"))
                self.assertEqual(self.state()["pr"], 7)

    def test_no_feature_branch_is_noop(self):
        self.write_state(drop=("branch",))
        before = (self.fdir / "state.json").read_bytes()  # raw-state-ok
        r = self.run_pr()
        self.assert_ok(r)
        self.assertIn("FEATURE-PR-SKIP", r.stdout)
        self.assertEqual(self.calls(), [])
        self.assertEqual((self.fdir / "state.json").read_bytes(), before)  # raw-state-ok


if __name__ == "__main__":
    unittest.main()
