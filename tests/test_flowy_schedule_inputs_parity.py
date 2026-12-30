"""`flowy_schedule_inputs` answers `flowy ws <key>` and `flowy runtime` in-process (ADR 0025 rule: one real-boundary
check per behavior). This is that check: for each config and key the in-process answer equals what the `flowy`
script prints, exit code and stderr included."""
import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

from tests.helpers import BIN

ASK = """
import json, sys
sys.path.insert(0, sys.argv[1])
import flowy_schedule_inputs as m
r = m._flowy(sys.argv[2], *sys.argv[3:])
print(json.dumps([r.returncode, r.stdout, r.stderr]))
"""

CONFIGS = {
    "empty": "repo: /tmp/none\n",
    "tick": "repo: /tmp/none\nengine: tick\nplanning:\n  max_parallel_tasks: 3\ntick:\n  max_fixes: 5\n  companion_layout: tui\n  ci: false\n",
    "legacy": "repo: /tmp/none\nplanning:\n  runner: tick\n",
    "bad engine": "repo: /tmp/none\nengine: nope\n",
    "bad cap": "repo: /tmp/none\nplanning:\n  max_parallel_tasks: zero\n",
    "runtime harness": "repo: /tmp/none\nruntime: harness\n",
    "runtime agterm": "repo: /tmp/none\nruntime: agterm\n",
    "runtime bad": "repo: /tmp/none\nruntime: sideways\n",
    "unparsable": "repo: [unclosed\n",
}
KEYS = ("engine", "planning.max_parallel_tasks", "tick.max_fixes", "tick.companion_layout", "tick.ci", "runtime")
ENVS = {"outside": {}, "inside": {"AGTERM_ENABLED": "1"}, "forced": {"FLOWY_RUNTIME": "agterm", "AGTERM_ENABLED": "1"},
        "forced bad": {"FLOWY_RUNTIME": "x"}}


class ParityTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls.root = pathlib.Path(tmp.name).resolve()
        shutil.copytree(BIN, cls.root / "flowy" / "bin", ignore=shutil.ignore_patterns("__pycache__"))
        tools = cls.root / "tools"
        tools.mkdir()
        agterm = tools / "agtermctl"
        agterm.write_text("#!/bin/sh\n")
        agterm.chmod(agterm.stat().st_mode | stat.S_IXUSR)
        cls.tools = tools
        cls.bin = cls.root / "flowy" / "bin"
        cls.path = os.pathsep.join(d for d in os.environ["PATH"].split(os.pathsep))

    def feature(self, name, text):
        ws = self.root / "flowy" / "workspaces" / name.replace(" ", "-")
        (ws / "features" / "f").mkdir(parents=True, exist_ok=True)
        (ws / "flowy.yaml").write_text(text)
        return ws / "features" / "f", ws.name

    def env(self, extra, with_tool, ws):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("FLOWY", "AGTERM"))}
        env["PATH"] = (str(self.tools) + os.pathsep if with_tool else "") + self.path
        env["XDG_CONFIG_HOME"] = str(self.root / "xdg")
        env["FLOWY_WS"] = ws
        env.update(extra)
        return env

    def test_in_process_answers_equal_the_flowy_script(self):
        for name, text in CONFIGS.items():
            fdir, ws = self.feature(name, text)
            for env_name, extra in ENVS.items():
                for key in KEYS:
                    if env_name != "outside" and key != "runtime":
                        continue  # the environment only matters to `runtime`
                    args = ("runtime",) if key == "runtime" else ("ws", key)
                    with self.subTest(config=name, env=env_name, key=key):
                        env = self.env(extra, "AGTERM_ENABLED" in extra, ws)
                        script = subprocess.run([str(self.bin / "flowy"), *args], capture_output=True, text=True,
                                                env=env)
                        # FLOWY_WS may name another workspace: the feature's own decides
                        inside = subprocess.run([sys.executable, "-I", "-c", ASK, str(self.bin), str(fdir), *args],
                                                capture_output=True, text=True,
                                                env=env | {"FLOWY_WS": "elsewhere"})
                        self.assertEqual(inside.returncode, 0, inside.stderr)
                        code, out, err = json.loads(inside.stdout)
                        self.assertEqual((code, out), (script.returncode, script.stdout))
                        if name == "unparsable" and code:  # the script's yq reads the file first, so its text differs
                            self.assertTrue(err.strip() and script.stderr.strip())
                        else:
                            self.assertEqual(err.strip(), script.stderr.strip())

    def test_a_missing_workspace_is_answered_as_the_script_does(self):
        fdir = self.root / "flowy" / "workspaces" / "ghost" / "features" / "f"
        fdir.mkdir(parents=True)
        for args in (("ws", "engine"), ("runtime",)):
            with self.subTest(args):
                env = self.env({}, False, "ghost")
                script = subprocess.run([str(self.bin / "flowy"), *args], capture_output=True, text=True, env=env)
                inside = subprocess.run([sys.executable, "-I", "-c", ASK, str(self.bin), str(fdir), *args],
                                        capture_output=True, text=True, env=env)
                code, out, err = json.loads(inside.stdout)
                self.assertEqual((code, out, err), (script.returncode, script.stdout, script.stderr))


if __name__ == "__main__":
    unittest.main()
