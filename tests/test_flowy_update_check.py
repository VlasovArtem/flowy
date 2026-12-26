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

    def test_notice_prints_only_newer(self):
        fresh = time.time()
        self.put_state(latest="0.10.0", checked_at=fresh)
        out = self.notice()
        self.assertEqual(
            out.splitlines(),
            [f"flowy: 0.10.0 is available (installed 0.1.0); run git -C {self.root.resolve()} pull, then flowy doctor"],
        )
        for latest in ("0.1.0", "0.0.9", None, "", "garbage"):
            with self.subTest(latest=latest):
                self.put_state(latest=latest, checked_at=fresh) if latest is not None else self.put_state(checked_at=fresh)
                self.assertEqual(self.notice(), "")
        self.state.write_text("{not json")
        with mock.patch.object(mod.subprocess, "Popen"):
            self.assertEqual(self.notice(), "")

    def test_notice_skips_missing_version(self):
        (self.root / "VERSION").unlink()
        original = {"update": {"latest": "9.9.9", "checked_at": time.time() - 2 * DAY}}
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(json.dumps(original))
        with mock.patch.object(mod.subprocess, "Popen") as popen:
            self.assertEqual(self.notice(), "")
        self.assertFalse(popen.called)
        self.assertEqual(json.loads(self.state.read_text()), original)

    def test_notice_spawns_refresh_when_stale(self):
        now = time.time()
        with mock.patch.object(mod.subprocess, "Popen") as popen:
            self.put_state(checked_at=now - 25 * HOUR)
            self.notice()
            self.assertEqual(popen.call_count, 1)
            kw = popen.call_args.kwargs
            self.assertTrue(kw["start_new_session"])
            for k in ("stdin", "stdout", "stderr"):
                self.assertEqual(kw[k], subprocess.DEVNULL)
            self.assertIn("refresh", popen.call_args.args[0])
            self.assertIn("retry_at", self.get_update())

            popen.reset_mock()
            self.put_state(checked_at=now - HOUR)  # fresh
            self.notice()
            self.assertFalse(popen.called)

            self.put_state(checked_at=now - 25 * HOUR, retry_at=now + HOUR)  # backing off
            self.notice()
            self.assertFalse(popen.called)

            self.put_state(checked_at=now - 25 * HOUR, retry_at=now + HOUR)
            self.notice()
            self.assertFalse(popen.called)

            popen.reset_mock()
            self.state.unlink()  # no cache at all counts as stale
            self.notice()
            self.assertEqual(popen.call_count, 1)

    def test_notice_records_retry_before_spawn(self):
        now = 2_000_000.0
        self.put_state(latest="0.2.0", checked_at=now - 2 * DAY)
        seen = []
        def spawn(*args, **kwargs):
            seen.append(self.get_update().get("retry_at"))
        with (
            mock.patch.object(mod, "_now", return_value=now),
            mock.patch.object(mod.subprocess, "Popen", side_effect=spawn) as popen,
        ):
            self.notice()
            self.notice()
        self.assertEqual(seen, [now + HOUR])
        self.assertEqual(popen.call_count, 1)
        self.assertEqual(self.get_update()["latest"], "0.2.0")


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
    def test_notice_retries_after_clock_rollback(self):
        now = 2_000_000.0
        self.put_state(latest="0.2.0", checked_at=now + 2 * HOUR)
        with mock.patch.object(mod, "_now", return_value=now) as clock:
            with mock.patch.object(mod.subprocess, "Popen") as popen:
                self.notice()
                self.notice()
                self.assertEqual(popen.call_count, 1)
                self.assertEqual(self.get_update(), {"latest": "0.2.0", "retry_at": now + HOUR})

                clock.return_value = now + 2 * HOUR
                self.notice()
                self.assertEqual(popen.call_count, 2)

    def test_notice_does_not_spawn_on_attempt_write_failure(self):
        self.put_state(checked_at=time.time() - 2 * DAY)
        before = self.state.read_bytes()
        with mock.patch.object(mod, "save_state", return_value=False), mock.patch.object(mod.subprocess, "Popen") as popen:
            self.notice()
        self.assertFalse(popen.called)
        self.assertEqual(self.state.read_bytes(), before)

    def test_notice_spawn_failure_keeps_retry(self):
        self.put_state(latest="0.2.0", checked_at=time.time() - 2 * DAY)
        with mock.patch.object(mod.subprocess, "Popen", side_effect=OSError("spawn failed")):
            out = self.notice()
        self.assertIn("is available", out)
        self.assertGreater(self.get_update()["retry_at"], time.time())

    def test_refresh_success_clears_retry(self):
        self.put_state(latest="0.2.0", checked_at=time.time() - 2 * DAY, retry_at=time.time() + 10)
        self.refresh(FAKE_GIT="tags")
        self.assertNotIn("retry_at", self.get_update())

    def test_notice_repeats_on_consecutive_runs(self):
        self.put_state(latest="0.10.0", checked_at=time.time())
        self.assertNotEqual(self.notice(), "")
        self.assertNotEqual(self.notice(), "")
        self.put_state(latest="0.11.0", checked_at=time.time(), notified_version="0.10.0", notified_at=time.time())
        self.assertIn("0.11.0", self.notice())

    def test_silent_conditions(self):
        self.put_state(latest="0.10.0", checked_at=time.time() - 25 * HOUR)  # newer and stale
        before = self.state.read_bytes()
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
                self.assertEqual(self.state.read_bytes(), before)
        with self.subTest("malformed config"), mock.patch.object(mod.subprocess, "Popen") as popen:
            self.cfg.write_text("{x")
            self.assertIn("0.10.0 is available", self.notice())
            popen.assert_called_once()
        self.cfg.unlink()
        for extra in ({"CI": ""}, {"FLOWY_NO_UPDATE_CHECK": "0"}):
            with self.subTest(extra=extra), mock.patch.object(mod.subprocess, "Popen") as popen:
                self.state.write_bytes(before)
                self.assertIn("0.10.0 is available", self.notice(env={**self.env, **extra}))
                popen.assert_called_once()

    def test_refresh_failure_sets_retry(self):
        checked = time.time() - 2 * DAY
        self.put_state(latest="0.2.0", checked_at=checked)
        self.assertEqual(self.refresh(FAKE_GIT="fail"), "")
        u = self.get_update()
        self.assertAlmostEqual(u["retry_at"], time.time() + HOUR, delta=5)
        self.assertEqual(u["checked_at"], checked)
        self.assertEqual(u["latest"], "0.2.0")
        self.put_state(latest="0.2.0", checked_at=checked)
        empty = self.fakebin.parent / "empty"
        empty.mkdir()
        self.assertEqual(self.refresh(PATH=str(empty)), "")  # no git at all
        u = self.get_update()
        self.assertAlmostEqual(u["retry_at"], time.time() + HOUR, delta=5)
        self.assertEqual(u["checked_at"], checked)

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

    def test_bin_flowy_notice_case_line(self):
        lines = [l for l in (ROOT / "bin" / "flowy").read_text().splitlines() if "flowy_version.py\" notice" in l]
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("case ${1:-} in board|doctor|list|init) "), lines[0])
        self.assertIn("notice >&2", lines[1])
        self.assertIn("add|update", lines[1])

    def test_only_ls_remote_tags(self):
        self.refresh(FAKE_GIT="tags")
        self.assertEqual(self.git_log(), [f"-C {self.root} ls-remote --tags origin"])
        env_log = pathlib.Path(str(self.log) + ".env")
        self.assertEqual(env_log.read_text().splitlines(), ["0|true||never"])

    def test_unwritable_state_no_crash(self):
        self.put_state(latest="0.10.0", checked_at=time.time() - 25 * HOUR)
        before = self.state.read_bytes()
        d = self.state.parent
        d.chmod(0o500)
        self.addCleanup(d.chmod, 0o700)
        if os.access(d, os.W_OK):
            self.skipTest("directory stays writable (root)")
        with mock.patch.object(mod.subprocess, "Popen") as popen:
            out = self.notice()
        popen.assert_not_called()
        self.assertNotIn("Traceback", out)
        self.assertEqual(self.refresh(FAKE_GIT="tags"), "")
        self.assertEqual(self.state.read_bytes(), before)


