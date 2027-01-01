"""bin/flowy_wake.py: start a stopped coordinator that still has work (ADR 0057, ADR 0079). `start` is a recorder."""
import copy
import fcntl
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN
from tests.state_helper import write_state

sys.path.insert(0, str(BIN))
import flowy_statefile  # noqa: E402
import flowy_wake  # noqa: E402

ACTION = {"id": "t1-a1-9a0c1d2e3f405162.0", "kind": "check"}
OPEN_FLOW = {"attempt": 1, "step": "implement", "open": [ACTION]}
NAME = "00000000000000000001-x.json"


def base(engine="coordinator", **extra):
    state = {"feature": "f", "title": "T", "stage": "in-progress", "needs": [], "requests": [],
             "tasks": {"1": {"stage": "implementation", "attempt": 1, "title": "one"}},
             "coordinator": {"seen": [], "outbox": [], "timers": [], "seq": 0, "cap": 2, "config": {}}}
    if engine:
        state["engine"] = engine
    state.update(extra)
    return state


class WakeTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name).resolve()
        self.suite_wake = os.environ.get("FLOWY_WAKE")  # as tests/__init__.py sets it for the suite
        home = mock.patch.dict(os.environ, {"HOME": str(self.root / "home"), "FLOWY_WAKE": "on"})
        home.start()
        self.addCleanup(home.stop)
        self.fdir = self.root / "features" / "f"
        self.fdir.mkdir(parents=True)
        self.started = []

    def start(self, fdir):
        self.started.append(pathlib.Path(fdir))

    def write(self, state=None, inbox=False):
        write_state(self.fdir, state or base())
        if inbox:
            (self.fdir / "inbox").mkdir(exist_ok=True)
            (self.fdir / "inbox" / NAME).write_text("{}")

    def hold(self):
        fd = os.open(self.fdir / "coordinator.lock", os.O_CREAT | os.O_RDWR, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return fd

    def test_a_stopped_coordinator_feature_with_work_is_started(self):
        def with_(**parts):
            state = base(**{k: v for k, v in parts.items() if k in ("engine", "approval_required")})
            state["tasks"]["1"].update(parts.get("task", {}))
            state["coordinator"].update(parts.get("coordinator", {}))
            return state

        timer = {"id": "tm-1", "kind": "poll", "due": "2027-01-01T10:00:00"}
        timeout = {"id": "tm-2", "kind": "action-timeout", "due": "2027-01-01T10:00:00"}
        poll = {"id": "c-1", "type": "poll-pr", "task": "1", "pr": 7}
        launch = {"id": "c-2", "type": "launch", "task": "1", "kind": "check", "argv": ["true"]}
        held = {"approval_required": True}
        cases = [  # name, state, inbox input, started
            ("inbox input", with_(), True, True),
            ("open action", with_(task={"flow": OPEN_FLOW}), False, True),
            ("timer", with_(coordinator={"timers": [timer]}), False, True),
            ("unrun poll-pr in the outbox", with_(coordinator={"outbox": [poll]}), False, True),
            ("held, only an open action", with_(task={"flow": OPEN_FLOW}, **held), False, False),
            ("held, only an action-timeout", with_(coordinator={"timers": [timeout]}, **held), False, False),
            ("held, only a launch in the outbox", with_(coordinator={"outbox": [launch]}, **held), False, False),
            ("held with an inbox input", with_(**held), True, True),
            ("nothing at all", with_(), False, False),
            ("engine model", with_(engine="model", task={"flow": OPEN_FLOW}), True, False),
            ("engine tick", with_(engine="tick", task={"flow": OPEN_FLOW}), True, False),
            ("no engine", with_(engine=None, task={"flow": OPEN_FLOW}), True, False),
        ]
        for name, state, inbox, expected in cases:
            with self.subTest(name):
                self.started.clear()
                self.fdir.joinpath("inbox", NAME).unlink(missing_ok=True)
                self.write(copy.deepcopy(state), inbox=inbox)
                self.assertIs(flowy_wake.wake(self.fdir, start=self.start), expected)
                self.assertEqual(self.started, [self.fdir] if expected else [])
        with self.subTest("foreign feature"):
            self.started.clear()
            self.write(base(), inbox=True)
            with mock.patch.object(flowy_statefile, "is_foreign", return_value=True):
                self.assertIs(flowy_wake.wake(self.fdir, start=self.start), False)
            self.assertEqual(self.started, [])
        with self.subTest("lock held"):
            self.started.clear()
            self.write(base(), inbox=True)
            fd = self.hold()
            self.addCleanup(os.close, fd)
            self.assertIs(flowy_wake.wake(self.fdir, start=self.start), False)
            self.assertEqual(self.started, [])

    def test_a_limited_wake_starts_at_most_once_per_60_s(self):
        self.write(base(), inbox=True)
        t = 1_800_000_000.0
        got = [flowy_wake.wake(self.fdir, every=60, now=t + dt, start=self.start) for dt in (0, 30, 61)]
        self.assertEqual(got, [True, False, True])
        self.assertEqual(len(self.started), 2)
        self.assertTrue((self.fdir / flowy_wake.MARKER).exists())
        self.started.clear()
        got = [flowy_wake.wake(self.fdir, start=self.start) for _ in range(3)]  # no limit: every call
        self.assertEqual((got, len(self.started)), ([True] * 3, 3))

    def test_wake_is_off_in_the_tests_unless_a_test_asks(self):
        self.write(base(), inbox=True)
        self.assertEqual(self.suite_wake, "off")
        with mock.patch.dict(os.environ, {"FLOWY_WAKE": self.suite_wake}):
            self.assertIs(flowy_wake.wake(self.fdir, every=60, start=self.start), False)
        self.assertEqual(self.started, [])
        self.assertFalse((self.fdir / flowy_wake.MARKER).exists())
        with mock.patch.dict(os.environ, {"FLOWY_WAKE": "on"}):
            self.assertIs(flowy_wake.wake(self.fdir, start=self.start), True)
        self.assertEqual(len(self.started), 1)


if __name__ == "__main__":
    unittest.main()
