"""Tests for bin/flowy_version.py and the `flowy version` / `flowy upgrade-notes` commands."""
import contextlib
import io
import json
import os
import pathlib
import re
import subprocess
import tempfile
import time
import unittest
from unittest import mock

from tests.helpers import BIN, load_version_module, write

mod = load_version_module()

SECTION = "## {v} - {d}\n\nsummary\n\n### Upgrade\n{steps}\n\n"


def sec(v, steps, d="2026-03-01"):
    return SECTION.format(v=v, d=d, steps="\n".join(f"- {s}" for s in steps))


def CL(*sections):
    return "# Changelog\n\n" + "".join(sections)


def git(cwd, *args):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    subprocess.run(["git", "-C", str(cwd), *args], check=True, capture_output=True, env=env)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name) / "root"
        self.root.mkdir()
        self.home = pathlib.Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(self.home), "FLOWY_VERSION_ROOT": str(self.root),
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
        }

    def call(self, *argv):
        """Run main() in-process with the test env; returns (code, stdout, stderr)."""
        out, err = io.StringIO(), io.StringIO()
        old = os.environ.copy()
        os.environ.clear()
        os.environ.update(self.env)
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                try:
                    code = mod.main(list(argv))
                except SystemExit as e:
                    code = e.code
        finally:
            os.environ.clear()
            os.environ.update(old)
        return code or 0, out.getvalue(), err.getvalue()

    def files(self, version, changelog=None):
        write(self.root, "VERSION", version)
        if changelog is not None:
            write(self.root, "CHANGELOG.md", changelog)

    def assertFails(self, argv, keyword):
        code, out, err = self.call(*argv)
        self.assertEqual(code, 2, (argv, out, err))
        self.assertNotIn("Traceback", err)
        self.assertNotIn("not implemented", err)
        self.assertTrue(err.startswith("flowy: "), err)
        self.assertIn(keyword, err)
        self.assertEqual(len(err.strip().splitlines()), 1, err)


class VersionTest(Base):
    def test_version_plain(self):
        self.files(" 1.2.3 \n")
        code, out, _ = self.call("version")
        self.assertEqual((code, out), (0, "flowy 1.2.3\n"))

    def test_version_sha_when_off_tag(self):
        self.files("1.2.3\n")
        git(self.root, "init", "-q")
        git(self.root, "add", "VERSION")
        git(self.root, "commit", "-q", "-m", "one")
        code, out, _ = self.call("version")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"^flowy 1\.2\.3\+[0-9a-f]{7}\n$")  # no tag at all
        git(self.root, "tag", "v1.2.3")
        self.assertEqual(self.call("version")[1], "flowy 1.2.3\n")  # on the tagged commit
        write(self.root, "x", "x")
        git(self.root, "add", "x")
        git(self.root, "commit", "-q", "-m", "two")
        self.assertRegex(self.call("version")[1], r"^flowy 1\.2\.3\+[0-9a-f]{7}\n$")

    def test_version_invalid(self):
        for content in ("v1.2", "1.2.3-rc1", "", None):
            with self.subTest(content=content):
                (self.root / "VERSION").unlink(missing_ok=True)
                if content is not None:
                    self.files(content)
                self.assertFails(["version"], "VERSION")


