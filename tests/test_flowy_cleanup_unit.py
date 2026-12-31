"""bin/flowy_cleanup.py settings and plan rules against scripted git and gh answers (no repo, no gh, no yq).

The real-git ancestry, fetch, stacked-PR, worktree, execution, status and CLI cases stay in
tests/test_flowy_cleanup.py.
"""
import json
import os
import pathlib
import subprocess
import tempfile
import unittest
import urllib.parse
from unittest import mock

from tests.cleanup_case import ALL_ON, REPO
from tests.state_helper import write_state
import flowy_cleanup  # noqa: E402  (bin/ is on sys.path after the import above)
import flowy_config  # noqa: E402

DISPOSABLE = ["__pycache__", "*.pyc", ".pytest_cache", ".ruff_cache", ".mypy_cache", "node_modules", ".venv",
              "build", "dist", "target"]
FLAGS = ("delete_worktree", "delete_local_branch", "delete_remote_branch", "auto")


def fake_yq(argv, input=None, **kwargs):
    """`yq` on JSON text (JSON is YAML): the three calls flowy_cleanup and flowy_config make."""
    assert argv[0] == "yq", argv
    text = input.decode() if isinstance(input, bytes) else input
    if text is None:
        path = pathlib.Path(argv[-1])
        try:
            text = path.read_text()
        except OSError as e:
            return subprocess.CompletedProcess(argv, 1, "", str(e))
    try:
        data = json.loads(text)
    except ValueError as e:
        return subprocess.CompletedProcess(argv, 1, "" if kwargs.get("text") else b"",
                                           str(e) if kwargs.get("text") else str(e).encode())
    expression = next((a.split("=", 1)[1] for a in argv if a.startswith("--expression=")), ".")
    for part in expression.strip(".").split(".") if expression != "." else ():
        data = data.get(part) if isinstance(data, dict) else None
    if "-r" in argv:
        out = str(data)
    else:
        out = json.dumps(data)
    return subprocess.CompletedProcess(argv, 0, out if kwargs.get("text") else out.encode(), "" if kwargs.get("text") else b"")


