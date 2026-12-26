"""Tests for the update notice and the detached refresh in bin/flowy_version.py (fake git on PATH).

The cache uses latest, checked_at, and retry_at. Timestamps are epoch seconds.
Some fixtures also include notification metadata from earlier versions.
"""
import contextlib
import io
import json
import os
import pathlib
import pty
import select
import shutil
import subprocess
import tempfile
import time
import unittest
import uuid
from unittest import mock

from tests.helpers import BIN, load_version_module, ROOT, write_exec

mod = load_version_module()

FAKE_GIT = """#!/bin/sh
# fake git: ls-remote is scripted by $FAKE_GIT, everything else goes to the real git
[ -n "$FAKE_GIT_ENVLOG" ] && printf '%s|%s|%s|%s\\n' "$*" "${GIT_DIR-unset}" "${GIT_WORK_TREE-unset}" "${GIT_COMMON_DIR-unset}" >> "$FAKE_GIT_ENVLOG"
case "$*" in
  *ls-remote*)
    [ -n "$FAKE_GIT_LOG" ] && printf '%s\\n' "$*" >> "$FAKE_GIT_LOG"
    [ -n "$FAKE_GIT_LOG" ] && printf '%s|%s|%s|%s\\n' "$GIT_TERMINAL_PROMPT" "$GIT_ASKPASS" "$GIT_SSH_COMMAND" "$SSH_ASKPASS_REQUIRE" >> "$FAKE_GIT_LOG.env"
    case "$FAKE_GIT" in
      tags)
        printf 'aaa\\trefs/tags/v0.2.0\\nbbb\\trefs/tags/v0.10.0\\nccc\\trefs/tags/v0.2.0-rc1\\nddd\\trefs/tags/junk\\n'
        printf 'eee\\trefs/tags/v0.9.0^{}\\n'
        exit 0 ;;
      badbytes) printf 'aaa\\trefs/tags/v0.2.0\\nbbb\\trefs/tags/v\\377\\n'
                exit 0 ;;
      partial) printf 'aaa\\trefs/tags/v0.2.0\\nbbb\\trefs/tags/v0.3.0'
               exit 0 ;;
      peeled) printf 'aaa\\trefs/tags/v0.2.0\\nbbb\\trefs/tags/v9.0.0^{}\\nccc\\trefs/tags/v8.0.0-rc1\\n'
              exit 0 ;;
      barerefs) printf 'refs/tags/v9.9.9\\naaa\\trefs/tags/v0.2.0\\n'
                exit 0 ;;
      none) printf 'aaa\\trefs/tags/v0.2.0-rc1\\nbbb\\trefs/tags/v0.9.0^{}\\nccc\\trefs/tags/junk\\n'
            exit 0 ;;
      slow) sh -c 'sleep 30; : "$0"' "$2" &
            sleep 30
            exit 0 ;;
      fail) exit 1 ;;
    esac
    exit 0 ;;
esac
exec "$REAL_GIT" "$@"
"""

HOUR, DAY = 3600, 86400


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        t = pathlib.Path(self.tmp.name)
        self.root = t / "root"
        self.root.mkdir()
        (self.root / "VERSION").write_text("0.1.0\n")
        self.home = t / "home"
        self.home.mkdir()
        self.state = self.home / ".config" / "flowy" / "state.json"
        self.cfg = self.home / ".config" / "flowy" / "config.json"
        self.fakebin = t / "fakebin"
        self.fakebin.mkdir()
        g = self.fakebin / "git"
        write_exec(g, FAKE_GIT)
        self.log = t / "git.log"
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{self.fakebin}{os.pathsep}{os.environ['PATH']}",
            "REAL_GIT": shutil.which("git"),
            "FLOWY_VERSION_ROOT": str(self.root),
            "FAKE_GIT_LOG": str(self.log),
        }
        self.init_repo(self.root)

    def init_repo(self, path, origin=True):
        """A real git repo (the fake git delegates everything but ls-remote); origin is configured unless told not to."""
        subprocess.run(["git", "init", "-q", str(path)], check=True, env=self.env)
        if origin:
            subprocess.run(["git", "-C", str(path), "remote", "add", "origin", "https://example.invalid/flowy.git"],
                           check=True, env=self.env)

    def put_state(self, **update):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(json.dumps({"update": update}))

    def get_update(self):
        return json.loads(self.state.read_text()).get("update", {})

    def notice(self, env=None, tty=True):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            mod.notice(self.root, self.state, self.cfg, self.env if env is None else env, tty)
        return out.getvalue()

    def refresh(self, **extra):
        env = {**self.env, **extra}
        with mock.patch.dict(os.environ, env, clear=True):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                mod.refresh(self.root, self.state)
        return out.getvalue()

    def git_log(self):
        return self.log.read_text().splitlines() if self.log.exists() else []


