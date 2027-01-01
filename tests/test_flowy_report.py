"""flowy-task-step report (run as a subprocess): one event per report, .run files only when headless.

agtermctl is always a recording fake, so no test reaches the real one."""
import fcntl
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import time
import unittest

from tests.helpers import BIN, copy_tree, fake_calls, fake_cli
from tests.state_helper import read_state, write_state
from tests.test_flowy_events import REPO_NAME, EventCase

URL = f"https://github.com/{REPO_NAME}/pull/12"
ORCH = "ORCH-SESSION:ORCH-PANE"

# stands in for flowy-state in a copy of bin/: logs every `event` call, then runs the real one
# (or fails with the text of FAKE_STATE_ERROR)
LOGGING_STATE = """#!/usr/bin/env python3
import json, os, subprocess, sys, time
start = time.monotonic()
if os.environ.get("FAKE_STATE_ERROR"):
    code, out, err = 2, "", os.environ["FAKE_STATE_ERROR"] + "\\n"
else:
    r = subprocess.run([sys.argv[0] + ".real", *sys.argv[1:]], capture_output=True, text=True)
    code, out, err = r.returncode, r.stdout, r.stderr
if sys.argv[2] == "event":
    with open(os.environ["FAKE_STATE_LOG"], "a") as f:
        f.write(json.dumps({"code": code, "err": err, "start": start}) + "\\n")
sys.stdout.write(out)
sys.stderr.write(err)
sys.exit(code)
"""


def event_id(type_, data, attempt=1):
    digest = hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()[:12]
    return f"t1-a{attempt}-{type_}-{digest}"


class ReportCase(EventCase):
    def setUp(self):
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.agtermctl = fake_cli(self.tmp / "stubs" / "agtermctl")
        self.env.update(PATH=f"{self.tmp / 'stubs'}{os.pathsep}{os.environ['PATH']}", FLOWY_RUNTIME="agterm",
                        AGTERM_ENABLED="1", AGTERM_SESSION_ID="SESSION-1", AGTERM_PANE_ID="PANE-1",
                        AGTERM_WINDOW_ID="WINDOW-1", AGTERM_SOCKET=str(self.tmp / "control socket"))
        self.task_dir = self.make_task_dir(self.dir)
        self.head = self.git("rev-parse", "HEAD")

    def make_task_dir(self, fdir):
        task_dir = fdir / "tasks" / "1"
        task_dir.mkdir(parents=True, exist_ok=True)
        (task_dir / "0_plan.md").write_text("---\ntask: 1\n---\n")
        return task_dir

    def argv(self, type_, *args, orch="headless", attempt=1, task_dir=None, script=BIN / "flowy-task-step"):
        return [str(script), "report", type_, "--task-dir", str(task_dir or self.task_dir),
                "--attempt", str(attempt), "--orch", orch, *args]

    def report(self, type_, *args, **kw):
        return subprocess.run(self.argv(type_, *args, **kw), cwd=self.repo, env=self.env,
                              capture_output=True, text=True, timeout=60)

    def reported(self, type_, *args, **kw):
        """A report that must succeed; returns the printed event id."""
        r = self.report(type_, *args, **kw)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertRegex(r.stdout, r"\AREPORTED \S+\n\Z")
        return r.stdout.split()[1]

    def events(self, fdir=None):
        log = (fdir or self.dir) / "events.jsonl"
        return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []

    def run_file(self, name, fdir=None):
        p = (fdir or self.dir) / "tasks" / "1" / ".run" / name
        return p.read_text() if p.exists() else None

    def assert_no_run_files(self, fdir=None):
        self.assertIsNone(self.run_file("status", fdir))
        self.assertIsNone(self.run_file("questions.md", fdir))

    def sent(self):
        return [c["argv"] for c in fake_calls(self.agtermctl)]

    def nudge(self, id_):
        return ["msg", "send", "--to", ORCH, f"EVENT {id_}", "--socket", self.env["AGTERM_SOCKET"]]

    def status_call(self, kind, session="SESSION-1"):
        state = ["completed", "--auto-reset"] if kind == "done" else ["blocked"]
        return ["session", "status", *state, "--target", session, "--pane-id", "PANE-1",
                "--window", "WINDOW-1", "--socket", self.env["AGTERM_SOCKET"]]


