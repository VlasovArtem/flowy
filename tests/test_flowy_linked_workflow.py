"""End-to-end tests for linked-workspace evidence recording, discovery, and resume preservation."""
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.helpers import ROOT

FAKE_AGENT = r"""#!/usr/bin/env python3
import json, os, subprocess, sys
from pathlib import Path

name = Path(sys.argv[0]).name
args = sys.argv[1:]
probe = "--json" in args or "--print" in args
event = {"provider": name, "probe": probe, "args": args, "cwd": os.getcwd(),
         "profile": os.environ.get("CODEX_HOME"), "home": os.environ.get("HOME")}
if not probe:
    event["handoff"] = os.environ.get("FLOWY_RESUME_HANDOFF")
with open(os.environ["FLOWY_TEST_EVENTS"], "a") as out:
    out.write(json.dumps(event) + "\n")
if probe and (name == "claude" or name == "codex" and not event["profile"]):
    print("Usage limit reached", file=sys.stderr)
    sys.exit(1)
if probe and name == "codex":
    print(json.dumps({"type": "item.completed", "item": {"type": "agent_message", "text": "FLOWY_READY"}}))
    print(json.dumps({"type": "turn.completed"}))
elif probe:
    print(json.dumps({"status": "success", "response": "FLOWY_READY"}))
elif os.environ.get("FLOWY_TEST_PLAN_STATUS"):
    handoff = json.loads(Path(event["handoff"]).read_text())
    if handoff["phase"] == "planning":
        feature = Path(handoff["feature_dir"])
        status = os.environ["FLOWY_TEST_PLAN_STATUS"]
        (feature / "1_plan.md").write_text(f"---\nstatus: {status}\n---\n# Plan\n")
        (feature / "tasks/1").mkdir(parents=True, exist_ok=True)
        (feature / "tasks/1/0_plan.md").write_text("# Task\n")
        if status == "approved":
            (feature / "state.md").write_text("Phase: approved\n\n## Next\nrun task 1\n")
            if os.environ.get("FLOWY_TEST_RECORD_FOLLOWUP"):
                subprocess.run(
                    [str(Path(handoff["engine"]) / "bin" / "flowy-linked"), "record", str(feature),
                     "--kind", "follow-up", "--workspace", "billing",
                     "--summary", os.environ["FLOWY_TEST_RECORD_FOLLOWUP"]],
                    check=True,
                )
"""


def _git(repo: Path, *args: str) -> str:
    env = {
        **os.environ,
        "GIT_AUTHOR_NAME": "Test User",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test User",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }
    res = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
        env=env,
    )
    return res.stdout.strip()


