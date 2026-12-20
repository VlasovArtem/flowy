"""Unit tests for bin/flowy-automation: config validation, the log and the `flowy automation` dispatch."""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.helpers import BIN, ROOT

HAS_YQ = shutil.which("yq") is not None
SYSTEM_PATH = "/usr/bin:/bin"

LOADER = (
    "import importlib.util, sys\n"
    "from importlib.machinery import SourceFileLoader\n"
    "l = SourceFileLoader('flowy_automation', sys.argv[1])\n"
    "s = importlib.util.spec_from_loader('flowy_automation', l)\n"
    "m = importlib.util.module_from_spec(s)\n"
    "l.exec_module(m)\n"
)


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = pathlib.Path(self._tmp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.fh = self.base / "flowy"
        shutil.copytree(BIN, self.fh / "bin", ignore=shutil.ignore_patterns("__pycache__"))
        self.ws_dir = self.fh / "workspaces" / "demo"
        self.ws_dir.mkdir(parents=True)
        self.auto_dir = self.ws_dir / "automation"
        self.script = self.fh / "bin" / "flowy-automation"
        self.outside = self.base / "outside"  # not a git repo
        self.outside.mkdir()
        stubs = self.base / "stubs"
        stubs.mkdir()
        for tool in ("yq", "python3", "git"):
            found = shutil.which(tool)
            if found:
                (stubs / tool).symlink_to(found)
        self.env = {"PATH": f"{stubs}:{SYSTEM_PATH}", "HOME": str(self.home)}

    def write_yaml(self, text):
        (self.ws_dir / "flowy.yaml").write_text(f"repo: {self.base / 'repo'}\n{text}")

    def run_auto(self, *args, env=None):
        e = dict(self.env)
        e.update(env or {})
        return subprocess.run(
            [str(self.script), *args], cwd=self.outside, env=e, capture_output=True, text=True, timeout=60
        )


class LogTests(Base):
    def test_concurrent_append(self):
        self.auto_dir.mkdir()
        code = (
            LOADER
            + "for i in range(50):\n"
            + "    m.append_log(sys.argv[2], {'proc': sys.argv[3], 'n': i, 'pad': 'x' * 300})\n"
        )
        procs = [
            subprocess.Popen(
                [sys.executable, "-I", "-c", code, str(self.script), str(self.auto_dir), str(p)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            for p in range(20)
        ]
        for p in procs:
            _, err = p.communicate(timeout=120)
            self.assertEqual(p.returncode, 0, err)
        lines = (self.auto_dir / "log.jsonl").read_text().split("\n")
        self.assertEqual(lines[-1], "")
        lines = lines[:-1]
        self.assertEqual(len(lines), 1000)
        seen = set()
        for line in lines:
            entry = json.loads(line)
            seen.add((entry["proc"], entry["n"]))
        self.assertEqual(len(seen), 1000)

    def test_append_uses_flock_file(self):
        self.auto_dir.mkdir()
        code = LOADER + "m.append_log(sys.argv[2], {'event': 'hello', 'n': 1})\n"
        r = subprocess.run(
            [sys.executable, "-I", "-c", code, str(self.script), str(self.auto_dir)],
            capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        raw = (self.auto_dir / "log.jsonl").read_text()
        self.assertTrue(raw.endswith("\n"))
        self.assertEqual(raw.count("\n"), 1)
        self.assertEqual(json.loads(raw), {"event": "hello", "n": 1})

    def test_append_blocks_while_lock_held(self):
        import fcntl
        import time
        self.auto_dir.mkdir()
        path = self.auto_dir / "log.jsonl"
        path.write_text("")
        code = LOADER + "m.append_log(sys.argv[2], {'event': 'late'})\n"
        with open(path, "a") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            child = subprocess.Popen(
                [sys.executable, "-I", "-c", code, str(self.script), str(self.auto_dir)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            time.sleep(1.0)
            self.assertIsNone(child.poll(), "append_log must wait for the lock")
            self.assertEqual(path.read_text(), "")
            fcntl.flock(held, fcntl.LOCK_UN)
        _, err = child.communicate(timeout=60)
        self.assertEqual(child.returncode, 0, err)
        self.assertEqual(json.loads(path.read_text()), {"event": "late"})

    @unittest.skipUnless(HAS_YQ, "yq is required")
    def test_workspace_flag_before_and_after_subcommand(self):
        self.write_yaml("")
        for args in (("--workspace", "demo", "log"), ("log", "--workspace", "demo"),
                     ("poll", "--workspace", "demo"), ("bug", "--workspace", "demo"),
                     ("log", "-n", "2", "--workspace", "demo")):
            with self.subTest(args=args):
                r = self.run_auto(*args)
                self.assertEqual(r.returncode, 0, r.stderr)

    @unittest.skipUnless(HAS_YQ, "yq is required")
    def test_log_append_then_log_shows_it(self):
        self.write_yaml("")
        entry = {"ts": "2026-01-01T00:00:00Z", "feature": "f", "issue": "1", "approach": "a", "tasks": 2, "risk": "low"}
        r = self.run_auto("--workspace", "demo", "log", "--append", json.dumps(entry))
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        r = self.run_auto("--workspace", "demo", "log")
        self.assertEqual([json.loads(x) for x in r.stdout.splitlines()], [entry])

    @unittest.skipUnless(HAS_YQ, "yq is required")
    def test_log_append_fills_ts_and_honors_env_ws(self):
        self.write_yaml("")
        r = self.run_auto("log", "--append", '{"feature": "f"}', env={"FLOWY_WS": "demo"})
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        r = self.run_auto("log", env={"FLOWY_WS": "demo"})
        rec = json.loads(r.stdout.splitlines()[0])
        self.assertEqual(rec["feature"], "f")
        self.assertRegex(rec["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    @unittest.skipUnless(HAS_YQ, "yq is required")
    def test_log_append_rejects_bad_json(self):
        self.write_yaml("")
        for bad in ("not json", "[1, 2]", '"str"', "3", "null"):
            with self.subTest(bad=bad):
                r = self.run_auto("--workspace", "demo", "log", "--append", bad)
                self.assertEqual(r.returncode, 2)
                self.assertIn("flowy-automation:", r.stderr)
        self.assertFalse((self.auto_dir / "log.jsonl").exists())

    @unittest.skipUnless(HAS_YQ, "yq is required")
    def test_log_prints_last_n(self):
        self.write_yaml("")
        r = self.run_auto("--workspace", "demo", "log")
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        self.auto_dir.mkdir()
        (self.auto_dir / "log.jsonl").write_text("".join(json.dumps({"i": i}) + "\n" for i in range(25)))
        r = self.run_auto("--workspace", "demo", "log")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout.splitlines()
        self.assertEqual(len(out), 20)
        self.assertEqual(json.loads(out[0]), {"i": 5})
        self.assertEqual(json.loads(out[-1]), {"i": 24})
        r = self.run_auto("--workspace", "demo", "log", "-n", "3")
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout.splitlines()
        self.assertEqual([json.loads(x)["i"] for x in out], [22, 23, 24])


@unittest.skipUnless(HAS_YQ, "yq is required")
class ConfigTests(Base):
    def poll(self):
        return self.run_auto("--workspace", "demo", "poll")

    def test_disabled_skips_validation(self):
        self.write_yaml("")
        r = self.poll()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.write_yaml("automation:\n  enabled: false\n  label: ''\n  max_concurrent: 0\n")
        r = self.poll()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.write_yaml("automation:\n  label: ''\n  start_timeout: nope\n")
        r = self.poll()
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_invalid_values(self):
        cases = [
            ("label: ''", "automation.label"),
            ("max_concurrent: 0", "automation.max_concurrent"),
            ("max_concurrent: -1", "automation.max_concurrent"),
            ("max_concurrent: x", "automation.max_concurrent"),
            ("start_timeout: 30x", "automation.start_timeout"),
            ("interval: -5m", "automation.interval"),
            ("start_timeout: 0m", "automation.start_timeout"),
            ("interval: 0h", "automation.interval"),
            ("start_timeout: \"30m\\n\"", "automation.start_timeout"),
        ]
        for extra, key in cases:
            with self.subTest(extra=extra):
                label = "" if key == "automation.label" else "label: auto\n  "
                body = extra if key == "automation.label" else label + extra
                self.write_yaml(f"automation:\n  enabled: true\n  {body}\n")
                r = self.poll()
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn(key, r.stderr)

    def enabled_poll_setup(self):
        """poll with an enabled config lists issues: needs github.repo and a gh that prints no issues."""
        gh = self.base / "stubs" / "gh"
        gh.write_text("#!/bin/sh\necho '[]'\n")
        gh.chmod(0o755)
        (self.base / "repo").mkdir(exist_ok=True)

    def test_valid_enabled_config(self):
        self.enabled_poll_setup()
        self.write_yaml("github:\n  repo: o/r\nautomation:\n  enabled: true\n  label: auto\n  max_concurrent: 3\n  start_timeout: 2h\n  interval: 5m\n")
        r = self.poll()
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_workspace_from_env_no_git(self):
        self.enabled_poll_setup()
        self.write_yaml("github:\n  repo: o/r\nautomation:\n  enabled: true\n  label: auto\n")
        for args, env in ((("poll",), {"FLOWY_WS": "demo"}), (("--workspace", "demo", "poll"), {})):
            r = self.run_auto(*args, env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
        code = (
            LOADER
            + "import json\n"
            + "print(json.dumps(m.load_config(__import__('pathlib').Path(sys.argv[2]))))\n"
        )
        r = subprocess.run(
            [sys.executable, "-I", "-c", code, str(self.script), str(self.ws_dir)],
            cwd=self.outside, env=self.env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        cfg = json.loads(r.stdout)
        self.assertEqual(cfg["max_concurrent"], 1)
        self.assertEqual(cfg["start_timeout"], "30m")
        self.assertEqual(cfg["label"], "auto")
        self.assertTrue(cfg["enabled"])

    def test_missing_yq_fails_clearly(self):
        self.write_yaml("automation:\n  enabled: true\n  label: auto\n")
        stubs = self.base / "noyq"
        stubs.mkdir()
        (stubs / "python3").symlink_to(shutil.which("python3"))
        r = subprocess.run(
            [str(self.script), "--workspace", "demo", "poll"], cwd=self.outside,
            env={"PATH": str(stubs), "HOME": str(self.home)}, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("yq is required", r.stderr)

    def test_unknown_workspace_fails(self):
        r = self.run_auto("--workspace", "missing", "poll")
        self.assertNotEqual(r.returncode, 0)


@unittest.skipUnless(HAS_YQ, "yq is required")
class DispatchTests(Base):
    def test_flowy_dispatches_automation(self):
        shutil.copy2(ROOT / "VERSION", self.fh / "VERSION")
        self.write_yaml("")
        env = dict(self.env)
        env["FLOWY_WS"] = "demo"
        r = subprocess.run(
            [str(self.fh / "bin" / "flowy"), "automation", "log"],
            cwd=self.outside, env=env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "")


if __name__ == "__main__":
    unittest.main()