class UpdateNoticeTest(Base):
    def test_refresh_writes_highest_tag(self):
        before = time.time()
        self.refresh(FAKE_GIT="tags")
        u = self.get_update()
        self.assertEqual(u["latest"], "0.10.0")  # numeric, not lexical; rc, junk and ^{} ignored
        self.assertGreaterEqual(u["checked_at"], before - 1)
        self.assertLessEqual(u["checked_at"], time.time() + 1)


class StalenessTest(unittest.TestCase):
    def test_refresh_due_boundaries(self):
        now = 2_000_000.0
        cases = [
            ("missing", {}, True),
            ("success before 24h", {"checked_at": now - DAY + 1}, False),
            ("success at 24h", {"checked_at": now - DAY}, True),
            ("retry about to expire", {"checked_at": now - 2 * DAY, "retry_at": now + 1}, False),
            ("retry expires now despite fresh success", {"checked_at": now - HOUR, "retry_at": now}, True),
            ("retry expired despite fresh success", {"checked_at": now - HOUR, "retry_at": now - 1}, True),
            ("new one-hour retry window", {"checked_at": now - 2 * DAY, "retry_at": now + HOUR}, False),
            ("future success", {"checked_at": now + 1}, True),
            ("future success with active attempt", {"checked_at": now + 1, "retry_at": now + HOUR}, False),
            ("retry beyond hour", {"checked_at": now, "retry_at": now + HOUR + 1}, True),
            ("legacy retry with fresh success", {"checked_at": now - 1, "retry_at": now - 2}, False),
            ("cleared retry with fresh success", {"checked_at": now - 1, "retry_at": 0}, False),
        ]
        for name, update, expected in cases:
            with self.subTest(name=name):
                self.assertEqual(mod._stale(update, now), expected)

class UpdateTest(Base):


    def test_refresh_timeout_kills_group(self):
        marker = f"flowy-test-{uuid.uuid4().hex}"
        # the fake git's `sleep 30` children inherit no marker, so make the marker part of the repo path argument
        root = self.root.parent / marker
        root.mkdir()
        (root / "VERSION").write_text("0.1.0\n")
        self.init_repo(root)
        env = {**self.env, "FAKE_GIT": "slow", "FLOWY_VERSION_ROOT": str(root)}
        self.addCleanup(subprocess.run, ["pkill", "-f", marker], capture_output=True)
        start = time.time()
        r = subprocess.run(["python3", "-I", str(BIN / "flowy_version.py"), "refresh"], env=env,
                           capture_output=True, text=True, timeout=10)
        self.assertLess(time.time() - start, 5)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout + r.stderr, "")
        time.sleep(0.3)
        pg = subprocess.run(["pgrep", "-f", marker], capture_output=True, text=True)
        self.assertEqual(pg.stdout.strip(), "")
        self.assertIn("retry_at", self.get_update())

    def run_flowy_pty(self, args, env):
        """Run bin/flowy with stdin and stderr on a pty (stdout piped); returns (code, stdout, stderr)."""
        repo = pathlib.Path(self.tmp.name) / "repo"
        if not repo.exists():
            repo.mkdir()
            subprocess.run(["git", "init", "-q", str(repo)], check=True, env=self.env)
        master, slave = pty.openpty()
        try:
            p = subprocess.Popen([str(BIN / "flowy"), *args], cwd=repo, env=env, stdin=slave, stderr=slave,
                                 stdout=subprocess.PIPE, text=True)
            chunks = []
            deadline = time.time() + 30
            out = None
            while out is None and time.time() < deadline:
                if select.select([master], [], [], 0.1)[0]:
                    chunks.append(os.read(master, 4096))
                try:
                    out, _ = p.communicate(timeout=0.05)
                except subprocess.TimeoutExpired:
                    pass
            if out is None:
                p.kill()
                self.fail("bin/flowy timed out")
            while select.select([master], [], [], 0.1)[0]:
                chunks.append(os.read(master, 4096))
            return p.returncode, out, b"".join(chunks).decode(errors="replace")
        finally:
            os.close(slave)
            os.close(master)

    def flowy_env(self):
        env = {**self.env, "CI": "", "FLOWY_RUNTIME": "harness"}
        env.pop("FLOWY_VERSION_ROOT")
        return env

    def test_bin_flowy_notice_only_for_listed_commands(self):
        for args in (["list"],):
            with self.subTest(args=args):
                self.put_state(latest="99.0.0", checked_at=time.time())
                _, _, err = self.run_flowy_pty(args, self.flowy_env())
                self.assertIn("flowy: 99.0.0 is available", err)
        for args in (["ws"], ["runtime"], ["version"], ["upgrade-notes"], ["report"], ["doc-review"]):
            with self.subTest(args=args):
                self.put_state(latest="99.0.0", checked_at=time.time() - 25 * HOUR)
                _, _, err = self.run_flowy_pty(args, {**self.flowy_env(), "FAKE_GIT": "fail"})
                self.assertNotIn("is available", err)
                self.assertEqual([l for l in self.git_log() if "ls-remote" in l], [])

    def test_bin_flowy_notice_stderr_on_consecutive_runs(self):
        installed = mod.read_version(ROOT)
        expected = f"flowy: 99.0.0 is available (installed {installed}); run git -C {ROOT.resolve()} pull, then flowy doctor"
        self.put_state(latest="99.0.0", checked_at=time.time(), notified_at="old", notified_version="99.0.0")
        first = self.run_flowy_pty(["list"], self.flowy_env())
        second = self.run_flowy_pty(["list"], self.flowy_env())
        disabled = self.run_flowy_pty(["list"], {**self.flowy_env(), "FLOWY_NO_UPDATE_CHECK": "1"})
        for code, out, err in (first, second):
            self.assertEqual(err.splitlines().count(expected), 1, (code, out, err, expected))
            self.assertEqual(out, disabled[1])
            self.assertEqual(code, disabled[0])

    def test_bin_flowy_invalid_workspace_does_not_check(self):
        self.put_state(latest="99.0.0", checked_at=time.time() - 2 * DAY)
        before = self.state.read_bytes()
        _, _, err = self.run_flowy_pty(["workspace", "nonsense"], {**self.flowy_env(), "FAKE_GIT": "tags"})
        self.assertNotIn("is available", err)
        self.assertEqual([l for l in self.git_log() if "ls-remote" in l], [])
        self.assertEqual(self.state.read_bytes(), before)


    def test_only_ls_remote_tags(self):
        self.refresh(FAKE_GIT="tags")
        self.assertEqual(self.git_log(), [f"-C {self.root} ls-remote --tags origin"])
        env_log = pathlib.Path(str(self.log) + ".env")
        self.assertEqual(env_log.read_text().splitlines(), ["0|true||never"])


