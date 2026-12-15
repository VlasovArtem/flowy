"""FLOWY_AGENT / FLOWY_ORCHESTRATOR_AGENT role override (flowy_agents.override_roles) and its callers."""
import copy
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.helpers import BIN, ROOT, write

sys.path.insert(0, str(BIN))
import flowy_agents  # noqa: E402

HAS_YQ = shutil.which("yq") is not None
ACCOUNTS = {"claude": ["default"], "codex": ["default"], "agy": ["default"]}


def base_roles():
    roles = flowy_agents.default_roles(primary_provider="claude", enabled_providers=["claude"])
    roles["judge"] = {"provider": "claude", "model": "claude-haiku-5-5", "yes": 0.7, "no": 0.3}
    return roles


def load_setup():
    import importlib.machinery, importlib.util
    loader = importlib.machinery.SourceFileLoader("flowy_setup_under_test", str(BIN / "flowy-setup.py"))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class OverrideRolesTest(unittest.TestCase):
    def test_override_every_permitting_role(self):
        roles = base_roles()
        roles["docs_writer"] = {"provider": "claude", "model": "m"}
        out, kept = flowy_agents.override_roles(copy.deepcopy(roles), "codex", None, ACCOUNTS)
        self.assertEqual(out["docs_writer"], roles["docs_writer"])
        self.assertIn(("docs_writer", "claude"), kept)
        for role, settings in out.items():
            if role == "second_reviewer":
                continue  # codex has no second_reviewer model: unchanged (see test_second_reviewer_without_model_kept)
            if "codex" in flowy_agents.ROLE_PROVIDERS.get(role, ()):
                self.assertEqual(settings["provider"], "codex", role)
                self.assertTrue(settings["model"], role)
            else:
                self.assertEqual(settings, roles[role], role)
        self.assertEqual(out["implementer"]["model"], flowy_agents.role_model_default("implementer", "codex"))

    def test_override_model_precedence(self):
        roles = base_roles()
        roles["implementer"]["models"] = {"codex": "gpt-custom", "claude": "claude-sonnet-5-5"}
        out, _ = flowy_agents.override_roles(roles, "codex", None, ACCOUNTS)
        self.assertEqual(out["implementer"]["model"], "gpt-custom")
        self.assertEqual(out["reviewer"]["model"], flowy_agents.role_model_default("reviewer", "codex"))

    def test_override_no_model_raises(self):
        roles = base_roles()
        saved = flowy_agents.PROVIDER_ROLE_DEFAULTS["codex"].pop("implementer")
        self.addCleanup(flowy_agents.PROVIDER_ROLE_DEFAULTS["codex"].__setitem__, "implementer", saved)
        with self.assertRaises(ValueError) as cm:
            flowy_agents.override_roles(roles, "codex", None, ACCOUNTS)
        self.assertEqual(str(cm.exception), "agents.implementer: no model for provider codex")

    def test_orchestrator_role_uses_orchestrator_agent(self):
        out, _ = flowy_agents.override_roles(base_roles(), "codex", "claude", ACCOUNTS)
        self.assertEqual(out["orchestrator"]["provider"], "claude")
        self.assertEqual(out["orchestrator"]["model"], "claude-opus-5-5")
        self.assertEqual(out["runner"]["provider"], "codex")

    def test_orchestrator_agent_alone_only_touches_orchestrator(self):
        roles = base_roles()
        out, _ = flowy_agents.override_roles(copy.deepcopy(roles), None, "codex", ACCOUNTS)
        self.assertEqual(out["orchestrator"]["provider"], "codex")
        self.assertEqual({k: v for k, v in out.items() if k != "orchestrator"},
                         {k: v for k, v in roles.items() if k != "orchestrator"})

    def test_none_roles_stay_none(self):
        roles = base_roles()
        roles["second_reviewer"] = {"provider": "none", "model": ""}
        out, kept = flowy_agents.override_roles(roles, "codex", None, ACCOUNTS)
        self.assertEqual(out["second_reviewer"], {"provider": "none", "model": ""})
        self.assertNotIn("second_reviewer", [r for r, _ in kept])

    def test_effort_dropped_on_override(self):
        roles = base_roles()
        roles["implementer"]["effort"] = "high"
        roles["reviewer"]["effort"] = "high"
        roles["reviewer"]["models"] = {"codex": "gpt-x"}
        self.assertEqual(list(flowy_agents.role_issues(roles)), [])
        out, _ = flowy_agents.override_roles(roles, "codex", None, ACCOUNTS)
        self.assertNotIn("effort", out["implementer"])
        self.assertNotIn("effort", out["reviewer"])
        self.assertEqual(out["reviewer"]["model"], "gpt-x")

    def test_no_env_no_change(self):
        roles = base_roles()
        out, kept = flowy_agents.override_roles(copy.deepcopy(roles), None, None, ACCOUNTS)
        self.assertEqual(out, roles)
        self.assertEqual(kept, [])
        out, kept = flowy_agents.override_roles(copy.deepcopy(roles), "", "", ACCOUNTS)
        self.assertEqual(out, roles)

    def test_unknown_selector_ignored(self):
        roles = base_roles()
        out, kept = flowy_agents.override_roles(copy.deepcopy(roles), "gemini", None, ACCOUNTS)
        self.assertEqual(out, roles)
        out, _ = flowy_agents.override_roles(copy.deepcopy(roles), "codex", None, {"claude": ["default"]})
        self.assertEqual(out, roles)

    def test_input_roles_not_mutated(self):
        roles = base_roles()
        snapshot = copy.deepcopy(roles)
        flowy_agents.override_roles(roles, "codex", None, ACCOUNTS)
        self.assertEqual(roles, snapshot)

    def test_kept_roles_reported(self):
        roles = base_roles()
        roles["judge"] = {"provider": "jev", "model": "jev-1.14.0"}
        out, kept = flowy_agents.override_roles(roles, "codex", None, ACCOUNTS)
        self.assertIn(("judge", "jev"), kept)
        self.assertEqual(out["judge"]["provider"], "jev")
        # claude judge is overridden once ROLE_PROVIDERS permits codex for it
        out, _ = flowy_agents.override_roles(base_roles(), "codex", None, ACCOUNTS)
        self.assertEqual(out["judge"]["provider"], "codex")
        self.assertEqual(out["spec_lint"]["provider"], "codex")

    def test_second_reviewer_without_model_kept(self):
        roles = base_roles()
        before = copy.deepcopy(roles["second_reviewer"])
        out, kept = flowy_agents.override_roles(roles, "codex", None, ACCOUNTS)
        self.assertEqual(out["second_reviewer"], before)
        self.assertIn(("second_reviewer", before["provider"]), kept)

    def test_second_reviewer_with_model_overridden(self):
        roles = base_roles()
        roles["second_reviewer"]["models"] = {"codex": "gpt-6.2-sol"}
        out, _ = flowy_agents.override_roles(roles, "codex", None, ACCOUNTS)
        self.assertEqual(out["second_reviewer"]["provider"], "codex")
        self.assertEqual(out["second_reviewer"]["model"], "gpt-6.2-sol")

    def test_openai_second_reviewer_overridden(self):
        roles = base_roles()
        roles["second_reviewer"] = {"provider": "openai", "model": "gpt-5.5", "models": {"agy": "agy-m"}}
        out, kept = flowy_agents.override_roles(roles, "agy", None, ACCOUNTS)
        self.assertEqual(out["second_reviewer"]["provider"], "agy")
        self.assertEqual(out["second_reviewer"]["model"], "agy-m")
        self.assertNotIn("second_reviewer", [r for r, _ in kept])

    def test_same_provider_applies_models_map(self):
        roles = base_roles()
        roles["implementer"] = {"provider": "codex", "model": "gpt-6-luna", "models": {"codex": "gpt-6.2-sol"}}
        out, _ = flowy_agents.override_roles(roles, "codex", None, ACCOUNTS)
        self.assertEqual(out["implementer"]["provider"], "codex")
        self.assertEqual(out["implementer"]["model"], "gpt-6.2-sol")

    def test_malformed_provider_does_not_raise(self):
        roles = base_roles()
        roles["reviewer"] = {"provider": ["claude"], "model": "m"}
        out, kept = flowy_agents.override_roles(roles, "codex", None, ACCOUNTS)
        self.assertEqual(out["reviewer"], roles["reviewer"])
        self.assertEqual(out["implementer"]["provider"], "codex")

    def test_override_only_providers_rejected_without_override(self):
        for role in ("judge", "spec_lint"):
            roles = base_roles()
            roles[role] = {"provider": "codex", "model": "gpt-6-luna"}
            issues = list(flowy_agents.role_issues(roles))
            self.assertIn(f"agents.{role}.provider", [path for path, _ in issues], role)
            roles[role] = {"provider": "claude", "model": "m", "models": {"codex": "x"}}
            issues = list(flowy_agents.role_issues(roles))
            self.assertIn(f"agents.{role}.models.codex", [path for path, _ in issues], role)

    def test_setup_apply_role_update_rejects_override_only(self):
        setup = load_setup()
        for role in ("judge", "spec_lint"):
            roles = base_roles()
            with self.assertRaises(ValueError):
                setup.apply_role_update(roles, flowy_agents.default_roles(), role, "codex")

    def test_provider_of(self):
        self.assertEqual(flowy_agents.provider_of("codex", ACCOUNTS), "codex")
        self.assertEqual(flowy_agents.provider_of("codex_1", ACCOUNTS), "codex")
        self.assertIsNone(flowy_agents.provider_of("gemini", ACCOUNTS))
        self.assertIsNone(flowy_agents.provider_of("codex", {"claude": ["default"]}))
        self.assertIsNone(flowy_agents.provider_of("", ACCOUNTS))
        self.assertIsNone(flowy_agents.provider_of(None, ACCOUNTS))

    def test_resolve_key(self):
        roles = {"implementer": {"provider": "codex", "model": "m"}}
        self.assertEqual(flowy_agents.resolve_key(roles, "agents.implementer.model"), "m")
        self.assertEqual(flowy_agents.resolve_key(roles, "agents.implementer"), roles["implementer"])
        self.assertIsNone(flowy_agents.resolve_key(roles, "agents.reviewer.model"))
        self.assertIsNone(flowy_agents.resolve_key(roles, "implementer.model"))
        self.assertIsNone(flowy_agents.resolve_key(roles, "agents"))