@unittest.skipUnless(shutil.which("yq") and shutil.which("git"), "requires yq and git")
class LinkedWorkflowTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.engine = self.root / "engine"
        shutil.copytree(ROOT / "bin", self.engine / "bin", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "skills", self.engine / "skills", ignore=shutil.ignore_patterns("__pycache__"))
        shutil.copytree(ROOT / "adapters", self.engine / "adapters", ignore=shutil.ignore_patterns("__pycache__"))
        self.home = self.root / "home"
        self.backup = self.home / ".codex-backup"
        self.backup.mkdir(parents=True)

        self.orders_repo = self.root / "repos" / "orders"
        self.orders_repo.mkdir(parents=True)
        _git(self.orders_repo, "init")
        (self.orders_repo / "README.md").write_text("orders service\n")
        _git(self.orders_repo, "add", "README.md")
        _git(self.orders_repo, "commit", "-m", "init orders")

        self.billing_repo = self.root / "repos" / "billing"
        self.billing_repo.mkdir(parents=True)
        _git(self.billing_repo, "init")
        (self.billing_repo / "consumers").mkdir()
        (self.billing_repo / "consumers" / "limits.py").write_text(
            "def handle_event(event):\n"
            "    if event['type'] == 'account-limit':\n"
            "        return enforce_limit(event['account_id'])\n"
        )
        _git(self.billing_repo, "add", "consumers/limits.py")
        _git(self.billing_repo, "commit", "-m", "add account-limit consumer")
        self.billing_sha = _git(self.billing_repo, "rev-parse", "HEAD")

        self.orders_ws = self.engine / "workspaces" / "orders"
        self.billing_ws = self.engine / "workspaces" / "billing"
        self.orders_ws.mkdir(parents=True)
        self.billing_ws.mkdir(parents=True)
        (self.billing_ws / "flowy.yaml").write_text(json.dumps({"repo": str(self.billing_repo)}))
        (self.orders_ws / "flowy.yaml").write_text(json.dumps({
            "repo": str(self.orders_repo),
            "linked_workspaces": [
                {"workspace": "billing", "context": "billing event consumers"},
            ],
        }))

        self.feature = self.orders_ws / "features" / "ORD-12_limits"
        self.feature.mkdir(parents=True)
        (self.feature / "state.md").write_text("Phase: plan\n\n## Next\nfinish the plan\n")
        (self.feature / "state.json").write_text(json.dumps({"stage": "planning", "tasks": {}}))

        self.events = self.root / "events.jsonl"
        self.env = {
            **os.environ,
            "HOME": str(self.home),
            "XDG_CONFIG_HOME": str(self.home / ".config"),
            "FLOWY_TEST_EVENTS": str(self.events),
        }
        self.env.pop("FLOWY_WS", None)
        self.env.pop("FLOWY_CONFIG", None)
        for provider in ("claude", "codex", "agy"):
            binary = self.root / provider
            binary.write_text(FAKE_AGENT)
            binary.chmod(0o755)
            self.env[f"FLOWY_{provider.upper()}_BIN"] = str(binary)
        global_accounts = self.home / ".config" / "flowy" / "accounts.json"
        global_accounts.parent.mkdir(parents=True)
        global_accounts.write_text(json.dumps({
            "claude": ["default"],
            "codex": ["default", str(self.backup)],
            "agy": ["default"],
        }))

    def run_linked(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(self.engine / "bin" / "flowy-linked"), *args],
            cwd=self.orders_repo,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def run_flowy(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(self.engine / "bin" / "flowy"), *args],
            cwd=cwd or self.orders_repo,
            env=self.env,
            capture_output=True,
            text=True,
            timeout=15,
        )

    def test_records_citations_unresolved_checks_and_follow_ups(self):
        res_cite = self.run_linked(
            "record", str(self.feature),
            "--kind", "citation",
            "--workspace", "billing",
            "--sha", self.billing_sha,
            "--path", "consumers/limits.py",
            "--lines", "1-3",
            "--summary", "Consumes account-limit events",
        )
        self.assertEqual(res_cite.returncode, 0, res_cite.stderr)

        # Duplicate identical citation should be deduplicated
        res_dup = self.run_linked(
            "record", str(self.feature),
            "--kind", "citation",
            "--workspace", "billing",
            "--sha", self.billing_sha,
            "--path", "consumers/limits.py",
            "--lines", "1-3",
            "--summary", "Consumes account-limit events",
        )
        self.assertEqual(res_dup.returncode, 0, res_dup.stderr)

        res_unres = self.run_linked(
            "record", str(self.feature),
            "--kind", "unresolved",
            "--workspace", "contracts",
            "--reason", "missing_repo",
            "--message", "Checkout does not exist locally",
            "--context", "shared event schemas",
        )
        self.assertEqual(res_unres.returncode, 0, res_unres.stderr)

        res_follow = self.run_linked(
            "record", str(self.feature),
            "--kind", "follow-up",
            "--workspace", "billing",
            "--summary", "Update account-limit payload validation",
        )
        self.assertEqual(res_follow.returncode, 0, res_follow.stderr)

        ctx_file = self.feature / "linked-context.json"
        self.assertTrue(ctx_file.is_file(), "linked-context.json should be written")

        res_ctx = self.run_linked("context", str(self.feature), "--json")
        self.assertEqual(res_ctx.returncode, 0, res_ctx.stderr)
        data = json.loads(res_ctx.stdout)
        self.assertEqual(data["version"], 1)
        self.assertEqual(data["workspace"], "orders")
        self.assertTrue(data["updated_at"])
        self.assertEqual(len(data["citations"]), 1)
        self.assertEqual(data["citations"][0]["workspace"], "billing")
        self.assertEqual(data["citations"][0]["sha"], self.billing_sha)
        self.assertEqual(data["citations"][0]["path"], "consumers/limits.py")
        self.assertEqual(data["citations"][0]["lines"], "1-3")
        self.assertEqual(data["citations"][0]["summary"], "Consumes account-limit events")
        self.assertEqual(data["unresolved_checks"], [{
            "workspace": "contracts",
            "kind": "missing_repo",
            "message": "Checkout does not exist locally",
            "context": "shared event schemas",
        }])
        self.assertEqual(data["follow_ups"], [{
            "workspace": "billing",
            "summary": "Update account-limit payload validation",
        }])

        # Single-repo feature without linked-context.json returns empty structure
        empty_feature = self.orders_ws / "features" / "ORD-13_single"
        empty_feature.mkdir(parents=True)
        res_empty = self.run_linked("context", str(empty_feature), "--json")
        self.assertEqual(res_empty.returncode, 0, res_empty.stderr)
        empty_data = json.loads(res_empty.stdout)
        self.assertEqual(empty_data["version"], 1)
        self.assertEqual(empty_data["citations"], [])
        self.assertEqual(empty_data["unresolved_checks"], [])
        self.assertEqual(empty_data["follow_ups"], [])

        # Negative / failure-path checks for record
        missing_sha = self.run_linked(
            "record", str(self.feature), "--kind", "citation",
            "--workspace", "billing", "--path", "consumers/limits.py", "--summary", "x",
        )
        self.assertNotEqual(missing_sha.returncode, 0)
        mutable_sha = self.run_linked(
            "record", str(self.feature), "--kind", "citation",
            "--workspace", "billing", "--sha", "HEAD",
            "--path", "consumers/limits.py", "--summary", "x",
        )
        self.assertNotEqual(mutable_sha.returncode, 0)
        traversing_path = self.run_linked(
            "record", str(self.feature), "--kind", "citation",
            "--workspace", "billing", "--sha", self.billing_sha,
            "--path", "../x", "--summary", "x",
        )
        self.assertNotEqual(traversing_path.returncode, 0)

    def test_two_repo_fixture_discovers_dependency_and_preserves_evidence_on_resume(self):
        listed = self.run_linked("list", "--ws", str(self.orders_ws), "--json")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        listed_data = json.loads(listed.stdout)
        self.assertEqual([link["workspace"] for link in listed_data["links"]], ["billing"])
        self.assertEqual(listed_data["links"][0]["head"], self.billing_sha)

        grepped = self.run_linked("grep", "billing", "account-limit", "--ws", str(self.orders_ws), "--json")
        self.assertEqual(grepped.returncode, 0, grepped.stderr)
        grep_data = json.loads(grepped.stdout)
        self.assertEqual(grep_data["sha"], self.billing_sha)
        self.assertEqual(len(grep_data["matches"]), 1)
        match = grep_data["matches"][0]
        self.assertEqual(match["path"], "consumers/limits.py")
        self.assertEqual(match["line"], 2)

        read_res = self.run_linked(
            "read", "billing", match["path"],
            "--rev", grep_data["sha"],
            "--start", "1", "--end", "3",
            "--ws", str(self.orders_ws),
            "--json",
        )
        self.assertEqual(read_res.returncode, 0, read_res.stderr)
        read_data = json.loads(read_res.stdout)
        self.assertIn("account-limit", read_data["content"])

        rec = self.run_linked(
            "record", str(self.feature),
            "--kind", "citation",
            "--workspace", "billing",
            "--sha", grep_data["sha"],
            "--path", match["path"],
            "--lines", f"{read_data['start_line']}-{read_data['end_line']}",
            "--summary", "Consumes account-limit event",
        )
        self.assertEqual(rec.returncode, 0, rec.stderr)

        # Initial planning resume (draft plan -> stays in planning phase)
        self.env["FLOWY_TEST_PLAN_STATUS"] = "draft"
        res_plan = self.run_flowy("resume", self.feature.name, "--agent=codex_1")
        self.assertEqual(res_plan.returncode, 0, res_plan.stderr)
        handoff_path = self.feature / ".run" / "resume-handoff.json"
        plan_handoff = json.loads(handoff_path.read_text())
        self.assertEqual(plan_handoff["phase"], "planning")
        self.assertIn("linked_context", plan_handoff)
        self.assertEqual(plan_handoff["linked_context"]["citations"][0]["sha"], self.billing_sha)
        self.assertEqual(plan_handoff["linked_context"]["citations"][0]["path"], "consumers/limits.py")

        # Planning -> execution handoff refresh (planner records follow-up before handoff)
        self.env["FLOWY_TEST_PLAN_STATUS"] = "approved"
        self.env["FLOWY_TEST_RECORD_FOLLOWUP"] = "Add schema test in billing"
        res_exec = self.run_flowy("resume", self.feature.name, "--agent=codex_1")
        self.assertEqual(res_exec.returncode, 0, res_exec.stderr)
        exec_handoff = json.loads(handoff_path.read_text())
        self.assertEqual(exec_handoff["phase"], "execution")
        self.assertIn("linked_context", exec_handoff)
        self.assertEqual(exec_handoff["linked_context"]["citations"][0]["workspace"], "billing")
        self.assertEqual(exec_handoff["linked_context"]["citations"][0]["sha"], self.billing_sha)
        self.assertEqual(exec_handoff["linked_context"]["citations"][0]["lines"], "1-3")
        self.assertEqual(exec_handoff["linked_context"]["follow_ups"], [{
            "workspace": "billing",
            "summary": "Add schema test in billing",
        }])

    def test_two_repo_fixture_handles_missing_linked_checkout(self):
        contracts_ws = self.engine / "workspaces" / "contracts"
        contracts_ws.mkdir(parents=True)
        missing_repo = self.root / "repos" / "does-not-exist"
        (contracts_ws / "flowy.yaml").write_text(json.dumps({"repo": str(missing_repo)}))
        (self.orders_ws / "flowy.yaml").write_text(json.dumps({
            "repo": str(self.orders_repo),
            "linked_workspaces": [
                {"workspace": "billing", "context": "billing event consumers"},
                {"workspace": "contracts", "context": "shared schemas"},
            ],
        }))

        listed = self.run_linked("list", "--ws", str(self.orders_ws), "--json")
        self.assertEqual(listed.returncode, 0, listed.stderr)
        listed_data = json.loads(listed.stdout)
        self.assertEqual([link["workspace"] for link in listed_data["links"]], ["billing"])
        self.assertEqual(len(listed_data["diagnostics"]), 1)
        diag = listed_data["diagnostics"][0]
        self.assertEqual(diag["workspace"], "contracts")

        # Billing remains usable and citable
        grepped = self.run_linked("grep", "billing", "account-limit", "--ws", str(self.orders_ws), "--json")
        self.assertEqual(grepped.returncode, 0, grepped.stderr)
        self.assertEqual(len(json.loads(grepped.stdout)["matches"]), 1)

        rec_cite = self.run_linked(
            "record", str(self.feature),
            "--kind", "citation",
            "--workspace", "billing",
            "--sha", self.billing_sha,
            "--path", "consumers/limits.py",
            "--lines", "1-3",
            "--summary", "Consumes account-limit event",
        )
        self.assertEqual(rec_cite.returncode, 0, rec_cite.stderr)

        rec_unres = self.run_linked(
            "record", str(self.feature),
            "--kind", "unresolved",
            "--workspace", "contracts",
            "--reason", diag["kind"],
            "--message", diag["message"],
            "--context", "shared schemas",
        )
        self.assertEqual(rec_unres.returncode, 0, rec_unres.stderr)

        doctor = self.run_flowy("doctor")
        self.assertEqual(doctor.returncode, 1)
        self.assertIn("FAIL [orders] linked_workspaces (contracts)", doctor.stdout)
        self.assertNotIn("FAIL [orders] linked_workspaces (billing)", doctor.stdout)

        res_resume = self.run_flowy("resume", self.feature.name, "--agent=codex_1")
        self.assertEqual(res_resume.returncode, 0, res_resume.stderr)
        handoff = json.loads((self.feature / ".run" / "resume-handoff.json").read_text())
        self.assertIn("linked_context", handoff)
        self.assertEqual(len(handoff["linked_context"]["citations"]), 1)
        self.assertEqual(handoff["linked_context"]["unresolved_checks"][0]["workspace"], "contracts")
        self.assertEqual(handoff["linked_context"]["unresolved_checks"][0]["kind"], diag["kind"])

        # flowy-resume tolerates corrupt/non-dict linked-context.json
        for bad_payload in ("{not valid json", "[]"):
            (self.feature / "linked-context.json").write_text(bad_payload)
            res_bad = self.run_flowy("resume", self.feature.name, "--agent=codex_1")
            self.assertEqual(res_bad.returncode, 0, res_bad.stderr)
            bad_handoff = json.loads((self.feature / ".run" / "resume-handoff.json").read_text())
            self.assertNotIn("linked_context", bad_handoff)


if __name__ == "__main__":
    unittest.main()
