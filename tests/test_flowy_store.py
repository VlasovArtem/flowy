"""bin/flowy_store.py: load and durable save of state.json."""
import json
import pathlib
import sys
import tempfile
import unittest

from tests.helpers import BIN
from tests.state_helper import read_state

sys.path.insert(0, str(BIN))
import flowy_store  # noqa: E402


class FailAt(flowy_store.FileOps):
    def __init__(self, step):
        self.step, self.calls = step, []

    def _do(self, step, real, *a):
        self.calls.append(step)
        if step == self.step:
            raise OSError(f"{step} failed")
        return real(*a)

    def fsync_file(self, fd):
        return self._do("fsync_file", super().fsync_file, fd)

    def replace(self, src, dst):
        return self._do("replace", super().replace, src, dst)

    def fsync_dir(self, folder):
        return self._do("fsync_dir", super().fsync_dir, folder)


class StoreTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)

    def test_load_missing_is_none(self):
        self.assertIsNone(flowy_store.load(self.dir))

    def test_save_then_load(self):
        flowy_store.save(self.dir, {"a": 1, "t": "ü"})
        self.assertEqual(flowy_store.load(self.dir), {"a": 1, "t": "ü"})
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["state.json"])

    def test_save_order_is_fsync_file_replace_fsync_dir(self):
        ops = FailAt(None)
        flowy_store.save(self.dir, {"a": 1}, ops)
        self.assertEqual(ops.calls, ["fsync_file", "replace", "fsync_dir"])

    def test_failed_fsync_keeps_old_state(self):
        flowy_store.save(self.dir, {"v": 1})
        with self.assertRaises(OSError):
            flowy_store.save(self.dir, {"v": 2}, FailAt("fsync_file"))
        self.assertEqual(flowy_store.load(self.dir), {"v": 1})

    def test_failed_rename_keeps_old_state_and_no_tmp(self):
        flowy_store.save(self.dir, {"v": 1})
        ops = FailAt("replace")
        with self.assertRaises(OSError):
            flowy_store.save(self.dir, {"v": 2}, ops)
        self.assertEqual(ops.calls, ["fsync_file", "replace"])
        self.assertEqual(flowy_store.load(self.dir), {"v": 1})
        self.assertFalse((self.dir / "state.json.tmp").exists())

    def test_failed_folder_fsync_raises_but_state_is_new(self):
        flowy_store.save(self.dir, {"v": 1})
        with self.assertRaises(OSError):
            flowy_store.save(self.dir, {"v": 2}, FailAt("fsync_dir"))
        self.assertEqual(flowy_store.load(self.dir), {"v": 2})

    def test_leftover_tmp_is_ignored_and_overwritten(self):
        flowy_store.save(self.dir, {"v": 1})
        (self.dir / "state.json.tmp").write_text('{"v": 99, "half')
        self.assertEqual(flowy_store.load(self.dir), {"v": 1})
        flowy_store.save(self.dir, {"v": 2})
        self.assertEqual(flowy_store.load(self.dir), {"v": 2})
        self.assertFalse((self.dir / "state.json.tmp").exists())

    def test_tmp_without_state_loads_none(self):
        (self.dir / "state.json.tmp").write_text("{}")
        self.assertIsNone(flowy_store.load(self.dir))

    def test_corrupt_state_raises(self):
        (self.dir / "state.json").write_text("{not json")  # raw-state-ok
        with self.assertRaises(flowy_store.StoreError):
            flowy_store.load(self.dir)
        (self.dir / "state.json").write_text("[1]")  # raw-state-ok
        with self.assertRaises(flowy_store.StoreError):
            flowy_store.load(self.dir)

    def test_symlink_at_tmp_path_is_not_followed(self):
        victim = self.dir / "victim.txt"
        victim.write_text("keep")
        (self.dir / "state.json.tmp").symlink_to(victim)
        flowy_store.save(self.dir, {"v": 1})
        self.assertEqual(victim.read_text(), "keep")
        self.assertEqual(flowy_store.load(self.dir), {"v": 1})
        self.assertFalse((self.dir / "state.json").is_symlink())

    def test_unserializable_state_leaves_old_state(self):
        flowy_store.save(self.dir, {"v": 1})
        with self.assertRaises(ValueError):
            flowy_store.save(self.dir, {"v": float("nan")})
        self.assertEqual(flowy_store.load(self.dir), {"v": 1})
        self.assertEqual(read_state(self.dir), {"v": 1})


if __name__ == "__main__":
    unittest.main()