class EffectiveRolesIgnoreEnvTest(unittest.TestCase):
    def test_doctor_ignores_env(self):
        ws = {"implementer": {"provider": "claude", "model": "claude-sonnet-5-5"}}
        before = flowy_agents.effective_roles(ws, {})
        old = {k: os.environ.get(k) for k in ("FLOWY_AGENT", "FLOWY_ORCHESTRATOR_AGENT")}
        os.environ["FLOWY_AGENT"] = "codex"
        os.environ["FLOWY_ORCHESTRATOR_AGENT"] = "codex"
        self.addCleanup(lambda: [os.environ.pop(k, None) if v is None else os.environ.__setitem__(k, v)
                                 for k, v in old.items()])
        self.assertEqual(flowy_agents.effective_roles(ws, {}), before)
        self.assertEqual(flowy_agents.resolve_role_key(ws, {}, "agents.implementer.provider"), "claude")


@unittest.skipUnless(HAS_YQ, "yq is required")
class OverrideCliTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = pathlib.Path(self._tmp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.stubs = self.base / "stubs"
        self.stubs.mkdir()
        for tool in ("yq", "python3", "git"):
            found = shutil.which(tool)
            (self.stubs / tool).symlink_to(found)
        self.fh = self.base / "flowy"
        shutil.copytree(BIN, self.fh / "bin")
        shutil.copytree(ROOT / "adapters", self.fh / "adapters")
        shutil.copy2(ROOT / "pricing.json", self.fh / "pricing.json")
        self.repo = self.base / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        write(self.fh / "workspaces" / "ws", "flowy.yaml", "\n".join([
            f"repo: {self.repo}",
            "agent_accounts:",
            "  claude: [default]",
            "  codex: [default]",
            "agents:",
            "  implementer:",
            "    provider: claude",
            "    model: claude-sonnet-5-5",
            "    effort: high",
            "    models:",
            "      codex: gpt-custom-codex",
            "",
        ]))
        self.task = self.fh / "workspaces" / "ws" / "features" / "feat" / "tasks" / "1"
        self.task.mkdir(parents=True)
        self.brief = write(self.task, "brief.md", "Do the task.\n")

    def env(self, extra=None):
        env = {"PATH": f"{self.stubs}:/usr/bin:/bin", "HOME": str(self.home),
               "FLOWY_RUNTIME": "harness", "FLOWY_WS": "ws", "FLOWY_TASK_DIR": str(self.task)}
        env.update(extra or {})
        return env

    def spawn(self, extra=None):
        return subprocess.run(
            [str(self.fh / "bin" / "flowy-spawn"), "--dry-run", "--name", "feat#1", "--step", "impl",
             "--role", "implementer", "--brief", str(self.brief)],
            cwd=self.repo, env=self.env(extra), capture_output=True, text=True, timeout=60)

    def ws(self, *args, extra=None):
        return subprocess.run([str(self.fh / "bin" / "flowy"), "ws", *args], cwd=self.repo,
                              env=self.env(extra), capture_output=True, text=True, timeout=60)

    def test_spawn_dry_run_uses_override_adapter(self):
        r = self.spawn({"FLOWY_AGENT": "codex"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("exec codex", r.stdout)  # adapters/agents/codex output
        self.assertIn("gpt-custom-codex", r.stdout)
        self.assertNotIn("claude-sonnet-5-5", r.stdout)

    def test_spawn_dry_run_without_env_unchanged(self):
        r = self.spawn()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("exec claude", r.stdout)  # adapters/agents/claude output
        self.assertIn("claude-sonnet-5-5", r.stdout)
        self.assertNotIn("FLOWY_AGENT=", r.stdout)

    def test_ws_role_and_effective_agents_apply_override(self):
        r = self.ws("agents.implementer.provider", extra={"FLOWY_AGENT": "codex"})
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "codex"), r.stderr)
        r = self.ws("effective_agents", extra={"FLOWY_AGENT": "codex"})
        self.assertEqual(json.loads(r.stdout)["implementer"]["model"], "gpt-custom-codex")
        r = self.ws("agents.implementer.provider")
        self.assertEqual(r.stdout.strip(), "claude")

    def test_spawn_launch_exports_agent_env(self):
        r = self.spawn({"FLOWY_AGENT": "codex", "FLOWY_ORCHESTRATOR_AGENT": "claude"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("export FLOWY_AGENT=codex", r.stdout)
        self.assertIn("FLOWY_ORCHESTRATOR_AGENT=claude", r.stdout)

    def test_override_no_model_exits_2(self):
        # Make the copied tables lack a codex implementer default: the role has no model for codex.
        wf = self.fh / "workspaces" / "ws" / "flowy.yaml"
        wf.write_text(wf.read_text().replace("    models:\n      codex: gpt-custom-codex\n", ""))
        mod = self.fh / "bin" / "flowy_agents.py"
        mod.write_text(mod.read_text() + '\nPROVIDER_ROLE_DEFAULTS["codex"].pop("implementer", None)\n')
        r = self.spawn({"FLOWY_AGENT": "codex"})
        self.assertEqual(r.returncode, 2, r.stdout)
        self.assertIn("agents.implementer: no model for provider codex", r.stderr)


if __name__ == "__main__":
    unittest.main()