class FakeRepo:
    """Scripted answers of `git` (in the service repo) and `gh`, shaped like tests.cleanup_case.FAKE_GH."""

    def __init__(self, root, base="main"):
        self.root = root
        self.base = base
        self.count = 0
        self.local = {}  # branch -> tip
        self.remote = {}  # branch -> tip
        self.ancestors = {}  # sha -> shas it contains
        self.missing = set()  # commits this clone does not have
        self.checked_out = []  # branches of other worktrees
        self.git_fail = {}  # git command -> rc
        self.cfg = {"default_branch": base, "prs": {}, "open": [], "protected": [], "fail": {}}
        self.git_calls, self.gh_calls = [], []

    def sha(self):
        self.count += 1
        return f"{self.count:040x}"

    def branch(self, name, push=True):
        tip = self.sha()
        self.local[name] = tip
        if push:
            self.remote[name] = tip
        return tip

    def pr(self, n, head, sha, base="epic/F", **extra):
        self.cfg["prs"][str(n)] = {
            "state": "MERGED", "headRefName": head, "headRefOid": sha, "baseRefName": base,
            "mergeCommit": {"oid": sha}, "isCrossRepository": False,
            "url": f"https://github.com/{REPO}/pull/{n}", **extra}

    def git(self, argv):
        argv = list(argv)
        self.git_calls.append(argv)
        command = argv[1] if argv[:1] == ["--no-replace-objects"] else argv[0]
        if command in self.git_fail:
            return self.git_fail[command], "", "boom"
        if argv[:2] == ["config", "--get"]:
            return 0, f"https://github.com/{REPO}.git\n", ""
        if argv[0] == "for-each-ref":
            return 0, "".join(f"{tip} refs/heads/{name}\n" for name, tip in self.local.items()), ""
        if argv[:2] == ["worktree", "list"]:
            lines = [f"worktree {self.root / 'repo'}", f"HEAD {self.local.get(self.base, '0' * 40)}",
                     f"branch refs/heads/{self.base}", ""]
            for i, name in enumerate(self.checked_out):
                lines += [f"worktree {self.root / f'other{i}'}", f"HEAD {self.local.get(name, '0' * 40)}",
                          f"branch refs/heads/{name}", ""]
            return 0, "\n".join(lines) + "\n", ""
        if argv[0] == "rev-parse" and "--git-common-dir" in argv:
            return 0, str(self.root / "repo" / ".git") + "\n", ""
        if argv[:2] == ["check-ref-format", "--branch"]:
            return (0, argv[2] + "\n", "") if self.valid(argv[2]) else (128, "", "fatal")
        if argv[0] == "check-ref-format":
            return (0, "", "") if self.valid(argv[1].removeprefix("refs/heads/")) else (1, "", "")
        if argv[:2] == ["cat-file", "-e"]:
            return (1 if argv[2].split("^")[0] in self.missing else 0), "", ""
        if "merge-base" in argv:
            commit, head = argv[-2:]
            return (0 if commit == head or commit in self.ancestors.get(head, ()) else 1), "", ""
        if argv[0] == "fetch":
            self.missing.clear()
            return 0, "", ""
        raise AssertionError(f"unscripted git call: {argv}")

    @staticmethod
    def valid(name):
        return not (name.startswith("-") or ".." in name or name.endswith(".lock") or " " in name)

    def gh(self, argv, body=None):
        argv = list(argv)
        self.gh_calls.append(argv)
        joined = " ".join(argv)
        for key, message in self.cfg["fail"].items():
            if joined.endswith(key[:-1]) if key.endswith("$") else key in joined:
                return False, "", message

        def opt(name):
            for i, a in enumerate(argv):
                if a == name:
                    return argv[i + 1]
            return None

        if argv[:2] == ["pr", "view"]:
            pr = self.cfg["prs"].get(argv[2].rstrip("/").rsplit("/", 1)[-1])
            if pr is None:
                return False, "", "GraphQL: Could not resolve to a PullRequest"
            return True, json.dumps(pr), ""
        if argv[:2] == ["pr", "list"]:
            head, base = opt("--head") or opt("-H"), opt("--base") or opt("-B")
            return True, json.dumps([p for p in self.cfg["open"]
                                     if (head is None or p["headRefName"] == head)
                                     and (base is None or p["baseRefName"] == base)]), ""
        if argv[0] == "api":
            path = next(a for a in argv[1:] if a.startswith("repos/")).removeprefix("repos/")
            if path == REPO and opt("--jq") == ".node_id":
                return True, "R_node\n", ""
            if path == REPO:
                return True, json.dumps({"default_branch": self.cfg["default_branch"]}), ""
            if path.startswith(f"{REPO}/branches/"):
                name = urllib.parse.unquote(path[len(f"{REPO}/branches/"):])
                if name not in self.remote:
                    return False, "", "gh: Branch not found (HTTP 404)"
                return True, json.dumps({"name": name, "protected": name in self.cfg["protected"],
                                         "commit": {"sha": self.remote[name]}}), ""
        return False, "", "unscripted gh call"


