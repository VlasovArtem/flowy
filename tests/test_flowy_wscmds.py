import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests.helpers import BIN, git_repo, write

sys.path.insert(0, str(BIN))
import flowy_wscmds  # noqa: E402

QUOTE_FIX = "use a tracked script (e.g. scripts/build.sh) and put its path in flowy.yaml"
BLANK = "prefix before '{' is empty, cannot build an allow rule"


def git(repo, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=repo, check=True,
                   capture_output=True)


def yaml_of(commands):
    """flowy.yaml text of a commands mapping given as YAML-ish lines."""
    return "repo: x\ncommands:\n" + "".join(f"  {line}\n" for line in commands)


class WscmdsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = git_repo()
        self.addCleanup(self.tmp.cleanup)
        self.repo = pathlib.Path(self.tmp.name).resolve()
        write(self.repo, "scripts/build.sh", "#!/bin/sh\n")
        git(self.repo, "add", "scripts/build.sh")
        git(self.repo, "commit", "-q", "-m", "init")
        self.other = tempfile.TemporaryDirectory()
        self.addCleanup(self.other.cleanup)
        self.out = pathlib.Path(self.other.name).resolve()

    def run_check(self, lines, linked=(), repo=None, base="main", raw=None):
        y = write(self.out, "flowy.yaml", raw if raw is not None else yaml_of(lines))
        return flowy_wscmds.check(y, repo or self.repo, list(linked), base)

    def one(self, key, command, **kw):
        return self.run_check([f"{key}: {command}"], **kw)

    def test_allow_rule_unsafe(self):
        for command in ("sh -c 'a && b'", "a | b", "a; b", "x $(y)", "x `y`", "x (y)", 'x "y"', "a && b"):
            with self.subTest(command=command):
                got = self.one("build", f'"{command}"' if "'" in command else f"'{command}'")
                fails = [f for f in got if f[0] == "FAIL"]
                self.assertEqual(len(fails), 1, got)
                self.assertEqual(fails[0][1], "build")
                self.assertEqual(fails[0][3], QUOTE_FIX)
        # the prefix before { is what counts
        self.assertEqual(self.one("lint", "'make -C {pkgs}'"), [])
        got = self.run_check(["unit:", "  pkgs: 'sh -c \"x\" {pkgs}'"])
        self.assertEqual([f[:2] for f in got], [("FAIL", "unit")])
        self.assertEqual(got[0][3], QUOTE_FIX)
        # a quote after the { does not count
        self.assertEqual(self.run_check(["unit:", "  pkgs: 'go test {pkgs} -run \"x\"'"]), [])
        # blank prefix
        got = self.run_check(["unit:", "  pkgs: '{pkgs}'"])
        self.assertEqual(len(got), 1, got)
        self.assertEqual(got[0][:3], ("FAIL", "unit", BLANK))
        self.assertEqual(got[0][3], "start the command with a tool name")
        got = self.run_check(["test_one:", "  run: '{name}'"])
        self.assertEqual(got[0][:3], ("FAIL", "test_one", BLANK))

    def test_resolution(self):
        write(self.repo, "scripts/staged.sh", "")
        git(self.repo, "add", "scripts/staged.sh")
        write(self.repo, "scripts/untracked.sh", "")
        stub = self.out / "bin"
        stub.mkdir()
        tool = write(stub, "mytool", "#!/bin/sh\n")
        tool.chmod(tool.stat().st_mode | stat.S_IXUSR)
        path = f"{stub}:{os.environ.get('PATH', '')}"
        with patch.dict(os.environ, {"PATH": path}):
            self.assertEqual(self.one("build", "scripts/build.sh --fast"), [])
            self.assertEqual(self.one("build", "mytool run"), [])
            for key, command in (("build", "scripts/staged.sh"), ("lint", "scripts/untracked.sh"),
                                 ("unit", "scripts/missing.sh"), ("integration", "no-such-tool-xyz"),
                                 ("test_one", "../x/run.sh")):
                with self.subTest(command=command):
                    got = self.one(key, command)
                    self.assertEqual([f[:2] for f in got], [("FAIL", key)], got)
                    self.assertTrue(got[0][2] and got[0][3], got)
            # generate entries are named generate.<name>
            got = self.run_check(["build: scripts/build.sh", "generate:", "  - name: proto", "    run: scripts/nope.sh"])
            self.assertEqual([f[:2] for f in got], [("FAIL", "generate.proto")], got)

        # base ref: tracked means committed on the base branch
        git(self.repo, "branch", "-M", "main")
        git(self.repo, "checkout", "-q", "-b", "feat")
        write(self.repo, "scripts/only-feat.sh", "")
        git(self.repo, "add", "scripts/only-feat.sh")
        git(self.repo, "commit", "-q", "-m", "feat")
        got = self.one("build", "scripts/only-feat.sh", base="main")
        self.assertEqual([f[:2] for f in got], [("FAIL", "build")], got)
        self.assertEqual(self.one("build", "scripts/only-feat.sh", base="no-such-ref"), [])

    def test_absolute_paths(self):
        link = self.out / "link"
        link.symlink_to(self.repo)
        wt = self.repo.parent / ".worktrees" / "wt1"
        wt.mkdir(parents=True)
        self.addCleanup(lambda: wt.rmdir())
        self.addCleanup(lambda: wt.parent.rmdir() if not any(wt.parent.iterdir()) else None)
        linked = pathlib.Path(tempfile.mkdtemp(dir=self.out))
        outside = write(self.out, "tools/ok.sh", "")
        outside.chmod(outside.stat().st_mode | stat.S_IXUSR)
        for command in (f"{self.repo}/scripts/build.sh", f"{wt}/x.sh", f"{link}/scripts/build.sh",
                        f"{linked}/y.sh"):
            with self.subTest(command=command):
                got = self.one("build", command, linked=[linked])
                self.assertEqual([f[:2] for f in got], [("FAIL", "build")], got)
        self.assertEqual(self.one("build", str(outside), linked=[linked]), [])
        # a linked repo that does not exist is skipped
        self.assertEqual(self.one("build", str(outside), linked=[self.out / "gone"]), [])

    def test_edge_cases(self):
        for raw, key in ((yaml_of(["build: ''"]), "build"),
                         (yaml_of(["lint: {}"]), "lint"),
                         (yaml_of(["unit: {when: x}"]), "unit"),
                         (yaml_of(["generate:", "  - name: g", "    note: n"]), "generate.g")):
            with self.subTest(key=key):
                got = self.run_check([], raw=raw)
                self.assertEqual(got, [("WARN", key, "no command", "")], got)
        for raw in (yaml_of(["build: [a, b]"]), yaml_of(["build: {run: a, pkgs: b}"])):
            with self.subTest(raw=raw):
                got = self.run_check([], raw=raw)
                self.assertEqual([f[:3] for f in got], [("WARN", "build", "unsupported command shape")], got)
        got = self.run_check([], raw="repo: x\ncommands: [a]\n")
        self.assertEqual([f[:3] for f in got], [("WARN", "commands", "unsupported shape")], got)
        self.assertEqual(self.run_check([], raw="repo: x\n"), [])
        # one FAIL per key: the first problem wins
        got = self.one("build", "'scripts/missing.sh && y {x}'")
        self.assertEqual([f[:2] for f in got], [("FAIL", "build")], got)
        got = self.run_check(["build: \"sh -c 'a;b'\""], linked=[self.out])
        self.assertEqual(len([f for f in got if f[1] == "build"]), 1, got)
        # nothing is executed
        marker = self.out / "marker"
        self.run_check([f"build: touch {marker}", f"test_one: 'sh -c \"touch {marker}\"'"])
        self.assertFalse(marker.exists())

        # AC-9: not a git repo
        plain = pathlib.Path(tempfile.mkdtemp(dir=self.out))
        got = self.one("build", "scripts/build.sh", repo=plain)
        self.assertEqual([f[:2] for f in got], [("WARN", "build")], got)
        self.assertIn("cannot check tracking", got[0][2])
        # the other checks still run
        got = self.one("build", "'a && b'", repo=plain)
        self.assertEqual([f[:2] for f in got], [("FAIL", "build")], got)
        # a command that needs no tracking check raises no warning
        yq_dir = os.path.dirname(shutil.which("yq"))
        with patch.dict(os.environ, {"PATH": f"{yq_dir}:/usr/bin:/bin"}):
            self.assertEqual(self.one("build", "ls", repo=plain), [])


if __name__ == "__main__":
    unittest.main()
