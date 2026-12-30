"""flowy gh and flowy_github.run_gh: workspace credential resolution (temp repos and worktrees, fake gh and token commands)."""
import contextlib
import fnmatch
import io
import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests.helpers import BIN, copy_tree, ROOT, write_exec

sys.path.insert(0, str(BIN))
import flowy_github  # noqa: E402

HAS_YQ = shutil.which("yq") is not None

FAKE_GH = """#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE_DIR"]
tok = os.environ.get("GH_TOKEN", "")
with open(os.path.join(d, "gh.log"), "a") as f:
    f.write(json.dumps({
        "args": sys.argv[1:], "cwd": os.path.realpath(os.getcwd()), "token": tok,
        "debug": os.environ.get("GH_DEBUG", ""), "host": os.environ.get("GH_HOST", ""),
        "prompt_disabled": os.environ.get("GH_PROMPT_DISABLED", ""),
    }) + "\\n")
if os.environ.get("FAKE_GH_MODE") == "leak":
    print("out " + tok + " tail")
    print("boom " + tok + " tail", file=sys.stderr)
    sys.exit(1)
sys.stdout.write(os.environ.get("FAKE_GH_OUT", ""))
sys.stderr.write(os.environ.get("FAKE_GH_ERR", ""))
sys.exit(int(os.environ.get("FAKE_GH_RC", "0")))
"""

TOKEN_SH = """#!/bin/sh
pwd -P >> "$FAKE_DIR/token-cwd.log"
f="$FAKE_DIR/count-{name}"
n=$(cat "$f" 2>/dev/null || echo 0)
n=$((n+1))
echo "$n" > "$f"
echo "tok-{name}-$n"
"""


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *args], cwd=cwd, check=True,
                   capture_output=True)


@unittest.skipUnless(HAS_YQ, "yq is required")
class GhBase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = pathlib.Path(tmp.name).resolve()
        self.fake = self.base / "fake"
        self.fake.mkdir()
        write_exec(self.base / "fakebin" / "gh", FAKE_GH)
        self.home = self.base / "flowyhome"
        copy_tree(BIN, self.home / "bin")
        (self.home / "workspaces").mkdir()
        self.outside = self.base / "outside"
        self.outside.mkdir()

    # --- fixtures
    def repo(self, name, remote="https://github.com/o/{name}.git"):
        r = self.base / "repos" / name
        r.mkdir(parents=True)
        git(r, "init", "-q", "-b", "main")
        if remote:
            git(r, "remote", "add", "origin", remote.format(name=name))
        write_exec(r / "tools" / "token.sh", TOKEN_SH.format(name=name))
        (r / "README").write_text("x\n")
        git(r, "add", "-A")
        git(r, "commit", "-q", "-m", "init")
        return r.resolve()

    def ws(self, name, repo, token_cmd="./tools/token.sh", extra=""):
        d = self.home / "workspaces" / name
        d.mkdir(parents=True)
        lines = [f"repo: {repo}"]
        if token_cmd is not None:
            lines += ["github:", f"  token_cmd: {token_cmd}"]
        (d / "flowy.yaml").write_text("\n".join(lines) + "\n" + extra)
        (d / "features").mkdir()
        return d

    def task(self, ws_dir, feature="feat", n="1"):
        t = ws_dir / "features" / feature / "tasks" / n
        t.mkdir(parents=True)
        return t

    def env(self, **extra):
        e = {k: v for k, v in os.environ.items() if not k.startswith(("GH_", "FLOWY_", "FAKE_"))}
        e.pop("GITHUB_TOKEN", None)
        e["PATH"] = f"{self.base / 'fakebin'}{os.pathsep}{e['PATH']}"
        e["HOME"] = str(self.base)
        e["FAKE_DIR"] = str(self.fake)
        e.update(extra)
        return e

    def gh(self, cwd, *args, env=None, timeout=60):
        return subprocess.run([str(self.home / "bin" / "flowy"), "gh", *args], cwd=cwd,
                              env=env if env is not None else self.env(), capture_output=True, text=True,
                              timeout=timeout)

    def py(self, cwd, call_args, env=None, timeout=60):
        """run_gh(<call_args source>) in a child; returns the decoded {"rc","out","err"} or {"error"}."""
        code = (
            "import json, sys\n"
            f"sys.path.insert(0, {str(self.home / 'bin')!r})\n"
            "from flowy_github import run_gh, GitHubError\n"
            "try:\n"
            f"    r = run_gh({call_args})\n"
            "    o, e = r.stdout, r.stderr\n"
            "    o = o.decode() if isinstance(o, bytes) else (o or '')\n"
            "    e = e.decode() if isinstance(e, bytes) else (e or '')\n"
            "    print(json.dumps({'rc': r.returncode, 'out': o, 'err': e}))\n"
            "except GitHubError as ex:\n"
            "    print(json.dumps({'error': str(ex)}))\n"
        )
        r = subprocess.run([sys.executable, "-c", code], cwd=cwd, env=env if env is not None else self.env(),
                           capture_output=True, text=True, timeout=timeout)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout.strip().splitlines()[-1])

    def calls(self):
        p = self.fake / "gh.log"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def no_gh_call(self):
        self.assertEqual(self.calls(), [])


