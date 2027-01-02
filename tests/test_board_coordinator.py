"""The board, the task page and the hook for a feature with engine coordinator (task 10 of #720, AC-7).

A coordinator feature starts `flowy coordinate <feature>`, never `flowy tick`; its board actions are inputs made by
flowy-state (state.json stays as it is); the board shows whether the coordinator holds coordinator.lock; and no
code outside the allow-list writes state.json. Model and tick features keep their behaviour (their own tests)."""
import builtins
import fcntl
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from textual.widgets import Static

from tests.board_case import BoardCase, board
from tests.fakes import FakeClock
from tests.helpers import BIN, ROOT, write_exec
from tests.state_inproc import run_state
from tests.test_board_screens import notes, open_feature, screen_name, settle, state_result, static_text, workspaces
from tests.state_helper import read_state, write_state

sys.path.insert(0, str(ROOT / "tui"))
import agterm  # noqa: E402
import board_sync  # noqa: E402
import flowy_engine  # noqa: E402
import headless  # noqa: E402

HOOK = BIN / "flowy-state-hook.py"
FEATURE = "720_feature-coordinator"
TASK = {"stage": "implementation", "attempt": 1, "title": "one", "branch": "feature/x/1-a"}


class FakePopen:
    def __init__(self, args, **kwargs):
        self.args, self.kwargs = args, kwargs
        self.reaped = threading.Event()

    def wait(self):
        self.reaped.set()


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name).resolve()
        home = mock.patch.dict(os.environ, {"HOME": str(self.root / "home")})  # one device for the fixture and the engine
        home.start()
        self.addCleanup(home.stop)
        self.F = self.root / "features" / FEATURE
        self.F.mkdir(parents=True)
        self.popens, self.runs = [], []

    def feature(self, engine="coordinator", **extra):
        state = {"feature": FEATURE, "title": "T", "stage": "in-progress", "needs": [], "requests": [],
                 "tasks": {"1": dict(TASK)}, **extra}
        if engine:
            state["engine"] = engine
        write_state(self.F, state)
        return {**state, "_dir": self.F, "_ws": "alpha", "feature": FEATURE}

    def full_feature(self):
        """A coordinator feature with an open question, a failed task, a todo task and the coordinator block."""
        config = {"timeout": 30, "max_actions": 60, "checks": ["unit"], "reviewers": ["a"]}
        st = self.feature(needs=[{"id": "q-1-1", "text": "which?", "task": "1", "since": "2026-12-27T10:00:00",
                                  "kind": "question", "reply": "board"}],
                          coordinator={"seen": [], "outbox": [], "timers": [], "seq": 0, "config": config, "cap": 2})
        state = read_state(self.F)
        state["tasks"] = {"1": {"stage": "failed", "attempt": 1, "title": "one"},
                          "2": {"stage": "todo", "attempt": 0, "title": "two"}}
        write_state(self.F, state)
        return st

    def popen(self, args, **kwargs):
        self.popens.append(FakePopen(args, **kwargs))
        return self.popens[-1]

    def run_(self, argv, **kwargs):
        self.runs.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")

    def hold(self):
        """Hold coordinator.lock as a running coordinator does."""
        if getattr(self, "_held", False):
            return
        self._held = True
        fd = os.open(self.F / "coordinator.lock", os.O_CREAT | os.O_RDWR, 0o644)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        self.addCleanup(os.close, fd)

    def age_marker(self, seconds=61):
        """Make the wake marker of the feature `seconds` old (it limits a wake to one per 60 s)."""
        marker = self.F / ".run" / "coordinator-wake"
        if marker.exists():
            old = marker.stat().st_mtime - seconds
            os.utime(marker, (old, old))

    def argv_words(self):
        """argv with the script as its name: the feature is given as its folder (as flowy-state does)."""
        return [[pathlib.Path(p.args[0]).name, *p.args[1:]] for p in self.popens]


