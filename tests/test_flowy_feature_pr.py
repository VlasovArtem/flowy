"""bin/flowy-feature-pr: open or reuse the draft feature PR (subprocess, fake gh, bare-repo origin)."""
import json
import os
import pathlib
import shutil
import stat
import subprocess
import tempfile
import unittest

from tests.helpers import BIN

# data-driven from gh.json: {"view": {n: state}, "list": [n], "fail_create": count, "next": n};
# every call is logged to gh.log, the body of each `pr create` is kept in body.md
FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE_DIR"]
args = sys.argv[1:]
with open(os.path.join(d, "gh.log"), "a") as f:
    f.write(json.dumps(args) + "\\n")
path = os.path.join(d, "gh.json")
cfg = json.load(open(path))
if args[:2] == ["pr", "view"]:
    state = cfg["view"].get(args[2])
    if state is None:
        sys.exit("not found")
    print(json.dumps({"state": state, "headRefOid": cfg["head"]}))
elif args[:2] == ["pr", "list"]:
    print(json.dumps([{"number": n, "isCrossRepository": n in cfg["forks"]} for n in cfg["list"]]))
elif args[:2] == ["pr", "create"]:
    with open(args[args.index("--body-file") + 1]) as src, open(os.path.join(d, "body.md"), "w") as dst:
        dst.write(src.read())
    if cfg["fail_create"]:
        cfg["fail_create"] -= 1
        with open(path, "w") as f:
            json.dump(cfg, f)
        print("pull request create failed: boom", file=sys.stderr)
        sys.exit(1)
    print("https://github.com/o/r/pull/%d" % cfg["next"])
else:
    sys.exit(1)
"""


@unittest.skipUnless(shutil.which("yq"), "yq is required")
class FeaturePrTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name).resolve()
        # a registered workspace of a copied engine, so the shared gh runner resolves the owner
        home = self.root / "flowyhome"
        shutil.copytree(BIN, home / "bin", ignore=shutil.ignore_patterns("__pycache__"))
        self.script = str(home / "bin" / "flowy-feature-pr")
        self.fake = self.root / "fake"
        self.fake.mkdir()
        gh = self.fake / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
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
        (ws / "flowy.yaml").write_text(f"repo: {self.repo}\ngithub:\n  repo: o/r\ngit:\n  base: main\n")

    # helpers
    def git(self, cwd, *args):
        env = dict(os.environ, HOME=str(self.root), GIT_CONFIG_NOSYSTEM="1")
        subprocess.run(["git", *args], cwd=cwd, env=env, check=True, capture_output=True, timeout=30)

    def push_branch(self):
        self.git(self.repo, "push", "-q", "origin", "main:refs/heads/epic/f")

    def gh(self, view=None, found=(), fail_create=0, number=42, head="", forks=()):
        cfg = {"view": view or {}, "list": list(found), "fail_create": fail_create, "next": number, "head": head,
               "forks": list(forks)}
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
        (self.fdir / "state.json").write_text(json.dumps(st, indent=1) + "\n")

    def state(self):
        return json.loads((self.fdir / "state.json").read_text())

    def run_pr(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GH_", "GIT_", "FLOWY_", "FAKE_"))}
        env.update(PATH=f"{self.fake}{os.pathsep}{env['PATH']}", HOME=str(self.root), FAKE_DIR=str(self.fake),
                   FLOWY_NOTIFY="off", GIT_CONFIG_NOSYSTEM="1")
        return subprocess.run([self.script, str(self.fdir)], cwd=self.root, env=env, capture_output=True,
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

    def test_body_closes_parent_and_open_task_issues(self):
        self.push_branch()
        self.write_state(dict(self.tasks(), **{"3": {"stage": "closed", "issue": 13}}))
        self.assert_ok(self.run_pr())
        self.assertEqual(self.body_lines(), ["Closes #10", "Closes #11", "Closes #12"])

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

    def head_sha(self):
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=self.repo, check=True, capture_output=True,
                              text=True, timeout=30).stdout.strip()

    def test_reuses_merged_pr_after_branch_deleted(self):
        self.gh(view={"7": "MERGED"}, head=self.head_sha())
        self.write_state(pr=7)
        r = self.run_pr()
        self.assert_ok(r)
        self.assertIn("FEATURE-PR-OK #7", r.stdout)
        self.assertEqual(self.calls("create"), [])

    def test_reuses_merged_pr_when_branch_unchanged(self):
        self.push_branch()
        self.gh(view={"7": "MERGED"}, head=self.head_sha())
        self.write_state(pr=7)
        r = self.run_pr()
        self.assert_ok(r)
        self.assertIn("FEATURE-PR-OK #7", r.stdout)
        self.assertEqual(self.calls("create"), [])

    def test_merged_pr_with_new_commits_opens_a_new_one(self):
        old = self.head_sha()
        self.git(self.repo, "-c", "user.name=t", "-c", "user.email=t@e.x", "commit", "-q", "--allow-empty", "-m", "l")
        self.push_branch()
        self.gh(view={"7": "MERGED"}, head=old)
        self.write_state(pr=7)
        r = self.run_pr()
        self.assert_ok(r)
        self.assertEqual(len(self.calls("create")), 1)
        self.assertEqual(self.state()["pr"], 42)

    def test_ignores_fork_pr_found_by_head(self):
        self.push_branch()
        self.gh(found=[9], forks=[9])
        self.write_state()
        self.assert_ok(self.run_pr())
        self.assertEqual(len(self.calls("create")), 1)
        self.assertEqual(self.state()["pr"], 42)

    def test_unset_git_base_reported(self):
        self.push_branch()
        (self.fdir.parent.parent / "flowy.yaml").write_text(f"repo: {self.repo}\ngithub:\n  repo: o/r\n")
        self.write_state()
        r = self.run_pr()
        self.assert_failed(r)
        self.assertIn("git.base is not set", r.stdout)

    def test_git_base_lookup_error_reported(self):
        self.push_branch()
        (self.root / "flowyhome" / "bin" / "flowy").write_text("#!/bin/sh\necho 'flowy: boom' >&2\nexit 1\n")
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

    def test_unmerged_task_refused(self):
        self.push_branch()
        self.write_state(dict(self.tasks(), **{"2": {"stage": "pr-review", "issue": 12}}))
        r = self.run_pr()
        self.assert_failed(r)
        self.assertIn("task 2", r.stdout)
        self.assertEqual(self.calls(), [])

    def test_no_feature_branch_is_noop(self):
        self.write_state(drop=("branch",))
        before = (self.fdir / "state.json").read_bytes()
        r = self.run_pr()
        self.assert_ok(r)
        self.assertIn("FEATURE-PR-SKIP", r.stdout)
        self.assertEqual(self.calls(), [])
        self.assertEqual((self.fdir / "state.json").read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
