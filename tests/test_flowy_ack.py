"""Tests for the acknowledged-version state and the `flowy doctor` upgrade notes."""
import json
import os
import pathlib
import subprocess
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN, load_version_module, write

mod = load_version_module()


def sec(v, steps, d="2026-03-01"):
    return f"## {v} - {d}\n\nsummary\n\n### Upgrade\n" + "\n".join(f"- {s}" for s in steps) + "\n\n"


CL = "# Changelog\n\n" + sec("0.3.0", ["run flowy init", "add key x"]) + sec("0.2.0", ["none"]) + sec("0.1.0", ["step C"])


class AckTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        base = pathlib.Path(self.tmp.name)
        self.root = base / "root"
        self.root.mkdir()
        self.home = base / "home"
        self.home.mkdir()
        self.state = base / "cfg" / "flowy" / "state.json"
        write(self.root, "VERSION", "0.3.0\n")
        write(self.root, "CHANGELOG.md", CL)
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home), "XDG_CONFIG_HOME": str(base / "cfg")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def set_state(self, text):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(text)

    def acked(self):
        return json.loads(self.state.read_text()).get("acked")

    def notes(self, ok=True):
        return mod.doctor_notes(ok, self.root, self.state)

    UPGRADE = ["note upgraded 0.1.0 -> 0.3.0", "0.3.0:", "  - run flowy init", "  - add key x"]

    def test_first_run_records_when_ok(self):
        self.assertEqual(self.notes(), [])
        self.assertEqual(self.acked(), "0.3.0")

    def test_first_run_not_ok_records_nothing(self):
        self.assertEqual(self.notes(False), [])
        self.assertFalse(self.state.exists())

    def test_upgrade_prints_steps_and_records(self):
        self.set_state('{"acked": "0.1.0"}')
        self.assertEqual(self.notes(), self.UPGRADE)
        self.assertEqual(self.acked(), "0.3.0")
        self.assertEqual(self.notes(), [])

    def test_upgrade_not_ok_keeps_acked(self):
        self.set_state('{"acked": "0.1.0"}')
        self.assertEqual(self.notes(False), self.UPGRADE)
        self.assertEqual(self.acked(), "0.1.0")

    def test_acked_unknown_in_changelog(self):
        self.set_state('{"acked": "9.9.9"}')
        lines = self.notes()
        self.assertEqual(len(lines), 1, lines)
        self.assertTrue(lines[0].startswith("warn acknowledged 9.9.9 is not in CHANGELOG"), lines)
        self.assertEqual(self.acked(), "0.3.0")

    def test_corrupt_state_is_no_record(self):
        for content in ("{not json", "[1, 2]"):
            with self.subTest(content=content):
                self.set_state(content)
                self.assertEqual(self.notes(), [])
                self.assertEqual(self.acked(), "0.3.0")

    def inject_after_first_load(self, content):
        real = mod.load_state
        calls = []

        def wrapper(path):
            r = real(path)
            calls.append(1)
            if len(calls) == 1:  # a concurrent writer lands between our read and our write
                pathlib.Path(path).parent.mkdir(parents=True, exist_ok=True)
                pathlib.Path(path).write_text(json.dumps(content))
            return r

        return mock.patch.object(mod, "load_state", side_effect=wrapper)

    def test_acked_merges_into_interleaved_update(self):  # AC-12a
        self.set_state('{"acked": "0.1.0", "update": {"latest": "0.2.0"}}')
        other = {"acked": "0.1.0", "update": {"latest": "0.9.0", "checked_at": 123, "retry_at": 456}}
        with self.inject_after_first_load(other):
            self.notes()
        data = json.loads(self.state.read_text())
        self.assertEqual(data["acked"], "0.3.0")
        self.assertEqual(data["update"], {"latest": "0.9.0", "checked_at": 123, "retry_at": 456})

    def test_first_run_acked_merges_into_interleaved_update(self):  # AC-12a
        other = {"update": {"latest": "0.9.0", "checked_at": 123}}
        with self.inject_after_first_load(other):
            self.notes()  # state file was missing when read
        data = json.loads(self.state.read_text())
        self.assertEqual(data, {"update": {"latest": "0.9.0", "checked_at": 123}, "acked": "0.3.0"})

    def test_corrupt_state_still_replaced_after_reload(self):  # AC-12a, existing recovery kept
        self.set_state("{not json")
        self.assertEqual(self.notes(), [])
        self.assertEqual(json.loads(self.state.read_text()), {"acked": "0.3.0"})

    def test_wrong_shape_update_is_replaced(self):  # AC-12
        bad = [None, "x", [1], 5, {"latest": "bogus"}, {"latest": "0.2.0", "checked_at": "yesterday"},
               {"retry_at": True}]
        for update in bad:
            with self.subTest(update=update):
                self.set_state(json.dumps({"acked": "0.3.0", "other": 1, "update": update}))
                self.assertEqual(self.notes(), [])
                data = json.loads(self.state.read_text())
                self.assertEqual(data, {"acked": "0.3.0", "other": 1})
                self.assertIsNotNone(mod._update_of(data))

    def test_valid_update_is_kept(self):  # AC-12
        u = {"latest": "0.9.0", "checked_at": 123}
        self.set_state(json.dumps({"acked": "0.1.0", "update": u}))
        self.notes()
        self.assertEqual(json.loads(self.state.read_text()), {"acked": "0.3.0", "update": u})

    def test_unwritable_state_warns(self):
        if os.geteuid() == 0:
            self.skipTest("root ignores permissions")
        self.set_state('{"acked": "0.1.0"}')
        self.state.parent.chmod(0o500)
        self.addCleanup(self.state.parent.chmod, 0o700)
        lines = self.notes()
        self.assertEqual(len(lines), len(self.UPGRADE) + 1, lines)
        warns = [l for l in lines if l.startswith("warn cannot write")]
        self.assertEqual(len(warns), 1, lines)
        again = self.notes()
        self.assertEqual(again[0], self.UPGRADE[0])  # the note repeats
        self.assertEqual(self.acked(), "0.1.0")

    def test_atomic_write(self):
        calls = []
        real = os.replace

        def rec(src, dst):
            calls.append((str(src), str(dst), os.path.exists(src)))
            return real(src, dst)

        with mock.patch.object(os, "replace", rec):
            self.assertTrue(mod.save_state(self.state, {"acked": "0.3.0"}))
        self.assertEqual(len(calls), 1, calls)
        src, dst, existed = calls[0]
        self.assertEqual(dst, str(self.state))
        self.assertTrue(existed)
        self.assertEqual(os.path.dirname(src), str(self.state.parent))
        self.assertNotEqual(src, dst)
        self.assertEqual(sorted(p.name for p in self.state.parent.iterdir()), ["state.json"])
        self.assertEqual(json.loads(self.state.read_text()), {"acked": "0.3.0"})
        self.assertEqual(mod.load_state(self.state), {"acked": "0.3.0"})

    def test_load_state_defaults(self):
        self.assertEqual(mod.load_state(self.state), {})
        self.set_state("[1]")
        self.assertNotEqual(mod.load_state(self.state), {})  # malformed is unusable, not empty
        self.set_state("{not json")
        self.assertNotEqual(mod.load_state(self.state), {})
        self.set_state('{"acked": "0.1.0"}')
        self.assertEqual(mod.load_state(self.state), {"acked": "0.1.0"})

    def test_missing_changelog_records_nothing(self):
        (self.root / "CHANGELOG.md").unlink()
        self.set_state('{"acked": "0.1.0"}')
        self.assertEqual(self.notes(), [])
        self.assertEqual(self.acked(), "0.1.0")
        self.assertFalse(mod.read_changelog_ok(self.root))
        write(self.root, "CHANGELOG.md", CL)
        self.assertTrue(mod.read_changelog_ok(self.root))

    def test_bin_flowy_doctor_prints_note(self):
        cfg = pathlib.Path(self.tmp.name) / "cfg2"
        write(cfg, "flowy/state.json", '{"acked": "0.1.0"}')  # raw-state-ok
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "XDG_CONFIG_HOME": str(cfg), "FLOWY_VERSION_ROOT": str(self.root)}
        r = subprocess.run(["bash", str(BIN / "flowy"), "doctor"], env=env, capture_output=True, text=True, timeout=120)
        self.assertIn("note upgraded 0.1.0 -> 0.3.0", r.stdout.splitlines(), (r.stdout, r.stderr))

    def test_missing_version_records_nothing(self):
        (self.root / "VERSION").unlink()
        self.set_state('{"acked": "0.1.0"}')
        self.assertEqual(self.notes(), [])
        self.assertEqual(self.acked(), "0.1.0")
        write(self.root, "VERSION", "not-semver\n")
        self.assertEqual(self.notes(), [])
        self.assertEqual(self.acked(), "0.1.0")

    def test_downgrade_prints_no_steps_and_records(self):
        write(self.root, "VERSION", "0.2.0\n")
        self.set_state('{"acked": "0.3.0"}')
        self.assertEqual(self.notes(), [])
        self.assertEqual(self.acked(), "0.2.0")

    def test_bin_flowy_doctor_without_version(self):
        (self.root / "VERSION").unlink()
        cfg = pathlib.Path(self.tmp.name) / "cfg3"
        env = {"PATH": os.environ["PATH"], "HOME": str(self.home), "XDG_CONFIG_HOME": str(cfg), "FLOWY_VERSION_ROOT": str(self.root)}
        r = subprocess.run(["bash", str(BIN / "flowy"), "doctor"], env=env, capture_output=True, text=True, timeout=120)
        self.assertNotIn("Traceback", r.stderr + r.stdout)
        self.assertEqual(r.returncode, 1, (r.stdout, r.stderr))
        self.assertTrue(any(l.startswith("FAIL version") for l in r.stdout.splitlines()), r.stdout)


if __name__ == "__main__":
    unittest.main()
