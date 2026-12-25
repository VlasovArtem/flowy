import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import types
import unittest
from pathlib import Path
from unittest.mock import patch

from tests import test_flowy_setup


class FlowyAccountsTest(unittest.TestCase):
    def test_doctor_checks_global_inheritance_and_complete_workspace_override(self):
        setup = test_flowy_setup.FlowySetupTest()._load()
        accounts = setup.flowy_accounts
        args = types.SimpleNamespace(yes=True, zsh_completion=False, claude_account=["default"],
                                     codex_account=["~/work-codex", "default"])
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            settings = home / ".claude" / "settings.json"
            work_codex = home / "work-codex"
            work_codex.mkdir()
            (home / ".claude-work").mkdir()
            (home / ".agy-work/.gemini/antigravity-cli").mkdir(parents=True)
            workspaces = home / "workspaces"
            for name, selections in (
                ("work", {"claude": ["~/.claude-work", "default"], "codex": ["~/work-codex"]}),
                ("personal", {"claude": ["default"]}),
                ("legacy", {}),
            ):
                workspace = workspaces / name
                workspace.mkdir(parents=True)
                config = {"repo": str(home)}
                if selections:
                    config["agent_accounts"] = selections
                (workspace / "flowy.yaml").write_text(json.dumps(config))

            def status(provider, profile, _home):
                if provider == "agy" and profile == "default":
                    return "signed out"
                if profile not in ("default", str(work_codex)) and not Path(profile).is_dir():
                    return "profile directory missing"
                return accounts.SIGNED_IN

            with (patch.dict(os.environ, {"XDG_CONFIG_HOME": directory, "ZDOTDIR": directory}, clear=True),
                  patch.object(setup, "HOME", home),
                  patch.object(setup, "SETTINGS", settings),
                  patch.object(setup, "WSROOT", workspaces),
                  patch.object(setup, "run", side_effect=lambda *cmd: Path(cmd[-1]).read_text()),
                  patch.object(setup.shutil, "which", side_effect=lambda command: command),
                  patch.object(accounts, "probe", side_effect=status),
                  contextlib.redirect_stdout(io.StringIO()) as output):
                self.assertEqual(setup.cmd_init(args), 0)
                config = accounts.account_path(home)
                saved = config.read_text()
                self.assertEqual(json.loads(saved), {
                    "claude": ["default"],
                    "codex": [str(work_codex), "default"],
                })
                self.assertEqual(setup.cmd_doctor(args), 0)
                self.assertIn("[work] Primary Claude (~/.claude-work): signed in", output.getvalue())
                self.assertIn("[work] Backup Claude 1 (~/.claude): signed in [workspace]", output.getvalue())
                self.assertIn("[personal] Primary Claude (~/.claude): signed in [workspace]", output.getvalue())
                self.assertIn("[legacy] Primary Codex (~/work-codex): signed in [global]", output.getvalue())
                self.assertNotIn("[personal] Primary Codex", output.getvalue())
                self.assertNotIn("[personal] Backup Claude", output.getvalue())
                self.assertNotIn("Primary Agy", output.getvalue())
                personal = workspaces / "personal" / "flowy.yaml"
                data = json.loads(personal.read_text())
                data["agents"] = {"orchestrator": {"provider": "claude", "model": "\x1b[C" * 3}}
                personal.write_text(json.dumps(data))
                self.assertEqual(setup.cmd_doctor(args), 1)
                self.assertIn("FAIL [personal] agents.orchestrator.model", output.getvalue())
                self.assertNotIn("\x1b[C", output.getvalue())
                (home / ".claude-work").rename(home / "removed-claude-profile")
                (home / ".claude-new").mkdir()
                self.assertEqual(setup.cmd_doctor(args), 1)
                self.assertIn("FAIL [work] Primary Claude (~/.claude-work): profile directory missing", output.getvalue())
                self.assertIn("Claude (~/.claude-new): signed in", output.getvalue())
                self.assertEqual(config.read_text(), saved)

    def test_account_picker_keeps_current_values_and_maps_backup_order(self):
        setup = test_flowy_setup.FlowySetupTest()._load()
        home = Path("/home/example")
        current = {"claude": ["default", "/home/example/.claude-old"]}
        statuses = {
            ("claude", "default"): "signed in",
            ("claude", "/home/example/.claude-old"): "signed in",
            ("claude", "/home/example/.claude-new"): "signed in",
            ("codex", "default"): "signed out",
            ("agy", "default"): "CLI not installed",
        }
        with (patch.object(setup, "HOME", home),
              patch.object(setup.flowy_picker, "pick", side_effect=[1, [1, 0]]) as picker,
              contextlib.redirect_stdout(io.StringIO()) as output):
            self.assertEqual(setup.pick_accounts(current, {}, statuses), {
                "claude": ["default", "/home/example/.claude-new", "/home/example/.claude-old"],
            })
            self.assertEqual(picker.call_count, 2)
            self.assertEqual(picker.call_args_list[0].args[0], "Primary Claude (~/.claude)")
            self.assertEqual(picker.call_args_list[0].kwargs, {"cursor": 1})
            self.assertEqual(picker.call_args_list[1].kwargs, {"checked": [0]})
            self.assertIn("Additional Claude accounts (~/.claude-old): ~/.claude-new, ~/.claude-old", output.getvalue())

    def test_keyboard_checklist_numbers_backups_and_supports_reordering(self):
        picker = test_flowy_setup.FlowySetupTest()._load().flowy_picker
        keys = ["toggle", "down", "down", "toggle", "up", "toggle", "down", "down", "toggle", "earlier", "enter"]
        with (patch.object(picker.sys, "stdin", types.SimpleNamespace(fileno=lambda: 0)),
              patch.object(picker.termios, "tcgetattr", return_value="original"),
              patch.object(picker.termios, "tcsetattr") as restore,
              patch.object(picker.tty, "setcbreak"),
              patch.object(picker, "read_key", side_effect=keys),
              contextlib.redirect_stdout(io.StringIO()) as output):
            self.assertEqual(picker.pick("Backups", ["a", "b", "c", "d"], checked=[]), [0, 2, 3, 1])
            self.assertIn("[x] 2. c", output.getvalue())
            self.assertIn("[x] 3. d", output.getvalue())
            restore.assert_called_once_with(0, picker.termios.TCSANOW, "original")

    @unittest.skipUnless(shutil.which("yq"), "workspace updates require yq")
    def test_workspace_update_preserves_other_settings_and_can_restore_inheritance(self):
        setup = test_flowy_setup.FlowySetupTest()._load()
        args = types.SimpleNamespace(
            name="work", yes=True, print_only=True, claude_account=["default"],
            github=None, gh_account=None, tracker=None, base="release", integration=None, branch=None,
            second_reviewer=None, second_model=None, implementer=None, judge=None, budget=None,
        )
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            workspace = home / "work"
            workspace.mkdir()
            config = workspace / "flowy.yaml"
            original = ('# keep this comment\nrepo: ~/service\ngit: {base: main, branch: "feature/{slug}"}\n'
                        "commands:\n  lint: make lint   # keep this too\n"
                        "agents:\n  implementer: {provider: claude, model: sonnet, effort: high}\n"
                        "planning:\n  runner: tick\n")
            config.write_text(original)
            with (patch.object(setup, "HOME", home), patch.object(setup, "WSROOT", home),
                  patch.dict(os.environ, {"XDG_CONFIG_HOME": directory}),
                  contextlib.redirect_stdout(io.StringIO()) as output):
                setup.flowy_accounts.save_accounts(
                    setup.flowy_accounts.account_path(home), {"claude": ["default"], "codex": ["default"]})
                self.assertEqual(setup.cmd_workspace_update(args), 0)
                self.assertEqual(config.read_text(), original)
                self.assertIn('base: "release"', output.getvalue())
                args.print_only = False
                self.assertEqual(setup.cmd_workspace_update(args), 0)
                updated = config.read_text()
                self.assertIn("# keep this comment", updated)
                self.assertIn("# keep this too", updated)
                self.assertIn("effort: high", updated)
                self.assertIn("agent_accounts:", updated)
                self.assertRegex(updated, r"(?m)^engine: tick$")
                self.assertNotIn("runner: tick", updated)
                self.assertNotIn("planning:", updated)
                request = types.SimpleNamespace(path=str(config))
                with contextlib.redirect_stdout(io.StringIO()) as effective:
                    self.assertEqual(setup.cmd_workspace_accounts(request), 0)
                    self.assertEqual(json.loads(effective.getvalue()), {"claude": ["default"]})
                args.inherit_agent_accounts = True
                args.claude_account = None
                self.assertEqual(setup.cmd_workspace_update(args), 0)
                self.assertNotIn("agent_accounts:", config.read_text())
                with contextlib.redirect_stdout(io.StringIO()) as effective:
                    self.assertEqual(setup.cmd_workspace_accounts(request), 0)
                    self.assertEqual(json.loads(effective.getvalue()), {"claude": ["default"], "codex": ["default"]})

    @unittest.skipUnless(shutil.which("yq"), "workspace updates require yq")
    def test_workspace_update_migrates_engine_without_other_changes(self):
        setup = test_flowy_setup.FlowySetupTest()._load()

        def args(**over):
            base = dict(name="work", yes=True, print_only=False, claude_account=None, github=None,
                        gh_account=None, tracker=None, base=None, integration=None, branch=None,
                        second_reviewer=None, second_model=None, implementer=None, judge=None, budget=None)
            return types.SimpleNamespace(**{**base, **over})

        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            (home / "work").mkdir()
            config = home / "work" / "flowy.yaml"
            original = "# keep\nrepo: ~/service\nplanning:\n  runner: tick\n  max_parallel_tasks: 3\n"
            with (patch.object(setup, "HOME", home), patch.object(setup, "WSROOT", home),
                  patch.dict(os.environ, {"XDG_CONFIG_HOME": directory})):
                with self.subTest("print-only shows the note and writes nothing"):
                    config.write_text(original)
                    with contextlib.redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(setup.cmd_workspace_update(args(print_only=True)), 0)
                    self.assertIn("Planned: migrated planning.runner to engine", out.getvalue())
                    self.assertEqual(config.read_text(), original)
                with self.subTest("the migration alone is applied once"):
                    with contextlib.redirect_stdout(io.StringIO()):
                        self.assertEqual(setup.cmd_workspace_update(args()), 0)
                    migrated = config.read_text()
                    self.assertRegex(migrated, r"(?m)^engine: tick$")
                    self.assertNotIn("runner:", migrated)
                    self.assertIn("# keep", migrated)
                    self.assertIn("max_parallel_tasks: 3", migrated)
                    self.assertEqual(list(home.glob("work/.flowy.yaml.*")), [])
                with self.subTest("a second run has nothing to update"):
                    with contextlib.redirect_stdout(io.StringIO()) as out:
                        self.assertEqual(setup.cmd_workspace_update(args()), 0)
                    self.assertIn("Nothing to update.", out.getvalue())
                    self.assertEqual(config.read_text(), migrated)
                with self.subTest("a legacy invalid value exits non-zero and changes nothing"):
                    bad = "repo: ~/service\nplanning:\n  runner: bogus\n"
                    config.write_text(bad)
                    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()) as err:
                        self.assertEqual(setup.cmd_workspace_update(args()), 1)
                    self.assertIn("bogus", err.getvalue())
                    self.assertEqual(config.read_text(), bad)

    @unittest.skipUnless(shutil.which("yq"), "workspace updates require yq")
    def test_workspace_update_refuses_a_file_changed_after_review(self):
        setup = test_flowy_setup.FlowySetupTest()._load()
        args = types.SimpleNamespace(
            name="work", yes=True, print_only=False, claude_account=None, github=None, gh_account=None,
            tracker=None, base="release", integration=None, branch=None, second_reviewer=None,
            second_model=None, implementer=None, judge=None, budget=None)
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            (home / "work").mkdir()
            config = home / "work" / "flowy.yaml"
            config.write_text("repo: ~/service\ngit: {base: main}\nplanning:\n  runner: tick\n")
            concurrent = "repo: ~/service\ngit: {base: main}\nengine: model\n"
            real = setup.confirm

            def confirm_then_write(*a, **k):  # a config write completes between review and commit
                config.write_text(concurrent)
                return real(*a, **k)

            with (patch.object(setup, "HOME", home), patch.object(setup, "WSROOT", home),
                  patch.object(setup, "confirm", confirm_then_write),
                  patch.dict(os.environ, {"XDG_CONFIG_HOME": directory}),
                  contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO())):
                self.assertNotEqual(setup.cmd_workspace_update(args), 0)
            self.assertEqual(config.read_text(), concurrent)

    def test_workspace_add_preview_writes_only_explicit_account_order(self):
        setup = test_flowy_setup.FlowySetupTest()._load()
        args = types.SimpleNamespace(
            name="work", repo=None, github="", gh_account=None, tracker=["none"], base="main",
            integration="", branch="feature/{slug}", second_reviewer="none", second_model="",
            judge="claude", implementer=None, claude_account=["~/.claude-work", "default"],
            agy_account=["~/.agy-work"], budget="15", yes=True, print_only=True,
        )
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory).resolve()
            with (patch.object(setup, "HOME", home),
                  patch.object(setup, "WSROOT", home / "workspaces"),
                  patch.object(setup, "run", return_value=str(home / ".git")),
                  patch.object(setup, "detect_all", return_value=({}, [])),
                  patch.object(setup.flowy_accounts, "scan") as scan,
                  contextlib.redirect_stdout(io.StringIO()) as output):
                self.assertEqual(setup.cmd_workspace_add(args), 0)
                self.assertIn('  claude: ["~/.claude-work", "default"]', output.getvalue())
                self.assertIn('  agy: ["~/.agy-work"]', output.getvalue())
                self.assertNotIn("resume_models:", output.getvalue())
                for role in setup.DEFAULT_AGENTS:
                    self.assertIn(f"\n  {role}: {{provider:", output.getvalue())
                self.assertNotIn("\n  codex: ", output.getvalue())
                self.assertFalse(setup.WSROOT.exists())
                scan.assert_not_called()

    def test_role_picker_keeps_existing_runner_fallback_and_custom_roles(self):
        setup = test_flowy_setup.FlowySetupTest()._load()
        current = {
            "coordinator": {"provider": "claude", "model": "sonnet", "effort": "low"},
            "second_reviewer": {"provider": "codex", "model": "gpt-6-luna", "effort": "high"},
            "tester": {"provider": "claude", "model": "custom"},
        }
        args = types.SimpleNamespace(yes=False, second_reviewer=None, second_model=None,
                                     implementer=None, judge=None, agent_role=["second_reviewer:agy"])
        # Keep the developer's own ~/.config/flowy (global roles and accounts) out of the defaults.
        config = tempfile.TemporaryDirectory()
        self.addCleanup(config.cleanup)
        environment = patch.dict(os.environ, {"XDG_CONFIG_HOME": config.name})
        environment.start()
        self.addCleanup(environment.stop)
        with patch.object(setup, "TTY", True), patch.object(setup.flowy_picker, "pick", return_value=0) as picker:
            roles = setup.workspace_roles(args, current)
        self.assertEqual(roles["runner"], current["coordinator"])
        self.assertEqual(roles["tester"], current["tester"])
        self.assertEqual(roles["second_reviewer"], {"provider": "agy", "model": "gemini-4-hydrogen-medium"})
        self.assertIn("spec_lint", roles)
        self.assertTrue(any("second_reviewer — agy" in line for line in picker.call_args.args[1]))
        args.agent_role = ["coordinator:openai"]
        with self.assertRaisesRegex(ValueError, "coordinator: choose one of claude, codex, agy"):
            setup.workspace_roles(args, current)

    def test_role_model_picker_rejects_arrow_keys_and_recovers_with_suggestion(self):
        setup = test_flowy_setup.FlowySetupTest()._load()
        args = types.SimpleNamespace(yes=False, second_reviewer=None, second_model=None,
                                     implementer=None, judge=None)
        current = {"orchestrator": {"provider": "claude", "model": "\x1b[C" * 3}}
        with (patch.object(setup, "TTY", True),
              patch.object(setup.flowy_picker, "pick", side_effect=[1, 0, 4, 2, 0, 0]) as picker,
              patch.object(setup, "ask", return_value=r"\e[C"),
              contextlib.redirect_stdout(io.StringIO()) as output):
            roles = setup.workspace_roles(args, current, accounts={"claude": ["default"]})
        self.assertEqual(roles["orchestrator"]["model"], "sonnet")
        self.assertIn("Opus for complex plans; Sonnet for routine changes", output.getvalue())
        self.assertEqual(output.getvalue().count("terminal key sequences"), 2)
        self.assertIn("sonnet — Everyday implementation", picker.call_args_list[2].args[1][2])
        args.yes = True
        args.agent_role = ["orchestrator:claude:\x1b[C"]
        with self.assertRaisesRegex(ValueError, "agents.orchestrator.model"):
            setup.workspace_roles(args, {})

    def test_probes_use_profile_environment_and_hide_raw_output(self):
        accounts = test_flowy_setup.FlowySetupTest()._load().flowy_accounts
        responses = {
            "claude": subprocess.CompletedProcess([], 0, '{"loggedIn": true}', ""),
            "codex": subprocess.CompletedProcess([], 0, "", "Logged in using ChatGPT"),
            "agy": subprocess.CompletedProcess([], 0, '{"status":"success","response":"quota","usage":{}}', ""),
        }
        with tempfile.TemporaryDirectory() as directory:
            home = Path(directory)
            profile = home / "backup"
            profile.mkdir()
            with (patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-key", "OPENAI_API_KEY": "test-key",
                                         "GEMINI_API_KEY": "test-key"}, clear=True),
                  patch.object(accounts.shutil, "which", side_effect=lambda command: command),
                  patch.object(accounts.subprocess, "run",
                               side_effect=lambda command, **_: responses[Path(command[0]).name]) as run):
                for provider, variable, key in (
                    ("claude", "CLAUDE_CONFIG_DIR", "ANTHROPIC_API_KEY"),
                    ("codex", "CODEX_HOME", "OPENAI_API_KEY"),
                    ("agy", "HOME", "GEMINI_API_KEY"),
                ):
                    self.assertEqual(accounts.probe(provider, str(profile), home), accounts.SIGNED_IN)
                    env = run.call_args.kwargs["env"]
                    self.assertEqual(env[variable], str(profile))
                    self.assertNotIn(key, env)
                responses["agy"] = subprocess.CompletedProcess([], 1, "", "operation not permitted")
                self.assertEqual(accounts.probe("agy", "default", home), "account check blocked by permissions")
                responses["claude"] = subprocess.CompletedProcess([], 1, '{"loggedIn": false}', "")
                self.assertEqual(accounts.probe("claude", "default", home), "signed out")
