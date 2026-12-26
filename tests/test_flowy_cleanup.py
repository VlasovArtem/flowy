"""bin/flowy_cleanup.py and `flowy-state cleanup --dry-run`: settings, safety rules, plan and hash."""
import contextlib
import datetime
import fcntl
import importlib.util
import io
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader
from unittest import mock

from tests.cleanup_case import AGENT_VARS, ALL_ON, SCRIPT, CleanupCase, flowy_cleanup
import flowy_config  # noqa: E402  (bin/ is on sys.path after the import above)

DISPOSABLE = ["__pycache__", "*.pyc", ".pytest_cache", ".ruff_cache", ".mypy_cache", "node_modules", ".venv",
              "build", "dist", "target"]
FLAGS = ("delete_worktree", "delete_local_branch", "delete_remote_branch", "auto")


def flowy_state():
    """bin/flowy-state as a module."""
    loader = SourceFileLoader("flowy_state_under_test", SCRIPT)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class SettingsTest(CleanupCase):
    def test_all_settings_false_by_default(self):
        self.merged_task(1, worktree=str(self.tmp / "wt"))
        self.git("worktree", "add", "-q", str(self.tmp / "wt"), "feature/F/1")
        self.configure()
        settings = flowy_cleanup.load_settings(self.fdir)
        for flag in FLAGS:
            self.assertIs(False, getattr(settings, flag), flag)
        self.assertEqual(10, settings.interval_minutes)
        self.assertEqual(DISPOSABLE, settings.disposable)
        self.assertEqual([], settings.warnings)
        plan = self.plan(settings)
        self.assertEqual([], [i for i in plan.items if i.action == "delete"])
        self.assertRegex(plan.hash, r"^[0-9a-f]{64}$")

    def test_only_enabled_targets_planned(self):
        self.merged_task(1)
        plan = self.plan(self.settings(delete_local_branch=True))
        self.assertEqual(["local_branch"], [i.kind for i in plan.items])


class PureSettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = os.path.join(self.tmp.name, "config")
        self.global_file = os.path.join(self.home, "flowy", "config.yaml")
        os.makedirs(os.path.dirname(self.global_file))
        self.fdir = os.path.join(self.tmp.name, "features", "demo")
        self.env_patch = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": self.home})
        self.env_patch.start()
        self.addCleanup(self.env_patch.stop)
        self.workspace = {}

    def yq(self, args, input=None, **kwargs):
        value = {}
        section = None
        try:
            for line in (input or b"").decode().splitlines():
                if not line.strip() or line.lstrip().startswith("#"):
                    continue
                if line.startswith(" "):
                    if section is None or ":" not in line:
                        raise ValueError("bad mapping")
                    key, raw = line.strip().split(":", 1)
                    raw = raw.strip()
                    if raw in ("true", "false"):
                        parsed = raw == "true"
                    elif raw.isdigit():
                        parsed = int(raw)
                    elif raw.startswith("[") and raw.endswith("]"):
                        parsed = [x.strip().strip("\\\"'") for x in raw[1:-1].split(",") if x.strip()]
                    else:
                        parsed = raw.strip("\\\"'")
                    section[key] = parsed
                else:
                    key, raw = line.split(":", 1)
                    if key != "cleanup" or raw.strip():
                        raise ValueError("bad root mapping")
                    section = {}
                    value[key] = section
            return subprocess.CompletedProcess(args, 0, stdout=json.dumps(value).encode(), stderr=b"")
        except (UnicodeDecodeError, ValueError) as error:
            return subprocess.CompletedProcess(args, 1, stdout=b"", stderr=str(error).encode())

    def load(self):
        with (mock.patch.object(flowy_cleanup, "_workspace_config", return_value=self.workspace),
              mock.patch.object(flowy_config.subprocess, "run", side_effect=self.yq)):
            return flowy_cleanup.load_settings(self.fdir)

    def global_yaml(self, text):
        with open(self.global_file, "w") as f:
            f.write(text)

    def test_global_merge_workspace_precedence_and_workspace_only_disposable(self):
        self.global_yaml("cleanup:\n  auto: true\n  interval_minutes: 30\n  delete_worktree: true\n")
        self.workspace = {"cleanup": {"auto": False, "disposable": ["x"]}}
        settings = self.load()
        self.assertFalse(settings.auto)
        self.assertTrue(settings.delete_worktree)
        self.assertEqual(30, settings.interval_minutes)
        self.assertEqual(["x"], settings.disposable)
        self.workspace = {}
        self.assertEqual(DISPOSABLE, self.load().disposable)

    def test_malformed_global_file_raises_config_error(self):
        self.global_yaml("cleanup: [\n")
        with self.assertRaises(flowy_config.ConfigError):
            self.load()

    def test_invalid_workspace_values_block_global_inheritance(self):
        self.global_yaml("cleanup:\n  auto: true\n  delete_worktree: true\n  interval_minutes: 30\n")
        self.workspace = {"cleanup": {"auto": "false", "delete_worktree": "false", "interval_minutes": 0}}
        settings = self.load()
        self.assertFalse(settings.auto)
        self.assertFalse(settings.delete_worktree)
        self.assertEqual(10, settings.interval_minutes)
        self.assertEqual(3, len(settings.warnings))
        self.workspace = {"cleanup": ["x"]}
        settings = self.load()
        self.assertFalse(settings.auto)
        self.assertEqual(10, settings.interval_minutes)

    def test_invalid_boolean_and_disposable_warn_and_fall_back(self):
        self.workspace = {"cleanup": {"delete_worktree": "yes", "delete_local_branch": True,
                                       "disposable": ["x", 1]}}
        settings = self.load()
        self.assertFalse(settings.delete_worktree)
        self.assertTrue(settings.delete_local_branch)
        self.assertEqual(DISPOSABLE, settings.disposable)
        self.assertEqual(2, len(settings.warnings))

    def test_unreadable_workspace_still_validates_global_file(self):
        self.global_yaml("cleanup: [\n")
        with mock.patch.object(flowy_cleanup, "_workspace_config", side_effect=ValueError("workspace unreadable")):
            with mock.patch.object(flowy_config.subprocess, "run", side_effect=self.yq):
                with self.assertRaises(flowy_config.ConfigError):
                    flowy_cleanup.load_settings(self.fdir)