class UnitCase(unittest.TestCase):
    base = "main"

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        self.ws = self.tmp / "workspaces" / "ws"
        self.fdir = self.ws / "features" / "F"
        self.fdir.mkdir(parents=True)
        self.xdg = self.tmp / "xdg"
        for patcher in (mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.xdg)}),
                        mock.patch.object(subprocess, "run", side_effect=fake_yq)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.repo = FakeRepo(self.tmp, self.base)
        self.tasks = {}
        self.configure()
        self.save()

    def configure(self, cleanup=None, git=None):
        cfg = {"git": git or {"base": self.base}, "github": {"repo": REPO}, "repo": str(self.tmp / "repo")}
        if cleanup is not None:
            cfg["cleanup"] = cleanup
        (self.ws / "flowy.yaml").write_text(json.dumps(cfg))

    def write_global(self, content):
        """The global settings file: a dict (as JSON, which is YAML) or raw text."""
        path = self.xdg / "flowy" / "config.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content))
        return path

    def task(self, n, branch, stage="merged", pr=None, **fields):
        self.tasks[str(n)] = {"stage": stage, "branch": branch, **({"pr": str(pr)} if pr else {}), **fields}

    def merged_task(self, n, branch=None, stage="merged", pr_extra=None, **fields):
        """A task whose branch tip is the head of its merged PR into epic/F."""
        branch = branch or f"feature/F/{n}"
        sha = self.repo.branch(branch)
        self.repo.pr(10 + n, branch, sha, **(pr_extra or {}))
        self.task(n, branch, stage=stage, pr=10 + n, **fields)
        return sha

    def state(self):
        return {"feature": "F", "stage": "in-progress", "repo": str(self.tmp / "repo"), "github_repo": REPO,
                "branch": "epic/F", "tasks": self.tasks}

    def save(self):
        write_state(self.fdir, self.state())

    def deps(self, repo=None):
        repo = repo or self.repo
        return flowy_cleanup.Deps(repo.gh, repo.git, None, None)

    def settings(self, **cleanup):
        self.configure(cleanup=cleanup or dict(ALL_ON))
        return flowy_cleanup.load_settings(self.fdir)

    def plan(self, settings=None, deps=None):
        settings = settings or self.settings()
        self.save()
        return flowy_cleanup.plan(self.fdir, self.state(), settings, deps or self.deps())

    def items(self, plan, task):
        found = {i.kind: i for i in plan.items if i.task == str(task)}
        self.assertEqual({"local_branch", "remote_branch"}, set(found), f"task {task}: {plan.items}")
        return found

    def assert_actions(self, plan, task, action, reason=None):
        for item in self.items(plan, task).values():
            self.assertEqual(action, item.action, f"task {task}: {item}")
            if action == "blocked":
                self.assertTrue(item.reason, item)
            if reason:
                self.assertIn(reason, item.reason)


class SettingsTest(UnitCase):
    def test_non_boolean_setting_reads_false(self):
        settings = self.settings(delete_worktree="yes", delete_local_branch=True)
        self.assertIs(False, settings.delete_worktree)
        self.assertIs(True, settings.delete_local_branch)
        self.assertEqual(1, len(settings.warnings), settings.warnings)
        self.assertIn("delete_worktree", settings.warnings[0])
        self.merged_task(1)
        plan = self.plan(settings)
        self.assertEqual(settings.warnings, plan.warnings)

    def test_only_enabled_targets_planned(self):
        self.merged_task(1)
        plan = self.plan(self.settings(delete_local_branch=True))
        self.assertEqual(["local_branch"], [i.kind for i in plan.items])

    def test_all_settings_false_by_default(self):
        self.merged_task(1)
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