class EngineRoutingTest(Case):
    def test_coordinator_feature_starts_flowy_coordinate_never_tick(self):
        st = self.feature()
        with mock.patch.object(agterm.subprocess, "Popen", side_effect=self.popen):
            self.assertEqual(agterm.trigger_tick(st), "")
        self.assertEqual(self.argv_words(), [["flowy", "coordinate", str(self.F)]])
        env = self.popens[0].kwargs["env"]
        self.assertEqual(env["FLOWY_WS"], "alpha")
        self.assertTrue(self.popens[0].kwargs["start_new_session"])
        self.assertEqual(self.popens[0].kwargs["stdin"], subprocess.DEVNULL)
        self.assertTrue(self.popens[0].reaped.wait(5))  # a thread waits for it: no zombie in the board

    def test_model_and_tick_features_start_no_tick(self):
        def flowy_tick_argv():
            return [w for w in self.argv_words() + [[pathlib.Path(a[0]).name, *a[1:]] for a in self.runs]
                    if w[:2] == ["flowy", "tick"]]

        def check(text):
            for needle in ("engine coordinator", f"flowy {flowy_engine.LAST_TICK_RELEASE}"):
                self.assertIn(needle, text)

        patches = (mock.patch.object(agterm.subprocess, "Popen", side_effect=self.popen),
                   mock.patch.object(agterm.subprocess, "run", side_effect=self.run_),
                   mock.patch.object(headless.subprocess, "run", side_effect=self.run_))
        for engine in (None, "model"):
            with self.subTest(engine=engine):
                self.popens.clear(), self.runs.clear()
                st = self.feature(engine)
                with patches[0], patches[1], patches[2]:
                    self.assertEqual(agterm.trigger_tick(st), "")
                self.assertEqual((self.popens, self.runs), ([], []))
        with self.subTest(engine="tick, a tick task"):
            self.popens.clear(), self.runs.clear()
            st = self.feature("tick", tasks={"1": dict(TASK, runner="tick")})
            with patches[0], patches[1], patches[2]:
                check(agterm.trigger_tick(st))
                severity, text = headless.start_tick(st, 1, "r1", {"task": 1})
            self.assertEqual((self.popens, self.runs), ([], []))
            self.assertEqual((severity, text), ("error", flowy_engine.tick_refusal(self.F, 1)))
            check(text)
        with self.subTest(engine="tick, no tick task"):
            self.popens.clear(), self.runs.clear()
            st = self.feature("tick", tasks={"1": dict(TASK, runner="model")})
            with patches[0], patches[1], patches[2]:
                self.assertEqual(agterm.trigger_tick(st), "")
            self.assertEqual((self.popens, self.runs), ([], []))
        with self.subTest(engine="coordinator"):
            self.popens.clear(), self.runs.clear()
            st = self.feature("coordinator")
            with patches[0], patches[1], patches[2]:
                self.assertEqual(agterm.trigger_tick(st), "")
            self.assertEqual(self.argv_words(), [["flowy", "coordinate", str(self.F)]])
            self.assertEqual(self.runs, [])
        self.assertEqual(flowy_tick_argv(), [])

    def test_running_coordinator_is_not_started_again(self):
        st = self.feature()
        self.hold()
        with mock.patch.object(agterm.subprocess, "Popen", side_effect=self.popen):
            self.assertEqual(agterm.trigger_tick(st), "")
        self.assertEqual(self.popens, [])

    def test_start_failure_is_returned(self):
        st = self.feature()
        with mock.patch.object(agterm.subprocess, "Popen", side_effect=OSError("no exec")):
            self.assertIn("no exec", agterm.trigger_tick(st))

    def test_start_request_starts_the_coordinator_not_a_tick(self):
        st = self.feature(requests=[{"id": "r1", "kind": "start-task", "status": "open", "payload": {"task": 1}}])
        self.assertTrue(headless.tick_task(st, 1))  # no start gate: the coordinator decides
        with mock.patch.object(agterm.subprocess, "Popen", side_effect=self.popen), \
                mock.patch.object(headless.subprocess, "run", side_effect=self.run_), \
                mock.patch.object(headless, "_state", return_value={"requests": [], "tasks": {"1": {"attempt": 2}}}):
            severity, text = headless.start_tick(st, 1, "r1", {"task": 1})
        self.assertEqual(self.argv_words(), [["flowy", "coordinate", str(self.F)]])
        self.assertEqual(self.runs, [])  # no `flowy tick`
        self.assertEqual((severity, text), ("information", ""))

    def test_sync_pass_starts_a_stopped_coordinator_with_queued_input(self):
        wake = mock.patch.dict(os.environ, {"FLOWY_WAKE": "on"})
        wake.start()
        self.addCleanup(wake.stop)
        flow = {"attempt": 1, "step": "implement", "open": [{"id": "t1-a1-9a0c1d2e3f405162.0", "kind": "check"}]}
        st = self.feature(tasks={"1": dict(TASK, flow=flow)})  # an open action, an empty inbox
        inbox = self.F / "inbox"
        inbox.mkdir()
        result = board_sync.TickResult()
        with mock.patch.object(agterm.subprocess, "Popen", side_effect=self.popen), \
                mock.patch.object(agterm, "run_flowy_state", side_effect=self.run_):
            board_sync._trigger_pass(st, result)
            self.assertEqual(self.argv_words(), [["flowy", "coordinate", str(self.F)]])
            board_sync._trigger_pass(st, result)  # at once again: at most one start per 60 s
            self.assertEqual(len(self.popens), 1)
            self.age_marker()
            (inbox / "00000000000000000001-x.json").write_text("{}")
            board_sync._trigger_pass(st, result)
            self.assertEqual(len(self.popens), 2)
            self.age_marker()
            self.hold()
            board_sync._trigger_pass(st, result)  # it runs: nothing more
        self.assertEqual(len(self.popens), 2)
        self.assertEqual(self.runs, [])  # no claim-next dry run, no tick
        self.assertEqual(result.failures, [])

    def test_answer_and_change_request_are_delivered_by_the_coordinator(self):
        st = self.feature()
        with mock.patch.object(agterm.subprocess, "Popen", side_effect=self.popen):
            ok = agterm.deliver(st, "REVISE-PLAN r1", brief_kind="request", brief_ref="r1", live={}, complete=True,
                                run=self.run_)
            revived = agterm.revive(st, {"id": "q-1-1", "poll": True}, live={}, complete=True, run=self.run_)
        self.assertTrue(ok)
        self.assertEqual(revived, (False, ""))
        self.assertEqual(self.runs, [])  # no session, no agtermctl
        self.assertEqual(len(self.popens), 2)

    def test_revive_coordinator_feature_planning_need(self):
        def need(**extra):
            return {"id": "approve-plan", "poll": True, "reply": "board", "kind": "plan-review", "to": "ASK-1",
                    "answer": "ok", **extra}

        def run_orchestrator(argv, **kwargs):
            self.runs.append(argv)
            out = "NEW-SID\n" if pathlib.Path(argv[0]).name == "flowy-spawn" else ""
            return subprocess.CompletedProcess(argv, 0, out, "")

        def spawns():
            return [a for a in self.runs if pathlib.Path(a[0]).name == "flowy-spawn"]

        live_orch = {"ORCH-1": {"id": "ORCH-1", "status": "idle", "window": None, "foreground": ["claude"],
                                "commandWait": False}}
        cases = [  # name, snapshot, need, orchestrator spawned, coordinator started
            ("asker and orchestrator gone", {}, need(), True, True),
            ("orchestrator live", live_orch, need(), False, True),
            ("visual-ok", {}, need(kind="visual-ok"), False, True),
        ]
        for name, live, n, spawned, coordinator in cases:
            with self.subTest(name):
                self.popens.clear()
                self.runs.clear()
                st = self.feature(orchestrator={"session": "ORCH-1", "pane": None},
                                  orchestrator_since="2020-01-01T00:00:00", repo=str(self.F))
                with mock.patch.object(agterm.subprocess, "Popen", side_effect=self.popen), \
                        mock.patch.object(agterm, "has_agterm", return_value=True), \
                        mock.patch.object(agterm, "_register", return_value=True), \
                        mock.patch.object(agterm, "_write_brief", return_value=pathlib.Path("brief.md")):
                    revived = agterm.revive(st, n, live=live, complete=True, run=run_orchestrator)
                self.assertEqual(self.argv_words(), [["flowy", "coordinate", str(self.F)]])
                self.assertEqual(len(spawns()), 1 if spawned else 0, self.runs)
                self.assertEqual(revived, (spawned, ""))
        with self.subTest("coordinator start fails"):
            self.runs.clear()
            st = self.feature(orchestrator=None)
            with mock.patch.object(agterm.subprocess, "Popen", side_effect=OSError("no exec")), \
                    mock.patch.object(agterm, "has_agterm", return_value=True):
                started, error = agterm.revive(st, need(), live={}, complete=True, run=run_orchestrator)
            self.assertFalse(started)
            self.assertIn("no exec", error)
            self.assertEqual(spawns(), [])

    def test_refused_request_of_the_coordinator_is_an_error_with_its_reason(self):
        refused = {"id": "r4", "status": "done", "refused": "task 1: already running", "payload": {"task": 1}}
        for kind in ("start-task", "retry"):
            with self.subTest(kind=kind):
                state = {"requests": [dict(refused, kind=kind)], "tasks": {"1": {"attempt": 0}}}
                self.assertEqual(headless._closed(state, 1, state["requests"][0]),
                                 ("error", "task 1: already running"))
        tick = {"id": "r5", "status": "done", "reason": "no plan", "payload": {"task": 1}}
        self.assertEqual(headless._closed({"tasks": {}}, 1, tick), ("error", "no plan"))  # the tick's own field
        with self.subTest("a task past attempt 0, the coordinator stores no payload.seen"):
            state = {"requests": [dict(refused, kind="retry")], "tasks": {"1": {"attempt": 1}}}
            self.assertEqual(headless._closed(state, 1, state["requests"][0]),
                             ("error", "task 1: already running"))
        with self.subTest("a waiting request of a coordinator feature gives its reason"):
            request = {"id": "r6", "status": "open", "kind": "retry", "waiting": "no free slot",
                       "payload": {"task": 1}}
            st = self.feature()
            self.assertEqual(headless._waiting(st, {"tasks": {"1": {"attempt": 1}}}, 1, request), "no free slot")
            request.pop("waiting")
            self.assertEqual(headless._waiting(st, {"tasks": {"1": {"attempt": 1}}}, 1, request),
                             "queued for the coordinator, see coordinator.log")

    def polled_feature(self):
        """A coordinator feature whose task 1 has a PR to poll."""
        return self.feature(tasks={"1": dict(TASK, pr=7)})

    def test_auto_sync_is_queued_only_with_a_pr_to_poll_or_a_feature_pr_to_update(self):
        shipped = {"stage": "merged", "attempt": 1, "title": "one", "pr": 7, "issue": 5}
        feature_pr = {"branch": "feature/x", "github_repo": "o/r"}
        cases = [  # name, extra state, calls of `flowy-state sync`
            ("no PR anywhere", {}, 0),
            ("a task PR to poll", {"tasks": {"1": dict(TASK, pr=7)}}, 1),
            ("a feature PR to open", dict(feature_pr, tasks={"1": dict(shipped, pr=None)}), 1),
            ("a failed feature PR update", dict(feature_pr, pr=9, pr_issues=[], issues=[5],
                                                tasks={"1": shipped}), 1),
        ]
        for name, extra, expected in cases:
            with self.subTest(name):
                shutil.rmtree(self.F)
                self.F.mkdir(parents=True)
                calls = []
                st = self.feature(**extra)
                (self.F / "inbox").mkdir()
                with mock.patch.object(agterm, "run_flowy_state",
                                       side_effect=lambda *a, **k: calls.append(a) or state_result("ok\n")):
                    board_sync._sync_feature(st, "/none.json", 60, board_sync.TickResult())
                self.assertEqual(len(calls), expected)
        with self.subTest("at most one per 60 s"):
            shutil.rmtree(self.F)
            self.F.mkdir(parents=True)
            st = self.polled_feature()
            (self.F / "inbox").mkdir()
            calls, clock = [], [1000.0]
            with mock.patch.object(agterm, "run_flowy_state",
                                   side_effect=lambda *a, **k: calls.append(a) or state_result("ok\n")), \
                    mock.patch.object(board_sync.time, "monotonic", side_effect=lambda: clock[0]):
                for moment in (1000.0, 1030.0, 1091.0):
                    clock[0] = moment
                    board_sync._sync_feature(st, "/none.json", 60, board_sync.TickResult())
            self.assertEqual(len(calls), 2)

    def test_repeated_sync_passes_do_not_grow_the_inbox_of_a_dead_coordinator(self):
        wake = mock.patch.dict(os.environ, {"FLOWY_WAKE": "on"})
        wake.start()
        self.addCleanup(wake.stop)
        st = self.polled_feature()
        inbox = self.F / "inbox"
        inbox.mkdir()
        calls = []

        def fake_state(fdir, cmd, *args, **kwargs):
            calls.append((cmd, kwargs))
            n = len(list(inbox.glob("*.json")))
            (inbox / f"{n + 1:020d}-sc-{n}.json").write_text(json.dumps(
                {"type": "state-change", "id": f"sc-{n}", "data": {"op": "sync"}}))
            return subprocess.CompletedProcess([], 124, "", "flowy-state: sync: no outcome after 2 s")

        result = board_sync.TickResult()
        with mock.patch.object(agterm, "run_flowy_state", side_effect=fake_state), \
                mock.patch.object(agterm.subprocess, "Popen", side_effect=self.popen):
            for _ in range(6):
                board_sync._sync_feature(st, "/none.json", 60, result)
                board_sync._trigger_pass(st, result)
        self.assertEqual(len(list(inbox.glob("*.json"))), 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][1]["env"]["FLOWY_STATE_WAIT"], "2")  # never the 30 s wait of the sync thread
        self.assertEqual(result.failures, [])  # 124 is "queued", not a failure
        self.assertEqual(len(self.popens), 1)  # started for the queued input, then at most once per 60 s
        self.assertTrue((self.F / ".run" / "coordinator-wake").exists())

    def test_a_consumed_sync_is_queued_again(self):
        st = self.polled_feature()
        (self.F / "inbox").mkdir()
        calls, clock = [], [5000.0]
        with mock.patch.object(agterm, "run_flowy_state",
                               side_effect=lambda *a, **k: calls.append(a) or state_result("ok\n")), \
                mock.patch.object(board_sync.time, "monotonic", side_effect=lambda: clock[0]):
            for moment in (5000.0, 5000.0, 5061.0):  # the second pass is at once, the third 61 s later
                clock[0] = moment
                board_sync._sync_feature(st, "/none.json", 60, board_sync.TickResult())
        self.assertEqual(len(calls), 2)


