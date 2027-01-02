"""Tests of bin/flowy_config.py: key table, merge, validated atomic writes, migration, `flowy config` CLI."""
import contextlib
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from unittest import mock

from tests.helpers import BIN, copy_tree, write
from tests.test_extension_points import make_env

sys.path.insert(0, str(BIN))
import flowy_config  # noqa: E402

HAS_YQ = shutil.which("yq") is not None


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = pathlib.Path(self.tmp.name)
        self.xdg = self.base / "xdg"
        patcher = mock.patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.xdg)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.ws = self.base / "ws"
        self.ws.mkdir()

    def ws_yaml(self, text):
        return write(self.ws, "flowy.yaml", text)

    def global_yaml(self, text):
        return write(self.xdg, "flowy/config.yaml", text)

    def py(self, code):
        """Run `code` in a fresh process (for once-per-process behaviour); returns the CompletedProcess."""
        env = dict(os.environ, XDG_CONFIG_HOME=str(self.xdg))
        head = f"import sys; sys.path.insert(0, {str(BIN)!r}); import flowy_config as c\nfrom pathlib import Path\n"
        return subprocess.run([sys.executable, "-I", "-c", head + code], env=env, capture_output=True,
                              text=True, timeout=60)


@unittest.skipUnless(HAS_YQ, "yq is required")
class MergeTest(Base):
    def test_reviewer_budget_fallback(self):
        def caps(ws, gl, role):
            key = f"sessions.budget_usd.{role}"
            try:
                return flowy_config.effective(None, keys=[key], ws_config=ws, global_config=gl)[key]
            except flowy_config.ConfigError as e:
                return ("unknown key", str(e))
        def budget(**kw):
            return {"sessions": {"budget_usd": kw}}
        cases = [
            ("workspace reviewer", budget(reviewer=2), {}, (2, "workspace"), (2, "workspace")),
            ("own key wins", budget(reviewer=2, verifier=3), {}, (2, "workspace"), (3, "workspace")),
            ("workspace over global", budget(reviewer=2), budget(code_reviewer=5), (2, "workspace"), (2, "workspace")),
            ("global reviewer", {}, budget(reviewer=4), (4, "global"), (4, "global")),
        ]
        for name, ws, gl, code, ver in cases:
            with self.subTest(name):
                self.assertEqual(caps(ws, gl, "code_reviewer"), code)
                self.assertEqual(caps(ws, gl, "verifier"), ver)
        with self.subTest("plan_reviewer"):
            self.assertNotEqual(caps(budget(reviewer=2), {}, "plan_reviewer")[1], "workspace")
            self.assertEqual(caps(budget(reviewer=2), {}, "plan_reviewer")[0], caps({}, {}, "plan_reviewer")[0])
        with self.subTest("global own key over global reviewer"):
            self.assertEqual(caps({}, budget(reviewer=4, code_reviewer=6), "code_reviewer"), (6, "global"))

    def test_leader_keys_validate(self):
        key = "leader.required_checks"

        def refused(v, k=key):
            try:
                flowy_config.validate(k, v)
            except (flowy_config.ConfigError, KeyError) as e:
                return str(e)
            return None

        for ok in ([], ["ci", "lint"]):
            self.assertIsNone(refused(ok), ok)
            self.assertEqual(flowy_config.validate(key, ok), ok)
        for bad in ("ci", [1], [""], ["a", "a"]):
            with self.subTest(bad=bad):
                msg = refused(bad)
                self.assertIsNotNone(msg, bad)
                self.assertIn(key, msg)
        self.assertIsNone(refused(True, "leader.keep_awake"))
        self.assertIn("leader.keep_awake", refused("true", "leader.keep_awake") or "")
        self.assertIn(key, flowy_config.KEYS)
        self.assertEqual(flowy_config.parse_cli(key, "ci, lint"), ["ci", "lint"])
        self.assertEqual(flowy_config.parse_cli(key, ""), [])
        self.ws_yaml("repo: /x\n")
        eff = flowy_config.effective(self.ws, keys=[key, "leader.keep_awake"])
        self.assertEqual(eff[key], ([], "default"))
        self.assertEqual(eff["leader.keep_awake"], (True, "default"))
        self.assertEqual(flowy_config.show(["a", "b"]), "a, b")

    def test_list_round_trip_and_unicode(self):
        key = "leader.required_checks"
        for bad in ([" ci"], ["ci", "ci "]):
            with self.assertRaises(flowy_config.ConfigError):
                flowy_config.validate(key, bad)
        self.assertEqual(flowy_config.show([]), "[]")
        self.assertEqual(flowy_config.parse_cli(key, flowy_config.show([])), [])
        self.assertEqual(flowy_config.parse_cli(key, flowy_config.show(["ci", "lint"])), ["ci", "lint"])
        path = self.ws / "flowy.yaml"
        for raw, want in (("ci, lint", ["ci", "lint"]), ("ci \u2713", ["ci \u2713"]), ("[]", [])):
            flowy_config.set_value(path, key, raw)
            eff = flowy_config.effective(self.ws, keys=[key])
            self.assertEqual(eff[key], (want, "workspace"))

    def test_workspace_over_global_over_default(self):
        self.global_yaml("cleanup:\n  interval_minutes: 30\n")
        self.ws_yaml("repo: /x\n")
        key = "cleanup.interval_minutes"
        self.assertEqual(flowy_config.effective(self.ws, keys=[key])[key], (30, "global"))
        self.ws_yaml("repo: /x\ncleanup:\n  interval_minutes: 5\n")
        self.assertEqual(flowy_config.effective(self.ws, keys=[key])[key], (5, "workspace"))
        (self.xdg / "flowy" / "config.yaml").unlink()
        self.ws_yaml("repo: /x\n")
        self.assertEqual(flowy_config.effective(self.ws, keys=[key])[key], (10, "default"))
        with self.subTest("all keys by default, no global file"):
            eff = flowy_config.effective(self.ws)
            self.assertEqual(set(eff), set(flowy_config.KEYS))
            self.assertTrue(all(src == "default" for _, src in eff.values()))
            self.assertEqual(eff["engine"], ("coordinator", "default"))
            self.assertEqual(eff["board.stale_after"], ("30m", "default"))

    def test_engine_precedence_and_legacy_source(self):
        cases = (
            ("engine: tick\nplanning:\n  runner: model\n", None, ("coordinator", "workspace")),
            ("planning:\n  runner: tick\n", "engine: model\n", ("coordinator", "workspace (planning.runner)")),
            ("repo: /x\n", "engine: tick\n", ("coordinator", "global")),
            ("repo: /x\n", None, ("coordinator", "default")),
        )
        for ws_text, global_text, want in cases:
            with self.subTest(ws=ws_text, glob=global_text):
                self.ws_yaml(ws_text)
                gp = self.xdg / "flowy" / "config.yaml"
                if gp.exists():
                    gp.unlink()
                if global_text:
                    self.global_yaml(global_text)
                with contextlib.redirect_stderr(io.StringIO()):
                    got = flowy_config.effective(self.ws, keys=["engine"])["engine"]
                self.assertEqual(got, want)

    def test_engine_accepts_coordinator_and_rejects_other_values(self):
        self.assertEqual(flowy_config.KEYS["engine"].allowed, ("model", "tick", "coordinator"))
        self.assertEqual(flowy_config.KEYS["engine"].default, "coordinator")
        for value in ("model", "tick", "coordinator"):
            with self.subTest(workspace=value):
                self.ws_yaml(f"repo: /x\nengine: {value}\n")
                want = "coordinator" if value == "tick" else value
                with contextlib.redirect_stderr(io.StringIO()):
                    got = flowy_config.effective(self.ws, keys=["engine"])["engine"]
                self.assertEqual(got, (want, "workspace"))
        with self.subTest("global"):
            self.ws_yaml("repo: /x\n")
            self.global_yaml("engine: coordinator\n")
            self.assertEqual(flowy_config.effective(self.ws, keys=["engine"])["engine"], ("coordinator", "global"))
        with self.subTest("global tick"), contextlib.redirect_stderr(io.StringIO()):
            self.global_yaml("engine: tick\n")
            self.assertEqual(flowy_config.effective(self.ws, keys=["engine"])["engine"], ("coordinator", "global"))
        with self.subTest("legacy key"), contextlib.redirect_stderr(io.StringIO()):
            self.ws_yaml("planning:\n  runner: coordinator\n")
            self.assertEqual(flowy_config.effective(self.ws, keys=["engine"])["engine"][0], "coordinator")
        for bad in ("fast", "Coordinator", "coordinators", "true"):
            with self.subTest(bad=bad):
                self.ws_yaml(f"repo: /x\nengine: {bad}\n")
                with self.assertRaises(flowy_config.ConfigError) as cm:
                    flowy_config.effective(self.ws, keys=["engine"])
                self.assertIn("model, tick, coordinator", str(cm.exception))
        with self.subTest("default does not change"):
            (self.ws / "flowy.yaml").unlink()
            (self.xdg / "flowy" / "config.yaml").unlink()
            self.assertEqual(flowy_config.get("engine", self.ws), "coordinator")

    def test_legacy_warning_once_per_process(self):
        self.ws_yaml("planning:\n  runner: tick\n")
        r = self.py(f"ws = Path({str(self.ws)!r})\nprint(c.get('engine', ws)); print(c.get('engine', ws))\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.split(), ["coordinator", "coordinator"])
        lines = [ln for ln in r.stderr.splitlines() if ln.strip()]
        self.assertEqual(lines, [flowy_config.TICK_WARNING])
        with self.subTest("engine: tick"):
            self.ws_yaml("engine: tick\n")
            r = self.py(f"ws = Path({str(self.ws)!r})\nprint(c.get('engine', ws)); print(c.get('engine', ws))\n")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.split(), ["coordinator", "coordinator"])
            self.assertEqual([ln for ln in r.stderr.splitlines() if ln.strip()], [flowy_config.TICK_WARNING])

    def test_malformed_global_and_invalid_engine_raise(self):
        gp = self.global_yaml("cleanup: [\n")
        self.ws_yaml("repo: /x\n")
        with self.assertRaises(flowy_config.ConfigError) as cm:
            flowy_config.effective(self.ws, keys=["cleanup.interval_minutes"])
        self.assertIn(str(gp), str(cm.exception))
        with self.subTest("invalid legacy engine"):
            gp.unlink()
            self.ws_yaml("planning:\n  runner: fast\n")
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(flowy_config.ConfigError) as cm:
                flowy_config.effective(self.ws, keys=["engine"])
            self.assertIn("model, tick", str(cm.exception))
        with self.subTest("non-table keys are ignored"):
            self.global_yaml("foo: 1\ncleanup:\n  other: 2\n")
            self.ws_yaml("repo: /x\nbar: 2\n")
            eff = flowy_config.effective(self.ws)
            self.assertEqual(set(eff), set(flowy_config.KEYS))
            self.assertTrue(all(src == "default" for _, src in eff.values()))

    def test_get_is_per_key_and_values_are_type_strict(self):
        self.ws_yaml("planning:\n  runner: tick\ntick:\n  companion_layout: fancy\n")
        self.global_yaml('cleanup:\n  auto: "true"\n')
        r = self.py(f"ws = Path({str(self.ws)!r})\nprint(c.get('engine', ws))\n")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "coordinator"), r.stderr)
        self.assertEqual(r.stderr.strip(), flowy_config.TICK_WARNING)
        r = self.py(f"ws = Path({str(self.ws)!r})\nprint(c.get('cleanup.interval_minutes', ws))\n")
        self.assertEqual((r.returncode, r.stdout.strip(), r.stderr.strip()), (0, "10", ""))
        for key in ("cleanup.auto", "tick.companion_layout"):
            with self.subTest(key=key), contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(flowy_config.ConfigError):
                    flowy_config.get(key, self.ws)
        for key in ("new_tests_per_task", "slow_tests_per_task"):
            for raw in (("0", "-1", '"3"', "1.5", "true") if key == "new_tests_per_task" else ("0",)):
                with self.subTest(key=key, value=raw):
                    self.assertIn(f"limits.{key}", flowy_config.KEYS)
                    self.ws_yaml(f"limits:\n  {key}: {raw}\n")
                    with self.assertRaises(flowy_config.ConfigError) as cm:
                        flowy_config.get(f"limits.{key}", self.ws)
                    self.assertIn(f"limits.{key}", str(cm.exception))
        with self.subTest("limits defaults"):
            self.ws_yaml("repo: /x\n")
            self.assertIn("limits.new_tests_per_task", flowy_config.KEYS)
            self.assertIn("limits.slow_tests_per_task", flowy_config.KEYS)
            self.assertEqual(flowy_config.get("limits.new_tests_per_task", self.ws), 12)
            self.assertEqual(flowy_config.get("limits.slow_tests_per_task", self.ws), 2)
        with self.subTest("planning.approval_rounds"):
            key = "planning.approval_rounds"
            self.ws_yaml("repo: /x\n")
            self.global_yaml("")
            self.assertEqual(flowy_config.get(key, self.ws), 2)
            self.global_yaml("planning:\n  approval_rounds: 3\n")
            self.assertEqual(flowy_config.get(key, self.ws), 3)
            self.ws_yaml("planning:\n  approval_rounds: 1\n")
            self.assertEqual(flowy_config.get(key, self.ws), 1)
            for raw in ("0", '"2"'):
                self.ws_yaml(f"planning:\n  approval_rounds: {raw}\n")
                with self.assertRaises(flowy_config.ConfigError) as cm:
                    flowy_config.get(key, self.ws)
                self.assertIn(key, str(cm.exception))
            self.global_yaml('cleanup:\n  auto: "true"\n')
        with self.subTest("coordinator.pr_poll_seconds"):
            key = "coordinator.pr_poll_seconds"
            self.assertIn(key, flowy_config.KEYS)
            self.ws_yaml("repo: /x\n")
            self.global_yaml("")
            self.assertEqual(flowy_config.get(key, self.ws), 120)
            self.ws_yaml("coordinator:\n  pr_poll_seconds: 300\n")
            self.assertEqual(flowy_config.get(key, self.ws), 300)
            for raw in ("29", '"60"', "true", "1.5"):
                self.ws_yaml(f"coordinator:\n  pr_poll_seconds: {raw}\n")
                with self.assertRaises(flowy_config.ConfigError) as cm:
                    flowy_config.get(key, self.ws)
                self.assertIn(key, str(cm.exception))
            self.global_yaml('cleanup:\n  auto: "true"\n')
        with self.subTest("null is unset"):
            self.ws_yaml("tick:\n  max_fixes: null\n")
            self.assertEqual(flowy_config.get("tick.max_fixes", self.ws), 3)
        with self.subTest("CLI string is written as a bool"):
            path = self.ws_yaml("repo: /x\n")
            flowy_config.set_value(path, "cleanup.auto", "true")
            tag = subprocess.run(["yq", "-r", ".cleanup.auto | tag", str(path)], capture_output=True, text=True)
            self.assertEqual(tag.stdout.strip(), "!!bool")
            self.assertIs(flowy_config.get("cleanup.auto", self.ws), True)
        with self.subTest("tick.ci"):
            self.assertIn("tick.ci", flowy_config.KEYS)
            self.ws_yaml("repo: /x\n")
            self.global_yaml("")
            self.assertIs(flowy_config.get("tick.ci", self.ws), True)
            self.global_yaml("tick:\n  ci: false\n")
            self.assertIs(flowy_config.get("tick.ci", self.ws), False)
            self.ws_yaml("repo: /x\ntick:\n  ci: true\n")
            self.assertIs(flowy_config.get("tick.ci", self.ws), True)
            self.global_yaml("")
            for raw in ('"false"', "no-ci", "0"):
                with self.subTest("tick.ci value", value=raw):
                    self.ws_yaml(f"repo: /x\ntick:\n  ci: {raw}\n")
                    with self.assertRaises(flowy_config.ConfigError) as cm:
                        flowy_config.get("tick.ci", self.ws)
                    self.assertIn("tick.ci", str(cm.exception))
                    self.assertIn("true | false", str(cm.exception))
            with self.subTest("tick.ci invalid in the global file"):
                self.ws_yaml("repo: /x\n")
                self.global_yaml("tick:\n  ci: no-ci\n")
                with self.assertRaises(flowy_config.ConfigError) as cm:
                    flowy_config.get("tick.ci", self.ws)
                self.assertIn("tick.ci", str(cm.exception))
                self.assertIn("true | false", str(cm.exception))

    def test_every_key_is_in_the_docs_table(self):
        text = (pathlib.Path(__file__).resolve().parent.parent / "docs" / "config.md").read_text()
        section = text.split("## Global settings and `flowy config`", 1)[1].split("\n## ", 1)[0]
        keys = set()
        for line in section.splitlines():
            cells = [c.strip() for c in line.strip().strip("|").split("|")]
            if line.startswith("|") and cells and cells[0].startswith("`") and cells[0].endswith("`"):
                keys.add(cells[0].strip("`"))
        self.assertLessEqual({"limits.new_tests_per_task", "limits.slow_tests_per_task", "tick.ci"}, keys)
        self.assertEqual(keys, set(flowy_config.KEYS))


