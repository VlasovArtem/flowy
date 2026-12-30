import contextlib
import io
import json
import os
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from tests import test_flowy_setup
from tests.helpers import BIN

if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))
import flowy_agents  # noqa: E402
import flowy_picker  # noqa: E402


class FlowyGlobalAgentsTest(unittest.TestCase):
    def test_judge_and_spec_lint_accept_codex_and_agy_natively(self):
        for role in ("judge", "spec_lint"):
            self.assertIn("codex", flowy_agents.native_providers(role))
            self.assertIn("agy", flowy_agents.native_providers(role))
        roles = {"judge": {"provider": "codex", "model": "m"}, "spec_lint": {"provider": "agy", "model": "m"}}
        self.assertEqual(list(flowy_agents.role_issues(roles)), [])

    def test_save_load_and_workspace_override_precedence(self):
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            with patch.dict(os.environ, {"XDG_CONFIG_HOME": directory}, clear=False):
                path = flowy_agents.agents_path(home)
                global_roles = {
                    "planner": {"provider": "claude", "model": "opus"},
                    "second_reviewer": {"provider": "codex", "model": "gpt-6.2-sol", "effort": "high"},
                }
                flowy_agents.save_agents(path, global_roles)
                loaded = flowy_agents.load_agents(path)
                self.assertEqual(loaded, global_roles)

                ws_roles = {
                    "planner": {"provider": "claude", "model": "sonnet"},
                }
                eff = flowy_agents.effective_roles(ws_roles, loaded)
                self.assertEqual(eff["planner"]["model"], "sonnet")
                self.assertEqual(eff["second_reviewer"]["model"], "gpt-6.2-sol")
                self.assertEqual(
                    flowy_agents.resolve_role_key(ws_roles, loaded, "agents.planner.model"),
                    "sonnet",
                )
                self.assertEqual(
                    flowy_agents.resolve_role_key(ws_roles, loaded, "agents.second_reviewer.provider"),
                    "codex",
                )
                self.assertEqual(
                    flowy_agents.resolve_role_key(ws_roles, loaded, "agents.second_reviewer.effort"),
                    "high",
                )

    def test_cmd_init_saves_global_roles_and_only_links_selected_providers(self):
        setup = test_flowy_setup.FlowySetupTest()._load()
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            settings = home / ".claude" / "settings.json"
            workspaces = home / "workspaces"
            workspaces.mkdir()
            args = types.SimpleNamespace(
                yes=True,
                zsh_completion=False,
                claude_account=["default"],
                codex_account=["default"],
                agy_account=None,
                agent_role=["orchestrator:claude:opus", "second_reviewer:codex:gpt-6.2-sol"],
                skills_for=["claude"],
            )
            with (
                patch.dict(os.environ, {"XDG_CONFIG_HOME": directory, "ZDOTDIR": directory}, clear=True),
                patch.object(setup, "HOME", home),
                patch.object(setup, "SETTINGS", settings),
                patch.object(setup, "WSROOT", workspaces),
                patch.object(setup.flowy_accounts, "probe", return_value="signed in"),
                contextlib.redirect_stdout(io.StringIO()) as out,
            ):
                self.assertEqual(setup.cmd_init(args), 0)
                self.assertIn("overwritten by workspace configuration", out.getvalue())

                saved_agents = flowy_agents.load_agents(flowy_agents.agents_path(home))
                self.assertEqual(saved_agents["orchestrator"]["model"], "opus")
                self.assertEqual(saved_agents["second_reviewer"]["provider"], "codex")
                self.assertEqual(saved_agents["second_reviewer"]["model"], "gpt-6.2-sol")
                self.assertIn("planner", saved_agents)
                self.assertNotIn("runner", saved_agents)

                # A legacy agents.json is saved in the new layout with the models in use before the save
                agents_file = flowy_agents.agents_path(home)
                agents_file.write_text(json.dumps({
                    "orchestrator": {"provider": "claude", "model": "claude-opus-5-5"},
                    "runner": {"provider": "claude", "model": "claude-sonnet-5-5"},
                    "second_reviewer": {"provider": "codex", "model": "gpt-6.2-sol", "effort": "high"},
                    "judge": {"provider": "claude", "model": "claude-haiku-5-5", "yes": 0.7, "no": 0.3},
                }))
                args.agent_role = ["reviewer:claude:claude-opus-5-5"]
                self.assertEqual(setup.cmd_init(args), 0)
                saved_agents = json.loads(agents_file.read_text())
                self.assertEqual(saved_agents.get("planner", {}).get("model"), "claude-opus-5-5")
                self.assertEqual(saved_agents["orchestrator"]["model"], "claude-sonnet-5-5")
                self.assertNotIn("runner", saved_agents)
                self.assertNotIn("reviewer", saved_agents)
                self.assertEqual(saved_agents["code_reviewer"]["model"], "claude-opus-5-5")
                self.assertEqual(saved_agents["verifier"]["model"], "claude-opus-5-5")
                self.assertIn("plan_reviewer", saved_agents)
                self.assertEqual(saved_agents["judge"]["model"], "claude-haiku-5-5")

                # Skills linked ONLY for claude, NOT for codex or agy
                self.assertTrue((home / ".claude" / "skills" / "flowy-feature").is_symlink())
                self.assertFalse((home / ".agents" / "skills" / "flowy-feature").exists())
                self.assertFalse((home / ".gemini" / "antigravity-cli" / "skills" / "flowy-feature").exists())

                # New workspace inherits global agents.json as defaults
                ws_args = types.SimpleNamespace(
                    yes=True,
                    second_reviewer=None,
                    second_model=None,
                    implementer=None,
                    judge=None,
                    agent_role=None,
                )
                ws_roles = setup.workspace_roles(ws_args, {}, new=True)
                self.assertEqual(ws_roles["planner"]["model"], "claude-opus-5-5")
                self.assertEqual(ws_roles["orchestrator"]["model"], "claude-sonnet-5-5")
                self.assertEqual(ws_roles["second_reviewer"]["model"], "gpt-6.2-sol")
                self.assertNotIn("reviewer", ws_roles)
                self.assertEqual(ws_roles["code_reviewer"]["model"], "claude-opus-5-5")
                self.assertEqual(ws_roles["verifier"]["model"], "claude-opus-5-5")

    def test_saved_layers_keep_the_verifier_fallback(self):
        setup = test_flowy_setup.FlowySetupTest()._load()
        opus = {"provider": "claude", "model": "claude-opus-5-5"}
        sonnet = {"provider": "claude", "model": "claude-sonnet-5-5"}
        haiku = {"provider": "claude", "model": "claude-haiku-5-5"}
        layer = setup.normalized_layer({"code_reviewer": dict(opus)})
        self.assertEqual(layer.get("verifier", {}).get("model"), "claude-opus-5-5")
        self.assertNotIn("reviewer", layer)
        for name, global_file, expected in (
            ("global code_reviewer only", {"code_reviewer": sonnet}, "claude-opus-5-5"),
            ("global verifier", {"code_reviewer": sonnet, "verifier": haiku}, "claude-haiku-5-5"),
        ):
            with self.subTest(name), tempfile.TemporaryDirectory() as directory:
                home = Path(directory).resolve()
                args = types.SimpleNamespace(
                    yes=True, second_reviewer=None, second_model=None, implementer=None, judge=None,
                    agent_role=["judge:claude"],
                )
                with (
                    patch.dict(os.environ, {"XDG_CONFIG_HOME": directory}, clear=False),
                    patch.object(setup, "HOME", home),
                ):
                    flowy_agents.save_agents(flowy_agents.agents_path(home), global_file)
                    roles = setup.workspace_roles(args, {"code_reviewer": dict(opus)}, new=True)
                self.assertEqual(roles["code_reviewer"]["model"], "claude-opus-5-5")
                self.assertEqual(roles["verifier"]["model"], expected)
                self.assertNotIn("reviewer", roles)

    def test_workspace_edit_and_global_save_keep_verifier_implicit(self):
        setup = test_flowy_setup.FlowySetupTest()._load()
        sonnet = {"provider": "claude", "model": "claude-sonnet-5-5"}
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            workspaces = home / "workspaces"
            workspaces.mkdir()
            args = types.SimpleNamespace(
                yes=True, second_reviewer=None, second_model=None, implementer=None, judge=None,
                agent_role=["code_reviewer:claude:claude-opus-5-5"],
            )
            with (
                patch.dict(os.environ, {"XDG_CONFIG_HOME": directory, "ZDOTDIR": directory}, clear=True),
                patch.object(setup, "HOME", home),
                patch.object(setup, "SETTINGS", home / ".claude" / "settings.json"),
                patch.object(setup, "WSROOT", workspaces),
                patch.object(setup.flowy_accounts, "probe", return_value="signed in"),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                # Finding 1: the stale Sonnet verifier is not saved next to an Opus code_reviewer
                roles = setup.workspace_roles(args, {"code_reviewer": dict(sonnet)})
                self.assertEqual(roles["code_reviewer"]["model"], "claude-opus-5-5")
                self.assertEqual(roles["verifier"]["model"], "claude-opus-5-5")
                self.assertNotIn("reviewer", roles)
                # Finding 2: an unrelated global save does not add an explicit verifier
                agents_file = flowy_agents.agents_path(home)
                flowy_agents.save_agents(agents_file, {"code_reviewer": dict(sonnet)})
                init_args = types.SimpleNamespace(
                    yes=True, zsh_completion=False, claude_account=["default"], codex_account=None,
                    agy_account=None, agent_role=["judge:claude"], skills_for=["claude"],
                )
                self.assertEqual(setup.cmd_init(init_args), 0)
                self.assertNotIn("verifier", flowy_agents.load_agents(agents_file))

    def test_foreign_agent_link_and_replaced_entry_survive_init(self):
        setup = test_flowy_setup.FlowySetupTest()._load()
        engine_agents = setup.FL / "agents"
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            agents = home / ".claude" / "agents"
            agents.mkdir(parents=True)
            mine = home / "mine" / "code-reviewer.md"
            mine.parent.mkdir()
            mine.write_text("mine\n")
            (agents / "code-reviewer.md").symlink_to(mine)
            with patch.object(setup, "HOME", home), patch.object(setup, "WSROOT", home / "ws"):
                _, todo, clash = setup.skill_links_for_providers(["claude"], {"claude": ["default"]}, workspaces=[])
                self.assertIn(agents / "code-reviewer.md", clash)
                self.assertNotIn(agents / "code-reviewer.md", [t for _, t in todo])
                setup.apply_init_plan(accounts={"claude": ["default"]}, saved_accounts={"claude": ["default"]},
                                      skill_providers=["claude"], install_hooks=False)
            self.assertEqual((agents / "code-reviewer.md").resolve(), mine.resolve())
            # a relative link into the engine is still found, and a replaced entry is not deleted
            skills = setup.flowy_skills
            rel = agents / "reviewer.md"
            rel.symlink_to(os.path.relpath(engine_agents / "reviewer.md", agents))
            self.assertEqual(skills.dangling_agent_links(setup.FL, home, "default"), [rel])
            rel.unlink()
            rel.write_text("real\n")
            self.assertFalse(skills.remove_stale_link(setup.FL, rel))
            self.assertEqual(rel.read_text(), "real\n")
            self.assertEqual([p.name for p in agents.iterdir() if p.name.startswith(".")], [])

    def test_stale_agent_links_and_doctor(self):
        setup = test_flowy_setup.FlowySetupTest()._load()
        engine_agents = setup.FL / "agents"
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            workspaces = home / "workspaces"
            workspaces.mkdir()
            agents = home / ".claude" / "agents"
            agents.mkdir(parents=True)
            old = agents / "reviewer.md"
            old.symlink_to(engine_agents / "reviewer.md")
            gone = agents / "gone-agent.md"
            gone.symlink_to(engine_agents / "gone-agent.md")
            elsewhere = agents / "elsewhere.md"
            elsewhere.symlink_to(home / "nowhere" / "elsewhere.md")
            real = agents / "code-reviewer.md"
            real.write_text("my own reviewer\n")
            init_args = types.SimpleNamespace(
                yes=True, zsh_completion=False, claude_account=["default"], codex_account=None,
                agy_account=None, agent_role=["judge:claude"], skills_for=["claude"],
            )
            env = {"XDG_CONFIG_HOME": directory, "ZDOTDIR": directory, "NO_COLOR": "1"}
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(setup, "HOME", home),
                patch.object(setup, "SETTINGS", home / ".claude" / "settings.json"),
                patch.object(setup, "WSROOT", workspaces),
                patch.object(setup.flowy_accounts, "probe", return_value="signed in"),
                patch.object(setup.flowy_accounts, "scan", return_value={("claude", "default"): "signed in"}),
                patch.object(setup.flowy_picker, "run_with_spinner", side_effect=lambda _lbl, fn: fn()),
                contextlib.redirect_stdout(io.StringIO()) as out,
            ):
                self.assertEqual(setup.cmd_init(init_args), 0)
                self.assertFalse(old.is_symlink(), "dangling link into the engine's agents/ is removed")
                self.assertFalse(gone.is_symlink())
                self.assertIn("unlink", out.getvalue())
                self.assertTrue(elsewhere.is_symlink(), "a link that points elsewhere is untouched")
                self.assertEqual(real.read_text(), "my own reviewer\n")
                self.assertFalse(real.is_symlink())
                for name in ("plan-reviewer.md", "verifier.md"):
                    self.assertTrue((agents / name).is_symlink(), name)
                    self.assertEqual((agents / name).resolve(), (engine_agents / name).resolve())

                out.truncate(0)
                out.seek(0)
                with patch.object(setup, "cookbook_lines", return_value=[]):
                    setup.cmd_doctor(types.SimpleNamespace())
                lines = [x for x in out.getvalue().splitlines() if "agents linked" in x]
                self.assertEqual(len(lines), 1, out.getvalue())
                self.assertIn("code-reviewer.md", lines[0])
                self.assertNotIn("plan-reviewer.md", lines[0])
                self.assertNotIn("verifier.md", lines[0])

                # the real file goes: everything is linked, and a new dangling engine link is the only work left
                real.unlink()
                self.assertEqual(setup.cmd_init(init_args), 0)
                self.assertTrue((agents / "code-reviewer.md").is_symlink())
                late = agents / "late-agent.md"
                late.symlink_to(engine_agents / "late-agent.md")
                out.truncate(0)
                out.seek(0)
                self.assertEqual(setup.cmd_init(init_args), 0)
                self.assertFalse(late.is_symlink())
                self.assertNotIn("Nothing to do.", out.getvalue())
                self.assertTrue(elsewhere.is_symlink())

            # a Codex-only setup has no Claude agents check
            buf = io.StringIO()
            with (
                patch.dict(os.environ, env, clear=True),
                patch.object(setup, "HOME", home),
                patch.object(setup, "SETTINGS", home / ".claude" / "settings.json"),
                patch.object(setup, "WSROOT", workspaces),
                patch.object(setup.flowy_accounts, "load_accounts", return_value={"codex": ["default"]}),
                patch.object(setup.flowy_accounts, "scan", return_value={("codex", "default"): "signed in"}),
                patch.object(setup.flowy_picker, "run_with_spinner", side_effect=lambda _lbl, fn: fn()),
                patch.object(setup, "cookbook_lines", return_value=[]),
                contextlib.redirect_stdout(buf),
            ):
                setup.cmd_doctor(types.SimpleNamespace())
            self.assertNotIn("agents linked", buf.getvalue())
            self.assertIn("codex skills linked", buf.getvalue())


