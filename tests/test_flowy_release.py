"""Tests for bin/flowy-release."""
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader

from tests.helpers import BIN, load_version_module, write, write_exec
from tests.test_flowy_version import CL, sec


def load_release_module():
    loader = SourceFileLoader("flowy_release", str(BIN / "flowy-release"))
    spec = importlib.util.spec_from_loader("flowy_release", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


GREEN = '{"name": "ci", "status": "completed", "conclusion": "success"}\n'
GH_STUB = """#!{python}
import json, pathlib, subprocess, sys
tmp = pathlib.Path({tmp!r})
argv = sys.argv[1:]
with open(tmp / "gh.log", "a") as f:
    f.write(json.dumps(argv) + "\\n")
cfg = json.loads((tmp / "gh.json").read_text())
if argv[:1] == ["api"]:
    key = "api"
elif argv[:2] == ["release", "view"]:
    key = "view"
elif argv[:2] == ["release", "create"]:
    key = "create"
    r = subprocess.run(["git", "ls-remote", "origin", "refs/tags/v1.2.0"], capture_output=True, text=True)
    (tmp / "create.remote").write_text(r.stdout)
else:
    sys.stderr.write("stub gh: unexpected call\\n")
    sys.exit(9)
c = cfg[key]
sys.stdout.write(c.get("out", ""))
sys.stderr.write(c.get("err", ""))
sys.exit(c.get("rc", 0))
"""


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
        self.publish()
        self.gh_bin = self.tmp / "bin"
        self.gh_log = self.tmp / "gh.log"
        write_exec(self.gh_bin / "gh", GH_STUB.format(python=sys.executable, tmp=str(self.tmp)))
        self.env["PATH"] = f"{self.gh_bin}{os.pathsep}{os.environ['PATH']}"
        self.gh_config()

    def publish(self):
        """Push main to the bare origin, as a release commit is before it is tagged."""
        self.git(self.root, "push", "origin", "main")

    def gh_config(self, **answers):
        """Answers of the stub gh: api (check runs), view, create; each {"rc", "out", "err"}."""
        cfg = {"api": {"out": GREEN}, "view": {"rc": 1, "err": "release not found\n"}, "create": {}}
        cfg.update(answers)
        (self.tmp / "gh.json").write_text(json.dumps(cfg), encoding="utf-8")

    def gh_calls(self):
        if not self.gh_log.exists():
            return []
        return [json.loads(line) for line in self.gh_log.read_text(encoding="utf-8").splitlines()]

    def reset(self):
        self.doCleanups()
        self.setUp()

    def move_origin_main(self):
        clone = self.tmp / "mover"
        self.git(self.tmp, "clone", "-b", "main", str(self.origin), str(clone))
        self.git(clone, "commit", "--allow-empty", "-m", "moved")
        self.git(clone, "push", "origin", "main")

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
        self.assertEqual(out.splitlines(), [f"tagged v1.2.0 at {self.sha()}", "pushed v1.2.0",
                                            "released v1.2.0 on GitHub"])
        self.assertEqual(self.git(self.origin, "rev-parse", "v1.2.0"), self.git(self.root, "rev-parse", "v1.2.0"))
        calls = self.gh_calls()
        self.assertEqual([c[0] if c[0] == "api" else " ".join(c[:2]) for c in calls],
                         ["api", "release view", "release create"])
        self.assertIn("--paginate", calls[0])
        self.assertNotIn("filter=all", calls[0][1])
        self.assertEqual(calls[1][2], "v1.2.0")
        body = load_version_module().changelog_body((self.root / "CHANGELOG.md").read_text(encoding="utf-8"), "1.2.0")
        self.assertIn("run flowy init", body)
        self.assertEqual(calls[2][2], "v1.2.0")
        self.assertIn("--verify-tag", calls[2])
        self.assertIn("--title=flowy 1.2.0", calls[2])
        self.assertIn(f"--notes={body}", calls[2])
        self.assertIn("refs/tags/v1.2.0", (self.tmp / "create.remote").read_text())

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
        self.assertEqual(self.ok("--push").splitlines()[0], "pushed v1.2.0")
        self.assertEqual(self.git(self.origin, "rev-parse", "v1.2.0"), before)
        self.assertEqual(self.git(self.root, "rev-parse", "v1.2.0"), before)

    def test_release_push_retry_already_on_origin(self):
        self.ok("--push")
        before = self.git(self.root, "rev-parse", "v1.2.0")
        self.gh_log.unlink(missing_ok=True)
        self.gh_config(api={"out": '{"name": "ci", "status": "completed", "conclusion": "failure"}\n'},
                       view={"rc": 0, "out": '{"tagName": "v1.2.0"}\n'})
        self.move_origin_main()
        self.assertEqual(self.ok("--push").splitlines(),
                         ["pushed v1.2.0 (already on origin)", "GitHub Release v1.2.0 already exists"])
        self.assertEqual(self.git(self.root, "rev-parse", "v1.2.0"), before)
        self.assertEqual([" ".join(c[:2]) for c in self.gh_calls()], ["release view"])

    def test_release_refuses_unless_origin_main(self):
        def ahead():
            self.commit("ahead")

        def main_absent():
            self.git(self.origin, "update-ref", "-d", "refs/heads/main")

        def tag_not_on_origin_main_moved():
            self.git(self.root, "tag", "-a", "-m", "flowy 1.2.0", "v1.2.0")
            self.move_origin_main()

        cases = [(ahead, m) for m in ((), ("--dry-run",), ("--push",))]
        cases += [(main_absent, m) for m in ((), ("--dry-run",), ("--push",))]
        cases += [(tag_not_on_origin_main_moved, ("--push",))]
        for i, (arrange, args) in enumerate(cases):
            with self.subTest(case=arrange.__name__, args=args):
                if i:
                    self.reset()
                arrange()
                before = self.tags()
                origin_before = self.tags(self.origin)
                self.assert_refused(self.release(*args), "HEAD is not origin/main")
                self.assertEqual(self.tags(), before)
                self.assertEqual(self.tags(self.origin), origin_before)
                self.assertNotIn("release create", [" ".join(c[:2]) for c in self.gh_calls()])

    def test_ci_problem(self):
        mod = load_release_module()

        def run(name, status="completed", conclusion="success"):
            return {"name": name, "status": status, "conclusion": conclusion}

        for runs in ([run("ci"), run("lint", conclusion="skipped"), run("docs", conclusion="neutral")],
                     [run("ci", conclusion="skipped"), run("ci")],
                     [run("ci")]):
            with self.subTest(runs=runs):
                self.assertIsNone(mod.ci_problem(runs))
        for runs, word in (([run("ci"), run("slow", "in_progress", None)], "slow"),
                           ([run("ci"), run("queued-one", "queued", None)], "queued-one"),
                           ([run("ci"), run("lint", conclusion="failure")], "lint"),
                           ([run("ci", conclusion="failure")], "ci"),
                           ([run("ci", conclusion="cancelled")], "ci"),
                           ([run("ci", conclusion="skipped")], "ci"),
                           ([run("lint")], "ci"),
                           ([], "ci"),
                           ([run("ci", conclusion="skipped"), run("ci", conclusion="skipped")], "ci")):
            with self.subTest(runs=runs):
                problem = mod.ci_problem(runs)
                self.assertIsInstance(problem, str)
                self.assertIn(word, problem)

    def test_release_refuses_unless_ci_green(self):
        red = GREEN + '{"name": "lint", "status": "completed", "conclusion": "failure"}\n'
        pending = GREEN + '{"name": "slow", "status": "in_progress", "conclusion": null}\n'
        cases = [
            ("failed run", {"out": red}, "CI"),
            ("pending run", {"out": pending}, "CI"),
            ("no ci run", {"out": '{"name": "lint", "status": "completed", "conclusion": "success"}\n'}, "CI"),
            ("gh exits 1", {"rc": 1, "err": "HTTP 500\n"}, "cannot read CI status"),
            ("non-JSON", {"out": "not json\n"}, "cannot read CI status"),
        ]
        first = True
        for name, api, reason in cases:
            for args in ((), ("--push",)):
                with self.subTest(case=name, args=args):
                    if not first:
                        self.reset()
                    first = False
                    self.gh_config(api=api)
                    self.assert_refused(self.release(*args), reason)
                    self.assertEqual(self.tags(), "")
                    self.assertEqual(self.tags(self.origin), "")
                    self.assertNotIn("release create", [" ".join(c[:2]) for c in self.gh_calls()])

    def test_release_gh_args_pass_configured_check(self):
        mod = load_release_module()
        checkout = self.tmp / "checkout"
        checkout.mkdir()
        self.git(checkout, "init")
        self.git(checkout, "remote", "add", "origin", "https://github.com/owner/repo.git")
        body = "- x\n\n### Upgrade\n- none"
        built = {"ci_args": mod.ci_args("abc1234"), "view_args": mod.view_args("v1.2.0"),
                 "create_args": mod.create_args("v1.2.0", "1.2.0", body)}
        for name, args in built.items():
            with self.subTest(args=name):
                self.assertTrue(args, f"{name} is empty")
                try:
                    mod.flowy_github._check_configured_args(args, str(checkout), None)
                except mod.flowy_github.GitHubError as e:
                    self.fail(f"{name} {args}: {e}")
        self.assertEqual([a for a in built["create_args"] if a.startswith("--notes=")], [f"--notes={body}"])

    def test_release_gh_bound_to_origin_and_launch_errors(self):
        mod = load_release_module()
        repo = mod.origin_repo("git@github.com:owner/repo.git")
        self.assertEqual(repo, ("github.com", "owner", "repo"))
        self.assertIn("repos/owner/repo/commits/abc/check-runs?per_page=100", mod.ci_args("abc", repo)[1])
        self.assertNotIn("filter=all", mod.ci_args("abc", repo)[1])
        self.assertIn("--repo=owner/repo", mod.view_args("v1", repo))
        self.assertIn("--repo=owner/repo", mod.create_args("v1", "1", "x", repo))

        def boom(*a, **kw):
            raise OSError(7, "Argument list too long")
        mod.flowy_github.run_gh = boom
        with self.assertRaises(mod.Fail) as cm:
            mod.gh(self.root, ["release", "create"])
        self.assertNotIn("\n", str(cm.exception))

    def test_release_github_failure_then_retry(self):
        cases = [
            ("create fails", {"view": {"rc": 1, "err": "release not found\n"},
                              "create": {"rc": 1, "err": "HTTP 403: denied\nmore\n"}}),
            ("view fails", {"view": {"rc": 1, "err": "HTTP 502: bad gateway\n"}}),
        ]
        for i, (name, answers) in enumerate(cases):
            with self.subTest(case=name):
                if i:
                    self.reset()
                self.gh_config(**answers)
                r = self.release("--push")
                self.assert_refused(r, "tag v1.2.0 stays on origin")
                self.assertIn("--push", r.stderr)
                self.assertEqual(self.tags(self.origin), "v1.2.0")
                self.gh_log.unlink(missing_ok=True)
                self.gh_config()
                out = self.ok("--push")
                self.assertIn("released v1.2.0 on GitHub", out)
                self.assertIn("release create", [" ".join(c[:2]) for c in self.gh_calls()])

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
