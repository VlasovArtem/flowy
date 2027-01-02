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

from tests.helpers import BIN, copy_tree, ROOT, write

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
            if "codex" in flowy_agents.ROLE_PROVIDERS.get(role, ()):
                self.assertEqual(settings["provider"], "codex", role)
                self.assertTrue(settings["model"], role)
            else:
                self.assertEqual(settings, roles[role], role)
        self.assertEqual(out["implementer"]["model"], flowy_agents.role_model_default("implementer", "codex"))

    def test_override_model_precedence(self):
        roles = base_roles()
        self.assertIn("code_reviewer", roles)
        roles["implementer"]["models"] = {"codex": "gpt-custom", "claude": "claude-sonnet-5-5"}
        out, _ = flowy_agents.override_roles(roles, "codex", None, ACCOUNTS)
        self.assertEqual(out["implementer"]["model"], "gpt-custom")
        self.assertEqual(out["code_reviewer"]["model"], flowy_agents.role_model_default("reviewer", "codex"))

    def test_override_no_model_raises(self):
        roles = base_roles()
        saved = flowy_agents.PROVIDER_ROLE_DEFAULTS["codex"].pop("implementer")
        self.addCleanup(flowy_agents.PROVIDER_ROLE_DEFAULTS["codex"].__setitem__, "implementer", saved)
        with self.assertRaises(ValueError) as cm:
            flowy_agents.override_roles(roles, "codex", None, ACCOUNTS)
        self.assertEqual(str(cm.exception), "agents.implementer: no model for provider codex")

    def test_orchestrator_role_uses_orchestrator_agent(self):
        roles = base_roles()
        roles["planner"] = {"provider": "claude", "model": "claude-opus-5-5"}
        roles["orchestrator"] = {"provider": "claude", "model": "claude-sonnet-5-5"}
        out, _ = flowy_agents.override_roles(roles, "codex", "claude", ACCOUNTS)
        self.assertEqual(out["planner"]["provider"], "claude")
        self.assertEqual(out["planner"]["model"], "claude-opus-5-5")
        self.assertEqual(out["orchestrator"]["provider"], "codex")
        self.assertEqual(out["orchestrator"]["model"], flowy_agents.role_model_default("orchestrator", "codex"))

    def test_orchestrator_agent_alone_only_touches_orchestrator(self):
        roles = base_roles()
        out, _ = flowy_agents.override_roles(copy.deepcopy(roles), None, "codex", ACCOUNTS)
        touched = {"planner", "orchestrator", "runner"}
        self.assertEqual({k: v for k, v in out.items() if k not in touched},
                         {k: v for k, v in roles.items() if k not in touched})

    def test_none_roles_stay_none(self):
        roles = base_roles()
        roles["second_reviewer"] = {"provider": "none", "model": ""}
        out, kept = flowy_agents.override_roles(roles, "codex", None, ACCOUNTS)
        self.assertEqual(out["second_reviewer"], {"provider": "none", "model": ""})
        self.assertNotIn("second_reviewer", [r for r, _ in kept])

    def test_effort_dropped_on_override(self):
        roles = base_roles()
        self.assertIn("code_reviewer", roles)
        roles["implementer"]["effort"] = "high"
        roles["code_reviewer"]["effort"] = "high"
        roles["code_reviewer"]["models"] = {"codex": "gpt-x"}
        self.assertEqual(list(flowy_agents.role_issues(roles)), [])
        out, _ = flowy_agents.override_roles(roles, "codex", None, ACCOUNTS)
        self.assertNotIn("effort", out["implementer"])
        self.assertNotIn("effort", out["code_reviewer"])
        self.assertEqual(out["code_reviewer"]["model"], "gpt-x")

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
        self.assertNotIn(("judge", "jev"), kept)
        self.assertEqual(out["judge"]["provider"], "codex")
        self.assertEqual(out["judge"]["model"], flowy_agents.role_model_default("judge", "codex"))
        # claude judge is overridden once ROLE_PROVIDERS permits codex for it
        out, _ = flowy_agents.override_roles(base_roles(), "codex", None, ACCOUNTS)
        self.assertEqual(out["judge"]["provider"], "codex")
        self.assertEqual(out["spec_lint"]["provider"], "codex")

    def test_second_reviewer_uses_codex_default(self):
        roles = base_roles()
        out, kept = flowy_agents.override_roles(roles, "codex", None, ACCOUNTS)
        self.assertEqual(out["second_reviewer"]["provider"], "codex")
        self.assertEqual(out["second_reviewer"]["model"], "gpt-6.2-sol")
        self.assertNotIn("second_reviewer", [r for r, _ in kept])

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

    def test_judge_and_spec_lint_providers_accepted_natively(self):
        for role in ("judge", "spec_lint"):
            roles = base_roles()
            roles[role] = {"provider": "codex", "model": "gpt-6-luna"}
            self.assertEqual(list(flowy_agents.role_issues(roles)), [], role)
            roles[role] = {"provider": "claude", "model": "m", "models": {"codex": "x"}}
            self.assertEqual(list(flowy_agents.role_issues(roles)), [], role)

    def test_setup_apply_role_update_accepted_natively(self):
        setup = load_setup()
        for role in ("judge", "spec_lint"):
            roles = base_roles()
            setup.apply_role_update(roles, flowy_agents.default_roles(), role, "codex")
            self.assertEqual(roles[role]["provider"], "codex", role)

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