class NotesTest(Base):
    def full(self):
        self.files("0.3.0\n", CL(sec("0.3.0", ["run flowy init", "add key x"]), sec("0.2.0", ["none"]), sec("0.1.0", ["step C"])))

    def test_notes_range_oldest_first(self):
        self.full()
        code, out, _ = self.call("upgrade-notes", "--from", "0.1.0", "--to", "0.3.0")
        self.assertEqual(code, 0)
        self.assertEqual(out.splitlines(), ["0.3.0:", "  - run flowy init", "  - add key x"])
        self.assertFails(["upgrade-notes", "--from", "0.0.5"], "0.0.5")

    def test_notes_oldest_first_multiple(self):
        self.files("0.3.0\n", CL(sec("0.3.0", ["b"]), sec("0.2.0", ["a"]), sec("0.1.0", ["none"])))
        _, out, _ = self.call("upgrade-notes", "--from", "0.1.0")
        self.assertEqual(out.splitlines(), ["0.2.0:", "  - a", "0.3.0:", "  - b"])

    def test_notes_default_range_empty(self):
        self.files("0.3.0\n", CL(sec("0.3.0", ["x"]), sec("0.1.0", ["none"])))
        self.assertEqual(self.call("upgrade-notes")[1:], ("nothing to do\n", ""))
        self.assertEqual(self.call("upgrade-notes")[0], 0)

    def test_notes_all_none(self):
        self.files("0.3.0\n", CL(sec("0.3.0", ["none"]), sec("0.2.0", ["none"]), sec("0.1.0", ["x"])))
        code, out, _ = self.call("upgrade-notes", "--from", "0.1.0")
        self.assertEqual((code, out), (0, "nothing to do\n"))

    def test_notes_errors(self):
        good = CL(sec("0.3.0", ["a"]), sec("0.1.0", ["b"]))
        self.files("0.3.0\n", good)
        code, out, _ = self.call("upgrade-notes", "--from", "0.1.0")  # positive control
        self.assertEqual((code, out.splitlines()), (0, ["0.3.0:", "  - a"]))
        cases = {
            "from>to": (good, ["--from", "0.3.0", "--to", "0.1.0"], "--from"),
            "not in changelog": (good, ["--from", "0.1.0", "--to", "0.2.0"], "0.2.0"),
            "v heading": (CL(sec("0.3.0", ["a"]), "## v0.2.0 - 2026-03-01\n\n### Upgrade\n- a\n\n"), ["--from", "0.1.0"], "## v0.2.0"),
            "out of order": (CL(sec("0.1.0", ["a"]), sec("0.3.0", ["b"])), ["--from", "0.1.0"], "order"),
            "duplicate": (CL(sec("0.3.0", ["a"]), sec("0.3.0", ["b"]), sec("0.1.0", ["c"])), ["--from", "0.1.0"], "duplicate"),
            "no upgrade list": (CL("## 0.3.0 - 2026-03-01\n\nsummary only\n\n", sec("0.1.0", ["c"])), ["--from", "0.1.0"], "Upgrade"),
            "empty upgrade list": (CL("## 0.3.0 - 2026-03-01\n\n### Upgrade\n\n", sec("0.1.0", ["c"])), ["--from", "0.1.0"], "Upgrade"),
            "none mixed with items": (CL("## 0.3.0 - 2026-03-01\n\n### Upgrade\n- none\n- x\n\n", sec("0.1.0", ["c"])), ["--from", "0.1.0"], "none"),
        }
        for name, (text, args, keyword) in cases.items():
            with self.subTest(name):
                self.files("0.3.0\n", text)
                self.assertFails(["upgrade-notes", *args], keyword)
        with self.subTest("missing changelog"):
            (self.root / "CHANGELOG.md").unlink()
            self.assertFails(["upgrade-notes", "--from", "0.1.0"], "CHANGELOG")

    def test_notes_default_from_is_acked_downgrade(self):
        self.files("0.2.0\n", CL(sec("0.3.0", ["a"]), sec("0.2.0", ["b"]), sec("0.1.0", ["c"])))
        write(self.home, ".config/flowy/state.json", json.dumps({"acked": "0.3.0"}))  # raw-state-ok
        code, out, _ = self.call("upgrade-notes")
        self.assertEqual((code, out), (0, "nothing to do (acknowledged 0.3.0 is newer than installed 0.2.0)\n"))
        self.assertFails(["upgrade-notes", "--from", "0.3.0", "--to", "0.2.0"], "--from")

    def test_notes_default_from_is_acked(self):
        self.files("0.3.0\n", CL(sec("0.3.0", ["a"]), sec("0.2.0", ["b"]), sec("0.1.0", ["c"])))
        write(self.home, ".config/flowy/state.json", json.dumps({"acked": "0.1.0"}))  # raw-state-ok
        self.assertEqual(self.call("upgrade-notes")[1].splitlines(), ["0.2.0:", "  - b", "0.3.0:", "  - a"])

    def test_notes_corrupt_state_is_ignored(self):
        self.files("0.3.0\n", CL(sec("0.3.0", ["a"])))
        write(self.home, ".config/flowy/state.json", "{nope")  # raw-state-ok
        self.assertEqual(self.call("upgrade-notes")[:2], (0, "nothing to do\n"))


