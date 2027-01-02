import fcntl
import importlib.util
import json
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock
from importlib.machinery import SourceFileLoader
from pathlib import Path

from tests.helpers import copy_tree, ROOT, write_exec
from tests.state_helper import write_state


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
    event["flowy_agent"] = os.environ.get("FLOWY_AGENT")
    event["orchestrator_agent"] = os.environ.get("FLOWY_ORCHESTRATOR_AGENT")
    event["planner_agent"] = os.environ.get("FLOWY_PLANNER_AGENT")
with open(os.environ["FLOWY_TEST_EVENTS"], "a") as out:
    out.write(json.dumps(event) + "\n")
claude_ok = bool(os.environ.get("FLOWY_TEST_CLAUDE_OK"))
if probe and (name == "claude" and not claude_ok or name == "codex" and not event["profile"]):
    print("Usage limit reached", file=sys.stderr)
    sys.exit(1)
if probe and name == "claude":
    print(json.dumps({"result": "FLOWY_READY"}))
elif probe and name == "codex":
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
        if os.environ.get("FLOWY_TEST_TWO_TASKS"):
            (feature / "state.json").write_text(json.dumps(  # raw-state-ok
                {"stage": "decomposition", "tasks": {"1": {"stage": "todo"}, "2": {"stage": "todo"}}}))
if not probe and os.environ.get("FLOWY_TEST_EXIT"):
    sys.exit(int(os.environ["FLOWY_TEST_EXIT"]))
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

    def test_foreign_feature_is_refused(self):
        loader = SourceFileLoader("flowy_resume", str(ROOT / "bin" / "flowy-resume.py"))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader("flowy_resume", loader))
        loader.exec_module(module)
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as home, \
                mock.patch.dict(os.environ, {"HOME": home}):
            feature = Path(tmp) / "features" / "f1"
            write_state(feature, {"feature": "f1", "stage": "in-progress", "needs": [],
                                  "tasks": {"1": {"stage": "implementation"}}}, home=home)
            (feature / "state.local.json").unlink()
            self.assertTrue(module.flowy_statefile.is_foreign(feature))
            line = module.flowy_statefile.adopt_line(feature)
            with mock.patch.object(module, "run_phase", create=True) as run_phase:
                with self.assertRaises(ValueError) as caught:
                    module.resume(feature, Path(tmp), Path(tmp), {}, Path(home), {})
            self.assertEqual(str(caught.exception), line)
            run_phase.assert_not_called()
            self.assertFalse((feature / ".run" / "resume-handoff.json").exists())

    def test_resume_feature_branch_without_pr_is_not_finished(self):
        loader = SourceFileLoader("flowy_resume", str(ROOT / "bin" / "flowy-resume.py"))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader("flowy_resume", loader))
        loader.exec_module(module)
        data = {"stage": "release-ready", "branch": "epic/f", "tasks": {"1": {"stage": "merged"}}}
        self.assertIs(module.is_finished("Phase: waiting-review\n", data), False)
        self.assertIs(module.is_finished("Phase: waiting-review\n", dict(data, pr=7)), False)
        self.assertIs(module.is_finished("Phase: waiting-review\n", dict(data, pr=7, pr_issues="")), False)
        self.assertIs(module.is_finished("Phase: waiting-review\n", dict(data, pr=7, pr_issues="3")), False)
        current = dict(data, issue=10, tasks={"1": {"stage": "merged", "issue": 11}})
        self.assertIs(module.is_finished("Phase: waiting-review\n", dict(current, pr=7, pr_issues="10,11")), True)
        self.assertIs(module.is_finished("Phase: waiting-review\n", dict(current, pr=7, pr_issues="11")), True)

    def test_open_draft_not_finished(self):
        loader = SourceFileLoader("flowy_resume", str(ROOT / "bin" / "flowy-resume.py"))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader("flowy_resume", loader))
        loader.exec_module(module)
        data = {"stage": "in-progress", "branch": "epic/f", "pr": 7, "issue": 10,
                "tasks": {"1": {"stage": "merged", "issue": 11}, "2": {"stage": "pr-review", "issue": 12}}}
        self.assertIs(module.is_finished("Phase: waiting-review\n", data), False)


