import fcntl
import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path

from tests.helpers import ROOT


FAKE_AGENT = r"""#!/usr/bin/env python3
import json, os, sys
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
        (feature / "tasks/1").mkdir(parents=True)
        (feature / "tasks/1/0_plan.md").write_text("# Task\n")
        (feature / "state.md").write_text("Phase: approved\n\n## Next\nrun task 1\n")
"""


class FinishedTest(unittest.TestCase):
    def test_resume_release_ready_is_finished(self):
        loader = SourceFileLoader("flowy_resume", str(ROOT / "bin" / "flowy-resume.py"))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader("flowy_resume", loader))
        loader.exec_module(module)
        cases = (("release-ready", ["merged", "closed"], True),
                 ("release-ready", ["merged", "released"], True),
                 ("release-ready", ["merged", "pr-review"], False),
                 ("release-ready", ["closed", "closed"], False),
                 ("in-progress", ["merged", "closed"], False))
        for stage, tasks, expected in cases:
            with self.subTest(stage=stage, tasks=tasks):
                data = {"stage": stage, "tasks": {str(n): {"stage": s} for n, s in enumerate(tasks, 1)}}
                self.assertIs(module.is_finished("Phase: running\n", data), expected)


@unittest.skipUnless(shutil.which("yq"), "workspace commands require yq")
class FlowyResumeTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.engine = self.root / "engine"
        shutil.copytree(ROOT / "bin", self.engine / "bin")
        shutil.copytree(ROOT / "skills", self.engine / "skills")
        self.home = self.root / "home"
        self.backup = self.home / ".codex-backup"
        self.backup.mkdir(parents=True)
        self.repo = self.root / "service"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        self.workspace = self.engine / "workspaces" / "service"
        self.feature = self.workspace / "features" / "APP-42_example"
        self.feature.mkdir(parents=True)
        self.config = self.workspace / "flowy.yaml"
        self.config.write_text(json.dumps({"repo": str(self.repo)}))
        (self.feature / "state.md").write_text("Phase: approved\n\n## Next\nrun task 1\n")
        (self.feature / "state.json").write_text(json.dumps({
            "stage": "in-progress",
            "tasks": {"1": {"stage": "ai-review", "branch": "feature/APP-42", "session": "old-session"}},
        }))
        self.handoff = self.feature / ".run" / "resume-handoff.json"
        self.events = self.root / "events.jsonl"
        self.env = {**os.environ, "HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / ".config"),
                    "FLOWY_TEST_EVENTS": str(self.events)}
        self.env.pop("FLOWY_WS", None)
        for provider in ("claude", "codex", "agy"):
            binary = self.root / provider
            binary.write_text(FAKE_AGENT)
            binary.chmod(0o755)
            self.env[f"FLOWY_{provider.upper()}_BIN"] = str(binary)
        global_accounts = self.home / ".config" / "flowy" / "accounts.json"
        global_accounts.parent.mkdir(parents=True)
        global_accounts.write_text(json.dumps({
            "claude": ["default"], "codex": ["default", str(self.backup)], "agy": ["default"],
        }))

    def flowy(self, *args):
        return subprocess.run([self.engine / "bin" / "flowy", *args], cwd=self.repo, env=self.env,
                              capture_output=True, text=True, timeout=15)

    def agent_events(self):
        return [json.loads(line) for line in self.events.read_text().splitlines()]

    def test_checkpoint_and_fallback_to_first_ready_account(self):
        result = self.flowy("resume", "APP-42")
        self.assertEqual(result.returncode, 0, result.stderr)
        handoff = json.loads(self.handoff.read_text())
        self.assertEqual(handoff["state"]["tasks"]["1"]["session"], "old-session")
        self.assertEqual(handoff["state"]["tasks"]["1"]["stage"], "ai-review")
        self.assertEqual(handoff["resuming_agent"]["alias"], "codex_1")
        self.assertEqual(handoff["resuming_agent"]["model"], "gpt-6-luna")
        self.assertEqual([check["agent"] for check in handoff["account_checks"]], ["claude", "codex", "codex_1"])
        events = self.agent_events()
        self.assertTrue(all(event["probe"] for event in events[:3]))
        for event in events[:3]:
            self.assertNotEqual(event["cwd"], str(self.repo))
            self.assertNotIn("APP-42", " ".join(event["args"]))
        self.assertEqual(events[3]["profile"], str(self.backup))
        self.assertIn("gpt-6-luna", events[2]["args"])
        self.assertIn("gpt-6-luna", events[3]["args"])
        self.assertEqual(events[3]["handoff"], str(self.handoff))
        self.assertEqual(events[3]["cwd"], str(self.repo))
        self.assertTrue((self.home / ".agents/skills/flowy-resume/SKILL.md").is_file())

    def test_explicit_agent_and_failed_probe_never_try_another_account(self):
        result = self.flowy("resume", self.feature.name, "--agent=claude")
        self.assertEqual(result.returncode, 2)
        self.assertIn("usage limit", result.stderr)
        self.assertTrue(self.handoff.exists())
        self.assertEqual([event["provider"] for event in self.agent_events()], ["claude"])
        result = self.flowy("resume", self.feature.name, "--agent=agy")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--prompt-interactive", self.agent_events()[-1]["args"])
        self.assertIn("gemini-4-hydrogen-medium", self.agent_events()[-1]["args"])
        self.assertTrue((self.home / ".gemini/antigravity-cli/skills/flowy-resume/SKILL.md").is_file())

    def test_workspace_override_preview_and_active_features(self):
        self.config.write_text(json.dumps({"repo": str(self.repo), "agent_accounts": {"claude": ["default"]}}))
        other = self.workspace / "features" / "APP-43_closed"
        other.mkdir()
        (other / "state.md").write_text("Phase: done\n")
        (self.workspace / "features" / "untracked-directory").mkdir()
        result = self.flowy("features")
        self.assertEqual(result.stdout.splitlines(), [self.feature.name])
        self.assertEqual(self.flowy("resume", "--list-agents").stdout.splitlines(), ["claude"])
        self.assertEqual(self.flowy("resume", self.feature.name, "--agent=codex").returncode, 2)
        result = self.flowy("resume", self.feature.name, "--dry-run")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.events.exists())
        self.assertFalse(self.handoff.exists())

    def test_second_launcher_cannot_take_the_same_feature(self):
        self.handoff.parent.mkdir()
        with (self.handoff.parent / "resume.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            result = self.flowy("resume", self.feature.name)
        self.assertEqual(result.returncode, 2)
        self.assertIn("already running", result.stderr)
        self.assertFalse(self.events.exists())

    def test_planners_handoff_to_fresh_cost_effective_sessions_on_same_account(self):
        cases = (
            ("codex_1", "gpt-6.2-astra", "gpt-6-luna"),
            ("agy", "gemini-4-neon-xhigh", "gemini-4-hydrogen-medium"),
        )
        for alias, planner, executor in cases:
            with self.subTest(agent=alias):
                feature = self.workspace / "features" / f"APP-44_{alias}"
                feature.mkdir()
                (feature / "state.md").write_text("Phase: plan\n\n## Next\nfinish the plan\n")
                self.env["FLOWY_TEST_PLAN_STATUS"] = "approved"
                self.events.write_text("")
                result = self.flowy("resume", feature.name, f"--agent={alias}")
                self.assertEqual(result.returncode, 0, result.stderr)
                events = self.agent_events()
                self.assertEqual([event["probe"] for event in events], [True, False, True, False])
                for event, model in zip(events, [planner, planner, executor, executor]):
                    self.assertIn(model, event["args"])
                handoff = json.loads((feature / ".run/resume-handoff.json").read_text())
                self.assertEqual(handoff["phase"], "execution")
                self.assertEqual(handoff["previous_resume"]["model"], planner)
                self.assertEqual(handoff["resuming_agent"]["alias"], alias)

    def test_draft_checkpoint_does_not_handoff_and_workspace_model_is_used(self):
        self.config.write_text(json.dumps({"repo": str(self.repo), "agents": {
            "orchestrator": {"provider": "codex", "model": "configured-planner"},
        }}))
        (self.feature / "state.json").write_text('{"stage":"decomposition","tasks":{"1":{"stage":"todo"}}}')
        (self.feature / "state.md").write_text("Phase: approved\n\n## Next\nfinish decomposing tasks\n")
        self.env["FLOWY_TEST_PLAN_STATUS"] = "draft"
        result = self.flowy("resume", self.feature.name, "--agent=codex_1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.agent_events()), 2)
        self.assertTrue(all("configured-planner" in event["args"] for event in self.agent_events()))

    def test_resume_uses_global_role_fallback_model_when_primary_provider_hits_usage_limit(self):
        global_agents = self.home / ".config" / "flowy" / "agents.json"
        global_agents.write_text(json.dumps({
            "orchestrator": {"provider": "claude", "model": "opus", "models": {"codex": "gpt-6.2-sol"}},
            "runner": {"provider": "claude", "model": "sonnet", "models": {"codex": "gpt-6.2-sol"}},
        }))
        result = self.flowy("resume", "APP-42")
        self.assertEqual(result.returncode, 0, result.stderr)
        handoff = json.loads(self.handoff.read_text())
        self.assertEqual(handoff["resuming_agent"]["alias"], "codex_1")
        self.assertEqual(handoff["resuming_agent"]["model"], "gpt-6.2-sol")
        events = self.agent_events()
        self.assertIn("gpt-6.2-sol", events[-1]["args"])