class WorkspaceResolutionTest(GhBase):
    def test_checkout_and_worktree_use_workspace_token(self):
        ra, rb = self.repo("a"), self.repo("b")
        self.ws("a", ra)
        self.ws("b", rb)
        wt = self.base / "wt-a"
        git(ra, "worktree", "add", "-q", "-b", "side", str(wt))
        (wt / "sub").mkdir()
        args = ["pr", "view", "5", "--json", "state,title", "-R", "o/a"]
        for cwd, expect_tok in ((ra, "tok-a-1"), (rb, "tok-b-1"), (wt / "sub", "tok-a-2")):
            r = self.gh(cwd, *args if cwd != rb else ["pr", "view", "5", "--json", "state,title", "-R", "o/b"])
            self.assertEqual(r.returncode, 0, r.stderr)
            last = self.calls()[-1]
            self.assertEqual(last["token"], expect_tok)
            self.assertEqual(last["cwd"], str(pathlib.Path(cwd).resolve()))
            self.assertEqual(last["args"][:2], ["pr", "view"])
            self.assertEqual(last["args"][2:5], ["5", "--json", "state,title"])
        # the relative token helper ran from the registered service checkout, never from the worktree
        cwds = (self.fake / "token-cwd.log").read_text().split()
        self.assertEqual(cwds, [str(ra), str(rb), str(ra)])

    def test_explicit_workspace_from_outside_checkout(self):
        ra, rb = self.repo("a"), self.repo("b")
        self.ws("a", ra)
        self.ws("b", rb)
        r = self.gh(self.outside, "pr", "view", "5", "-R", "o/b", env=self.env(FLOWY_WS="b"))
        self.assertEqual(r.returncode, 0, r.stderr)
        last = self.calls()[-1]
        self.assertEqual(last["token"], "tok-b-1")
        self.assertEqual(last["cwd"], str(self.outside))
        self.assertEqual(last["args"], ["pr", "view", "5", "-R", "o/b"])
        # without a workspace or checkout there is nothing to resolve
        before = len(self.calls())
        r = self.gh(self.outside, "pr", "view", "5", "-R", "o/b")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(len(self.calls()), before)

    def test_artifact_owner_overrides_ambient_workspace(self):
        ra, rb = self.repo("a"), self.repo("b")
        da = self.ws("a", ra)
        db = self.ws("b", rb)
        task_b = self.task(db)
        r = self.gh(ra, "--task-dir", str(task_b), "pr", "view", "7", "-R", "o/b", env=self.env(FLOWY_WS="a"))
        self.assertEqual(r.returncode, 0, r.stderr)
        last = self.calls()[-1]
        self.assertEqual(last["token"], "tok-b-1")
        self.assertEqual(last["cwd"], str(ra))  # the GitHub cwd stays the caller's
        self.assertEqual(last["args"], ["pr", "view", "7", "-R", "o/b"])
        # the same through the Python entry point with a feature directory
        res = self.py(ra, f"['pr', 'view', '7', '-R', 'o/b'], cwd={str(ra)!r}, feature_dir={str(task_b.parent.parent)!r}",
                      env=self.env(FLOWY_WS="a"))
        self.assertEqual(res["rc"], 0)
        self.assertEqual(self.calls()[-1]["token"], "tok-b-2")
        self.assertTrue(da.exists())


