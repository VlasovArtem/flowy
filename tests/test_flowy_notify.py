"""The notification for a new Inbox item: bin/flowy_notify.py and the flowy-state write paths."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests.helpers import BIN, write_exec
from tests.test_flowy_state_sync import FAKE_GH
from tests.state_helper import read_state, write_state

sys.path.insert(0, str(BIN))
import flowy_notify  # noqa: E402

SCRIPT = str(BIN / "flowy-state")
OLD = "2026-01-01T00:00:00"
FEATURE = "demo-feature"
TITLE = f"{FEATURE} needs you"
WARNING = "flowy-state: notification not sent: "

# logs its argv; the files fail_target, fail and sleep in FAKE_DIR choose how a notify goes wrong
FAKE_AGTERMCTL = """#!/usr/bin/env python3
import json, os, sys, time
d = os.environ["FAKE_DIR"]
with open(os.path.join(d, "agterm_calls.jsonl"), "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1:2] != ["notify"]:
    sys.exit(1)
if os.path.exists(os.path.join(d, "sleep")):
    time.sleep(30)
if os.path.exists(os.path.join(d, "fail")):
    print("noise on stdout")
    print("noise on stderr", file=sys.stderr)
    sys.exit(1)
if os.path.exists(os.path.join(d, "fail_target")) and "--target" in sys.argv:
    sys.exit(1)
"""

# keeps a wrong runtime decision from posting a real desktop notification
FAKE_DESKTOP = "#!/bin/sh\nexit 0\n"


class CliTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        home = mock.patch.dict(os.environ, {"HOME": str(root / "home")})  # one device for the fixture and the engine
        home.start()
        self.addCleanup(home.stop)
        self.dir = root / FEATURE
        self.dir.mkdir()
        self.fake = root / "fake"
        self.fake.mkdir()
        for name, body in (("gh", FAKE_GH), ("agtermctl", FAKE_AGTERMCTL),
                           ("osascript", FAKE_DESKTOP), ("notify-send", FAKE_DESKTOP)):
            p = self.fake / name
            write_exec(p, body)
        (self.fake / "gh.json").write_text("{}")
        self.write_state({})

    def write_state(self, tasks):
        st = {"feature": FEATURE, "title": "A demo", "stage": "in-progress", "repo": str(self.dir), "needs": [],
              "tasks": {str(n): dict({"updated": OLD}, **t) for n, t in tasks.items()}, "updated": OLD}
        write_state(self.dir, st)

    def state(self):
        return read_state(self.dir)

    def closed_prs(self, *numbers):
        cfg = {str(n): {"out": {"state": "CLOSED", "mergedAt": None}} for n in numbers}
        (self.fake / "gh.json").write_text(json.dumps(cfg))

    def cli(self, *args, env=None):
        e = dict(os.environ)
        for k in ("FLOWY_NOTIFY", "FLOWY_WS", "FLOWY_GH_TIMEOUT", "AGTERM_SOCKET", "AGTERM_SESSION_ID",
                  "AGTERM_PANE_ID", "AGTERM_WINDOW_ID"):
            e.pop(k, None)
        e.update({"PATH": f"{self.fake}{os.pathsep}{e['PATH']}", "FAKE_DIR": str(self.fake),
                  "FLOWY_RUNTIME": "agterm", "AGTERM_ENABLED": "1", "FLOWY_STATE_LOCK_TIMEOUT": "2"})
        e.update(env or {})
        return subprocess.run([SCRIPT, str(self.dir), *args], capture_output=True, text=True, env=e, timeout=60)

    def ok(self, *args, env=None):
        r = self.cli(*args, env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def take_notifications(self):
        """The `agtermctl notify` argv lists since the last call."""
        log = self.fake / "agterm_calls.jsonl"
        if not log.exists():
            return []
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        log.unlink()
        return [c for c in calls if c[0] == "notify"]

    def title_and_body(self, call):
        self.assertIn("--title", call)
        self.assertEqual(call[-2], "--", call)
        return call[call.index("--title") + 1], call[-1]

    def one_notification(self):
        calls = self.take_notifications()
        self.assertEqual(len(calls), 1, calls)
        return self.title_and_body(calls[0])

    # AC-1
    def test_new_need_notifies_agterm(self):
        env = {"AGTERM_SESSION_ID": "S1", "AGTERM_WINDOW_ID": "W1"}
        text = "0123456789" * 30
        self.ok("need", "q1", text, env=env)
        calls = self.take_notifications()
        self.assertEqual(len(calls), 1, calls)
        call = calls[0]
        self.assertEqual(self.title_and_body(call), (TITLE, text[:200]))
        self.assertEqual(call[call.index("--target") + 1], "S1")
        self.assertEqual(call[call.index("--window") + 1], "W1")

        (self.fake / "fail_target").write_text("")
        r = self.ok("need", "q2", "another", env=env)
        calls = self.take_notifications()
        self.assertEqual(len(calls), 2, calls)
        self.assertIn("--target", calls[0])
        self.assertNotIn("--target", calls[1])
        self.assertNotIn("--window", calls[1])
        self.assertEqual(self.title_and_body(calls[1]), (TITLE, "another"))
        self.assertEqual(r.stderr, "")  # the retry delivered it

    # AC-2
    def test_task_entering_blocked_notifies(self):
        self.write_state({1: {"stage": "todo"}, 2: {"stage": "todo"}})
        for n, stage in (("1", "blocked"), ("2", "failed")):
            with self.subTest(stage=stage):
                self.ok("task", n, f"stage={stage}")
                self.assertEqual(self.one_notification(), (TITLE, f"task {n} {stage}"))

    def test_sync_failed_task_notifies(self):
        self.write_state({1: {"stage": "pr-review", "pr": 11}})
        self.closed_prs(11)
        r = self.ok("sync")
        self.assertEqual(r.stdout, "task 1: pr-review -> failed\n")
        self.assertEqual(r.stderr, "")
        self.assertEqual(self.one_notification(), (TITLE, "task 1 failed"))

    # AC-3
    def test_unchanged_writes_stay_silent(self):
        self.write_state({1: {"stage": "todo"}, 2: {"stage": "pr-review", "pr": 12}, 3: {"stage": "closed"}})
        self.closed_prs(12)
        self.ok("need", "q1", "first")
        self.assertEqual(self.one_notification(), (TITLE, "first"))
        for args in (("need", "q1", "first"), ("answer", "q1", "yes"), ("done", "q1")):
            with self.subTest(args=args):
                self.ok(*args)
                self.assertEqual(self.take_notifications(), [])

        self.ok("task", "1", "stage=blocked")
        self.assertEqual(self.one_notification(), (TITLE, "task 1 blocked"))
        self.ok("task", "1", "stage=failed")
        self.assertEqual(self.take_notifications(), [])

        self.ok("sync")
        self.assertEqual(self.one_notification(), (TITLE, "task 2 failed"))
        self.ok("sync")
        self.assertEqual(self.take_notifications(), [])

        self.ok("need", "q2", "of a closed task", "--task", "3")
        self.assertEqual(self.take_notifications(), [])

        self.ok("need", "q3", "old text")
        self.take_notifications()
        self.ok("need", "q3", "new text")
        self.assertEqual(self.one_notification(), (TITLE, "new text"))

        self.ok("answer", "q3", "yes")
        self.assertEqual(self.take_notifications(), [])
        self.ok("need", "q3", "new text")  # asked again after its answer
        self.assertEqual(self.one_notification(), (TITLE, "new text"))

    # AC-5
    def test_notifier_failure_keeps_write(self):
        for mode in ("fail", "sleep"):
            with self.subTest(mode=mode):
                self.write_state({1: {"stage": "pr-review", "pr": 11}, 2: {"stage": "pr-review", "pr": 12}})
                self.closed_prs(11, 12)
                (self.fake / mode).write_text("")
                started = time.monotonic()
                r = self.cli("sync")
                elapsed = time.monotonic() - started
                (self.fake / mode).unlink()
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual({n: t["stage"] for n, t in self.state()["tasks"].items()},
                                 {"1": "failed", "2": "failed"})
                self.assertEqual(r.stdout, "task 1: pr-review -> failed\ntask 2: pr-review -> failed\n")
                lines = r.stderr.splitlines()
                self.assertEqual(len(lines), 1, r.stderr)
                self.assertTrue(lines[0].startswith(WARNING), lines[0])
                self.assertEqual(len(self.take_notifications()), 1)  # the second item is not tried
                if mode == "sleep":
                    self.assertLess(elapsed, 15)

    def test_usage_mentions_the_notification(self):
        usage = subprocess.run([SCRIPT], capture_output=True, text=True, timeout=60)
        text = " ".join((usage.stdout + usage.stderr).split())
        for needle in ("Inbox item", "agtermctl notify", "osascript", "notify-send", "FLOWY_NOTIFY=off",
                       "only warns"):
            self.assertIn(needle, text)

    # AC-10
    def test_notify_off(self):
        self.assertEqual(os.environ.get("FLOWY_NOTIFY"), "off")  # tests/__init__.py silences the suite
        self.ok("need", "q1", "x", env={"FLOWY_NOTIFY": "off"})
        self.assertEqual([n["id"] for n in self.state()["needs"]], ["q1"])
        self.assertFalse((self.fake / "agterm_calls.jsonl").exists())


class NewItemsTest(unittest.TestCase):
    def test_released_and_closed_features_follow_the_board(self):
        def st(stage):
            return {"feature": FEATURE, "stage": stage, "needs": [{"id": "q1", "text": "x"}],
                    "tasks": {"1": {"stage": "failed"}}}

        empty = {"feature": FEATURE, "stage": "in-progress", "needs": [], "tasks": {}}
        for hidden in ("released", "closed"):
            with self.subTest(stage=hidden):
                self.assertEqual(flowy_notify.new_items(empty, st(hidden)), [])
                # back in the Inbox: everything it holds is new
                self.assertEqual(flowy_notify.new_items(st(hidden), st("in-progress")),
                                 [(TITLE, "x"), (TITLE, "task 1 failed")])

    def test_a_paused_task_is_no_item(self):
        def st(**flow):
            return {"feature": FEATURE, "needs": [], "tasks": {"1": {
                "stage": "blocked", "flow": {"step": "blocked", "open": [], **flow}}}}

        before = {"feature": FEATURE, "needs": [], "tasks": {"1": {"stage": "implementation"}}}
        self.assertEqual(flowy_notify.new_items(before, st(paused=True)), [])
        self.assertEqual(flowy_notify.new_items(before, st()), [(TITLE, "task 1 blocked")])

    def test_empty_need_text_uses_the_id(self):
        after = {"feature": FEATURE, "needs": [{"id": "q1", "text": ""}]}
        self.assertEqual(flowy_notify.new_items(None, after), [(TITLE, "q1")])


class SendTest(unittest.TestCase):
    def test_hung_agtermctl_is_not_retried(self):
        with mock.patch.dict(os.environ, {"AGTERM_SESSION_ID": "S1"}), \
                mock.patch.object(flowy_notify, "runtime", return_value="agterm"), \
                mock.patch.object(subprocess, "run",
                                  side_effect=subprocess.TimeoutExpired("agtermctl", 5)) as run, \
                mock.patch.object(sys, "stderr"):
            os.environ.pop("FLOWY_NOTIFY", None)
            flowy_notify.send(pathlib.Path("/nowhere/feature"), [("t", "b")])
            run.assert_called_once()

    # AC-4
    def test_harness_desktop_notifier(self):
        title = body = '-x "q" \\ $(id)'
        expected = {
            "darwin": ["osascript", "-e", "on run argv", "-e",
                       "display notification (item 2 of argv) with title (item 1 of argv)",
                       "-e", "end run", "--", title, body],
            "linux": ["notify-send", "--", title, body],
        }
        for platform, argv in expected.items():
            with self.subTest(platform=platform), \
                    mock.patch.dict(os.environ), \
                    mock.patch.object(flowy_notify, "runtime", return_value="harness"), \
                    mock.patch.object(sys, "platform", platform), \
                    mock.patch.object(subprocess, "run",
                                      return_value=subprocess.CompletedProcess(argv, 0)) as run:
                os.environ.pop("FLOWY_NOTIFY", None)
                flowy_notify.send(pathlib.Path("/nowhere/feature"), [(title, body)])
                run.assert_called_once()
                self.assertEqual(run.call_args.args[0], argv)
                self.assertFalse(run.call_args.kwargs.get("shell", False))


if __name__ == "__main__":
    unittest.main()
