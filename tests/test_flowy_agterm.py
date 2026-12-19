"""No live terminal or agent accounts required."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests.helpers import ROOT, BIN, stub_bin, write

sys.path.insert(0, str(BIN))
import flowy_agterm as integration


class Agterm(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.bundle = stub_bin(self.home / "fake app", [
            f"agterm-{p}-status.sh" for p in ("codex", "claude", "agy", "agent")])
        self.log = self.home / "calls"
        self.env = dict(HOME=str(self.home), PATH=f"{self.home}:/usr/bin:/bin",
                        AGTERM_ENABLED="1", AGTERM_SESSION_ID="own", AGTERM_PANE_ID="pane",
                        AGTERM_SOCKET="my socket", FLOWY_RUNTIME="agterm", LOG=str(self.log))
        write(self.home, "agtermctl", """#!/bin/sh
echo "$@" >> "$LOG"
case "$1 $2" in
  'msg read') exit 124 ;;
  'session status') exit 1 ;;
esac
""").chmod(0o755)
        for setting in (patch.object(integration, "BUNDLE", self.bundle), patch.dict(os.environ, self.env, clear=True)):
            setting.start()
            self.addCleanup(setting.stop)

    def test_preview_install_repeat(self):
        alt = self.home / "backup"
        accounts = {"claude": ["default"], "agy": ["default"], "codex": ["default", str(alt)]}
        config = write(self.home, ".claude/settings.json", '{"hooks":{"Stop":[{"hooks":[{"command":"custom"}]}]}}')
        write(alt, "config.toml", '# preserve\nmodel = "example"\n')
        write(self.home, "opencode", "#!/bin/sh\necho 'opencode v2.5.1'\n").chmod(0o755)
        write(self.bundle, "opencode/agterm-v2/tui.js", "// agterm-opencode-v2-status-plugin")
        def install(apply):
            lines, failed = integration.integration(ROOT, self.home, accounts, apply=apply)
            self.assertFalse(failed, lines)
            return lines
        self.assertIn("missing", str(install(False)))
        self.assertFalse((alt / "skills").exists())
        self.assertFalse((self.home / ".gemini").exists())
        self.assertFalse((self.home / ".config").exists())
        install(True)
        self.assertIn("custom", config.read_text())
        self.assertTrue((alt / "config.toml").read_text().startswith("# preserve"))
        self.assertIn("PreInvocation", json.loads((self.home / ".gemini/config/hooks.json").read_text())["agterm-status"])
        self.assertTrue((self.home / ".agents/skills/flowy-agterm/SKILL.md").is_file())
        self.assertTrue((self.home / ".config/opencode/plugins/agterm-v2/tui.js").is_file())
        before = {p: p.stat().st_mtime_ns for p in self.home.rglob("*")}
        self.assertNotIn("missing", str(install(True)))
        self.assertEqual(before, {p: p.stat().st_mtime_ns for p in self.home.rglob("*")})

    def test_preserve_conflicts(self):
        for name, value in [(".gemini/config/hooks.json", '{"agterm-status":{"Stop":[]}}'),
                            (".codex/config.toml", "invalid toml"),
                            (".claude/settings.json", '{"disableAllHooks":true}')]:
            path = write(self.home, name, value)
            _, failed = integration.integration(ROOT, self.home, {p: ["default"] for p in integration.EVENTS}, apply=True)
            self.assertTrue(failed)
            self.assertEqual(path.read_text(), value)

    def test_wait_timeout_and_reports(self):
        for flags in ([], ["--all"]):
            result = subprocess.run([BIN / "flowy-msg", "read", *flags], capture_output=True)
            self.assertEqual((result.returncode, result.stdout), (124, b""), result.stderr)
            start, read, end = self.log.read_text().splitlines()
            self.assertIn("active --target own --pane-id pane --socket my socket", start)
            self.assertIn("msg read", read)
            self.assertIn("active --blink", end)
            self.log.unlink()
        for kind, expected in (("question", "blocked"), ("done", "completed --auto-reset")):
            subprocess.run([BIN / "flowy-msg", "send", "peer", f"EVENT t1-a2-{kind}-123456abcdef"], check=True)
            self.assertIn("session status " + expected, self.log.read_text())

    def test_no_session_no_status(self):
        del os.environ["AGTERM_SESSION_ID"]
        subprocess.run([BIN / "flowy-status", "blocked"], check=True)
        self.assertFalse(self.log.exists())

    def test_launch_exit_code_and_cleanup(self):
        os.environ["FLOWY_TASK_DIR"] = str(self.home)
        result = subprocess.run([BIN / "flowy-spawn", "--dry-run", "--name", "test", "--step", "check",
                                 "--cwd", str(self.home), "--exec", "exec /bin/sh -c 'exit 9'"],
                                capture_output=True, check=True)
        run = subprocess.run(["zsh", "-f"], input=result.stdout, capture_output=True)
        self.assertEqual(run.returncode, 9, run.stderr)
        start, end = self.log.read_text().splitlines()
        self.assertIn("active --blink", start)
        self.assertIn("status idle", end)