class RefreshDeltaTest(Base):
    """AC-8 / AC-9: tag parsing and the refresh subprocess environment."""


    def test_refresh_strips_repo_redirecting_git_env(self):  # AC-9
        other = pathlib.Path(self.tmp.name) / "other"
        other.mkdir()
        self.init_repo(other)
        subprocess.run(["git", "-C", str(other), "remote", "set-url", "origin", "https://other.invalid/x.git"],
                       check=True, env=self.env)
        envlog = pathlib.Path(self.tmp.name) / "envlog"
        self.refresh(FAKE_GIT="tags", FAKE_GIT_ENVLOG=str(envlog), GIT_DIR=str(other / ".git"),
                     GIT_WORK_TREE=str(other), GIT_COMMON_DIR=str(other / ".git"),
                     GIT_SSH_COMMAND="ssh -i /my/key")
        calls = envlog.read_text().splitlines()
        self.assertEqual(len(calls), 2)
        self.assertIn("remote get-url origin", calls[0])
        self.assertIn("ls-remote --tags origin", calls[1])
        for c in calls:
            self.assertIn(f"-C {self.root} ", c)
            self.assertTrue(c.endswith("|unset|unset|unset"), c)
        self.assertEqual(self.git_log(), [f"-C {self.root} ls-remote --tags origin"])
        self.assertEqual(pathlib.Path(str(self.log) + ".env").read_text().splitlines(),
                         ["0|true|ssh -i /my/key|never"])
        self.assertEqual(self.get_update()["latest"], "0.10.0")


    def test_refresh_requires_configured_origin(self):  # AC-9
        shutil.rmtree(self.root / ".git")
        self.init_repo(self.root, origin=False)
        (self.root / "origin").mkdir()  # a local path that coincidentally is named like the remote
        subprocess.run(["git", "init", "-q", "--bare", str(self.root / "origin")], check=True, env=self.env)
        self.put_state(latest="0.2.0", checked_at=time.time() - 2 * DAY)
        self.refresh(FAKE_GIT="tags")
        self.assertEqual([l for l in self.git_log() if "ls-remote" in l], [])
        u = self.get_update()
        self.assertAlmostEqual(u["retry_at"], time.time() + HOUR, delta=5)
        self.assertEqual(u["latest"], "0.2.0")

    def test_refresh_origin_resolved_without_git_config_file(self):  # AC-9
        self.refresh(FAKE_GIT="tags", GIT_CONFIG="/dev/null")
        self.assertEqual(len([l for l in self.git_log() if "ls-remote" in l]), 1)
        self.assertEqual(self.get_update()["latest"], "0.10.0")

    def test_refresh_non_utf8_tag_listing_still_yields_latest(self):  # AC-9
        self.refresh(FAKE_GIT="badbytes")
        u = self.get_update()
        self.assertEqual(u.get("latest"), "0.2.0")
        self.assertIn("checked_at", u)


class CliTest(Base):
    def test_notice_cli_silent_without_tty(self):
        env = {**self.env, "FAKE_GIT": "tags"}
        r = subprocess.run(["python3", "-I", str(BIN / "flowy_version.py"), "notice"], env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=10)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
