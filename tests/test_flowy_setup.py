import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader

from tests.helpers import BIN
from tests.test_flowy_github import make_exec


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

    def _load(self):
        loader = SourceFileLoader("flowy_setup2", str(BIN / "flowy-setup.py"))
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader("flowy_setup2", loader))
        loader.exec_module(m)
        return m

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


DOCTOR_FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE_DIR"]
tok = os.environ.get("GH_TOKEN", "")
with open(os.path.join(d, "gh.log"), "a") as f:
    f.write(json.dumps({"args": sys.argv[1:], "token": tok, "host": os.environ.get("GH_HOST", ""),
                        "repo_env": os.environ.get("GH_REPO", ""), "cwd": os.path.realpath(os.getcwd()),
                        "stdin_tty": sys.stdin.isatty()}) + "\\n")
if tok.startswith("deny"):
    print("HTTP 403 denied for token " + tok, file=sys.stderr)
    sys.exit(1)
print(json.dumps({"nameWithOwner": sys.argv[3].split("/", 1)[-1]}))
"""


@unittest.skipUnless(shutil.which("yq") and shutil.which("git"), "yq and git are required")
class DoctorGithubAccessTest(unittest.TestCase):
    """`flowy doctor` verifies GitHub repository access of each workspace that configures github.token_cmd."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = pathlib.Path(tmp.name).resolve()
        self.home = self.base / "flowyhome"
        shutil.copytree(BIN, self.home / "bin")
        for name in ("VERSION", "CHANGELOG.md"):
            if (BIN.parent / name).exists():
                shutil.copy(BIN.parent / name, self.home / name)
        (self.home / "workspaces").mkdir()
        self.fake = self.base / "fake"
        self.fake.mkdir()
        make_exec(self.base / "fakebin" / "gh", DOCTOR_FAKE_GH)
        self.unrelated = self.base / "unrelated"
        self.unrelated.mkdir()
        subprocess.run(["git", "init", "-q", str(self.unrelated)], check=True)
        subprocess.run(["git", "-C", str(self.unrelated), "remote", "add", "origin", "https://ghe.example.com/x/y.git"],
                       check=True)

    def token_script(self, name, token, exit_code=0, sleep=0):
        body = ("#!/bin/sh\n"
                f'echo x >> "{self.fake}/count-{name}"\n'
                + (f"sleep {sleep}\n" if sleep else "")
                + f"echo {token}\n" + (f"exit {exit_code}\n" if exit_code else ""))
        return str(make_exec(self.base / "tokens" / f"{name}.sh", body))

    def workspace(self, name, lines=None, raw=None):
        d = self.home / "workspaces" / name
        d.mkdir(parents=True)
        repo = self.base / "repos" / name
        repo.mkdir(parents=True)
        (d / "flowy.yaml").write_text(raw if raw is not None else "\n".join([f"repo: {repo}", *(lines or [])]) + "\n")
        (d / "features").mkdir()
        return d

    def doctor(self, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("GH_", "FLOWY_", "FAKE_", "GITHUB_"))}
        env.update({"PATH": f"{self.base / 'fakebin'}{os.pathsep}{env['PATH']}", "HOME": str(self.base),
                    "FAKE_DIR": str(self.fake)})
        env.update(extra)
        return subprocess.run([sys.executable, str(self.home / "bin" / "flowy-setup.py"), "doctor"],
                              cwd=self.unrelated, env=env, capture_output=True, text=True, timeout=120)

    def gh_calls(self):
        p = self.fake / "gh.log"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def lines(self, r, ws):
        return [l for l in r.stdout.splitlines() if f"[{ws}] github" in l]

    # AC-5
    def test_doctor_probes_only_configured_workspaces(self):
        self.workspace("wsa", ["github:", "  repo: o/a", f"  token_cmd: {self.token_script('wsa', 'tok-a')}"])
        self.workspace("wsb", ["github:", "  repo: o/b", f"  token_cmd: {self.token_script('wsb', 'tok-b')}"])
        self.workspace("wsc", ["github:", "  repo: o/c"])
        r = self.doctor(GH_HOST="ghe.example.com", GH_REPO="other/ambient", GH_TOKEN="ambient-token")
        calls = sorted(self.gh_calls(), key=lambda c: c["token"])
        self.assertEqual([c["args"] for c in calls], [["repo", "view", "github.com/o/a", "--json", "nameWithOwner"],
                                                       ["repo", "view", "github.com/o/b", "--json", "nameWithOwner"]],
                         r.stdout + r.stderr)
        self.assertEqual([c["token"] for c in calls], ["tok-a", "tok-b"])
        for c in calls:
            self.assertEqual(c["host"], "github.com")
            self.assertNotEqual(c["repo_env"], "other/ambient")
            self.assertFalse(c["stdin_tty"])
        for ws in ("wsa", "wsb"):
            self.assertEqual((self.fake / f"count-{ws}").read_text().count("x"), 1, "token command runs once")
            self.assertTrue(any(l.startswith("ok   ") for l in self.lines(r, ws)), r.stdout)
            self.assertFalse(any(l.startswith("FAIL") for l in self.lines(r, ws)), r.stdout)
        self.assertEqual(self.lines(r, "wsc"), [], "a workspace without github.token_cmd is not probed or reported")
        self.assertNotIn("tok-a", r.stdout + r.stderr)

    def test_doctor_reports_safe_access_failure(self):
        self.workspace("denied", ["github:", "  repo: o/d", f"  token_cmd: {self.token_script('denied', 'deny-secret-1')}"])
        self.workspace("tokfail", ["github:", "  repo: o/f",
                                   f"  token_cmd: {self.token_script('tokfail', 'fail-secret-2', exit_code=1)}"])
        self.workspace("good", ["github:", "  repo: o/g", f"  token_cmd: {self.token_script('good', 'tok-good')}"])
        r = self.doctor()
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 1, out)
        for ws in ("denied", "tokfail"):
            self.assertTrue(any(l.startswith("FAIL") for l in self.lines(r, ws)), out)
        self.assertTrue(any(l.startswith("ok   ") for l in self.lines(r, "good")), out)
        self.assertNotIn("deny-secret-1", out)
        self.assertNotIn("fail-secret-2", out)
        self.assertEqual([c["token"] for c in self.gh_calls() if c["token"].startswith("fail")], [],
                         "gh is not invoked when the token command fails")

    def test_doctor_token_stall_fails_within_bound(self):
        self.workspace("slow", ["github:", "  repo: o/s",
                                f"  token_cmd: {self.token_script('slow', 'late-secret', sleep=60)}"])
        start = time.monotonic()
        r = self.doctor()
        self.assertLess(time.monotonic() - start, 40)
        self.assertTrue(any(l.startswith("FAIL") for l in self.lines(r, "slow")), r.stdout)
        self.assertEqual(self.gh_calls(), [])

    def test_doctor_requires_repo_for_token_command(self):
        for label, repo_line in (("missing", None), ("space", "has space/x"), ("deep", "o/r/extra"),
                                 ("flag", "-R/x"), ("host", "ghe.example.com/o/r")):
            with self.subTest(label):
                ws = f"w{label}"
                lines = ["github:", f"  token_cmd: {self.token_script(ws, 'tok-' + label)}"]
                if repo_line:
                    lines.insert(1, f"  repo: {repo_line!r}")
                self.workspace(ws, lines)
        r = self.doctor()
        for label in ("missing", "space", "deep", "flag", "host"):
            self.assertTrue(any(l.startswith("FAIL") for l in self.lines(r, f"w{label}")), (label, r.stdout))
            self.assertFalse((self.fake / f"count-w{label}").exists(), f"{label}: token command must not run")
        self.assertEqual(self.gh_calls(), [])

    def test_doctor_malformed_github_values_fail(self):
        for label, value in (("scalar", "github: yes"), ("emptystr", 'github: ""'), ("list", "github: [a]"),
                             ("emptymap", "github: {}"), ("badcmd", "github:\n  token_cmd: 5")):
            with self.subTest(label):
                self.workspace(f"m{label}", [value])
        r = self.doctor()
        for label in ("scalar", "emptystr", "list", "emptymap", "badcmd"):
            if label == "emptymap":
                continue  # an empty mapping configures nothing
            self.assertTrue(any(l.startswith("FAIL") for l in self.lines(r, f"m{label}")), (label, r.stdout))
        self.assertEqual(self.gh_calls(), [])

    def test_doctor_rejects_repo_with_trailing_newline(self):
        self.workspace("nl", ["github:", '  repo: "o/r\\n"', f"  token_cmd: {self.token_script('nl', 'tok-nl')}"])
        r = self.doctor()
        self.assertTrue(any(l.startswith("FAIL") for l in self.lines(r, "nl")), r.stdout)
        self.assertFalse((self.fake / "count-nl").exists())
        self.assertEqual(self.gh_calls(), [])

    def test_doctor_malformed_config_is_a_configuration_error(self):
        self.workspace("broken", raw="repo: [unclosed\ngithub:\n  token_cmd: x\n")
        r = self.doctor()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertTrue(any(l.startswith("FAIL") and "[broken]" in l for l in r.stdout.splitlines()), r.stdout)
        self.assertEqual(self.gh_calls(), [])


if __name__ == "__main__":
    unittest.main()
