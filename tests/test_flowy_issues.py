"""bin/flowy-issues: plan and create --ok [--parent-only] (subprocess tests)."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN, copy_tree, write_exec
from tests.state_helper import read_state, write_state

FAKE_FLOWY = """#!/usr/bin/env python3
import os, sys

log = os.environ.get("FAKE_FLOWY_LOG")
if log:
    with open(log, "a") as f:
        f.write(f"{os.environ.get('FLOWY_WS', '')} {' '.join(sys.argv[1:])}\\n")

key = sys.argv[2] if len(sys.argv) > 2 and sys.argv[1] == "ws" else ""
if key == "github.repo":
    rc = int(os.environ.get("FAKE_REPO_RC", "0"))
    out = os.environ.get("FAKE_REPO_OUT", "")
    if out:
        print(out)
    sys.exit(rc)
if key == "github.token_cmd":
    rc = int(os.environ.get("FAKE_TOKEN_CMD_RC", "0"))
    out = os.environ.get("FAKE_TOKEN_CMD_OUT", "")
    if out:
        print(out)
    sys.exit(rc)
sys.exit(0)
"""

FAKE_GH = """#!/usr/bin/env python3
import json, os, sys

log = os.environ.get("FAKE_GH_LOG")
if log:
    entry = {"argv": sys.argv[1:], "gh_token": os.environ.get("GH_TOKEN")}
    with open(log, "a") as f:
        f.write(json.dumps(entry) + "\\n")

args = sys.argv[1:]
if args[:2] == ["issue", "create"]:
    counter_path = os.environ["FAKE_GH_COUNTER"]
    with open(counter_path) as f:
        n = int(f.read().strip() or "100")
    n += 1
    with open(counter_path, "w") as f:
        f.write(str(n))

    fail_on = os.environ.get("FAKE_GH_FAIL_CREATE_CALL", "")
    if fail_on and str(n) == fail_on:
        sys.stderr.write("gh: simulated create failure\\n")
        sys.exit(1)

    bad_out = os.environ.get("FAKE_GH_BAD_OUT", "")
    if bad_out:
        print(bad_out)
        sys.exit(0)

    repo = os.environ.get("FAKE_REPO_OUT", "VlasovArtem/flowy")
    print(f"https://github.com/{repo}/issues/{n}")
    sys.exit(0)

if args[:2] == ["issue", "edit"]:
    if os.environ.get("FAKE_GH_FAIL_EDIT") == "1":
        sys.stderr.write("gh: simulated parent attach failure\\n")
        sys.exit(1)
    sys.exit(0)

sys.exit(0)
"""

STATE_MD_TEMPLATE = """# State: {title}

Phase: running

