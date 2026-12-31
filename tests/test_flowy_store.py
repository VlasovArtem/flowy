"""bin/flowy_store.py: load and durable save of state.json."""
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN, register_workspace
from tests.state_helper import read_state, write_state

sys.path.insert(0, str(BIN))
import flowy_config  # noqa: E402
import flowy_statefile  # noqa: E402
import flowy_store  # noqa: E402

ROOT = BIN.parent
_PARSE = ("json.load(", "json.loads(", "open(")


def _split_top(text):
    parts, depth, cur = [], 0, ""
    for ch in text:
        if ch in "([{":
            depth += 1
        elif ch in ")]}":
            depth -= 1
        if ch == "," and depth == 0:
            parts.append(cur)
            cur = ""
        else:
            cur += ch
    return parts + [cur]


def _bound_names(text):
    """Names assigned from an expression that ends in "state.json" (also by position in a tuple assignment)."""
    names = set()
    for line in text.splitlines():
        m = re.match(r"^\s*([\w\s,]+?)\s*=(?!=)\s*(.+?)\s*(#.*)?$", line)
        if not m:
            continue
        left = [n.strip() for n in m.group(1).split(",")]
        right = _split_top(m.group(2))
        if len(left) == len(right):
            pairs = zip(left, right)
        else:
            pairs = [(left[0], m.group(2))] if len(left) == 1 else []
        for name, expr in pairs:
            if re.search(r"[\"']state\.json[\"']\s*\)*\s*$", expr.strip()) and name.isidentifier():
                names.add(name)
    return names


def direct_reads(files):
    """`name:line: text` of each line that parses state.json itself; `files` maps a repo-relative name to its text."""
    found = []
    for name, text in files.items():
        bound = _bound_names(text)
        for no, line in enumerate(text.splitlines(), 1):
            if "statefile-ok" in line:
                continue
            bad = "state.json" in line and any(p in line for p in _PARSE)
            for n in bound:
                if re.search(r"json\.loads?\(\s*" + re.escape(n) + r"\.read_text", line) or re.search(
                        r"open\(\s*" + re.escape(n) + r"\b", line):
                    bad = True
            if bad:
                found.append(f"{name}:{no}: {line.strip()}")
    return found


def _tree_files():
    files = {}
    for top in ("bin", "tui"):
        for path in sorted((ROOT / top).rglob("*")):
            rel = path.relative_to(ROOT).as_posix()
            if (not path.is_file() or "__pycache__" in path.parts or path.suffix in (".pyc", ".png", ".json")
                    or rel == "bin/flowy_statefile.py"):
                continue
            try:
                files[rel] = path.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
    return files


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