class RulesTest(CleanupCase):
    def test_only_merged_tasks_and_no_worktree_task(self):
        for n, stage in enumerate(("merged", "released", "closed", "pr-review"), 1):
            self.merged_task(n, stage=stage)
        self.merged_task(5, run_in="checkout")
        plan = self.plan()
        self.assertEqual({"1", "2", "5"}, {i.task for i in plan.items})
        for n in (1, 2, 5):
            self.assert_actions(plan, n, "delete")
        self.assertEqual([], [i for i in plan.items if i.kind == "worktree"])

    def test_squash_merged_allowed(self):
        sha = self.merged_task(1)
        # squash merge: the base gets a new commit that does not contain the branch tip
        self.git("switch", "-q", "epic/F")
        self.git("merge", "-q", "--squash", "feature/F/1")
        self.git("commit", "-q", "-m", "squashed")
        self.git("switch", "-q", self.base)
        self.push("epic/F")
        items = self.items(self.plan(), 1)
        for kind, item in items.items():
            self.assertEqual(("delete", sha, "feature/F/1"), (item.action, item.sha, item.target), kind)

    def test_tip_behind_pr_head_allowed_after_fetch(self):
        """The PR head got a commit this clone never saw: it is fetched from refs/pull/<n>/head."""
        tip = self.merged_task(1)
        other = self.tmp / "other"
        self.git("clone", "-q", "-b", "feature/F/1", str(self.origin), str(other), cwd=self.tmp)
        (other / "more").write_text("more\n")
        self.git("add", "-A", cwd=other)
        self.git("commit", "-q", "-m", "more", cwd=other)
        head = self.git("rev-parse", "HEAD", cwd=other)
        self.git("push", "-q", "origin", "HEAD:refs/pull/11/head", cwd=other)
        self.pr(11, "feature/F/1", head)
        items = self.items(self.plan(), 1)
        for item in items.values():
            self.assertEqual(("delete", tip), (item.action, item.sha), item)

    def test_tip_ahead_of_pr_head_kept(self):
        self.merged_task(1)
        self.git("switch", "-q", "feature/F/1")
        self.commit("after the merge")
        self.git("switch", "-q", self.base)
        self.push("feature/F/1")
        self.assert_actions(self.plan(), 1, "blocked")

    def test_unrelated_ancestor_kept(self):
        sha = self.merged_task(1)
        self.git("branch", "old", sha)
        self.push("old")
        self.task(2, "old", pr=11)  # an ancestor of PR 11's head, but not its head branch
        self.merged_task(3, pr_extra={"isCrossRepository": True})
        self.merged_task(4, pr_extra={"state": "CLOSED"})
        self.merged_task(5, pr_extra={"baseRefName": "somewhere"})
        plan = self.plan()
        self.assert_actions(plan, 1, "delete")
        for n in (2, 3, 4, 5):
            self.assert_actions(plan, n, "blocked")

    def test_base_of_workspace_allowed(self):
        self.merged_task(1, pr_extra={"baseRefName": self.base})
        self.assert_actions(self.plan(), 1, "delete")

    def test_missing_pr_blocked(self):
        self.merged_task(1)
        self.branch("feature/F/2")
        self.task(2, "feature/F/2")  # no pr
        self.branch("feature/F/3")
        self.task(3, "feature/F/3", pr=99)  # gh exits 1
        plan = self.plan()
        self.assert_actions(plan, 1, "delete")
        self.assert_actions(plan, 2, "blocked")
        self.assert_actions(plan, 3, "blocked")
        self.assertTrue(plan.failed)

    def test_stacked_task_branch_three_levels(self):
        b1, b2, b3 = "feature/F/1", "feature/F/2", "feature/F/3"
        self.branch(b1)
        old_head1 = self.git("rev-parse", b1)
        self.branch(b2, start=b1)
        self.branch(b3, start=b2)
        head3 = self.git("rev-parse", b3)
        m3 = self.merge(b3, b2)
        head2 = self.git("rev-parse", b2)
        m2 = self.merge(b2, b1)
        head1 = self.git("rev-parse", b1)
        m1 = self.merge(b1, "epic/F")
        self.pr(11, b1, head1, mergeCommit={"oid": m1})
        self.pr(12, b2, head2, base=b1, mergeCommit={"oid": m2})
        self.pr(13, b3, head3, base=b2, mergeCommit={"oid": m3})
        for n, b in enumerate((b1, b2, b3), 1):
            self.task(n, b, pr=10 + n)
        plan = self.plan()
        for n in (1, 2, 3):
            self.assert_actions(plan, n, "delete")

        self.pr(11, b1, old_head1, mergeCommit={"oid": m1})  # merged before task 2 reached it
        plan = self.plan()
        for n in (2, 3):
            self.assert_actions(plan, n, "blocked", "stacked PR merged after its base")

    def test_default_branch_kept(self):
        self.merged_task(1)
        self.merged_task(2, branch="trunk")
        self.gh_cfg["default_branch"] = "trunk"
        plan = self.plan()
        self.assert_actions(plan, 1, "delete")
        self.assert_actions(plan, 2, "blocked")

    def test_github_protected_branch_kept(self):
        self.merged_task(1)
        self.merged_task(2)
        self.gh_cfg["protected"] = ["feature/F/2"]
        plan = self.plan()
        self.assert_actions(plan, 1, "delete")
        self.assert_actions(plan, 2, "blocked")

    def test_open_pr_or_task_base_kept(self):
        for n in range(1, 7):
            self.merged_task(n)
        self.gh_cfg["open"] = [
            {"number": 50, "headRefName": "feature/F/2", "baseRefName": "epic/F"},
            {"number": 51, "headRefName": "x", "baseRefName": "feature/F/3"}]
        self.task(7, "feature/F/7", stage="implementation", base="feature/F/4")  # stored base
        self.task(8, "feature/F/8", stage="todo")  # planned base
        (self.fdir / "tasks" / "8").mkdir(parents=True)
        (self.fdir / "tasks" / "8" / "0_plan.md").write_text("---\ntask: 8\nbase: feature/F/5\n---\n# T\n")
        self.git("worktree", "add", "-q", str(self.tmp / "unrelated"), "feature/F/6")
        plan = self.plan()
        self.assert_actions(plan, 1, "delete")
        for n in (2, 3, 4, 5):
            self.assert_actions(plan, n, "blocked")
        self.assertEqual("blocked", self.items(plan, 6)["local_branch"].action)

    def test_unverifiable_protection_kept(self):
        self.merged_task(1)
        # a key ending in "$" matches the end of the call: the repo read only, not the branch reads
        for key in ("pr list", "repos/o/r/branches/", "api repos/o/r$"):
            with self.subTest(key):
                self.gh_cfg["fail"] = {key: "HTTP 502"}
                plan = self.plan()
                self.assert_actions(plan, 1, "blocked")
                self.assertTrue(plan.failed)

    def test_invisible_repo_404_blocked(self):
        """GitHub answers `Not Found` for a repo the token cannot see: that is not a gone branch."""
        self.merged_task(1)
        self.gh_cfg["fail"] = {"repos/o/r/branches/": "gh: Not Found (HTTP 404)"}
        plan = self.plan(self.settings(delete_remote_branch=True))
        self.assertEqual(["blocked"], [i.action for i in plan.items], plan.items)
        self.assertTrue(plan.failed)

    def test_tasks_table_base_kept(self):
        for n in (1, 2):
            self.merged_task(n)
        self.task(3, "feature/F/3", stage="todo")  # base only in the table
        (self.fdir / "1_plan.md").write_text(
            "## Tasks\n\n| # | Title | Depends | Base | Review | Branch |\n|---|---|---|---|---|---|\n"
            "| 3 | c | 1 | feature/F/1 | light | feature/F/3 |\n"
            "| 4 | d | 2 | feature/F/2 | light | feature/F/4 |\n")  # not in state.json yet
        plan = self.plan()
        self.assert_actions(plan, 1, "blocked", "unfinished task 3")
        self.assert_actions(plan, 2, "blocked", "unfinished task 4")

    def test_uncheckable_kept(self):
        self.merged_task(1)
        settings = self.settings()

        def failing(command, rc):
            deps = self.deps()
            real = deps.git
            deps.git = lambda argv: (rc, "", "boom") if argv[0] == command else real(argv)
            return deps

        for command, rc in (("worktree", 128), ("for-each-ref", 128), ("check-ref-format", -1), ("cat-file", -1)):
            with self.subTest(command):
                if command == "cat-file":  # probed only when the tip is not the PR head
                    self.pr(11, "feature/F/1", self.git("rev-parse", "epic/F"))
                plan = self.plan(settings, failing(command, rc))
                self.assertEqual("blocked", self.items(plan, 1)["local_branch"].action)
                self.assertIn(f"git {command} failed: boom", self.items(plan, 1)["local_branch"].reason)
                self.assertTrue(plan.failed)
        self.pr(11, "feature/F/1", self.git("rev-parse", "feature/F/1"))

        with self.subTest("unreadable task plan"):
            self.task(2, "feature/F/2", stage="todo")
            (self.fdir / "tasks" / "2").mkdir(parents=True)
            (self.fdir / "tasks" / "2" / "0_plan.md").write_bytes(b"\xff\xfe")
            self.assert_actions(self.plan(settings), 1, "blocked", "cannot read the plan of task 2")
            shutil.rmtree(self.fdir / "tasks")
            del self.tasks["2"]

        with self.subTest("unreadable 1_plan.md"):
            (self.fdir / "1_plan.md").write_bytes(b"\xff\xfe")
            self.assert_actions(self.plan(settings), 1, "blocked", "cannot read 1_plan.md")
            (self.fdir / "1_plan.md").unlink()

        with self.subTest("PR of another repo"):
            self.tasks["1"]["pr"] = "https://github.com/x/y/pull/11"
            self.assert_actions(self.plan(settings), 1, "blocked", "not a PR of this repo")
            self.tasks["1"]["pr"] = "11"

        with self.subTest("no git.base"):
            self.configure(cleanup=ALL_ON, git={"integration": "Integ"})
            plan = self.plan(flowy_cleanup.load_settings(self.fdir))
            self.assert_actions(plan, 1, "blocked", "git.base is missing")

    def test_git_names_as_task_step_reads_them(self):
        self.merged_task(1, branch="0012")
        for git, reason in (("  base: main\n  integration: 0012\n", "protected branch name"),
                            ("  base: develop\n  base: main\n", "duplicate key base")):
            with self.subTest(reason):
                (self.ws / "flowy.yaml").write_text(
                    "github: {repo: o/r}\ncleanup: {delete_local_branch: true, delete_remote_branch: true}\n"
                    "git:\n" + git)
                self.assert_actions(self.plan(flowy_cleanup.load_settings(self.fdir)), 1, "blocked", reason)

    def test_bad_ref_name_refused(self):
        self.merged_task(1)
        for n, name in enumerate(("-x", "a..b"), 2):
            self.pr(10 + n, name, self.git("rev-parse", "epic/F"))
            self.task(n, name, pr=10 + n)
        plan = self.plan()
        self.assert_actions(plan, 1, "delete")
        for n in (2, 3):
            self.assert_actions(plan, n, "blocked")

    def test_gone_branches_reported(self):
        self.merged_task(1)
        self.git("branch", "-q", "-D", "feature/F/1")
        self.git("push", "-q", "origin", ":refs/heads/feature/F/1")
        plan = self.plan()
        self.assert_actions(plan, 1, "gone")
        self.assertFalse(plan.failed)

    def test_hash_follows_targets_and_settings(self):
        self.merged_task(1)
        first = self.plan().hash
        self.assertRegex(first, r"^[0-9a-f]{64}$")
        self.assertEqual(first, self.plan().hash)
        self.assertNotEqual(first, self.plan(self.settings(delete_local_branch=True)).hash)
        self.git("switch", "-q", "feature/F/1")
        self.commit("moved")
        self.git("switch", "-q", self.base)
        self.assertNotEqual(first, self.plan().hash)


class ProtectedNamesTest(CleanupCase):
    base = "develop"  # no `main` branch here, so `Main` cannot collide on a case-insensitive disk

    def test_protected_names_kept(self):
        self.merged_task(1)
        self.merged_task(2, branch="Main")
        self.merged_task(3, branch="integ")
        self.pr(14, "develop", self.git("rev-parse", "develop"))
        self.task(4, "develop", pr=14)
        self.pr(15, "epic/F", self.git("rev-parse", "epic/F"))
        self.task(5, "epic/F", pr=15)  # the recorded feature branch
        self.gh_cfg["default_branch"] = "trunk"
        self.configure(cleanup=ALL_ON, git={"base": "develop", "integration": "Integ"})
        plan = self.plan(flowy_cleanup.load_settings(self.fdir))
        self.assert_actions(plan, 1, "delete")
        for n in (2, 3, 4, 5):
            self.assert_actions(plan, n, "blocked", "protected branch name")


