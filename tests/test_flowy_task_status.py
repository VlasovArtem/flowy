"""bin/flowy_task_status.py: the agterm status, info text and OSC 9;4 progress bar of a task page."""
import json
import os
import pathlib
import stat
import sys
import tempfile
import time
import unittest

from tests.helpers import BIN
from tests.state_helper import write_state

sys.path.insert(0, str(BIN))
import flowy_task_status as ts  # noqa: E402
import flowy_task_view as tv  # noqa: E402

SID = "S-1"
FAKE = """#!/bin/sh
printf '%s\\t' "$@" >> "$FAKE_LOG"
echo >> "$FAKE_LOG"
if [ "$3" = "--help" ]; then echo "$FAKE_HELP"; exit 0; fi
if [ -n "$FAKE_HANG3" ] && [ "$FAKE_HANG3" = "$3" ]; then exec sleep 30; fi
if [ -n "$FAKE_FAIL3" ] && [ "$FAKE_FAIL3" = "$3" ]; then echo "boom" >&2; exit 1; fi
if [ "$FAKE_FAIL" = "$2" ]; then echo "boom" >&2; exit 1; fi
if [ "$FAKE_HANG" = "$2" ]; then exec sleep 30; fi
exit 0
"""
BEL = "\x07"


PHASES = len(tv.PROGRESS_PHASES)
IMPL_AT = tv.PROGRESS_PHASES.index("implement")
IMPL_PCT = IMPL_AT * 100 // PHASES
IMPL_TEXT = f"{IMPL_AT}/{PHASES}"


def osc(*parts):
    return "\x1b]9;4;" + ";".join(str(p) for p in parts) + BEL


class StatusCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.fdir = self.root / "feat"
        self.task = self.fdir / "tasks" / "1"
        (self.task / ".run").mkdir(parents=True)
        bindir = self.root / "fakebin"
        bindir.mkdir()
        fake = bindir / "agtermctl"
        fake.write_text(FAKE)
        fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
        self.log = self.root / "calls.log"
        self.tty = self.root / "tty"
        self.tty.write_text("")
        self.env = {"PATH": f"{bindir}:{os.environ['PATH']}", "TERM_PROGRAM": "agterm", "AGTERM_SESSION_ID": SID,
                    "FAKE_LOG": str(self.log)}

    def state(self, step="implement", needs=None, stage="implementation", **task):
        flow = {"attempt": 1, "step": step, "open": []}
        write_state(self.fdir, {"feature": "f", "tasks": {"1": {"stage": stage, "attempt": 1, "flow": flow, **task}},
             "needs": needs or []})
        return tv.load(self.fdir, 1)

    def status(self, **kw):
        kw.setdefault("tty_path", str(self.tty))
        kw.setdefault("env", self.env)
        return ts.Status(self.fdir, 1, **kw)

    def calls(self):
        if not self.log.exists():
            return []
        return [line.split("\t")[:-1] for line in self.log.read_text().splitlines()]

    def tty_text(self):
        return self.tty.read_text()

    def tick_lines(self):
        path = self.task / ".run" / "tick.log"
        return path.read_text().splitlines() if path.exists() else []


