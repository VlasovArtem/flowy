import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests.helpers import BIN, write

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
        self.other = tempfile.TemporaryDirectory()
        self.addCleanup(self.other.cleanup)
        self.out = pathlib.Path(self.other.name).resolve()
        self.repo = self.out / "svc"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        write(self.repo, "scripts/build.sh", "#!/bin/sh\n")
        git(self.repo, "add", "scripts/build.sh")
        git(self.repo, "commit", "-q", "-m", "init")

    def run_check(self, lines, linked=(), repo=None, base="main", raw=None):
        y = write(self.out, "a/ws/flowy.yaml", raw if raw is not None else yaml_of(lines))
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
        # no {pkgs}/{name}: the whole text counts, so operators after ${VAR} or {{x}} are found
        for command in ("go test ${FLAGS} ./... && go vet", "docker inspect -f {{.S}} x | grep y"):
            with self.subTest(command=command):
                self.assertEqual([f[:2] for f in self.one("build", f"'{command}'")], [("FAIL", "build")])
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

        # env assignment prefix and ~ are skipped / expanded
            self.assertEqual(self.one("build", "CGO_ENABLED=0 mytool x"), [])
            with patch.dict(os.environ, {"HOME": str(stub)}):
                self.assertEqual(self.one("build", "~/mytool x"), [])
            # a committed relative symlink pointing outside the repo is checked like an absolute path
            (self.repo / "scripts/tool").symlink_to(self.out / "tools" / "t.sh")
            git(self.repo, "add", "scripts/tool")
            git(self.repo, "commit", "-q", "-m", "link")
            self.assertEqual(self.one("build", "scripts/tool"), [])
            # duplicate generate names: only the first entry is checked
            got = self.run_check(["generate:", "  - name: p", "    run: scripts/build.sh", "  - name: p",
                                  "    run: scripts/nope.sh"])
            self.assertEqual(got, [])
        # base ref: tracked means committed on the base branch
        git(self.repo, "branch", "-M", "main")
        git(self.repo, "checkout", "-q", "-b", "feat")
        write(self.repo, "scripts/only-feat.sh", "")
        git(self.repo, "add", "scripts/only-feat.sh")
        git(self.repo, "commit", "-q", "-m", "feat")
        got = self.one("build", "scripts/only-feat.sh", base="main")
        self.assertEqual([f[:2] for f in got], [("FAIL", "build")], got)
        self.assertEqual(self.one("build", "scripts/only-feat.sh", base="no-such-ref"), [])
        # origin/<base> wins over the local base
        git(self.repo, "update-ref", "refs/remotes/origin/feat", "HEAD")
        git(self.repo, "update-ref", "refs/remotes/origin/main", "main")
        self.assertEqual([f[:2] for f in self.one("build", "scripts/only-feat.sh", base="main")], [("FAIL", "build")])
        git(self.repo, "update-ref", "refs/remotes/origin/main", "HEAD")
        self.assertEqual(self.one("build", "scripts/only-feat.sh", base="main"), [])

    def test_absolute_paths(self):
        link = self.out / "link"
        link.symlink_to(self.repo)
        wt = self.out / ".worktrees" / "wt1"
        wt.mkdir(parents=True)
        wt2 = self.out / "a" / ".worktrees" / "wt2"  # the workspace's worktrees: <ws dir>/../.worktrees
        wt2.mkdir(parents=True)
        (self.repo / "bin").mkdir()
        (self.repo / "bin/python").symlink_to(shutil.which("python3"))  # .venv/bin/python layout
        linked = pathlib.Path(tempfile.mkdtemp(dir=self.out))
        outside = write(self.out, "tools/ok.sh", "")
        outside.chmod(outside.stat().st_mode | stat.S_IXUSR)
        for command in (f"{self.repo}/scripts/build.sh", f"{wt}/x.sh", f"{link}/scripts/build.sh",
                        f"{linked}/y.sh", f"{wt2}/x.sh", f"{self.repo}/bin/python -m x"):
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
        # run and pkgs both strings: both are checked
        got = self.run_check(["unit:", "  run: scripts/build.sh", "  pkgs: scripts/nope.sh {pkgs}"])
        self.assertEqual([f[:2] for f in got], [("FAIL", "unit")], got)
        self.assertEqual(self.run_check(["unit:", "  run: scripts/build.sh", "  pkgs: scripts/build.sh {pkgs}"]), [])
        # NUL in a command
        got = self.run_check([], raw='repo: x\ncommands:\n  build: "a\\0b"\n')
        self.assertEqual([f[:3] for f in got], [("WARN", "build", "unsupported command shape")], got)
        for raw in (yaml_of(["build: [a, b]"]), yaml_of(["build: {run: [a], pkgs: b}"])):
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

    def test_test_lines_wording_and_cap(self):
        commands = {"test_one": "mytest {pkgs}.{name}", "unit": {"run": "mytest-all", "pkgs": "mytest {pkgs}"},
                    "integration": "mytest-int"}
        lines = flowy_wscmds.test_lines(commands)
        self.assertEqual(len(lines), 3, lines)
        self.assertEqual(lines[0], "Run one test with: `mytest {pkgs}.{name}`")
        self.assertTrue(lines[1].startswith("Full suites:"), lines[1])
        self.assertIn("`mytest-all`", lines[1])
        self.assertIn("`mytest-int`", lines[1])
        self.assertIn("unittest discover", lines[2])
        self.assertIn("validate step", lines[2])
        self.assertIn("helper that many test files use", lines[2])
        # the {pkgs} form of unit is not named as the run form
        self.assertNotIn("mytest {pkgs}`", lines[1])
        # only the configured full suite is named
        only = flowy_wscmds.test_lines({"integration": "mytest-int"})
        self.assertEqual(len(only), 2, only)
        self.assertIn("`mytest-int`", only[0])
        self.assertNotIn("mytest-all", " ".join(only))
        self.assertIn("unittest discover", only[1])

    def test_test_lines_skip_missing_blank_unsafe(self):
        for commands in ({}, {"test_one": None, "unit": None, "integration": None},
                         {"test_one": "   ", "unit": "  ", "integration": {"run": " "}},
                         {"unit": {"run": None}}):
            with self.subTest(commands=commands):
                self.assertEqual(flowy_wscmds.test_lines(commands), [])
                for role in ("implementer", "fixer", "coordinator"):
                    self.assertEqual(flowy_wscmds.test_grants(commands, role), [])
        # unsafe unit/integration: no line, no rule
        unsafe = {"unit": 'sh -c "x && y"', "integration": "a | b"}
        self.assertEqual(flowy_wscmds.test_lines(unsafe), [])
        for role in ("implementer", "fixer", "coordinator"):
            self.assertEqual(flowy_wscmds.test_grants(unsafe, role), [])
        # a safe unit next to an unsafe integration: only the unit is named, the ban sentence stays
        mixed = {"unit": "mytest-all", "integration": "x; y"}
        lines = flowy_wscmds.test_lines(mixed)
        self.assertEqual(len(lines), 2, lines)
        self.assertIn("`mytest-all`", lines[0])
        self.assertNotIn("x; y", " ".join(lines))
        self.assertIn("Bash(mytest-all)", flowy_wscmds.test_grants(mixed, "fixer"))
        # unsafe test_one: first-word fallback for implementer and fixer, none for the coordinator
        odd = {"test_one": 'python3 -c "x" {pkgs}'}
        for role in ("implementer", "fixer"):
            self.assertEqual(flowy_wscmds.test_grants(odd, role), ["Bash(python3 *)"])
        self.assertEqual(flowy_wscmds.test_grants(odd, "coordinator"), [])
        self.assertEqual(flowy_wscmds.test_grants(odd, "reviewer"), [])
        # no full-suite lines: no ban sentence either
        self.assertEqual(flowy_wscmds.test_lines(odd), ['Run one test with: `python3 -c "x" {pkgs}`'])
        # safe forms: run and pkgs forms of unit/integration are granted; other roles get nothing
        safe = {"test_one": "mytest {pkgs}.{name}", "unit": {"run": "mytest-all", "pkgs": "mytest {pkgs}"},
                "integration": {"run": "mytest-int", "pkgs": "mytest-i {pkgs}"}}
        for role in ("implementer", "fixer", "coordinator"):
            got = flowy_wscmds.test_grants(safe, role)
            for rule in ("Bash(mytest *)", "Bash(mytest-all)", "Bash(mytest-int)", "Bash(mytest-i *)"):
                self.assertIn(rule, got, (role, got))
        self.assertEqual(flowy_wscmds.test_grants(safe, "reviewer"), [])
        self.assertEqual(flowy_wscmds.test_grants(safe, "custom"), [])


if __name__ == "__main__":
    unittest.main()


class UnsafeSuiteTest(unittest.TestCase):
    def test_redirect_background_and_template_tail_rejected(self):
        import flowy_wscmds as w
        for cmds in ({"unit": "runner > results.log"}, {"integration": "integration & wait"},
                     {"unit": {"pkgs": "runner {pkgs} && other"}}):
            for role in ("fixer", "coordinator"):
                self.assertEqual(w.test_grants(cmds, role), [], cmds)
            self.assertEqual(w.test_lines(cmds), [], cmds)

    def test_ungrantable_test_one_not_advertised(self):
        import flowy_wscmds as w
        cmds = {"test_one": 'ENV=yes runner -k "{name}"'}
        self.assertEqual(w.test_grants(cmds, "fixer"), [])
        self.assertEqual(w.test_lines(cmds), [])