| Task | Phase | Branch | PR | Validation | Review | Cost |
|---|---|---|---|---|---|---|
"""


@unittest.skipUnless(shutil.which("yq"), "yq is required")
class FlowyIssuesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name).resolve()
        # a registered workspace of a copied engine, so the shared runner resolves the owner
        self.home = self.root / "flowyhome"
        copy_tree(BIN, self.home / "bin")
        self.script = str(self.home / "bin" / "flowy-issues")
        self.repo = self.root / "repo"
        self.repo.mkdir()
        for args in (["init", "-q", "-b", "main"], ["remote", "add", "origin", "https://github.com/VlasovArtem/flowy.git"],
                     ["-c", "user.name=t", "-c", "user.email=t@e.x", "commit", "-q", "--allow-empty", "-m", "i"]):
            subprocess.run(["git", *args], cwd=self.repo, check=True, capture_output=True)
        self.outside = self.root / "outside"
        self.outside.mkdir()
        self.ws = self.home / "workspaces" / "myws"
        self.fdir = self.ws / "features" / "demo-feat"
        self.fdir.mkdir(parents=True)
        self._write_config()

        self.bindir = self.root / "fakebin"
        self.bindir.mkdir()
        self._install_bin("flowy", FAKE_FLOWY)
        self._install_bin("gh", FAKE_GH)

        # Ensure python3 and the real yq are reachable even when PATH is restricted (e.g. no gh).
        py_dir = pathlib.Path(sys.executable).resolve().parent
        self.yq_dir = pathlib.Path(shutil.which("yq")).resolve().parent
        self.base_path = f"{self.bindir}{os.pathsep}{py_dir}{os.pathsep}{self.yq_dir}{os.pathsep}/usr/bin:/bin"

        self.gh_log = self.root / "gh.log"
        self.flowy_log = self.root / "flowy.log"
        self.gh_counter = self.root / "gh_counter"
        self.gh_counter.write_text("100")

    def _write_config(self, labels=None, token_cmd=None):
        lines = [f"repo: {self.repo}", "github:"]
        if labels:
            lines.append(f"  issue_labels: {json.dumps(labels)}")
        if token_cmd:
            lines.append(f"  token_cmd: {json.dumps(token_cmd)}")
        if len(lines) == 2:
            lines.pop()
        (self.ws / "flowy.yaml").write_text("\n".join(lines) + "\n")

    def _install_bin(self, name, content):
        p = self.bindir / name
        write_exec(p, content)
        return p

    def _init_feature(self, title="Demo feature", tasks=None, issue=None, github_repo="VlasovArtem/flowy"):
        tasks = tasks or {
            "1": {"phase": "planned", "branch": "feature/demo-feat/1-first"},
            "2": {"phase": "planned", "branch": "feature/demo-feat/2-second"},
        }
        state = {
            "feature": "demo-feat",
            "title": title,
            "phase": "running",
            "tasks": tasks,
        }
        if issue is not None:
            state["issue"] = issue
        if github_repo is not None:
            state["github_repo"] = github_repo
        write_state(self.fdir, state)
        (self.fdir / "state.md").write_text(STATE_MD_TEMPLATE.format(title=title))

    def _write_plan(self, table_rows, task_plans=None):
        lines = ["# Plan: Demo feature", "", "## Tasks", "", "| # | Title |", "|---|---|"]
        for num, summary in table_rows:
            lines.append(f"| {num} | {summary} |")
        (self.fdir / "1_plan.md").write_text("\n".join(lines) + "\n")

        for num, content in (task_plans or {}).items():
            tdir = self.fdir / "tasks" / str(num)
            tdir.mkdir(parents=True, exist_ok=True)
            (tdir / "0_plan.md").write_text(content)

    def _run(self, *args, with_gh=True, extra_env=None):
        env = {
            "PATH": self.base_path if with_gh else f"{self.bindir}-nogh{os.pathsep}{pathlib.Path(sys.executable).resolve().parent}{os.pathsep}/usr/bin:/bin",
            "FAKE_FLOWY_LOG": str(self.flowy_log),
            "FAKE_GH_LOG": str(self.gh_log),
            "FAKE_GH_COUNTER": str(self.gh_counter),
            "FAKE_REPO_OUT": "VlasovArtem/flowy",
            "FAKE_REPO_RC": "0",
        }
        extra_env = dict(extra_env or {})
        self._write_config(json.loads(extra_env.pop("FAKE_YQ_OUT", "[]")) or None,
                           extra_env.pop("FAKE_TOKEN_CMD_OUT", None))
        if not with_gh:
            nogh = self.root / "fakebin-nogh"
            nogh.mkdir(exist_ok=True)
            for name in ("flowy",):
                src = self.bindir / name
                dst = nogh / name
                write_exec(dst, src.read_text())
            env["PATH"] = f"{nogh}{os.pathsep}{pathlib.Path(sys.executable).resolve().parent}{os.pathsep}{self.yq_dir}{os.pathsep}/usr/bin:/bin"
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [self.script, *args],
            cwd=self.outside,
            capture_output=True,
            text=True,
            env=env,
            timeout=20,
        )

    def _gh_calls(self):
        if not self.gh_log.exists():
            return []
        return [json.loads(line) for line in self.gh_log.read_text().splitlines() if line.strip()]

    def _state(self):
        return read_state(self.fdir)

    def test_plan_dry_run_and_skip(self):
        self._init_feature(
            title="Demo feature",
            tasks={
                "1": {"phase": "planned", "issue": 55},
                "2": {"phase": "planned"},
            },
        )
        self._write_plan(
            [("1", "First task"), ("2", "Second task")],
            {
                1: "---\ntask: 1\ntitle: First task\n---\n\n## Goal\nDo first.\n",
                2: "---\ntask: 2\ntitle: Second task\n---\n\n## Goal\nDo second.\n",
            },
        )
        r = self._run("plan", str(self.fdir), with_gh=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self._gh_calls(), [])
        self.assertIn("Repo: VlasovArtem/flowy", r.stdout)
        self.assertIn("Labels: none", r.stdout)
        self.assertIn('parent: create "Demo feature"', r.stdout)
        self.assertIn("task 1: skip #55 (already linked)", r.stdout)
        self.assertIn('task 2: create "[demo-feat#2] Second task"', r.stdout)

    def test_create_skips_unregistered_rows(self):
        self._init_feature()
        self._write_plan(
            [("1", "First task"), ("2", "Second task"), ("3", "Third task")],
            {
                1: "---\ntask: 1\ntitle: First task\n---\n\n## Goal\nDo first.\n",
                2: "---\ntask: 2\ntitle: Second task\n---\n\n## Goal\nDo second.\n",
            },
        )
        r1 = self._run("create", str(self.fdir), "--ok")
        self.assertEqual(r1.returncode, 0, r1.stderr)
        self.assertIn("task 3: skip (not registered)", r1.stdout)
        creates = [c["argv"] for c in self._gh_calls() if c["argv"][:2] == ["issue", "create"]]
        self.assertEqual(len(creates), 3)
        st = self._state()
        self.assertNotIn("3", st["tasks"])
        self.assertEqual(st["tasks"]["1"]["issue"], 102)
        self.assertEqual(st["tasks"]["2"]["issue"], 103)

        tasks = st["tasks"]
        tasks["3"] = {"phase": "planned", "branch": "feature/demo-feat/3-third"}
        self._init_feature(tasks=tasks, issue=101)
        self.gh_log.unlink()
        r2 = self._run("create", str(self.fdir), "--ok")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertNotIn("skip (not registered)", r2.stdout)
        creates2 = [c["argv"] for c in self._gh_calls() if c["argv"][:2] == ["issue", "create"]]
        self.assertEqual(len(creates2), 1)
        self.assertIn("[demo-feat#3]", creates2[0][creates2[0].index("--title") + 1])

    def test_plan_skips_unregistered_rows(self):
        self._init_feature()
        self._write_plan(
            [("1", "First task"), ("2", "Second task"), ("3", "Third task")],
            {
                1: "---\ntask: 1\ntitle: First task\n---\n\n## Goal\nDo first.\n",
                2: "---\ntask: 2\ntitle: Second task\n---\n\n## Goal\nDo second.\n",
            },
        )
        r = self._run("plan", str(self.fdir), with_gh=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("task 3: skip (not registered)", r.stdout)
        self.assertNotIn("task 3: create", r.stdout)
        self.assertIn('task 1: create "[demo-feat#1] First task"', r.stdout)
        self.assertIn('task 2: create "[demo-feat#2] Second task"', r.stdout)

    def test_create_requires_ok(self):
        self._init_feature()
        self._write_plan([("1", "First task"), ("2", "Second task")])
        r = self._run("create", str(self.fdir))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--ok", r.stderr)
        self.assertEqual(self._gh_calls(), [])

    def test_create_and_idempotent_rerun(self):
        self._init_feature()
        self._write_plan(
            [("1", "First task"), ("2", "Second task")],
            {
                1: "---\ntask: 1\ntitle: First task\n---\n\n## Goal\nDo first.\n",
                2: "---\ntask: 2\ntitle: Second task\n---\n\n## Goal\nDo second.\n",
            },
        )
        r1 = self._run("create", str(self.fdir), "--ok")
        self.assertEqual(r1.returncode, 0, r1.stderr)

        calls1 = self._gh_calls()
        creates1 = [c["argv"] for c in calls1 if c["argv"][:2] == ["issue", "create"]]
        edits1 = [c["argv"] for c in calls1 if c["argv"][:2] == ["issue", "edit"]]
        self.assertEqual(len(creates1), 3)
        self.assertEqual(len(edits1), 2)
        for argv in creates1 + edits1:
            self.assertIn("--repo", argv)
            self.assertEqual(argv[argv.index("--repo") + 1], "VlasovArtem/flowy")

        # Sub-issue bodies must reference parent ("Part of #101")
        for sub_argv in creates1[1:]:
            body = sub_argv[sub_argv.index("--body") + 1]
            self.assertIn("Part of #101", body)

        self.assertIn(["issue", "edit", "102", "--repo", "VlasovArtem/flowy", "--parent", "101"], edits1)
        self.assertIn(["issue", "edit", "103", "--repo", "VlasovArtem/flowy", "--parent", "101"], edits1)

        st = self._state()
        self.assertEqual(st["issue"], 101)
        self.assertEqual(st["tasks"]["1"]["issue"], 102)
        self.assertEqual(st["tasks"]["2"]["issue"], 103)

        # Second run: no issue create calls, but issue edit --parent still runs idempotently.
        self.gh_log.unlink()
        r2 = self._run("create", str(self.fdir), "--ok")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        calls2 = self._gh_calls()
        creates2 = [c["argv"] for c in calls2 if c["argv"][:2] == ["issue", "create"]]
        edits2 = [c["argv"] for c in calls2 if c["argv"][:2] == ["issue", "edit"]]
        self.assertEqual(creates2, [])
        self.assertEqual(len(edits2), 2)
        self.assertIn(["issue", "edit", "102", "--repo", "VlasovArtem/flowy", "--parent", "101"], edits2)
        self.assertIn(["issue", "edit", "103", "--repo", "VlasovArtem/flowy", "--parent", "101"], edits2)

    def test_symlinked_workspace_keeps_its_registered_name(self):
        target = self.root / "svc" / "specs"
        target.parent.mkdir()
        self.ws.rename(target)
        self.ws.symlink_to(target)
        self._init_feature()
        self._write_plan([("1", "First task"), ("2", "Second task")])
        for fdir in (self.fdir, target / "features" / "demo-feat"):
            self.flowy_log.write_text("")
            r = self._run("plan", str(fdir))
            self.assertEqual(r.returncode, 0, r.stderr)
            names = {line.split(" ")[0] for line in self.flowy_log.read_text().splitlines()}
            self.assertEqual(names, {"myws"})

    def test_create_parent_only(self):
        self._init_feature()
        self._write_plan([("1", "First task"), ("2", "Second task")])
        r = self._run("create", str(self.fdir), "--ok", "--parent-only")
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self._gh_calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["argv"][:2], ["issue", "create"])
        st = self._state()
        self.assertEqual(st["issue"], 101)
        self.assertNotIn("issue", st["tasks"]["1"])
        self.assertNotIn("issue", st["tasks"]["2"])

    def _creates(self):
        return [c["argv"] for c in self._gh_calls() if c["argv"][:2] == ["issue", "create"]]

    def test_partial_failure_rerun_creates_only_missing(self):
        self._init_feature(tasks={str(n): {"phase": "planned"} for n in (1, 2, 3)})
        self._write_plan([("1", "First task"), ("2", "Second task"), ("3", "Third task")])
        r1 = self._run("create", str(self.fdir), "--ok", extra_env={"FAKE_GH_FAIL_CREATE_CALL": "103"})
        self.assertNotEqual(r1.returncode, 0)
        self.assertIn("task 2", r1.stderr)
        st = self._state()
        self.assertEqual(st["issue"], 101)
        self.assertEqual(st["tasks"]["1"]["issue"], 102)
        self.assertNotIn("issue", st["tasks"]["2"])

        # The failed call consumed number 103; hand it out again on the rerun.
        self.gh_counter.write_text("102")
        self.gh_log.unlink()
        r2 = self._run("create", str(self.fdir), "--ok")
        self.assertEqual(r2.returncode, 0, r2.stderr)
        titles = [argv[argv.index("--title") + 1] for argv in self._creates()]
        self.assertEqual(titles, ["[demo-feat#2] Second task", "[demo-feat#3] Third task"])
        st = self._state()
        self.assertEqual(st["issue"], 101)
        self.assertEqual(st["tasks"]["1"]["issue"], 102)
        self.assertEqual(st["tasks"]["2"]["issue"], 103)
        self.assertEqual(st["tasks"]["3"]["issue"], 104)

    def test_single_task_no_ticket_creates_parent_and_sub_issue(self):
        self._init_feature(title="Solo feature",
                           tasks={"1": {"phase": "planned", "branch": "feature/demo-feat/1-solo"}})
        before = self._state()
        self.assertNotIn("ticket", before)
        self.assertNotIn("issue", before)
        self._write_plan([("1", "Solo task")])
        r = self._run("create", str(self.fdir), "--ok")
        self.assertEqual(r.returncode, 0, r.stderr)
        creates = self._creates()
        self.assertEqual(len(creates), 2)
        parent, sub = creates
        self.assertEqual(parent[parent.index("--title") + 1], "Solo feature")
        self.assertEqual(sub[sub.index("--title") + 1], "[demo-feat#1] Solo task")
        self.assertIn("Part of #101", sub[sub.index("--body") + 1])
        edits = [c["argv"] for c in self._gh_calls() if c["argv"][:2] == ["issue", "edit"]]
        self.assertEqual(edits, [["issue", "edit", "102", "--repo", "VlasovArtem/flowy", "--parent", "101"]])
        st = self._state()
        self.assertEqual(st["issue"], 101)
        self.assertEqual(st["tasks"]["1"]["issue"], 102)

    def test_zero_tasks_creates_parent_only(self):
        self._init_feature()
        st = self._state()
        st["tasks"] = {}
        write_state(self.fdir, st)
        self._write_plan([])
        r = self._run("create", str(self.fdir), "--ok")
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self._gh_calls()
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["argv"][:2], ["issue", "create"])
        st = self._state()
        self.assertEqual(st["issue"], 101)
        self.assertEqual(st["tasks"], {})

    def test_no_github_repo_creates_nothing(self):
        self._init_feature()
        self._write_plan([("1", "First task"), ("2", "Second task")])
        r = self._run("create", str(self.fdir), "--ok",
                      extra_env={"FAKE_REPO_RC": "1", "FAKE_REPO_OUT": ""})
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("repo", r.stderr.lower())
        self.assertEqual(self._gh_calls(), [])
        self.assertNotIn("issue", self._state())

    def test_create_issue_labels(self):
        self._init_feature(tasks={"1": {"phase": "planned"}})
        self._write_plan([("1", "First task")])
        r_lbl = self._run(
            "create", str(self.fdir), "--ok",
            extra_env={"FAKE_YQ_OUT": json.dumps(["flowy", "needs: triage"])},
        )
        self.assertEqual(r_lbl.returncode, 0, r_lbl.stderr)
        creates = [c["argv"] for c in self._gh_calls() if c["argv"][:2] == ["issue", "create"]]
        self.assertEqual(len(creates), 2)
        for argv in creates:
            labels = [argv[i + 1] for i, tok in enumerate(argv) if tok == "--label"]
            self.assertEqual(labels, ["flowy", "needs: triage"])

        # Reset feature and run without labels
        self.gh_log.unlink()
        self._init_feature(tasks={"1": {"phase": "planned"}})
        r_no_lbl = self._run(
            "create", str(self.fdir), "--ok",
            extra_env={"FAKE_YQ_OUT": "[]"},
        )
        self.assertEqual(r_no_lbl.returncode, 0, r_no_lbl.stderr)
        creates_no_lbl = [c["argv"] for c in self._gh_calls() if c["argv"][:2] == ["issue", "create"]]
        for argv in creates_no_lbl:
            self.assertNotIn("--label", argv)

    def test_repo_and_token_cmd(self):
        self._init_feature(tasks={"1": {"phase": "planned"}})
        self._write_plan([("1", "First task")])
        r_ok = self._run(
            "create", str(self.fdir), "--ok", "--parent-only",
            extra_env={"FAKE_TOKEN_CMD_OUT": "echo tok-secret-123"},
        )
        self.assertEqual(r_ok.returncode, 0, r_ok.stderr)
        calls = self._gh_calls()
        self.assertTrue(calls)
        self.assertEqual(calls[0]["gh_token"], "tok-secret-123")
        self.assertIn("myws ws github.repo", self.flowy_log.read_text())

        # Failing token_cmd -> non-zero before calling gh
        self.gh_log.unlink()
        self._init_feature(tasks={"1": {"phase": "planned"}})
        r_fail = self._run(
            "create", str(self.fdir), "--ok",
            extra_env={"FAKE_TOKEN_CMD_OUT": "exit 1"},
        )
        self.assertNotEqual(r_fail.returncode, 0)
        self.assertTrue(r_fail.stderr.strip())
        self.assertEqual(self._gh_calls(), [])

        # Empty token_cmd stdout -> non-zero before calling gh
        r_empty = self._run(
            "create", str(self.fdir), "--ok",
            extra_env={"FAKE_TOKEN_CMD_OUT": "printf ''"},
        )
        self.assertNotEqual(r_empty.returncode, 0)
        self.assertTrue(r_empty.stderr.strip())
        self.assertEqual(self._gh_calls(), [])

    def test_titles_and_existing_parent(self):
        # Part 1: task 1 from frontmatter, task 2 from 1_plan.md table, existing parent #54
        self._init_feature(
            issue=54,
            tasks={
                "1": {"phase": "planned"},
                "2": {"phase": "planned"},
            },
        )
        self._write_plan(
            [("1", "Table one"), ("2", "Table two")],
            {
                1: "---\ntask: 1\ntitle: Frontmatter one\n---\n\n## Goal\nG1.\n",
                2: "---\ntask: 2\n---\n\n## Goal\nG2.\n",
            },
        )
        r = self._run("create", str(self.fdir), "--ok")
        self.assertEqual(r.returncode, 0, r.stderr)
        creates = [c["argv"] for c in self._gh_calls() if c["argv"][:2] == ["issue", "create"]]
        self.assertEqual(len(creates), 2)  # parent #54 reused, only 2 sub-issues created
        titles = [argv[argv.index("--title") + 1] for argv in creates]
        self.assertEqual(titles, ["[demo-feat#1] Frontmatter one", "[demo-feat#2] Table two"])
        edits = [c["argv"] for c in self._gh_calls() if c["argv"][:2] == ["issue", "edit"]]
        for argv in edits:
            self.assertEqual(argv[argv.index("--parent") + 1], "54")

        # Part 2: task 3 has neither frontmatter title nor table row -> exits non-zero naming task 3
        self._init_feature(
            issue=54,
            tasks={"1": {"phase": "planned"}, "3": {"phase": "planned"}},
        )
        self._write_plan(
            [("1", "Table one")],
            {3: "---\ntask: 3\n---\n\n## Goal\nNo title.\n"},
        )
        r_missing = self._run("plan", str(self.fdir), with_gh=False)
        self.assertNotEqual(r_missing.returncode, 0)
        self.assertIn("3", r_missing.stderr)

    def test_failure_paths(self):
        # (a) missing/invalid github.repo
        self._init_feature()
        self._write_plan([("1", "First task"), ("2", "Second task")])
        r_bad_repo = self._run(
            "create", str(self.fdir), "--ok",
            extra_env={"FAKE_REPO_OUT": "not-a-repo"},
        )
        self.assertNotEqual(r_bad_repo.returncode, 0)
        self.assertIn("repo", r_bad_repo.stderr.lower())
        self.assertEqual(self._gh_calls(), [])

        # (a) missing gh from PATH on create --ok
        r_no_gh = self._run("create", str(self.fdir), "--ok", with_gh=False)
        self.assertNotEqual(r_no_gh.returncode, 0)
        self.assertIn("gh", r_no_gh.stderr.lower())

        # (d) unparseable gh issue create stdout -> orphan issue + raw output, state.json not corrupted
        self._init_feature()
        before = (self.fdir / "state.json").read_text()  # raw-state-ok
        r_orphan = self._run(
            "create", str(self.fdir), "--ok",
            extra_env={"FAKE_GH_BAD_OUT": "weird-non-url-output"},
        )
        self.assertNotEqual(r_orphan.returncode, 0)
        self.assertIn("orphan issue", r_orphan.stderr.lower())
        self.assertIn("weird-non-url-output", r_orphan.stderr)
        self.assertEqual((self.fdir / "state.json").read_text(), before)  # raw-state-ok

        # (e) gh issue create fails on task 2 (3rd create call: counter 101=parent, 102=task1, 103=task2)
        self.gh_counter.write_text("100")
        self._init_feature()
        r_mid = self._run(
            "create", str(self.fdir), "--ok",
            extra_env={"FAKE_GH_FAIL_CREATE_CALL": "103"},
        )
        self.assertNotEqual(r_mid.returncode, 0)
        st_mid = self._state()
        self.assertEqual(st_mid.get("issue"), 101)
        self.assertEqual(st_mid["tasks"]["1"].get("issue"), 102)
        self.assertNotIn("issue", st_mid["tasks"]["2"])

        # (f) gh issue edit --parent fails -> sub-issue still persisted in state.json
        self.gh_counter.write_text("100")
        self._init_feature()
        r_edit_fail = self._run(
            "create", str(self.fdir), "--ok",
            extra_env={"FAKE_GH_FAIL_EDIT": "1"},
        )
        self.assertNotEqual(r_edit_fail.returncode, 0)
        st_edit = self._state()
        self.assertEqual(st_edit.get("issue"), 101)
        self.assertEqual(st_edit["tasks"]["1"].get("issue"), 102)


WS_TOKEN_SH = """#!/bin/sh
f="$FAKE_DIR/count"
n=$(cat "$f" 2>/dev/null || echo 0)
n=$((n+1))
echo "$n" > "$f"
if [ "$(cat "$FAKE_DIR/fail-at" 2>/dev/null)" = "$n" ]; then
  echo SENSITIVE-OUT
  echo SENSITIVE-ERR >&2
  exit 1