class CoordinatorIndicatorTest(Case):
    def test_lock_probe_reads_without_keeping_or_creating_the_lock(self):
        self.assertFalse(agterm.coordinator_running(self.F))
        self.assertFalse((self.F / "coordinator.lock").exists())  # a probe creates nothing
        self.hold()
        self.assertTrue(agterm.coordinator_running(self.F))
        fd = os.open(self.F / "coordinator.lock", os.O_RDWR)
        self.addCleanup(os.close, fd)
        with self.assertRaises(BlockingIOError):  # still held by the "coordinator", not by the probe
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_probe_releases_at_once(self):
        (self.F / "coordinator.lock").write_text("")
        self.assertFalse(agterm.coordinator_running(self.F))
        fd = os.open(self.F / "coordinator.lock", os.O_RDWR)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)  # free again

    def test_coordinator_feature_is_told_by_its_state(self):
        self.assertTrue(agterm.coordinator_feature(self.feature()))
        self.assertFalse(agterm.coordinator_feature(self.feature("tick")))
        self.assertFalse(agterm.coordinator_feature(self.feature(None)))

    def test_start_button_starts_a_stopped_coordinator_detached(self):
        st = self.feature()
        with mock.patch.object(agterm.subprocess, "Popen", side_effect=self.popen):
            self.assertEqual(agterm.start_coordinator(st), "")
        self.assertEqual(self.argv_words(), [["flowy", "coordinate", str(self.F)]])
        log = self.popens[0].kwargs["stdout"]
        self.assertEqual(pathlib.Path(log.name).name, "coordinator.log")