@unittest.skipUnless(HAS_YQ, "yq is required")
class WriteTest(Base):
    def test_set_validates_and_keeps_other_keys_and_comments(self):
        path = self.ws_yaml("# my workspace\nrepo: /x\n")
        before = path.read_bytes()
        with self.assertRaises(flowy_config.ConfigError) as cm:
            flowy_config.set_value(path, "cleanup.auto", "maybe")
        self.assertIn("true", str(cm.exception))
        self.assertIn("false", str(cm.exception))
        self.assertEqual(path.read_bytes(), before)
        with self.assertRaises(flowy_config.ConfigError) as cm:
            flowy_config.set_value(path, "nope", "1")
        self.assertIn("cleanup.interval_minutes", str(cm.exception))
        self.assertEqual(path.read_bytes(), before)
        flowy_config.set_value(path, "cleanup.auto", "true")
        text = path.read_text()
        self.assertIn("auto: true", text)
        self.assertIn("# my workspace", text)
        self.assertIn("repo: /x", text)
        with self.subTest("no stray temp or lock content left behind"):
            self.assertEqual({p.name for p in self.ws.iterdir()} - {"flowy.yaml.lock"}, {"flowy.yaml"})

    def test_unset_and_global_file_creation(self):
        gp = flowy_config.global_path()
        self.assertFalse(gp.exists())
        flowy_config.set_value(gp, "cleanup.interval_minutes", "15")
        self.assertTrue(gp.is_file())
        self.assertEqual(flowy_config.get("cleanup.interval_minutes", None), 15)
        before = gp.read_bytes()
        self.assertEqual(flowy_config.unset_value(gp, "tick.max_fixes"), "not set")
        self.assertEqual(gp.read_bytes(), before)
        flowy_config.unset_value(gp, "cleanup.interval_minutes")
        self.assertEqual(flowy_config.get("cleanup.interval_minutes", None), 10)

    def test_lock_timeout_and_hash_mismatch(self):
        path = self.ws_yaml("repo: /x\n")
        before = path.read_bytes()
        lock = pathlib.Path(str(path) + ".lock")
        child = subprocess.Popen(
            [sys.executable, "-c",
             "import fcntl,sys,time\nf=open(sys.argv[1],'a+')\nfcntl.flock(f,fcntl.LOCK_EX)\n"
             "print('ready',flush=True)\ntime.sleep(60)\n", str(lock)],
            stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(child.stdout.readline().strip(), "ready")
            with self.assertRaises(flowy_config.ConfigError) as cm:
                flowy_config.set_value(path, "cleanup.auto", "true", lock_timeout=0.3)
            self.assertIn(str(path), str(cm.exception))
            self.assertEqual(path.read_bytes(), before)
        finally:
            child.kill()
            child.wait()
        with self.assertRaises(flowy_config.ConfigError) as cm:
            flowy_config.set_value(path, "cleanup.auto", "true", expect_hash="0" * 64)
        self.assertIn("changed since read", str(cm.exception))
        self.assertEqual(path.read_bytes(), before)
        with self.subTest("lock free after the holder died; right hash accepted"):
            flowy_config.set_value(path, "cleanup.auto", "true", expect_hash=flowy_config.file_hash(path))
            self.assertIn("auto: true", path.read_text())
        with self.subTest("hash of an absent file"):
            self.assertEqual(flowy_config.file_hash(self.base / "absent.yaml"), "")


@unittest.skipUnless(HAS_YQ, "yq is required")
class MigrateTest(Base):
    def test_migrate_engine_cases(self):
        path = self.ws / "flowy.yaml"
        legacy = "# keep me\nrepo: /x\nplanning:\n  runner: tick\n  max_parallel_tasks: 3\n"
        write(self.ws, "flowy.yaml", legacy)
        before = path.read_bytes()
        self.assertTrue(flowy_config.migrate_engine(path, dry_run=True))
        self.assertEqual(path.read_bytes(), before)
        self.assertTrue(flowy_config.migrate_engine(path))
        text = path.read_text()
        self.assertIn("engine: coordinator", text)
        self.assertNotIn("runner", text)
        self.assertIn("max_parallel_tasks: 3", text)
        self.assertIn("# keep me", text)
        after = path.read_bytes()
        self.assertEqual(flowy_config.migrate_engine(path), "")
        self.assertEqual(path.read_bytes(), after)
        with self.subTest("both keys: engine kept"):
            write(self.ws, "flowy.yaml", "# c\nengine: model\nplanning:\n  runner: tick\n  max_parallel_tasks: 3\n")
            self.assertTrue(flowy_config.migrate_engine(path))
            text = path.read_text()
            self.assertIn("engine: model", text)
            self.assertNotIn("runner", text)
            self.assertIn("max_parallel_tasks: 3", text)
        with self.subTest("an agents role runner stays"):
            write(self.ws, "flowy.yaml", "agents:\n  runner: x\nplanning:\n  runner: tick\n")
            flowy_config.migrate_engine(path)
            text = path.read_text()
            self.assertIn("runner: x", text)
            self.assertIn("engine: coordinator", text)
        with self.subTest("engine tick is rewritten"):
            write(self.ws, "flowy.yaml", "# c\nrepo: /x\nengine: tick\n")
            self.assertIn("engine tick as coordinator", flowy_config.migrate_engine(path, dry_run=True))
            flowy_config.migrate_engine(path)
            text = path.read_text()
            self.assertIn("engine: coordinator", text)
            self.assertNotIn("tick", text)
            self.assertIn("# c", text)
        with self.subTest("engine tick with planning.runner model"):
            write(self.ws, "flowy.yaml", "engine: tick\nplanning:\n  runner: model\n  max_parallel_tasks: 3\n")
            self.assertTrue(flowy_config.migrate_engine(path))
            text = path.read_text()
            self.assertIn("engine: coordinator", text)
            self.assertNotIn("runner", text)
            self.assertIn("max_parallel_tasks: 3", text)
        with self.subTest("engine model is untouched"):
            write(self.ws, "flowy.yaml", "# c\nengine: model\n")
            before = path.read_bytes()
            self.assertEqual(flowy_config.migrate_engine(path), "")
            self.assertEqual(path.read_bytes(), before)
        with self.subTest("invalid legacy value"):
            write(self.ws, "flowy.yaml", "# c\nrepo: /x\nplanning:\n  runner: fast\n")
            before = path.read_bytes()
            with self.assertRaises(flowy_config.ConfigError) as cm:
                flowy_config.migrate_engine(path)
            self.assertIn("model, tick", str(cm.exception))
            self.assertEqual(path.read_bytes(), before)


@unittest.skipUnless(HAS_YQ, "yq is required")
class CliTest(Base):
    def setUp(self):
        super().setUp()
        self.fh = self.base / "flowy"
        self.fbin = copy_tree(BIN, self.fh / "bin")
        self.repo = self.base / "repo"
        self.repo.mkdir()
        write(self.fh, "workspaces/ws/flowy.yaml", f"# ws\nrepo: {self.repo}\n")
        write(self.fh, "workspaces/other/flowy.yaml", f"repo: {self.repo}/other\n")
        self.stubs = self.base / "stubs"
        self.stubs.mkdir()
        self.home = self.base / "home"
        self.home.mkdir()

    def flowy(self, *args, cwd=None, ws="ws"):
        extra = {"XDG_CONFIG_HOME": str(self.xdg)}
        if ws:
            extra["FLOWY_WS"] = ws
        env = make_env(self.stubs, self.home, extra)
        r = subprocess.run([str(self.fbin / "flowy"), *args], cwd=cwd or self.repo, env=env,
                           capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout, r.stderr

    def test_sessions_budget_usd_float(self):
        ws_file = self.fh / "workspaces/ws/flowy.yaml"
        code, out, err = self.flowy("config", "set", "sessions.budget_usd.coordinator", "2.5")
        self.assertEqual(code, 0, err)
        text = ws_file.read_text()
        self.assertIn("budget_usd:", text)
        self.assertRegex(text, r"(?m)^\s+coordinator: 2\.5$")  # a float, not the string "2.5"
        code, out, err = self.flowy("config", "get", "sessions.budget_usd.coordinator")
        self.assertEqual((code, out.strip()), (0, "2.5"), err)
        for bad in ("abc", "0", "-1"):
            with self.subTest(bad):
                before = ws_file.read_bytes()
                code, out, err = self.flowy("config", "set", "sessions.budget_usd.coordinator", bad)
                self.assertNotEqual(code, 0)
                self.assertIn("invalid sessions.budget_usd", err)
                self.assertEqual(ws_file.read_bytes(), before)
        with self.subTest("an unknown role"):
            before = ws_file.read_bytes()
            code, out, err = self.flowy("config", "set", "sessions.budget_usd.nope", "1")
            self.assertNotEqual(code, 0)
            self.assertIn("invalid sessions.budget_usd", err)
            self.assertEqual(ws_file.read_bytes(), before)
        with self.subTest("unset"):
            code, out, err = self.flowy("config", "unset", "sessions.budget_usd.coordinator")
            self.assertEqual(code, 0, err)
            self.assertNotRegex(ws_file.read_text(), r"(?m)^\s+coordinator: 2\.5$")

    def test_budget_keys_listed_and_roles_checked(self):
        self.flowy("config", "set", "sessions.budget_usd.coordinator", "2.5")
        code, out, err = self.flowy("config", "list")
        self.assertEqual(code, 0, err)
        self.assertRegex(out, r"(?m)^sessions\.budget_usd\.coordinator\s+2\.5\s+workspace")
        code, out, err = self.flowy("config", "list", "--json")
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["keys"]["sessions.budget_usd.coordinator"]["value"], 2.5)
        for cmd in (("get",), ("unset",)):
            with self.subTest(cmd):
                code, out, err = self.flowy("config", *cmd, "sessions.budget_usd.nope")
                self.assertNotEqual(code, 0)
                self.assertIn("invalid sessions.budget_usd.nope", err)
        code, out, err = self.flowy("config", "get", "sessions.budget_usd.implementer")
        self.assertEqual((code, out.strip()), (0, ""), err)  # unset prints nothing

    def test_config_cli_list_get_set_errors(self):
        code, out, err = self.flowy("config", "list")
        self.assertEqual(code, 0, err)
        for key, spec in flowy_config.KEYS.items():
            line = next((ln for ln in out.splitlines() if ln.split() and ln.split()[0] == key), None)
            self.assertIsNotNone(line, f"{key} missing in:\n{out}")
            self.assertIn("default", line)
        code, out, err = self.flowy("config", "get", "cleanup.interval_minutes")
        self.assertEqual((code, out.strip()), (0, "10"), err)
        code, out, err = self.flowy("config", "set", "--global", "cleanup.auto", "true")
        self.assertEqual(code, 0, err)
        self.assertIn("approves automatic cleanup for every workspace", out + err)
        self.assertIn("auto: true", (self.xdg / "flowy" / "config.yaml").read_text())
        code, out, err = self.flowy("config", "list")
        line = next(ln for ln in out.splitlines() if ln.split() and ln.split()[0] == "cleanup.auto")
        self.assertIn("global", line)
        with self.subTest("unknown key"):
            before = (self.fh / "workspaces/ws/flowy.yaml").read_bytes()
            code, out, err = self.flowy("config", "set", "nope", "1")
            self.assertNotEqual(code, 0)
            self.assertIn("cleanup.interval_minutes", err)
            self.assertEqual((self.fh / "workspaces/ws/flowy.yaml").read_bytes(), before)
        with self.subTest("invalid value"):
            code, out, err = self.flowy("config", "set", "cleanup.auto", "maybe")
            self.assertNotEqual(code, 0)
            self.assertIn("true", err)
            self.assertEqual((self.fh / "workspaces/ws/flowy.yaml").read_bytes(), before)
        with self.subTest("both --global and --workspace"):
            code, out, err = self.flowy("config", "set", "--global", "--workspace", "ws", "engine", "tick")
            self.assertNotEqual(code, 0)
        with self.subTest("unknown workspace lists the names"):
            code, out, err = self.flowy("config", "set", "--workspace", "missing", "engine", "tick")
            self.assertNotEqual(code, 0)
            self.assertIn("ws", err)
            self.assertIn("other", err)
        with self.subTest("unset of a key that is not set"):
            code, out, err = self.flowy("config", "unset", "engine")
            self.assertEqual((code, out.strip()), (0, "not set"), err)
        with self.subTest("workspace set and list source"):
            code, out, err = self.flowy("config", "set", "--workspace", "other", "runtime", "harness")
            self.assertEqual(code, 0, err)
            self.assertIn("runtime: harness", (self.fh / "workspaces/other/flowy.yaml").read_text())
        with self.subTest("outside any flowy repo"):
            outside = self.base / "outside"
            outside.mkdir()
            code, out, err = self.flowy("config", "list", cwd=outside, ws=None)
            self.assertNotEqual(code, 0)
            self.assertIn("--global", err)
            self.assertIn("--workspace", err)

    def test_flowy_ws_table_keys_use_effective_value(self):
        write(self.xdg, "flowy/config.yaml", "tick:\n  max_fixes: 5\n")
        code, out, err = self.flowy("ws", "tick.max_fixes")
        self.assertEqual((code, out.strip()), (0, "5"), err)
        code, out, err = self.flowy("ws", "engine")
        self.assertEqual((code, out.strip()), (0, "coordinator"), err)
        code, out, err = self.flowy("ws", "tick.ci")
        self.assertEqual((code, out.strip()), (0, "true"), err)
        write(self.xdg, "flowy/config.yaml", "tick:\n  ci: false\n")
        code, out, err = self.flowy("ws", "tick.ci")
        self.assertEqual((code, out.strip()), (0, "false"), err)
        write(self.xdg, "flowy/config.yaml", "tick:\n  max_fixes: 5\n")
        write(self.xdg, "flowy/config.yaml", "tick:\n  max_fixes: 5\nlimits:\n  new_tests_per_task: 2\n")
        for key, want in (("limits.new_tests_per_task", "2"), ("limits.slow_tests_per_task", "2")):
            with self.subTest(key):
                code, out, err = self.flowy("ws", key)
                self.assertEqual((code, out.strip()), (0, want), err)
        code, out, err = self.flowy("ws", "planning.rounds")
        self.assertNotEqual(code, 0)
        self.assertEqual(out.strip(), "")
        self.assertIn("not set", err)


class SymlinkedNameTest(Base):
    SOURCES = ("bin/flowy_tick_spec.py", "bin/flowy-tick-step", "bin/flowy-task-step",
               "bin/flowy_cleanup.py", "bin/flowy-state", "bin/flowy-coordinator", "bin/flowy_notify.py",
               "bin/flowy-resume.py", "bin/flowy-linked", "tui/task_page.py")

    def test_symlinked_workspace_tick_keeps_registered_name(self):
        root = self.base / "home" / "workspaces"
        target = self.base / "svc" / "specs"
        (target / "features" / "f").mkdir(parents=True)
        (target / "flowy.yaml").write_text("repo: x\n")
        root.mkdir(parents=True)
        (root / "reg").symlink_to(target)
        import flowy_tick_spec
        with mock.patch.object(flowy_config, "WSROOT", root):
            env = flowy_tick_spec._workspace_env((root / "reg" / "features" / "f").resolve())
        self.assertEqual(env.get("FLOWY_WS"), "reg")

    def test_no_site_reads_the_name_from_the_path(self):
        import re
        pattern = re.compile(r"parent\.parent\.name|features\.parent\.name|ws_dir\.name|workspace\.name")
        allowed = ("worktrees",)  # the worktree folder names stay until task 2
        self.assertFalse((BIN / "flowy-tick").exists())
        found = []
        for rel in self.SOURCES:
            for n, line in enumerate((BIN.parent / rel).read_text(encoding="utf-8").splitlines(), 1):
                if pattern.search(line) and not any(a in line for a in allowed):
                    found.append(f"{rel}:{n}: {line.strip()}")
        self.assertEqual(found, [])


class RegistryTest(unittest.TestCase):
    """The workspace registry: name -> dir comes from `name:` of flowy.yaml, else the entry name (ADR 0071)."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = pathlib.Path(self.tmp.name).resolve()
        self.root = self.base / "workspaces"
        self.root.mkdir()
        patcher = mock.patch.object(flowy_config, "WSROOT", self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def folder(self, where, yaml_text="repo: /r\n"):
        where.mkdir(parents=True, exist_ok=True)
        (where / "flowy.yaml").write_text(yaml_text, encoding="utf-8")
        (where / "features" / "f").mkdir(parents=True, exist_ok=True)
        return where

    def dir_of(self, name):
        try:
            return flowy_config.workspace_dir(name).resolve()
        except flowy_config.ConfigError as err:
            self.fail(f"workspace {name!r} should resolve: {err}")

    def message(self, name):
        with self.assertRaises(flowy_config.ConfigError) as caught:
            flowy_config.workspace_dir(name)
        return str(caught.exception)

    def test_renamed_workspace_is_found_by_name(self):
        a = self.folder(self.root / "a", "name: b\nrepo: /r\n")
        self.assertEqual(a, self.dir_of("b"))
        name, ws_dir = flowy_config.feature_workspace(a / "features" / "f")
        self.assertEqual("b", name)
        self.assertEqual(a, pathlib.Path(ws_dir).resolve())
        self.assertIn("b", flowy_config.workspaces())
        self.assertNotIn("a", flowy_config.workspaces())
        self.assertIn("a", self.message("a"))  # the entry name is not a name

    def test_entry_name_without_name_key(self):
        folder = self.folder(self.root / "plain")
        target = self.folder(self.base / "elsewhere" / "specs")
        (self.root / "reg").symlink_to(target)
        self.assertEqual(folder, self.dir_of("plain"))
        self.assertEqual(target, self.dir_of("reg"))
        self.assertEqual({"plain", "reg"}, set(flowy_config.workspaces()))
        name, ws_dir = flowy_config.feature_workspace((self.root / "reg" / "features" / "f").resolve())
        self.assertEqual("reg", name)
        self.assertEqual(self.root / "reg", pathlib.Path(ws_dir))
        self.assertEqual((None, None), flowy_config.feature_workspace(self.base / "x" / "features" / "f"))

    def test_invalid_names_fail_only_those(self):
        good = self.folder(self.root / "good", "name: fine\nrepo: /r\n")
        bad = {"empty": 'name: ""\n', "number": "name: 5\n", "dots": "name: a..b\n", "path": "name: ../x\n",
               "upper": "name: Big\n", "broken": "name: [unclosed\n"}
        for entry, text in bad.items():
            self.folder(self.root / entry, text)
        self.assertEqual(good, self.dir_of("fine"))
        for entry in bad:
            self.assertNotIn(entry, flowy_config.workspaces())  # never the entry name as a fallback
            self.assertIn(entry, self.message(entry))
            with self.assertRaises(flowy_config.ConfigError):
                flowy_config.feature_workspace(self.root / entry / "features" / "f")
        self.assertEqual({"fine"}, set(flowy_config.workspaces()))

    def test_duplicate_names_resolve_to_nothing(self):
        self.folder(self.root / "x1", "name: dup\n")
        self.folder(self.root / "x2", "name: dup\n")
        text = self.message("dup")
        self.assertIn("x1", text)
        self.assertIn("x2", text)
        with self.assertRaises(flowy_config.ConfigError):
            flowy_config.feature_workspace(self.root / "x1" / "features" / "f")
        self.assertNotIn("dup", flowy_config.workspaces())
        # two entries, one dir
        shared = self.folder(self.base / "shared")
        (self.root / "l1").symlink_to(shared)
        (self.root / "l2").symlink_to(shared)
        for entry in ("l1", "l2"):
            text = self.message(entry)
            self.assertIn("l1", text)
            self.assertIn("l2", text)
        # a link whose target folder is named like another workspace stays itself
        self.folder(self.root / "q")
        other = self.folder(self.base / "else" / "q")
        (self.root / "p").symlink_to(other)
        name, _ = flowy_config.feature_workspace((self.root / "p" / "features" / "f").resolve())
        self.assertEqual("p", name)
        self.assertEqual((self.root / "q").resolve(), self.dir_of("q"))

    def test_broken_path_entry_is_reported(self):
        ok = self.folder(self.base / "outside" / "okdir")
        plain = self.folder(self.root / "plain")
        gone = self.base / "outside" / "gone"
        nofile = self.base / "outside" / "nofile"
        nofile.mkdir(parents=True)
        (self.root / "ok.path").write_text(f"{ok}\n")
        (self.root / "empty.path").write_text("")
        (self.root / "two.path").write_text(f"{ok}\n{ok}\n")
        (self.root / "rel.path").write_text("outside/okdir\n")
        (self.root / "gone.path").write_text(f"{gone}\n")
        (self.root / "nofile.path").write_text(f"{nofile}\n")
        (self.root / "isdir.path").mkdir()
        self.assertEqual(ok, self.dir_of("ok"))
        self.assertEqual(plain, self.dir_of("plain"))
        self.assertEqual({"ok", "plain"}, set(flowy_config.workspaces()))
        for entry in ("empty", "two", "rel", "gone", "nofile"):
            self.assertNotIn(entry, flowy_config.workspaces())
            self.assertIn(entry, self.message(entry))
            self.assertIn(entry, dict(flowy_config.registry_problems()))
        self.assertIn(str(gone), self.message("gone"))
        self.assertIn(str(nofile), self.message("nofile"))
        self.assertNotIn("isdir", flowy_config.workspaces())

    def test_name_read_follows_the_whole_mapping(self):
        # an indented top-level mapping, a non-string scalar, a `#` inside a scalar and a broken sibling are read by YAML
        self.folder(self.root / "i1", "  name: dup\n  repo: /r\n")
        self.folder(self.root / "i2", "name: dup\nrepo: /r\n")
        self.folder(self.root / "hex", "name: 0x10\n")
        self.folder(self.root / "hash", "name: foo#x\n")
        self.folder(self.root / "open", "name: ok\nrepo: [\n")
        self.folder(self.root / "nl", 'name: "a\\n"\n')
        for entry in ("i1", "i2"):
            self.assertIn("i1", self.message(entry))
        self.assertIn("dup", self.message("dup"))
        for entry in ("hex", "hash", "open", "nl"):
            self.assertNotIn(entry, flowy_config.workspaces())
            self.assertIn(entry, self.message(entry))
        self.assertEqual(set(), set(flowy_config.workspaces()))

    def test_new_workspace_dir_checks_the_name(self):
        for bad in ("a..b", "../x", "Big", ""):
            with self.assertRaises(flowy_config.ConfigError):
                flowy_config.new_workspace_dir(bad)
        self.assertEqual(self.root / "fine", flowy_config.new_workspace_dir("fine"))

    def test_no_workspace_name_from_path(self):
        import re
        pattern = re.compile(r"WSROOT /|parent\.parent\.name|features\.parent\.name|ws_dir\.name|workspace\.name|"
                             r"ws_path\.name|y\.parent\.name|ws\.name|workspace_dir\.name|WORKSPACES /|_wsroot\(\) /|"
                             r"\"workspaces\" /|\$\{?WSROOT\}?/\$")
        allowed = ("bin/flowy_config.py", "workspace-name-ok")  # the helper itself; a line may carry the marker
        found = []
        files = [p for d in ("bin", "tui") for p in sorted((BIN.parent / d).rglob("*"))
                 if p.is_file() and "__pycache__" not in p.parts and p.suffix not in (".pyc", ".png", ".json")]
        for path in files:
            rel = path.relative_to(BIN.parent).as_posix()
            if rel == allowed[0]:
                continue
            try:
                lines = path.read_text(encoding="utf-8").splitlines()
            except UnicodeDecodeError:
                continue
            for n, line in enumerate(lines, 1):
                if pattern.search(line) and allowed[1] not in line:
                    found.append(f"{rel}:{n}: {line.strip()}")
        self.assertEqual([], found)

    def local(self, ws_dir, text):
        (ws_dir / flowy_config.LOCAL_FILE).write_text(text, encoding="utf-8")

    def test_local_repo_override_used_by_all_readers(self):
        h = self.base / "h"
        h.mkdir()
        ws = self.folder(self.root / "b", "repo: ~/a/x\n")
        lookup = lambda target=ws: flowy_config.workspace_repo(target, home=h)
        with self.subTest("a: flowy.yaml only"):
            self.assertEqual(h / "a" / "x", lookup())
        self.local(ws, "repo: ~/b/y\n")
        with self.subTest("b: local override"):
            self.assertEqual(h / "b" / "y", lookup())
        for text in ("", "{}\n", 'repo: ""\n', "repo: null\n", 'repo: "  "\n'):
            with self.subTest("c: falls back", local=text):
                self.local(ws, text)
                self.assertEqual(h / "a" / "x", lookup())
        with self.subTest("d: missing dir, no fallback"):
            self.local(ws, "repo: /nonexistent/z\n")
            self.assertEqual(pathlib.Path("/nonexistent/z"), lookup())
        with self.subTest("f: by name equals by dir"):
            self.local(ws, "repo: ~/b/y\n")
            self.assertEqual(lookup(), flowy_config.workspace_repo("b", root=self.root, home=h))
        with self.subTest("g: symlink is resolved"):
            real = self.base / "real"
            real.mkdir()
            link = self.base / "lnk"
            link.symlink_to(real)
            self.local(ws, f"repo: {link}\n")
            self.assertEqual(real.resolve(), lookup())
        with self.subTest("h: relative to the workspace dir"):
            self.local(ws, "repo: rel/p\n")
            self.assertEqual((ws / "rel" / "p").resolve(), lookup())
        with self.subTest("e: no repo at all"):
            bare = self.folder(self.root / "bare", "x: 1\n")
            self.assertIsNone(flowy_config.workspace_repo(bare, home=h))
        with self.subTest("i: no other reader of repo"):
            top = pathlib.Path(__file__).resolve().parent.parent
            files = ["bin/flowy", "bin/flowy-setup.py", "bin/flowy-automation", "bin/flowy-stats", "bin/flowy-resume.py",
                     "bin/flowy-analyze", "bin/flowy_github.py", "bin/flowy_links.py", "tui/board_model.py"]
            patterns = [re.compile(r) for r in (r"yq[^|]*\.repo\b", r"['\"]\.repo( //[^'\"]*)?['\"]",
                                                r"(cfg|config)(\.get\(|\[)['\"]repo['\"]", r"declared_repo\(")]
            hits = []
            for rel in files:
                for number, line in enumerate((top / rel).read_text(encoding="utf-8").splitlines(), 1):
                    if "github.repo" in line:
                        continue
                    if any(pattern.search(line) for pattern in patterns):
                        hits.append(f"{rel}:{number}: {line.strip()}")
            self.assertEqual([], hits)

    def test_local_override_edge_cases(self):
        ws = self.folder(self.root / "e", "repo: /r\n")
        path = ws / flowy_config.LOCAL_FILE
        home = self.root / "h"
        path.symlink_to(self.root / "gone.yaml")
        with self.assertRaises(flowy_config.ConfigError) as cm:
            flowy_config.workspace_repo(ws, home=home)
        self.assertIn(str(path), str(cm.exception))
        path.unlink()
        path.write_text('repo: "a\\u0000b"\n')
        with self.assertRaises(flowy_config.ConfigError) as cm:
            flowy_config.workspace_repo(ws, home=home)
        self.assertIn(str(path), str(cm.exception))
        path.write_text("repo: ~//src/x\n")
        self.assertEqual((home / "src/x").resolve(), flowy_config.workspace_repo(ws, home=home))
        path.write_text("repo: 0x10\n")
        with self.assertRaises(flowy_config.ConfigError):
            flowy_config.workspace_repo(ws, home=home)

    def test_bad_local_file_raises(self):
        ws = self.folder(self.root / "b", "repo: /r\n")
        path = ws / flowy_config.LOCAL_FILE
        cases = ["repo: ~/b/y\nbranch: x\n", "- a\n", "repo: [1]\n", "repo: 5\n", "repo: [\n", None]
        for text in cases:
            with self.subTest(local=text):
                if text is None:
                    if os.geteuid() == 0:
                        continue
                    path.write_text("repo: /x\n")
                    path.chmod(0)
                    self.addCleanup(path.chmod, 0o600)
                else:
                    path.write_text(text)
                with self.assertRaises(flowy_config.ConfigError) as caught:
                    flowy_config.workspace_repo(ws, home=self.base)
                self.assertIn(str(path), str(caught.exception))
                if text == cases[0]:
                    self.assertIn("branch", str(caught.exception))
                    self.assertIn("only repo", str(caught.exception).replace("holds ", ""))

    def test_registry_repo_cli(self):
        h = self.base / "h"
        h.mkdir()
        b = self.folder(self.root / "b", "repo: ~/a/x\n")
        self.local(b, "repo: ~/b/y\n")
        c = self.folder(self.root / "c", "repo: ~/c\n")
        self.local(c, "x: 1\n")
        self.folder(self.root / "d", "x: 1\n")

        def run(*args):
            out, err = io.StringIO(), io.StringIO()
            with mock.patch.dict(os.environ, {"HOME": str(h)}), contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err):
                rc = flowy_config.registry_main(list(args))
            return rc, out.getvalue(), err.getvalue()

        rc, out, err = run("repo", "b")
        self.assertEqual((0, f"{h}/b/y\n"), (rc, out))
        rc, out, err = run("repos")
        self.assertEqual(0, rc)
        self.assertIn(f"b\t{h}/b/y", out.splitlines())
        self.assertIn("d\t", out.splitlines())
        self.assertNotIn("c\t", out)
        self.assertNotIn(flowy_config.LOCAL_FILE, out)
        self.assertTrue(err.startswith("flowy: ") and flowy_config.LOCAL_FILE in err, err)
        rc, out, err = run("repo", "c")
        self.assertEqual((1, ""), (rc, out))
        self.assertTrue(err.startswith("flowy: ") and str(c / flowy_config.LOCAL_FILE) in err, err)
        rc, out, err = run("repo", "d")
        self.assertEqual((0, "\n"), (rc, out))

    @unittest.skipUnless(HAS_YQ, "needs yq")
    def test_bash_ws_and_list_use_the_name(self):
        home = self.base / "fhome"
        copy_tree(BIN, home / "bin")
        a = self.folder(home / "workspaces" / "a", "name: b\nrepo: /r\n")
        stubs = self.base / "stubs"
        stubs.mkdir()
        env = make_env(stubs, self.base / "h", {"FLOWY_WS": "b"})
        env.pop("FLOWY_HOME", None)
        ran = subprocess.run([str(home / "bin" / "flowy"), "ws", "dir"], env=env, capture_output=True, text=True,
                             cwd=self.base, timeout=60)
        self.assertEqual(0, ran.returncode, ran.stderr)
        self.assertEqual(a, pathlib.Path(ran.stdout.strip()).resolve())
        env.pop("FLOWY_WS")
        listed = subprocess.run([str(home / "bin" / "flowy"), "list"], env=env, capture_output=True, text=True,
                                cwd=self.base, timeout=60)
        self.assertEqual(0, listed.returncode, listed.stderr)
        self.assertEqual(["b"], [line.split()[0] for line in listed.stdout.splitlines()])
        # the local override beside flowy.yaml is the repo of every reader (AC-1)
        (a / flowy_config.LOCAL_FILE).write_text("repo: ~/b/y\n", encoding="utf-8")
        target = self.base / "h" / "b" / "y"
        target.mkdir(parents=True)
        env["FLOWY_WS"] = "b"
        shown = subprocess.run([str(home / "bin" / "flowy"), "ws", "repo"], env=env, capture_output=True, text=True,
                               cwd=self.base, timeout=60)
        self.assertEqual(0, shown.returncode, shown.stderr)
        self.assertEqual(str(target.resolve()), shown.stdout.strip())
        env.pop("FLOWY_WS")
        listed = subprocess.run([str(home / "bin" / "flowy"), "list"], env=env, capture_output=True, text=True,
                                cwd=self.base, timeout=60)
        self.assertEqual(0, listed.returncode, listed.stderr)
        self.assertEqual(["b", str(target.resolve())], listed.stdout.split())
        subprocess.run(["git", "init", "-q", str(target)], check=True)
        named = subprocess.run([str(home / "bin" / "flowy"), "ws", "name"], env=env, capture_output=True, text=True,
                               cwd=target, timeout=60)
        self.assertEqual(0, named.returncode, named.stderr)
        self.assertEqual("b", named.stdout.strip())


class PointerHardeningTest(unittest.TestCase):
    """Review fixes for `.path` entries: bad pointers, symlinks, no clobbering, worktree parents."""

    setUp = RegistryTest.setUp
    folder = RegistryTest.folder
    dir_of = RegistryTest.dir_of

    def test_bad_pointer_text_is_a_per_entry_problem(self):
        good = self.folder(self.root / "good")
        (self.root / "tilde.path").write_text("~no_such_flowy_user_868/x\n")
        (self.root / "nul.path").write_text("/a\0b\n")
        self.assertEqual(good, self.dir_of("good"))
        names = {entry for entry, _ in flowy_config.registry_problems()}
        self.assertEqual({"tilde", "nul"}, names)

    def test_symlinked_pointer_file_is_not_trusted(self):
        target = self.folder(self.base / "out" / "svc")
        real = self.base / "elsewhere.txt"
        real.write_text(f"{target}\n")
        (self.root / "svc.path").symlink_to(real)
        self.assertNotIn("svc", flowy_config.workspaces())
        self.assertTrue(flowy_config.registry_problems())

    def test_symlink_to_workspace_dir_named_path_stays_a_directory_entry(self):
        target = self.folder(self.base / "out" / "d")
        (self.root / "x.path").symlink_to(target)
        self.assertEqual(target, self.dir_of("x.path"))

    def test_write_pointer_never_overwrites_and_rejects_untrippable_paths(self):
        first = self.folder(self.base / "out" / "a")
        second = self.folder(self.base / "out" / "b")
        flowy_config.write_pointer("n", first, self.root)
        with self.assertRaises(flowy_config.ConfigError):
            flowy_config.write_pointer("n", second, self.root)
        self.assertEqual(f"{first}\n", (self.root / "n.path").read_text())
        for bad in (self.base / "out" / "a ", pathlib.Path("/x/y\nz")):
            with self.assertRaises(flowy_config.ConfigError):
                flowy_config.write_pointer("m", bad, self.root)
        self.assertFalse((self.root / "m.path").exists())

    def test_declared_name_keeps_the_yaml_type(self):
        for text, expected in (('name: "null"\n', (True, "null")), ("name: null\n", (True, None)),
                               ("name: 5\n", (True, 5)), ("repo: /r\n", (False, None))):
            where = self.folder(self.base / "t", text)
            self.assertEqual(expected, flowy_config.declared_name(where / "flowy.yaml"), text)

    def test_worktree_parent_by_kind_of_entry(self):
        plain = self.folder(self.root / "plain")
        linked = self.folder(self.base / "elsewhere" / "specs")
        (self.root / "reg").symlink_to(linked)
        pointed = self.folder(self.base / "outside" / "svc")
        (self.root / "svc.path").write_text(f"{pointed}\n")
        self.assertEqual(self.root / ".worktrees", flowy_config.worktree_parent(plain))
        self.assertEqual(linked.parent / ".worktrees", flowy_config.worktree_parent(linked))
        self.assertEqual(self.root / ".worktrees", flowy_config.worktree_parent(pointed))
        # a workspace moved from a symlink to a .path entry still finds worktrees next to its target
        self.assertIn(pointed.parent / ".worktrees", flowy_config.worktree_parents(pointed))


if __name__ == "__main__":
    unittest.main()
