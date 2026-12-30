"""bin/flowy_launch.py: a script is started through the interpreter of its `#!` line (ADR 0070)."""
import pathlib
import re
import tempfile
import unittest

from tests.helpers import BIN, ROOT
from tests.launch_shim import real_script_argv as script_argv


class ScriptArgvTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = pathlib.Path(tmp.name) / "script"

    def write(self, data, mode=0o755):
        self.path.write_bytes(data)
        self.path.chmod(mode)
        return script_argv(self.path)

    def test_interpreter_comes_first(self):
        p = str(self.path)
        for line, want in ((b"#!/bin/zsh\n", ["/bin/zsh", p]),
                           (b"#!/usr/bin/env python3\n", ["/usr/bin/env", "python3", p]),
                           (b"#! /bin/sh -e \nexit\n", ["/bin/sh", "-e", p]),
                           (b"#!/bin/sh", ["/bin/sh", p])):
            with self.subTest(line=line):
                self.assertEqual(self.write(line), want)

    def test_other_files_start_as_before(self):
        p = [str(self.path)]
        self.assertEqual(script_argv(self.path), p)  # missing: the start fails as before
        self.assertEqual(self.write(b"#!/bin/sh\n", 0o644), p)  # not executable: the same
        self.assertEqual(self.write(b"\xcf\xfa\xed\xfe"), p)
        self.assertEqual(self.write(b""), p)
        self.assertEqual(self.write(b"#!\n"), p)

    def test_no_flowy_script_is_started_by_path(self):
        start = re.compile(r'(?:\[|\bsh\(|run_capture\()str\([^\[\]]*?/ "(?:bin/)?flowy(?:-[a-z-]+)?"\)')
        found = []
        for folder in (BIN, ROOT / "tui", ROOT / "adapters"):
            for path in sorted(folder.rglob("*")):
                if not path.is_file() or "__pycache__" in path.parts or not (
                        path.suffix == ".py" or path.read_bytes()[:40].startswith(b"#!/usr/bin/env python3")):
                    continue
                for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    if start.search(line):
                        found.append(f"{path.relative_to(ROOT)}:{n}: {line.strip()}")
        allowed = ("bin/flowy_actions.py",)  # the command line of a terminal session: one start per task page
        self.assertEqual([f for f in found if not f.startswith(allowed)], [])


if __name__ == "__main__":
    unittest.main()