class RulesTest(UnitCase):
    def test_only_merged_tasks_and_no_worktree_task(self):
        for n, stage in enumerate(("merged", "released", "closed", "pr-review"), 1):
            self.merged_task(n, stage=stage)
        self.merged_task(5, run_in="checkout")
        plan = self.plan()
        self.assertEqual({"1", "2", "5"}, {i.task for i in plan.items})
        for n in (1, 2, 5):
            self.assert_actions(plan, n, "delete")
        self.assertEqual([], [i for i in plan.items if i.kind == "worktree"])

    def test_merged_pr_head_is_the_item_sha_and_target(self):
        sha = self.merged_task(1)
        for kind, item in self.items(self.plan(), 1).items():
            self.assertEqual(("delete", sha, "feature/F/1"), (item.action, item.sha, item.target), kind)

    def test_tip_behind_pr_head_is_fetched_and_allowed(self):
        """The PR head got a commit this clone never saw: it is fetched from refs/pull/<n>/head."""
        tip = self.merged_task(1)
        head = self.repo.sha()
        self.repo.missing.add(head)
        self.repo.ancestors[head] = {tip}
        self.repo.pr(11, "feature/F/1", head)
        for item in self.items(self.plan(), 1).values():
            self.assertEqual(("delete", tip), (item.action, item.sha), item)
        self.assertIn(["fetch", "--no-tags", "origin", "refs/pull/11/head"], self.repo.git_calls)

    def test_tip_ahead_of_pr_head_kept(self):
        self.merged_task(1)
        self.repo.local["feature/F/1"] = self.repo.remote["feature/F/1"] = self.repo.sha()  # after the merge
        self.assert_actions(self.plan(), 1, "blocked")

    def test_replace_ref_ancestry_is_asked_without_replace_objects(self):
        self.merged_task(1)
        self.repo.local["feature/F/1"] = self.repo.remote["feature/F/1"] = self.repo.sha()
        self.plan()
        asked = [c for c in self.repo.git_calls if "merge-base" in c]
        self.assertTrue(asked and all(c[0] == "--no-replace-objects" for c in asked), asked)

    def test_unrelated_ancestor_kept(self):
        sha = self.merged_task(1)
        self.repo.local["old"] = self.repo.remote["old"] = sha
        self.task(2, "old", pr=11)  # the tip of PR 11's head, but not its head branch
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
        self.repo.branch("feature/F/2")
        self.task(2, "feature/F/2")  # no pr
        self.repo.branch("feature/F/3")
        self.task(3, "feature/F/3", pr=99)  # gh exits 1
        plan = self.plan()
        self.assert_actions(plan, 1, "delete")
        self.assert_actions(plan, 2, "blocked")
        self.assert_actions(plan, 3, "blocked")
        self.assertTrue(plan.failed)

    def test_default_branch_kept(self):
        self.merged_task(1)
        self.merged_task(2, branch="trunk")
        self.repo.cfg["default_branch"] = "trunk"
        plan = self.plan()
        self.assert_actions(plan, 1, "delete")
        self.assert_actions(plan, 2, "blocked")

    def test_github_protected_branch_kept(self):
        self.merged_task(1)
        self.merged_task(2)
        self.repo.cfg["protected"] = ["feature/F/2"]
        plan = self.plan()
        self.assert_actions(plan, 1, "delete")
        self.assert_actions(plan, 2, "blocked")

    def test_open_pr_or_task_base_kept(self):
        for n in range(1, 7):
            self.merged_task(n)
        self.repo.cfg["open"] = [
            {"number": 50, "headRefName": "feature/F/2", "baseRefName": "epic/F"},
            {"number": 51, "headRefName": "x", "baseRefName": "feature/F/3"}]
        self.task(7, "feature/F/7", stage="implementation", base="feature/F/4")  # stored base
        self.task(8, "feature/F/8", stage="todo")  # planned base
        (self.fdir / "tasks" / "8").mkdir(parents=True)
        (self.fdir / "tasks" / "8" / "0_plan.md").write_text("---\ntask: 8\nbase: feature/F/5\n---\n# T\n")
        self.repo.checked_out.append("feature/F/6")  # an unrelated worktree
        plan = self.plan()
        self.assert_actions(plan, 1, "delete")
        for n in (2, 3, 4, 5):
            self.assert_actions(plan, n, "blocked")
        self.assertEqual("blocked", self.items(plan, 6)["local_branch"].action)

    def test_unverifiable_protection_kept(self):
        self.merged_task(1)
        # a key ending in "$" matches the end of the call: the repo read only, not the branch reads
        for key in ("pr list", f"repos/{REPO}/branches/", f"api repos/{REPO}$"):
            with self.subTest(key):
                self.repo.cfg["fail"] = {key: "HTTP 502"}
                plan = self.plan()
                self.assert_actions(plan, 1, "blocked")
                self.assertTrue(plan.failed)

    def test_invisible_repo_404_blocked(self):
        """GitHub answers `Not Found` for a repo the token cannot see: that is not a gone branch."""
        self.merged_task(1)
        self.repo.cfg["fail"] = {f"repos/{REPO}/branches/": "gh: Not Found (HTTP 404)"}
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
            repo = self.repo
            return flowy_cleanup.Deps(repo.gh, lambda argv: (rc, "", "boom") if argv[0] == command else repo.git(argv),
                                      None, None)

        for command, rc in (("worktree", 128), ("for-each-ref", 128), ("check-ref-format", -1), ("cat-file", -1)):
            with self.subTest(command):
                if command == "cat-file":  # probed only when the tip is not the PR head
                    self.repo.pr(11, "feature/F/1", self.repo.sha())
                plan = self.plan(settings, failing(command, rc))
                self.assertEqual("blocked", self.items(plan, 1)["local_branch"].action)
                self.assertIn(f"git {command} failed: boom", self.items(plan, 1)["local_branch"].reason)
                self.assertTrue(plan.failed)
        self.repo.pr(11, "feature/F/1", self.repo.local["feature/F/1"])

        with self.subTest("unreadable task plan"):
            self.task(2, "feature/F/2", stage="todo")
            (self.fdir / "tasks" / "2").mkdir(parents=True)
            (self.fdir / "tasks" / "2" / "0_plan.md").write_bytes(b"\xff\xfe")
            self.assert_actions(self.plan(settings), 1, "blocked", "cannot read the plan of task 2")
            (self.fdir / "tasks" / "2" / "0_plan.md").unlink()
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

    def test_bad_ref_name_refused(self):
        self.merged_task(1)
        for n, name in enumerate(("-x", "a..b"), 2):
            self.repo.local[name] = self.repo.remote[name] = self.repo.sha()
            self.repo.pr(10 + n, name, self.repo.local[name])
            self.task(n, name, pr=10 + n)
        plan = self.plan()
        self.assert_actions(plan, 1, "delete")
        for n in (2, 3):
            self.assert_actions(plan, n, "blocked")

    def test_gone_branches_reported(self):
        self.merged_task(1)
        del self.repo.local["feature/F/1"]
        del self.repo.remote["feature/F/1"]
        plan = self.plan()
        self.assert_actions(plan, 1, "gone")
        self.assertFalse(plan.failed)

    def test_hash_follows_targets_and_settings(self):
        self.merged_task(1)
        first = self.plan().hash
        self.assertRegex(first, r"^[0-9a-f]{64}$")
        self.assertEqual(first, self.plan().hash)
        self.assertNotEqual(first, self.plan(self.settings(delete_local_branch=True)).hash)
        self.repo.local["feature/F/1"] = self.repo.remote["feature/F/1"] = self.repo.sha()  # moved
        self.assertNotEqual(first, self.plan().hash)


class ProtectedNamesTest(UnitCase):
    base = "develop"

    def test_protected_names_kept(self):
        self.merged_task(1)
        self.merged_task(2, branch="Main")
        self.merged_task(3, branch="integ")
        self.repo.local["develop"] = self.repo.remote["develop"] = self.repo.sha()
        self.repo.pr(14, "develop", self.repo.local["develop"])
        self.task(4, "develop", pr=14)
        self.repo.local["epic/F"] = self.repo.remote["epic/F"] = self.repo.sha()
        self.repo.pr(15, "epic/F", self.repo.local["epic/F"])
        self.task(5, "epic/F", pr=15)  # the recorded feature branch
        self.repo.cfg["default_branch"] = "trunk"
        self.configure(cleanup=ALL_ON, git={"base": "develop", "integration": "Integ"})
        plan = self.plan(flowy_cleanup.load_settings(self.fdir))
        self.assert_actions(plan, 1, "delete")
        for n in (2, 3, 4, 5):
            self.assert_actions(plan, n, "blocked", "protected branch name")



if __name__ == "__main__":
    unittest.main()