UNUSABLE = [
    ("malformed json", "{not json"),
    ("array", "[1]"),
    ("null update", '{"update": null}'),
    ("array update", '{"update": []}'),
    ("string update", '{"update": "x"}'),
    ("string checked_at", '{"update": {"latest": "0.10.0", "checked_at": "abc"}}'),
    ("bool checked_at", '{"update": {"latest": "0.10.0", "checked_at": true}}'),
    ("nan checked_at", '{"update": {"latest": "0.10.0", "checked_at": NaN}}'),
    ("inf checked_at", '{"update": {"latest": "0.10.0", "checked_at": Infinity}}'),
    ("string retry_at", '{"update": {"latest": "0.10.0", "retry_at": "abc"}}'),
    ("bool retry_at", '{"update": {"latest": "0.10.0", "retry_at": false}}'),
    ("nan retry_at", '{"update": {"latest": "0.10.0", "retry_at": NaN}}'),
    ("-inf retry_at", '{"update": {"latest": "0.10.0", "retry_at": -Infinity}}'),
    ("garbage latest", '{"update": {"latest": "garbage", "checked_at": 1}}'),
    ("prerelease latest", '{"update": {"latest": "1.2.3-rc1", "checked_at": 1}}'),
]


class RefreshDeltaTest(Base):
    """AC-8 / AC-9: tag parsing and the refresh subprocess environment."""

    def test_refresh_ignores_partial_trailing_record(self):  # AC-8
        self.refresh(FAKE_GIT="partial")
        self.assertEqual(self.get_update()["latest"], "0.2.0")  # v0.3.0 has no LF terminator

    def test_refresh_ignores_peeled_and_prerelease_higher_tags(self):  # AC-8
        self.refresh(FAKE_GIT="peeled")
        self.assertEqual(self.get_update()["latest"], "0.2.0")

    def test_refresh_no_matching_tags_clears_latest(self):  # AC-8
        self.put_state(latest="0.5.0", checked_at=time.time() - 2 * DAY, notified_version="0.5.0")
        before = time.time()
        self.refresh(FAKE_GIT="none")
        u = self.get_update()
        self.assertIn("latest", u)
        self.assertIsNone(u["latest"])
        self.assertGreaterEqual(u["checked_at"], before - 1)
        self.assertEqual(u["notified_version"], "0.5.0")

    def test_refresh_empty_success_clears_latest(self):  # AC-8
        self.put_state(latest="0.5.0", checked_at=time.time() - 2 * DAY)
        self.refresh(FAKE_GIT="")  # exit 0, no output
        u = self.get_update()
        self.assertIn("latest", u)
        self.assertIsNone(u["latest"])

    def test_refresh_keeps_user_ssh_command(self):  # AC-9
        self.refresh(FAKE_GIT="tags", GIT_SSH_COMMAND="ssh -i /my/key -o BatchMode=no")
        env_log = pathlib.Path(str(self.log) + ".env")
        self.assertEqual(env_log.read_text().splitlines(), ["0|true|ssh -i /my/key -o BatchMode=no|never"])

    def test_refresh_does_not_invent_ssh_command(self):  # AC-9
        self.refresh(FAKE_GIT="tags")
        env_log = pathlib.Path(str(self.log) + ".env")
        self.assertEqual(env_log.read_text().splitlines(), ["0|true||never"])

    def test_refresh_subprocess_is_detached_and_noninteractive(self):  # AC-9
        real = subprocess.Popen
        with mock.patch.object(mod.subprocess, "Popen", wraps=real) as popen:
            self.refresh(FAKE_GIT="tags")
        calls = [c for c in popen.call_args_list if "ls-remote" in c.args[0]]
        self.assertEqual(len(calls), 1)
        kw = calls[0].kwargs
        self.assertEqual(kw["stdin"], subprocess.DEVNULL)
        self.assertTrue(kw["start_new_session"])
        self.assertEqual(kw["env"]["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(kw["env"]["GIT_ASKPASS"], "true")
        self.assertEqual(kw["env"].get("SSH_ASKPASS_REQUIRE"), "never")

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

    def test_refresh_ignores_ref_line_without_oid_tab(self):  # AC-8
        self.refresh(FAKE_GIT="barerefs")
        self.assertEqual(self.get_update()["latest"], "0.2.0")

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

    def test_refresh_no_origin_no_prior_state_sets_retry_only(self):  # AC-9
        shutil.rmtree(self.root / ".git")
        self.init_repo(self.root, origin=False)
        (self.root / "origin").mkdir()
        self.refresh(FAKE_GIT="tags")
        self.assertEqual(self.git_log(), [])
        u = self.get_update()
        self.assertAlmostEqual(u["retry_at"], time.time() + HOUR, delta=5)
        self.assertNotIn("latest", u)
        self.assertNotIn("checked_at", u)


class UnusableStateTest(Base):
    """AC-12: a missing state file is usable, an unreadable or malformed one is left alone."""

    def test_load_state_missing_is_empty(self):
        self.assertEqual(mod.load_state(self.state), {})

    def test_load_state_unusable_is_not_empty_dict(self):
        for name, text in UNUSABLE[:2]:
            with self.subTest(name):
                self.state.parent.mkdir(parents=True, exist_ok=True)
                self.state.write_text(text)
                r = mod.load_state(self.state)
                self.assertNotEqual(r, {})
                self.assertFalse(isinstance(r, dict) and r == {})

    def test_load_state_permission_error_is_unusable(self):
        if os.geteuid() == 0:
            self.skipTest("root ignores permissions")
        self.put_state(latest="0.2.0")
        self.state.chmod(0)
        self.addCleanup(self.state.chmod, 0o600)
        self.assertNotEqual(mod.load_state(self.state), {})

    def test_load_state_valid_object(self):
        self.put_state(latest="0.2.0")
        self.assertEqual(mod.load_state(self.state), {"update": {"latest": "0.2.0"}})

    def test_notice_leaves_unusable_state_untouched(self):
        for name, text in UNUSABLE:
            with self.subTest(name), mock.patch.object(mod.subprocess, "Popen") as popen:
                self.state.parent.mkdir(parents=True, exist_ok=True)
                self.state.write_bytes(text.encode())
                self.assertEqual(self.notice(), "")
                self.assertEqual(self.state.read_bytes(), text.encode())
                self.assertFalse(popen.called)

    def test_refresh_leaves_unusable_state_untouched(self):
        for name, text in UNUSABLE:
            with self.subTest(name):
                self.state.parent.mkdir(parents=True, exist_ok=True)
                self.state.write_bytes(text.encode())
                self.refresh(FAKE_GIT="tags")
                self.assertEqual(self.state.read_bytes(), text.encode())

    def test_refresh_failure_leaves_unusable_state_untouched(self):
        for name, text in UNUSABLE:
            with self.subTest(name):
                self.state.parent.mkdir(parents=True, exist_ok=True)
                self.state.write_bytes(text.encode())
                self.refresh(FAKE_GIT="fail")
                self.assertEqual(self.state.read_bytes(), text.encode())

    def test_merge_update_leaves_unusable_state_untouched(self):
        for name, text in UNUSABLE:
            with self.subTest(name):
                self.state.parent.mkdir(parents=True, exist_ok=True)
                self.state.write_bytes(text.encode())
                mod._merge_update(self.state, retry_at=1.0)
                self.assertEqual(self.state.read_bytes(), text.encode())

    def test_missing_state_is_still_written(self):
        self.refresh(FAKE_GIT="tags")
        self.assertEqual(self.get_update()["latest"], "0.10.0")


class InterleavedWriteTest(Base):
    """AC-12a: state is reloaded immediately before the write."""

    def inject_after_first_load(self, content):
        real = mod.load_state
        calls = []

        def wrapper(path):
            r = real(path)
            calls.append(1)
            if len(calls) == 1:
                pathlib.Path(path).parent.mkdir(parents=True, exist_ok=True)
                pathlib.Path(path).write_text(json.dumps(content))
            return r

        return mock.patch.object(mod, "load_state", side_effect=wrapper)

    def test_notice_merges_attempt_into_latest_state(self):
        now = 2_000_000.0
        self.put_state(latest="0.10.0", checked_at=now - 2 * DAY)
        other = {"acked": "0.2.0", "update": {"latest": "0.11.0", "checked_at": now - 2 * DAY}}
        with (
            self.inject_after_first_load(other),
            mock.patch.object(mod, "_now", return_value=now),
            mock.patch.object(mod.subprocess, "Popen") as popen,
        ):
            out = self.notice()
        popen.assert_called_once()
        self.assertIn("0.10.0 is available", out)
        data = json.loads(self.state.read_text())
        self.assertEqual(data.get("acked"), "0.2.0")
        self.assertEqual(data["update"]["retry_at"], now + HOUR)
        self.assertEqual(data["update"]["latest"], "0.11.0")

    def test_notice_skips_attempt_after_interleaved_update(self):
        now = 2_000_000.0
        cases = {
            "attempt": {"checked_at": now - 2 * DAY, "retry_at": now + 1 + HOUR},
            "success": {"checked_at": now + 1},
        }
        for name, update in cases.items():
            with self.subTest(name=name):
                self.put_state(checked_at=now - 2 * DAY)
                changed = {"acked": "0.3.0", "update": update}
                with (
                    self.inject_after_first_load(changed),
                    mock.patch.object(mod, "_now", side_effect=[now, now + 1]),
                    mock.patch.object(mod.subprocess, "Popen") as popen,
                ):
                    self.notice()
                popen.assert_not_called()
                self.assertEqual(self.state.read_text(), json.dumps(changed))

    def test_merge_update_preserves_other_top_level_keys(self):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(json.dumps({"acked": "0.3.0", "update": {"latest": "0.2.0", "checked_at": 5}}))
        mod._merge_update(self.state, retry_at=7)
        self.assertEqual(json.loads(self.state.read_text()),
                         {"acked": "0.3.0", "update": {"latest": "0.2.0", "checked_at": 5,
                                                       "retry_at": 7}})

    def test_refresh_keeps_interleaved_acked(self):  # AC-12a (guard: refresh already reloads before writing)
        self.put_state(latest="0.2.0", checked_at=time.time() - 2 * DAY)
        real = subprocess.Popen

        def popen(*a, **kw):
            p = real(*a, **kw)
            if "ls-remote" in a[0]:  # a concurrent doctor acks while ls-remote runs
                self.state.write_text(json.dumps({"acked": "0.3.0", "update": {"latest": "0.2.0"}}))
            return p

        with mock.patch.object(mod.subprocess, "Popen", popen):
            self.refresh(FAKE_GIT="tags")
        data = json.loads(self.state.read_text())
        self.assertEqual(data["acked"], "0.3.0")
        self.assertEqual(data["update"]["latest"], "0.10.0")


class CliTest(Base):
    def test_notice_cli_silent_without_tty(self):
        env = {**self.env, "FAKE_GIT": "tags"}
        r = subprocess.run(["python3", "-I", str(BIN / "flowy_version.py"), "notice"], env=env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=10)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))
        self.assertFalse(self.state.exists())


if __name__ == "__main__":
    unittest.main()