class ResumeBase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.engine = self.root / "engine"
        copy_tree(ROOT / "bin", self.engine / "bin")
        copy_tree(ROOT / "skills", self.engine / "skills")
        copy_tree(ROOT / "adapters", self.engine / "adapters")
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
        self.config.write_text(json.dumps({"engine": "model", "repo": str(self.repo)}))
        (self.feature / "state.md").write_text("Phase: approved\n\n## Next\nrun task 1\n")
        write_state(self.feature, {
            "stage": "in-progress",
            "tasks": {"1": {"stage": "ai-review", "branch": "feature/APP-42", "session": "old-session"}},
        }, home=self.home)  # the engine runs under it
        self.handoff = self.feature / ".run" / "resume-handoff.json"
        self.events = self.root / "events.jsonl"
        self.env = {**os.environ, "HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / ".config"),
                    "FLOWY_TEST_EVENTS": str(self.events)}
        self.env.pop("FLOWY_WS", None)
        for provider in ("claude", "codex", "agy"):
            binary = self.root / provider
            write_exec(binary, FAKE_AGENT)
            self.env[f"FLOWY_{provider.upper()}_BIN"] = str(binary)
        global_accounts = self.home / ".config" / "flowy" / "accounts.json"
        global_accounts.parent.mkdir(parents=True, exist_ok=True)
        global_accounts.write_text(json.dumps({
            "claude": ["default"], "codex": ["default", str(self.backup)], "agy": ["default"],
        }))

    def flowy(self, *args):
        return subprocess.run([self.engine / "bin" / "flowy", *args], cwd=self.repo, env=self.env,
                              capture_output=True, text=True, timeout=15)

    def agent_events(self):
        return [json.loads(line) for line in self.events.read_text().splitlines()]

