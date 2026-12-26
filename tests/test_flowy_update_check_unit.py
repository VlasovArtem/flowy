"""Unit tests for the update notice and refresh in bin/flowy_version.py: git, spawn and clock are mocked.

Cache fields: latest, checked_at and retry_at, in epoch seconds. The real git, pty and process-group
boundaries stay in tests/test_flowy_update_check.py.
"""
import contextlib
import io
import json
import os
import pathlib
import signal
import subprocess
import tempfile
import unittest
from unittest import mock

from tests.helpers import ROOT, load_version_module

mod = load_version_module()

HOUR, DAY = 3600, 86400
NOW = 2_000_000.0
ORIGIN = "https://example.invalid/flowy.git"
TAGS = ("aaa\trefs/tags/v0.2.0\nbbb\trefs/tags/v0.10.0\nccc\trefs/tags/v0.2.0-rc1\nddd\trefs/tags/junk\n"
        "eee\trefs/tags/v0.9.0^{}\n")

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


class Proc:
    """A finished `git ls-remote` child."""
    pid = 4242
    stdout = None

    def __init__(self, out="", returncode=0, timeouts=0):
        self.out, self.returncode, self.timeouts = out, returncode, timeouts

    def communicate(self, timeout=None):
        if self.timeouts:
            self.timeouts -= 1
            raise subprocess.TimeoutExpired("git", timeout)
        return self.out, None


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        t = pathlib.Path(tmp.name)
        self.tmp = t
        self.root = t / "root"
        self.root.mkdir()
        (self.root / "VERSION").write_text("0.1.0\n")
        self.state = t / "home" / ".config" / "flowy" / "state.json"
        self.cfg = t / "home" / ".config" / "flowy" / "config.json"
        self.env = {"HOME": str(t / "home")}
        clock = mock.patch.object(mod, "_now", return_value=NOW)
        self.clock = clock.start()
        self.addCleanup(clock.stop)

    def put_state(self, **update):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_text(json.dumps({"update": update}))

    def write_state(self, text):
        self.state.parent.mkdir(parents=True, exist_ok=True)
        self.state.write_bytes(text.encode() if isinstance(text, str) else text)

    def get_update(self):
        return json.loads(self.state.read_text()).get("update", {})

    def notice(self, env=None, tty=True):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            mod.notice(self.root, self.state, self.cfg, self.env if env is None else env, tty)
        return out.getvalue()

    def refresh(self, out="", returncode=0, origin=ORIGIN, environ=None, popen=None, **popen_kw):
        """Run refresh with git mocked: `remote get-url` gives origin (OSError when None), ls-remote gives out."""
        def get_url(root, args, timeout, env=None):
            if origin is None:
                raise OSError("git remote failed")
            return origin
        self.git_url = mock.Mock(side_effect=get_url)
        self.popen = popen or mock.Mock(return_value=Proc(out, returncode, **popen_kw))
        with mock.patch.dict(os.environ, environ or {}, clear=True), \
                mock.patch.object(mod, "run_git_bounded", self.git_url), \
                mock.patch.object(mod.subprocess, "Popen", self.popen):
            printed = io.StringIO()
            with contextlib.redirect_stdout(printed):
                mod.refresh(self.root, self.state)
        return printed.getvalue()