class TestReport(ReportCase):
    def test_headless_and_agterm_events_match(self):
        self.patch_task("1", pr=URL)
        other = self.tmp / "copy" / "feat"
        shutil.copytree(self.dir, other)
        write_state(other, read_state(self.dir), home=self.env["HOME"])  # the copy is a feature of this device too
        first = self.reported("done", "--note", "all green")
        second = self.reported("done", "--note", "all green", orch=ORCH, task_dir=other / "tasks" / "1")
        self.assertEqual(first, second)
        (a,), (b,) = self.events(), self.events(other)
        rows = []
        for fdir in (self.dir, other):
            r = subprocess.run([str(BIN / "flowy-state"), str(fdir), "events"], cwd=self.repo, env=self.env,
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            (row,) = [json.loads(line) for line in r.stdout.splitlines()]
            self.assertEqual(row["status"], "new")
            del row["ts"], row["producer"]["session"]
            rows.append(row)
        self.assertEqual(rows[0], rows[1])
        self.assertEqual(a["producer"], {"role": "coordinator", "session": "headless"})
        self.assertEqual(b["producer"], {"role": "coordinator", "session": "SESSION-1:PANE-1"})
        for e in (a, b):
            del e["ts"], e["producer"]["session"]
        self.assertEqual(a, b)

    def test_late_report_of_old_attempt_refused(self):
        self.patch_task("1", attempt=2, pr=URL)
        before = self.snapshot()
        for orch in ("headless", ORCH):
            for type_, args in (("done", ()), ("blocked", ("--text", "stuck")),
                                ("question", ("--text", "why", "--k", "1"))):
                with self.subTest(orch=orch, type=type_):
                    r = self.report(type_, *args, orch=orch, attempt=1)
                    self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                    self.assertIn("the task is at attempt 2", r.stderr)
                    self.assertNotIn("REPORTED", r.stdout)
                    self.assertEqual(self.snapshot(), before)
                    self.assert_no_run_files()
        self.assertEqual(self.sent(), [])

    def test_replay_of_unhandled_event_after_close_or_new_attempt_refused(self):
        self.patch_task("1", pr=URL)
        id_ = self.reported("blocked", "--text", "stuck", orch=ORCH)
        sent = self.sent()
        for fields, message in (({"attempt": 2}, "the task is at attempt 2"),
                                ({"attempt": 1, "stage": "closed"}, "task 1 is closed")):
            self.patch_task("1", **fields)
            before = self.snapshot()
            for orch in ("headless", ORCH):
                with self.subTest(orch=orch, **fields):
                    r = self.report("blocked", "--text", "stuck", orch=orch)
                    self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                    self.assertIn(message, r.stderr)
                    self.assertNotIn(id_, r.stdout)
                    self.assertEqual(self.snapshot(), before)
                    self.assert_no_run_files()
        self.assertEqual(self.sent(), sent)

    def test_report_writes_event_and_run_files(self):
        self.patch_task("1", pr="12")
        cases = (
            ("done", ("--note", "all \n\n  green\tnow"),
             {"revision": self.head, "pr": URL, "note": "all green now"}),
            ("done", ("--pr", "13"), {"revision": self.head, "pr": URL[:-2] + "13"}),
        )
        for type_, args, data in cases:
            with self.subTest(args=args):
                id_ = self.reported(type_, *args)
                self.assertEqual(id_, event_id(type_, data))
                e = self.events()[-1]
                self.assertEqual({k: e[k] for k in ("id", "feature", "task", "attempt", "type", "data")},
                                 {"id": id_, "feature": "feat", "task": "1", "attempt": 1, "type": type_,
                                  "data": data})
                self.assertEqual(e.get("refs", []), [])
                self.assertEqual(self.run_file("status"), f"DONE pr={data['pr']}\n")

        self.patch_task("1", pr=None)
        (self.task_dir / "result.md").write_text("result\n")
        for type_, word in (("failed", "FAILED"), ("blocked", "BLOCKED")):
            with self.subTest(type=type_):
                data = {"text": "tests are red"}
                self.assertEqual(self.reported(type_, "--text", "tests\n are   red"), event_id(type_, data))
                e = self.events()[-1]
                self.assertEqual((e["type"], e["data"], e["refs"]), (type_, data, ["result.md"]))
                self.assertEqual(self.run_file("status"), f"{word} pr=-\n")
        self.assertIsNone(self.run_file("questions.md"))

        self.reported("question", "--text", "which\nname?", "--k", "2")
        self.assertEqual(self.events()[-1]["data"], {"text": "which name?", "k": 2})
        self.reported("escalate", "--text", "need  help")
        self.assertEqual(self.events()[-1]["data"], {"text": "need help"})
        lines = "QUESTION 1 2: which name?\nESCALATE 1: need help\n"
        self.assertEqual(self.run_file("questions.md"), lines)
        # a replay does not add its line again
        self.reported("question", "--text", "which name?", "--k", "2")
        self.assertEqual(self.run_file("questions.md"), lines)
        self.assertEqual(self.run_file("status"), "BLOCKED pr=-\n")
        self.assertEqual(self.sent(), [])

    def test_done_without_pr_refused(self):
        before = self.snapshot()
        r = self.report("done")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stderr, r"(?i)\bpr\b|pull request")
        self.assertEqual(self.snapshot(), before)
        self.assert_no_run_files()

    def test_attempt_and_orch_are_required(self):
        for missing in ("--attempt", "--orch"):
            with self.subTest(missing=missing):
                argv = self.argv("blocked", "--text", "stuck")
                i = argv.index(missing)
                del argv[i:i + 2]
                r = subprocess.run(argv, cwd=self.repo, env=self.env, capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn(f"required: {missing}", r.stderr)
                self.assertEqual(self.events(), [])

    def test_report_agterm_writes_no_run_files(self):
        self.patch_task("1", pr=URL)
        expected = []
        for type_, args in (("done", ()), ("failed", ("--text", "red")), ("blocked", ("--text", "stuck")),
                            ("question", ("--text", "why", "--k", "1")), ("escalate", ("--text", "help"))):
            with self.subTest(type=type_):
                expected.append(self.nudge(self.reported(type_, *args, orch=ORCH)))
                expected.append(self.status_call(type_))
                self.assertEqual(self.sent(), expected)
                self.assert_no_run_files()
        self.assertEqual(len(self.events()), 5)

    def test_report_nudges_and_survives_failed_nudge(self):
        fake_cli(self.agtermctl, code=1)
        r = self.report("blocked", "--text", "stuck", orch=ORCH)
        self.assertEqual(r.returncode, 0, r.stderr)
        id_ = event_id("blocked", {"text": "stuck"})
        self.assertEqual(r.stdout.splitlines(), [f"REPORTED {id_}"])
        self.assertIn("flowy-task-step:", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(self.sent(), [self.nudge(id_)])
        self.assertEqual([e["id"] for e in self.events()], [id_])
        self.assert_no_run_files()

    def test_repeat_of_handled_report_gets_suffix(self):
        id_ = event_id("blocked", {"text": "stuck"})
        self.assertEqual(self.reported("blocked", "--text", "stuck"), id_)
        self.assertEqual(self.reported("blocked", "--text", "stuck"), id_)
        self.assertEqual(len(self.events()), 1)
        for n in (2, 3):
            self.ok("event-done", self.events()[-1]["id"])
            self.assertEqual(self.reported("blocked", "--text", "stuck"), f"{id_}-{n}")
            self.assertEqual([e["id"] for e in self.events()][-1], f"{id_}-{n}")
            self.assertEqual(len(self.events()), n)

    def test_repeat_with_new_refs_or_session_is_duplicate(self):
        id_ = self.reported("blocked", "--text", "stuck", orch=ORCH)
        log = self.log_lines()
        (self.task_dir / "result.md").write_text("result\n")
        self.assertEqual(self.reported("blocked", "--text", "stuck", orch=ORCH), id_)
        self.env["AGTERM_SESSION_ID"] = "SESSION-2"
        self.assertEqual(self.reported("blocked", "--text", "stuck", orch=ORCH), id_)
        self.assertEqual(self.log_lines(), log)
        self.assertEqual(self.sent(), [self.nudge(id_), self.status_call("blocked")] * 2 +
                         [self.nudge(id_), self.status_call("blocked", "SESSION-2")])


class TestReportRetry(ReportCase):
    def setUp(self):
        super().setUp()
        copy = self.tmp / "bin"
        copy_tree(BIN, copy)
        (copy / "flowy-state").rename(copy / "flowy-state.real")
        (copy / "flowy-state").write_text(LOGGING_STATE)
        (copy / "flowy-state").chmod(0o755)
        self.script = copy / "flowy-task-step"
        self.calls_log = self.tmp / "state-calls"
        self.env.update(FAKE_STATE_LOG=str(self.calls_log), FLOWY_STATE_LOCK_TIMEOUT="0")

    def calls(self):
        if not self.calls_log.exists():
            return []
        # a line without its newline is still being written
        return [json.loads(line) for line in self.calls_log.read_text().split("\n")[:-1]]

    def hold_lock(self):
        lock = open(self.dir / ".state.lock", "w")
        self.addCleanup(lock.close)
        fcntl.flock(lock, fcntl.LOCK_EX)
        return lock

    def test_report_retries_busy_lock(self):
        lock = self.hold_lock()
        p = subprocess.Popen(self.argv("blocked", "--text", "stuck", script=self.script), cwd=self.repo,
                             env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(p.kill)
        deadline = time.monotonic() + 30
        while not self.calls() and p.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        fcntl.flock(lock, fcntl.LOCK_UN)
        out, err = p.communicate(timeout=60)
        self.assertEqual(p.returncode, 0, err)
        calls = self.calls()
        codes = [c["code"] for c in calls]
        self.assertLessEqual(len(codes), 4, calls)
        self.assertEqual(codes, [2] * (len(codes) - 1) + [0], calls)
        self.assertGreaterEqual(len(codes), 2, calls)
        self.assertIn("lock busy", calls[0]["err"])
        self.assertEqual(out.splitlines(), [f"REPORTED {event_id('blocked', {'text': 'stuck'})}"])
        self.assertEqual(len(self.events()), 1)
        self.assertEqual(self.run_file("status"), "BLOCKED pr=-\n")

    def test_report_gives_up_after_three_retries(self):
        self.hold_lock()
        r = self.report("blocked", "--text", "stuck", script=self.script)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("lock busy", r.stderr)
        calls = self.calls()
        self.assertEqual(len(calls), 4)
        for wait, before, after in zip((0.5, 1, 2), calls, calls[1:]):
            self.assertGreaterEqual(after["start"] - before["start"], wait)
        self.assertEqual(self.events(), [])
        self.assert_no_run_files()

    def test_other_state_error_is_not_retried(self):
        self.env["FAKE_STATE_ERROR"] = "flowy-state: cannot lock: broken"
        r = self.report("blocked", "--text", "stuck", script=self.script)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("cannot lock: broken", r.stderr)
        self.assertEqual(len(self.calls()), 1)
        self.assert_no_run_files()


if __name__ == "__main__":
    unittest.main()