class NoStateWriteTest(Case):
    """Board actions on a coordinator feature are inputs of flowy-state; state.json stays byte for byte."""

    def run_state(self, *args):
        self.hold()  # a coordinator "runs" (so none starts), but never answers
        env = {**os.environ, "FLOWY_STATE_WAIT": "0.3", "FLOWY_RUNTIME": "harness", "FLOWY_NOTIFY": "off"}
        for var in agterm.AGENT_VARS:
            env.pop(var, None)
        return subprocess.run([str(BIN / "flowy-state"), str(self.F), *args], capture_output=True, text=True,
                              env=env, timeout=60)

    def test_answer_request_and_task_note_become_inputs(self):
        st = self.full_feature()
        before = (self.F / "state.json").read_bytes()  # raw-state-ok
        # (command, exit code): 124 = queued as an input, no coordinator answered; 1 = refused before any input
        for args, code in ((("answer", "q-1-1", "--", "yes"), 124),
                           (("request", "start-task", json.dumps({"task": 2})), 124),
                           (("task", "1", "note=hello"), 124),
                           (("request-done", "r1"), 1)):
            with self.subTest(args=args[:2]):
                made = len(list((self.F / "inbox").glob("*.json"))) if (self.F / "inbox").is_dir() else 0
                done = self.run_state(*args)
                self.assertEqual(done.returncode, code, done.stderr)
                self.assertEqual((self.F / "state.json").read_bytes(), before)  # raw-state-ok
                now = len(list((self.F / "inbox").glob("*.json")))
                self.assertEqual(now, made + (1 if code == 124 else 0))
                if code == 1:
                    self.assertIn("no request r1", done.stderr)
        self.assertEqual(st["engine"], "coordinator")

    def test_close_is_refused_and_writes_nothing(self):
        self.feature()
        before = (self.F / "state.json").read_bytes()  # raw-state-ok
        done = self.run_state("close")
        self.assertEqual(done.returncode, 2, done.stderr)
        self.assertIn("close needs --dry-run or --expect", done.stderr)
        self.assertNotIn("engine coordinator", done.stderr)
        self.assertEqual((self.F / "state.json").read_bytes(), before)  # raw-state-ok
        self.assertEqual(list((self.F / "inbox").glob("*")) if (self.F / "inbox").is_dir() else [], [])