class NoticeTest(Base):
    def test_notice_prints_only_newer(self):
        self.put_state(latest="0.10.0", checked_at=NOW)
        self.assertEqual(
            self.notice().splitlines(),
            [f"flowy: 0.10.0 is available (installed 0.1.0); run git -C {self.root.resolve()} pull, then flowy doctor"],
        )
        for latest in ("0.1.0", "0.0.9", None, "", "garbage"):
            with self.subTest(latest=latest):
                self.put_state(latest=latest, checked_at=NOW) if latest is not None else self.put_state(checked_at=NOW)
                self.assertEqual(self.notice(), "")
        self.state.write_text("{not json")
        with mock.patch.object(mod.subprocess, "Popen"):
            self.assertEqual(self.notice(), "")

    def test_notice_skips_missing_version(self):
        (self.root / "VERSION").unlink()
        original = {"update": {"latest": "9.9.9", "checked_at": NOW - 2 * DAY}}
        self.write_state(json.dumps(original))
        with mock.patch.object(mod.subprocess, "Popen") as popen:
            self.assertEqual(self.notice(), "")
        self.assertFalse(popen.called)
        self.assertEqual(json.loads(self.state.read_text()), original)

    def test_notice_spawns_refresh_when_stale(self):
        with mock.patch.object(mod.subprocess, "Popen") as popen:
            self.put_state(checked_at=NOW - 25 * HOUR)
            self.notice()
            self.assertEqual(popen.call_count, 1)
            kw = popen.call_args.kwargs
            self.assertTrue(kw["start_new_session"])
            for k in ("stdin", "stdout", "stderr"):
                self.assertEqual(kw[k], subprocess.DEVNULL)
            self.assertIn("refresh", popen.call_args.args[0])
            self.assertIn("retry_at", self.get_update())

            popen.reset_mock()
            self.put_state(checked_at=NOW - HOUR)  # fresh
            self.notice()
            self.assertFalse(popen.called)

            self.put_state(checked_at=NOW - 25 * HOUR, retry_at=NOW + HOUR)  # backing off
            self.notice()
            self.assertFalse(popen.called)

            popen.reset_mock()
            self.state.unlink()  # no cache at all counts as stale
            self.notice()
            self.assertEqual(popen.call_count, 1)

    def test_notice_records_retry_before_spawn(self):
        self.put_state(latest="0.2.0", checked_at=NOW - 2 * DAY)
        seen = []

        def spawn(*args, **kwargs):
            seen.append(self.get_update().get("retry_at"))

        with mock.patch.object(mod.subprocess, "Popen", side_effect=spawn) as popen:
            self.notice()
            self.notice()
        self.assertEqual(seen, [NOW + HOUR])
        self.assertEqual(popen.call_count, 1)
        self.assertEqual(self.get_update()["latest"], "0.2.0")

    def test_notice_retries_after_clock_rollback(self):
        self.put_state(latest="0.2.0", checked_at=NOW + 2 * HOUR)
        with mock.patch.object(mod.subprocess, "Popen") as popen:
            self.notice()
            self.notice()
            self.assertEqual(popen.call_count, 1)
            self.assertEqual(self.get_update(), {"latest": "0.2.0", "retry_at": NOW + HOUR})

            self.clock.return_value = NOW + 2 * HOUR
            self.notice()
            self.assertEqual(popen.call_count, 2)

    def test_notice_does_not_spawn_on_attempt_write_failure(self):
        self.put_state(checked_at=NOW - 2 * DAY)
        before = self.state.read_bytes()
        with mock.patch.object(mod, "save_state", return_value=False), mock.patch.object(mod.subprocess, "Popen") as popen:
            self.notice()
        self.assertFalse(popen.called)
        self.assertEqual(self.state.read_bytes(), before)

    def test_notice_spawn_failure_keeps_retry(self):
        self.put_state(latest="0.2.0", checked_at=NOW - 2 * DAY)
        with mock.patch.object(mod.subprocess, "Popen", side_effect=OSError("spawn failed")):
            out = self.notice()
        self.assertIn("is available", out)
        self.assertEqual(self.get_update()["retry_at"], NOW + HOUR)

    def test_notice_repeats_on_consecutive_runs(self):
        self.put_state(latest="0.10.0", checked_at=NOW)
        self.assertNotEqual(self.notice(), "")
        self.assertNotEqual(self.notice(), "")
        self.put_state(latest="0.11.0", checked_at=NOW, notified_version="0.10.0", notified_at=NOW)
        self.assertIn("0.11.0", self.notice())

    def test_silent_conditions(self):
        self.put_state(latest="0.10.0", checked_at=NOW - 25 * HOUR)  # newer and stale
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

    def test_unwritable_state_no_crash(self):
        self.put_state(latest="0.10.0", checked_at=NOW - 25 * HOUR)
        before = self.state.read_bytes()
        with mock.patch.object(mod.subprocess, "Popen") as popen, \
                mock.patch.object(pathlib.Path, "write_text", side_effect=PermissionError("read-only")):
            out = self.notice()
        popen.assert_not_called()
        self.assertNotIn("Traceback", out)
        self.assertEqual(self.state.read_bytes(), before)

    def test_bin_flowy_notice_case_line(self):
        lines = [l for l in (ROOT / "bin" / "flowy").read_text().splitlines() if "flowy_version.py\" notice" in l]
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("case ${1:-} in board|doctor|list|init) "), lines[0])
        self.assertIn("notice >&2", lines[1])
        self.assertIn("add|update", lines[1])


