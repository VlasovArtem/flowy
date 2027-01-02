"""flowy-state for a coordinator feature (docs/coordinator.md section 2, ADR 0057, task 9 of #720).

For a feature whose state.json says `engine: coordinator`, every writing command becomes an input in inbox/, the
coordinator is started when none runs, and the command waits for outcome/<id>.json. Model and tick features are
untouched. The coordinator is played by a fake that answers on each sleep of the fake clock; nothing waits for real.
Two cases start the real scripts (flowy-state and flowy-coordinator) once each."""
import contextlib
import fcntl
import importlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

from tests.fakes import FakeClock
from tests.helpers import BIN, use_wsroot
from tests.state_inproc import load_script
from tests.state_helper import read_state, write_state

sys.path.insert(0, str(BIN))
import flowy_actions  # noqa: E402
import flowy_cleanup  # noqa: E402
import flowy_config  # noqa: E402
import flowy_engine  # noqa: E402
import flowy_events  # noqa: E402
import flowy_inbox  # noqa: E402
import flowy_statefile  # noqa: E402

TS = "2026-12-27T14:11:30"
UID = "0f8e7d6c5b4a39281706f5e4d3c2b1a0"
FEATURE = "720_feature-coordinator"
ACTION = "t2-a1-0b1c2d3e4f5a6978.1"
CONFIG = {"timeout": 30, "max_actions": 60, "checks": ["unit"], "reviewers": ["a"]}


def make_state(engine="coordinator", **extra):
    state = {"feature": FEATURE, "title": "T", "ticket": None, "stage": "in-progress", "repo": None, "budget_usd": None,
             "github_repo": "o/r", "orchestrator": None, "created": "2026-12-27T10:00:00",
             "needs": [{"id": "n1", "text": "ask", "task": "1", "since": "2026-12-27T10:00:00"},
                       {"id": ACTION, "text": "which fixture?", "task": "2", "since": "2026-12-27T10:00:00",
                        "kind": "question", "reply": "board"}],
             "requests": [],
             "tasks": {"1": {"stage": "implementation", "attempt": 1, "title": "one"},
                       "2": {"stage": "implementation", "attempt": 1, "title": "two",
                             "flow": {"feature": FEATURE, "task": "2", "attempt": 1, "step": "waiting", "open": [],
                                      "count": 1, "config": CONFIG,
                                      "continuation": {"id": ACTION, "kind": "red", "step": "red", "question": 1}}}},
             "coordinator": {"seen": [], "outbox": [], "timers": [], "seq": 0, "config": CONFIG, "cap": 2}}
    if engine is not None:
        state["engine"] = engine
    state.update(extra)
    return state


def envelope(type_, id_, data, **extra):
    return dict({"v": "coord-1", "id": id_, "type": type_, "feature": FEATURE, "ts": TS, "data": data}, **extra)


def change(data):
    return envelope("state-change", "sc-" + UID, data)


# argv of a writing command -> the input of docs section 2
TABLE = [
    (["task", "1", "stage=pr-review", "pr=721"], change({"op": "task", "task": "1", "set": {"stage": "pr-review", "pr": 721}})),
    (["task", "1", "pr=https://github.com/o/r/pull/9", "issue=4", "title=New title"],
     change({"op": "task", "task": "1", "set": {"pr": 9, "issue": 4, "title": "New title"}})),
    (["task", "2", "depends=1", "run_in=worktree", "runner=tick", "plan_hash=abc"],
     change({"op": "task", "task": "2", "set": {"depends": [1], "run_in": "worktree", "runner": "tick",
                                                  "plan_hash": "abc"}})),
    (["task", "2", "depends="], change({"op": "task", "task": "2", "set": {"depends": []}})),
    (["stage", "decomposition"], change({"op": "stage", "stage": "decomposition"})),
    (["phase", "running"], change({"op": "phase", "phase": "running"})),
    (["feature", "branch=epic/x", "pr=5", "pr_issues=1,2"],
     change({"op": "feature", "set": {"branch": "epic/x", "pr": 5, "pr_issues": "1,2"}})),
    (["link", "issue=5", "repo=o/r", "--force"], change({"op": "link", "issue": 5, "repo": "o/r", "force": True})),
    (["link", "issue=5"], change({"op": "link", "issue": 5, "force": False})),
    (["orchestrator", "s1", "p1"], change({"op": "orchestrator", "session": "s1", "pane": "p1"})),
    (["coordinator", "s1"], change({"op": "orchestrator", "session": "s1", "pane": None})),
    (["need", "q1", "what now?", "--task", "1", "--option", "a", "--option", "b", "--reply", "board", "--to", "s1:p1",
      "--kind", "question"],
     change({"op": "need", "need": {"id": "q1", "text": "what now?", "task": "1", "options": ["a", "b"],
                                    "reply": "board", "to": "s1:p1", "kind": "question"}})),
    (["need", "q2", "poll me", "--reply", "board", "--poll"],
     change({"op": "need", "need": {"id": "q2", "text": "poll me", "reply": "board", "poll": True}})),
    (["answer", "n1", "yes"], change({"op": "answer", "id": "n1", "text": "yes"})),
    (["answer", "n1", "--", "--sent"], change({"op": "answer", "id": "n1", "text": "--sent"})),
    (["answer", "n1", "--sent"], change({"op": "answer", "id": "n1", "delivery": "sent"})),
    (["answer", "n1", "--failed", "no  pane"], change({"op": "answer", "id": "n1", "delivery": "failed",
                                                      "reason": "no  pane"})),
    (["answer", ACTION, "use the"],
     envelope("answer", flowy_events.action_event_id("2", 1, ACTION, "answered"),
              {"action": ACTION, "k": 1, "text": "use the"}, task="2", attempt=1)),
    (["answer", ACTION, "--sent"], change({"op": "answer", "id": ACTION, "delivery": "sent"})),
    (["done", "n1"], change({"op": "done", "id": "n1"})),
    (["request", "add-task", '{"title":"t","what":"w","depends_on":[1]}'],
     envelope("request", "req-" + UID, {"kind": "add-task", "payload": {"title": "t", "what": "w", "depends_on": [1]}})),
    (["request", "start-task", '{"task":2,"force":false}'],
     envelope("request", "req-" + UID, {"kind": "start-task", "payload": {"task": 2, "force": False}})),
    (["request-done", "r3"], change({"op": "request-done", "rid": "r3"})),
    (["pause", "2"], change({"op": "pause", "task": "2"})),
    (["release"], change({"op": "release"})),
    (["event-done", {"task": "1", "event": "e-1"}],
     change({"op": "event-done", "task": "1", "event": "e-1"})),
    (["sync"], change({"op": "sync"})),
    (["sync", "--pr-states", "/x/y.json"], change({"op": "sync"})),
]


def script():
    return load_script()


class StateInputTable(unittest.TestCase):
    """The pure function: argv -> input envelope, no I/O."""

    def build(self, argv, env=None, state=None):
        module = script()
        with mock.patch.dict(os.environ, {}, clear=True):  # parse_need reads the agterm session itself
            return module.state_input(FEATURE, argv[0], argv[1:], state or make_state(), TS, UID, env or {})

    def test_every_writing_command_becomes_its_input(self):
        for argv, want in TABLE:
            with self.subTest(argv=argv):
                self.assertEqual(self.build(argv), want)

    def test_every_envelope_is_valid_for_the_inbox(self):
        for argv, _ in TABLE:
            with self.subTest(argv=argv):
                flowy_inbox.check(self.build(argv), FEATURE)

    def test_orchestrator_without_arguments_takes_the_agterm_session(self):
        got = self.build(["orchestrator"], {"AGTERM_SESSION_ID": "s2", "AGTERM_PANE_ID": "p2"})
        self.assertEqual(got, change({"op": "orchestrator", "session": "s2", "pane": "p2"}))

    def test_an_answer_is_an_answer_input_only_while_the_flow_waits_for_it(self):
        waiting = self.build(["answer", ACTION, "use the"])
        self.assertEqual((waiting["type"], waiting["task"], waiting["attempt"]), ("answer", "2", 1))
        state = make_state()
        state["tasks"]["2"]["flow"]["step"] = "red"  # the flow moved on: a plain need answer
        self.assertEqual(self.build(["answer", ACTION, "late"], state=state)["data"],
                         {"op": "answer", "id": ACTION, "text": "late"})
        state = make_state()
        state["tasks"]["2"]["attempt"] = 2  # a flow of another attempt does not wait
        self.assertEqual(self.build(["answer", ACTION, "late"], state=state)["type"], "state-change")

    def test_ids_follow_the_rule_of_their_type(self):
        self.assertEqual(self.build(["stage", "planning"])["id"], "sc-" + UID)
        self.assertEqual(self.build(["request", "retry", '{"task":1}'])["id"], "req-" + UID)

    def test_a_command_that_writes_no_input_is_refused(self):
        for argv in (["show"], ["events"], ["wait", "n1"], ["check-msg", "x"], ["bogus"], ["close"]):
            with self.subTest(argv=argv), self.assertRaises(ValueError):
                self.build(argv)


