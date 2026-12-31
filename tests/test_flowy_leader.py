"""Team-leader scripts run as processes against a temp flowy home and fake `agtermctl` and `gh`: no agterm, no
network. The interaction covered: argv to agtermctl, `flowy ws` of the checkout, the files in the leader folder."""
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.helpers import copy_tree, ROOT, write

AGTERMCTL = """#!/usr/bin/env python3
import json, os, sys
home = os.environ["FAKE_HOME"]
with open(home + "/calls.jsonl", "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
made = home + "/session"
if sys.argv[1:3] == ["session", "new"]:
    open(made, "w").write(sys.argv[sys.argv.index("--name") + 1])
elif sys.argv[1] == "tree":
    nodes = [{"id": "NEW", "name": open(made).read(), "foreground": ["claude"], "status": "active",
              "realized": True}] if os.path.exists(made) else []
    print(json.dumps({"sessions": nodes}))
elif sys.argv[1:3] == ["msg", "read"]:
    print("1 from X\\nMERGED: url")
"""
GH = """#!/bin/sh
echo '[{"number":5,"title":"t","baseRefName":"trunk","headRefOid":"1234567890","mergeable":"MERGEABLE","isDraft":false,"statusCheckRollup":[{"name":"ci","conclusion":"SUCCESS"}]}]'
"""


class LeaderScriptsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = pathlib.Path(tempfile.mkdtemp()).resolve()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "flowy"
        for part in ("bin", "skills/flowy-feature/forms"):
            copy_tree(ROOT / part, self.home / part)
        self.repo = self.tmp / "my repo"
        self.repo.mkdir()
        self.ws = self.home / "workspaces" / "demo"
        write(self.ws, "flowy.yaml", f"name: demo\nrepo: {self.repo}\ngit:\n  base: trunk\n")
        for name, body in (("agtermctl", AGTERMCTL), ("gh", GH)):
            write(self.tmp / "fake", name, body)
            os.chmod(self.tmp / "fake" / name, 0o755)
        self.env = dict(os.environ, PATH=f"{self.tmp / 'fake'}{os.pathsep}{os.environ['PATH']}",
                        HOME=str(self.tmp), XDG_CONFIG_HOME=str(self.tmp / "cfg"), FAKE_HOME=str(self.tmp),
                        FLOWY_WS="demo", FLOWY_LEADER_WAIT="0", AGTERM_SOCKET="sock",
                        AGTERM_WORKSPACE_ID="W", AGTERM_SESSION_ID="LEAD", AGTERM_PANE_ID="left")

    def script(self, name, *args):
        return subprocess.run([sys.executable, str(self.home / "bin" / name), *args], env=self.env, cwd=self.repo,
                              capture_output=True, text=True, timeout=60)

    def calls(self):
        return [json.loads(line) for line in (self.tmp / "calls.jsonl").read_text().splitlines()]

    def test_start_feature_session(self):
        out = self.script("flowy-leader-start.py", "feature", "--milestone", "m3", "42")
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(json.loads(out.stdout), {"id": "NEW", "cmd": "claude", "status": "active"})
        brief = self.ws / "leader" / "m3" / ".run" / "brief-42.md"
        self.assertIn("--to LEAD:left", brief.read_text())
        new = next(c for c in self.calls() if c[:2] == ["session", "new"])
        flags = dict(zip(new[2:], new[3:]))
        self.assertEqual((flags["--name"], flags["--cwd"], flags["--workspace"]), ("m3-42", str(self.repo), "W"))
        self.assertIn("--no-select", new)
        shell, flag, inner = shlex.split(flags["--command"])
        self.assertEqual((shell, flag, inner), ("zsh", "-lc", f'claude "$(cat {shlex.quote(str(brief))})"'))

    def test_watch_once_reports_then_stays_silent(self):
        first = self.script("flowy-leader-watch.py", "--milestone", "m3", "--once")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertEqual(first.stdout.splitlines(),
                         ["PR #5 (trunk) t: green 1234567", "MAIL 1 from X MERGED: url"])
        second = self.script("flowy-leader-watch.py", "--milestone", "m3", "--once")
        self.assertEqual(second.stdout.splitlines(), ["MAIL 1 from X MERGED: url"])
        self.assertTrue((self.ws / "leader" / "m3" / ".run" / "seen.json").is_file())


if __name__ == "__main__":
    unittest.main()
