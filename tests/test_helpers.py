"""The shared fixtures of tests/helpers.py: scripts by hard link and copies of a fixture folder."""
import contextlib
import json
import re
import hashlib
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests import helpers, no_workspaces
from tests.helpers import clone_fixture, copy_tree, write, write_exec
from tests.state_helper import read_state, state_path, write_state

sys.path.insert(0, str(helpers.BIN))
import flowy_statefile  # noqa: E402


class HelpersTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()

    def output(self, path):
        return subprocess.run([str(path)], capture_output=True, text=True, check=True).stdout

    def test_rewriting_a_script_leaves_its_twin(self):
        one = write_exec(self.tmp / "a" / "tool", "#!/bin/sh\necho one\n")
        twin = write_exec(self.tmp / "b" / "tool", "#!/bin/sh\necho one\n")
        write_exec(one, "#!/bin/sh\necho two\n")
        self.assertEqual((self.output(one), self.output(twin)), ("two\n", "one\n"))

    @unittest.skipIf(os.geteuid() == 0, "root ignores file modes")
    def test_edit_in_place_fails(self):
        script = write_exec(self.tmp / "tool", "#!/bin/sh\necho one\n")
        with self.assertRaises(PermissionError):
            script.write_text("changed")

    def test_copy_tree_keeps_scripts_and_leaves_pycache(self):
        src = self.tmp / "src"
        write_exec(src / "tool", "#!/bin/sh\necho one\n")
        write(src, "lib.py", "x = 1\n")
        write(src, "__pycache__/lib.pyc", "")
        copy_tree(src, self.tmp / "dst")
        write(self.tmp, "dst/lib.py", "x = 2\n")
        self.assertEqual(self.output(self.tmp / "dst" / "tool"), "one\n")
        self.assertEqual((src / "lib.py").read_text(), "x = 1\n")
        self.assertFalse((self.tmp / "dst" / "__pycache__").exists())

    def test_clone_fixture_repoints_its_path(self):
        template, root = self.tmp / "template", self.tmp / "root"
        write(template, "config", f"path = {template}/repo\n")
        write_exec(template / "tool", f"#!/bin/sh\necho {template}\n")
        binary = template / "blob"
        binary.write_bytes(b"\0" + str(template).encode())
        (template / "link").symlink_to("config")
        clone_fixture(template, root)
        self.assertEqual((root / "config").read_text(), f"path = {root}/repo\n")
        self.assertEqual(self.output(root / "tool"), f"{root}\n")
        self.assertEqual((root / "blob").read_bytes(), binary.read_bytes())
        self.assertEqual(os.readlink(root / "link"), "config")
        self.assertEqual(self.output(template / "tool"), f"{template}\n")

    def test_clone_fixture_clones_with_cp(self):
        template = self.tmp / "template"
        write(template, "config", f"path = {template}/repo\n")
        write_exec(template / "tool", f"#!/bin/sh\necho {template}\n")
        binary = template / "blob"
        binary.write_bytes(b"\0" + str(template).encode())
        (template / "link").symlink_to("config")
        real_run = subprocess.run

        def check_tree(root):
            self.assertEqual((root / "config").read_text(), f"path = {root}/repo\n")
            self.assertEqual(self.output(root / "tool"), f"{root}\n")
            self.assertEqual((root / "blob").read_bytes(), binary.read_bytes())
            self.assertEqual(os.readlink(root / "link"), "config")

        with self.subTest("clone"):
            root = self.tmp / "clone"
            with mock.patch("tests.helpers.subprocess.run", wraps=real_run) as run:
                clone_fixture(template, root)
            if sys.platform == "darwin":
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0], ["cp", "-c", "-R", str(template), str(root)])
            else:
                run.assert_not_called()
            check_tree(root)
            entry = helpers.script_store() / hashlib.sha256((root / "tool").read_bytes()).hexdigest()
            self.assertEqual(os.stat(root / "tool").st_ino, os.stat(entry).st_ino)  # still a shared hard link
        with self.subTest("fallback"):
            root = self.tmp / "fallback"

            def failing(cmd, *a, **kw):
                root.mkdir(exist_ok=True)  # a partial copy that the fallback must remove
                (root / "partial").write_text("x")
                return subprocess.CompletedProcess(cmd, 1, b"", b"")

            with mock.patch("tests.helpers.subprocess.run", side_effect=failing) as run:
                clone_fixture(template, root)
            if sys.platform == "darwin":
                run.assert_called_once()
            else:
                run.assert_not_called()
            check_tree(root)
            self.assertFalse((root / "partial").exists())

    def test_clone_fixture_skips_vanishing_lock_files(self):
        template, root = self.tmp / "template", self.tmp / "root"
        write(template, "a/keep", f"path = {template}/repo\n")
        write(template, "a/x.lock", "")
        write(template, "a/objects/maintenance.lock", "")
        real_scandir = os.scandir
        lock = template / "a" / "x.lock"

        def scandir(path):
            with real_scandir(path) as it:
                entries = list(it)  # listed before the lock vanishes, as in the race
            if os.fspath(path) == str(template / "a"):
                lock.unlink()
            return contextlib.nullcontext(entries)

        with mock.patch("tests.helpers.sys.platform", "linux"), mock.patch("os.scandir", scandir):
            try:
                clone_fixture(template, root)
            except (OSError, shutil.Error) as e:
                self.fail(f"a vanishing lock file broke the clone: {e}")
        self.assertEqual((root / "a" / "keep").read_text(), f"path = {root}/repo\n")
        self.assertEqual(list(root.rglob("*.lock")), [])