fi
echo "tok-ws-$n"
"""

WS_FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE_DIR"]
args = sys.argv[1:]
with open(os.path.join(d, "gh.log"), "a") as f:
    f.write(json.dumps({"args": args, "token": os.environ.get("GH_TOKEN", "")}) + "\\n")
if args[:2] == ["issue", "create"]:
    cp = os.path.join(d, "issue-count")
    n = int(open(cp).read()) if os.path.exists(cp) else 100
    n += 1
    open(cp, "w").write(str(n))
    print(f"https://github.com/Owner/Target/issues/{n}")
sys.exit(0)
"""


@unittest.skipUnless(shutil.which("yq"), "yq is required")
class FlowyIssuesWorkspaceTokenTest(unittest.TestCase):
    """Issue writes under a registered workspace (copied engine, real flowy and flowy-state, fake gh and token)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name).resolve()
        self.home = self.root / "flowyhome"
        copy_tree(BIN, self.home / "bin")
        self.fake = self.root / "fake"
        self.fake.mkdir()
        self.outside = self.root / "outside"
        self.outside.mkdir()
        for name, body in (("gh", WS_FAKE_GH), ("token.sh", WS_TOKEN_SH)):
            p = self.root / "tools" / name
            p.parent.mkdir(exist_ok=True)
            write_exec(p, body)
        (self.root / "tools" / "flowy").symlink_to(self.home / "bin" / "flowy")  # the copied engine wins on PATH
        repo = self.root / "repo"
        repo.mkdir()
        for args in (["init", "-q", "-b", "main"], ["remote", "add", "origin", "https://github.com/Owner/Target.git"],
                     ["-c", "user.name=t", "-c", "user.email=t@e.x", "commit", "-q", "--allow-empty", "-m", "i"]):
            subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)
        self.ws = self.home / "workspaces" / "myws"
        self.fdir = self.ws / "features" / "demo-feat"
        self.fdir.mkdir(parents=True)
        (self.ws / "flowy.yaml").write_text(
            f"repo: {repo}\ngithub:\n  repo: Owner/Target\n  token_cmd: {self.root / 'tools' / 'token.sh'}\n")
        state = {"feature": "demo-feat", "title": "Demo feature", "phase": "running", "issue": 54,
                 "github_repo": "Owner/Target", "tasks": {"1": {"phase": "planned", "branch": "feature/demo-feat/1-a"}}}
        write_state(self.fdir, state)
        (self.fdir / "state.md").write_text(STATE_MD_TEMPLATE.format(title="Demo feature"))
        (self.fdir / "1_plan.md").write_text("## Tasks\n\n| # | Title |\n|---|---|\n| 1 | First task |\n")

    def create(self):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GH_", "FLOWY_", "FAKE_"))}
        env.update(PATH=f"{self.root / 'tools'}{os.pathsep}{env['PATH']}", HOME=str(self.root),
                   FAKE_DIR=str(self.fake), GH_TOKEN="ambient-token", FLOWY_WS="stale")
        return subprocess.run([str(self.home / "bin" / "flowy-issues"), "create", str(self.fdir), "--ok"],
                              cwd=self.outside, env=env, capture_output=True, text=True, timeout=60)

    def calls(self):
        p = self.fake / "gh.log"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def state(self):
        return read_state(self.fdir)

    def test_issue_write_and_attach_use_workspace_token(self):
        r = self.create()
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls()
        self.assertEqual([c["args"][:2] for c in calls], [["issue", "create"], ["issue", "edit"]])
        # a fresh credential per gh call, never the ambient one, never in argv
        self.assertEqual([c["token"] for c in calls], ["tok-ws-1", "tok-ws-2"])
        for c in calls:
            self.assertEqual(c["args"][c["args"].index("--repo") + 1], "Owner/Target")
            self.assertNotIn(c["token"], " ".join(c["args"]))
        self.assertEqual(calls[1]["args"][:3], ["issue", "edit", "101"])
        self.assertEqual(calls[1]["args"][calls[1]["args"].index("--parent") + 1], "54")
        self.assertNotIn("tok-ws", r.stdout + r.stderr)

    def test_issue_attach_retry_reuses_recorded_issue(self):
        (self.fake / "fail-at").write_text("2")  # the lookup before attaching fails
        r = self.create()
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn("SENSITIVE", r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertTrue(r.stderr.strip())
        self.assertEqual([c["args"][:2] for c in self.calls()], [["issue", "create"]])
        self.assertEqual(self.state()["tasks"]["1"]["issue"], 101)

        (self.fake / "fail-at").unlink()
        r = self.create()
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.calls()
        self.assertEqual([c["args"][:2] for c in calls], [["issue", "create"], ["issue", "edit"]])
        self.assertEqual(calls[1]["args"][:3], ["issue", "edit", "101"])
        self.assertEqual(calls[1]["args"][calls[1]["args"].index("--repo") + 1], "Owner/Target")
        self.assertEqual(self.state()["tasks"]["1"]["issue"], 101)


class FlowyIssuesLabelTest(unittest.TestCase):
    """`create` marks a new parent issue of an AI-approved plan (ADR 0073)."""

    def load(self):
        loader = importlib.machinery.SourceFileLoader("flowy_issues_inproc", str(BIN / "flowy-issues"))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        saved = list(sys.path)
        try:
            loader.exec_module(module)
        finally:
            sys.path[:] = saved
        return module

    def test_create_labels_ai_approved_parent(self):
        for name, approval, labelled in (("model", {"approver": "opus"}, True), ("developer", {"approver": "developer"}, False)):
            with self.subTest(name), tempfile.TemporaryDirectory() as tmp:
                fdir = pathlib.Path(tmp) / "ws" / "features" / "f"
                fdir.mkdir(parents=True)
                st = {"feature": "f", "title": "F", "plan_approval": approval, "tasks": {}}
                write_state(fdir, st)
                mod = self.load()
                seen = []

                def link(fd, *args):
                    cur = read_state(fd)
                    cur["issue"] = 77
                    write_state(fd, cur)
                    seen.append("link")

                def label(fd, state, lbl, **kw):
                    seen.append(("label", lbl, state.get("issue")))
                    return True, "ok"

                gh = subprocess.CompletedProcess([], 0, "https://github.com/o/r/issues/77\n", "")
                with mock.patch.object(mod, "run_gh", return_value=gh), \
                        mock.patch.object(mod, "flowy_state", side_effect=link), \
                        mock.patch.object(mod, "resolve_repo", return_value="o/r"), \
                        mock.patch.object(mod, "workspace_info", return_value=("ws", None)), \
                        mock.patch.object(mod, "apply_label", autospec=True, side_effect=label) as apply:
                    mod.cmd_create(fdir, True, True)
                if labelled:
                    self.assertEqual(apply.call_count, 1)
                    self.assertEqual(apply.call_args.args[2], "plan-ai-approved")
                    self.assertEqual(seen, ["link", ("label", "plan-ai-approved", 77)])
                else:
                    apply.assert_not_called()


if __name__ == "__main__":
    unittest.main()