class RefreshTest(Base):
    def test_refresh_writes_highest_tag(self):
        self.refresh(TAGS)
        u = self.get_update()
        self.assertEqual(u["latest"], "0.10.0")  # numeric, not lexical; rc, junk and ^{} ignored
        self.assertEqual(u["checked_at"], NOW)

    def test_refresh_success_clears_retry(self):
        self.put_state(latest="0.2.0", checked_at=NOW - 2 * DAY, retry_at=NOW + 10)
        self.refresh(TAGS)
        self.assertNotIn("retry_at", self.get_update())

    def test_refresh_failure_sets_retry(self):
        checked = NOW - 2 * DAY
        for name, kwargs in (("git exits non-zero", {"returncode": 1}), ("no git at all", {"origin": None})):
            with self.subTest(name):
                self.put_state(latest="0.2.0", checked_at=checked)
                self.assertEqual(self.refresh(**kwargs), "")
                self.assertEqual(self.get_update(), {"latest": "0.2.0", "checked_at": checked, "retry_at": NOW + HOUR})

    def test_refresh_timeout_kills_process_group_and_sets_retry(self):
        self.put_state(latest="0.2.0", checked_at=NOW - 2 * DAY)
        with mock.patch.object(mod.os, "killpg") as killpg:
            self.refresh(TAGS, timeouts=1)
        killpg.assert_called_once_with(Proc.pid, signal.SIGKILL)
        self.assertEqual(self.get_update(), {"latest": "0.2.0", "checked_at": NOW - 2 * DAY, "retry_at": NOW + HOUR})

    def test_refresh_timeout_with_stuck_pipe_closes_it(self):
        proc = Proc(timeouts=2)
        proc.stdout = mock.Mock()
        self.put_state(latest="0.2.0", checked_at=NOW - 2 * DAY)
        with mock.patch.object(mod.os, "killpg", side_effect=ProcessLookupError):
            self.refresh(popen=mock.Mock(return_value=proc))
        proc.stdout.close.assert_called_once()
        self.assertEqual(self.get_update()["retry_at"], NOW + HOUR)

    def test_refresh_ignores_partial_trailing_record(self):  # AC-8
        self.refresh("aaa\trefs/tags/v0.2.0\nbbb\trefs/tags/v0.3.0")
        self.assertEqual(self.get_update()["latest"], "0.2.0")  # v0.3.0 has no LF terminator

    def test_refresh_ignores_peeled_and_prerelease_higher_tags(self):  # AC-8
        self.refresh("aaa\trefs/tags/v0.2.0\nbbb\trefs/tags/v9.0.0^{}\nccc\trefs/tags/v8.0.0-rc1\n")
        self.assertEqual(self.get_update()["latest"], "0.2.0")

    def test_refresh_no_matching_tags_clears_latest(self):  # AC-8
        self.put_state(latest="0.5.0", checked_at=NOW - 2 * DAY, notified_version="0.5.0")
        self.refresh("aaa\trefs/tags/v0.2.0-rc1\nbbb\trefs/tags/v0.9.0^{}\nccc\trefs/tags/junk\n")
        u = self.get_update()
        self.assertIn("latest", u)
        self.assertIsNone(u["latest"])
        self.assertEqual(u["checked_at"], NOW)
        self.assertEqual(u["notified_version"], "0.5.0")

    def test_refresh_empty_success_clears_latest(self):  # AC-8
        self.put_state(latest="0.5.0", checked_at=NOW - 2 * DAY)
        self.refresh("")  # exit 0, no output
        u = self.get_update()
        self.assertIn("latest", u)
        self.assertIsNone(u["latest"])

    def test_refresh_ignores_ref_line_without_oid_tab(self):  # AC-8
        self.refresh("refs/tags/v9.9.9\naaa\trefs/tags/v0.2.0\n")
        self.assertEqual(self.get_update()["latest"], "0.2.0")

    def test_refresh_keeps_user_ssh_command(self):  # AC-9
        self.refresh(TAGS, environ={"GIT_SSH_COMMAND": "ssh -i /my/key -o BatchMode=no"})
        env = self.popen.call_args.kwargs["env"]
        self.assertEqual((env["GIT_TERMINAL_PROMPT"], env["GIT_ASKPASS"], env["GIT_SSH_COMMAND"], env["SSH_ASKPASS_REQUIRE"]),
                         ("0", "true", "ssh -i /my/key -o BatchMode=no", "never"))

    def test_refresh_does_not_invent_ssh_command(self):  # AC-9
        self.refresh(TAGS)
        self.assertNotIn("GIT_SSH_COMMAND", self.popen.call_args.kwargs["env"])

    def test_refresh_subprocess_is_detached_and_noninteractive(self):  # AC-9
        self.refresh(TAGS)
        self.popen.assert_called_once()
        self.assertEqual(self.popen.call_args.args[0], ["git", "-C", str(self.root), "ls-remote", "--tags", "origin"])
        kw = self.popen.call_args.kwargs
        self.assertEqual(kw["stdin"], subprocess.DEVNULL)
        self.assertTrue(kw["start_new_session"])
        self.assertEqual(kw["env"]["GIT_TERMINAL_PROMPT"], "0")
        self.assertEqual(kw["env"]["GIT_ASKPASS"], "true")
        self.assertEqual(kw["env"].get("SSH_ASKPASS_REQUIRE"), "never")

    def test_refresh_strips_repo_redirecting_git_env(self):  # AC-9
        redirect = {"GIT_DIR": "/o/.git", "GIT_WORK_TREE": "/o", "GIT_COMMON_DIR": "/o/.git", "KEEP": "1"}
        self.refresh(TAGS, environ=redirect)
        self.assertEqual(self.git_url.call_args.args[:2], (self.root, ["remote", "get-url", "origin"]))
        for env in (self.git_url.call_args.args[3] if len(self.git_url.call_args.args) > 3 else self.git_url.call_args.kwargs["env"],
                    self.popen.call_args.kwargs["env"]):
            for name in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR"):
                self.assertNotIn(name, env)
            self.assertEqual(env["KEEP"], "1")
        self.assertEqual(self.get_update()["latest"], "0.10.0")

    def test_refresh_requires_configured_origin(self):  # AC-9
        self.put_state(latest="0.2.0", checked_at=NOW - 2 * DAY)
        self.refresh(TAGS, origin="")
        self.popen.assert_not_called()
        self.assertEqual(self.get_update(), {"latest": "0.2.0", "checked_at": NOW - 2 * DAY, "retry_at": NOW + HOUR})

    def test_refresh_no_origin_no_prior_state_sets_retry_only(self):  # AC-9
        self.refresh(TAGS, origin=None)
        self.popen.assert_not_called()
        self.assertEqual(self.get_update(), {"retry_at": NOW + HOUR})

    def test_refresh_keeps_interleaved_acked(self):  # AC-12a (refresh reloads state before writing)
        self.put_state(latest="0.2.0", checked_at=NOW - 2 * DAY)

        def popen(*a, **kw):
            # a concurrent doctor acks while ls-remote runs
            self.state.write_text(json.dumps({"acked": "0.3.0", "update": {"latest": "0.2.0"}}))
            return Proc(TAGS)

        self.refresh(popen=mock.Mock(side_effect=popen))
        data = json.loads(self.state.read_text())
        self.assertEqual(data["acked"], "0.3.0")
        self.assertEqual(data["update"]["latest"], "0.10.0")

    def test_missing_state_is_still_written(self):
        self.refresh(TAGS)
        self.assertEqual(self.get_update()["latest"], "0.10.0")