class StateFileTest(unittest.TestCase):
    """bin/flowy_statefile.py: the one loader of state.json (ADR 0076)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(self._tmp.name).resolve()
        flowy_statefile._REPO_CACHE.clear()
        self.addCleanup(flowy_statefile._REPO_CACHE.clear)
        self.ws = self.tmp / "ws"
        (self.ws / "features" / "f").mkdir(parents=True)
        (self.ws / "flowy.yaml").write_text("name: ws\n")
        register_workspace(self, self.ws)
        self.feature = self.ws / "features" / "f"
        self.data = {"stage": "in-progress", "repo": "/old/x", "tasks": {"1": {"stage": "todo"}}}
        write_state(self.feature, self.data)

    @staticmethod
    def reset(wr):
        wr.reset_mock()
        wr.side_effect = None

    def others(self, got):
        return {k: v for k, v in got.items() if k != "repo"}

    def test_repo_from_workspace_not_from_old_state(self):
        clone = self.tmp / "clone"
        other = self.tmp / "other" / "features" / "f"
        write_state(other, self.data)
        rest = self.others(self.data)
        patch = mock.patch.object(flowy_config, "workspace_repo", autospec=True)
        with patch as wr:
            with self.subTest("a repo"):
                flowy_statefile._REPO_CACHE.clear()
                wr.reset_mock(); wr.side_effect = None
                wr.return_value = clone
                got = flowy_statefile.load(self.feature)
                self.assertEqual(got.get("repo"), str(clone))
                self.assertIsInstance(got.get("repo"), str)
                self.assertEqual(self.others(got), rest)
                wr.assert_called_once()
                arg = wr.call_args.args[0] if wr.call_args.args else wr.call_args.kwargs["ws"]
                self.assertEqual(pathlib.Path(arg).resolve(), self.ws.resolve())
            with self.subTest("no repo declared"):
                flowy_statefile._REPO_CACHE.clear()
                wr.reset_mock(); wr.side_effect = None
                wr.return_value = None
                self.assertEqual(flowy_statefile.load(self.feature), self.data)
            with self.subTest("config error"):
                flowy_statefile._REPO_CACHE.clear()
                wr.reset_mock(); wr.side_effect = None
                wr.side_effect = flowy_config.ConfigError("bad")
                self.assertEqual(flowy_statefile.load(self.feature), self.data)
            wr.reset_mock(); wr.side_effect = None
            wr.return_value = clone
            with self.subTest("unregistered folder"):
                flowy_statefile._REPO_CACHE.clear()
                self.assertEqual(flowy_statefile.load(other).get("repo"), "/old/x")
                wr.assert_not_called()
            with self.subTest("repo=False"):
                flowy_statefile._REPO_CACHE.clear()
                self.assertEqual(flowy_statefile.load(self.feature, repo=False).get("repo"), "/old/x")
                wr.assert_not_called()
            with self.subTest("repo given"):
                flowy_statefile._REPO_CACHE.clear()
                self.assertEqual(flowy_statefile.load(self.feature, repo="/given").get("repo"), "/given")
                wr.assert_not_called()
        with self.subTest("real lookup"):
            flowy_statefile._REPO_CACHE.clear()
            home = self.tmp / "home"
            home.mkdir()
            (self.ws / "flowy.yaml").write_text(f"name: ws\nrepo: {self.tmp / 'a'}\n")
            (self.ws / "flowy.local.yaml").write_text("repo: ~/b\n")
            boom = AssertionError("subprocess in a unit test")
            with mock.patch.dict(os.environ, {"HOME": str(home)}), \
                    mock.patch.object(subprocess, "run", side_effect=boom), \
                    mock.patch.object(subprocess, "Popen", side_effect=boom):
                got = flowy_statefile.load(self.feature)
            self.assertEqual(got.get("repo"), str(home / "b"))
            self.assertEqual(self.others(got), rest)

    def test_load_keeps_reader_errors_and_shape(self):
        plain = self.tmp / "plain"
        plain.mkdir()
        with self.subTest("missing"):
            with self.assertRaises(FileNotFoundError):
                flowy_statefile.load(plain)
        with self.subTest("bad json"):
            (plain / "state.json").write_text("{bad")  # raw-state-ok
            with self.assertRaises(json.JSONDecodeError):
                flowy_statefile.load(plain)
        with self.subTest("not an object"):
            (plain / "state.json").write_text("[1]")  # raw-state-ok
            self.assertEqual(flowy_statefile.load(plain), [1])
        with self.subTest("full state"):
            data = {"stage": "in-progress", "tasks": {"1": {"stage": "todo", "session": "s1"}},
                    "needs": [{"id": "n1", "text": "t"}], "sessions": {"a": "b"}}
            write_state(plain, data)
            got = flowy_statefile.load(plain)
            self.assertEqual(got, read_state(plain))
            self.assertEqual(got, data)

    def test_only_statefile_parses_state_json(self):
        self.assertEqual(direct_reads(_tree_files()), [])
        sj = "state" + ".json"
        samples = {
            "a.py": f'st = json.loads((d / "{sj}").read_text())\n',
            "b.py": f'p = d / "{sj}"\nst = json.loads(p.read_text())\n',
            "c.py": 'a, b = p / "state.md", p / "state.json"\nwith open(b) as f:\n    pass\n',
            "ok.py": f'st = json.loads((d / "{sj}").read_text())  # statefile-ok: test\n',
        }
        found = direct_reads(samples)
        self.assertEqual(sorted({f.split(":")[0] for f in found}), ["a.py", "b.py", "c.py"])


if __name__ == "__main__":
    unittest.main()