class StatusTest(StatusCase):
    def test_status_info_progress(self):
        with self.subTest("progress n/m"):
            s = self.status()
            s.update(self.state("implement"))
            self.assertEqual(self.calls(), [["session", "status", "active", "--target", SID],
                                            ["session", "info", "implementation · attempt 1 · -", "--target", SID]])
            self.assertEqual(self.tty_text(), osc(1, IMPL_PCT))
            with self.subTest("clear"):
                s.clear()
                self.assertEqual(self.tty_text(), osc(1, IMPL_PCT) + osc(0))
                last = self.calls()[2:]
                self.assertIn(["session", "status", "idle", "--target", SID], last)
                clear_info = [c for c in last if c[:3] == ["session", "info", "--clear"]]
                self.assertEqual(len(clear_info), 1)
                self.assertEqual(clear_info[0][-2:], ["--target", SID])
        with self.subTest("under 1% is indeterminate"):
            self.tty.write_text("")
            self.status().update(self.state("branch"))
            self.assertEqual(self.tty_text(), osc(3))
        with self.subTest("no session id, no call"):
            self.log.unlink(missing_ok=True)
            env = {k: v for k, v in self.env.items() if k != "AGTERM_SESSION_ID"}
            self.status(env=env).update(self.state("implement"))
            self.assertEqual(self.calls(), [])

    def test_state_per_lifecycle(self):
        cases = (("working", dict(step="implement"), "active"),
                 ("blocked step", dict(step="blocked"), "blocked"),
                 ("open need", dict(step="implement", needs=[{"id": "q-1-1", "task": 1, "text": "which db?"}]),
                  "blocked"),
                 ("waiting for PR review", dict(step="done", stage="pr-review", pr=7), "waiting"),
                 ("merged", dict(step="done", stage="merged", pr=7), "done"))
        for name, kw, want in cases:
            with self.subTest(name):
                self.log.unlink(missing_ok=True)
                view = self.state(**kw)
                self.assertEqual(tv.lifecycle(view), want)
                self.status().update(view)
                calls = self.calls()
                self.assertIn(["session", "status", want, "--target", SID], calls)
                info = [c for c in calls if c[:2] == ["session", "info"]]
                self.assertEqual(len(info), 1)
                if name != "open need":
                    self.assertTrue(info[0][2].startswith(f"{kw.get('stage', 'implementation')} · attempt 1"), info[0][2])
        with self.subTest("a change of lifecycle sends the new status once"):
            self.log.unlink(missing_ok=True)
            s = self.status()
            s.update(self.state("implement"))
            s.update(self.state("done", stage="pr-review", pr=7))
            s.update(self.state("done", stage="pr-review", pr=7))
            sent = [c[2] for c in self.calls() if c[:2] == ["session", "status"] and c[2] != "--help"]
            self.assertEqual(sent, ["active", "waiting"])

    def test_info_text_blocked_need(self):
        text = "abcdefghij" * 12
        view = self.state("blocked", needs=[{"id": "q-1-2", "task": 1, "text": text}])
        self.status().update(view)
        calls = self.calls()
        self.assertIn(["session", "status", "blocked", "--target", SID], calls)
        self.assertIn(["session", "info", f"q-1-2: {text[:80]}", "--target", SID], calls)

    def test_progress_fallback_text(self):
        cases = (("xterm", None, False), ("ghostty", "1.1.9", False), ("ghostty", "1.2.0", True),
                 ("agterm", None, True), ("agterm", "no-tty", False))
        view = self.state("implement")
        for program, version, escape in cases:
            with self.subTest(program=program, version=version):
                env = {"PATH": self.env["PATH"], "TERM_PROGRAM": program}
                tty = self.root / "tty-case"
                tty.write_text("")
                path = str(tty)
                if version == "no-tty":
                    path = str(self.root / "missing-dir" / "tty")
                elif version:
                    env["TERM_PROGRAM_VERSION"] = version
                s = ts.Status(self.fdir, 1, tty_path=path, env=env)
                s.update(view)
                self.assertEqual(s.progress_text(view), IMPL_TEXT)
                self.assertEqual(tty.read_text(), osc(1, IMPL_PCT) if escape else "")

    def test_progress_refused_fallback(self):
        self.env["FAKE_FAIL"] = "info"
        s = self.status()
        view = self.state("implement")
        s.update(view)
        self.assertEqual(len(self.tick_lines()), 1)
        self.assertIn("info", self.tick_lines()[0])
        self.assertEqual(s.progress_text(view), IMPL_TEXT)
        s.update(view)  # keeps running and tries again; the unchanged status is not sent twice
        self.assertEqual(len([c for c in self.calls() if c[:2] == ["session", "info"]]), 2)
        self.assertEqual(len([c for c in self.calls() if c[:2] == ["session", "status"]]), 1)

    def test_agtermctl_timeout(self):
        self.env["FAKE_HANG"] = "status"
        s = self.status(timeout=0.5)
        started = time.monotonic()
        s.update(self.state("implement"))
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(len(self.tick_lines()), 1)
        self.assertIn("status", self.tick_lines()[0])

    def sent_states(self):
        return [c[2] for c in self.calls() if c[:2] == ["session", "status"] and c[2] != "--help"]

    def test_status_values_from_help(self):
        view = self.state("done", stage="pr-review", pr=7)
        with self.subTest("help lists active, blocked only"):
            self.env["FAKE_HELP"] = "states: active, blocked"
            self.status().update(view)
            self.assertEqual(self.sent_states(), ["completed"])
            self.assertEqual(self.tick_lines(), [])
        with self.subTest("help lists waiting"):
            self.log.unlink(missing_ok=True)
            self.env["FAKE_HELP"] = "states: idle, active, waiting, blocked, done"
            self.status().update(view)
            self.assertEqual(self.sent_states(), ["waiting"])

    def test_status_timeout_logged_and_retried(self):
        self.env["FAKE_HELP"] = "states: idle, active, waiting, blocked, done"
        self.env["FAKE_HANG3"] = "waiting"
        s = self.status(timeout=0.5)
        view = self.state("done", stage="pr-review", pr=7)
        s.update(view)
        self.assertEqual(len(self.tick_lines()), 1)
        self.assertIn("status", self.tick_lines()[0])
        self.assertIn("completed", self.sent_states())
        s.update(view)
        self.assertEqual(self.sent_states().count("waiting"), 2)

    def test_green_state_never_active(self):
        pr = dict(step="done", stage="pr-review", pr=7)
        merged = dict(step="done", stage="merged", pr=7)
        with self.subTest("(a) help lists active, blocked only"):
            self.log.unlink(missing_ok=True)
            self.env["FAKE_HELP"] = "states: active, blocked"
            self.status().update(self.state(**pr))
            self.assertEqual(self.sent_states(), ["completed"])
        with self.subTest("(b) waiting listed but refused"):
            self.log.unlink(missing_ok=True)
            self.env["FAKE_HELP"] = "states: idle, active, waiting, blocked, done"
            self.env["FAKE_FAIL3"] = "waiting"
            self.status().update(self.state(**pr))
            self.assertEqual(self.sent_states(), ["waiting", "completed"])
            self.assertNotIn("active", self.sent_states())
            self.env.pop("FAKE_FAIL3")
        with self.subTest("(c) merged, help lists done"):
            self.log.unlink(missing_ok=True)
            self.env["FAKE_HELP"] = "states: idle, active, waiting, blocked, done"
            self.status().update(self.state(**merged))
            self.assertEqual(self.sent_states(), ["done"])
        with self.subTest("(d) merged, help lists neither"):
            self.log.unlink(missing_ok=True)
            self.env["FAKE_HELP"] = "states: active, blocked"
            self.status().update(self.state(**merged))
            self.assertEqual(self.sent_states(), ["completed"])

    def test_info_keeps_progress_when_bar_fails(self):
        import datetime
        started = (datetime.datetime.now() - datetime.timedelta(minutes=14, seconds=30)).isoformat(timespec="seconds")
        view = self.state("implement", run={"attempt": 1, "started": started})
        s = self.status(tty_path=str(self.root / "missing-dir" / "tty"))
        s.update(view)
        info = [c for c in self.calls() if c[:2] == ["session", "info"]]
        self.assertEqual(len(info), 1)
        for part in ("implementation", "attempt 1", "14m", IMPL_TEXT):
            self.assertIn(part, info[0][2])


if __name__ == "__main__":
    unittest.main()