class NoWriteAttemptTest(Case):
    """The second net behind the scan: run the commands and the board's calls and see that none tries to write."""

    def test_no_command_or_board_call_writes_state_json(self):
        import flowy_store
        self.full_feature()
        self.hold()  # a coordinator runs, so none is started and none answers
        attempts, real_open, real_replace = [], builtins.open, os.replace
        real_text, real_bytes = pathlib.Path.write_text, pathlib.Path.write_bytes

        def note(how, path):
            if pathlib.Path(str(path)).name.startswith("state.json"):
                attempts.append((how, str(path)))

        def fake_open(file, mode="r", *a, **kw):
            if isinstance(file, (str, os.PathLike)) and any(c in mode for c in "wax+"):
                note("open", file)
            return real_open(file, mode, *a, **kw)

        def fake_replace(src, dst, *a, **kw):
            note("replace", dst)
            return real_replace(src, dst, *a, **kw)

        def fake_text(self_, *a, **kw):
            note("write_text", self_)
            return real_text(self_, *a, **kw)

        def fake_bytes(self_, *a, **kw):
            note("write_bytes", self_)
            return real_bytes(self_, *a, **kw)

        def saved(how):
            return lambda folder, *a, **kw: note(how, pathlib.Path(folder) / "state.json")

        env = {**os.environ, "FLOWY_STATE_WAIT": "1", "FLOWY_RUNTIME": "harness", "FLOWY_NOTIFY": "off"}
        for var in agterm.AGENT_VARS:
            env.pop(var, None)

        def in_process(argv, **kwargs):  # the board's run_flowy_state, with flowy-state run in this process
            done = run_state(argv[1], *argv[2:], env=env, clock=FakeClock())
            return subprocess.CompletedProcess(argv, done.returncode, done.stdout, done.stderr)

        commands = [("task", "1", "note=x"), ("task", "3", "title=new"), ("stage", "in-progress"), ("phase", "running"),
                    ("answer", "q-1-1", "--", "yes"), ("request", "start-task", json.dumps({"task": 2})),
                    ("need", "n9", "text"), ("done", "q-1-1"), ("orchestrator", "s1"), ("release",), ("sync",),
                    ("close",), ("close", "--task", "1"), ("cleanup",), ("cleanup", "--auto"), ("attempt", "1"),
                    ("claim-next",), ("flow-start", "1"), ("request-done", "r1"), ("feature", "pr=5")]
        with mock.patch.object(builtins, "open", fake_open), mock.patch.object(os, "replace", fake_replace), \
                mock.patch.object(pathlib.Path, "write_text", fake_text), \
                mock.patch.object(pathlib.Path, "write_bytes", fake_bytes), \
                mock.patch.object(flowy_store, "save", saved("save")), \
                mock.patch.object(flowy_store, "write_durable", lambda path, *a, **kw: note("write_durable", path)):
            for cmd, *args in commands:
                with self.subTest(cmd=cmd, args=args):
                    done = run_state(self.F, cmd, *args, env=env, clock=FakeClock())
                    self.assertNotIn("Traceback", done.stderr)
            for cmd, *args in commands:  # the same through the board's own wrapper
                if cmd in agterm.ALLOWED_STATE_CMDS:
                    with self.subTest(board=cmd, args=args):
                        agterm.run_flowy_state(self.F, cmd, *args, run=in_process)
        self.assertEqual(attempts, [])