class BinTest(Base):
    def test_bin_flowy_version(self):
        write(self.root, "VERSION", "0.3.0\n")
        write(self.root, "CHANGELOG.md", CL(sec("0.3.0", ["a"]), sec("0.1.0", ["none"])))
        for args, expect in ((["version"], "flowy 0.3.0\n"), (["upgrade-notes", "--from", "0.1.0"], "0.3.0:\n  - a\n")):
            with self.subTest(args=args):
                r = subprocess.run([str(BIN / "flowy"), *args], env=self.env, capture_output=True, text=True, timeout=60)
                self.assertEqual((r.returncode, r.stdout), (0, expect), r.stderr)


class ParseTest(unittest.TestCase):
    def test_parse(self):
        entries = mod.parse_changelog(CL(sec("0.2.0", ["a", "b"], "2026-02-02"), sec("0.1.0", ["none"], "2026-01-01")))
        self.assertEqual(entries, [("0.2.0", "2026-02-02", ["a", "b"]), ("0.1.0", "2026-01-01", [])])


class ChangelogBodyTest(unittest.TestCase):
    def test_changelog_body(self):
        text = CL(sec("1.2.0", ["run flowy init"]), sec("1.1.0", ["none"]))
        self.assertEqual(mod.changelog_body(text, "1.2.0"), "summary\n\n### Upgrade\n- run flowy init")
        empty = CL("## 1.3.0 - 2026-04-01\n\n\n", sec("1.2.0", ["a"]))
        self.assertEqual(mod.changelog_body(empty, "1.3.0"), "")
        with self.assertRaises(ValueError):
            mod.changelog_body(text, "9.9.9")


class RunGitBoundedTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)

    def test_run_git_bounded_kills_group(self):
        pidfile = self.tmp / "child.pid"
        write(self.tmp, "fake/git", f"#!/bin/sh\nsleep 30 &\necho $! > '{pidfile}'\nwait\n").chmod(0o755)
        with mock.patch.dict(os.environ, {"PATH": f"{self.tmp / 'fake'}:/usr/bin:/bin"}):
            start = time.monotonic()
            with self.assertRaises(TimeoutError):
                mod.run_git_bounded(self.tmp, ["ls-remote"], 5)  # the fake git must record its child first, even under load
        self.assertLess(time.monotonic() - start, 8)
        child = None
        wait_until = time.monotonic() + 10
        while child is None and time.monotonic() < wait_until:
            try:
                child = int(pidfile.read_text().strip())
            except (FileNotFoundError, ValueError):
                time.sleep(0.05)
        if child is None:
            self.fail("child.pid was never written")
        deadline = time.monotonic() + 1
        with self.assertRaises(ProcessLookupError):
            while time.monotonic() < deadline:
                os.kill(child, 0)
                time.sleep(0.05)

    def test_run_git_bounded_ok_and_error(self):
        git(self.tmp, "init")
        self.assertEqual(mod.run_git_bounded(self.tmp, ["rev-parse", "--is-inside-work-tree"], 10), "true")
        with self.assertRaises(OSError):
            mod.run_git_bounded(self.tmp, ["rev-parse", "nope"], 10)


if __name__ == "__main__":
    unittest.main()