class FlowyInlinePickerAndWizardTest(unittest.TestCase):
    def test_autocomplete_filter_ranking(self):
        items = [
            ("gpt-6-luna", "Low-cost focused work"),
            ("gpt-6.2-astra", "Strongest planning"),
            ("gpt-6.2-sol", "Balanced implementation"),
        ]
        self.assertEqual([v for v, _ in flowy_picker.filter_options(items, "gpt-6.2")], ["gpt-6.2-astra", "gpt-6.2-sol"])
        self.assertEqual([v for v, _ in flowy_picker.filter_options(items, "luna")], ["gpt-6-luna"])
        self.assertEqual([v for v, _ in flowy_picker.filter_options(items, "planning")], ["gpt-6.2-astra"])

    def test_inline_autocomplete_tab_completion_and_cancel(self):
        items = [
            ("claude", "Claude Code"),
            ("codex", "Codex CLI"),
            ("agy", "Antigravity CLI"),
        ]
        # Type "ag", press Tab (completes to "agy"), press Enter
        events = [("char", "a"), ("char", "g"), ("tab", ""), ("enter", "")]
        with (
            patch.object(flowy_picker.sys, "stdin", types.SimpleNamespace(fileno=lambda: 0)),
            patch.object(flowy_picker.termios, "tcgetattr", return_value="orig"),
            patch.object(flowy_picker.termios, "tcsetattr") as restore,
            patch.object(flowy_picker.tty, "setcbreak"),
            patch.object(flowy_picker, "_read_raw_event", side_effect=events),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            chosen = flowy_picker.autocomplete("Provider", items, allow_custom=False)
            self.assertEqual(chosen, "agy")
            restore.assert_called_once_with(0, flowy_picker.termios.TCSANOW, "orig")

        # Esc cancels and returns None
        with (
            patch.object(flowy_picker.sys, "stdin", types.SimpleNamespace(fileno=lambda: 0)),
            patch.object(flowy_picker.termios, "tcgetattr", return_value="orig"),
            patch.object(flowy_picker.termios, "tcsetattr"),
            patch.object(flowy_picker.tty, "setcbreak"),
            patch.object(flowy_picker, "_read_raw_event", side_effect=[("esc", "")]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertIsNone(flowy_picker.autocomplete("Provider", items, allow_custom=False))

    def test_confirm_toggle_keyboard(self):
        # Default True, press right (becomes False), press Enter -> False
        with (
            patch.object(flowy_picker.sys, "stdin", types.SimpleNamespace(fileno=lambda: 0)),
            patch.object(flowy_picker.termios, "tcgetattr", return_value="orig"),
            patch.object(flowy_picker.termios, "tcsetattr"),
            patch.object(flowy_picker.tty, "setcbreak"),
            patch.object(flowy_picker, "_read_raw_event", side_effect=[("right", ""), ("enter", "")]),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            self.assertFalse(flowy_picker.confirm_toggle("Enable Codex?", default=True))

    def test_interactive_init_wizard_end_to_end(self):
        setup = test_flowy_setup.FlowySetupTest()._load()
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            settings = home / ".claude" / "settings.json"
            workspaces = home / "workspaces"
            workspaces.mkdir()

            statuses = {
                ("claude", "default"): "signed in",
                ("codex", "default"): "signed in",
                ("agy", "default"): "CLI not installed",
            }
            catalogs = {
                ("codex", "default"): {
                    "gpt-6.2-astra": "Strongest planning",
                    "gpt-6.2-sol": "Balanced review",
                }
            }
            args = types.SimpleNamespace(yes=False, zsh_completion=False)

            # Sequence of prompts:
            # Step 1 confirm_toggle: Enable Claude? -> True; Enable Codex? -> True (agy not installed -> skipped)
            # Step 2 pick: edit planner (1), effort (0=default), then Continue (0)
            # Step 2 autocomplete: provider -> "claude", model -> "opus", fallback model for codex -> "gpt-6.2-astra"
            # Step 3 pick: skills checklist -> [0, 1] (claude, codex)
            # Step 3 confirm_toggle: Install Claude hooks? -> True
            # Step 4 confirm_toggle: Apply changes? -> True
            toggles = [True, True, True, True]
            picks = [1, 0, 0, [0, 1]]
            autocompletes = ["claude", "opus", "gpt-6.2-astra"]

            with (
                patch.dict(os.environ, {"XDG_CONFIG_HOME": directory, "ZDOTDIR": directory}, clear=True),
                patch.object(setup, "HOME", home),
                patch.object(setup, "SETTINGS", settings),
                patch.object(setup, "WSROOT", workspaces),
                patch.object(setup, "TTY", True),
                patch.object(setup, "completion_pending", return_value=None),
                patch.object(setup.flowy_accounts, "scan", return_value=statuses),
                patch.object(setup.flowy_models, "catalogs", return_value=catalogs),
                patch.object(setup.flowy_picker, "confirm_toggle", side_effect=toggles),
                patch.object(setup.flowy_picker, "pick", side_effect=picks),
                patch.object(setup.flowy_picker, "autocomplete", side_effect=autocompletes),
                contextlib.redirect_stdout(io.StringIO()) as out,
            ):
                self.assertEqual(setup.cmd_init(args), 0)
                text = out.getvalue()
                # Emblem & workspace-override note printed
                self.assertIn("flowy init", text)
                self.assertIn("overwritten by workspace configuration", text)

                # Accounts & global roles persisted
                saved_accounts = json.loads((home / "flowy" / "accounts.json").read_text())
                self.assertEqual(saved_accounts, {"claude": ["default"], "codex": ["default"]})
                saved_agents = json.loads((home / "flowy" / "agents.json").read_text())
                self.assertEqual(saved_agents["planner"]["model"], "opus")
                self.assertEqual(saved_agents["planner"]["models"]["codex"], "gpt-6.2-astra")
                self.assertNotIn("runner", saved_agents)

                # Skills linked ONLY for claude & codex, NOT agy
                self.assertTrue((home / ".claude" / "skills" / "flowy-feature").is_symlink())
                self.assertTrue((home / ".agents" / "skills" / "flowy-feature").is_symlink())
                self.assertFalse((home / ".gemini" / "antigravity-cli" / "skills" / "flowy-feature").exists())
                # Claude hooks written
                self.assertTrue(settings.exists())

    def test_codex_only_setup_and_role_based_resume_models(self):
        import flowy_models
        setup = test_flowy_setup.FlowySetupTest()._load()
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            settings = home / ".claude" / "settings.json"
            workspaces = home / "workspaces"
            workspaces.mkdir()

            statuses = {
                ("claude", "default"): "CLI not installed",
                ("codex", "default"): "signed in",
                ("agy", "default"): "CLI not installed",
            }
            catalogs = {
                ("codex", "default"): {
                    "gpt-6.2-astra": "Strongest planning",
                    "gpt-6.2-sol": "Balanced review",
                    "gpt-6-luna": "Low-cost execution",
                }
            }
            args = types.SimpleNamespace(yes=False, zsh_completion=False)
            with (
                patch.dict(os.environ, {"XDG_CONFIG_HOME": directory, "ZDOTDIR": directory}, clear=True),
                patch.object(setup, "HOME", home),
                patch.object(setup, "SETTINGS", settings),
                patch.object(setup, "WSROOT", workspaces),
                patch.object(setup, "TTY", True),
                patch.object(setup, "completion_pending", return_value=None),
                patch.object(setup.flowy_accounts, "scan", return_value=statuses),
                patch.object(setup.flowy_models, "catalogs", return_value=catalogs),
                patch.object(setup.flowy_picker, "confirm_toggle", side_effect=[True, True]),
                patch.object(setup.flowy_picker, "pick", side_effect=[0, [1]]),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(setup.cmd_init(args), 0)

                saved_agents = json.loads((home / "flowy" / "agents.json").read_text())
                self.assertEqual(saved_agents.get("planner", {}).get("provider"), "codex")
                self.assertEqual(saved_agents.get("planner", {}).get("model"), "gpt-6.2-astra")
                self.assertEqual(saved_agents["orchestrator"]["provider"], "codex")
                self.assertEqual(saved_agents["orchestrator"]["model"], "gpt-6-luna")
                self.assertNotIn("runner", saved_agents)
                self.assertEqual(saved_agents["spec_lint"]["provider"], "codex")

                # Codex skills linked; Claude skills & hooks NOT touched
                self.assertTrue((home / ".agents" / "skills" / "flowy-feature").is_symlink())
                self.assertFalse((home / ".claude" / "skills" / "flowy-feature").exists())
                self.assertFalse(settings.exists())

                # Role-based model resolution for resume on codex and fallback provider
                cfg = {"agents": {
                    "planner": {"provider": "claude", "model": "opus", "models": {"codex": "gpt-6.2-sol"}},
                    "orchestrator": {"provider": "claude", "model": "sonnet", "models": {"codex": "gpt-6-luna"}},
                }}
                self.assertEqual(flowy_models.choices(cfg, "claude", "planning"), ("opus",))
                self.assertEqual(flowy_models.choices(cfg, "codex", "planning"), ("gpt-6.2-sol",))
                self.assertEqual(flowy_models.choices(cfg, "codex", "execution"), ("gpt-6-luna",))

    def test_doctor_pretty_tty_output_matches_wizard_ui(self):
        setup = test_flowy_setup.FlowySetupTest()._load()
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            settings = home / ".claude" / "settings.json"
            workspaces = home / "workspaces"
            workspaces.mkdir()

            class FakeTtyOut(io.StringIO):
                def isatty(self):
                    return True

            buf = FakeTtyOut()
            with (
                patch.dict(os.environ, {"XDG_CONFIG_HOME": directory, "NO_COLOR": "1"}, clear=True),
                patch.object(setup, "HOME", home),
                patch.object(setup, "SETTINGS", settings),
                patch.object(setup, "WSROOT", workspaces),
                patch.object(setup.flowy_accounts, "scan", return_value={("claude", "default"): "signed in"}),
                patch.object(setup.flowy_picker, "run_with_spinner", side_effect=lambda _lbl, fn: fn()),
                contextlib.redirect_stdout(buf),
            ):
                setup.cmd_doctor(types.SimpleNamespace())
                out = buf.getvalue()
                self.assertIn("flowy doctor", out)
                self.assertIn("◆  Tools & Runtime", out)
                self.assertIn("◆  Global Setup, Skills & Hooks", out)
                self.assertIn("◆  Workspaces", out)
                self.assertIn("◆  Local Agent Accounts", out)
                self.assertIn("◆  Version", out)
                self.assertIn("✓", out)
                self.assertIn("└", out)
                for name in ("agterm", "revmux", "webrev"):
                    self.assertIn(f"cookbook {name}: inactive", out)

    def test_global_three_providers_workspace_one_provider_and_partial_override(self):
        setup = test_flowy_setup.FlowySetupTest()._load()
        global_roles = flowy_agents.default_roles(enabled_providers=["claude", "codex", "agy"])
        global_roles["planner"]["models"]["codex"] = "gpt-6.2-sol"

        # Workspace enables ONLY codex, with no explicit role overrides -> inherited roles adapt to codex
        eff = flowy_agents.effective_roles({}, global_roles, allowed_providers=["codex"])
        self.assertEqual(eff["planner"]["provider"], "codex")
        self.assertEqual(eff["planner"]["model"], "gpt-6.2-sol")
        self.assertEqual(eff["orchestrator"]["provider"], "codex")
        self.assertEqual(eff["orchestrator"]["model"], "gpt-6-luna")
        self.assertEqual(eff["runner"], eff["orchestrator"])
        self.assertEqual(eff["spec_lint"]["provider"], "codex")
        self.assertNotIn("models", eff["planner"])

        # Interactive workspace role customization:
        # 1) User chooses NOT to customize -> returns {} (inherits all global roles)
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            with (
                patch.dict(os.environ, {"XDG_CONFIG_HOME": directory, "NO_COLOR": "1"}, clear=True),
                patch.object(setup, "HOME", home),
                patch.object(setup.flowy_picker, "confirm_toggle", return_value=False),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                flowy_agents.save_agents(flowy_agents.agents_path(home), global_roles)
                result = setup.pick_workspace_roles_interactive({}, global_roles, {"codex": ["default"]}, new=True)
                self.assertEqual(result, {})

            # 2) User customizes ONLY planner -> only planner is returned as workspace override
            with (
                patch.dict(os.environ, {"XDG_CONFIG_HOME": directory, "NO_COLOR": "1"}, clear=True),
                patch.object(setup, "HOME", home),
                patch.object(setup.flowy_models, "catalogs", return_value={}),
                patch.object(setup.flowy_picker, "confirm_toggle", return_value=True),
                patch.object(setup.flowy_picker, "pick", side_effect=[1, 0, 0]),  # edit planner, effort=default, Continue
                patch.object(setup.flowy_picker, "autocomplete", side_effect=["codex", "gpt-6.2-astra"]),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                result = setup.pick_workspace_roles_interactive({}, global_roles, {"codex": ["default"]}, new=True)
                self.assertEqual(list(result.keys()), ["planner"])
                self.assertEqual(result["planner"]["provider"], "codex")
                self.assertEqual(result["planner"]["model"], "gpt-6.2-astra")
                # Everything else still comes from global adapted to codex
                merged = flowy_agents.effective_roles(result, global_roles, allowed_providers=["codex"])
                self.assertEqual(merged["planner"]["model"], "gpt-6.2-astra")
                self.assertEqual(merged["orchestrator"]["provider"], "codex")
                self.assertEqual(merged["runner"]["model"], "gpt-6-luna")


if __name__ == "__main__":
    unittest.main()