class UnsetAndErrorsTest(GhBase):
    def test_unset_preserves_environment_argv_cwd_and_status(self):
        r_ = self.repo("a")
        self.ws("a", r_, token_cmd=None)
        env = self.env(GH_TOKEN="ambient-login", GH_HOST="github.com", GH_DEBUG="api", FAKE_GH_OUT="the stdout\n",
                       FAKE_GH_ERR="the stderr\n", FAKE_GH_RC="3")
        r = self.gh(r_, "issue", "view", "9", "--json", "title", env=env)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (3, "the stdout\n", "the stderr\n"))
        last = self.calls()[-1]
        self.assertEqual(last["token"], "ambient-login")
        self.assertEqual(last["debug"], "api")
        self.assertEqual(last["cwd"], str(r_))
        self.assertEqual(last["args"], ["issue", "view", "9", "--json", "title"])
        self.assertFalse((self.fake / "token-cwd.log").exists())

    def test_standalone_preserves_cli_login(self):
        self.ws("a", self.repo("a"))
        loose = self.repo("loose")  # a verified checkout that no workspace registers
        env = self.env(GH_TOKEN="ambient-login", FAKE_GH_OUT="hello\n", FAKE_GH_RC="4")
        res = self.py(loose, f"['pr', 'view', '1'], cwd={str(loose)!r}, allow_standalone=True", env=env)
        self.assertNotIn("error", res)
        self.assertEqual((res["rc"], res["out"]), (4, "hello\n"))
        last = self.calls()[-1]
        self.assertEqual((last["token"], last["cwd"], last["args"]), ("ambient-login", str(loose), ["pr", "view", "1"]))
        # without the standalone opt-in the same unregistered checkout is an error and gh is not called
        n = len(self.calls())
        res = self.py(loose, f"['pr', 'view', '1'], cwd={str(loose)!r}", env=env)
        self.assertIn("error", res)
        self.assertEqual(len(self.calls()), n)
        # a non-repo directory is not a verified absence: standalone still errors
        res = self.py(self.outside, f"['pr', 'view', '1'], cwd={str(self.outside)!r}, allow_standalone=True", env=env)
        self.assertIn("error", res)
        self.assertEqual(len(self.calls()), n)

    def test_config_error_does_not_fall_back(self):
        ra = self.repo("a")
        self.ws("a", ra)
        bad = self.repo("bad")
        (self.ws("bad", bad)).joinpath("flowy.yaml").write_text(f"repo: [unclosed\n")
        env = dict(GH_TOKEN="ambient-login")
        cases = {
            "invalid name": (self.outside, self.env(FLOWY_WS="../a", **env)),
            "missing name": (self.outside, self.env(FLOWY_WS="nope", **env)),
            "malformed yaml": (self.outside, self.env(FLOWY_WS="bad", **env)),
        }
        # yq unavailable: a PATH that has gh but no yq
        nolinks = self.base / "noyq"
        nolinks.mkdir()
        for tool in ("gh",):
            (nolinks / tool).symlink_to(self.base / "fakebin" / tool)
        e = self.env(**env)
        e["PATH"] = f"{nolinks}:/usr/bin:/bin"
        if not shutil.which("yq", path="/usr/bin:/bin"):
            cases["yq unavailable"] = (ra, e)
        # an ambiguous checkout: two workspaces register the same repo
        amb = self.repo("amb")
        self.ws("amb1", amb)
        self.ws("amb2", amb)
        cases["ambiguous checkout"] = (amb, self.env(**env))
        for label, (cwd, e) in cases.items():
            with self.subTest(label):
                r = self.gh(cwd, "pr", "view", "1", env=e)
                self.assertNotEqual(r.returncode, 0)
                self.assertTrue(r.stderr.strip(), "a clear error is expected")
                self.assertNotIn("not implemented", r.stderr)
                self.assertNotIn("ambient-login", r.stdout + r.stderr)
                self.no_gh_call()

    def test_unregistered_artifact_cannot_select_workspace(self):
        ra, rb = self.repo("a"), self.repo("b")
        self.ws("a", ra)
        self.ws("b", rb)
        forged = self.base / "forged" / "b" / "features" / "feat" / "tasks" / "1"
        forged.mkdir(parents=True)
        inside_other = self.task(self.home / "workspaces" / "a")  # real, but owned by a
        for label, task in (("forged", forged), ("not a task", self.base / "forged" / "b")):
            with self.subTest(label):
                r = self.gh(self.outside, "--task-dir", str(task), "pr", "view", "1", env=self.env(FLOWY_WS="a"))
                self.assertNotEqual(r.returncode, 0)
                self.assertNotIn("not implemented", r.stderr)
                self.no_gh_call()
        # a registered task still resolves to its real owner
        r = self.gh(self.outside, "--task-dir", str(inside_other), "pr", "view", "1", "-R", "o/a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls()[-1]["token"], "tok-a-1")
        # the same forged path through the Python entry point
        n = len(self.calls())
        res = self.py(ra, f"['pr', 'view', '1'], cwd={str(ra)!r}, task_dir={str(forged)!r}")
        self.assertIn("error", res)
        self.assertEqual(len(self.calls()), n)


class TokenHandlingTest(GhBase):
    def test_token_resolves_once_per_invocation(self):
        ra = self.repo("a")
        self.ws("a", ra)
        for i in (1, 2):
            r = self.gh(ra, "pr", "view", "1", "-R", "o/a")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.calls()[-1]["token"], f"tok-a-{i}")
        self.assertEqual((self.fake / "count-a").read_text().strip(), "2")
        # a paginating or multi-step caller still gets one evaluation per real gh call
        res = self.py(ra, f"['issue', 'list', '-R', 'o/a'], cwd={str(ra)!r}")
        self.assertEqual(res["rc"], 0)
        self.assertEqual((self.fake / "count-a").read_text().strip(), "3")
        self.assertEqual(len(self.calls()), 3)

    def test_invalid_empty_failed_and_timed_out_token_never_invokes_gh(self):
        ra = self.repo("a")
        d = self.ws("a", ra, token_cmd="'true'")
        yaml = d / "flowy.yaml"
        stall = "sleep 30 & wait"
        bad = {
            "blank": "printf ''",
            "whitespace only": "printf '  \\n'",
            "multiline": "printf 'a\\nb\\n'",
            "failing": "echo oops >&2; exit 3",
            "stalled with child": stall,
        }
        for label, cmd in bad.items():
            with self.subTest(label):
                yaml.write_text(f"repo: {ra}\ngithub:\n  token_cmd: {json.dumps(cmd)}\n")
                t0 = time.monotonic()
                res = self.py(ra, f"['pr', 'view', '1', '-R', 'o/a'], cwd={str(ra)!r}, timeout=3")
                self.assertLess(time.monotonic() - t0, 15)
                self.assertIn("error", res)
                self.assertRegex(res["error"], r"\ba\b")
                self.no_gh_call()
        for label, raw in (("list", "[echo, x]"), ("number", "123"), ("mapping", "{a: b}")):
            with self.subTest("non-string " + label):
                yaml.write_text(f"repo: {ra}\ngithub:\n  token_cmd: {raw}\n")
                r = self.gh(ra, "pr", "view", "1", "-R", "o/a")
                self.assertNotEqual(r.returncode, 0)
                self.no_gh_call()
        # a fixed command is picked up on retry with a fresh value
        yaml.write_text(f"repo: {ra}\ngithub:\n  token_cmd: ./tools/token.sh\n")
        r = self.gh(ra, "pr", "view", "1", "-R", "o/a")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls()[-1]["token"], "tok-a-1")
        self.assertEqual(len(self.calls()), 1)

    def test_token_stays_out_of_diagnostics_argv_and_artifacts(self):
        ra = self.repo("a")
        secret = "ghp_SECRETvalue123"
        (self.base / "secret.txt").write_text(secret + "\n")
        d = self.ws("a", ra, token_cmd=json.dumps(f"cat {self.base / 'secret.txt'}; cat {self.base / 'secret.txt'} >&2"))
        task = self.task(d)
        env = self.env(GH_DEBUG="api", DEBUG="1", FLOWY_DEBUG="1", FAKE_GH_MODE="leak")
        r = self.gh(ra, "--task-dir", str(task), "pr", "view", "1", "-R", "o/a", env=env)
        self.assertEqual(r.returncode, 1)  # the raw GitHub status is preserved
        self.assertNotIn(secret, r.stdout + r.stderr)
        self.assertIn("boom", r.stderr)  # the failure is still forwarded, only the value is redacted
        last = self.calls()[-1]
        self.assertEqual(last["token"], secret)  # available only to the child
        self.assertNotIn(secret, json.dumps(last["args"]))
        self.assertNotIn(last["debug"], ("api", "1"))  # parent debug is not forwarded to gh
        fail_cmd = f"cat {self.base / 'secret.txt'} >&2; exit 4"
        # a failing token retrieval prints the secret on stderr and still leaks nothing
        (d / "flowy.yaml").write_text(
            f"repo: {ra}\ngithub:\n  token_cmd: {json.dumps(fail_cmd)}\n")
        before = len(self.calls())
        r = self.gh(ra, "pr", "view", "1", "-R", "o/a", env=env)
        self.assertNotEqual(r.returncode, 0)
        self.assertNotIn(secret, r.stdout + r.stderr)
        self.assertEqual(len(self.calls()), before)
        res = self.py(ra, f"['pr', 'view', '1'], cwd={str(ra)!r}", env=env)
        self.assertNotIn(secret, json.dumps(res))
        # no persisted file under the temp tree carries the value, except the fixtures and the fake gh's own log
        allowed = {"secret.txt", "gh.log"}
        for p in self.base.rglob("*"):
            if p.is_file() and ".git" not in p.parts and p.name not in allowed:
                try:
                    self.assertNotIn(secret, p.read_text(errors="ignore"), str(p))
                except OSError:
                    pass
        self.assertTrue(task.exists())


