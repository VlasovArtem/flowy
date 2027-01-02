import contextlib
import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from importlib.machinery import SourceFileLoader
from unittest.mock import patch

from tests.helpers import BIN, copy_tree
from tests.test_extension_points import make_env


def _link_real_tools(bindir):
    """The real python3 and git ahead of the Apple shims in /usr/bin (they cost a process start each)."""
    (bindir / "python3").symlink_to(sys.executable)
    git = shutil.which("git")
    if git:
        (bindir / "git").symlink_to(pathlib.Path(git).resolve())


class FlowySetupTest(unittest.TestCase):
    def test_spec_lint_role_rendered(self):
        loader = SourceFileLoader("flowy_setup", str(BIN / "flowy-setup.py"))
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader("flowy_setup", loader))
        loader.exec_module(m)
        self.assertIn("spec_lint", m.DEFAULT_AGENTS)
        self.assertEqual(m.DEFAULT_AGENTS["spec_lint"], ("claude", "claude-haiku-5-5"))
        self.assertIn("spec_lint", m.ROLE_NOTES)
        a = {"name": "t", "repo": "~/r", "trackers": [], "base": "main", "branch": "feature/{slug}",
             "budget": "15", "commands": {}, "agents": dict(m.DEFAULT_AGENTS)}
        lines = m.render_yaml(a).splitlines()
        judge = next(i for i, l in enumerate(lines) if l.startswith("  judge:"))
        sl = next(i for i, l in enumerate(lines) if l.startswith("  spec_lint: {provider: claude, model: "))
        self.assertIn("claude-haiku-5-5", lines[sl])
        self.assertGreater(sl, judge)

    def test_decider_role_listed_and_rendered(self):
        m = self._load()
        self.assertEqual(m.DEFAULT_AGENTS.get("decider"), ("claude", "claude-sonnet-5-5"))
        self.assertIn("decider", m.ROLE_NOTES)
        a = {"name": "t", "repo": "~/r", "trackers": [], "base": "main", "branch": "feature/{slug}",
             "budget": "15", "commands": {}, "agents": dict(m.DEFAULT_AGENTS)}
        self.assertIn("\n  decider: {provider: claude, model: ", m.render_yaml(a))

    def _load(self):
        loader = SourceFileLoader("flowy_setup2", str(BIN / "flowy-setup.py"))
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader("flowy_setup2", loader))
        loader.exec_module(m)
        return m

    def _lock_recorder(self, m, settings):
        """Wrap flowy_config.settings_lock: records (path, settings text on entering, on leaving)."""
        import contextlib
        events = []
        real = m.flowy_config.settings_lock

        @contextlib.contextmanager
        def wrapped(path):
            before = pathlib.Path(path).read_text() if pathlib.Path(path).exists() else None
            with real(path):
                yield
            after = pathlib.Path(path).read_text() if pathlib.Path(path).exists() else None
            events.append((pathlib.Path(path), before, after))

        return events, patch.object(m.flowy_config, "settings_lock", wrapped)

    def test_init_writes_settings_under_lock(self):
        m = self._load()
        with tempfile.TemporaryDirectory() as d:
            home = pathlib.Path(d)
            settings = home / ".claude" / "settings.json"
            events, rec = self._lock_recorder(m, settings)
            with rec, patch.object(m, "HOME", home), patch.object(m, "SETTINGS", settings), \
                    patch.dict(os.environ, {"ZDOTDIR": d}):
                m.apply_init_plan(accounts={}, saved_accounts={}, skill_providers=(), install_hooks=True,
                                  install_zsh_completion=False)
            self.assertEqual(len(events), 1, events)  # taken once, never twice
            path, before, after = events[0]
            self.assertEqual(path, settings)
            self.assertIsNone(before)
            self.assertIn("hooks", json.loads(after))  # written while the lock was held

    def test_workspace_add_writes_settings_under_lock(self):
        m = self._load()
        with tempfile.TemporaryDirectory() as d:
            base = pathlib.Path(d).resolve()
            home = base / "home"
            (home / "workspaces").mkdir(parents=True)
            target = base / "outside" / "svc"
            (target / "features").mkdir(parents=True)
            (target / "flowy.yaml").write_text("name: svc\n")
            settings = home / ".claude" / "settings.json"
            events, rec = self._lock_recorder(m, settings)
            o = types.SimpleNamespace(path=str(target), name=None, print_only=False, yes=True)
            with rec, patch.object(m, "HOME", home), patch.object(m, "WSROOT", home / "workspaces"), \
                    patch.object(m, "SETTINGS", settings), \
                    patch.object(m.flowy_config, "declared_repo", return_value=(False, None)), \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(m.cmd_workspace_add_path(o), 0)
            self.assertEqual(len(events), 1, events)
            path, before, after = events[0]
            self.assertEqual(path, settings)
            self.assertIsNone(before)
            self.assertIn(str(target), json.loads(after)["permissions"]["additionalDirectories"])

    # AC-14
    def test_detect_go_json(self):
        import pathlib
        import tempfile
        m = self._load()
        with tempfile.TemporaryDirectory() as tmp:
            d = pathlib.Path(tmp)
            (d / "go.mod").write_text("module example.com/m\n")
            (d / "Makefile").write_text("test.integration:\n\ttrue\n")
            c = m.detect_commands(d)
            self.assertEqual(c["unit"]["json"], "go test -json {pkgs} -race -short")
            self.assertEqual(c["integration"]["json"], "go test -v -json {pkgs} -count=1 -p 1")
            a = {"name": "t", "repo": "~/r", "trackers": [], "base": "main", "branch": "feature/{slug}",
                 "budget": "15", "commands": c, "agents": dict(m.DEFAULT_AGENTS)}
            text = m.render_yaml(a)
            self.assertIn('json: "go test -json {pkgs} -race -short"', text)
            self.assertIn('json: "go test -v -json {pkgs} -count=1 -p 1"', text)

    def test_zsh_completion_block_and_idempotence(self):
        import contextlib, io, os, pathlib, tempfile
        m = self._load()
        with tempfile.TemporaryDirectory() as d:
            old_zdot = os.environ.get("ZDOTDIR")
            os.environ["ZDOTDIR"] = d
            try:
                rc = pathlib.Path(d) / ".zshrc"
                rc.write_text("export A=1")
                if m.shutil.which("zsh"):
                    self.assertEqual(m.completion_pending(), rc)
                with contextlib.redirect_stdout(io.StringIO()):
                    m.install_completion(rc)
                text = rc.read_text()
                self.assertTrue(text.startswith("export A=1\n"))
                self.assertIn("fpath=(", text)
                self.assertIn("autoload -Uz _flowy _flowy-state", text)
                self.assertIn("compdef _flowy flowy", text)
                self.assertIn("compdef _flowy-state flowy-state", text)
                self.assertEqual(text.count(m.COMPLETION_MARK), 1)
                self.assertIsNone(m.completion_pending())
                self.assertTrue(list(pathlib.Path(d).glob(".zshrc.bak-flowy-*")))
            finally:
                if old_zdot is None:
                    os.environ.pop("ZDOTDIR", None)
                else:
                    os.environ["ZDOTDIR"] = old_zdot

    def test_zsh_completion_upgrade_old_block_and_malformed_block(self):
        import contextlib, io, os, pathlib, tempfile
        from unittest.mock import patch
        m = self._load()
        old_block_zshrc = (
            "export BEFORE=1\n\n"
            "# flowy completion\n"
            "fpath=($HOME/git/flowy/completions $fpath)\n"
            "autoload -Uz _flowy\n"
            "(( $+functions[compdef] )) && compdef _flowy flowy\n\n"
            "export AFTER=2\n"
        )
        malformed_zshrc = (
            "export BEFORE=1\n"
            "# flowy completion\n"
            "fpath=($HOME/git/flowy/completions $fpath)\n"
            "export KEEP=1\n"
        )
        cases = [
            ("old_block", old_block_zshrc, ("export BEFORE=1", "export AFTER=2")),
            ("malformed_block", malformed_zshrc, ("export BEFORE=1", "export KEEP=1")),
        ]
        for case_name, initial_text, expected_preserved in cases:
            for mode in ("install_completion", "apply_init_plan"):
                if mode == "apply_init_plan" and not m.shutil.which("zsh"):
                    continue
                with self.subTest(case=case_name, mode=mode), tempfile.TemporaryDirectory() as d:
                    home = pathlib.Path(d)
                    rc = home / ".zshrc"
                    rc.write_text(initial_text)
                    with patch.dict(os.environ, {"ZDOTDIR": d}), patch.object(m, "HOME", home):
                        if m.shutil.which("zsh"):
                            self.assertEqual(m.completion_pending(), rc)
                        if mode == "install_completion":
                            with contextlib.redirect_stdout(io.StringIO()):
                                m.install_completion(rc)
                        else:
                            m.apply_init_plan(
                                accounts={},
                                saved_accounts={},
                                skill_providers=(),
                                install_hooks=False,
                                install_zsh_completion=True,
                            )
                        text = rc.read_text()
                        for line in expected_preserved:
                            self.assertIn(line, text)
                        self.assertIn("fpath=(", text)
                        self.assertIn("autoload -Uz _flowy _flowy-state", text)
                        self.assertIn("compdef _flowy flowy", text)
                        self.assertIn("compdef _flowy-state flowy-state", text)
                        self.assertEqual(text.count(m.COMPLETION_MARK), 1)
                        self.assertTrue(list(home.glob(".zshrc.bak-flowy-*")))
                        self.assertIsNone(m.completion_pending())

    def test_zsh_completion_missing_zshrc_creates_without_backup(self):
        import contextlib, io, os, pathlib, tempfile
        from unittest.mock import patch
        m = self._load()
        with tempfile.TemporaryDirectory() as d:
            home = pathlib.Path(d)
            rc = home / ".zshrc"
            self.assertFalse(rc.exists())
            with patch.dict(os.environ, {"ZDOTDIR": d}), patch.object(m, "HOME", home):
                if m.shutil.which("zsh"):
                    self.assertEqual(m.completion_pending(), rc)
                with contextlib.redirect_stdout(io.StringIO()):
                    m.install_completion(rc)
                self.assertTrue(rc.exists())
                text = rc.read_text()
                self.assertIn("fpath=(", text)
                self.assertIn("autoload -Uz _flowy _flowy-state", text)
                self.assertIn("compdef _flowy flowy", text)
                self.assertIn("compdef _flowy-state flowy-state", text)
                self.assertEqual(text.count(m.COMPLETION_MARK), 1)
                self.assertEqual(list(home.glob(".zshrc.bak-flowy-*")), [])
                self.assertIsNone(m.completion_pending())

    def test_fresh_guard_hook_registered(self):
        src = (BIN / "flowy-setup.py").read_text()
        self.assertEqual(src.count('add_hook("UserPromptSubmit", None, f"python3 -I {fl}/bin/flowy-fresh-guard.py"'), 1)
        self.assertIn('check("fresh-guard hook", "flowy-fresh-guard.py" in cmds', src)

    def test_stop_guard_hook_registered(self):
        src = (BIN / "flowy-setup.py").read_text()
        self.assertEqual(src.count('add_hook("Stop", None, f"python3 -I {fl}/bin/flowy-stop-guard.py"'), 1)
        self.assertIn('check("stop-guard hook", "flowy-stop-guard.py" in cmds', src)

    def test_fresh_guard_hook_init_idempotent_and_doctor(self):
        import contextlib, io, json, os, pathlib, tempfile, types
        from unittest.mock import patch
        m = self._load()
        probe = patch.object(m.flowy_accounts, "probe", return_value="CLI not installed")
        probe.start()
        self.addCleanup(probe.stop)
        other = {"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command", "command": "python3 /x/other-hook.py", "timeout": 5}]}]}}
        with tempfile.TemporaryDirectory() as d:
            home = pathlib.Path(d)
            old_zdot = os.environ.get("ZDOTDIR")
            os.environ["ZDOTDIR"] = d
            m.HOME = home
            m.SETTINGS = home / ".claude" / "settings.json"
            args = types.SimpleNamespace(yes=True, zsh_completion=False)
            def init():
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(m.cmd_init(args), 0)
            def doctor_line():
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    m.cmd_doctor(args)
                return next(l for l in buf.getvalue().splitlines() if "fresh-guard hook" in l)
            try:
                # missing settings file: doctor fails, init creates it
                self.assertFalse(m.SETTINGS.exists())
                self.assertTrue(doctor_line().startswith("FAIL"))
                init()
                self.assertTrue(m.SETTINGS.exists())
                self.assertTrue(doctor_line().startswith("ok"))
                # pre-existing other hook is kept; two inits add the guard once
                m.SETTINGS.write_text(json.dumps(other))
                self.assertTrue(doctor_line().startswith("FAIL"))
                init()
                init()
                st = json.loads(m.SETTINGS.read_text())
                cmds = [h["command"] for g in st["hooks"]["UserPromptSubmit"] for h in g["hooks"]]
                self.assertEqual(sum("flowy-fresh-guard.py" in c for c in cmds), 1)
                self.assertIn("python3 /x/other-hook.py", cmds)
                self.assertTrue(doctor_line().startswith("ok"))
            finally:
                if old_zdot is None:
                    del os.environ["ZDOTDIR"]
                else:
                    os.environ["ZDOTDIR"] = old_zdot

    def _doctor_cookbooks(self, env, with_agtermctl=False, extra_path=None, _baseline=False):
        import contextlib, io, os, pathlib, stat, tempfile, types
        from unittest.mock import patch
        m = self._load()
        with tempfile.TemporaryDirectory() as d:
            home = pathlib.Path(d).resolve()
            bindir = home / "stubbin"
            bindir.mkdir()
            real_yq = m.shutil.which("yq")
            if real_yq:  # `flowy runtime` reads the cwd workspace with yq
                (bindir / "yq").symlink_to(real_yq)
            _link_real_tools(bindir)
            if with_agtermctl:
                ctl = bindir / "agtermctl"
                ctl.write_text("#!/bin/sh\nexit 0\n")
                ctl.chmod(ctl.stat().st_mode | stat.S_IXUSR)
            full_env = {"HOME": str(home), "PATH": f"{bindir}:/usr/bin:/bin"}
            full_env.update(env(home) if callable(env) else env)
            (home / "workspaces").mkdir()
            buf = io.StringIO()
            with (
                patch.dict(os.environ, full_env, clear=True),
                patch.object(m, "HOME", home),
                patch.object(m, "WSROOT", home / "workspaces"),
                patch.object(m, "SETTINGS", home / ".claude" / "settings.json"),
                patch.object(m.flowy_accounts, "probe", return_value="CLI not installed"),
                contextlib.redirect_stdout(buf),
            ):
                if _baseline:
                    with patch.object(m, "cookbook_lines", return_value=[]):
                        rc = m.cmd_doctor(types.SimpleNamespace(yes=True))
                else:
                    rc = m.cmd_doctor(types.SimpleNamespace(yes=True))
            self.last_rc = rc
            if not _baseline:
                self._doctor_cookbooks(env, with_agtermctl, extra_path, _baseline=True)
                self.assertEqual(rc, self.last_rc)
                self.last_rc = rc
            return [l for l in buf.getvalue().splitlines() if l.startswith("note cookbook ")], buf.getvalue()

    def _active_env(self, home):
        import stat
        rv = home / "revmux-stub"
        rv.write_text("#!/bin/sh\nexit 0\n")
        rv.chmod(rv.stat().st_mode | stat.S_IXUSR)
        ann = home / "annotate"
        (ann / "scripts").mkdir(parents=True)
        wr = ann / "scripts" / "webrev.py"
        wr.write_text("#!/bin/sh\nexit 0\n")
        wr.chmod(wr.stat().st_mode | stat.S_IXUSR)
        return {"AGTERM_ENABLED": "1", "FLOWY_REVMUX_BIN": str(rv), "FLOWY_ANNOTATE": str(ann)}

    def test_doctor_cookbooks_inactive(self):
        lines, out = self._doctor_cookbooks({})
        self.assertEqual(lines, [
            "note cookbook agterm: inactive: agtermctl not on PATH",
            "note cookbook revmux: inactive: revmux not on PATH",
            "note cookbook webrev: inactive: agterm inactive",
        ])

    def test_doctor_cookbooks_partial(self):
        lines, out = self._doctor_cookbooks({}, with_agtermctl=True)
        self.assertIn("note cookbook agterm: inactive: AGTERM_ENABLED=1 not set", lines)

    def test_doctor_cookbooks_active(self):
        lines, out = self._doctor_cookbooks(self._active_env, with_agtermctl=True)
        self.assertEqual(len(lines), 3)
        self.assertTrue(lines[0].startswith("note cookbook agterm: active"), lines)
        self.assertTrue(lines[1].startswith("note cookbook revmux: active"), lines)
        self.assertTrue(lines[2].startswith("note cookbook webrev: active"), lines)
        self.assertNotIn("inactive", "\n".join(lines))

    def test_doctor_overridden(self):
        def env(home):
            e = self._active_env(home)
            e["FLOWY_RUNTIME"] = "harness"
            return e
        lines, out = self._doctor_cookbooks(env, with_agtermctl=True)
        self.assertIn("note cookbook agterm: inactive: overridden by FLOWY_RUNTIME", lines)
        self.assertTrue(any(l.startswith("note cookbook webrev: inactive") for l in lines), lines)
        self.assertTrue(any(l.startswith("note cookbook revmux: active") for l in lines), lines)

    def test_doctor_invalid_config_exit(self):
        import subprocess
        from unittest.mock import patch
        real = subprocess.run
        msg = "review.engine is 'revmux' but revmux is not on PATH"

        def fake(cmd, *a, **kw):
            if cmd and str(cmd[0]).endswith("flowy-review"):
                return subprocess.CompletedProcess(cmd, 1, "", f"flowy-review: {msg}\n")
            return real(cmd, *a, **kw)
        with patch("subprocess.run", side_effect=fake):
            lines, out = self._doctor_cookbooks({})
        self.assertIn(f"note cookbook revmux: inactive: {msg}", lines)
        # no new failing check is added by the cookbook lines
        self.assertNotIn("FAIL cookbook", out)

    def test_doctor_forced_agterm_missing(self):
        lines, out = self._doctor_cookbooks({"FLOWY_RUNTIME": "agterm"})
        self.assertIn("note cookbook agterm: inactive: runtime is agterm but agtermctl is missing"
                      " or this shell is not inside agterm", lines)

    def test_doctor_cookbook_exit_code_unchanged(self):
        # cookbook lines never add ok/FAIL checks
        _, out = self._doctor_cookbooks({})
        self.assertFalse([l for l in out.splitlines() if l.startswith(("ok   cookbook", "FAIL cookbook"))])

    def _doctor_workspace(self, commands_yaml, ws_extra="", global_yaml=None, local_yaml=None, ws_repo=None, prepare=None):
        """Run doctor against one workspace whose repo is a git repo with a committed scripts/build.sh."""
        import contextlib, io, os, pathlib, subprocess, tempfile, types
        from unittest.mock import patch
        m = self._load()
        with tempfile.TemporaryDirectory() as d:
            home = pathlib.Path(d).resolve()
            repo = home / "svc"
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True)
            (repo / "scripts").mkdir()
            (repo / "scripts" / "build.sh").write_text("#!/bin/sh\n")
            subprocess.run(["git", "-C", str(repo), "add", "."], check=True)
            subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                            "commit", "-q", "-m", "i"], check=True)
            ws = home / "workspaces" / "w"
            ws.mkdir(parents=True)
            yaml_repo = repo if ws_repo is None else ws_repo.format(tmp=home, repo=repo)
            (ws / "flowy.yaml").write_text(f"repo: {yaml_repo}\ncommands:\n{commands_yaml}{ws_extra}")
            if local_yaml is not None:
                (ws / "flowy.local.yaml").write_text(local_yaml.format(tmp=home, repo=repo))
            if prepare is not None:
                prepare(ws)
            xdg = home / "xdg"  # the developer's real global file never reaches the doctor
            if global_yaml is not None:
                (xdg / "flowy").mkdir(parents=True)
                (xdg / "flowy" / "config.yaml").write_text(global_yaml)
            real_yq = m.shutil.which("yq")
            bindir = home / "stubbin"
            bindir.mkdir()
            (bindir / "yq").symlink_to(real_yq)
            _link_real_tools(bindir)
            buf = io.StringIO()
            with (
                patch.dict(os.environ, {"HOME": str(home), "PATH": f"{bindir}:/usr/bin:/bin", "XDG_CONFIG_HOME": str(xdg)}, clear=True),
                patch.object(m, "HOME", home),
                patch.object(m, "WSROOT", home / "workspaces"),
                patch.object(m, "SETTINGS", home / ".claude" / "settings.json"),
                patch.object(m.flowy_accounts, "probe", return_value="CLI not installed"),
                contextlib.redirect_stdout(buf),
            ):
                rc = m.cmd_doctor(types.SimpleNamespace(yes=True))
            return rc, buf.getvalue().splitlines()

    def test_doctor_shows_leader_role(self):
        extra = "agents:\n  leader: {provider: claude, model: claude-opus-5-5}\n"
        rc, out = self._doctor_workspace("  build: scripts/build.sh\n", ws_extra=extra)
        self.assertIn("[w] leader: claude/claude-opus-5-5, advisor: claude/claude-opus-5-5", "\n".join(out))
        rc2, out2 = self._doctor_workspace("  build: scripts/build.sh\n")
        self.assertIn("[w] leader: claude/claude-sonnet-5-5, advisor: claude/claude-opus-5-5", "\n".join(out2))
        self.assertEqual(rc, rc2)

    # AC-10
    def test_doctor_fails_on_tracked_local_file(self):
        new_example = (BIN.parent / "examples" / "workspace.gitignore").read_text()
        old_example = (".idea/\n.DS_Store\n# per-session runtime files: filled briefs, launch scripts, Codex findings\n"
                       "**/.run/\n# raw cost snapshots (cost.md is the rendered summary)\n**/cost/*.json\n"
                       "# raw check logs\n**/validate/logs/\n# credentials\n.env.*\n!.env.example\n"
                       "# created test data (holds test user passwords)\n**/testdata/\n.venv/\n**/.state.lock\n"
                       "__pycache__/\n")

        def git(ws, *args):
            subprocess.run(["git", "-C", str(ws), "-c", "user.name=t", "-c", "user.email=t@t", *args],
                           check=True, capture_output=True)

        def make(gitignore, tracked, force=False):
            def prepare(ws):
                subprocess.run(["git", "init", "-q", str(ws)], check=True)
                (ws / ".gitignore").write_text(gitignore)
                (ws / "features" / "f").mkdir(parents=True)
                (ws / "features" / "f" / tracked).write_text("{}\n")
                git(ws, "add", *(["-f"] if force else []), ".")
                git(ws, "commit", "-q", "-m", "i")
            return prepare

        commands = "  build: scripts/build.sh\n"
        with self.subTest("a) ignored, shared state tracked"):
            rc, out = self._doctor_workspace(commands, prepare=make(new_example, "state.json"))
            self.assertIn("ok   [w] local files ignored", out)
            self.assertFalse([l for l in out if l.startswith("FAIL [w]") and "local file" in l], out)
        with self.subTest("b) old example does not ignore"):
            rc, out = self._doctor_workspace(commands, prepare=make(old_example, "state.json"))
            self.assertEqual(1, rc)
            fails = [l for l in out if l.startswith("FAIL [w] .gitignore does not ignore local files")]
            self.assertEqual(1, len(fails), out)
            self.assertIn("features/f/state.local.json", fails[0])
            self.assertIn("flowy workspace update w", " ".join(out))
            self.assertNotIn("ok   [w] local files ignored", out)
        with self.subTest("c) tracked local file"):
            rc, out = self._doctor_workspace(commands, prepare=make(new_example, "state.local.json", force=True))
            self.assertEqual(1, rc)
            fails = [l for l in out if l.startswith("FAIL [w] local file tracked: features/f/state.local.json")]
            self.assertEqual(1, len(fails), out)
            self.assertIn("git rm --cached features/f/state.local.json", " ".join(out))

    def test_bad_local_file_fails_doctor(self):
        commands = "  build: scripts/build.sh\n"
        rc, out = self._doctor_workspace(commands, local_yaml="repo: {repo}\nother: 1\n")
        fails = [l for l in out if l.startswith("FAIL [w] ")]
        self.assertEqual(1, len([l for l in fails if "flowy.local.yaml" in l]), out)
        self.assertNotEqual(rc, 0)
        rc, out = self._doctor_workspace(commands, local_yaml="repo: {tmp}/missing\n")
        self.assertNotEqual(rc, 0)
        self.assertTrue([l for l in out if l.startswith("FAIL [w] repo ") and l.split("repo ", 1)[1].startswith("/")
                         and l.split("repo ", 1)[1].split()[0].endswith("/missing")], out)
        rc, out = self._doctor_workspace(commands, local_yaml="repo: {repo}\n", ws_repo="{tmp}/missing")
        self.assertTrue([l for l in out if l.startswith("ok   [w] repo ") and l.split("repo ", 1)[1].endswith("/svc")], out)
        self.assertIn("ok   [w] workspace commands: 1 checked", out)

    # AC-5
    def test_doctor_workspace_commands(self):
        _, out = self._doctor_workspace("  build: scripts/build.sh\n  unit: {pkgs: 'ls {pkgs}'}\n")
        self.assertIn("ok   [w] workspace commands: 2 checked", out)
        self.assertFalse([l for l in out if l.startswith("FAIL [w] commands.")], out)
        _, out = self._doctor_workspace("  build: \"sh -c 'make && make test'\"\n  lint: scripts/build.sh\n")
        fails = [l for l in out if l.startswith("FAIL [w] commands.")]
        self.assertEqual(len(fails), 1, out)
        self.assertIn("commands.build", fails[0])
        self.assertIn("use a tracked script (e.g. scripts/build.sh) and put its path in flowy.yaml", fails[0])
        self.assertFalse([l for l in out if "workspace commands:" in l and l.startswith("ok")], out)
        rc, out = self._doctor_workspace("  build: scripts/missing.sh\n")
        self.assertNotEqual(rc, 0)
        self.assertTrue([l for l in out if l.startswith("FAIL [w] commands.build")], out)
        rc, out = self._doctor_workspace("  build: ''\n")
        self.assertTrue([l for l in out if l.startswith("note ") and "build" in l and "no command" in l], out)
        self.assertFalse([l for l in out if l.startswith("FAIL [w] commands.")], out)

    def test_doctor_invalid_fallback_model(self):
        commands = "  build: scripts/build.sh\n"
        rc, out = self._doctor_workspace(commands, "review: {revmux: {fallback_model: codex/gpt}}\n")
        fails = [l for l in out if l.startswith("FAIL") and "review.revmux.fallback_model" in l]
        self.assertEqual(len(fails), 1, out)
        self.assertNotEqual(rc, 0)
        for value in ("none", "auto", "claude/sonnet:high"):
            with self.subTest(value=value):
                _, out = self._doctor_workspace(commands, "review: {revmux: {fallback_model: %s}}\n" % value)
                self.assertFalse([l for l in out if l.startswith("FAIL") and "fallback_model" in l], out)

    def test_doctor_reports_unknown_and_invalid_settings(self):
        commands = "  build: scripts/build.sh\n"
        rc, out = self._doctor_workspace(
            commands, "cleanup: {atuo: true, disposable: [x]}\nplanning: {rounds: {low: 0}}\n",
            "foo: 1\ncleanup: {auto: maybe}\nruntime: harness\n")
        fails = [l for l in out if l.startswith("FAIL")]
        self.assertTrue([l for l in fails if "foo" in l], out)
        bad = [l for l in fails if "cleanup.auto" in l]
        self.assertEqual(1, len(bad), out)
        self.assertIn("true | false", bad[0])
        self.assertTrue([l for l in fails if "[w]" in l and "cleanup.atuo" in l], out)
        self.assertFalse([l for l in out if "disposable" in l or "rounds" in l], out)
        self.assertFalse([l for l in fails if "runtime agterm" in l], "the global runtime is harness")
        self.assertNotEqual(0, rc)

        # a clean global file and workspace: the settings checks pass
        rc, out = self._doctor_workspace(commands, "cleanup: {disposable: [x]}\n", "cleanup: {interval_minutes: 5}\n")
        self.assertFalse([l for l in out if l.startswith("FAIL") and ("cleanup" in l or "global settings" in l)], out)
        self.assertTrue([l for l in out if l.startswith("ok") and "global settings" in l], out)
        # a missing global file passes
        _, out = self._doctor_workspace(commands)
        self.assertTrue([l for l in out if l.startswith("ok") and "global settings" in l], out)
        self.assertFalse([l for l in out if l.startswith("FAIL") and "global settings" in l], out)

        # an unreadable global file fails, naming it
        rc, out = self._doctor_workspace(commands, "", "cleanup: [\n")
        self.assertTrue([l for l in out if l.startswith("FAIL") and "config.yaml" in l], out)
        self.assertNotEqual(0, rc)

        # the runtime check reads the effective value: a global `agterm` needs agterm in this shell
        _, out = self._doctor_workspace(commands, "", "runtime: agterm\n")
        self.assertTrue([l for l in out if l.startswith("FAIL") and "runtime agterm" in l], out)

        # the design section: a valid one passes, an invalid one fails naming each key
        design = ("design:\n  reference: {html: d.html}\n  size: 100x80\n  screens:\n"
                  "    work: {reference: {select: '#a'}, app: 'scripts/cap.sh {out}'}\n")
        rc, out = self._doctor_workspace(commands, design)
        self.assertIn("ok   [w] design: 1 screens", out)
        self.assertFalse([l for l in out if l.startswith("FAIL") and "design" in l], out)
        bad = ("design:\n  reference: {html: d.html}\n  size: 100x80\n  max_score: 2\n  screens:\n"
               "    work: {reference: {select: '#a'}}\n")
        rc, out = self._doctor_workspace(commands, bad)
        fails = [l for l in out if l.startswith("FAIL")]
        self.assertEqual(1, len([l for l in fails if l.startswith("FAIL [w] design.screens.work.app")]), out)
        self.assertEqual(1, len([l for l in fails if l.startswith("FAIL [w] design.max_score")]), out)
        self.assertFalse([l for l in out if l.startswith("ok") and "design:" in l], out)
        self.assertNotEqual(0, rc)
        # no design section: no design line
        _, out = self._doctor_workspace(commands)
        self.assertFalse([l for l in out if "design" in l], out)