class HookTest(Case):
    STATE = '#!/bin/sh\necho "$FLOWY_STATE_WAIT $@" >> "$FAKE_DIR/state.log"\nexit 0\n'
    FLOWY = '#!/bin/sh\n[ "$1 $2" = "ws features" ] && echo "$FAKE_DIR/features" && exit 0\nexit 1\n'

    def setUp(self):
        super().setUp()
        self.fake = self.root
        write_exec(self.fake / "state", self.STATE)
        write_exec(self.fake / "flowy", self.FLOWY)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        subprocess.run(["git", "symbolic-ref", "HEAD", "refs/heads/feature/x/1-a"], cwd=self.repo, check=True)

    def push(self):
        env = {**os.environ, "FAKE_DIR": str(self.fake), "FLOWY_HOOK_FLOWY": str(self.fake / "flowy"),
               "FLOWY_HOOK_STATE": str(self.fake / "state"), "FLOWY_HOOK_TIMEOUT": "10"}
        env.pop("FLOWY_STATE_WAIT", None)
        payload = {"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": {"command": "git push"},
                   "cwd": str(self.repo)}
        done = subprocess.run(["python3", "-I", str(HOOK)], input=json.dumps(payload), capture_output=True,
                              text=True, env=env, timeout=30)
        self.assertEqual((done.returncode, done.stdout, done.stderr), (0, "", ""))
        log = self.fake / "state.log"
        return log.read_text().splitlines() if log.exists() else []

    def test_hook_syncs_a_coordinator_feature_without_the_long_wait(self):
        self.feature()
        (line,) = self.push()
        wait, rest = line.split(" ", 1)
        self.assertEqual(rest, f"{self.F} sync")
        self.assertTrue(0 < float(wait) <= 5, line)  # not the 30 s of flowy-state; the hook has 20 s per child

    def test_hook_leaves_the_wait_of_other_engines_alone(self):
        for engine in (None, "model", "tick"):
            with self.subTest(engine=engine):
                (self.fake / "state.log").unlink(missing_ok=True)
                self.feature(engine)
                self.assertEqual(self.push(), [f" {self.F} sync"])  # FLOWY_STATE_WAIT unset


