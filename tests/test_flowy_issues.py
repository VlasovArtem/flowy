"""bin/flowy-issues: plan and create --ok [--parent-only] (subprocess tests)."""
import json
import os
import pathlib
import stat
import subprocess
import sys
import tempfile
import unittest

from tests.helpers import BIN

SCRIPT = str(BIN / "flowy-issues")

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

FAKE_YQ = """#!/usr/bin/env python3
import os, sys

out = os.environ.get("FAKE_YQ_OUT", "[]")
rc = int(os.environ.get("FAKE_YQ_RC", "0"))
print(out)
sys.exit(rc)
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


class FlowyIssuesTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name).resolve()
        self.ws = self.root / "myws"
        self.fdir = self.ws / "features" / "demo-feat"
        self.fdir.mkdir(parents=True)
        (self.ws / "flowy.yaml").write_text("name: myws\n")

        self.bindir = self.root / "fakebin"
        self.bindir.mkdir()
        self._install_bin("flowy", FAKE_FLOWY)
        self._install_bin("yq", FAKE_YQ)
        self._install_bin("gh", FAKE_GH)

        # Ensure python3 is reachable even when PATH is restricted (e.g. no gh).
        py_dir = pathlib.Path(sys.executable).resolve().parent
        self.base_path = f"{self.bindir}{os.pathsep}{py_dir}{os.pathsep}/usr/bin:/bin"

        self.gh_log = self.root / "gh.log"
        self.flowy_log = self.root / "flowy.log"
        self.gh_counter = self.root / "gh_counter"
        self.gh_counter.write_text("100")

    def _install_bin(self, name, content):
        p = self.bindir / name
        p.write_text(content)
        p.chmod(p.stat().st_mode | stat.S_IXUSR)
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
        (self.fdir / "state.json").write_text(json.dumps(state, indent=2) + "\n")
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
            "FAKE_YQ_OUT": "[]",
            "FAKE_YQ_RC": "0",
        }
        if not with_gh:
            nogh = self.root / "fakebin-nogh"
            nogh.mkdir(exist_ok=True)
            for name in ("flowy", "yq"):
                src = self.bindir / name
                dst = nogh / name
                dst.write_text(src.read_text())
                dst.chmod(dst.stat().st_mode | stat.S_IXUSR)
            env["PATH"] = f"{nogh}{os.pathsep}{pathlib.Path(sys.executable).resolve().parent}{os.pathsep}/usr/bin:/bin"
        if extra_env:
            env.update(extra_env)
        return subprocess.run(
            [SCRIPT, *args],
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
        return json.loads((self.fdir / "state.json").read_text())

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
        before = (self.fdir / "state.json").read_text()
        r_orphan = self._run(
            "create", str(self.fdir), "--ok",
            extra_env={"FAKE_GH_BAD_OUT": "weird-non-url-output"},
        )
        self.assertNotEqual(r_orphan.returncode, 0)
        self.assertIn("orphan issue", r_orphan.stderr.lower())
        self.assertIn("weird-non-url-output", r_orphan.stderr)
        self.assertEqual((self.fdir / "state.json").read_text(), before)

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


if __name__ == "__main__":
    unittest.main()