class GitEnvAndAliasTest(GhBase):
    def test_registered_probe_ignores_caller_git_dir(self):
        ra, rb = self.repo("a"), self.repo("b")
        self.ws("a", ra)
        self.ws("b", rb)
        r = self.gh(ra, "pr", "view", "5", "-R", "o/a", env=self.env(GIT_DIR=str(ra / ".git")))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls()[-1]["token"], "tok-a-1")

    def test_explicit_repo_url_does_not_resolve_ssh_alias(self):
        ra = self.repo("a")
        self.ws("a", ra)
        write_exec(self.base / "fakebin" / "ssh", "#!/bin/sh\necho 'hostname github.com'\n")
        r = self.gh(ra, "pr", "view", "5", "-R", "ssh://git@myalias/o/a")
        self.assertNotEqual(r.returncode, 0)
        self.no_gh_call()


class HostAndCommandTest(GhBase):
    def configured(self, remote="https://github.com/o/{name}.git"):
        ra = self.repo("a", remote=remote)
        self.ws("a", ra)
        return ra

    def test_wrapper_refuses_run_rerun(self):
        err = io.StringIO()
        with mock.patch.object(flowy_github, "_run") as run, contextlib.redirect_stderr(err):
            rc = flowy_github.main(["run", "rerun", "1", "--failed"])
        self.assertEqual(rc, 2)
        self.assertIn("usage: flowy gh", err.getvalue())
        run.assert_not_called()

    def test_wrapper_rejects_credential_display_and_unsupported_hosts(self):
        ra = self.configured()
        rejected = {
            "auth token": ["auth", "token"],
            "auth status show-token": ["auth", "status", "--show-token"],
            "extension": ["extension", "list"],
            "extension exec": ["extension", "exec", "x"],
            "api scripted": ["api", "repos/o/a/issues"],
            "browser flag": ["pr", "view", "5", "--web"],
            "browser short": ["issue", "view", "5", "-w"],
            "editor flag": ["issue", "create", "--editor"],
            "missing input prompts": ["issue", "create"],
            "implicit pr push": ["pr", "create", "--title", "t", "--body", "b"],
            "host-qualified repo flag": ["pr", "view", "5", "-R", "ghe.example.com/o/a"],
            "host-qualified repo arg": ["repo", "view", "ghe.example.com/o/a"],
            "url repo": ["pr", "view", "https://ghe.example.com/o/a/pull/5"],
        }
        for label, args in rejected.items():
            with self.subTest(label):
                r = self.gh(ra, *args)
                self.assertNotEqual(r.returncode, 0)
                self.assertTrue(r.stderr.strip())
                self.assertNotIn("not implemented", r.stderr)
                self.assertNotIn("tok-a", r.stdout + r.stderr)
                self.no_gh_call()
        with self.subTest("unsupported environment host"):
            r = self.gh(ra, "pr", "view", "5", env=self.env(GH_HOST="ghe.example.com"))
            self.assertNotEqual(r.returncode, 0)
            self.no_gh_call()
        with self.subTest("enterprise checkout remote"):
            ghe = self.repo("ghe", remote="git@ghe.example.com:o/ghe.git")
            self.ws("ghe", ghe)
            r = self.gh(ghe, "pr", "view", "5")
            self.assertNotEqual(r.returncode, 0)
            self.no_gh_call()
        with self.subTest("bare owner/name without a known host"):
            nohost = self.repo("nohost", remote=None)
            self.ws("nohost", nohost)
            r = self.gh(nohost, "pr", "view", "5", "-R", "o/nohost")
            self.assertNotEqual(r.returncode, 0)
            self.no_gh_call()
        self.check_supported_forms_and_unset_compatibility(ra)

    def check_supported_forms_and_unset_compatibility(self, ra):
        ok = [["pr", "view", "5", "--json", "state"], ["pr", "view", "5", "-R", "o/a"],
              ["pr", "view", "5", "-R", "github.com/o/a"], ["repo", "view", "o/a"], ["issue", "list"],
              ["pr", "checks", "5"],
              ["pr", "create", "--title", "t", "--body", "b", "--head", "feature/x"],
              ["issue", "create", "--title", "t", "--body", "b"]]
        for args in ok:
            with self.subTest(args):
                r = self.gh(ra, *args)
                self.assertEqual(r.returncode, 0, r.stderr)
                last = self.calls()[-1]
                self.assertEqual(last["args"], args)
                self.assertTrue(last["token"].startswith("tok-a-"))
        with self.subTest("ordinary fork with upstream"):
            fork = self.repo("fork", remote="https://github.com/me/fork.git")
            git(fork, "remote", "add", "upstream", "git@github.com:o/fork.git")
            self.ws("fork", fork)
            r = self.gh(fork, "pr", "view", "5")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.calls()[-1]["args"], ["pr", "view", "5"])
        with self.subTest("multiple github.com remotes"):
            multi = self.repo("multi")
            git(multi, "remote", "add", "mirror", "ssh://git@github.com/o/mirror.git")
            self.ws("multi", multi)
            r = self.gh(multi, "pr", "view", "5")
            self.assertEqual(r.returncode, 0, r.stderr)
        with self.subTest("unset keeps unsupported-looking input native"):
            plain = self.repo("plain", remote="https://ghe.example.com/o/plain.git")
            self.ws("plain", plain, token_cmd=None)
            n = len(self.calls())
            r = self.gh(plain, "pr", "view", "5", "--web", env=self.env(GH_HOST="ghe.example.com"))
            self.assertEqual(r.returncode, 0, r.stderr)
            last = self.calls()[-1]
            self.assertEqual(len(self.calls()), n + 1)
            self.assertEqual((last["args"], last["host"], last["token"]), (["pr", "view", "5", "--web"], "ghe.example.com", ""))

    def test_run_view_is_the_only_run_verb(self):
        ra = self.configured()
        args = ["run", "view", "123", "--job", "456", "--log-failed"]
        r = self.gh(ra, *args)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls()[-1]["args"], args)
        self.assertTrue(self.calls()[-1]["token"].startswith("tok-a-"))
        n = len(self.calls())
        for verb in ("rerun", "cancel", "delete", "watch", "download", "list"):
            with self.subTest(verb):
                r = self.gh(ra, "run", verb, "123")
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn("usage", r.stderr)
                self.assertEqual(len(self.calls()), n)
        with self.subTest("browser flag"):
            r = self.gh(ra, "run", "view", "123", "--web")
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual(len(self.calls()), n)