@unittest.skipUnless(shutil.which("yq"), "workspace commands require yq")
class FlowyResumeTest(ResumeBase):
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

    def test_codex_add_dir_is_current_outside_workspace(self):
        shutil.rmtree(self.workspace)
        outside = self.root / "outside" / "service"
        (outside / "features").mkdir(parents=True)
        (outside / "flowy.yaml").write_text(json.dumps({"repo": str(self.repo)}))
        feature = outside / "features" / "APP-42_example"
        feature.mkdir()
        (feature / "state.md").write_text("Phase: approved\n\n## Next\nrun task 1\n")
        write_state(feature, {
            "stage": "in-progress",
            "tasks": {"1": {"stage": "ai-review", "branch": "feature/APP-42", "session": "old-session"}},
        }, home=self.home)  # the engine runs under it
        (self.engine / "workspaces" / "service.path").write_text(f"{outside}\n")
        other_repo = self.root / "other-service"
        other_repo.mkdir()
        subprocess.run(["git", "init", "-q", str(other_repo)], check=True)
        other = self.root / "outside" / "other"
        other.mkdir()
        (other / "flowy.yaml").write_text(json.dumps({"repo": str(other_repo)}))
        (self.engine / "workspaces" / "other.path").write_text(f"{other}\n")
        result = self.flowy("resume", "APP-42", "--agent=codex_1")
        self.assertEqual(result.returncode, 0, result.stderr)
        launch = self.agent_events()[-1]
        self.assertFalse(launch["probe"])
        args = launch["args"]
        added = [args[i + 1] for i, a in enumerate(args) if a == "--add-dir"]
        self.assertEqual([str(outside)], added)
        self.assertNotIn(str(other), " ".join(args))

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
        self.config.write_text(json.dumps({"engine": "model", "repo": str(self.repo), "agent_accounts": {"claude": ["default"]}}))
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

    def test_resume_renames_current_session(self):
        fake_bin = self.root / "fakebin"
        fake_bin.mkdir()
        log = self.root / "agtermctl.log"
        write_exec(fake_bin / "agtermctl", f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> '{log}'\nexit 1\n")
        self.env["PATH"] = f"{fake_bin}{os.pathsep}{self.env['PATH']}"
        self.env["AGTERM_SESSION_ID"] = "S9"
        for key in ("AGTERM_SOCKET", "AGTERM_WINDOW_ID", "FLOWY_AUTOMATION_RUN"):
            self.env.pop(key, None)
        planning = self.workspace / "features" / "APP-43_planning"
        planning.mkdir()
        (planning / "state.md").write_text("Phase: plan\n\n## Next\nfinish the plan\n")
        for feature, role in (("APP-42_example", "orchestrator"), ("APP-43_planning", "planner")):
            with self.subTest(feature=feature):
                log.write_text("")
                self.events.write_text("")
                result = self.flowy("resume", feature)
                self.assertEqual(result.returncode, 0, result.stderr)  # a failed rename is ignored
                self.assertEqual(log.read_text().splitlines(),
                                 [f"session rename {feature}#{role} --target S9"])
                self.assertFalse(self.agent_events()[-1]["probe"])  # the agent still started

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
                    if alias == "codex_1" and not event["probe"]:
                        self.assertEqual(event["args"][:4], ["-s", "danger-full-access", "-a", "never"])
                        self.assertEqual(event["flowy_agent"], alias)
                    else:
                        self.assertNotIn("danger-full-access", event["args"])
                handoff = json.loads((feature / ".run/resume-handoff.json").read_text())
                self.assertEqual(handoff["phase"], "execution")
                self.assertEqual(handoff["previous_resume"]["model"], planner)
                self.assertEqual(handoff["resuming_agent"]["alias"], alias)

    def test_draft_checkpoint_does_not_handoff_and_workspace_model_is_used(self):
        self.config.write_text(json.dumps({"engine": "model", "repo": str(self.repo), "agents": {
            "orchestrator": {"provider": "codex", "model": "configured-planner"},
        }}))
        (self.feature / "state.json").write_text('{"stage":"decomposition","tasks":{"1":{"stage":"todo"}}}')  # raw-state-ok
        (self.feature / "state.md").write_text("Phase: approved\n\n## Next\nfinish decomposing tasks\n")
        self.env["FLOWY_TEST_PLAN_STATUS"] = "draft"
        result = self.flowy("resume", self.feature.name, "--agent=codex_1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(len(self.agent_events()), 2)
        self.assertTrue(all("configured-planner" in event["args"] for event in self.agent_events()))
        self.env["FLOWY_TEST_CLAUDE_OK"] = "1"
        cases = (
            ("claude draft", "draft", None, 0),
            ("claude approved, planner fails", "approved", "3", 3),
            ("claude approved, planner ok", "approved", None, 0),
        )
        for name, status, exit_code, expected in cases:
            with self.subTest(name):
                feature = self.workspace / "features" / f"APP-45_{name.replace(' ', '_').replace(',', '')}"
                feature.mkdir()
                (feature / "state.md").write_text("Phase: plan\n\n## Next\nfinish the plan\n")
                self.env["FLOWY_TEST_PLAN_STATUS"] = status
                self.env.pop("FLOWY_TEST_EXIT", None)
                if exit_code:
                    self.env["FLOWY_TEST_EXIT"] = exit_code
                self.events.write_text("")
                result = self.flowy("resume", feature.name, "--agent=claude")
                self.assertEqual(result.returncode, expected, result.stderr)
                handed_over = name.endswith("planner ok")
                self.assertEqual([event["probe"] for event in self.agent_events()],
                                 [True, False, True, False] if handed_over else [True, False])
                handoff = json.loads((feature / ".run/resume-handoff.json").read_text())
                self.assertEqual(handoff["phase"], "execution" if handed_over else "planning")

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


ROLES = {
    "orchestrator": {"provider": "claude", "model": "opus"},
    "runner": {"provider": "claude", "model": "sonnet"},
    "implementer": {"provider": "claude", "model": "sonnet"},
    "judge": {"provider": "jev", "model": "jev-1.14.0"},
    "second_reviewer": {"provider": "none", "model": ""},
}
PHASE_LINE = re.compile(r"^phase: (\w+) account=(\S+) model=(\S+)$")
ROLE_LINE = re.compile(r"^  (\w+): (\w+)/(\S+)$")


@unittest.skipUnless(shutil.which("yq"), "workspace commands require yq")
class ResumeAgentFlagsTest(ResumeBase):
    """--agent / --orchestrator-agent: per-phase accounts, env, handoff round-trip, notices."""

    def setUp(self):
        super().setUp()
        self.planning = self.workspace / "features" / "APP-50_planning"
        self.planning.mkdir()
        (self.planning / "state.md").write_text("Phase: plan\n\n## Next\nfinish the plan\n")

    def with_roles(self, roles=None):
        self.config.write_text(json.dumps({"engine": "model", "repo": str(self.repo), "agents": roles or ROLES}))

    def save_handoff(self, feature, **data):
        path = feature / ".run" / "resume-handoff.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(data) if isinstance(data, dict) else data)
        return path

    def sections(self, stdout):
        """phase -> (account, model, role lines [(role, provider, model)], other indented lines)."""
        result, current = {}, None
        for line in stdout.splitlines():
            match = PHASE_LINE.match(line)
            if match:
                current = match[1]
                result[current] = {"account": match[2], "model": match[3], "roles": [], "other": []}
            elif current and line.startswith("  "):
                role = ROLE_LINE.match(line)
                (result[current]["roles"].append(role.groups()) if role else result[current]["other"].append(line))
        return result

    def launches(self):
        return [event for event in self.agent_events() if not event["probe"]]

    def test_resume_precedence_table(self):
        cases = (
            # flags, saved (agent, orchestrator_agent), expected (planning, execution)
            (("--orchestrator-agent=agy", "--agent=codex_1"), {}, ("agy", "codex_1")),
            (("--agent=codex_1",), {}, ("codex_1", "codex_1")),
            (("--agent=codex_1",), {"orchestrator_agent": "agy"}, ("agy", "codex_1")),
            ((), {"agent": "codex_1"}, ("codex_1", "codex_1")),
            ((), {"agent": "codex_1", "orchestrator_agent": "agy"}, ("agy", "codex_1")),
            (("--orchestrator-agent=agy",), {"agent": "codex_1", "orchestrator_agent": "codex"}, ("agy", "codex_1")),
            (("--agent=agy",), {"agent": "codex_1"}, ("agy", "agy")),
            (("--orchestrator-agent=claude",), {"agent": "codex_1"}, ("claude", "codex_1")),
        )
        for flags, saved, (planning, execution) in cases:
            with self.subTest(flags=flags, saved=saved):
                self.save_handoff(self.planning, **saved)
                result = self.flowy("resume", self.planning.name, "--dry-run", *flags)
                self.assertEqual(result.returncode, 0, result.stderr)
                sections = self.sections(result.stdout)
                self.assertEqual(sections["planning"]["account"], planning)
                self.assertEqual(sections["execution"]["account"], execution)
        self.assertFalse(self.events.exists())

    def test_orchestrator_agent_only_leaves_execution(self):
        self.with_roles()
        result = self.flowy("resume", self.feature.name, "--orchestrator-agent=claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        handoff = json.loads(self.handoff.read_text())
        self.assertEqual([check["agent"] for check in handoff["account_checks"]], ["claude", "codex", "codex_1"])
        self.assertEqual(handoff["resuming_agent"]["alias"], "codex_1")
        launch = self.launches()[-1]
        self.assertIsNone(launch["flowy_agent"])
        self.assertEqual(launch["orchestrator_agent"], "claude")
        dry = self.flowy("resume", self.feature.name, "--dry-run", "--orchestrator-agent=agy")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        listed = {role for section in self.sections(dry.stdout).values() for role, _, _ in section["roles"]}
        self.assertTrue(listed <= {"planner"}, listed)
        self.assertIn("planner", listed)
        self.assertNotIn("", dry.stdout.splitlines())
        self.assertIn("phase: planning account=agy model=", dry.stdout)
        self.assertIn("  claude: ", dry.stdout)
        self.assertIn("  codex_1: ", dry.stdout)

    def test_resume_rejects_bad_selectors(self):
        feature = self.feature.name
        (self.engine / "adapters/agents/agy").unlink()
        cases = (
            ("unknown agent", ("--agent=nope",), None),
            ("unknown orchestrator", ("--orchestrator-agent=nope",), None),
            ("empty agent", ("--agent=",), None),
            ("empty orchestrator", ("--orchestrator-agent=",), None),
            ("stale saved agent", (), {"agent": "codex_9"}),
            ("stale saved orchestrator", (), {"orchestrator_agent": "codex_9"}),
            ("agent without adapter", ("--agent=agy",), None),
            ("orchestrator without adapter", ("--orchestrator-agent=agy",), None),
            ("saved without adapter", (), {"agent": "agy"}),
        )
        for name, flags, saved in cases:
            with self.subTest(name):
                if self.handoff.exists():
                    self.handoff.unlink()
                if saved:
                    self.save_handoff(self.feature, **saved)
                result = self.flowy("resume", feature, *flags)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("available selectors", result.stderr)
                self.assertIn("codex_1", result.stderr)
                self.assertFalse(self.events.exists())
        self.env["FLOWY_CODEX_BIN"] = str(self.root / "missing-codex")
        if self.handoff.exists():
            self.handoff.unlink()
        result = self.flowy("resume", feature, "--agent=codex_1")
        self.assertEqual(result.returncode, 2, result.stderr)
        self.assertFalse(self.events.exists())

    def test_valid_flag_overrides_stale_saved_selector(self):
        self.env["FLOWY_TEST_CLAUDE_OK"] = "1"
        for saved, flag in (({"agent": "codex_9"}, "--agent=claude"),
                            ({"orchestrator_agent": "codex_9"}, "--orchestrator-agent=claude")):
            with self.subTest(saved=saved):
                self.save_handoff(self.feature, **saved)
                result = self.flowy("resume", self.feature.name, flag)
                self.assertEqual(result.returncode, 0, result.stderr)

    def test_single_selector_failure_names_selector(self):
        result = self.flowy("resume", self.feature.name, "--agent=claude")
        self.assertEqual(result.returncode, 2)
        self.assertIn("flowy resume: claude: usage limit or quota reached", result.stderr)

    def test_null_agents_config_and_child_env_clean(self):
        self.config.write_text(json.dumps({"engine": "model", "repo": str(self.repo), "agents": None}))
        self.env["FLOWY_AGENT"] = "stale"
        self.env["FLOWY_ORCHESTRATOR_AGENT"] = "stale"
        result = self.flowy("resume", self.feature.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        launch = self.launches()[-1]
        self.assertIsNone(launch["flowy_agent"])
        self.assertIsNone(launch["orchestrator_agent"])
        result = self.flowy("resume", self.feature.name, "--agent=codex_1")
        self.assertEqual(result.returncode, 0, result.stderr)
        launch = self.launches()[-1]
        self.assertEqual((launch["flowy_agent"], launch["orchestrator_agent"]), ("codex_1", "codex_1"))

    def test_planner_not_promoted_when_only_orchestrator_selected(self):
        self.env["FLOWY_TEST_CLAUDE_OK"] = "1"
        self.env["FLOWY_TEST_PLAN_STATUS"] = "approved"
        feature = self.workspace / "features" / "APP-53_orch_only"
        feature.mkdir()
        (feature / "state.md").write_text("Phase: plan\n\n## Next\nfinish the plan\n")
        result = self.flowy("resume", feature.name, "--orchestrator-agent=codex_1")
        self.assertEqual(result.returncode, 0, result.stderr)
        handoff = json.loads((feature / ".run/resume-handoff.json").read_text())
        self.assertEqual(handoff["phase"], "execution")
        self.assertEqual(handoff["previous_resume"]["alias"], "codex_1")
        self.assertEqual(handoff["resuming_agent"]["alias"], "claude")

    def test_resume_dry_run_lists_overrides(self):
        self.with_roles()
        result = self.flowy("resume", self.planning.name, "--dry-run", "--agent=codex_1")
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = result.stdout.splitlines()
        self.assertIn("phase: planning account=codex_1 model=gpt-6.2-astra", lines)
        self.assertIn("phase: execution account=codex_1 model=gpt-6-luna", lines)
        sections = self.sections(result.stdout)
        for phase in ("planning", "execution"):
            self.assertEqual(sections[phase]["roles"], [("implementer", "codex", "gpt-6-luna"),
                                                        ("judge", "codex", "gpt-6-luna"),
                                                        ("orchestrator", "codex", "gpt-6-luna"),
                                                        ("planner", "codex", "gpt-6.2-astra"),
                                                        ("runner", "codex", "gpt-6-luna")])
        self.assertNotIn("kept judge", result.stdout)
        self.assertNotIn("kept", result.stderr)
        self.assertFalse(self.events.exists())
        self.assertFalse((self.planning / ".run/resume-handoff.json").exists())

    def test_handoff_saves_and_reuses_agents(self):
        result = self.flowy("resume", self.feature.name, "--agent=codex_1", "--planner-agent=agy")
        self.assertEqual(result.returncode, 0, result.stderr)
        handoff = json.loads(self.handoff.read_text())
        self.assertEqual((handoff["agent"], handoff["planner_agent"]), ("codex_1", "agy"))
        self.assertNotIn("orchestrator_agent", handoff)
        result = self.flowy("resume", self.feature.name, "--agent=agy")
        self.assertEqual(result.returncode, 0, result.stderr)
        handoff = json.loads(self.handoff.read_text())
        self.assertEqual((handoff["agent"], handoff["planner_agent"]), ("agy", "agy"))
        result = self.flowy("resume", self.feature.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        launch = self.launches()[-1]
        self.assertEqual((launch["provider"], launch["flowy_agent"], launch["planner_agent"]), ("agy", "agy", "agy"))
        self.save_handoff(self.feature, agent="codex_1", orchestrator_agent="agy")
        result = self.flowy("resume", self.feature.name)
        self.assertEqual(result.returncode, 0, result.stderr)
        handoff = json.loads(self.handoff.read_text())
        self.assertEqual((handoff["agent"], handoff["planner_agent"]), ("codex_1", "agy"))
        launch = self.launches()[-1]
        self.assertEqual((launch["provider"], launch["planner_agent"]), ("codex", "agy"))
        for name, content in (("legacy", json.dumps({"resuming_agent": {"alias": "agy"}})), ("corrupt", "{not json"),
                              ("list", "[]")):
            with self.subTest(name):
                self.handoff.write_text(content)
                result = self.flowy("resume", self.feature.name)
                self.assertEqual(result.returncode, 0, result.stderr)
                handoff = json.loads(self.handoff.read_text())
                self.assertIsNone(handoff.get("agent"))
                self.assertIsNone(handoff.get("planner_agent"))
                self.assertIsNone(self.launches()[-1]["flowy_agent"])

    def test_resume_execution_env_after_planning(self):
        self.env["FLOWY_TEST_PLAN_STATUS"] = "approved"
        cases = (
            ("split", ("--agent=codex_1", "--orchestrator-agent=agy"), "agy", "codex_1", "agy"),
            ("agent only", ("--agent=codex_1",), "codex_1", "codex_1", "codex_1"),
        )
        for name, flags, planner, executor, orchestrator in cases:
            with self.subTest(name):
                feature = self.workspace / "features" / f"APP-51_{name.replace(' ', '_')}"
                feature.mkdir()
                (feature / "state.md").write_text("Phase: plan\n\n## Next\nfinish the plan\n")
                self.events.write_text("")
                result = self.flowy("resume", feature.name, *flags)
                self.assertEqual(result.returncode, 0, result.stderr)
                events = self.agent_events()
                self.assertEqual([event["probe"] for event in events], [True, False, True, False])
                self.assertEqual([event["provider"].split("_")[0] for event in events[1::2]],
                                 [planner.split("_")[0], executor.split("_")[0]])
                for launch in events[1::2]:
                    self.assertEqual((launch["flowy_agent"], launch["orchestrator_agent"]), (executor, orchestrator))
                handoff = json.loads((feature / ".run/resume-handoff.json").read_text())
                self.assertEqual(handoff["phase"], "execution")
                self.assertEqual(handoff["resuming_agent"]["alias"], executor)
                self.assertEqual(handoff["previous_resume"]["alias"], planner)

    def test_claude_planner_then_codex_execution(self):
        self.env["FLOWY_TEST_CLAUDE_OK"] = "1"
        self.env["FLOWY_TEST_PLAN_STATUS"] = "approved"
        cases = (
            ("codex execution", ("--orchestrator-agent=claude", "--agent=codex_1"), 4),
            ("equal selector", ("--orchestrator-agent=claude", "--agent=claude"), 4),
            ("claude execution", ("--agent=claude",), 4),
            ("no execution selector", ("--orchestrator-agent=claude",), 4),
        )
        for name, flags, count in cases:
            with self.subTest(name):
                feature = self.workspace / "features" / f"APP-52_{name.replace(' ', '_')}"
                feature.mkdir()
                (feature / "state.md").write_text("Phase: plan\n\n## Next\nfinish the plan\n")
                self.events.write_text("")
                result = self.flowy("resume", feature.name, *flags)
                self.assertEqual(result.returncode, 0, result.stderr)
                events = self.agent_events()
                self.assertEqual(len(events), count)
                handoff = json.loads((feature / ".run/resume-handoff.json").read_text())
                self.assertEqual(len(events), 4)
                self.assertEqual(handoff["phase"], "execution")
                self.assertEqual(handoff["previous_resume"]["alias"], "claude")
                if name == "codex execution":
                    self.assertEqual([event["provider"] for event in events], ["claude", "claude", "codex", "codex"])
                    self.assertEqual(handoff["resuming_agent"]["alias"], "codex_1")
                else:
                    self.assertEqual([event["provider"] for event in events], ["claude"] * 4)
                    self.assertEqual(handoff["resuming_agent"]["alias"], "claude")

    def test_claude_planner_then_claude_execution(self):
        self.env["FLOWY_TEST_CLAUDE_OK"] = "1"
        self.env["FLOWY_TEST_PLAN_STATUS"] = "approved"
        self.with_roles({
            "planner": {"provider": "claude", "model": "opus-plan"},
            "orchestrator": {"provider": "claude", "model": "sonnet-run"},
            "runner": {"provider": "claude", "model": "sonnet-run"},
        })
        feature = self.workspace / "features" / "APP-54_claude_claude"
        feature.mkdir()
        (feature / "state.md").write_text("Phase: plan\n\n## Next\nfinish the plan\n")
        result = self.flowy("resume", feature.name, "--agent=claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        events = self.agent_events()
        self.assertEqual([event["probe"] for event in events], [True, False, True, False])
        self.assertEqual([event["provider"] for event in events], ["claude"] * 4)
        self.assertIn("opus-plan", events[1]["args"])
        self.assertIn("sonnet-run", events[3]["args"])
        self.assertNotIn("opus-plan", events[3]["args"])
        handoff = json.loads((feature / ".run/resume-handoff.json").read_text())
        self.assertEqual(handoff["phase"], "execution")
        self.assertEqual(handoff["previous_resume"]["alias"], "claude")
        self.assertEqual(handoff["resuming_agent"]["alias"], "claude")

    def test_claude_planner_with_partial_task_plans_does_not_hand_over(self):
        self.env["FLOWY_TEST_CLAUDE_OK"] = "1"
        self.env["FLOWY_TEST_PLAN_STATUS"] = "approved"
        self.env["FLOWY_TEST_TWO_TASKS"] = "1"
        self.with_roles()
        feature = self.workspace / "features" / "APP-55_partial"
        feature.mkdir()
        (feature / "state.md").write_text("Phase: plan\n\n## Next\nfinish the plan\n")
        result = self.flowy("resume", feature.name, "--agent=claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual([event["probe"] for event in self.agent_events()], [True, False])
        handoff = json.loads((feature / ".run/resume-handoff.json").read_text())
        self.assertEqual(handoff["phase"], "planning")

    def test_planner_agent_flag_and_old_alias(self):
        self.with_roles()
        for flag in ("--planner-agent", "--orchestrator-agent"):
            with self.subTest(flag=flag):
                result = self.flowy("resume", self.planning.name, "--dry-run", f"{flag}=agy")
                self.assertEqual(result.returncode, 0, result.stderr)
                sections = self.sections(result.stdout)
                self.assertEqual(sections["planning"]["account"], "agy")
                self.assertEqual({role for role, _, _ in sections["planning"]["roles"]}, {"planner"})
                self.assertEqual([r for r in sections["planning"]["roles"] if r[0] == "planner"][0][1], "agy")
                self.assertNotIn("agy", {a for p, s in sections.items() if p == "execution" for a in [s["account"]]})
        both = self.flowy("resume", self.planning.name, "--dry-run", "--agent=codex_1",
                          "--planner-agent=agy", "--orchestrator-agent=agy")
        self.assertEqual(both.returncode, 0, both.stderr)
        self.assertEqual(self.sections(both.stdout)["planning"]["account"], "agy")
        self.assertEqual(self.sections(both.stdout)["execution"]["account"], "codex_1")
        clash = self.flowy("resume", self.planning.name, "--dry-run", "--planner-agent=agy",
                           "--orchestrator-agent=codex_1")
        self.assertEqual(clash.returncode, 2)
        self.assertIn("--planner-agent", clash.stderr)
        self.assertIn("--orchestrator-agent", clash.stderr)
        self.assertFalse(self.events.exists())

    def test_resume_prints_kept_roles(self):
        self.with_roles()
        result = self.flowy("resume", self.feature.name, "--agent=agy")
        self.assertEqual(result.returncode, 0, result.stderr)
        kept = [line for line in result.stderr.splitlines() if line.startswith("kept ")]
        self.assertEqual(kept, ["kept judge: jev (does not permit agy)"])
        self.assertLess(result.stderr.index(kept[0]), result.stderr.index("flowy: resuming"))
        self.assertNotIn("kept", result.stdout)
        self.with_roles({"orchestrator": ROLES["orchestrator"]})
        result = self.flowy("resume", self.feature.name, "--agent=agy")
        self.assertNotIn("kept ", result.stderr)

    def test_headless_with_override_exits_2(self):
        # the flowy-spawn exit 2 itself is covered in test_flowy_spawn and test_flowy_agent_override
        self.with_roles()
        result = self.flowy("resume", self.feature.name, "--agent=codex_1")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--headless supports only provider claude", result.stderr)
        self.env["FLOWY_TEST_CLAUDE_OK"] = "1"
        result = self.flowy("resume", self.feature.name, "--agent=claude")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--headless", result.stderr)
        result = self.flowy("resume", self.feature.name)
        self.assertNotIn("--headless", result.stderr)
        # the coordinator resolves from --agent, so a non-claude planning selector alone does not warn
        result = self.flowy("resume", self.feature.name, "--agent=claude", "--orchestrator-agent=agy")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertNotIn("--headless", result.stderr)

    def test_same_selector_both_flags(self):
        self.with_roles()
        both = self.flowy("resume", self.planning.name, "--dry-run", "--agent=codex_1", "--orchestrator-agent=codex_1")
        alone = self.flowy("resume", self.planning.name, "--dry-run", "--agent=codex_1")
        self.assertEqual(both.returncode, 0, both.stderr)
        self.assertEqual(both.stdout, alone.stdout)
        self.assertIn("phase: planning account=codex_1", both.stdout)

    def test_orchestrator_agent_claude_agent_codex(self):
        self.with_roles()
        dry = self.flowy("resume", self.planning.name, "--dry-run", "--orchestrator-agent=claude", "--agent=codex_1")
        self.assertEqual(dry.returncode, 0, dry.stderr)
        sections = self.sections(dry.stdout)
        self.assertEqual(sections["planning"]["account"], "claude")
        self.assertEqual(sections["execution"]["account"], "codex_1")
        for phase in ("planning", "execution"):
            roles = {role: (provider, model) for role, provider, model in sections[phase]["roles"]}
            self.assertEqual(roles["runner"], ("codex", "gpt-6-luna"))
            self.assertEqual(roles.get("orchestrator"), ("codex", "gpt-6-luna"))
            self.assertEqual(roles["implementer"], ("codex", "gpt-6-luna"))
            self.assertNotIn("planner", roles)
        self.env["FLOWY_TEST_CLAUDE_OK"] = "1"
        self.env["FLOWY_TEST_PLAN_STATUS"] = "draft"
        result = self.flowy("resume", self.planning.name, "--orchestrator-agent=claude", "--agent=codex_1")
        self.assertEqual(result.returncode, 0, result.stderr)
        launches = self.launches()
        self.assertEqual([event["provider"] for event in launches], ["claude"])
        self.assertEqual((launches[0]["flowy_agent"], launches[0]["orchestrator_agent"]), ("codex_1", "claude"))