class CliTest(CleanupCase):
    def test_cli_dry_run(self):
        self.merged_task(1)
        self.configure(cleanup=ALL_ON)
        self.save()
        before = (self.refs(), (self.fdir / "state.json").read_text())
        r = self.cli("--dry-run")
        self.assertEqual(0, r.returncode, r.stderr)
        lines = r.stdout.splitlines()
        self.assertRegex(lines[-1], r"^hash [0-9a-f]{64}$")
        self.assertTrue(any("delete" in l and "feature/F/1" in l for l in lines), r.stdout)
        self.assertEqual(before, (self.refs(), (self.fdir / "state.json").read_text()))
        r = self.cli()
        self.assertEqual(2, r.returncode)
        self.assertIn("--dry-run", r.stderr)
        self.assertEqual(before[0], self.refs())

    def test_exported_gh_host_ignored(self):
        self.merged_task(1)
        self.configure(cleanup=ALL_ON)
        self.env["GH_HOST"] = "ghe.example.com"
        r = self.cli("--dry-run", "--json")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertEqual(["delete", "delete"], [i["action"] for i in json.loads(r.stdout)["items"]], r.stdout)

    def test_dry_run_json_shape(self):
        self.merged_task(1)
        hashes = []
        for cleanup, count in ((None, 0), (ALL_ON, 2)):
            self.configure(cleanup=cleanup)
            r = self.cli("--dry-run", "--json")
            self.assertEqual(0, r.returncode, r.stderr)
            out = json.loads(r.stdout)
            self.assertEqual({"hash", "settings", "warnings", "items"}, set(out))
            self.assertEqual({*FLAGS, "interval_minutes", "disposable"}, set(out["settings"]))
            self.assertEqual([], out["warnings"])
            self.assertEqual(count, len(out["items"]), out["items"])
            for item in out["items"]:
                self.assertEqual({"task", "kind", "target", "sha", "action", "reason", "ignored"}, set(item))
                self.assertEqual(("1", "delete", "feature/F/1", []),
                                 (item["task"], item["action"], item["target"], item["ignored"]))
            hashes.append(out["hash"])
        self.assertNotEqual(*hashes)

    def test_failed_pr_read_blocked(self):
        self.merged_task(1)
        self.merged_task(2)
        self.configure(cleanup=ALL_ON)

        def run():
            r = self.cli("--dry-run", "--json")
            self.assertEqual(1, r.returncode, r.stderr)
            return r, {(i["task"], i["kind"]): i for i in json.loads(r.stdout)["items"]}

        self.ws_values["github.token_cmd"] = "echo s3cret-stderr >&2; exit 1"
        r, items = run()
        self.assertEqual(4, len(items))
        for item in items.values():
            self.assertEqual("blocked", item["action"], item)
            self.assertIn("token_cmd", item["reason"])
        self.assertNotIn("s3cret", r.stdout + r.stderr)

        self.ws_values["github.token_cmd"] = "echo s3cret-token"
        self.gh_cfg["fail"] = {"pr view 11": "HTTP 401: bad credentials $TOKEN"}
        r, items = run()
        for kind in ("local_branch", "remote_branch"):
            self.assertEqual("blocked", items["1", kind]["action"])
            self.assertIn("401", items["1", kind]["reason"])
            self.assertEqual("delete", items["2", kind]["action"])
        self.assertNotIn("s3cret", r.stdout + r.stderr)

    def test_foreign_workspace_or_origin_mismatch_refused(self):
        self.merged_task(1)
        self.configure(cleanup=ALL_ON)
        self.save()
        outside = self.tmp / "elsewhere" / "F"
        outside.mkdir(parents=True)
        shutil.copy(self.fdir / "state.json", outside / "state.json")
        r = self.cli("--dry-run", fdir=outside)
        self.assertEqual(2, r.returncode, r.stdout)
        self.assertIn("workspace", r.stderr)
        self.assertNotIn("hash ", r.stdout)

        self.git("remote", "set-url", "origin", "https://github.com/someone/else.git")
        r = self.cli("--dry-run")
        self.assertEqual(2, r.returncode, r.stdout)
        self.assertIn("origin", r.stderr)
        self.assertNotIn("hash ", r.stdout)


class ExecuteCase(CleanupCase):
    def heads(self):
        return self.git("for-each-ref", "--format=%(refname:short)", "refs/heads/").splitlines()

    def log_lines(self):
        path = self.fdir / "cleanup.log"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def dry_hash(self):
        r = self.cli("--dry-run")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        return r.stdout.split()[-1]