@unittest.skipUnless(HAS_YQ and shutil.which("zsh"), "yq and zsh are required")
class ReviewerProfileTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = pathlib.Path(tmp.name).resolve()
        self.fh = self.base / "flowy"
        copy_tree(BIN, self.fh / "bin")
        copy_tree(ROOT / "adapters", self.fh / "adapters")
        shutil.copy2(ROOT / "pricing.json", self.fh / "pricing.json")
        self.repo = self.base / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)
        ws = self.fh / "workspaces" / "ws"
        ws.mkdir(parents=True)
        (ws / "flowy.yaml").write_text(
            f"repo: {self.repo}\nagents:\n  reviewer:\n    provider: claude\n    model: claude-sonnet-5-5\n    effort: high\n")
        self.task = ws / "features" / "feat" / "tasks" / "1"
        self.task.mkdir(parents=True)
        (self.task / "brief.md").write_text("Review.\n")

    def allowed(self, role="reviewer", profile="reviewer"):
        stubs = self.base / "stubs"
        stubs.mkdir(exist_ok=True)
        for tool in ("yq", "python3", "git"):
            if not (stubs / tool).exists():
                (stubs / tool).symlink_to(shutil.which(tool))
        env = {"PATH": f"{stubs}:/usr/bin:/bin", "HOME": str(self.base), "FLOWY_RUNTIME": "harness",
               "FLOWY_WS": "ws", "FLOWY_TASK_DIR": str(self.task)}
        r = subprocess.run([str(self.fh / "bin" / "flowy-spawn"), "--dry-run", "--name", "feat#1", "--step",
                            "task-reviewer", "--role", role, *(["--profile", profile] if profile else []),
                            "--brief", str(self.task / "brief.md")], cwd=self.repo, env=env, capture_output=True, text=True,
                           timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        m = re.search(r"--allowedTools (.*)$", r.stdout, re.M)
        self.assertIsNotNone(m, r.stdout)
        return shlex.split(m.group(1))

    @staticmethod
    def approves(allow, command):
        """The matching entry, or None. Compound commands (&&, ||, ;, |) need every segment approved."""
        patterns = [m.group(1) for e in allow if (m := re.fullmatch(r"Bash\((.*)\)", e, re.S))]
        found = None
        for seg in re.split(r"&&|\|\||;|\|", command):
            seg = seg.strip()
            found = next((p for p in patterns if fnmatch.fnmatchcase(seg, p)), None)
            if found is None:
                return None
        return found

    def test_reviewer_roles_default_to_the_reviewer_profile(self):
        role = "    provider: claude\n    model: claude-sonnet-5-5\n"
        (self.fh / "workspaces" / "ws" / "flowy.yaml").write_text(
            f"repo: {self.repo}\nagents:\n"
            + "".join(f"  {name}:\n{role}" for name in ("plan_reviewer", "code_reviewer", "verifier", "reviewer")))
        expected = self.allowed("reviewer", "reviewer")
        for name in ("plan_reviewer", "code_reviewer", "verifier"):
            with self.subTest(name):
                self.assertEqual(self.allowed(name, None), expected)
        with self.subTest("an explicit profile wins"):
            self.assertNotEqual(self.allowed("code_reviewer", "custom"), expected)

    def test_reviewer_profile_limits_authenticated_github_commands(self):
        allow = self.allowed()
        fl = str(self.fh.resolve())
        flowy = f"{fl}/bin/flowy"
        reads = [
            f"{flowy} gh pr view 5 --json state", f"{flowy} gh pr list", f"{flowy} gh pr checks 5",
            f"{flowy} gh issue view 5", f"{flowy} gh issue list", f"{flowy} gh repo view o/a",
            f"rtk {flowy} gh pr view 5", "gh pr view 5", "gh api repos/o/a/pulls/5/comments",
            "git diff main", "agtermctl msg hello", f"{fl}/bin/flowy-msg hello",
        ]
        for c in reads:
            with self.subTest("read " + c):
                self.assertIsNotNone(self.approves(allow, c), f"{c} should stay approved")
        writes = [
            f"{flowy} gh pr create --title t --head x", f"{flowy} gh issue create --title t",
            f"{flowy} gh issue edit 5 --add-label x", f"{flowy} gh pr view 5 && {flowy} gh pr create --head x",
            f"rtk {flowy} gh pr create --head x", "rtk gh pr create --title t", "gh pr create --title t",
            "flowy gh pr create --head x", f"{fl}/bin/flowy-issues create --title t",
            "rtk gh api -X DELETE repos/o/a/issues/comments/1", "rtk gh api repos/o/a/issues/1/comments -f body=x",
            f"{fl}/bin/flowy-task-step ship", f"{fl}/bin/flowy-pr-post reply", f"{fl}/bin/flowy-state close",
        ]
        for c in writes:
            with self.subTest("write " + c):
                self.assertIsNone(self.approves(allow, c), f"{c} must not be preapproved")
        # no broad engine-wide or wrapper-wide grant remains
        for broad in (f"Bash({fl}/bin/*)", "Bash(rtk *)", "Bash(gh *)", "Bash(*)"):
            self.assertNotIn(broad, allow)


if __name__ == "__main__":
    unittest.main()
