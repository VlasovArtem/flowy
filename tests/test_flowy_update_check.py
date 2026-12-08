"""Tests for the update notice and the detached refresh in bin/flowy_version.py (fake git on PATH).

State layout assumed: state.json {"update": {"latest", "checked_at", "retry_at", "notified_at", "notified_version"}}
with epoch-second numbers.
"""
import contextlib
import io
import json
import os
import pathlib
import pty
import select
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
import uuid
from unittest import mock

from tests.helpers import BIN, ROOT, load_version_module

mod = load_version_module()

FAKE_GIT = """#!/bin/sh
# fake git: ls-remote is scripted by $FAKE_GIT, everything else goes to the real git
case "$*" in
  *ls-remote*)
    [ -n "$FAKE_GIT_LOG" ] && printf '%s\\n' "$*" >> "$FAKE_GIT_LOG"
    [ -n "$FAKE_GIT_LOG" ] && printf '%s|%s|%s\\n' "$GIT_TERMINAL_PROMPT" "$GIT_ASKPASS" "$GIT_SSH_COMMAND" >> "$FAKE_GIT_LOG.env"
    case "$FAKE_GIT" in
      tags)
        printf 'aaa\\trefs/tags/v0.2.0\\nbbb\\trefs/tags/v0.10.0\\nccc\\trefs/tags/v0.2.0-rc1\\nddd\\trefs/tags/junk\\n'
        printf 'eee\\trefs/tags/v0.9.0^{}\\n'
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
        g.write_text(FAKE_GIT)
        g.chmod(g.stat().st_mode | stat.S_IXUSR)
        self.log = t / "git.log"
        self.env = {
            "HOME": str(self.home),
            "PATH": f"{self.fakebin}{os.pathsep}{os.environ['PATH']}",
            "REAL_GIT": shutil.which("git"),
            "FLOWY_VERSION_ROOT": str(self.root),
            "FAKE_GIT_LOG": str(self.log),
        }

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

    def make_lock(self):
        lock = self.state.parent / "refresh.lock"
        lock.parent.mkdir(parents=True, exist_ok=True)
        lock.write_text("1")
        return lock

    def git_log(self):
        return self.log.read_text().splitlines() if self.log.exists() else []


class UpdateTest(Base):
    def test_refresh_writes_highest_tag(self):
        before = time.time()
        lock = self.make_lock()
        self.refresh(FAKE_GIT="tags")
        self.assertFalse(lock.exists())
        u = self.get_update()
        self.assertEqual(u["latest"], "0.10.0")  # numeric, not lexical; rc, junk and ^{} ignored
        self.assertGreaterEqual(u["checked_at"], before - 1)
        self.assertLessEqual(u["checked_at"], time.time() + 1)

    def test_notice_prints_only_newer(self):
        fresh = time.time()
        self.put_state(latest="0.10.0", checked_at=fresh)
        out = self.notice()
        self.assertEqual(out.splitlines(),
                         [f"flowy 0.10.0 is available (you have 0.1.0): git -C {self.root} pull; flowy doctor"])
        for latest in ("0.1.0", "0.0.9", None, "", "garbage"):
            with self.subTest(latest=latest):
                self.put_state(latest=latest, checked_at=fresh) if latest is not None else self.put_state(checked_at=fresh)
                self.assertEqual(self.notice(), "")
        self.state.write_text("{not json")
        with mock.patch.object(mod.subprocess, "Popen"):
            self.assertEqual(self.notice(), "")

    def test_notice_spawns_refresh_when_stale(self):
        now = time.time()
        lock = self.state.parent / "refresh.lock"
        with mock.patch.object(mod.subprocess, "Popen") as popen:
            self.put_state(checked_at=now - 25 * HOUR)
            self.notice()
            self.assertEqual(popen.call_count, 1)
            kw = popen.call_args.kwargs
            self.assertTrue(kw["start_new_session"])
            for k in ("stdin", "stdout", "stderr"):
                self.assertEqual(kw[k], subprocess.DEVNULL)
            self.assertIn("refresh", popen.call_args.args[0])
            self.assertTrue(lock.exists())
            lock.unlink()

            popen.reset_mock()
            self.put_state(checked_at=now - HOUR)  # fresh
            self.notice()
            self.assertFalse(popen.called)

            self.put_state(checked_at=now - 25 * HOUR, retry_at=now + HOUR)  # backing off
            self.notice()
            self.assertFalse(popen.called)

            self.put_state(checked_at=now - 25 * HOUR)
            lock.write_text("")  # a refresh is running (lock younger than 1 min)
            self.notice()
            self.assertFalse(popen.called)

            old = now - 120
            os.utime(lock, (old, old))  # stale lock after a crash is ignored
            self.notice()
            self.assertEqual(popen.call_count, 1)

            popen.reset_mock()
            self.state.unlink()  # no cache at all counts as stale
            lock.unlink(missing_ok=True)
            self.notice()
            self.assertEqual(popen.call_count, 1)

    def test_notice_at_most_once_per_version_per_day(self):
        self.put_state(latest="0.10.0", checked_at=time.time())
        self.assertNotEqual(self.notice(), "")
        u = self.get_update()
        self.assertEqual(u["notified_version"], "0.10.0")
        self.assertIn("notified_at", u)
        self.assertEqual(self.notice(), "")
        # a day later it is shown again; a newer version is shown at once
        self.put_state(latest="0.10.0", checked_at=time.time(), notified_version="0.10.0",
                       notified_at=time.time() - 25 * HOUR)
        self.assertNotEqual(self.notice(), "")
        self.put_state(latest="0.11.0", checked_at=time.time(), notified_version="0.10.0", notified_at=time.time())
        self.assertIn("0.11.0", self.notice())

    def test_silent_conditions(self):
        self.put_state(latest="0.10.0", checked_at=time.time() - 25 * HOUR)  # newer and stale
        cases = [
            ("no tty", {}, False, None),
            ("CI", {"CI": "1"}, True, None),
            ("env opt-out", {"FLOWY_NO_UPDATE_CHECK": "1"}, True, None),
            ("config opt-out", {}, True, '{"update_check": false}'),
        ]
        for name, extra, tty, cfg in cases:
            with self.subTest(name), mock.patch.object(mod.subprocess, "Popen") as popen:
                if cfg is not None:
                    self.cfg.parent.mkdir(parents=True, exist_ok=True)
                    self.cfg.write_text(cfg)
                self.assertEqual(self.notice(env={**self.env, **extra}, tty=tty), "")
                self.assertFalse(popen.called)
                self.assertFalse((self.state.parent / "refresh.lock").exists())
        with self.subTest("malformed config"), mock.patch.object(mod.subprocess, "Popen"):
            self.cfg.write_text("{x")
            self.assertIn("0.10.0 is available", self.notice())

    def test_refresh_failure_sets_retry(self):
        checked = time.time() - 2 * DAY
        self.put_state(latest="0.2.0", checked_at=checked)
        lock = self.make_lock()
        self.assertEqual(self.refresh(FAKE_GIT="fail"), "")
        self.assertFalse(lock.exists())
        u = self.get_update()
        self.assertAlmostEqual(u["retry_at"], time.time() + HOUR, delta=5)
        self.assertEqual(u["checked_at"], checked)
        self.assertEqual(u["latest"], "0.2.0")
        self.put_state(latest="0.2.0", checked_at=checked)
        empty = self.fakebin.parent / "empty"
        empty.mkdir()
        lock = self.make_lock()
        self.assertEqual(self.refresh(PATH=str(empty)), "")  # no git at all
        u = self.get_update()
        self.assertAlmostEqual(u["retry_at"], time.time() + HOUR, delta=5)
        self.assertEqual(u["checked_at"], checked)
        self.assertFalse(lock.exists())

    def test_refresh_timeout_kills_group(self):
        marker = f"flowy-test-{uuid.uuid4().hex}"
        # the fake git's `sleep 30` children inherit no marker, so make the marker part of the repo path argument
        root = self.root.parent / marker
        root.mkdir()
        (root / "VERSION").write_text("0.1.0\n")
        env = {**self.env, "FAKE_GIT": "slow", "FLOWY_VERSION_ROOT": str(root)}
        self.addCleanup(subprocess.run, ["pkill", "-f", marker], capture_output=True)
        lock = self.make_lock()
        start = time.time()
        r = subprocess.run(["python3", "-I", str(BIN / "flowy_version.py"), "refresh"], env=env,
                           capture_output=True, text=True, timeout=10)
        self.assertLess(time.time() - start, 5)
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout + r.stderr, "")
        time.sleep(0.3)
        pg = subprocess.run(["pgrep", "-f", marker], capture_output=True, text=True)
        self.assertEqual(pg.stdout.strip(), "")
        self.assertFalse(lock.exists())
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
        lock = self.state.parent / "refresh.lock"
        for args in (["list"],):
            with self.subTest(args=args):
                self.put_state(latest="99.0.0", checked_at=time.time())
                _, _, err = self.run_flowy_pty(args, self.flowy_env())
                self.assertIn("flowy 99.0.0 is available", err)
        for args in (["ws"], ["runtime"], ["version"], ["upgrade-notes"], ["report"], ["doc-review"]):
            with self.subTest(args=args):
                lock.unlink(missing_ok=True)
                self.put_state(latest="99.0.0", checked_at=time.time() - 25 * HOUR)
                _, _, err = self.run_flowy_pty(args, {**self.flowy_env(), "FAKE_GIT": "fail"})
                self.assertNotIn("is available", err)
                self.assertFalse(lock.exists())
                self.assertEqual([l for l in self.git_log() if "ls-remote" in l], [])

    def test_bin_flowy_notice_case_line(self):
        lines = [l for l in (ROOT / "bin" / "flowy").read_text().splitlines() if "flowy_version.py\" notice" in l]
        self.assertEqual(len(lines), 1)
        self.assertTrue(lines[0].startswith("case ${1:-} in board|doctor|list|init|workspace) "), lines[0])

    def test_only_ls_remote_tags(self):
        self.refresh(FAKE_GIT="tags")
        self.assertEqual(self.git_log(), [f"-C {self.root} ls-remote --tags origin"])
        env_log = pathlib.Path(str(self.log) + ".env")
        self.assertEqual(env_log.read_text().splitlines(), ["0|true|ssh -o BatchMode=yes"])

    def test_unwritable_state_no_crash(self):
        self.put_state(latest="0.10.0", checked_at=time.time() - 25 * HOUR)
        d = self.state.parent
        d.chmod(0o500)
        self.addCleanup(d.chmod, 0o700)
        if os.access(d, os.W_OK):
            self.skipTest("directory stays writable (root)")
        with mock.patch.object(mod.subprocess, "Popen"):
            out = self.notice()
        self.assertNotIn("Traceback", out)
        self.assertEqual(self.refresh(FAKE_GIT="tags"), "")
        self.assertEqual(self.get_update()["latest"], "0.10.0")  # unchanged: write failed silently
        self.assertLess(self.get_update()["checked_at"], time.time() - 24 * HOUR)


class CliTest(Base):
    def test_notice_cli_silent_without_tty(self):
        env = {**self.env, "FAKE_GIT": "tags"}
        r = subprocess.run(["python3", "-I", str(BIN / "flowy_version.py"), "notice"], env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=10)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