@unittest.skipIf(board is None, "textual is not installed")
class CoordinatorScreenTest(BoardCase):
    SPEC = {"alpha": {"feat": {"engine": "coordinator", "stage": "in-progress",
                               "tasks": {"1": {"stage": "merged", "title": "a"}}}}}
    YAML = "name: alpha\ncleanup:\n  delete_worktree: true\n  delete_local_branch: true\n  delete_remote_branch: true\n"
    DIGEST = "a" * 64

    async def test_cleanup_is_not_applicable_and_close_says_why(self):
        self.real_cleanup_status()
        calls = []
        plan = {"hash": "abc", "settings": {}, "warnings": [], "items": [
            {"task": "1", "kind": "local_branch", "target": "feature/x/1-a", "sha": "a" * 40, "action": "delete",
             "reason": "", "ignored": []}]}

        def run(fdir, cmd, *args, **kwargs):
            calls.append((cmd, *args))
            if cmd == "cleanup" and "--dry-run" in args:
                return state_result(json.dumps(plan) + "\n")
            if cmd == "close":
                return state_result(f"gh issue close 12 -R o/r\nexpect {self.DIGEST}\n")
            return state_result("ok\n")

        with workspaces(self.SPEC) as root, mock.patch.object(board.agterm, "run_flowy_state", side_effect=run):
            (root / "alpha" / "flowy.yaml").write_text(self.YAML, encoding="utf-8")
            async with board.Board().run_test(size=(143, 34)) as pilot:
                await open_feature(pilot)
                await settle(pilot)
                app = pilot.app
                self.assertNotIn("n/a (coordinator)", static_text(app))
                self.assertIn(("cleanup", "--status"), calls)
                await pilot.press("c")
                await settle(pilot)
                self.assertNotIn("cleanup: n/a (coordinator)", notes(app))
                self.assertEqual(screen_name(app), "CleanupDialog")
                await pilot.press("escape")
                await settle(pilot)
                await pilot.press("X")
                await settle(pilot)
                self.assertEqual(screen_name(app), "CloseDialog")
                table = app.screen.query_one("#actions", Static).content
                text = "\n".join(c.plain for col in table.columns for c in col.cells)
                self.assertIn("gh issue close 12", text)
                self.assertNotIn("not available for a feature with engine coordinator", text)
                self.assertFalse(app.screen.query_one("#close").disabled)
                self.assertIn(("close", "--dry-run"), calls)