def role(model, provider="claude"):
    return {"provider": provider, "model": model}


OPUS, SONNET, HAIKU = "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"


class RoleLayerTest(unittest.TestCase):
    def models(self, roles, *names):
        return tuple(roles.get(name, {}).get("model") for name in names)

    def test_default_roles(self):
        names = ("planner", "orchestrator")
        claude = flowy_agents.default_roles(primary_provider="claude", enabled_providers=["claude"])
        self.assertEqual(self.models(claude, *names), (OPUS, SONNET))
        self.assertNotIn("runner", claude)
        codex = flowy_agents.default_roles(primary_provider="codex", enabled_providers=["codex"])
        self.assertEqual(self.models(codex, *names), ("gpt-6.2-astra", "gpt-6-luna"))
        self.assertNotIn("runner", codex)
        agy = flowy_agents.default_roles(primary_provider="agy", enabled_providers=["agy"])
        self.assertEqual(self.models(agy, *names), ("gemini-4-neon-xhigh", "gemini-4-hydrogen-medium"))
        self.assertNotIn("runner", agy)
        reviewers = ("plan_reviewer", "code_reviewer", "verifier")
        for roles, model in ((claude, SONNET), (codex, "gpt-6.2-sol"), (agy, "gemini-4-hydrogen-medium")):
            self.assertEqual(self.models(roles, *reviewers), (model,) * 3)
            self.assertNotIn("reviewer", roles)
        bad = copy.deepcopy(claude)
        bad["code_reviewer"]["provider"] = "nope"
        bad_ref = copy.deepcopy(claude)
        bad_ref["reviewer"] = {"provider": "nope", "model": "m"}
        issues = list(flowy_agents.role_issues(bad))
        self.assertTrue(any("code_reviewer" in str(i) for i in issues), issues)
        self.assertTrue(any("agents.code_reviewer.provider" in str(i) for i in issues), issues)
        self.assertTrue(any("agents.reviewer.provider" in str(i) for i in flowy_agents.role_issues(bad_ref)))

    def test_reviewer_layers(self):
        def r(model):
            return {"provider": "claude", "model": model}
        cases = [
            ("only reviewer", {"reviewer": r("R")}, {}, ("R", "R", "R")),
            ("reviewer and verifier", {"reviewer": r("R"), "verifier": r("V")}, {}, ("R", "V", "R")),
            ("only code_reviewer", {"code_reviewer": r("C")}, {}, ("C", "C", "C")),
            ("workspace reviewer wins", {"reviewer": r("R")}, {"code_reviewer": r("G"), "verifier": r("GV")},
             ("R", "R", "R")),
            ("workspace code_reviewer", {"code_reviewer": r("C")}, {"verifier": r("GV")}, ("C", "GV", "C")),
        ]
        for name, ws, gl, expected in cases:
            for where in ("workspace", "global"):
                with self.subTest(name, where=where):
                    layer = dict(ws, reviewer_heavy=r("H"))
                    before = copy.deepcopy(layer)
                    if where == "workspace":
                        merged = flowy_agents.effective_roles(layer, gl)
                    elif gl:
                        continue
                    else:
                        merged = flowy_agents.effective_roles({}, layer)
                    self.assertEqual(self.models(merged, "code_reviewer", "verifier", "reviewer"), expected)
                    self.assertEqual(merged["reviewer_heavy"]["model"], "H")
                    self.assertEqual(layer, before)
                    self.assertNotIn("plan_reviewer", merged)

    def test_plan_approver_role(self):
        self.assertEqual(flowy_agents.effective_roles({}, {})["plan_approver"], role(OPUS))
        self.assertEqual(flowy_agents.effective_roles({}, {"plan_approver": role(HAIKU)})["plan_approver"], role(HAIKU))
        merged = flowy_agents.effective_roles({"plan_approver": role(SONNET)}, {"plan_approver": role(HAIKU)})
        self.assertEqual(merged["plan_approver"], role(SONNET))
        issues = list(flowy_agents.role_issues({"plan_approver": role("gpt-6.2-sol", "codex")}))
        self.assertTrue(any("agents.plan_approver.provider" in str(i) for i in issues), issues)
        codex = flowy_agents.default_roles(primary_provider="codex", enabled_providers=["codex"])
        self.assertEqual(codex.get("plan_approver"), role(OPUS))
        out, kept = flowy_agents.override_roles(copy.deepcopy(codex), "codex", None, ACCOUNTS)
        self.assertEqual(out["plan_approver"]["provider"], "claude")
        self.assertIn("plan_approver", [k[0] for k in kept])

    def test_leader_advisor_kept_on_claude(self):
        codex = flowy_agents.default_roles(primary_provider="codex", enabled_providers=["codex"])
        codex.update({"leader": role(SONNET), "advisor": role(OPUS)})
        out, kept = flowy_agents.override_roles(copy.deepcopy(codex), "codex", None, ACCOUNTS)
        names = [k[0] for k in kept]
        for r in ("leader", "advisor"):
            self.assertIn(r, names)
            self.assertEqual(out[r]["provider"], "claude")

    def test_leader_and_advisor_roles(self):
        merged = flowy_agents.effective_roles({}, {})
        self.assertEqual((merged.get("leader"), merged.get("advisor")), (role(SONNET), role(OPUS)))
        self.assertEqual(flowy_agents.effective_roles({}, {"leader": role(HAIKU)}).get("leader"), role(HAIKU))
        merged = flowy_agents.effective_roles({"leader": role(OPUS)}, {"leader": role(HAIKU)})
        self.assertEqual(merged.get("leader"), role(OPUS))
        old = flowy_agents.effective_roles({}, {"planner": role("P")})
        self.assertEqual((old.get("leader"), old.get("advisor")), (role(SONNET), role(OPUS)))
        self.assertEqual(old["planner"], role("P"))
        self.assertEqual(old["plan_approver"], role(OPUS))
        issues = list(flowy_agents.role_issues({"leader": role("gpt-6.2-sol", "codex")}))
        self.assertTrue(any("agents.leader.provider" in str(i) for i in issues), issues)

    def test_leader_role_helper(self):
        self.assertEqual(flowy_agents.leader_role({}, {}), role(SONNET))
        self.assertEqual(flowy_agents.leader_role({}, {"leader": role(HAIKU)}), role(HAIKU))
        self.assertEqual(flowy_agents.leader_role({"leader": role(OPUS)}, {"leader": role(HAIKU)}), role(OPUS))
        self.assertEqual(flowy_agents.leader_role({}, {}, model="claude-opus-5-5"), role(OPUS))
        self.assertEqual(flowy_agents.leader_role({"leader": role(HAIKU)}, None, model=OPUS), role(OPUS))

    def test_legacy_and_new_layers(self):
        cases = [
            ("legacy", {"orchestrator": role("X"), "runner": role("Y")}, ("X", "Y", "Y")),
            ("new", {"planner": role("P"), "orchestrator": role("O")}, ("P", "O", "O")),
            ("new runner", {"planner": role("P"), "runner": role("R")}, ("P", "R", "R")),
            ("new both", {"planner": role("P"), "orchestrator": role("O"), "runner": role("R")}, ("P", "O", "O")),
            ("only runner", {"runner": role("R")}, (None, "R", "R")),
        ]
        for name, layer, expected in cases:
            for where in ("workspace", "global"):
                with self.subTest(name, where=where):
                    before = copy.deepcopy(layer)
                    merged = flowy_agents.effective_roles(layer, {}) if where == "workspace" \
                        else flowy_agents.effective_roles({}, layer)
                    self.assertEqual(self.models(merged, "planner", "orchestrator", "runner"), expected)
                    self.assertEqual(layer, before)
        legacy = {"orchestrator": role(OPUS), "runner": role(SONNET)}
        before = copy.deepcopy(legacy)
        merged = flowy_agents.effective_roles({}, legacy, allowed_providers=["codex"])
        self.assertEqual(legacy, before)
        self.assertEqual(self.models(merged, "planner", "orchestrator", "runner"),
                         ("gpt-6.2-astra", "gpt-6-luna", "gpt-6-luna"))
        no_models = {"orchestrator": role(OPUS)}
        merged = flowy_agents.effective_roles({}, no_models, allowed_providers=["codex"])
        self.assertEqual(merged["planner"], {"provider": "codex", "model": "gpt-6.2-astra"})

    def test_legacy_without_runner(self):
        ws = {"orchestrator": role("X"), "coordinator": role("C")}
        merged = flowy_agents.effective_roles(ws, {})
        self.assertEqual(self.models(merged, "planner", "orchestrator", "runner"), ("X", "C", "C"))
        merged = flowy_agents.effective_roles(ws, {"runner": role("G")})
        self.assertEqual(self.models(merged, "planner", "orchestrator", "runner"), ("X", "G", "G"))
        merged = flowy_agents.effective_roles(
            {"orchestrator": role("Xw")}, {"orchestrator": role("Xg"), "runner": role("Yg"), "coordinator": role("C")})
        self.assertEqual(self.models(merged, "planner", "orchestrator", "runner"), ("Xw", "Yg", "Yg"))
        merged = flowy_agents.effective_roles(
            {"orchestrator": role("Xw"), "runner": role("Yw")}, {"orchestrator": role("Xg"), "coordinator": role("C")})
        self.assertEqual(self.models(merged, "planner", "orchestrator", "runner"), ("Xw", "Yw", "Yw"))
        merged = flowy_agents.effective_roles(
            {"orchestrator": role("Xw")}, {"orchestrator": role("Xg"), "coordinator": role("C")})
        self.assertEqual(self.models(merged, "planner", "orchestrator", "runner"), ("Xw", "C", "C"))

    def test_choices_per_phase(self):
        flowy_models = flowy_agents.flowy_models
        cfg = {"agents": {"planner": role("P"), "orchestrator": role("O"), "coordinator": role("C")}}
        self.assertEqual(flowy_models.choices(cfg, "claude", "planning"), ("P",))
        self.assertEqual(flowy_models.choices(cfg, "claude", "execution"), ("O",))
        cfg = {"agents": {"orchestrator": role("O"), "coordinator": role("C")}}
        self.assertEqual(flowy_models.choices(cfg, "claude", "planning"), (None,))
        self.assertEqual(flowy_models.choices(cfg, "codex", "planning"), flowy_models.DEFAULTS["codex"]["planning"])
        self.assertEqual(flowy_models.choices(cfg, "claude", "execution"), ("O",))
        cfg = {"agents": {"planner": role("P"), "coordinator": role("C")}}
        self.assertEqual(flowy_models.choices(cfg, "claude", "execution"), ("C",))
        cfg = {"agents": {"planner": role("P"), "orchestrator": role("O", "codex"), "coordinator": role("C")}}
        self.assertEqual(flowy_models.choices(cfg, "claude", "execution"), ("C",))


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
        copy_tree(BIN, self.fh / "bin")
        copy_tree(ROOT / "adapters", self.fh / "adapters")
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
            "  planner:",
            "    provider: claude",
            "    model: claude-opus-5-5",
            "    models:",
            "      codex: gpt-planner-codex",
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
        self.assertIn("exec codex -s danger-full-access -a never", r.stdout)
        self.assertNotIn("--approve-for-me", r.stdout)
        self.assertIn("gpt-custom-codex", r.stdout)
        self.assertNotIn("claude-sonnet-5-5", r.stdout)

    def test_spawn_dry_run_without_env_unchanged(self):
        r = self.spawn()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("exec claude", r.stdout)  # adapters/agents/claude output
        self.assertIn("claude-sonnet-5-5", r.stdout)
        self.assertNotIn("FLOWY_AGENT=", r.stdout)

    def test_planner_env_wins_over_old_name(self):
        cases = (
            ("both names", {"FLOWY_PLANNER_AGENT": "claude", "FLOWY_ORCHESTRATOR_AGENT": "codex"}, "claude"),
            ("only new", {"FLOWY_PLANNER_AGENT": "codex"}, "codex"),
            ("only old", {"FLOWY_ORCHESTRATOR_AGENT": "codex"}, "codex"),
            ("neither", {}, "claude"),
        )
        for name, extra, provider in cases:
            with self.subTest(name):
                r = self.ws("agents.planner.provider", extra=extra)
                self.assertEqual((r.returncode, r.stdout.strip()), (0, provider), r.stderr)
        r = self.ws("agents.planner.model", extra={"FLOWY_PLANNER_AGENT": "codex"})
        self.assertEqual(r.stdout.strip(), "gpt-planner-codex")
        # the planning selector never touches the other roles
        r = self.ws("agents.implementer.provider", extra={"FLOWY_PLANNER_AGENT": "codex"})
        self.assertEqual(r.stdout.strip(), "claude")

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

    def family(self, roles_yaml, key, env=None, accounts=("claude", "codex")):
        """Run cmd_workspace_role --claude-family in process, isolated from this machine's config."""
        import argparse, contextlib, io
        from unittest import mock
        mod = load_setup()
        tmp = self.base / "unit"
        tmp.mkdir(exist_ok=True)
        home = tmp / "home"
        home.mkdir(exist_ok=True)
        lines = ["repo: /tmp/none", "agent_accounts:"] + [f"  {a}: [default]" for a in accounts]
        path = tmp / "flowy.yaml"
        path.write_text("\n".join(lines) + "\n" + roles_yaml)
        clean = {k: v for k, v in os.environ.items()
                 if k not in ("XDG_CONFIG_HOME", "FLOWY_AGENT", "FLOWY_PLANNER_AGENT", "FLOWY_ORCHESTRATOR_AGENT")}
        clean.update(env or {})
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(mod, "HOME", home), mock.patch.dict(os.environ, clean, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = mod.cmd_workspace_role(argparse.Namespace(path=str(path), key=f"agents.{key}", claude_family=True))
        return code, out.getvalue().strip(), err.getvalue()

    def test_agent_model_prints_family(self):
        r = self.ws("agent_model.implementer")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "sonnet"), r.stderr)
        r = self.ws("agent_model.planner")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "opus"), r.stderr)

    def test_agent_model_non_claude_role(self):
        roles = (
            "agents:\n"
            "  verifier:\n    provider: codex\n    model: gpt-x\n    models:\n      claude: claude-haiku-5-5\n"
            "  fixer:\n    provider: codex\n    model: gpt-x\n"
            "  second_reviewer:\n    provider: none\n")
        self.assertEqual(self.family(roles, "verifier")[:2], (0, "haiku"))
        self.assertEqual(self.family(roles, "fixer")[:2], (0, ""))
        self.assertEqual(self.family(roles, "second_reviewer")[:2], (0, ""))

    def test_agent_model_prints_nothing(self):
        roles = "agents:\n  fixer:\n    provider: claude\n    model: custom-model\n"
        self.assertEqual(self.family(roles, "escalation")[:2], (0, ""))
        self.assertEqual(self.family(roles, "nosuch")[:2], (0, ""))
        code, out, err = self.family(roles, "fixer")
        self.assertEqual((code, out), (0, ""))
        self.assertIn("custom-model", err)
        mod_roles = "agents: [broken\n"
        code, out, _ = self.family(mod_roles, "fixer")
        self.assertEqual((code, out), (2, ""))

    def test_agent_model_invalid_config_exits_2(self):
        bad = [
            "agents:\n  fixer:\n    provider: claude\n    model: null\n",
            "agents:\n  fixer:\n    provider: codex\n    models: null\n",
            "agents:\n  fixer:\n    provider: codex\n    models: [a]\n",
            "agents:\n  fixer:\n    provider: claude\n    model: 5\n",
            "agents:\n  fixer:\n    provider: claude\n    model: --opus\n",
            "agents:\n  fixer: sonnet\n",
            "agents: [fixer]\n",
        ]
        for roles in bad:
            with self.subTest(roles=roles):
                code, out, err = self.family(roles, "fixer")
                self.assertEqual((code, out), (2, ""))
                self.assertNotIn("Traceback", err)

    def test_agent_model_resolves_like_ws_agents(self):
        roles = "agents:\n  reviewer:\n    provider: claude\n    model: claude-opus-5-5\n"
        self.assertEqual(self.family(roles, "code_reviewer")[:2], (0, "opus"))
        roles = "agents:\n  implementer:\n    provider: claude\n    model: claude-sonnet-5-5\n"
        self.assertEqual(self.family(roles, "implementer")[:2], (0, "sonnet"))
        self.assertEqual(self.family(roles, "implementer", env={"FLOWY_AGENT": "codex"})[:2], (0, ""))


if __name__ == "__main__":
    unittest.main()