class SetupTest(unittest.TestCase):
    """AC-5: the doctor note for a workspace without a json unit command."""

    _load = FlowySetupTest._load
    _doctor_workspace = FlowySetupTest._doctor_workspace

    def test_doctor_commands_without_json(self):
        _, out = self._doctor_workspace("  build: scripts/build.sh\n  unit: {pkgs: 'ls {pkgs}'}\n")
        self.assertTrue(any("red is not run" in l and not l.startswith(("FAIL", "WARN")) for l in out), out)
        _, out = self._doctor_workspace("  build: scripts/build.sh\n  unit: {pkgs: 'ls {pkgs}', json: 'ls {pkgs}'}\n")
        self.assertFalse(any("red is not run" in l for l in out), out)


@unittest.skipUnless(shutil.which("yq") and shutil.which("git"), "needs yq and git")
class PathWorkspaceTest(unittest.TestCase):
    """AC-5, AC-6: a workspace registered by `workspaces/<entry>.path`, without a symlink."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = pathlib.Path(tmp.name).resolve()
        self.fhome = self.base / "fhome"
        copy_tree(BIN, self.fhome / "bin")
        self.wsroot = self.fhome / "workspaces"
        self.wsroot.mkdir()
        self.home = self.base / "home"
        self.home.mkdir()
        self.stubs = self.base / "stubs"
        self.stubs.mkdir()
        self.env = make_env(self.stubs, self.home)
        self.env.pop("FLOWY_HOME", None)
        self.settings = self.home / ".claude" / "settings.json"

    def repo(self, name):
        path = self.base / "repos" / name
        path.mkdir(parents=True)
        subprocess.run(["git", "init", "-q", str(path)], check=True)
        return path

    def folder(self, where, repo):
        where.mkdir(parents=True, exist_ok=True)
        (where / "flowy.yaml").write_text(f"repo: {repo}\n", encoding="utf-8")
        (where / "features").mkdir(exist_ok=True)
        return where

    def flowy(self, *args, **extra):
        env = dict(self.env, **extra)
        r = subprocess.run([str(self.fhome / "bin" / "flowy"), *args], env=env, cwd=self.base,
                           capture_output=True, text=True, timeout=120)
        return r.returncode, r.stdout, r.stderr

    def snapshot(self):
        listing = sorted(p.name for p in self.wsroot.iterdir())
        settings = self.settings.read_text() if self.settings.exists() else None
        return listing, settings

    def test_workspace_add_by_path(self):
        target = self.folder(self.base / "outside" / "svc", self.repo("svc"))
        code, out, err = self.flowy("workspace", "add", "--path", str(target), "--yes")
        self.assertEqual(0, code, out + err)
        pointer = self.wsroot / "svc.path"
        self.assertTrue(pointer.is_file())
        self.assertEqual(str(target), pointer.read_text().strip())
        self.assertFalse((self.wsroot / "svc").exists() or (self.wsroot / "svc").is_symlink())
        code, out, err = self.flowy("ws", "dir", FLOWY_WS="svc")
        self.assertEqual(0, code, err)
        self.assertEqual(target, pathlib.Path(out.strip()).resolve())
        dirs = json.loads(self.settings.read_text())["permissions"]["additionalDirectories"]
        self.assertIn(str(target), dirs)
        self.assertNotIn(str(target.parent), dirs)

    def test_workspace_add_path_refusals(self):
        existing = self.folder(self.wsroot / "taken", self.repo("taken"))
        self.assertTrue(existing.is_dir())
        good = self.folder(self.base / "outside" / "good", self.repo("good"))
        code, out, err = self.flowy("workspace", "add", "--path", str(good), "--yes")
        self.assertEqual(0, code, out + err)
        before = self.snapshot()
        no_yaml = self.base / "outside" / "bare"
        no_yaml.mkdir()
        same_name = self.folder(self.base / "elsewhere" / "taken", self.repo("other"))
        same_repo = self.folder(self.base / "outside" / "twin", self.base / "repos" / "good")
        cases = {"missing dir": self.base / "outside" / "nope", "no flowy.yaml": no_yaml,
                 "dir registered": good, "name taken": same_name, "repo has a workspace": same_repo}
        for label, path in cases.items():
            with self.subTest(label):
                code, out, err = self.flowy("workspace", "add", "--path", str(path), "--yes")
                self.assertNotEqual(0, code, out)
                self.assertTrue(err.strip(), label)
                self.assertEqual(before, self.snapshot())

    def test_doctor_reports_broken_entry(self):
        self.folder(self.wsroot / "fine", self.repo("fine"))
        gone = self.base / "outside" / "gone"
        (self.wsroot / "gone.path").write_text(f"{gone}\n")
        code, out, err = self.flowy("doctor")
        self.assertNotEqual(0, code)
        self.assertTrue([l for l in out.splitlines() if l.startswith("FAIL") and "gone" in l], out)
        code, out, err = self.flowy("list")
        self.assertEqual(0, code, err)
        lines = {l.split()[0]: l for l in out.splitlines() if l.strip()}
        self.assertIn("broken", lines.get("gone", ""), out)
        self.assertIn("fine", lines)
        self.assertNotIn("broken", lines["fine"])


class PathWorkspaceFixTest(PathWorkspaceTest):
    """Review fixes of `workspace add --path`: YAML types, repo identity, settings failures, refusal reasons."""

    def add(self, path, *extra):
        return self.flowy("workspace", "add", "--path", str(path), "--yes", *extra)

    def test_refusals_name_their_reason(self):
        self.folder(self.wsroot / "taken", self.repo("taken"))
        good = self.folder(self.base / "outside" / "good", self.repo("good"))
        self.assertEqual(0, self.add(good)[0])
        no_yaml = self.base / "outside" / "bare"
        no_yaml.mkdir()
        cases = [("is not a directory", self.base / "outside" / "nope"), ("not found", no_yaml),
                 ("already registered", good),
                 ("already taken", self.folder(self.base / "elsewhere" / "taken", self.repo("other"))),
                 ("already has the workspace", self.folder(self.base / "outside" / "twin", self.base / "repos" / "good"))]
        for fragment, path in cases:
            with self.subTest(fragment):
                before = self.snapshot()
                code, out, err = self.add(path)
                self.assertNotEqual(0, code)
                self.assertIn(fragment, err)
                self.assertEqual(before, self.snapshot())

    def test_string_null_name_is_a_name_not_absent(self):
        owner = self.folder(self.base / "outside" / "owner", self.repo("owner"))
        (owner / "flowy.yaml").write_text('name: "null"\nrepo: ' + str(self.base / "repos" / "owner") + "\n")
        self.assertEqual(0, self.add(owner)[0])
        other = self.folder(self.base / "outside" / "svc", self.repo("svc"))
        (other / "flowy.yaml").write_text('name: "null"\nrepo: ' + str(self.base / "repos" / "svc") + "\n")
        before = self.snapshot()
        code, out, err = self.add(other)
        self.assertNotEqual(0, code)
        self.assertIn("taken", err)
        self.assertEqual(before, self.snapshot())

    def test_untyped_names_are_refused(self):
        for text in ("name: null\n", "name: true\n", "name: 5\n", 'name: ""\n'):
            with self.subTest(text):
                where = self.base / "outside" / "typed"
                where.mkdir(parents=True, exist_ok=True)
                (where / "flowy.yaml").write_text(text)
                before = self.snapshot()
                code, out, err = self.add(where)
                self.assertNotEqual(0, code)
                self.assertIn("invalid name", err)
                self.assertEqual(before, self.snapshot())

    def test_linked_worktree_of_a_registered_repo_is_refused(self):
        main = self.repo("main")
        subprocess.run(["git", "-C", str(main), "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q",
                        "--allow-empty", "-m", "i"], check=True)
        linked = self.base / "linked"
        subprocess.run(["git", "-C", str(main), "worktree", "add", "-q", "-b", "b", str(linked)], check=True)
        self.assertEqual(0, self.add(self.folder(self.base / "outside" / "a", main))[0])
        before = self.snapshot()
        code, out, err = self.add(self.folder(self.base / "outside" / "b", linked))
        self.assertNotEqual(0, code)
        self.assertIn("already has the workspace", err)
        self.assertEqual(before, self.snapshot())

    def test_unusable_settings_leave_no_pointer(self):
        self.settings.parent.mkdir(parents=True)
        self.settings.write_text("{not json")
        target = self.folder(self.base / "outside" / "svc", self.repo("svc"))
        code, out, err = self.add(target)
        self.assertNotEqual(0, code)
        self.assertFalse((self.wsroot / "svc.path").exists())
        self.assertEqual("{not json", self.settings.read_text())
        self.settings.write_text("{}")
        self.assertEqual(0, self.add(target)[0])  # a retry is not blocked

    def test_path_that_cannot_round_trip_is_refused(self):
        target = self.folder(self.base / "outside" / "team ", self.repo("team"))
        before = self.snapshot()
        code, out, err = self.add(target)
        self.assertNotEqual(0, code)
        self.assertEqual(before, self.snapshot())


if __name__ == "__main__":
    unittest.main()
