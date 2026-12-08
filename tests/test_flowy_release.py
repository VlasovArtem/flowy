"""Tests for bin/flowy-release."""
import importlib.util
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader

from tests.helpers import BIN, write
from tests.test_flowy_version import CL, sec


def load_release_module():
    loader = SourceFileLoader("flowy_release", str(BIN / "flowy-release"))
    spec = importlib.util.spec_from_loader("flowy_release", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class ReleaseTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.root = self.tmp / "root"
        self.origin = self.tmp / "origin.git"
        self.home = self.tmp / "home"
        self.cwd = self.tmp / "elsewhere"
        for d in (self.root, self.origin, self.home, self.cwd):
            d.mkdir()
        self.env = {
            "PATH": os.environ["PATH"], "HOME": str(self.home), "FLOWY_VERSION_ROOT": str(self.root),
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
        }
        self.git(self.origin, "init", "--bare")
        self.init_repo(self.root)
        write(self.root, "VERSION", "1.2.0\n")
        write(self.root, "CHANGELOG.md", CL(sec("1.2.0", ["run flowy init"]), sec("1.1.0", ["none"], "2026-02-01")))
        self.commit("release 1.2.0")
        self.git(self.root, "remote", "add", "origin", str(self.origin))

    def git(self, cwd, *args):
        r = subprocess.run(["git", "-C", str(cwd), *args], env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, f"git {args}: {r.stderr}")
        return r.stdout.strip()

    def init_repo(self, path):
        self.git(path, "init")
        self.git(path, "symbolic-ref", "HEAD", "refs/heads/main")

    def commit(self, msg):
        self.git(self.root, "add", "-A")
        self.git(self.root, "commit", "--allow-empty", "-m", msg)

    def release(self, *args, cwd=None):
        return subprocess.run([sys.executable, "-I", str(BIN / "flowy-release"), *args], cwd=cwd or self.cwd,
                              env=self.env, capture_output=True, text=True, timeout=60)

    def sha(self):
        return self.git(self.root, "rev-parse", "--short=7", "HEAD")

    def tags(self, repo=None):
        return self.git(repo or self.root, "tag")

    def ok(self, *args, **kw):
        r = self.release(*args, **kw)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def assert_refused(self, r, reason):
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        lines = r.stderr.splitlines()
        self.assertEqual(len(lines), 1, r.stderr)
        self.assertTrue(lines[0].startswith("flowy-release: "), r.stderr)
        self.assertIn(reason, lines[0])

    def hook(self):
        p = write(self.origin, "hooks/pre-receive", "#!/bin/sh\nexit 1\n")
        p.chmod(0o755)
        return p

    def test_release_creates_annotated_tag(self):
        out = self.ok()
        self.assertEqual(out, f"tagged v1.2.0 at {self.sha()}\npush with: git push origin v1.2.0\n")
        self.assertEqual(self.git(self.root, "cat-file", "-t", "v1.2.0"), "tag")
        self.assertEqual(self.git(self.root, "rev-parse", "v1.2.0^{commit}"), self.git(self.root, "rev-parse", "HEAD"))
        self.assertEqual(self.tags(self.origin), "")

    def test_release_empty_body_message(self):
        mod = load_release_module()
        self.assertEqual(mod.tag_message("1.2.0", ""), "flowy 1.2.0")
        self.assertEqual(mod.tag_message("1.2.0", "x"), "flowy 1.2.0\n\nx")

    def test_release_from_other_cwd(self):
        self.init_repo(self.cwd)
        self.git(self.cwd, "commit", "--allow-empty", "-m", "other")
        self.ok()
        self.assertEqual(self.tags(), "v1.2.0")
        self.assertEqual(self.tags(self.cwd), "")

    def test_release_message_keeps_upgrade_lines(self):
        self.ok()
        message = self.git(self.root, "tag", "-l", "--format=%(contents)", "v1.2.0")
        self.assertIn("### Upgrade", message)
        self.assertIn("- run flowy init", message)

    def test_release_push(self):
        out = self.ok("--push")
        self.assertEqual(out.splitlines(), [f"tagged v1.2.0 at {self.sha()}", "pushed v1.2.0"])
        self.assertEqual(self.git(self.origin, "rev-parse", "v1.2.0"), self.git(self.root, "rev-parse", "v1.2.0"))

    def test_release_push_failure_keeps_tag(self):
        self.hook()
        r = self.release("--push")
        self.assertEqual((r.returncode, r.stderr), (2, "flowy-release: push failed\n"))
        self.assertEqual(self.tags(), "v1.2.0")
        self.assertEqual(self.tags(self.origin), "")

    def test_release_push_retry_pushes_only(self):
        hook = self.hook()
        self.assertEqual(self.release("--push").returncode, 2)
        before = self.git(self.root, "rev-parse", "v1.2.0")
        hook.unlink()
        self.assertEqual(self.ok("--push"), "pushed v1.2.0\n")
        self.assertEqual(self.git(self.origin, "rev-parse", "v1.2.0"), before)
        self.assertEqual(self.git(self.root, "rev-parse", "v1.2.0"), before)

    def test_release_push_retry_already_on_origin(self):
        self.ok("--push")
        before = self.git(self.root, "rev-parse", "v1.2.0")
        self.assertEqual(self.ok("--push"), "pushed v1.2.0 (already on origin)\n")
        self.assertEqual(self.git(self.root, "rev-parse", "v1.2.0"), before)

    def test_release_refuses(self):
        def bad_version():
            write(self.root, "VERSION", "1.2\n")
            self.commit("bad version")

        def no_changelog():
            (self.root / "CHANGELOG.md").unlink()
            self.commit("no changelog")

        def malformed_changelog():
            write(self.root, "CHANGELOG.md", "# Changelog\n\n## next\n")
            self.commit("malformed")

        def version_mismatch():
            write(self.root, "CHANGELOG.md", CL(sec("1.1.0", ["none"])))
            self.commit("mismatch")

        def modified_file():
            write(self.root, "VERSION", "1.2.0\n\n")

        def not_a_repo():
            plain = self.tmp / "plain"
            write(plain, "VERSION", "1.2.0\n")
            write(plain, "CHANGELOG.md", CL(sec("1.2.0", ["none"])))
            self.env["FLOWY_VERSION_ROOT"] = str(plain)

        def detached():
            self.git(self.root, "checkout", "--detach")

        def other_branch():
            self.git(self.root, "checkout", "-b", "dev")

        def old_local_tag():
            self.git(self.root, "tag", "-a", "-m", "old", "v1.2.0")
            self.commit("newer")

        def tag_on_origin():
            clone = self.tmp / "clone"
            self.git(self.root, "push", "origin", "main")
            self.git(self.tmp, "clone", str(self.origin), str(clone))
            self.git(clone, "tag", "-a", "-m", "theirs", "v1.2.0", "origin/main")
            self.git(clone, "push", "origin", "v1.2.0")

        def no_origin():
            self.git(self.root, "remote", "remove", "origin")

        def lightweight_tag_at_head():
            self.git(self.root, "tag", "v1.2.0")

        def changelog_not_utf8():
            (self.root / "CHANGELOG.md").write_bytes(b"# Changelog\n\xff\n")
            self.commit("not utf-8")

        def unreachable_origin():
            self.git(self.root, "remote", "set-url", "origin", str(self.tmp / "nope.git"))

        cases = [
            (bad_version, (), "VERSION"),
            (no_changelog, (), "cannot read CHANGELOG.md"),
            (changelog_not_utf8, (), "cannot read CHANGELOG.md"),
            (malformed_changelog, (), "CHANGELOG.md"),
            (version_mismatch, (), "newest CHANGELOG section is 1.1.0"),
            (modified_file, (), "uncommitted changes"),
            (not_a_repo, (), "not a git repository"),
            (detached, (), "detached HEAD"),
            (other_branch, (), "on branch dev"),
            (old_local_tag, (), "tag v1.2.0 already exists"),
            (old_local_tag, ("--push",), "tag v1.2.0 already exists"),
            (lightweight_tag_at_head, ("--push",), "tag v1.2.0 already exists"),
            (tag_on_origin, ("--push",), "already exists on origin"),
            (no_origin, ("--push",), "cannot reach origin"),
            (unreachable_origin, ("--push",), "cannot reach origin"),
        ]
        for i, (arrange, args, reason) in enumerate(cases):
            with self.subTest(case=arrange.__name__, args=args):
                if i:
                    self.doCleanups()
                    self.setUp()
                arrange()
                before = self.tags()
                origin_before = self.tags(self.origin)
                self.assert_refused(self.release(*args), reason)
                self.assertEqual(self.tags(), before)
                self.assertEqual(self.tags(self.origin), origin_before)
                if arrange in (old_local_tag, lightweight_tag_at_head):
                    self.assertEqual(self.tags(self.origin), "")

    def test_release_untracked_file_ok(self):
        write(self.root, "scratch.txt", "x")
        self.ok()
        self.assertEqual(self.tags(), "v1.2.0")

    def test_release_dry_run(self):
        self.assertEqual(self.ok("--dry-run"), f"would tag v1.2.0 at {self.sha()}\n")
        self.assertEqual(self.tags(), "")

    def test_release_dry_run_fails_check(self):
        self.git(self.root, "checkout", "-b", "dev")
        self.assert_refused(self.release("--dry-run"), "on branch dev")
        self.assertEqual(self.tags(), "")

    def test_version_clean_after_release(self):
        self.ok()
        r = subprocess.run([sys.executable, "-I", str(BIN / "flowy_version.py"), "version"], cwd=self.cwd,
                           env=self.env, capture_output=True, text=True, timeout=60)
        self.assertEqual((r.returncode, r.stdout), (0, "flowy 1.2.0\n"), r.stderr)


if __name__ == "__main__":
    unittest.main()