class Rig(unittest.TestCase):
    """A feature folder and the fake coordinator."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = pathlib.Path(self._tmp.name)
        self.fdir = self.tmp / "ws" / "features" / FEATURE
        self.fdir.mkdir(parents=True)
        self.fdir = self.fdir.resolve()
        self.started = []
        self.seen = []  # the inputs the fake coordinator took

    def save(self, state=None, fdir=None):
        path = (fdir or self.fdir) / "state.json"
        write_state(fdir or self.fdir, state if state is not None else make_state(), home=self.tmp / "home")
        return path

    def bytes(self, fdir=None):
        return ((fdir or self.fdir) / "state.json").read_bytes()  # raw-state-ok

    def inbox(self, fdir=None):
        return flowy_inbox.list_inputs((fdir or self.fdir) / "inbox")

    def answer(self, fdir, ok=True, reason=None, mutate=None, value=None, retry=False):
        """The fake coordinator: takes every input of the inbox, writes its outcome."""
        def play():
            for path in self.inbox(fdir):
                event = flowy_inbox.read(path)
                self.seen.append(event)
                if mutate:
                    mutate(event)
                body = {"ok": ok} if ok else {"ok": False, "reason": reason or "refused"}
                if value and ok:
                    body["value"] = value
                if retry:
                    body["retry"] = True
                folder = fdir / "outcome"
                folder.mkdir(exist_ok=True)
                (folder / f"{event['id']}.json").write_text(json.dumps(body) + "\n")
                flowy_inbox.delete(path)
        return play

    def call(self, fdir, *args, play=None, env=None, limit="30", write_state=None, starter=None):
        """flowy-state <fdir> <args> in this process. `play` is run at every sleep of the wait (the fake coordinator).
        Returns (code, stdout, stderr, clock)."""
        module = script()
        module.start_coordinator = starter or (lambda d: self.started.append(pathlib.Path(d)))
        clock = FakeClock()

        def sleep(seconds):
            clock.sleep(seconds)
            if play:
                play()
        module.time = types.SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("__")})
        module.time.sleep, module.time.monotonic = sleep, clock.monotonic
        environ = dict({"HOME": str(self.tmp / "home")}, **(env or {}), FLOWY_STATE_WAIT=limit, FLOWY_NOTIFY="off", PATH=os.environ.get("PATH", ""))
        out, err, code = io.StringIO(), io.StringIO(), 0

        def no_process(argv, *a, **kw):
            if list(argv[:3]) == ["git", "check-ref-format", "--branch"]:
                return subprocess.CompletedProcess(argv, 0, argv[3] + "\n", "")
            raise AssertionError(f"unexpected subprocess call: {argv}")
        patches = [mock.patch.object(module.subprocess, "run", no_process),
                   mock.patch.dict(os.environ, environ, clear=True),
                   mock.patch.object(sys, "argv", ["flowy-state", str(fdir), *args])]
        if write_state is not None:
            patches.append(mock.patch.object(module, "write_state", write_state))
        with contextlib.ExitStack() as stack:
            for p in patches:
                stack.enter_context(p)
            stack.enter_context(contextlib.redirect_stdout(out))
            stack.enter_context(contextlib.redirect_stderr(err))
            try:
                module.main()
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        return code, out.getvalue(), err.getvalue(), clock


def forbidden(fdir, st):
    raise AssertionError("state.json written directly")


class CoordinatorFeatureTest(Rig):
    def setUp(self):
        super().setUp()
        self.save()

    def test_a_command_writes_an_input_starts_the_coordinator_and_prints_what_it_printed(self):
        before = self.bytes()
        code, out, err, _ = self.call(self.fdir, "stage", "decomposition", play=self.answer(self.fdir),
                                      write_state=forbidden)
        self.assertEqual((code, out, err), (0, "ok\n", ""))
        self.assertEqual(self.started, [self.fdir])
        self.assertEqual(len(self.seen), 1)
        got = self.seen[0]
        self.assertEqual((got["type"], got["feature"], got["data"]), ("state-change", FEATURE,
                                                                    {"op": "stage", "stage": "decomposition"}))
        self.assertRegex(got["id"], r"^sc-[0-9a-f]{32}$")
        self.assertEqual(self.bytes(), before)
        self.assertEqual(self.inbox(), [])

    def round_state(self, engine="coordinator"):
        flow = {"feature": FEATURE, "task": "1", "attempt": 1, "step": "done", "open": [], "count": 1, "pr": 7,
                "config": CONFIG}
        state = make_state(engine)
        state["tasks"]["1"] = {"stage": "pr-review", "attempt": 1, "title": "one", "pr": 7, "flow": flow,
                               "worktree": str(self.tmp / "wt"), "branch": "flowy/1"}
        if engine == "tick":
            state["tasks"]["1"]["runner"] = "tick"
        return state

    def write_comments(self, items=2, **over):
        folder = self.fdir / "tasks" / "1" / "pr"
        folder.mkdir(parents=True, exist_ok=True)
        data = {"complete": True, "reason": None, "pr": 7, "withheld": [],
                "items": [{"id": f"thread-{k}"} for k in range(items)], **over}
        (folder / "comments.json").write_text(json.dumps(data))
        return folder

    def test_a_pr_round_request_is_checked_and_queued_with_its_round(self):
        self.save(self.round_state())
        folder = self.write_comments()
        args = ("request", "start-task", '{"task":1,"pr_round":{"only":["C2"]}}')
        with self.subTest("a fresh complete read"):
            code, out, err, _ = self.call(self.fdir, *args, play=self.answer(self.fdir), write_state=forbidden)
            self.assertEqual((code, err), (0, ""))
            [got] = self.seen
            self.assertEqual((got["type"], got["data"]["kind"], got["data"]["payload"]["task"]), ("request", "start-task", 1))
            rnd = got["data"]["payload"]["pr_round"]
            self.assertEqual((rnd.get("round"), rnd.get("only"), rnd.get("ci")), (1, ["C2"], False))
            self.assertRegex(rnd.get("id", ""), r"^[0-9a-f]{32}$")
        with self.subTest("a stale read"):
            self.seen.clear()
            round_file = folder / "round-1.md"
            round_file.write_text("1")
            newer = (folder / "comments.json").stat().st_mtime + 100
            os.utime(round_file, (newer, newer))
            code, out, err, _ = self.call(self.fdir, *args, play=self.answer(self.fdir), write_state=forbidden)
            self.assertEqual(code, 1)
            self.assertIn("older than the last round file", err)
            self.assertEqual((self.seen, self.inbox()), ([], []))
        with self.subTest("a tick feature"):
            self.seen.clear()
            self.save(self.round_state("tick"))
            code, out, err, _ = self.call(self.fdir, *args, play=self.answer(self.fdir))
            self.assertEqual(code, 1)
            for needle in ("task 1", "engine coordinator", f"flowy {flowy_engine.LAST_TICK_RELEASE}"):
                self.assertIn(needle, err)
            self.assertNotIn("flowy tick", err)
            self.assertEqual((self.seen, self.inbox()), ([], []))

    def test_the_output_and_exit_code_equal_those_of_a_model_feature(self):
        model = self.tmp / "m" / "features" / FEATURE
        model.mkdir(parents=True)
        cases = [("stage", "decomposition"), ("phase", "running"), ("task", "1", "stage=testing", "title=x"),
                 ("feature", "branch=epic/x"), ("orchestrator", "s1", "p1"), ("need", "q1", "ask?"),
                 ("answer", "n1", "yes", ), ("answer", "n1", "--sent"), ("done", "n1"),
                 ("answer", ACTION, "use it"), ("link", "issue=5"), ("task", "7", "title=new"), ("task", "1", "pr=", "issue=")]
        for args in cases:
            with self.subTest(args=args):
                self.save(make_state("model"), model)
                self.save()
                want = self.call(model, *args, write_state=None)[:3]
                got = self.call(self.fdir, *args, play=self.answer(self.fdir), write_state=forbidden)[:3]
                self.assertEqual(got, want)
                self.assertEqual(self.bytes(), self.bytes_of_original())

    def bytes_of_original(self):
        return (json.dumps(flowy_statefile.strip(make_state()), indent=1) + "\n").encode()  # the shared part

    def test_a_refused_command_prints_the_same_error_and_exit_code_and_writes_no_input(self):
        model = self.tmp / "m" / "features" / FEATURE
        model.mkdir(parents=True)
        cases = [("stage", "bogus"), ("stage", "closed"), ("phase", "nope"), ("task", "1", "stage=nope"),
                 ("task", "1", "unknown=1"), ("task", "1", "depends=9"), ("task", "1", "pr=abc"), ("task",),
                 ("feature", "pr=x"), ("feature",), ("link",), ("link", "issue=x"), ("need", "x"), ("need", "a b", "t"),
                 ("answer", "nosuch", "x"), ("answer", "n1"), ("done",), ("done", "a b"), ("request", "bogus", "{}"),
                 ("request", "add-task", "{"), ("request", "retry", '{"task":1}'), ("request-done", "r9"),
                 ("request-done", "x"), ("release",), ("bogus",), ("99", "sync")]
        for args in cases:
            with self.subTest(args=args):
                self.save(make_state("model"), model)
                want = self.call(model, *args)[:3]
                started = len(self.started)
                got = self.call(self.fdir, *args, write_state=forbidden)[:3]
                self.assertEqual(got, want)
                self.assertNotEqual(got[0], 0)
                self.assertEqual(self.inbox(), [])
                self.assertEqual(len(self.started), started)
                self.assertEqual(self.bytes(), self.bytes_of_original())

    def test_a_command_that_changes_nothing_writes_no_input(self):
        for args in (("link", "issue=5", "repo=o/r"), ("feature", "branch=")):
            with self.subTest(args=args):
                self.call(self.fdir, *args, play=self.answer(self.fdir))
                started = len(self.started)
                state = make_state(issue=5)
                self.save(state)
                code, out, err, _ = self.call(self.fdir, *args, write_state=forbidden)
                self.assertEqual((code, out, err), (0, "", ""))
                self.assertEqual((self.inbox(), len(self.started)), ([], started))

    def test_an_answer_to_a_waiting_flow_is_an_answer_input(self):
        code, out, err, _ = self.call(self.fdir, "answer", ACTION, "use  the fixture", play=self.answer(self.fdir))
        self.assertEqual((code, out, err), (0, "use  the fixture\n", ""))
        got = self.seen[0]
        self.assertEqual((got["type"], got["task"], got["attempt"]), ("answer", "2", 1))
        self.assertEqual(got["id"], flowy_events.action_event_id("2", 1, ACTION, "answered"))
        self.assertEqual(got["data"], {"action": ACTION, "k": 1, "text": "use  the fixture"})

    def running(self, **flow):
        """Task 2 runs its `red` step with one open action."""
        state = make_state()
        state["tasks"]["2"]["flow"] = {
            "feature": FEATURE, "task": "2", "attempt": 1, "step": "red", "count": 1, "config": CONFIG,
            "open": [{"id": ACTION, "kind": "red", "status": "pending"}], **flow}
        state["needs"] = [n for n in state["needs"] if n["id"] != ACTION]
        self.save(state)

    def test_pause_checks_the_open_actions_before_an_input(self):
        self.running()
        before = self.bytes()
        code, out, err, _ = self.call(self.fdir, "pause", "2", play=self.answer(self.fdir), write_state=forbidden)
        self.assertEqual((code, out, err), (0, "ok\n", ""))
        self.assertEqual([(e["type"], e["data"]) for e in self.seen], [("state-change", {"op": "pause", "task": "2"})])
        self.assertEqual(self.bytes(), before)
        self.seen.clear()
        folder = flowy_actions.action_dir(self.fdir, "2", ACTION)
        folder.mkdir(parents=True)
        (folder / "result.json").write_text("{}")
        code, out, err, _ = self.call(self.fdir, "pause", "2", play=self.answer(self.fdir), write_state=forbidden)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("the step has just ended: try again", err)
        self.assertEqual((self.inbox(), self.seen, self.bytes()), ([], [], before))

    def test_retry_is_refused_while_an_action_is_alive(self):
        self.running(step="blocked", paused=True, open=[], reason="paused by the developer",
                     before={"feature": FEATURE, "task": "2", "attempt": 1, "step": "red", "count": 1,
                             "open": [{"id": ACTION, "kind": "red", "status": "pending"}]})
        state = read_state(self.fdir)
        state["tasks"]["2"].update(stage="blocked", note="paused by the developer")
        self.save(state)
        before = self.bytes()
        args = ("request", "retry", '{"task": 2}')
        with mock.patch.object(flowy_actions, "alive", return_value=ACTION):
            code, out, err, _ = self.call(self.fdir, *args, play=self.answer(self.fdir), write_state=forbidden)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("the stopped action is still ending: try again", err)
        self.assertEqual((self.inbox(), self.seen, self.started, self.bytes()), ([], [], [], before))
        with mock.patch.object(flowy_actions, "alive", return_value=None):
            code, out, err, _ = self.call(self.fdir, *args, play=self.answer(self.fdir, value="r1"),
                                          write_state=forbidden)
        self.assertEqual((code, out, err), (0, "r1\n", ""))
        self.assertEqual([(e["type"], e["data"]["kind"]) for e in self.seen], [("request", "retry")])

    def test_a_refusal_of_the_coordinator_goes_to_stderr_with_exit_1(self):
        before = self.bytes()
        code, out, err, _ = self.call(self.fdir, "release", play=self.answer(self.fdir, False, "not release-ready: task 1 is implementation"))
        self.assertEqual((code, out), (1, ""))
        self.assertEqual(err, "not release-ready: task 1 is implementation\n")
        self.assertEqual(self.bytes(), before)

    def test_a_request_prints_the_id_the_coordinator_gave(self):
        code, out, err, _ = self.call(self.fdir, "request", "add-task", '{"title":"t","what":"w","depends_on":[1]}',
                                      play=self.answer(self.fdir, value="r4"))
        self.assertEqual((code, out, err), (0, "r4\n", ""))
        self.assertEqual(self.seen[0]["type"], "request")
        self.assertRegex(self.seen[0]["id"], r"^req-[0-9a-f]{32}$")

    def test_a_request_without_a_value_in_the_outcome_prints_ok(self):
        code, out, _, _ = self.call(self.fdir, "request", "revise-plan", '{"text":"x"}', play=self.answer(self.fdir))
        self.assertEqual((code, out), (0, "ok\n"))

    def test_a_second_answer_is_refused_while_the_first_input_is_queued(self):
        code, _, err, _ = self.call(self.fdir, "answer", ACTION, "first", limit="1")
        self.assertEqual(code, 124)
        queued = self.inbox()
        before = queued[0].read_bytes()
        code, out, err, _ = self.call(self.fdir, "answer", ACTION, "second", play=self.answer(self.fdir))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("already answered", err)
        self.assertEqual(([p.name for p in self.inbox()], queued[0].read_bytes()), ([p.name for p in queued], before))
        self.assertEqual(self.seen, [])

    def test_a_second_answer_is_refused_after_the_first_was_handled(self):
        code, out, _, _ = self.call(self.fdir, "answer", ACTION, "first", play=self.answer(self.fdir))
        self.assertEqual((code, out), (0, "first\n"))
        code, out, err, _ = self.call(self.fdir, "answer", ACTION, "second", play=self.answer(self.fdir))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("already answered", err)
        self.assertEqual((len(self.seen), self.inbox()), (1, []))

    def test_a_refused_first_answer_is_named_in_the_second_refusal(self):
        self.call(self.fdir, "answer", ACTION, "first", play=self.answer(self.fdir, False, "no answer is expected"))
        code, out, err, _ = self.call(self.fdir, "answer", ACTION, "second", play=self.answer(self.fdir))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("no answer is expected", err)

    def test_an_answer_whose_preparation_failed_can_be_answered_again(self):
        self.call(self.fdir, "answer", ACTION, "first", play=self.answer(self.fdir, False, "no Files table", retry=True))
        code, out, err, _ = self.call(self.fdir, "answer", ACTION, "second", play=self.answer(self.fdir))
        self.assertEqual((code, out, err), (0, "second\n", ""))
        self.assertEqual([e["id"] for e in self.seen][0], self.seen[1]["id"])

    def test_a_scoped_sync_is_checked_as_today_and_then_refused(self):
        model = self.tmp / "m" / "features" / FEATURE
        model.mkdir(parents=True)
        self.save(make_state("model"), model)
        want = self.call(model, "99", "sync")[:3]
        got = self.call(self.fdir, "99", "sync", write_state=forbidden)[:3]
        self.assertEqual((got, want[0]), (want, 2))
        self.assertEqual(got[2], "flowy-state: unknown task 99\n")
        code, out, err, _ = self.call(self.fdir, "1", "sync", write_state=forbidden)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("coordinator", err)
        self.assertEqual((self.inbox(), self.started), ([], []))

    def test_sync_with_a_bad_pr_states_file_fails_as_today_and_a_finished_feature_prints_ok(self):
        code, out, err, _ = self.call(self.fdir, "sync", "--pr-states", str(self.tmp / "missing.json"))
        self.assertEqual(code, 1)
        self.assertIn("bad --pr-states file", err)
        self.assertEqual((self.inbox(), self.started), ([], []))
        self.save(make_state(stage="closed"))
        code, out, _, _ = self.call(self.fdir, "sync", write_state=forbidden)
        self.assertEqual((code, out, self.inbox(), self.started), (0, "ok\n", [], []))

    def test_values_the_coordinator_would_reject_fail_before_any_input(self):
        for args in (("orchestrator",), ("task", "1", "title=one\ntwo"), ("task", "1", "title=" + "x" * 2001),
                     ("need", "q9", "text\u0000x")):
            with self.subTest(args=args):
                code, out, err, _ = self.call(self.fdir, *args, write_state=forbidden)
                self.assertEqual((code, out), (2, ""))
                self.assertTrue(err.startswith("flowy-state: "), err)
                self.assertEqual((self.inbox(), self.started), ([], []))

    def test_a_coordinator_that_cannot_start_names_its_log(self):
        def broken(fdir):
            raise OSError("no such file")
        module = script()
        self.assertTrue(callable(module.start_coordinator))
        code, out, err, _ = self.call(self.fdir, "stage", "planning", starter=broken)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("coordinator.log", err)
        self.assertEqual(len(self.inbox()), 1)

    def test_read_only_forms_of_tick_commands_run_as_usual(self):
        module = script()
        for cmd, args in (("needs-plan", []), ("claim-next", ["--dry-run"]), ("cleanup", ["--dry-run"]),
                          ("close", ["--dry-run"])):
            with self.subTest(cmd=cmd):
                self.assertFalse(module.run_as_input(self.fdir, cmd, args))

    def test_cleanup_runs_in_the_caller_and_records_through_one_input(self):
        repo = self.tmp / "repo"
        repo.mkdir()
        state = make_state(repo=str(repo))
        state["tasks"]["1"].update(stage="merged", worktree="/w/1")
        self.save(state)
        before = self.bytes()
        records = ({"1": {"status": "done", "reason": "", "items": {}}}, {"status": "done", "reason": ""})
        planned = types.SimpleNamespace(warnings=[], errors=[], failed=False, hash="h", items=[], feature_pr=None)

        def execute(fdir, result, deps, log, **kw):
            deps.update_state(lambda st: st["tasks"]["1"].update(worktree="") or True)
            return []

        def run(*args, env=None):
            self.seen.clear()
            self.started.clear()
            with contextlib.ExitStack() as stack:
                stack.enter_context(mock.patch.object(flowy_cleanup, "load_settings", autospec=True,
                                                      return_value=types.SimpleNamespace(auto=True)))
                stack.enter_context(mock.patch.object(flowy_cleanup, "has_targets", autospec=True, return_value=True))
                plan = stack.enter_context(mock.patch.object(flowy_cleanup, "plan", autospec=True,
                                                             return_value=planned))
                stack.enter_context(mock.patch.object(flowy_cleanup, "execute", autospec=True, side_effect=execute))
                stack.enter_context(mock.patch.object(flowy_cleanup, "status_of", autospec=True, return_value=records))
                stack.enter_context(mock.patch.object(flowy_cleanup, "render", return_value="the plan"))
                got = self.call(self.fdir, "cleanup", *args, play=self.answer(self.fdir), env=env,
                                write_state=forbidden)
            return got, plan

        for args in (("--auto", "--budget", "5"), ("--status",), ("--expect", "h")):
            with self.subTest(args=args):
                (code, out, err, _), plan = run(*args)
                self.assertEqual(code, 0, err)
                plan.assert_called()
                [got] = self.seen
                self.assertEqual((got["type"], got["data"]["op"]), ("state-change", "cleanup"))
                self.assertEqual(got["data"]["feature"], records[1])
                self.assertEqual(got["data"]["tasks"], records[0])
                self.assertEqual(got["data"]["worktrees"], {"1": "/w/1"} if args != ("--status",) else {})
                self.assertEqual((self.inbox(), self.bytes()), ([], before))
        with self.subTest("dry run"):
            (code, out, err, _), plan = run("--dry-run")
            self.assertEqual((code, self.seen, self.inbox(), self.bytes()), (0, [], [], before))
        for args in (("--auto",), ("--expect", "h")):
            with self.subTest(agent=args):
                (code, out, err, _), plan = run(*args, env={"CLAUDECODE": "1"})
                self.assertEqual(code, 2, err)
                self.assertIn("refused inside an agent session", err)
                plan.assert_not_called()
                self.assertEqual((self.seen, self.inbox(), self.started, self.bytes()), ([], [], [], before))

    def test_no_outcome_in_time_fails_and_keeps_the_input(self):
        before = self.bytes()
        code, out, err, clock = self.call(self.fdir, "stage", "planning", limit="5")
        self.assertEqual((code, out), (124, ""))
        files = self.inbox()
        self.assertEqual(len(files), 1)
        self.assertIn(flowy_inbox.id_of(files[0].name), err)
        self.assertIn("no outcome after 5 s", err)
        self.assertIn("is queued, do not retry", err)
        self.assertIn("flowy-state", err)
        self.assertIn(" show", err)
        self.assertIn("coordinator.log", err)
        self.assertGreaterEqual(clock.now, 5)
        self.assertLess(clock.now, 6)
        self.assertEqual(self.started, [self.fdir])
        self.assertEqual(self.bytes(), before)

    def test_the_time_limit_defaults_to_30_seconds(self):
        module = script()
        self.assertEqual(module.state_wait({}), 30.0)
        self.assertEqual(module.state_wait({"FLOWY_STATE_WAIT": "2"}), 2.0)
        for bad in ("0", "-1", "x", "", "nan"):
            with self.subTest(bad=bad):
                self.assertEqual(module.state_wait({"FLOWY_STATE_WAIT": bad}), 30.0)

    def test_the_coordinator_is_not_started_while_one_holds_the_lock(self):
        fd = os.open(self.fdir / "coordinator.lock", os.O_CREAT | os.O_RDWR)
        self.addCleanup(os.close, fd)
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        code, out, _, _ = self.call(self.fdir, "stage", "planning", play=self.answer(self.fdir))
        self.assertEqual((code, out, self.started), (0, "ok\n", []))

    def test_the_coordinator_is_started_when_the_lock_is_free(self):
        (self.fdir / "coordinator.lock").write_text("")
        self.call(self.fdir, "stage", "planning", play=self.answer(self.fdir))
        self.assertEqual(self.started, [self.fdir])

    def test_read_only_commands_read_state_and_write_no_input(self):
        before = self.bytes()
        for args in (("show",), ("events",), ("events", "--all"), ("check-msg", "ANSWER n1: yes")):
            with self.subTest(args=args):
                code, out, _, _ = self.call(self.fdir, *args, write_state=forbidden)
                self.assertIn(code, (0, 1))
                self.assertEqual(self.inbox(), [])
                self.assertEqual(self.started, [])
        code, out, _, _ = self.call(self.fdir, "show")
        self.assertEqual(json.loads(out)["engine"], "coordinator")
        code, out, _, _ = self.call(self.fdir, "wait", "n1", "--timeout", "1")
        self.assertEqual((code, self.inbox(), self.started), (124, [], []))
        self.assertEqual(self.bytes(), before)

    def test_the_other_writers_are_refused_and_write_nothing(self):
        before = self.bytes()
        for args in (("flow-start", "1", "--config", "{}"), ("decide", "1"), ("flow-continue", "1"),
                     ("flow-pr-round", "1", "--round", "1"), ("claim-next",), ("claim-refuse", "1", "x"),
                     ("attempt", "1"), ("event", "--done", "n1", "{}"),
                     ("request", "add-task", "{}", "--planner", "s1")):
            with self.subTest(args=args):
                code, out, err, _ = self.call(self.fdir, *args, write_state=forbidden)
                self.assertNotEqual(code, 0)
                self.assertIn("coordinator", err)
                self.assertEqual((self.inbox(), self.started, self.bytes()), ([], [], before))
        for args in (("close",), ("cleanup", "--status"), ("cleanup", "--expect", "x"), ("event-done", "x")):
            with self.subTest(runs=args):
                code, out, err, _ = self.call(self.fdir, *args, write_state=forbidden)
                self.assertNotIn("not available for a feature with engine coordinator", err)
                self.assertEqual((self.inbox(), self.bytes()), ([], before))

    def test_event_done_is_queued_for_the_coordinator(self):
        flow = {"feature": FEATURE, "task": "1", "attempt": 1, "step": "done", "open": [], "count": 1, "pr": 7,
                "config": CONFIG}
        state = make_state()
        state["tasks"]["1"] = {"stage": "merged", "attempt": 1, "title": "one", "pr": 7, "flow": flow}
        state["tasks"]["3"] = {"stage": "pr-review", "attempt": 1, "title": "three"}
        self.save(state)
        log = {"v": "1.0", "id": "e-1", "feature": FEATURE, "task": "3", "attempt": 1, "type": "question",
               "data": {"text": "hi"}, "ts": TS}
        (self.fdir / "events.jsonl").write_text(json.dumps(log) + "\n")
        before = self.bytes()
        for name, eid, task in (("a logged event", "e-1", "3"), ("a merged task's row", "flow-1-1", "1")):
            with self.subTest(name):
                self.seen.clear()
                code, out, err, _ = self.call(self.fdir, "event-done", eid, play=self.answer(self.fdir),
                                              write_state=forbidden)
                self.assertEqual((code, out, err), (0, "ok\n", ""))
                self.assertEqual([(e["type"], e["data"]) for e in self.seen],
                                 [("state-change", {"op": "event-done", "task": task, "event": eid})])
                self.assertEqual((self.bytes(), self.inbox()), (before, []))
        for name, eid in (("an unknown id", "nope"), ("a running flow", "flow-2-1")):
            with self.subTest(name):
                self.seen.clear()
                code, out, err, _ = self.call(self.fdir, "event-done", eid, play=self.answer(self.fdir),
                                              write_state=forbidden)
                self.assertEqual((code, out), (1, ""))
                self.assertIn("no such event", err)
                self.assertEqual((self.seen, self.inbox(), self.bytes()), ([], [], before))

    def test_a_logged_event_cannot_take_the_id_of_a_final_row(self):
        flow = {"feature": FEATURE, "task": "1", "attempt": 1, "step": "blocked", "open": [], "count": 1, "pr": 7,
                "config": CONFIG}
        state = make_state()
        state["tasks"]["1"] = {"stage": "pr-review", "attempt": 1, "title": "one", "pr": 7, "flow": flow}
        state["tasks"]["3"] = {"stage": "pr-review", "attempt": 1, "title": "three"}
        self.save(state)
        log = {"v": "1.0", "id": "flow-1-1", "feature": FEATURE, "task": "3", "attempt": 1, "type": "question",
               "data": {"k": 1, "text": "hi"}, "ts": TS,
               "producer": {"role": "agent", "session": "s1"}}
        # a new event with a generated id is refused
        code, out, err, _ = self.call(self.fdir, "event", json.dumps(log), write_state=forbidden)
        self.assertEqual(code, 1)
        self.assertIn("reserved", err)
        self.assertEqual(self.inbox(), [])
        # an existing collision is not acknowledged silently
        (self.fdir / "events.jsonl").write_text(json.dumps(log) + "\n")
        self.seen.clear()
        code, out, err, _ = self.call(self.fdir, "event-done", "flow-1-1", play=self.answer(self.fdir),
                                      write_state=forbidden)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("more than one", err)
        self.assertEqual((self.seen, self.inbox()), ([], []))

    def test_stall_branch_is_a_no_op_for_a_coordinator_feature(self):
        before = self.bytes()
        code, out, _, _ = self.call(self.fdir, "stall-branch", "b", write_state=forbidden)
        self.assertEqual((code, out, self.inbox(), self.bytes()), (0, "ok\n", [], before))

    def test_init_of_an_existing_coordinator_feature_changes_nothing(self):
        before = self.bytes()
        code, out, _, _ = self.call(self.fdir, "init", "--title", "T", write_state=forbidden)
        self.assertEqual((code, out, self.bytes()), (0, "ok\n", before))
        code, out, err, _ = self.call(self.fdir, "init", "--title", "Other", write_state=forbidden)
        self.assertEqual(code, 2)
        self.assertIn("coordinator", err)
        self.assertEqual((self.inbox(), self.bytes()), ([], before))

    def test_init_budget_of_an_existing_coordinator_feature_goes_to_the_coordinator(self):
        before = self.bytes()
        code, out, err, _ = self.call(self.fdir, "init", "--budget", "7", play=self.answer(self.fdir),
                                      write_state=forbidden)
        self.assertEqual((code, out), (0, "ok\n"), err)
        self.assertEqual([e["data"] for e in self.seen], [{"op": "budget", "budget": 7.0}])
        self.assertEqual((self.seen[0]["type"], self.seen[0]["feature"]), ("state-change", FEATURE))
        self.assertRegex(self.seen[0]["id"], r"^sc-[0-9a-f]{32}$")
        self.assertTrue(self.started)
        self.assertEqual((self.bytes(), self.inbox()), (before, []))
        self.save(make_state(budget_usd=7.0))
        before = self.bytes()
        self.started.clear()
        code, out, err, _ = self.call(self.fdir, "init", "--budget", "none", play=self.answer(self.fdir),
                                      write_state=forbidden)
        self.assertEqual((code, out), (0, "ok\n"), err)
        self.assertEqual([e["data"] for e in self.seen], [{"op": "budget", "budget": 7.0},
                                                          {"op": "budget", "budget": None}])
        self.assertEqual(self.seen[1]["type"], "state-change")
        self.assertRegex(self.seen[1]["id"], r"^sc-[0-9a-f]{32}$")
        self.assertTrue(self.started)
        self.assertEqual((self.bytes(), self.inbox()), (before, []))
        self.started.clear()
        code, out, err, _ = self.call(self.fdir, "init", "--budget", "7", write_state=forbidden)
        self.assertEqual((code, out), (0, "ok\n"), err)
        self.assertEqual((self.inbox(), self.started, len(self.seen), self.bytes()), ([], [], 2, before))

    def test_init_budget_that_is_not_a_number_is_refused_and_changes_nothing(self):
        before = self.bytes()
        for value in ("abc", "nan", "inf", ""):
            with self.subTest(value=value):
                code, out, err, _ = self.call(self.fdir, "init", "--budget", value, write_state=forbidden)
                self.assertNotEqual(code, 0)
                self.assertIn(f"init --budget: not a number: {value!r}", err)
                self.assertEqual((self.inbox(), self.started, self.bytes()), ([], [], before))
        code, out, err, _ = self.call(self.fdir, "init", "--budget", "7", "--title", "Other", write_state=forbidden)
        self.assertEqual(code, 2)
        self.assertIn("coordinator", err)
        self.assertEqual((self.inbox(), self.started, self.bytes()), ([], [], before))


class ModelAndTickFeatureTest(Rig):
    """Model and tick features write state.json directly, as before (one case per class of command)."""

    def check(self, engine):
        self.save(make_state(engine))
        for args, key in ((("stage", "decomposition"), "stage"), (("phase", "running"), "phase"),
                          (("task", "1", "title=changed"), "tasks"), (("orchestrator", "s1", "p1"), "orchestrator"),
                          (("need", "q1", "ask?"), "needs"), (("answer", "n1", "yes"), "needs"), (("done", "n1"), "needs"),
                          (("request", "retry", '{"task":1}'), None)):
            with self.subTest(engine=engine, args=args):
                before = read_state(self.fdir)  # both files: `orchestrator` is a machine key (ADR 0076)
                code, out, err, _ = self.call(self.fdir, *args)
                if key is None:  # a refused request: the task is not failed
                    self.assertEqual(code, 2)
                    continue
                self.assertEqual((code, err), (0, ""), err)
                self.assertNotEqual(read_state(self.fdir).get(key), before.get(key))
                self.assertEqual((self.inbox(), self.started), ([], []))
        with self.subTest(engine=engine, args="request"):
            state = json.loads(self.bytes())
            state["tasks"]["1"]["stage"] = "failed"
            self.save(state)
            code, out, _, _ = self.call(self.fdir, "request", "retry", '{"task":1}')
            self.assertEqual((code, out, self.inbox(), self.started), (0, "r1\n", [], []))
            self.assertEqual(json.loads(self.bytes())["requests"][0]["id"], "r1")

    def test_a_model_feature_writes_state_json_directly(self):
        self.check("model")

    def test_a_tick_feature_writes_state_json_directly(self):
        self.check("tick")

    def test_a_feature_without_an_engine_writes_state_json_directly(self):
        self.check(None)

    def test_a_malformed_engine_value_is_not_the_coordinator(self):
        self.save(make_state("Coordinator"))
        code, out, _, _ = self.call(self.fdir, "stage", "planning")
        self.assertEqual((code, out, self.inbox(), self.started), (0, "ok\n", [], []))


class EngineRig(Rig):
    """A registered workspace `w` with a feature folder `f1`; `init` (or another command) runs in this process."""
    ci = "true"

    def setUp(self):
        super().setUp()
        self.root = self.tmp / "home" / "workspaces"
        self.fdir = self.root / "w" / "features" / "f1"
        self.fdir.mkdir(parents=True)
        use_wsroot(self, self.root)  # the workspace is registered
        self.yaml("engine: coordinator\n")
        env = {"XDG_CONFIG_HOME": str(self.tmp / "xdg")}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def yaml(self, text, commands="commands:\n  unit: make unit\n  lint: make lint\n"):
        (self.root / "w" / "flowy.yaml").write_text("repo: /x\n" + text + commands)

    def init(self, *args, play=None, cmd="init", code=0):
        wsroot = flowy_config.WSROOT
        importlib.reload(flowy_config)  # the tick warning is once per process: each call starts as a new process
        flowy_config.WSROOT = wsroot
        module = script()
        module.start_coordinator = lambda d: self.started.append(pathlib.Path(d))
        clock = FakeClock()

        def sleep(seconds):
            clock.sleep(seconds)
            if play:
                play()
        module.time = types.SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("__")})
        module.time.sleep, module.time.monotonic = sleep, clock.monotonic
        real = subprocess.run

        def fake(argv, *a, **kw):
            if argv[0] == "yq":
                return real(argv, *a, **kw)
            if list(argv[1:3]) == ["ws", "agents.second_reviewer"]:
                return subprocess.CompletedProcess(argv, 0, '{"provider": "none"}', "")
            if list(argv[1:3]) == ["ws", "tick.max_fixes"]:
                return subprocess.CompletedProcess(argv, 0, "3\n", "")
            if list(argv[1:3]) == ["ws", "tick.ci"]:
                return subprocess.CompletedProcess(argv, 0, self.ci + "\n", "")
            return subprocess.CompletedProcess(argv, 128, "", "not a repository")
        out, err, got = io.StringIO(), io.StringIO(), 0
        with mock.patch.object(module.subprocess, "run", fake), mock.patch.object(module.flowy_schedule_inputs, "IN_PROCESS", False), \
                mock.patch.dict(os.environ, {"FLOWY_STATE_WAIT": "30", "FLOWY_NOTIFY": "off", "HOME": str(self.tmp / "home")}), \
                mock.patch.object(sys, "argv", ["flowy-state", str(self.fdir), cmd, *args]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                module.main()
            except SystemExit as e:
                got = e.code if isinstance(e.code, int) else 0
        self.err, self.out = err.getvalue(), out.getvalue()
        self.assertEqual(got, code, self.err)
        if code != 0:
            return None
        return json.loads(self.bytes())


class InitEngineTest(EngineRig):
    """`init` stores the engine of the workspace when the feature starts, and nothing changes it later (AC-6)."""

    def test_each_engine_is_stored_when_the_feature_starts(self):
        warning = flowy_config.TICK_WARNING
        xdg = self.tmp / "xdg" / "flowy"
        xdg.mkdir(parents=True, exist_ok=True)
        cases = (("coordinator", "engine: coordinator\n", None, "coordinator", 0),
                 ("tick", "engine: tick\n", None, "coordinator", 1),
                 ("legacy tick", "planning:\n  runner: tick\n", None, "coordinator", 1),
                 ("global tick", "", "engine: tick\n", "coordinator", 1),
                 ("model", "engine: model\n", None, "model", 0),
                 ("unset", "", None, "coordinator", 0))
        for name, text, global_text, want, warnings in cases:
            with self.subTest(name):
                self.yaml(text)
                (xdg / "config.yaml").unlink(missing_ok=True)
                if global_text:
                    (xdg / "config.yaml").write_text(global_text)
                (self.fdir / "state.json").unlink(missing_ok=True)
                self.assertEqual(self.init("--title", "T")["engine"], want)
                self.assertEqual(self.err.count(warning), warnings, self.err)
                if warnings:
                    self.assertNotIn("planning.runner is deprecated", self.err)
        with self.subTest("an unknown value fails init"):
            self.yaml("engine: fast\n")
            (xdg / "config.yaml").unlink(missing_ok=True)
            (self.fdir / "state.json").unlink(missing_ok=True)
            self.assertIsNone(self.init("--title", "T", code=2))
            self.assertIn("invalid engine 'fast'", self.err)
            self.assertFalse((self.fdir / "state.json").exists())

    def test_a_coordinator_feature_gets_the_flow_config_of_the_tick_and_the_cap_of_the_workspace(self):
        state = self.init("--title", "T")
        block = state["coordinator"]
        self.assertEqual(block["config"], {"timeout": 3600, "max_actions": 64, "max_fixes": 3, "level": "standard",
                                           "checks": ["lint", "unit"], "reviewers": ["reviewer"]})
        self.assertEqual({k: block[k] for k in ("seen", "outbox", "timers", "seq")}, {"seen": [], "outbox": [], "timers": [], "seq": 0})
        self.assertEqual(block.get("cap"), 2)  # the workspace sets none: 2, in agterm and headless alike
        self.assertEqual(self.err, "")
        (self.fdir / "state.json").unlink()
        self.ci = "false"
        config = self.init("--title", "T")["coordinator"]["config"]
        self.assertIs(config.get("ci"), False)
        self.assertEqual({k: v for k, v in config.items() if k != "ci"}, block["config"])
        self.ci = "true"
        (self.fdir / "state.json").unlink()
        for runtime in ("harness", "agterm"):
            with self.subTest(runtime=runtime), mock.patch.dict(os.environ, {"FLOWY_RUNTIME": runtime}):
                (self.fdir / "state.json").unlink(missing_ok=True)
                self.yaml("engine: coordinator\n")
                self.assertEqual(self.init("--title", "T")["coordinator"].get("cap"), 2)
                (self.fdir / "state.json").unlink()
                self.yaml("engine: coordinator\nplanning:\n  max_parallel_tasks: 3\n")
                self.assertEqual(self.init("--title", "T")["coordinator"].get("cap"), 3)

    def test_init_rebuilds_the_coordinator_config_while_no_task_has_a_flow(self):
        import flowy_step
        before = self.init("--title", "T")["coordinator"]
        self.assertNotIn("visual", before["config"])
        self.assertEqual(self.seen, [])

        def apply(event):
            state = json.loads(self.bytes())
            new, _ = flowy_step.step(state, event, TS)
            self.save(new)

        design = "engine: coordinator\ndesign:\n  reference: {html: d.html}\n"
        self.yaml(design)
        block = self.init("--title", "T", play=self.answer(self.fdir, mutate=apply))["coordinator"]
        self.assertEqual([(e["type"], e["data"]["op"]) for e in self.seen], [("state-change", "config")])
        self.assertIs(block["config"].get("visual"), True)
        self.assertEqual(block["config"]["max_actions"], 44 + 11 + 2 * (8 + len(block["config"]["checks"])))  # + 2 * (max_fixes + 1) + 3
        self.assertEqual(block["timers"], before["timers"])
        self.assertEqual(block["seen"], before["seen"] + [self.seen[0]["id"]])
        self.assertEqual(block["seq"], before["seq"] + 1)
        self.assertEqual(len(block["outbox"]), len(before["outbox"]) + 1)
        self.assertEqual(self.err, "")
        with self.subTest("the same config again sends nothing"):
            self.init("--title", "T", play=self.answer(self.fdir, mutate=apply))
            self.assertEqual(len(self.seen), 1)
            self.assertEqual(self.out.strip(), "ok")
        with self.subTest("a task with a flow keeps the stored config"):
            state = json.loads(self.bytes())
            state["tasks"] = {"1": {"stage": "implementation", "attempt": 1, "flow": {"step": "check"}}}
            self.save(state)
            self.yaml("engine: coordinator\n")
            kept = self.init("--title", "T", play=self.answer(self.fdir, mutate=apply))
            self.assertEqual(len(self.seen), 1)
            self.assertIs(kept["coordinator"]["config"].get("visual"), True)
            self.assertEqual(self.out.strip(), "ok")
        with self.subTest("the coordinator refuses the op while a task has a flow"):
            event = {"v": "coord-1", "id": "sc-x", "type": "state-change", "feature": "f1", "ts": TS,
                     "data": {"op": "config", "config": dict(kept["coordinator"]["config"], max_actions=99)}}
            new, commands = flowy_step.step(kept, event, TS)
            outcome = next(c for c in commands if c.get("type") == "outcome")
            self.assertIs(outcome.get("ok"), False)
            self.assertIn("task 1", outcome.get("reason", ""))
            self.assertEqual(new["coordinator"]["config"], kept["coordinator"]["config"])

    def test_init_with_a_new_budget_and_a_new_config_sends_one_input(self):
        import flowy_step
        self.init("--title", "T")
        self.yaml("engine: coordinator\ndesign:\n  reference: {html: d.html}\n")

        def apply(event):
            new, _ = flowy_step.step(json.loads(self.bytes()), event, TS)
            self.save(new)

        state = self.init("--title", "T", "--budget", "7", play=self.answer(self.fdir, mutate=apply))
        self.assertEqual([e["data"]["op"] for e in self.seen], ["init"])
        self.assertEqual((state["budget_usd"], state["coordinator"]["config"].get("visual")), (7.0, True))

    def test_a_start_request_of_a_new_coordinator_feature_finds_its_flow_config(self):
        import flowy_step
        state = self.init("--title", "T")
        state["tasks"]["1"] = {"stage": "todo", "attempt": 0}
        state["plan_approval"] = {"need": "approve-plan", "answer": "reviewed r.json", "ts": TS}
        event = {"v": "coord-1", "id": "req-1", "type": "request", "feature": "f1", "ts": TS,
                 "data": {"kind": "start-task", "payload": {"task": 1}}}
        new, commands = flowy_step.step(state, event, TS)  # no ValueError "no flow config"
        self.assertEqual(new["tasks"]["1"]["stage"], "implementation")

    def test_a_start_request_waits_for_the_plan_approval_and_done_records_it(self):
        import flowy_step
        state = self.init("--title", "T")
        self.assertIs(state.get("approval_required"), True)
        state["tasks"]["1"] = {"stage": "todo", "attempt": 0}
        start = {"v": "coord-1", "id": "req-1", "type": "request", "feature": "f1", "ts": TS,
                 "data": {"kind": "start-task", "payload": {"task": 1}}}
        refused, _ = flowy_step.step(state, start, TS)
        self.assertEqual(refused["tasks"]["1"]["stage"], "todo")
        self.assertIn("plan approval not recorded", refused["requests"][0]["refused"])
        done = {"v": "coord-1", "id": "done-1", "type": "state-change", "feature": "f1", "ts": TS,
                "data": {"op": "done", "id": "plan-ok"}}
        state["needs"] = [{"id": "plan-ok", "text": "t", "answer": "Approve"}]
        approved, _ = flowy_step.step(state, done, TS)
        self.assertEqual(approved["plan_approval"]["need"], "plan-ok")
        self.assertEqual(approved["plan_approval"].get("approver"), "developer")
        approved["tasks"]["1"] = {"stage": "todo", "attempt": 0}
        start["id"] = "req-2"
        started, _ = flowy_step.step(approved, start, TS)
        self.assertEqual(started["tasks"]["1"]["stage"], "implementation")

    def test_a_coordinator_feature_whose_flow_config_cannot_be_built_fails_init(self):
        self.yaml("engine: coordinator\n", commands="")  # no check command configured
        self.assertIsNone(self.init("--title", "T", code=1))
        self.assertIn("flowy-state: init: coordinator flow config: ", self.err)
        self.assertFalse((self.fdir / "state.json").exists())
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.started, [])

    def test_a_model_feature_gets_no_coordinator_block(self):
        self.yaml("engine: model\n")
        self.assertNotIn("coordinator", self.init("--title", "T"))

    def test_a_later_change_of_the_setting_does_not_move_a_started_feature(self):
        self.assertEqual(self.init("--title", "T")["engine"], "coordinator")
        self.yaml("engine: tick\n")
        self.assertEqual(self.init("--title", "T")["engine"], "coordinator")

    def test_a_feature_outside_a_workspace_gets_no_engine(self):
        shutil.rmtree(self.root)
        self.fdir = self.tmp / "loose" / "f1"
        self.fdir.mkdir(parents=True)
        self.assertNotIn("engine", self.init("--title", "T"))


class EngineMoveTest(EngineRig):
    """`flowy-state <F> engine coordinator` moves an idle feature that is not a coordinator feature (AC-7)."""

    PLAN = ("# Plan\n\n## Tasks\n\n| # | Title | Depends | Base | Review | Branch |\n|---|---|---|---|---|---|\n"
            "| 1 | one | - | | | |\n| 2 | two | 1 | | | |\n| 3 | three | - | | | |\n| 4 | four | 2 | | | |\n\n## Notes\n")

    def setUp(self):
        super().setUp()
        self.yaml("engine: model\n")
        (self.fdir / "1_plan.md").write_text(self.PLAN)

    def stored(self, tasks, engine="tick"):
        state = make_state(engine=engine, feature="f1", tasks=tasks)
        state.pop("coordinator")
        self.save(state)
        return json.loads(self.bytes())

    def test_engine_moves_an_idle_feature_and_fills_missing_depends(self):
        before = self.stored({"1": {"stage": "merged", "attempt": 1, "runner": "tick"},
                              "2": {"stage": "todo"},
                              "3": {"stage": "closed"},
                              "4": {"stage": "todo", "depends": [1]}})
        self.init("coordinator", cmd="engine")
        self.assertEqual(self.out.strip(), "ok")
        after = json.loads(self.bytes())
        block = after.pop("coordinator")
        after.pop("updated", None)  # write_state stamps it
        before.pop("updated", None)
        self.assertEqual(block, {"seen": [], "outbox": [], "timers": [], "seq": 0, "cap": 2,
                                 "config": {"timeout": 3600, "max_actions": 64, "max_fixes": 3, "level": "standard",
                                            "checks": ["lint", "unit"], "reviewers": ["reviewer"]}})
        expected = json.loads(json.dumps(before))
        expected["engine"] = "coordinator"
        expected["tasks"]["2"]["depends"] = [1]
        self.assertEqual(after, expected)  # task 4 keeps [1]; 1 and 3 have no dependency to store
        self.assertEqual(self.inbox(), [])
        with self.subTest("a second run changes nothing"):
            kept = self.bytes()
            self.init("coordinator", cmd="engine")
            self.assertEqual(self.out.strip(), "ok")
            self.assertEqual(self.bytes(), kept)

    def test_engine_refuses_a_busy_feature_naming_the_first_other_task(self):
        claim = {"stage": "todo", "run": {"attempt": 1}}
        flow = {"stage": "todo", "flow": {"attempt": 0, "step": "check", "open": []}}
        cases = (("a task in a stage", {"1": {"stage": "merged"}, "2": {"stage": "implementation", "attempt": 1}},
                  "2", "implementation", None),
                 ("an open claim", {"1": claim, "2": {"stage": "todo"}}, "1", "claimed", None),
                 ("an open flow", {"1": flow, "2": {"stage": "todo"}}, "1", "flow check", None),
                 ("a live action", {"1": {"stage": "merged", "attempt": 1}, "2": {"stage": "todo"}}, "1",
                  "action running", "a1"),
                 ("the first of two busy tasks", {"1": {"stage": "todo"}, "2": {"stage": "blocked", "attempt": 1},
                                                  "3": {"stage": "implementation", "attempt": 1}}, "2", "blocked", None))
        for name, tasks, n, reason, alive in cases:
            with self.subTest(name):
                self.stored(tasks)
                kept = self.bytes()
                with mock.patch.object(flowy_actions, "alive", return_value=alive):
                    self.assertIsNone(self.init("coordinator", cmd="engine", code=1))
                self.assertIn(f"task {n}", self.err)
                self.assertIn(reason, self.err)
                self.assertIn(f"flowy {flowy_engine.LAST_TICK_RELEASE}", self.err)
                self.assertIn("close", self.err)
                self.assertEqual(self.bytes(), kept)
                self.assertEqual(self.inbox(), [])
        self.stored({"1": {"stage": "todo"}})
        kept = self.bytes()
        for argv in (("engine", "tick"), ("engine", "model"), ("engine",)):
            with self.subTest(argv=argv):
                self.assertIsNone(self.init(*argv[1:], cmd="engine", code=2))
                self.assertEqual(self.bytes(), kept)
        with self.subTest("the flow config cannot be built"):
            self.yaml("engine: model\n", commands="")
            self.assertIsNone(self.init("coordinator", cmd="engine", code=1))
            self.assertIn("coordinator flow config", self.err)
            self.assertEqual(self.bytes(), kept)
            self.assertEqual(self.inbox(), [])


class EngineRefusalTest(Rig):
    """`flowy tick` refuses a coordinator feature, `flowy coordinate` refuses any other."""

    def tick(self, *args):
        loader = importlib.machinery.SourceFileLoader("flowy_tick_engine_test", str(BIN / "flowy-tick"))
        module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(module)
        features = self.fdir.parent

        def fake(argv, *a, **kw):
            if list(argv[1:]) == ["ws", "features"]:
                return subprocess.CompletedProcess(argv, 0, str(features) + "\n", "")
            raise AssertionError(f"unexpected subprocess call: {argv}")
        err = io.StringIO()
        with mock.patch.object(module.subprocess, "run", fake), contextlib.redirect_stderr(err), \
                mock.patch.dict(os.environ, {}):
            code = module.main([FEATURE, *args])
        return code, err.getvalue()

    def test_tick_refuses_a_coordinator_feature_in_every_mode(self):
        self.save()
        before = self.bytes()
        for args in ((), ("--task", "1"), ("--wait",), ("--wait", "1"), ("--pr-round", "1", "--escalate"), ("--run", "1", "a")):
            with self.subTest(args=args):
                code, err = self.tick(*args)
                self.assertEqual(code, 1)
                self.assertIn("coordinator", err)
                self.assertIn("flowy coordinate", err)
                self.assertEqual(self.bytes(), before)
                self.assertFalse((self.fdir / ".run").exists())

    def coordinate(self, engine):
        self.save(make_state(engine))
        before = self.bytes()
        r = subprocess.run([sys.executable, "-I", str(BIN / "flowy-coordinator"), str(self.fdir)],
                           capture_output=True, text=True, timeout=30,
                           env=dict(os.environ, HOME=str(self.tmp / "home")))
        return r, before

    def test_coordinate_refuses_any_other_engine(self):
        for engine in ("model", "tick"):
            with self.subTest(engine=engine):
                r, before = self.coordinate(engine)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn(f"engine is {engine}", r.stderr)
                self.assertFalse((self.fdir / "coordinator.lock").exists())
                self.assertEqual(self.bytes(), before)

    def test_coordinate_refuses_a_feature_without_a_stored_engine(self):
        r, before = self.coordinate(None)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("no engine is stored", r.stderr)
        self.assertFalse((self.fdir / "coordinator.lock").exists())
        self.assertEqual(self.bytes(), before)

    def test_coordinate_accepts_a_coordinator_feature(self):
        r, _ = self.coordinate("coordinator")
        self.assertNotIn("engine is", r.stderr)
        self.assertTrue((self.fdir / "coordinator.lock").exists(), r.stderr)


class ClaimNextApprovalTest(Rig):
    def claim(self):
        module = script()
        out, err, code = io.StringIO(), io.StringIO(), 0
        with mock.patch.object(sys, "argv", ["flowy-state", str(self.fdir), "claim-next"]), \
                mock.patch.object(module.flowy_schedule_inputs, "runner", return_value="tick"), \
                mock.patch.object(module.flowy_schedule_inputs, "cap", return_value=2), \
                mock.patch.dict(os.environ, {"FLOWY_NOTIFY": "off", "PATH": os.environ.get("PATH", ""), "HOME": str(self.tmp / "home")}, clear=True), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                module.main()
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        return code, out.getvalue(), err.getvalue()

    def test_claim_refused_without_approval(self):
        state = make_state(engine="tick", approval_required=True, needs=[], requests=[],
                           tasks={"1": {"stage": "todo", "title": "one"}})
        state.pop("coordinator")
        self.save(state)
        before = self.bytes()
        code, out, err = self.claim()
        self.assertEqual(code, 1, err)
        self.assertIn("approval", err)
        self.assertEqual(out.strip(), "")
        self.assertEqual(self.bytes(), before)
        state["plan_approval"] = {"need": "approve-plan", "answer": "reviewed r.json", "ts": TS}
        self.save(state)
        code, out, err = self.claim()
        self.assertEqual(code, 0, err)
        self.assertEqual([p["task"] for p in json.loads(out)], [1])

    def test_open_review_continues_started_tasks_only(self):
        retry = {"id": "r1", "kind": "retry", "payload": {"task": 1, "attempt": 1, "stopped": True}, "status": "open"}
        state = make_state(engine="tick", approval_required=True, requests=[retry],
                           needs=[{"id": "approve-plan", "text": "approve", "since": TS}],
                           tasks={"1": {"stage": "blocked", "attempt": 1, "runner": "tick", "title": "one",
                                        "flow": {"feature": FEATURE, "task": "1", "attempt": 1, "step": "failed",
                                                 "open": [], "count": 1, "config": CONFIG}},
                                  "2": {"stage": "todo", "title": "two"}})
        state.pop("coordinator")
        state["plan_approval"] = {"need": "approve-plan", "answer": "reviewed r.json", "ts": TS}
        state["away_review"] = {"open": True, "rounds": [{"n": 1, "status": "open"}]}
        self.save(state)
        code, out, err = self.claim()
        self.assertEqual(code, 0, err)
        self.assertEqual([(p["task"], p["mode"]) for p in json.loads(out)], [(1, "continue")])
        self.assertEqual(json.loads(self.bytes())["tasks"]["2"]["stage"], "todo")


class RealScriptsTest(Rig):
    """The real flowy-state starts the real flowy-coordinator, which saves the state and writes the outcome."""

    def test_a_stage_change_goes_through_the_coordinator(self):
        state = make_state(tasks={}, needs=[], budget_usd=1.0)  # no tasks: the cost does not matter here
        state["coordinator"] = {"seen": [], "outbox": [], "timers": [], "seq": 0, "config": CONFIG}
        self.save(state)
        env = dict(os.environ, FLOWY_STATE_WAIT="25", FLOWY_NOTIFY="off", HOME=str(self.tmp / "home"))
        env.pop("FLOWY_RESULT", None)
        r = subprocess.run([sys.executable, "-I", str(BIN / "flowy-state"), str(self.fdir), "stage", "decomposition"],
                           capture_output=True, text=True, timeout=60, env=env)
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "ok\n", ""))
        saved = json.loads(self.bytes())
        self.assertEqual((saved["stage"], saved["engine"]), ("decomposition", "coordinator"))
        self.assertEqual(self.inbox(), [])
        self.assertEqual(len(list((self.fdir / "outcome").glob("sc-*.json"))), 1)

    def run_state(self, *args):
        env = dict(os.environ, FLOWY_STATE_WAIT="25", FLOWY_NOTIFY="off", HOME=str(self.tmp / "home"))
        env.pop("FLOWY_RESULT", None)
        return subprocess.run([sys.executable, "-I", str(BIN / "flowy-state"), str(self.fdir), *args],
                              capture_output=True, text=True, timeout=60, env=env)

    def test_a_new_task_is_registered_and_a_request_prints_its_id(self):
        state = make_state(tasks={}, needs=[], budget_usd=1.0)  # the read cost (5) is above 1.5 x the budget
        state["coordinator"] = {"seen": [], "outbox": [], "timers": [], "seq": 0, "config": CONFIG}
        (self.fdir / "cost").mkdir()
        (self.fdir / "cost" / "s.json").write_text(json.dumps(
            {"step": "plan", "session_id": "s", "models": {"m": {"usd": 5, "input": 1}}}))
        self.save(state)
        r = self.run_state("task", "3", "title=new one", "branch=b3")
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "ok\n", ""))
        task = json.loads(self.bytes())["tasks"]["3"]
        self.assertEqual((task["title"], task["branch"], "created" in task), ("new one", "b3", True))
        self.assertEqual(task["stage"], "todo")
        self.assertEqual(json.loads(self.bytes())["coordinator"].get("cost"), {"total": 5})  # the cost was read
        r = self.run_state("request", "revise-plan", '{"text":"more tests"}')
        self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "r2\n", ""))
        self.assertEqual([x["id"] for x in json.loads(self.bytes())["requests"]], ["r2"])


if __name__ == "__main__":
    unittest.main()