# The files of bin/ and tui/ that may write a feature's state.json, and why. A new writer fails the test below until
# it is listed here: that is the point.
WRITERS = {
    "bin/flowy-state": "every command of model and tick features, under its lock; a coordinator feature is refused "
                       "or turned into an input first (run_as_input), `init` creates the file",
    "bin/flowy-coordinator": "the coordinator itself (through flowy_store); it exits for a feature with another engine",
    "bin/flowy_version.py": "the version-check state of the install, not a feature's state.json",
    "bin/flowy_lead.py": "the leader run state (<run>/state.json under RunLock), not a feature state.json",
    "bin/flowy_lead_loop.py": "the leader run state (<run>/state.json under RunLock), not a feature state.json",
}
WRITE = re.compile(r"write_state\(|flowy_store\.save\(|\bsave_state\(|"
                   r"(state\.json|state_path|STATE_FILE|state_file)[^\n]*\.(write_text|write_bytes|replace)\(|"
                   r"(write_text|write_bytes|replace|dump|write_durable)\([^\n]*(state\.json|state_path|STATE_FILE)|"
                   r"open\([^\n]*(state\.json|state_path|STATE_FILE)[^\n]*[\"'][wa]b?[\"']")


class NoDirectWriterTest(unittest.TestCase):
    def test_only_the_listed_files_write_state_json(self):
        found = {}
        for folder in ("bin", "tui"):
            for path in sorted((ROOT / folder).rglob("*")):
                if not path.is_file() or path.suffix in (".pyc", ".md", ".json", ".tcss") or "__pycache__" in path.parts:
                    continue
                try:
                    text = path.read_text(encoding="utf-8")
                except (OSError, UnicodeError):
                    continue
                hits = [n for n, line in enumerate(text.splitlines(), 1)
                        if not line.lstrip().startswith(("#", '"""')) and WRITE.search(line)]
                if hits:
                    found[str(path.relative_to(ROOT))] = hits
        extra = sorted(set(found) - set(WRITERS))
        self.assertEqual(extra, [], f"writes of state.json outside the allow-list (route them through flowy-state): "
                                    f"{ {k: found[k] for k in extra} }")
        gone = sorted(set(WRITERS) - set(found))
        self.assertEqual(gone, [], f"listed but no longer found: {gone}")

    def test_tui_never_writes_a_state_file(self):
        for path in sorted((ROOT / "tui").rglob("*.py")):
            text = path.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"state\.json[^\n]*\.(write_text|write_bytes)\(", str(path))

    def test_flowy_state_guards_coordinator_features_before_any_write(self):
        text = (BIN / "flowy-state").read_text(encoding="utf-8")
        guard = text.index("stored_engine(fdir) == COORDINATOR and run_as_input")
        self.assertLess(guard, text.index('if cmd == "sync":', guard))
        self.assertLess(guard, text.index('if cmd == "close":', guard))


if __name__ == "__main__":
    unittest.main()