class UnusableStateTest(Base):
    """AC-12: a missing state file is usable, an unreadable or malformed one is left alone."""

    def test_load_state_missing_is_empty(self):
        self.assertEqual(mod.load_state(self.state), {})

    def test_load_state_unusable_is_not_empty_dict(self):
        for name, text in UNUSABLE[:2]:
            with self.subTest(name):
                self.write_state(text)
                r = mod.load_state(self.state)
                self.assertNotEqual(r, {})
                self.assertFalse(isinstance(r, dict) and r == {})

    def test_load_state_permission_error_is_unusable(self):
        self.put_state(latest="0.2.0")
        with mock.patch.object(pathlib.Path, "read_text", side_effect=PermissionError("denied")):
            self.assertNotEqual(mod.load_state(self.state), {})

    def test_load_state_valid_object(self):
        self.put_state(latest="0.2.0")
        self.assertEqual(mod.load_state(self.state), {"update": {"latest": "0.2.0"}})

    def test_notice_leaves_unusable_state_untouched(self):
        for name, text in UNUSABLE:
            with self.subTest(name), mock.patch.object(mod.subprocess, "Popen") as popen:
                self.write_state(text)
                self.assertEqual(self.notice(), "")
                self.assertEqual(self.state.read_bytes(), text.encode())
                self.assertFalse(popen.called)

    def test_refresh_leaves_unusable_state_untouched(self):
        for name, text in UNUSABLE:
            for result, kwargs in (("tags", {"out": TAGS}), ("failure", {"returncode": 1})):
                with self.subTest(name, result=result):
                    self.write_state(text)
                    self.refresh(**kwargs)
                    self.assertEqual(self.state.read_bytes(), text.encode())

    def test_merge_update_leaves_unusable_state_untouched(self):
        for name, text in UNUSABLE:
            with self.subTest(name):
                self.write_state(text)
                mod._merge_update(self.state, retry_at=1.0)
                self.assertEqual(self.state.read_bytes(), text.encode())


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
        self.put_state(latest="0.10.0", checked_at=NOW - 2 * DAY)
        other = {"acked": "0.2.0", "update": {"latest": "0.11.0", "checked_at": NOW - 2 * DAY}}
        with self.inject_after_first_load(other), mock.patch.object(mod.subprocess, "Popen") as popen:
            out = self.notice()
        popen.assert_called_once()
        self.assertIn("0.10.0 is available", out)
        data = json.loads(self.state.read_text())
        self.assertEqual(data.get("acked"), "0.2.0")
        self.assertEqual(data["update"]["retry_at"], NOW + HOUR)
        self.assertEqual(data["update"]["latest"], "0.11.0")

    def test_notice_skips_attempt_after_interleaved_update(self):
        cases = {
            "attempt": {"checked_at": NOW - 2 * DAY, "retry_at": NOW + 1 + HOUR},
            "success": {"checked_at": NOW + 1},
        }
        for name, update in cases.items():
            with self.subTest(name=name):
                self.put_state(checked_at=NOW - 2 * DAY)
                changed = {"acked": "0.3.0", "update": update}
                self.clock.side_effect = [NOW, NOW + 1]
                with self.inject_after_first_load(changed), mock.patch.object(mod.subprocess, "Popen") as popen:
                    self.notice()
                self.clock.side_effect = None
                popen.assert_not_called()
                self.assertEqual(self.state.read_text(), json.dumps(changed))

    def test_merge_update_preserves_other_top_level_keys(self):
        self.write_state(json.dumps({"acked": "0.3.0", "update": {"latest": "0.2.0", "checked_at": 5}}))
        mod._merge_update(self.state, retry_at=7)
        self.assertEqual(json.loads(self.state.read_text()),
                         {"acked": "0.3.0", "update": {"latest": "0.2.0", "checked_at": 5, "retry_at": 7}})


if __name__ == "__main__":
    unittest.main()