class CheckoutWorkspacesTest(unittest.TestCase):
    def test_a_test_process_does_not_see_the_workspaces_of_this_checkout(self):
        """A developer's checkout has workspaces and CI has none: a run must not differ between them."""
        with mock.patch.object(sys, "path", [str(helpers.BIN), *sys.path]):
            import flowy_config
        self.assertEqual(no_workspaces.HIDDEN, helpers.BIN.parent / "workspaces")
        with tempfile.TemporaryDirectory() as d:
            registry = pathlib.Path(d).resolve()
            (registry / "ws").mkdir()
            (registry / "ws" / "flowy.yaml").write_text("")
            self.assertEqual(list(flowy_config.workspaces(registry)), ["ws"])
            with mock.patch.object(no_workspaces, "HIDDEN", registry):
                self.assertEqual(flowy_config.workspaces(registry), {})
                with mock.patch.object(flowy_config, "WSROOT", registry):
                    self.assertEqual(flowy_config.workspaces(), {})

if __name__ == "__main__":
    unittest.main()


class StateHelperTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()

    def test_read_and_write_state_round_trip(self):
        data = {"feature": "f", "tasks": {"1": {"stage": "todo", "session": "s", "worktree": "/w"}},
                "needs": [{"id": "n", "to": "x"}], "repo": "/r"}
        write_state(self.tmp, data)
        self.assertEqual(read_state(self.tmp), data)
        self.assertEqual(state_path(self.tmp), self.tmp / "state.json")
        text = (self.tmp / "state.json").read_text(encoding="utf-8")  # raw-state-ok
        self.assertEqual(text, json.dumps(flowy_statefile.strip(data), indent=1) + "\n")
        local = json.loads((self.tmp / "state.local.json").read_text(encoding="utf-8"))
        self.assertEqual(local["dir"], os.path.realpath(self.tmp))
        self.assertIsInstance(local["device"], str)
        self.assertRegex(local["device"], r"^[0-9a-f]{32}$")
        self.assertEqual((local["repo"], local["tasks"], local["needs"]),
                         ("/r", {"1": {"session": "s", "worktree": "/w"}}, {"n": {"to": "x"}}))
        for key in ("repo", "session", "worktree", "to"):
            self.assertNotIn(f'"{key}"', text)  # the JSON key ('todo' contains 'to')
        self.assertFalse((self.tmp / "state.json.tmp").exists())
        other = dict(data, feature="g")
        write_state(str(self.tmp), other, home=self.tmp)
        self.assertEqual(read_state(str(self.tmp), home=self.tmp), other)
        self.assertEqual(state_path(str(self.tmp)), self.tmp / "state.json")
        with self.assertRaises(FileNotFoundError):
            read_state(self.tmp / "missing")

    def test_tests_use_state_helper(self):
        patterns = [re.compile(r"state\.json[\"')]*\)?\.(read_text|write_text)"),
                    re.compile(r"write\([^,]+,\s*f?[\"'][^\"']*state\.json[\"']"),
                    re.compile(r"os\.replace\([^)]*state\.json")]
        found = []
        for path in sorted(pathlib.Path(__file__).parent.glob("*.py")):
            if path.name in ("state_helper.py", "test_helpers.py"):
                continue
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if line.rstrip().endswith("# raw-state-ok"):
                    continue
                if any(p.search(line) for p in patterns):
                    found.append(f"{path.name}:{n}: {line.strip()}")
        self.assertEqual(found, [], "tests read and write feature state through tests/state_helper.py")