class ExecuteCliTest(ExecuteCase):
    def test_cli_expect_executes(self):
        sha = self.merged_task(1)
        self.configure(cleanup=ALL_ON)
        r = self.cli("--expect", self.dry_hash())
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertNotIn("feature/F/1", self.heads())
        self.assertEqual("", self.git("for-each-ref", "refs/heads/feature/F/1", cwd=self.origin))
        results = {e["kind"]: (e["result"], e["sha"]) for e in self.log_lines()}
        self.assertEqual({"local_branch": ("deleted", sha), "remote_branch": ("deleted", sha)}, results)
        self.assertRegex(r.stdout, r"deleted .*local_branch feature/F/1")
        self.assertRegex(r.stdout, r"deleted .*remote_branch feature/F/1")

    def test_rerun_reports_nothing_left(self):
        self.merged_task(1)
        self.configure(cleanup={"delete_local_branch": True})
        r = self.cli("--expect", self.dry_hash())
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        before, logged = self.refs(), self.log_lines()
        r = self.cli("--expect", self.dry_hash())
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"gone .*local_branch feature/F/1")
        self.assertNotIn("deleted", r.stdout)
        self.assertEqual(before, self.refs())
        self.assertEqual([], [e for e in self.log_lines()[len(logged):] if e["result"] == "deleted"])

    def test_changed_plan_deletes_nothing(self):
        self.merged_task(1)
        self.merged_task(2)
        self.configure(cleanup=ALL_ON)
        digest = self.dry_hash()
        self.git("switch", "-q", "feature/F/1")
        self.commit("after the dry run")
        self.git("switch", "-q", self.base)
        before = self.refs()
        r = self.cli("--expect", digest)
        self.assertEqual(3, r.returncode, r.stdout + r.stderr)
        self.assertEqual(before, self.refs())
        self.assertEqual([], self.log_lines())

    def test_failed_read_on_replan_exits_1_not_changed(self):
        self.merged_task(1)
        self.merged_task(2)
        self.configure(cleanup={"delete_local_branch": True})
        digest = self.dry_hash()
        self.env["GH_TOKEN"] = "s3cret-token"
        self.ws_values["github.token_cmd"] = "echo s3cret-token"
        self.gh_cfg["fail"] = {"pr view 11": "HTTP 401: bad credentials $TOKEN"}
        before = self.refs()
        r = self.cli("--expect", digest)
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("HTTP 401", r.stderr)
        self.assertNotIn("changed since", r.stderr)
        self.assertEqual(before, self.refs())
        entries = self.log_lines()
        self.assertEqual([("1", "failed")], [(e["task"], e["result"]) for e in entries])
        self.assertIn("HTTP 401", entries[0]["error"])
        self.assertNotIn("s3cret", r.stdout + r.stderr + (self.fdir / "cleanup.log").read_text())

    def test_expect_with_failed_pr_read_exits_1(self):
        self.merged_task(1)
        self.merged_task(2)
        self.configure(cleanup={"delete_local_branch": True})
        self.gh_cfg["fail"] = {"pr view 11": "HTTP 502"}
        dry = self.cli("--dry-run")  # exits 1, so not dry_hash()
        self.assertEqual(1, dry.returncode, dry.stdout + dry.stderr)
        r = self.cli("--expect", dry.stdout.split()[-1])
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("feature/F/1", self.heads())
        self.assertNotIn("feature/F/2", self.heads())
        self.assertEqual({"1": "skipped", "2": "deleted"}, {e["task"]: e["result"] for e in self.log_lines()})

    def test_expect_with_failed_deletion_exits_1(self):
        self.merged_task(1)
        self.configure(cleanup={"delete_local_branch": True})
        digest = self.dry_hash()
        (self.repo / ".git" / "refs" / "heads" / "feature" / "F" / "1.lock").touch()
        r = self.cli("--expect", digest)
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn("feature/F/1", self.heads())
        self.assertEqual(["failed"], [e["result"] for e in self.log_lines()])

    def test_lock_error_is_refused(self):
        self.merged_task(1)
        self.configure(cleanup=ALL_ON)
        digest = self.dry_hash()
        (self.fdir / ".run").write_text("not a folder")
        r = self.cli("--expect", digest)
        self.assertEqual(2, r.returncode, r.stdout + r.stderr)
        self.assertIn("cannot lock", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("feature/F/1", self.heads())

    def test_execute_refused_per_agent_marker(self):
        self.merged_task(1)
        self.configure(cleanup=ALL_ON)
        digest = self.dry_hash()
        before = self.refs()
        for name in AGENT_VARS:
            with self.subTest(name):
                self.env[name] = "1"
                try:
                    r = self.cli("--expect", digest)
                    self.assertEqual(2, r.returncode, r.stdout + r.stderr)
                    self.assertIn("agent session", r.stderr)
                    self.assertIn(name, r.stderr)
                    self.assertEqual(before, self.refs())
                    self.assertEqual(digest, self.dry_hash())
                    self.assertEqual(name, flowy_cleanup.agent_session(self.env))
                finally:
                    del self.env[name]
        self.assertIsNone(flowy_cleanup.agent_session(self.env))

    def test_flowy_agent_selector_not_refused(self):
        self.merged_task(1)
        self.configure(cleanup=ALL_ON)
        self.env["FLOWY_AGENT"] = "codex"
        self.assertIsNone(flowy_cleanup.agent_session(self.env))
        r = self.cli("--expect", self.dry_hash())
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertNotIn("feature/F/1", self.heads())

    def test_state_writes_not_blocked_during_cleanup(self):
        self.merged_task(1)
        self.configure(cleanup=ALL_ON)
        digest = self.dry_hash()
        self.gh_cfg["hang"] = "pr view"
        self.save()
        command = [SCRIPT, str(self.fdir), "cleanup", "--expect", digest]
        release = self.fake / "release"
        first = subprocess.Popen(command, cwd=self.tmp, env=self.env, stdout=subprocess.PIPE,
                                 stderr=subprocess.PIPE, text=True)
        try:
            deadline = time.monotonic() + 30
            while not (self.fake / "hanging").exists():
                self.assertIsNone(first.poll(), "cleanup ended before it reached gh")
                self.assertLess(time.monotonic(), deadline)
                time.sleep(0.02)
            r = subprocess.run([SCRIPT, str(self.fdir), "task", "1", "note=x"], cwd=self.tmp, env=self.env,
                               capture_output=True, text=True, timeout=20)
            self.assertEqual(0, r.returncode, r.stderr)
            self.assertEqual("x", json.loads((self.fdir / "state.json").read_text())["tasks"]["1"]["note"])
            r = subprocess.run(command, cwd=self.tmp, env=self.env, capture_output=True, text=True, timeout=20)
            self.assertEqual(2, r.returncode, r.stdout + r.stderr)
            self.assertIn("feature is busy", r.stderr)
            self.assertIn("feature/F/1", self.heads())
        finally:
            release.touch()
            out, err = first.communicate(timeout=60)
        self.assertEqual(0, first.returncode, out + err)
        self.assertNotIn("feature/F/1", self.heads())


class ExecuteTest(ExecuteCase):
    def test_log_line_per_action_with_sha_redacted(self):
        deleted = self.merged_task(1)
        kept = self.merged_task(2)
        self.gh_cfg["open"] = [{"number": 99, "headRefName": "feature/F/2", "baseRefName": "epic/F"}]
        failed = self.merged_task(3)
        settings = self.settings(delete_local_branch=True)
        deps = self.deps()
        real = deps.git

        def git(argv):
            if argv[0] == "update-ref" and "refs/heads/feature/F/3" in argv:
                return 128, "", "fatal: https://x-access-token:s3cret-token@github.com/o/r s3cret-token"
            return real(argv)

        deps.git = git
        planned = self.plan(settings, deps)
        log = flowy_cleanup.open_log(self.fdir, secrets=("s3cret-token",))
        results = flowy_cleanup.execute(self.fdir, planned, deps, log)
        self.assertEqual(["deleted", "skipped", "failed"], [r.result for r in results], results)
        self.assertNotIn("feature/F/1", self.heads())
        self.assertIn("feature/F/2", self.heads())
        self.assertIn("feature/F/3", self.heads())
        entries = self.log_lines()
        self.assertEqual([("1", "local_branch", "feature/F/1", "deleted", deleted),
                          ("2", "local_branch", "feature/F/2", "skipped", kept),
                          ("3", "local_branch", "feature/F/3", "failed", failed)],
                         [(e["task"], e["kind"], e["target"], e["result"], e["sha"]) for e in entries])
        for entry in entries:
            stamp = datetime.datetime.fromisoformat(entry["ts"].replace("Z", "+00:00"))
            self.assertEqual(datetime.timedelta(0), stamp.utcoffset(), entry)
        self.assertNotIn("s3cret", (self.fdir / "cleanup.log").read_text())

    def test_log_append_only_and_write_failure(self):
        self.merged_task(1)
        settings = self.settings(delete_local_branch=True)
        path = self.fdir / "cleanup.log"
        old = '{"old": 1}\n'
        path.write_text(old)
        deps = self.deps()
        flowy_cleanup.execute(self.fdir, self.plan(settings, deps), deps, flowy_cleanup.open_log(self.fdir))
        text = path.read_text()
        self.assertTrue(text.startswith(old), text)
        self.assertEqual(2, len(text.splitlines()), text)

        self.merged_task(2)
        path.unlink()
        path.mkdir()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            results = flowy_cleanup.execute(self.fdir, self.plan(settings, deps), deps,
                                            flowy_cleanup.open_log(self.fdir))
        self.assertIn("cleanup.log", err.getvalue())
        self.assertEqual(["deleted"], [r.result for r in results if r.item.task == "2"], results)
        self.assertNotIn("feature/F/2", self.heads())

    def test_size_change_keeps_hash(self):
        self.merged_task(1)
        settings = self.settings()
        scratch = [self.repo / "untracked.bin", self.fdir / "notes.bin"]
        for path in scratch:
            path.write_bytes(b"x")
        first = self.plan(settings).hash
        for path in scratch:
            path.write_bytes(b"x" * 100_000)
        self.assertEqual(first, self.plan(settings).hash)

    def test_moved_or_checked_out_after_plan_is_kept(self):
        self.merged_task(1)
        self.merged_task(2)
        settings = self.settings(delete_local_branch=True)
        deps = self.deps()
        planned = self.plan(settings, deps)
        self.git("switch", "-q", "feature/F/1")
        moved = self.commit("after the plan")
        self.git("switch", "-q", self.base)
        self.git("worktree", "add", "-q", str(self.tmp / "wt"), "feature/F/2")
        results = flowy_cleanup.execute(self.fdir, planned, deps, flowy_cleanup.open_log(self.fdir))
        self.assertEqual(["failed", "skipped"], [r.result for r in results], results)
        self.assertIn("checked out", results[1].error)
        self.assertEqual(moved, self.git("rev-parse", "feature/F/1"))
        self.assertIn("feature/F/2", self.heads())

    def test_symbolic_branch_keeps_its_target(self):
        sha = self.merged_task(1)
        self.git("branch", "keep", sha)
        self.git("symbolic-ref", "refs/heads/feature/F/1", "refs/heads/keep")
        self.assertEqual(sha, self.git("rev-parse", "refs/heads/keep"))
        settings = self.settings(delete_local_branch=True)
        deps = self.deps()
        flowy_cleanup.execute(self.fdir, self.plan(settings, deps), deps, flowy_cleanup.open_log(self.fdir))
        self.assertEqual(sha, self.git("rev-parse", "refs/heads/keep"))
        self.assertNotIn("feature/F/1", self.heads())

    def test_rebased_or_bisected_branch_counts_as_checked_out(self):
        self.merged_task(1)
        self.merged_task(2)
        settings = self.settings(delete_local_branch=True)
        deps = self.deps()
        planned = self.plan(settings, deps)
        rebasing, bisecting = self.tmp / "wt1", self.tmp / "wt2"
        self.git("worktree", "add", "-q", str(rebasing), "feature/F/1")
        with self.assertRaises(RuntimeError):  # stops at the exec, on a detached HEAD
            self.git("rebase", "-q", "--exec", "false", "HEAD~1", cwd=rebasing)
        self.git("worktree", "add", "-q", str(bisecting), "feature/F/2")
        self.git("bisect", "start", cwd=bisecting)
        self.git("switch", "-q", "--detach", cwd=bisecting)
        self.assertNotIn("branch refs/heads/feature/", self.git("worktree", "list", "--porcelain"))
        results = flowy_cleanup.execute(self.fdir, planned, deps, flowy_cleanup.open_log(self.fdir))
        self.assertEqual(["skipped", "skipped"], [r.result for r in results], results)
        self.assertEqual(["blocked", "blocked"], [i.action for i in self.plan(settings, deps).items])
        self.assertLessEqual({"feature/F/1", "feature/F/2"}, set(self.heads()))

    def test_already_gone_at_deletion_is_gone(self):
        self.merged_task(1)
        self.task(2, "feature/F/1", pr=11)
        settings = self.settings(delete_local_branch=True)
        deps = self.deps()
        results = flowy_cleanup.execute(self.fdir, self.plan(settings, deps), deps,
                                        flowy_cleanup.open_log(self.fdir))
        self.assertEqual(["deleted", "gone"], [r.result for r in results], results)


class RemoteTest(ExecuteCase):
    """Remote task branches and the feature branch."""

    def origin_heads(self):
        return self.git("for-each-ref", "--format=%(refname:short)", "refs/heads/", cwd=self.origin).splitlines()

    def origin_tip(self, branch):
        return self.git("rev-parse", f"refs/heads/{branch}", cwd=self.origin)

    def advance_origin(self, branch):
        """One more commit on `branch` of the origin only, made by someone else."""
        tip = self.origin_tip(branch)
        sha = self.git("commit-tree", f"{tip}^{{tree}}", "-p", tip, "-m", "more", cwd=self.origin)
        self.git("update-ref", f"refs/heads/{branch}", sha, cwd=self.origin)
        return sha

    def graphql_bodies(self):
        path = self.fake / "graphql.log"
        return [json.loads(json.loads(line)) for line in path.read_text().splitlines()] if path.exists() else []

    def run_cleanup(self, deps=None, **cleanup):
        """(plan, {(task, kind): result}) of one plan and its execution."""
        deps = deps or self.deps()
        planned = self.plan(self.settings(**cleanup), deps)
        results = flowy_cleanup.execute(self.fdir, planned, deps, flowy_cleanup.open_log(self.fdir))
        return planned, {(r.item.task, r.item.kind): r for r in results}

    def feature_items(self, planned):
        return {i.kind: i for i in planned.items if i.task is None}

    def test_extra_commits_kept_remote(self):
        for n in (1, 2, 3):
            self.merged_task(n)
        ahead = self.advance_origin("feature/F/1")  # ahead of the PR head before the plan
        deps = self.deps()
        real = deps.gh
        moved = []

        def gh(argv, body=None):
            if argv[:2] == ["api", "graphql"] and "feature/F/2" in body:
                moved.append(self.advance_origin("feature/F/2"))  # moves after every check
            return real(argv, body)

        deps.gh = gh
        planned = self.plan(self.settings(delete_remote_branch=True), deps)
        self.assertEqual(["blocked", "delete", "delete"], [i.action for i in planned.items], planned.items)
        self.git("update-ref", "-d", "refs/heads/feature/F/3", cwd=self.origin)  # gone after the plan
        results = flowy_cleanup.execute(self.fdir, planned, deps, flowy_cleanup.open_log(self.fdir))
        self.assertEqual(["skipped", "failed", "gone"], [r.result for r in results], results)
        self.assertEqual(1, len(moved), "the refusal must come from updateRefs")
        self.assertIn("refused", results[1].error)
        self.assertEqual(ahead, self.origin_tip("feature/F/1"))
        self.assertEqual(moved[0], self.origin_tip("feature/F/2"))
        self.assertIn(("2", "failed"), [(e["task"], e["result"]) for e in self.log_lines()])

    def test_remote_protected_kept(self):
        kept = self.merged_task(1)
        self.merged_task(2)
        self.gh_cfg["protected"] = ["feature/F/1"]
        planned, results = self.run_cleanup(delete_remote_branch=True)
        item = self.remote_item(planned, "1")
        self.assertEqual("blocked", item.action, item)
        self.assertIn("protected", item.reason)
        self.assertEqual(kept, self.origin_tip("feature/F/1"))
        self.assertEqual("deleted", results["2", "remote_branch"].result, results)
        self.assertNotIn("feature/F/2", self.origin_heads())
        self.assertEqual(1, len(self.graphql_bodies()))

    def remote_item(self, planned, task):
        return next(i for i in planned.items if i.task == task and i.kind == "remote_branch")

    def test_epic_branch_only_after_feature_pr_merged(self):
        self.merged_task(1)
        head = self.git("rev-parse", "epic/F")
        self.feature_pr = 20
        self.pr(20, "epic/F", head, base=self.base, state="OPEN")
        planned, _ = self.run_cleanup()
        self.assertNotIn("delete", [i.action for i in self.feature_items(planned).values()], planned.items)
        self.assertIn("epic/F", self.heads())
        self.assertIn("epic/F", self.origin_heads())

        self.merge("epic/F", self.base)
        with self.subTest("merged into another branch"):
            self.pr(20, "epic/F", head, base="somewhere")
            planned, _ = self.run_cleanup(delete_local_branch=True, delete_remote_branch=True)
            items = self.feature_items(planned)
            self.assertEqual(["blocked", "blocked"], [i.action for i in items.values()], planned.items)
            for item in items.values():
                self.assertIn("base somewhere", item.reason)
            self.assertIn("epic/F", self.heads())
            self.assertIn("epic/F", self.origin_heads())

        self.pr(20, "epic/F", head, base=self.base)
        uses = {"open PR": lambda: self.gh_cfg.update(open=[{"number": 50, "headRefName": "x",
                                                             "baseRefName": "epic/F"}]),
                "unfinished task": lambda: self.task(7, "feature/F/7", stage="implementation", base="epic/F")}
        for name, use in uses.items():
            with self.subTest(name):
                use()
                planned, _ = self.run_cleanup()
                items = self.feature_items(planned)
                self.assertEqual({"local_branch", "remote_branch"}, set(items), planned.items)
                self.assertEqual(["blocked", "blocked"], [i.action for i in items.values()], items)
                self.assertIn("epic/F", self.heads())
                self.assertIn("epic/F", self.origin_heads())
                self.gh_cfg["open"] = []
                self.tasks.pop("7", None)

        planned, results = self.run_cleanup(delete_local_branch=True)
        self.assertEqual(["local_branch"], list(self.feature_items(planned)))
        self.assertEqual("deleted", results[None, "local_branch"].result, results)
        self.assertNotIn("epic/F", self.heads())
        self.assertIn("epic/F", self.origin_heads())

        planned, results = self.run_cleanup(delete_remote_branch=True)
        self.assertEqual(None, planned.items[-1].task, "task branches come first")
        self.assertEqual("gone", results["1", "remote_branch"].result, results)
        self.assertEqual("deleted", results[None, "remote_branch"].result, results)
        self.assertNotIn("epic/F", self.origin_heads())
        self.assertIn(self.base, self.origin_heads())

        planned, _ = self.run_cleanup()
        self.assertEqual(["gone", "gone"], [i.action for i in self.feature_items(planned).values()], planned.items)

    def test_open_draft_keeps_epic(self):
        self.merged_task(1)
        self.task(7, "feature/F/7", stage="implementation", base="epic/F")
        self.feature_pr = 20
        self.pr(20, "epic/F", self.git("rev-parse", "epic/F"), base=self.base, state="OPEN")
        planned, _ = self.run_cleanup(delete_local_branch=True, delete_remote_branch=True)
        self.assertEqual({}, self.feature_items(planned), planned.items)
        self.assertIn("epic/F", self.heads())
        self.assertIn("epic/F", self.origin_heads())

    def test_checked_out_after_plan_is_kept_remote(self):
        self.merged_task(1)
        head = self.git("rev-parse", "epic/F")
        self.feature_pr = 20
        self.pr(20, "epic/F", head, base=self.base)
        deps = self.deps()
        planned = self.plan(self.settings(delete_remote_branch=True), deps)
        self.assertEqual(["delete", "delete"], [i.action for i in planned.items], planned.items)
        self.git("worktree", "add", "-q", str(self.tmp / "wt1"), "feature/F/1")
        self.git("worktree", "add", "-q", str(self.tmp / "wt2"), "epic/F")
        results = flowy_cleanup.execute(self.fdir, planned, deps, flowy_cleanup.open_log(self.fdir))
        self.assertEqual(["skipped", "skipped"], [r.result for r in results], results)
        for result in results:
            self.assertIn("checked out", result.error)
        self.assertLessEqual({"feature/F/1", "epic/F"}, set(self.origin_heads()))

    def test_remote_protected_after_plan_is_kept(self):
        self.merged_task(1)
        deps = self.deps()
        planned = self.plan(self.settings(delete_remote_branch=True), deps)
        self.assertEqual("delete", self.remote_item(planned, "1").action, planned.items)
        self.gh_cfg["protected"] = ["feature/F/1"]
        self.save()
        results = flowy_cleanup.execute(self.fdir, planned, deps, flowy_cleanup.open_log(self.fdir))
        self.assertEqual(["skipped"], [r.result for r in results], results)
        self.assertIn("protected", results[0].error)
        self.assertIn("feature/F/1", self.origin_heads())

    def test_failed_feature_pr_read_is_reported(self):
        self.feature_pr = 20
        self.gh_cfg["fail"] = {"pr view 20": "request timed out"}
        for name in ("unfinished task", "branch gone"):
            with self.subTest(name):
                if name == "unfinished task":
                    self.task(7, "feature/F/7", stage="implementation", base="epic/F")
                else:
                    self.tasks.clear()
                    self.git("branch", "-q", "-D", "epic/F")
                    self.git("update-ref", "-d", "refs/heads/epic/F", cwd=self.origin)
                planned, results = self.run_cleanup(delete_local_branch=True, delete_remote_branch=True)
                self.assertTrue(planned.failed)
                items = self.feature_items(planned)
                self.assertEqual({"local_branch", "remote_branch"}, set(items), planned.items)
                for kind, item in items.items():
                    self.assertEqual("blocked", item.action, item)
                    self.assertIn("request timed out", item.reason)
                    self.assertIn("request timed out", results[None, kind].error)

    def test_failed_delete_others_continue_exit_nonzero(self):
        for n in (1, 2, 3):
            self.merged_task(n)
        self.gh_cfg["reject"] = ["feature/F/2"]
        self.configure(cleanup=ALL_ON)
        r = self.cli("--expect", self.dry_hash())
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertEqual({"feature/F/2"}, {b for b in self.origin_heads() if b.startswith("feature/")})
        self.assertEqual([], [b for b in self.heads() if b.startswith("feature/")])
        remote = {e["task"]: e for e in self.log_lines() if e["kind"] == "remote_branch"}
        self.assertEqual({"1": "deleted", "2": "failed", "3": "deleted"},
                         {task: e["result"] for task, e in remote.items()})
        self.assertIn("refused", remote["2"]["error"])
        self.assertRegex(r.stdout, r"failed .*remote_branch feature/F/2")
        # a refused compare-and-delete must never fall back to an unconditional delete
        self.assertNotIn("DELETE", (self.fake / "gh.log").read_text())

    def test_graphql_values_passed_as_variables(self):
        branch, sha, calls = 'feature/F/a"b\'c){x}', "a" * 40, []

        def gh(argv, body=None):
            calls.append((argv, body))
            return True, '{"data": {}}', ""

        self.assertEqual(("deleted", ""), flowy_cleanup.delete_remote("R_node", branch, sha, gh))
        self.assertEqual([["api", "graphql", "--input", "-"]], [argv for argv, _ in calls])
        body = json.loads(calls[0][1])
        self.assertEqual({"query", "variables"}, set(body))
        self.assertIn("updateRefs", body["query"])
        for value in (branch, sha, "R_node"):
            self.assertNotIn(value, body["query"])
        self.assertEqual({"input": {"repositoryId": "R_node", "refUpdates": [
            {"name": f"refs/heads/{branch}", "beforeOid": sha, "afterOid": "0" * 40}]}}, body["variables"])


class WorktreeTest(ExecuteCase):
    def wt_task(self, n, path=None, **fields):
        """A merged task with a clean worktree."""
        self.merged_task(n, **fields)
        return self.worktree(n, path)

    def item(self, plan, task, kind="worktree"):
        found = [i for i in plan.items if i.task == str(task) and i.kind == kind]
        self.assertEqual(1, len(found), f"task {task} {kind}: {plan.items}")
        return found[0]

    def assert_task(self, plan, task, action, reason=None):
        """The worktree and both branches of `task` share `action`."""
        for kind in ("worktree", "local_branch", "remote_branch"):
            item = self.item(plan, task, kind)
            self.assertEqual(action, item.action, item)
            if action == "blocked":
                self.assertTrue(item.reason, item)
        if reason:
            self.assertIn(reason, self.item(plan, task).reason)

    def run_plan(self, planned, deps):
        return flowy_cleanup.execute(self.fdir, planned, deps, flowy_cleanup.open_log(self.fdir))

    def recorded(self, n):
        return json.loads((self.fdir / "state.json").read_text())["tasks"][str(n)].get("worktree")

    def write_pid(self, n, pid):
        run = self.fdir / "tasks" / str(n) / ".run"
        run.mkdir(parents=True, exist_ok=True)
        (run / "coordinator.pid").write_text(str(pid))

    def test_dirty_wrong_path_detached_blocked(self):
        self.wt_task(1)
        dirty = self.wt_task(2)
        (dirty / "new").write_text("x\n")
        wrong = self.wt_task(3, path=self.tmp / "elsewhere")
        detached = self.wt_task(4)
        self.git("switch", "-q", "--detach", cwd=detached)
        ahead = self.wt_task(5)
        (ahead / "more").write_text("more\n")
        self.git("add", "-A", cwd=ahead)
        self.git("commit", "-q", "-m", "after the merge", cwd=ahead)
        deps = self.deps()
        planned = self.plan(deps=deps)
        self.assert_task(planned, 1, "delete")
        for n in (2, 3, 4, 5):
            self.assert_task(planned, n, "blocked")
        self.run_plan(planned, deps)
        self.assertFalse(self.worktree_path(1).exists())
        self.assertNotIn("feature/F/1", self.heads())
        for n, path in enumerate((dirty, wrong, detached, ahead), 2):
            self.assertTrue(path.is_dir(), path)
            self.assertIn(f"feature/F/{n}", self.heads())
            self.assertEqual(str(path), self.recorded(n))

    def test_in_use_or_unknown_liveness_blocked(self):
        self.wt_task(1)
        self.write_pid(1, os.getpid())
        self.wt_task(2, session="live-session")
        inside = self.wt_task(3) / "sub"
        inside.mkdir()  # an empty folder leaves the tree clean
        self.wt_task(4, session="dead-session")
        finished = subprocess.Popen(["true"])
        finished.wait()
        self.write_pid(4, finished.pid)  # a stale pid file is not a running agent
        self.wt_task(5)
        sleeper = subprocess.Popen(["sleep", "60"], cwd=inside)
        self.addCleanup(sleeper.wait)
        self.addCleanup(sleeper.kill)

        deps = self.deps()
        deps.live_sessions = lambda: {"LIVE-SESSION": ("LIVE-SESSION", None)}
        planned = self.plan(deps=deps)
        for n in (1, 2, 3):
            self.assert_task(planned, n, "blocked")
        for n in (4, 5):
            self.assert_task(planned, n, "delete")

        with self.subTest("no live session list"):
            unknown = self.plan(deps=self.deps())
            for n in (2, 4):
                self.assert_task(unknown, n, "blocked", "liveness unknown")
            self.assert_task(unknown, 5, "delete")

        with self.subTest("cwd scan fails"):
            with mock.patch.object(flowy_cleanup, "process_cwds", return_value=None):
                unscanned = self.plan(deps=deps)
            for n in (4, 5):
                self.assert_task(unscanned, n, "blocked", "liveness unknown")

        self.run_plan(planned, deps)
        for n in (1, 2, 3):
            self.assertTrue(self.worktree_path(n).is_dir(), n)
            self.assertIn(f"feature/F/{n}", self.heads())
        for n in (4, 5):
            self.assertFalse(self.worktree_path(n).exists(), n)

    def test_ignored_files_listed(self):
        self.ignore(".env", "__pycache__/")
        tree = self.wt_task(1)
        self.assertEqual([], flowy_cleanup.ignored_files(tree, self.deps().git))
        (tree / ".env").write_text("A=1\n")
        (tree / "__pycache__").mkdir()
        (tree / "__pycache__" / "a.pyc").write_bytes(b"x")
        expected = [".env", "__pycache__/a.pyc"]
        self.assertEqual(expected, sorted(flowy_cleanup.ignored_files(tree, self.deps().git)))
        self.configure(cleanup=ALL_ON)
        r = self.cli("--dry-run", "--json")
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        item = next(i for i in json.loads(r.stdout)["items"] if i["kind"] == "worktree")
        self.assertEqual(("delete", expected), (item["action"], sorted(item["ignored"])), item)
        r = self.cli("--dry-run")
        for name in expected:
            self.assertIn(name, r.stdout)

    def test_file_appearing_after_dry_run_aborts(self):
        self.ignore(".env")
        tree = self.wt_task(1)
        self.configure(cleanup=ALL_ON)
        digest = self.dry_hash()
        (tree / ".env").write_text("A=1\n")
        before = self.refs()
        r = self.cli("--expect", digest)
        self.assertEqual(3, r.returncode, r.stdout + r.stderr)
        self.assertTrue((tree / ".env").exists())
        self.assertEqual(before, self.refs())
        self.assertEqual([], self.log_lines())

    def test_worktree_field_cleared(self):
        self.ignore("__pycache__/")
        tree = self.wt_task(1)
        (tree / "__pycache__").mkdir()
        (tree / "__pycache__" / "a.pyc").write_bytes(b"x")
        missing = self.wt_task(2)
        shutil.rmtree(missing)  # deleted without `git worktree remove`
        self.configure(cleanup=ALL_ON)
        r = self.cli("--expect", self.dry_hash())
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertFalse(tree.exists())
        listed = self.git("worktree", "list", "--porcelain")
        for n in (1, 2):
            self.assertFalse(self.recorded(n), n)
            self.assertNotIn(f"ws-F-{n}", listed)
            self.assertNotIn(f"feature/F/{n}", self.heads())
        done = [e["kind"] for e in self.log_lines() if e["task"] == "1"]
        self.assertEqual(["worktree", "local_branch", "remote_branch"], done)

    def test_recheck_before_each_removal(self):
        self.ignore(".env")
        for n in (1, 2, 3, 4):
            self.wt_task(n)
        deps = self.deps()
        planned = self.plan(deps=deps)
        for n in (1, 2, 3, 4):
            self.assert_task(planned, n, "delete")
        real, removals = deps.git, []

        def git(argv):
            if "worktree" in argv and "remove" in argv:
                if not removals:  # the other trees change after the plan and the first removal
                    (self.worktree_path(2) / "new").write_text("x\n")
                    (self.worktree_path(3) / ".env").write_text("A=1\n")
                    self.write_pid(4, os.getpid())
                removals.append(argv)
            return real(argv)

        deps.git = git
        results = {(r.item.task, r.item.kind): r for r in self.run_plan(planned, deps)}
        self.assertEqual(1, len(removals), removals)
        self.assertNotIn("--force", removals[0])
        self.assertNotIn("-f", removals[0])
        self.assertEqual("deleted", results["1", "worktree"].result)
        self.assertFalse(self.worktree_path(1).exists())
        for n in (2, 3, 4):
            result = results[str(n), "worktree"]
            self.assertEqual("skipped", result.result, result)
            self.assertTrue(result.error, result)
            self.assertNotEqual("deleted", results[str(n), "local_branch"].result)
            self.assertTrue(self.worktree_path(n).is_dir(), n)
            self.assertIn(f"feature/F/{n}", self.heads())
            self.assertTrue(self.recorded(n), n)

    def test_busy_state_lock_is_logged_and_next_task_runs(self):
        self.wt_task(1)
        self.wt_task(2)
        deps = self.deps()
        planned = self.plan(deps=deps)

        def update_state(fn):
            raise SystemExit(2)  # what flowy-state does when .state.lock stays busy

        deps.update_state = update_state
        results = {(r.item.task, r.item.kind): r for r in self.run_plan(planned, deps)}
        for n in (1, 2):
            result = results[str(n), "worktree"]
            self.assertEqual("deleted", result.result, result)
            self.assertIn("not cleared", result.error)
            self.assertFalse(self.worktree_path(n).exists(), n)
        logged = [e["task"] for e in self.log_lines() if e["kind"] == "worktree" and "not cleared" in e["error"]]
        self.assertEqual(["1", "2"], logged)

    def test_failed_read_of_a_worktree_marks_the_plan_failed(self):
        self.wt_task(1)
        self.wt_task(2)
        for command in ("status", "ls-files"):
            with self.subTest(command):
                deps = self.deps()
                real = deps.git

                def git(argv):
                    if command in argv and str(self.worktree_path(1)) in argv:
                        return 128, "", "fatal: broken"
                    return real(argv)

                deps.git = git
                planned = self.plan(deps=deps)
                self.assertTrue(planned.failed)
                self.assertIn(f"git {command} failed", " ".join(planned.errors))
                self.assert_task(planned, 1, "blocked", f"git {command} failed")
                self.assert_task(planned, 2, "delete")

    def test_dirty_worktree_is_not_a_failed_plan(self):
        (self.wt_task(1) / "new").write_text("x\n")
        planned = self.plan()
        self.assert_task(planned, 1, "blocked", "dirty")
        self.assertFalse(planned.failed)

    def test_unreadable_state_is_failed_for_every_item(self):
        self.wt_task(1)
        self.merged_task(2)
        deps = self.deps()
        planned = self.plan(deps=deps)
        (self.fdir / "state.json").write_text("{")
        planned.items = [i for i in planned.items if i.kind != "remote_branch"
                         and (i.task, i.kind) != ("1", "local_branch")]
        results = {(r.item.task, r.item.kind): r.result for r in self.run_plan(planned, deps)}
        self.assertEqual({("1", "worktree"): "failed", ("2", "local_branch"): "failed"}, results)

    def test_branches_of_a_busy_task_without_worktree_blocked(self):
        self.merged_task(1)
        self.write_pid(1, os.getpid())
        self.merged_task(2, session="some-session")
        self.merged_task(3)
        deps = self.deps()  # no live session list
        planned = self.plan(deps=deps)
        self.assert_actions(planned, 1, "blocked", "an agent of the task is running")
        self.assert_actions(planned, 2, "blocked", "liveness unknown")
        self.assert_actions(planned, 3, "delete")
        self.write_pid(3, os.getpid())  # appears after the plan
        results = {(r.item.task, r.item.kind): r for r in self.run_plan(planned, deps)}
        for kind in ("local_branch", "remote_branch"):
            self.assertEqual("skipped", results["3", kind].result, results["3", kind])
            self.assertIn("running", results["3", kind].error)
        for n in (1, 2, 3):
            self.assertIn(f"feature/F/{n}", self.heads())

    def test_session_changed_after_plan_is_refused(self):
        self.wt_task(1, session="old-session")
        self.merged_task(2)
        self.wt_task(3)
        shutil.rmtree(self.worktree_path(3))
        deps = self.deps()
        deps.live_sessions = lambda: {}
        planned = self.plan(deps=deps)
        for n in (1, 2, 3):
            self.tasks[str(n)]["session"] = "resumed-session"  # not in the list of the plan
        self.save()
        results = {(r.item.task, r.item.kind): r for r in self.run_plan(planned, deps)}
        for key in (("1", "worktree"), ("2", "local_branch"), ("2", "remote_branch"), ("3", "worktree")):
            self.assertEqual("skipped", results[key].result, results[key])
            self.assertIn("session", results[key].error)
        self.assertTrue(self.worktree_path(1).is_dir())
        self.assertTrue(self.recorded(3))
        for n in (1, 2, 3):
            self.assertIn(f"feature/F/{n}", self.heads())

    def test_partially_removed_worktree_is_reported(self):
        tree = self.wt_task(1)
        deps = self.deps()
        planned = self.plan(deps=deps)
        real = deps.git

        def git(argv):
            if argv[:2] == ["worktree", "remove"]:
                (tree / ".git").unlink()  # git drops the registration, the files stay
                real(["worktree", "prune"])
                return 255, "", "error: failed to delete: Directory not empty"
            return real(argv)

        deps.git = git
        result = next(r for r in self.run_plan(planned, deps) if r.item.kind == "worktree")
        self.assertEqual("failed", result.result, result)
        self.assertIn("partially removed", result.error)
        self.assertIn(str(tree), result.error)
        self.assertIn("feature/F/1", self.heads())

    def test_worktree_remove_has_no_timeout(self):
        git = flowy_state().cleanup_git(self.repo)
        with mock.patch.object(subprocess, "run") as run:
            git(["worktree", "remove", "x"])
            git(["worktree", "list"])
        self.assertEqual([None, 60], [c.kwargs["timeout"] for c in run.call_args_list])

    def test_non_utf8_names_do_not_crash(self):
        blob = self.tmp / "blob"
        blob.write_bytes(b"bad\xff\0")
        oid = self.git("hash-object", "-w", str(blob))
        rc, out, _ = flowy_state().cleanup_git(self.repo)(["cat-file", "blob", oid])
        self.assertEqual((0, "bad\udcff\0"), (rc, out))
        self.wt_task(1)
        deps = self.deps()
        real = deps.git
        deps.git = lambda argv: (0, out, "") if "ls-files" in argv else real(argv)
        settings = self.settings()
        planned = self.plan(settings, deps)
        self.assertEqual(["bad\udcff"], self.item(planned, 1).ignored)
        flowy_cleanup.render(planned).encode()
        flowy_cleanup.as_json(planned, settings).encode()
        results = self.run_plan(planned, deps)
        self.assertEqual("deleted", results[0].result, results[0])
        flowy_cleanup.render_results(results).encode()

    def test_uncleared_record_exits_non_zero(self):
        tree = self.wt_task(1)
        self.configure(cleanup=ALL_ON)
        digest = self.dry_hash()
        self.env["FLOWY_STATE_LOCK_TIMEOUT"] = "0"
        with open(self.fdir / ".state.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            r = self.cli("--expect", digest)
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"deleted .*worktree .*not cleared")
        self.assertFalse(tree.exists())

    def test_live_sessions_are_read_again_at_each_recheck(self):
        self.wt_task(1, session="s1")
        self.merged_task(2, session="s2")
        self.wt_task(3, session="s3")
        shutil.rmtree(self.worktree_path(3))
        live = {}
        deps = self.deps()
        deps.live_sessions = lambda: dict(live)
        planned = self.plan(deps=deps)
        live.update({"S1": None, "S2": None, "S3": None})  # resumed after the plan
        results = {(r.item.task, r.item.kind): r for r in self.run_plan(planned, deps)}
        for key in (("1", "worktree"), ("2", "local_branch"), ("2", "remote_branch"), ("3", "worktree")):
            self.assertEqual("skipped", results[key].result, results[key])
            self.assertIn("running", results[key].error)

    def test_replace_ref_does_not_allow_delete(self):
        self.merged_task(1)
        head = self.git("rev-parse", "feature/F/1")
        self.git("switch", "-q", "feature/F/1")
        tip = self.commit("never merged")
        self.git("switch", "-q", self.base)
        self.push("feature/F/1")
        self.git("replace", "--graft", head, tip)  # fakes `tip is an ancestor of the PR head`
        self.git("merge-base", "--is-ancestor", tip, head)
        with self.assertRaises(RuntimeError):
            self.git("--no-replace-objects", "merge-base", "--is-ancestor", tip, head)
        deps = self.deps()
        planned = self.plan(self.settings(delete_local_branch=True, delete_remote_branch=True), deps)
        self.assert_actions(planned, 1, "blocked", "not contained")
        self.run_plan(planned, deps)
        self.assertEqual(tip, self.git("rev-parse", "feature/F/1"))


class StatusCase(ExecuteCase):
    def auto_cli(self, *args, fdir=None, save=False):
        return self.cli("--auto", *args, fdir=fdir, save=save)

    def status(self, fdir=None):
        """({task: status or None}, feature status or None) as recorded in state.json."""
        st = self.read_state(fdir)
        return ({n: (t.get("cleanup") or {}).get("status") for n, t in st["tasks"].items()},
                (st.get("cleanup") or {}).get("status"))

    def refresh(self, **cleanup):
        """`--status` under the `cleanup` settings, over the state as it is on disk."""
        self.configure(cleanup=cleanup or dict(ALL_ON))
        r = self.cli("--status", save=False)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        return self.status()

    def gh_calls(self):
        path = self.fake / "gh.log"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


class StatusTest(StatusCase):
    def test_status_per_task_and_feature(self):
        item = flowy_cleanup.Item
        sha = "a" * 40
        on = flowy_cleanup.Settings(delete_local_branch=True)

        def of(items, tasks, settings=on, results=()):
            planned = flowy_cleanup.Plan(items=items, sessions={n: "" for n in tasks})
            records, feature = flowy_cleanup.status_of(planned, list(results), settings, None)
            return {n: r["status"] for n, r in records.items()}, feature

        delete = item("1", "local_branch", "b1", sha, "delete")
        gone = item("2", "local_branch", "b2", None, "gone")
        blocked = item("3", "local_branch", "b3", sha, "blocked", "protected branch name")

        tasks, feature = of([], ["1", "2"], flowy_cleanup.Settings())
        self.assertEqual(({"1": "off", "2": "off"}, "off"), (tasks, feature["status"]))
        tasks, feature = of([], [])
        self.assertEqual(({}, "done"), (tasks, feature["status"]))
        tasks, feature = of([gone], ["2", "4"])  # task 4 has nothing to delete
        self.assertEqual(({"2": "done", "4": "done"}, "done"), (tasks, feature["status"]))
        tasks, feature = of([delete, gone], ["1", "2"])
        self.assertEqual(({"1": "pending", "2": "done"}, "pending"), (tasks, feature["status"]))
        tasks, feature = of([delete, gone, blocked], ["1", "2", "3"])
        self.assertEqual({"1": "pending", "2": "done", "3": "blocked"}, tasks)
        self.assertEqual("blocked", feature["status"])
        self.assertIn("protected branch name", feature["reason"])
        for result, status in (("deleted", "done"), ("gone", "done"), ("skipped", "blocked"),
                               ("failed", "blocked")):
            with self.subTest(result):
                error = "why" if status == "blocked" else ""
                tasks, feature = of([delete], ["1"], results=[flowy_cleanup.Result(delete, result, error)])
                self.assertEqual(({"1": status}, status), (tasks, feature["status"]))

        # the feature branch counts for the feature only
        own = item(None, "local_branch", "epic/F", sha, "delete")
        tasks, feature = of([gone, own], ["2"])
        self.assertEqual(({"2": "done"}, "pending"), (tasks, feature["status"]))

        # written by --status; only merged and released tasks have one; an unchanged status is not rewritten
        self.merged_task(1)
        self.merged_task(2, stage="released")
        self.merged_task(3, stage="closed")
        self.merged_task(4, stage="pr-review")
        self.save()
        before = self.refs()
        self.assertEqual(({"1": "pending", "2": "pending", "3": None, "4": None}, "pending"), self.refresh())
        self.assertEqual(before, self.refs())
        st = self.read_state()
        record = st["tasks"]["1"]["cleanup"]
        self.assertTrue(record["fingerprint"])
        self.assertLessEqual({"status", "reason", "fingerprint", "items"}, set(record))
        st["updated"] = "2000-01-01T00:00:00Z"
        (self.fdir / "state.json").write_text(json.dumps(st))
        self.refresh()
        self.assertEqual(st, self.read_state())
        self.assertEqual(({"1": "off", "2": "off", "3": None, "4": None}, "off"),
                         self.refresh(delete_local_branch=False))

    def test_settings_change_reopens_done(self):
        self.merged_task(1)
        self.save()
        self.assertEqual(({"1": "done"}, "done"), self.refresh(delete_worktree=True))
        first = self.read_state()["cleanup"]["fingerprint"]
        self.assertEqual(({"1": "pending"}, "pending"),
                         self.refresh(delete_worktree=True, delete_remote_branch=True))
        self.assertNotEqual(first, self.read_state()["cleanup"]["fingerprint"])

        self.feature_pr = 50
        self.pr(50, "epic/F", self.git("rev-parse", "epic/F"), base=self.base, state="OPEN")
        self.merge("feature/F/1", "epic/F")
        self.configure(cleanup=ALL_ON)
        r = self.cli("--expect", self.dry_hash())
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertEqual(({"1": "done"}, "done"), self.status(), "--expect records the status itself")
        self.assertEqual(({"1": "done"}, "done"), self.refresh())
        before = self.read_state()["cleanup"]["fingerprint"]
        self.pr(50, "epic/F", self.git("rev-parse", "epic/F"), base=self.base)
        (self.fake / "gh.json").write_text(json.dumps(self.gh_cfg))
        self.assertEqual(({"1": "done"}, "pending"), self.refresh())
        self.assertNotEqual(before, self.read_state()["cleanup"]["fingerprint"])


class AutoTest(StatusCase):
    def test_auto_pass_respects_setting_and_logs_automatic(self):
        self.merged_task(1)
        self.save()
        other = self.feature("G", 70)
        self.configure(cleanup={**ALL_ON, "auto": False})
        before = self.refs()
        for fdir in (self.fdir, other):
            r = self.auto_cli(fdir=fdir)
            self.assertEqual(0, r.returncode, r.stdout + r.stderr)
            self.assertEqual(({"1": "pending"}, "pending"), self.status(fdir))
            self.assertFalse((fdir / "cleanup.log").exists())
        self.assertEqual(before, self.refs())

        self.configure(cleanup={**ALL_ON, "auto": True})
        for fdir, name in ((self.fdir, "F"), (other, "G")):
            r = self.auto_cli("--budget", "30", fdir=fdir)
            self.assertEqual(0, r.returncode, r.stdout + r.stderr)
            self.assertNotIn(f"feature/{name}/1", self.heads())
            entries = [json.loads(line) for line in (fdir / "cleanup.log").read_text().splitlines()]
            self.assertEqual([("deleted", True)] * 2, [(e["result"], e["auto"]) for e in entries])
            self.assertEqual(({"1": "done"}, "done"), self.status(fdir))

        # `auto` from the global file only; a malformed global file stops the pass before it touches anything
        self.save()
        third = self.feature("H", 71)
        self.configure(cleanup=ALL_ON)
        path = self.write_global("cleanup: [\n")
        before = self.refs()
        r = self.auto_cli("--budget", "30", fdir=third)
        self.assertEqual(1, r.returncode, r.stdout + r.stderr)
        self.assertIn(str(path), r.stderr)
        self.assertEqual(before, self.refs(), "nothing deleted")
        self.assertFalse((third / "cleanup.log").exists())
        self.write_global("cleanup:\n  auto: true\n")
        r = self.auto_cli("--budget", "30", fdir=third)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertNotIn("feature/H/1", self.heads())
        self.assertEqual(({"1": "done"}, "done"), self.status(third))

    def test_auto_blocks_on_non_disposable_ignored_file(self):
        self.ignore(".env", "__pycache__/")
        for n in (1, 2):
            self.merged_task(n)
        trees = {n: self.worktree(n) for n in (1, 2)}
        (trees[1] / ".env").write_text("SECRET=1\n")
        (trees[2] / "__pycache__").mkdir()
        (trees[2] / "__pycache__" / "x.pyc").write_text("x")
        self.configure(cleanup={**ALL_ON, "auto": True})
        r = self.auto_cli(save=True)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertTrue((trees[1] / ".env").is_file())
        self.assertIn("feature/F/1", self.heads())
        self.assertFalse(trees[2].exists())
        self.assertNotIn("feature/F/2", self.heads())
        self.assertEqual(({"1": "blocked", "2": "done"}, "blocked"), self.status())
        self.assertIn("ignored", self.read_state()["tasks"]["1"]["cleanup"]["reason"])

        calls = len(self.log_lines())
        r = self.auto_cli()
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertEqual(calls, len(self.log_lines()), "the same block is logged once")

    def test_auto_rechecks_merged_pr(self):
        self.merged_task(1, pr_extra={"state": "OPEN"})
        self.configure(cleanup={**ALL_ON, "auto": True})
        self.save()
        before = self.refs()
        r = self.auto_cli()
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertEqual(before, self.refs())
        self.assertEqual(({"1": "blocked"}, "blocked"), self.status())
        self.assertIn("not merged", self.read_state()["tasks"]["1"]["cleanup"]["reason"])

    def test_interval_backoff_counts_gh_calls(self):
        self.merged_task(1, pr_extra={"state": "OPEN"})
        self.configure(cleanup={**ALL_ON, "auto": True})
        self.save()

        def run(code=0):
            start = len(self.gh_calls())
            r = self.auto_cli()
            self.assertEqual(code, r.returncode, r.stdout + r.stderr)
            return self.gh_calls()[start:]

        self.assertTrue(run())
        item = self.read_state()["tasks"]["1"]["cleanup"]["items"]["remote_branch"]
        self.assertLessEqual({"tip", "pr", "settings_hash", "reason", "blocked_by"}, set(item))
        self.assertEqual(("11", "rule"), (str(item["pr"]), item["blocked_by"]))
        for _ in range(2):
            self.assertEqual([], run())
        self.assertEqual(({"1": "blocked"}, "blocked"), self.status())
        self.assertEqual(2, len(self.log_lines()), "one line per blocked item")

        self.configure(cleanup={**ALL_ON, "auto": True, "disposable": ["x"]})  # other settings: read again
        self.assertTrue(run())
        self.git("switch", "-q", "feature/F/1")  # another local tip: read again
        self.commit("more")
        self.git("switch", "-q", self.base)
        self.assertTrue(run())

        self.gh_cfg["fail"] = {"pr view 11": "HTTP 500: boom"}
        (self.fake / "gh.json").write_text(json.dumps(self.gh_cfg))
        self.configure(cleanup={**ALL_ON, "auto": True})
        logged = len(self.log_lines())
        for _ in range(3):
            self.assertIn(["pr", "view"], [c[:2] for c in run(code=1)])
        added = self.log_lines()[logged:]
        self.assertEqual(["local_branch", "remote_branch"], [e["kind"] for e in added], "a new reason is logged once")
        self.assertTrue(all("HTTP 500" in e["error"] for e in added), added)
        item = self.read_state()["tasks"]["1"]["cleanup"]["items"]["remote_branch"]
        self.assertEqual("error", item["blocked_by"])

    def reads(self, *args, code=0):
        """The gh calls of one `--auto` run."""
        start = len(self.gh_calls())
        r = self.auto_cli(*args)
        self.assertEqual(code, r.returncode, r.stdout + r.stderr)
        return self.gh_calls()[start:]

    def item(self, task, kind):
        return self.read_state()["tasks"][task]["cleanup"]["items"].get(kind)

    def test_local_blocks_are_not_read_again(self):
        self.merged_task(1)
        self.merged_task(2, session="S1")  # no agterm here: liveness unknown
        self.merged_task(3)
        trees = [self.tmp / "other-1", self.tmp / "other-3"]  # not recorded: the branches are checked out
        for n, tree in zip((1, 3), trees):
            self.git("worktree", "add", "-q", str(tree), f"feature/F/{n}")
        self.git("push", "-q", "origin", ":feature/F/3")  # already gone on GitHub
        self.configure(cleanup={**ALL_ON, "auto": True})
        self.save()

        self.assertTrue(self.reads())
        self.assertIn("checked out", self.item("1", "remote_branch")["reason"])
        self.assertIn("liveness unknown", self.item("2", "remote_branch")["reason"])
        self.assertEqual("local", self.item("1", "remote_branch")["blocked_by"])
        self.assertEqual("local", self.item("2", "local_branch")["blocked_by"])
        self.assertIsNone(self.item("3", "remote_branch"), "a branch gone on GitHub is done")
        records = [self.read_state()["tasks"][n]["cleanup"] for n in ("1", "2")]
        gone = [["api", "repos/o/r/branches/feature/F/3"]]  # no block to reuse for it
        for _ in range(2):
            self.assertEqual(gone, self.reads())
        self.assertEqual(records, [self.read_state()["tasks"][n]["cleanup"] for n in ("1", "2")])

        self.git("worktree", "remove", str(trees[0]))  # the condition is gone: read and delete
        self.assertTrue(self.reads())
        self.assertNotIn("feature/F/1", self.heads())

    def test_checked_out_feature_branch_is_not_read_again(self):
        self.feature_pr = 50
        self.pr(50, "epic/F", self.git("rev-parse", "epic/F"), base=self.base)
        self.git("worktree", "add", "-q", str(self.tmp / "epic"), "epic/F")
        self.configure(cleanup={**ALL_ON, "auto": True})
        self.save()
        self.assertTrue(self.reads())
        self.assertEqual([], self.reads())
        self.assertEqual("blocked", self.status()[1])

    def test_no_enabled_target_records_off_without_planning(self):
        self.merged_task(1)
        self.save()
        st = self.read_state()
        (self.fdir / "state.json").write_text(json.dumps(dict(st, repo=str(self.tmp / "missing"))))
        for cleanup, args in ((None, ("--status",)), ({"auto": True}, ("--auto",))):
            self.configure(cleanup=cleanup)
            r = self.cli(*args, save=False)
            self.assertEqual(0, r.returncode, r.stdout + r.stderr)
            self.assertEqual(({"1": "off"}, "off"), self.status())
        self.assertEqual([], self.gh_calls())
        self.assertTrue(flowy_cleanup.settled(self.read_state(), flowy_cleanup.load_settings(self.fdir)))

    def test_unreadable_plan_is_not_cached(self):
        self.merged_task(1)
        self.configure(cleanup={**ALL_ON, "auto": True})
        self.save()
        (self.fdir / "1_plan.md").write_bytes(b"\xff\xfe")
        self.reads()
        self.assertEqual("local", self.item("1", "local_branch")["blocked_by"])
        (self.fdir / "1_plan.md").unlink()
        self.reads()
        self.assertNotIn("feature/F/1", self.heads())

    def test_git_names_change_ends_reuse(self):
        self.merged_task(1, pr_extra={"state": "OPEN"})
        self.configure(cleanup={**ALL_ON, "auto": True})
        self.save()
        self.assertTrue(self.reads())
        self.assertEqual([], self.reads())
        self.configure(cleanup={**ALL_ON, "auto": True}, git={"base": self.base, "integration": "dev"})
        self.assertTrue(self.reads())

    def test_gone_worktree_is_pending_until_cleared(self):
        gone = flowy_cleanup.Item("1", "worktree", "/nowhere", None, "gone")
        records, feature = flowy_cleanup.status_of(
            flowy_cleanup.Plan(items=[gone], sessions={"1": ""}), [],
            flowy_cleanup.Settings(delete_worktree=True), None)
        self.assertEqual(("pending", "pending"), (records["1"]["status"], feature["status"]))

    def test_feature_pr_of_another_branch_settles(self):
        self.merged_task(1)
        self.save()
        self.refresh(delete_local_branch=True)
        st = self.read_state()
        settings = flowy_cleanup.load_settings(self.fdir)
        records, feature = flowy_cleanup.status_of(flowy_cleanup.Plan(sessions={"1": ""}), [], settings, None)
        st["tasks"]["1"]["cleanup"], st["cleanup"] = records["1"], feature
        self.assertTrue(flowy_cleanup.settled(dict(st, branch="other", pr="90", _dir=self.fdir), settings))
        self.assertFalse(flowy_cleanup.settled(dict(st, pr="90", _dir=self.fdir), settings))

    def test_status_reports_warnings_and_a_failed_write(self):
        self.merged_task(1)
        self.save()
        self.configure(cleanup={"delete_local_branch": True, "auto": "yes"})
        for flag in ("--status", "--auto"):
            r = self.cli(flag)
            self.assertEqual(0, r.returncode, r.stdout + r.stderr)
            self.assertIn("warning: ", r.stderr)
            self.assertIn("auto", r.stderr)
        (self.fdir / ".state.lock").unlink(missing_ok=True)
        (self.fdir / ".state.lock").mkdir()  # state cannot be written
        for flag in ("--status", "--auto"):
            r = self.cli(flag)
            self.assertEqual(1, r.returncode, r.stdout + r.stderr)
            self.assertIn("not written", r.stderr)

    def test_rule_block_is_read_again_after_a_day(self):
        self.merged_task(1, pr_extra={"state": "OPEN"})
        settings = self.settings()
        deps = self.deps()
        planned = self.plan(settings, deps)
        records, _ = flowy_cleanup.status_of(planned, [], settings, None)
        previous = self.state()
        previous["tasks"]["1"]["cleanup"] = records["1"]
        now = time.time()
        for later, reads in ((3600, False), (25 * 3600, True)):
            with self.subTest(later):
                start = len(self.gh_calls())
                with mock.patch.object(flowy_cleanup.time, "time", return_value=now + later):
                    again = flowy_cleanup.plan(self.fdir, self.state(), settings, deps,
                                               previous=previous)
                self.assertEqual(reads, len(self.gh_calls()) > start)
                self.assertEqual(["blocked", "blocked"], [i.action for i in again.items])

    def test_time_budget_stops_between_items(self):
        for n in (1, 2):
            self.merged_task(n)
        settings = self.settings(delete_local_branch=True)
        deps = self.deps()
        planned = self.plan(settings, deps)
        clock = [0.0]
        real = deps.git

        def git(argv):
            if argv[0] == "update-ref":
                clock[0] = 100.0  # the first deletion uses up the budget
            return real(argv)

        deps.git = git
        with mock.patch.object(flowy_cleanup.time, "monotonic", lambda: clock[0]):
            results = flowy_cleanup.execute(self.fdir, planned, deps, flowy_cleanup.open_log(self.fdir),
                                            budget=10, auto=True)
        self.assertEqual(["deleted"], [r.result for r in results], results)
        self.assertIn("feature/F/2", self.heads())
        records, feature = flowy_cleanup.status_of(planned, results, settings, None)
        self.assertEqual(("done", "pending", "pending"),
                         (records["1"]["status"], records["2"]["status"], feature["status"]))

        self.configure(cleanup={**ALL_ON, "auto": True})
        before = self.refs()
        r = self.auto_cli("--budget", "0", save=True)
        self.assertEqual(0, r.returncode, r.stdout + r.stderr)
        self.assertEqual(before, self.refs())
        self.assertEqual(({"1": "pending", "2": "pending"}, "pending"), self.status())

    def test_auto_refused_per_agent_marker(self):
        self.merged_task(1)
        self.configure(cleanup={**ALL_ON, "auto": True})
        self.save()
        before = (self.refs(), (self.fdir / "state.json").read_text())
        for marker in AGENT_VARS:
            with self.subTest(marker), mock.patch.dict(self.env, {marker: "1"}):
                r = self.auto_cli()
                self.assertEqual(2, r.returncode, r.stdout + r.stderr)
                self.assertIn("agent session", r.stderr)
                self.assertIn(marker, r.stderr)
                self.assertEqual(before, (self.refs(), (self.fdir / "state.json").read_text()))
                self.assertFalse((self.fdir / "cleanup.log").exists())


if __name__ == "__main__":
    unittest.main()
