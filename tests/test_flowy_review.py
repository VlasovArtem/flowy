"""Tests for bin/flowy-review context preparation and revmux invocation flags."""
import json
import os
import pathlib
import stat
import subprocess
import tempfile
import unittest

from tests.helpers import BIN, write


REVMUX_STUB = """#!/usr/bin/env python3
import json, pathlib, sys
args = sys.argv[1:]
def flag(name):
    i = args.index(name)
    return args[i + 1]
if "new" in args:
    tasks_dir = pathlib.Path(flag("--tasks-dir"))
    task = flag("--task")
    run = flag("--run")
    round_dir = tasks_dir / task / run
    round_dir.mkdir(parents=True, exist_ok=True)
    ctx = round_dir / "context"
    ctx.mkdir(exist_ok=True)
    print(json.dumps({
        "round_dir": str(round_dir),
        "task_file": str(round_dir / "task.md"),
        "scope": str(round_dir / "scope.md"),
        "goal": str(round_dir / "goal.md"),
        "profile": str(round_dir / "profile.md"),
        "context": str(ctx),
    }))
    sys.exit(0)
sys.exit(0)
"""


class FlowyReviewRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = pathlib.Path(self.tmp.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        write(self.repo, "CLAUDE.md", "SECRET_CLAUDE_GUIDE_BODY\n")
        write(self.repo, "AGENTS.md", "SECRET_AGENTS_GUIDE_BODY\n")

        self.feature_dir = self.base / "features" / "feat-1"
        self.task_dir = self.feature_dir / "tasks" / "1"
        write(self.feature_dir, "0_specs.md", "LONG_FEATURE_SPEC_BODY\n")
        write(self.task_dir, "0_plan.md", "TASK_PLAN_BODY\n")

        self.stub = self.base / "revmux"
        self.stub.write_text(REVMUX_STUB)
        self.stub.chmod(self.stub.stat().st_mode | stat.S_IEXEC)

    def run_dry(self, *extra_args):
        env = dict(os.environ)
        env["FLOWY_REVMUX_BIN"] = str(self.stub)
        cmd = [
            str(BIN / "flowy-review"),
            "run",
            "--task-dir", str(self.task_dir),
            "--feature-dir", str(self.feature_dir),
            "--workdir", str(self.repo),
            "--base", "main",
            "--dry-run",
            *extra_args,
        ]
        r = subprocess.run(cmd, cwd=self.repo, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_context_avoids_duplicating_guides_and_specs(self):
        res = self.run_dry("--level", "standard", "--round", "r1")
        round_dir = pathlib.Path(res["round_dir"])

        goal = (round_dir / "goal.md").read_text()
        self.assertIn("TASK_PLAN_BODY", goal)
        self.assertNotIn("LONG_FEATURE_SPEC_BODY", goal)
        self.assertIn("context/0_specs.md", goal)
        self.assertEqual((round_dir / "context" / "0_specs.md").read_text(), "LONG_FEATURE_SPEC_BODY\n")

        profile = (round_dir / "profile.md").read_text()
        self.assertIn("CLAUDE.md", profile)
        self.assertIn("AGENTS.md", profile)
        self.assertNotIn("SECRET_CLAUDE_GUIDE_BODY", profile)
        self.assertNotIn("SECRET_AGENTS_GUIDE_BODY", profile)

    def test_fast_level_passes_no_verify(self):
        res = self.run_dry("--level", "fast", "--round", "r1")
        self.assertEqual(res["profile"], "focused")
        self.assertIn("--no-verify", res["command"])

    def test_standard_level_keeps_verify(self):
        res = self.run_dry("--level", "standard", "--round", "r1")
        self.assertEqual(res["profile"], "comprehensive")
        self.assertNotIn("--no-verify", res["command"])

    def test_followup_round_downgrades_to_final_profile(self):
        res = self.run_dry("--level", "heavy", "--round", "r2", "--range", "abc123..HEAD")
        self.assertEqual(res["profile"], "final")
        self.assertIn("final", res["command"])

    def test_explicit_profile_overrides_followup_downgrade(self):
        res = self.run_dry("--level", "heavy", "--profile", "expert", "--round", "r2", "--range", "abc123..HEAD")
        self.assertEqual(res["profile"], "expert")

    def test_followup_accepted_in_context(self):
        accepted = write(self.base, "accepted-r1.md", "F1 | major | ACCEPTED_FINDING_BODY\n")
        res = self.run_dry("--level", "heavy", "--round", "r2", "--range", "abc..HEAD", "--accepted", str(accepted))
        round_dir = pathlib.Path(res["round_dir"])
        self.assertEqual((round_dir / "context" / "accepted-findings.md").read_text(), accepted.read_text())
        self.assertIn("context/accepted-findings.md", (round_dir / "scope.md").read_text())

    def test_accepted_missing_or_empty_fails(self):
        missing = self.base / "nosuch-accepted.md"
        empty = write(self.base, "empty-accepted.md", "")
        env = dict(os.environ, FLOWY_REVMUX_BIN=str(self.stub))
        for path in (missing, empty):
            with self.subTest(path=path.name):
                r = subprocess.run(
                    [str(BIN / "flowy-review"), "run", "--task-dir", str(self.task_dir), "--workdir", str(self.repo),
                     "--base", "main", "--round", "r2", "--range", "abc..HEAD", "--dry-run", "--accepted", str(path)],
                    cwd=self.repo, env=env, capture_output=True, text=True,
                )
                self.assertNotEqual(r.returncode, 0)
                self.assertNotIn("unrecognized arguments", r.stderr)
                self.assertIn(path.name, r.stderr)


if __name__ == "__main__":
    unittest.main()
