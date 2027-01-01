"""flowy-action recover and flowy-state flow-continue (ADR 0030, 0033), run as subprocesses.

Dead launchers are made by killing a real one at a chosen point, or, where only the files matter, by claiming
an action and closing the claim. The tests synchronise on files with a bounded poll (ADR 0025)."""
import contextlib
import errno
import fcntl
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
from unittest import mock

from tests import test_flowy_action as run_tests
from tests import test_flowy_events as events
from tests import test_flowy_flow_state as flow_state
from tests.helpers import BIN, write
from tests.state_inproc import run_state

sys.path.insert(0, str(BIN))
import flowy_events  # noqa: E402
from flowy_actions import boot_id, claim, parse_result, read_small, start_time  # noqa: E402

ACTION = run_tests.ACTION

# loads bin/flowy-action, holds it at one stage: argv = <stage> <marker> <action folder> <run arguments...>
HELD = r'''
import importlib.machinery, importlib.util, pathlib, sys, time
stage, marker, folder, *argv = sys.argv[1:]
loader = importlib.machinery.SourceFileLoader("held_action", argv.pop(0))
module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(module)
real = getattr(module, "record" if stage == "recorded" else stage)

def hold():
    pathlib.Path(marker).write_text("x")
    time.sleep(60)
    sys.exit(97)

def held(*args, **kwargs):
    if stage == "go":
        end = time.monotonic() + 40
        while not (pathlib.Path(folder) / "proc.json").exists() and time.monotonic() < end:
            time.sleep(0.02)
    if stage == "recorded":
        real(*args, **kwargs)
    hold()

setattr(module, "record" if stage == "recorded" else stage, held)
sys.exit(module.main(argv))
'''

# starts the wrapper late and notes whether proc.json was there when `go` was sent:
# argv = <marker> <action folder> <bin/flowy-action> <run arguments...>
SLOW = r'''
import importlib.machinery, importlib.util, pathlib, sys
marker, folder, *argv = sys.argv[1:]
loader = importlib.machinery.SourceFileLoader("slow_action", argv.pop(0))
module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
loader.exec_module(module)
start, go = module.start_wrapper, module.go

def late(folder_, command, env, cwd):
    python, slow = sys.executable, pathlib.Path(marker + ".python")
    slow.write_text(f'#!/bin/sh\nsleep 1\nexec "{python}" "$@"\n')
    slow.chmod(0o700)
    sys.executable = str(slow)
    try:
        return start(folder_, command, env, cwd)
    finally:
        sys.executable = python

def noted(wrapper):
    pathlib.Path(marker).write_text(str((pathlib.Path(folder) / "proc.json").exists()))
    go(wrapper)

module.start_wrapper, module.go = late, noted
sys.exit(module.main(argv))
'''


def load_action():
    loader = importlib.machinery.SourceFileLoader("loaded_action", ACTION)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


# leads a group, leaves one member behind and ends when the writer of the FIFO in argv[1] closes it
ORPHAN = ("import subprocess, sys\n"
          "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'], stdin=subprocess.DEVNULL,"
          " stdout=subprocess.DEVNULL)\n"
          "open(sys.argv[1], 'rb').read()\n")


class RecoverTest(events.EventCase):
    # only modules are imported, so that their tests stay out of this one; the helpers are borrowed
    task = run_tests.flow_state.FlowStateTest.task
    flow = run_tests.flow_state.FlowStateTest.flow
    open_actions = run_tests.flow_state.FlowStateTest.open_actions
    action = run_tests.flow_state.FlowStateTest.action
    make = run_tests.flow_state.FlowStateTest.make
    step = run_tests.flow_state.FlowStateTest.step
    to_checks = run_tests.flow_state.FlowStateTest.to_checks
    to_gate = run_tests.flow_state.FlowStateTest.to_gate
    to_reviews = run_tests.flow_state.FlowStateTest.to_reviews
    logged = run_tests.flow_state.FlowStateTest.logged
    decisions = run_tests.flow_state.FlowStateTest.decisions
    action_events = run_tests.flow_state.FlowStateTest.action_events
    in_process = run_tests.flow_state.FlowStateTest.in_process

    kill_leftovers = run_tests.ActionTest.kill_leftovers
    new_task = run_tests.ActionTest.new_task
    rewrite = run_tests.ActionTest.rewrite
    adir = run_tests.ActionTest.adir
    path = run_tests.ActionTest.path
    argv = run_tests.ActionTest.argv
    spec = run_tests.ActionTest.spec
    launch = run_tests.ActionTest.launch
    finish = run_tests.ActionTest.finish
    wait_for = run_tests.ActionTest.wait_for
    record = run_tests.ActionTest.record
    rec = run_tests.ActionTest.rec
    events_of = run_tests.ActionTest.events_of
    event_of = run_tests.ActionTest.event_of
    assert_gone = run_tests.ActionTest.assert_gone

    def setUp(self):
        super().setUp()
        self.dir = self.dir.resolve()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        self.env = {k: v for k, v in self.env.items() if not k.startswith(("FLOWY_", "AGTERM"))}
        # the 5 s TERM grace is proved once, in test_flowy_action and test_flowy_action_fifo; here it only delays the KILL
        self.env.update(FLOWY_NOTIFY="off", FLOWY_STATE_LOCK_TIMEOUT="30", FLOWY_ACTION_STOP_WAIT="0.5")
        self.patch_state(github_repo=events.REPO_NAME,
                         plan_approval={"need": "approve-plan", "answer": "reviewed x", "ts": "2026-01-01T00:00:00"})
        self.agent = write(self.tmp, "agent.py", run_tests.AGENT)
        self.count = 0
        self.pgids = set()
        self.addCleanup(self.kill_leftovers)

    # helpers

    def setup_ok(self, *args):
        """A setup call of flowy-state, in this process (tests.state_inproc); flow-continue and recover stay processes."""
        r = run_state(self.dir, *args, env=self.env)
        self.assertEqual(r.returncode, 0, f"{args}: {r.stderr}")
        return r.stdout.splitlines()

    def start(self, n="1"):
        return json.loads("\n".join(self.setup_ok("flow-start", n, "--config", json.dumps(flow_state.CONFIG))))

    def decide(self, n="1"):
        out = "\n".join(self.setup_ok("decide", n))
        return json.loads(out) if out else None

    def accept(self, e):
        r = run_state(self.dir, "event", json.dumps(e, ensure_ascii=False), env=self.env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [f"ok {e['id']}"])

    def recover_process(self, *n):
        p = subprocess.Popen([ACTION, "recover", str(self.dir), *n], cwd=self.repo, env=self.env,
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)

        def stop():
            if p.poll() is None:
                p.kill()
            p.communicate()
        self.addCleanup(stop)
        return p

    def recover(self, *n, code=0):
        return self.finish(self.recover_process(*n), code=code)

    def claimed(self, n, aid):
        """Claim the action in this process; the returned claim is a live launcher until `die`."""
        held = claim(self.dir, n, aid)
        self.assertIsInstance(held, dict)
        fd = held["fd"]

        def close():
            if held.get("fd") is not None:
                os.close(fd)
                held["fd"] = None
        held["die"] = close
        self.addCleanup(close)
        return held

    def dead(self, n, aid, **files):
        """What a launcher that died leaves; `files` are result, accepted and exit."""
        held = self.claimed(n, aid)
        held["die"]()
        names = {"result": "result.json", "accepted": "accepted.json", "exit": "exit"}
        for key, text in files.items():
            (held["folder"] / names[key]).write_text(text)
        return held["folder"]

    def sleeper(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)

        def stop():
            p.kill()
            p.wait()
        self.addCleanup(stop)
        return p

    def proc_file(self, folder, pid, boot=None, started=None):
        (folder / "proc.json").write_text(json.dumps(
            {"pid": pid, "boot": boot or boot_id(), "started": started or start_time(pid)}))

    def orphan_group(self, n, aid):
        """A dead launcher whose group has members and no leader; returns the group id."""
        folder = self.dead(n, aid)
        fifo = folder / "go"
        os.mkfifo(fifo)
        leader = subprocess.Popen([sys.executable, "-c", ORPHAN, str(fifo)], stdin=subprocess.DEVNULL,
                                  start_new_session=True)
        self.pgids.add(leader.pid)
        self.proc_file(folder, leader.pid)
        opened = []

        def open_writer():  # bounded: a leader that died before opening the read end fails the test
            if leader.poll() is not None:
                self.fail(f"the leader ended ({leader.returncode}) before it opened the FIFO")
            try:
                opened.append(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
            except OSError as exc:
                if exc.errno != errno.ENXIO:
                    raise
                return False
            return True
        self.wait_for(open_writer, "the leader to open the FIFO")
        os.close(opened[0])  # the leader ends when this closes
        leader.wait(timeout=20)
        os.killpg(leader.pid, 0)  # the member is left
        return leader.pid

    def running(self, n, aid, name, *steps):
        """A real launcher whose agent has started; returns (launcher, group id)."""
        p = self.launch(n, aid, {"argv": self.argv(*steps, self.rec(name), ["hang"])})
        return p, self.record(name, p)["pgid"]

    def kill(self, p):
        p.kill()
        p.wait()

    def state_bytes(self):
        return (self.dir / "state.json").read_bytes()  # raw-state-ok

    def log_bytes(self):
        path = self.dir / "events.jsonl"
        return path.read_bytes() if path.exists() else b""

    def same_again(self, expected, *n):
        """A second run changes nothing."""
        before = self.snapshot()
        self.assertEqual(self.recover(*n), expected)
        self.assertEqual(self.snapshot(), before)

    def assert_event(self, n, aid, type_, data):
        e = self.event_of(n, aid)
        self.assertEqual((e["type"], e["data"]), (type_, data))
        self.assertEqual(e["id"], flowy_events.action_event_id(n, e["attempt"], aid))
        self.assertEqual(e["producer"]["role"], "launcher")
        return e

    def set_flow(self, n, **fields):
        self.rewrite(lambda t: t[n]["flow"].update(fields))

    def proceed(self, n="1", code=0):
        r = self.cmd("flow-continue", n)
        self.assertEqual(r.returncode, code, r.stdout + r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        return r

    def assert_continued(self, n, before, actions):
        """`before` with a new attempt, new ids for its open actions and fresh limits."""
        attempt = self.task(n)["attempt"]
        event = flowy_events.action_event_id(n, attempt, "continue")
        opened = [dict(a, id=f"{event}.{i}", status="pending") for i, a in enumerate(before["open"])]
        self.assertEqual(actions, opened)
        flow = self.flow(n)
        expected = dict(before, attempt=attempt, open=opened, count=len(opened), fixes=0, round=0,
                        retries={})
        expected.pop("validation", None)
        self.assertEqual({k: v for k, v in flow.items() if k not in ("config", "last", "before")},
                         {k: v for k, v in expected.items() if k not in ("config", "last", "before")})
        self.assertEqual(flow["config"], flow_state.CONFIG)
        self.assertEqual(flow["last"]["event"], event)
        self.assertEqual(flow["last"]["actions"], [a["id"] for a in opened])
        self.assertEqual(len(self.decisions(event)), 1)

    def continue_stopped(self, n="1"):
        """Continue a stopped task; returns the flow as it was before the decision that stopped it."""
        stored = self.flow(n)
        self.assertIn(stored["step"], ("blocked", "failed"))
        before, attempt = stored["before"], self.task(n)["attempt"]
        actions = json.loads(self.proceed(n).stdout)
        self.assertEqual(self.task(n)["attempt"], attempt + 1)
        self.assert_continued(n, before, actions)
        return before

    # AC-12

    def test_recover_table(self):
        names = ("open", "live", "valid", "accepted", "invalid", "exit", "none", "twice")
        aids = {str(i): self.new_task(str(i)) for i, _ in enumerate(names, 1)}
        n = {name: str(i) for i, name in enumerate(names, 1)}
        aid = {name: aids[n[name]] for name in names}
        res = run_tests.result
        live = self.claimed(n["live"], aid["live"])
        self.dead(n["valid"], aid["valid"], result=res("branch-ready", {"note": "v"}))
        self.dead(n["accepted"], aid["accepted"], accepted=res("branch-ready", {"note": "first"}),
                  result=res("branch-ready", {"note": "later"}))
        self.dead(n["invalid"], aid["invalid"], result=res("tests-written"))
        self.dead(n["exit"], aid["exit"], exit="4\n")
        self.dead(n["none"], aid["none"])
        self.dead(n["twice"], aid["twice"], exit="4\n")

        with self.subTest("open without a claim"):
            line = [f"LAUNCH {n['open']} {aid['open']}"]
            self.assertEqual(self.recover(n["open"]), line)
            self.same_again(line, n["open"])
            self.assertEqual(self.events_of(n["open"]), [])
        with self.subTest("live launcher"):
            before = self.snapshot()
            self.assertEqual(self.recover(n["live"]), [])
            self.assertEqual(self.recover(n["live"]), [])
            self.assertEqual(self.snapshot(), before)
            self.assertEqual(self.events_of(n["live"]), [])
        live["die"]()
        cases = {"valid": ("branch-ready", {"note": "v"}),
                 "accepted": ("branch-ready", {"note": "first"}),
                 "invalid": ("agent-exited", {"code": -1, "recovered": True,
                                              "rejected": "type: tests-written is not allowed for branch"}),
                 "exit": ("agent-exited", {"code": 4, "recovered": True}),
                 "none": ("agent-exited", {"code": -1, "recovered": True})}
        for name, (type_, data) in cases.items():
            with self.subTest(name):
                lines = self.recover(n[name])
                e = self.assert_event(n[name], aid[name], type_, data)
                self.assertEqual(lines, [f"RECORDED {e['id']} {type_}"])
                self.same_again([], n[name])
        with self.subTest("two at once"):
            both = [self.recover_process(n["twice"]) for _ in range(2)]
            lines = self.finish(both[0]) + self.finish(both[1])
            e = self.assert_event(n["twice"], aid["twice"], "agent-exited", {"code": 4, "recovered": True})
            self.assertTrue(lines)
            self.assertEqual(set(lines), {f"RECORDED {e['id']} agent-exited"})
            self.same_again([], n["twice"])

    def test_foreign_pid(self):
        other = self.sleeper()
        for n, forged in (("1", {"started": "another start"}), ("2", {"boot": "another-boot"})):
            with self.subTest(forged):
                aid = self.new_task(n)
                self.proc_file(self.dead(n, aid), other.pid, **forged)
                lines = self.recover(n)
                e = self.assert_event(n, aid, "agent-exited", {"code": -1, "recovered": True})
                self.assertEqual(lines, [f"RECORDED {e['id']} agent-exited"])
                self.assertIsNone(other.poll(), "an unrelated process was signalled")
                self.same_again([], n)

    def test_leaderless_group(self):
        aid = self.new_task("1")
        p, pgid = self.running("1", aid, "a", ["ignore-term"])
        agent = json.loads(self.path("record-a.json").read_text())["pid"]
        os.kill(pgid, signal.SIGSTOP)  # so that it cannot react to the launcher's death
        self.kill(p)
        os.kill(pgid, signal.SIGKILL)
        self.wait_for(lambda: not run_tests.alive(pgid), "the wrapper to be reaped")
        before = self.snapshot()
        for _ in range(2):
            self.assertEqual(self.recover("1", code=1), [f"UNPROVEN 1 {aid} pgid={pgid}"])
        self.assertTrue(run_tests.alive(agent), "a leaderless group was signalled")
        self.assertEqual(self.snapshot(), before)
        os.killpg(pgid, signal.SIGKILL)
        self.assert_gone(pgid)
        lines = self.recover("1")
        e = self.assert_event("1", aid, "agent-exited", {"code": -1, "recovered": True})
        self.assertEqual(lines, [f"RECORDED {e['id']} agent-exited"])

    # AC-13

    def test_kill_points(self):
        stages = {"claim": "prepare", "before go": "go", "running": None, "result": "record",
                  "recorded": "recorded"}
        held = write(self.tmp, "held.py", HELD)
        cases = {}
        for i, (name, stage) in enumerate(stages.items(), 1):
            n = str(i)
            aid = self.new_task(n)
            starts, marker = self.path(f"starts-{i}"), self.path(f"marker-{i}")
            steps = [["append", starts]]
            steps += [self.rec(f"k{i}"), ["hang"]] if stage is None else [["result",
                                                                           run_tests.result("branch-ready")]]
            fields = {"argv": self.argv(*steps)}
            if stage is None:
                p = self.launch(n, aid, fields)
            else:
                p = subprocess.Popen(
                    [sys.executable, str(held), stage, str(marker), str(self.adir(n, aid)), ACTION, "run",
                     str(self.dir), n, aid, "--spec", str(self.spec(fields))],
                    cwd=self.repo, env=self.env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL, start_new_session=True)
                self.addCleanup(self.kill, p)
            cases[name] = (n, aid, p, stage, starts, marker)
        groups = {}
        for name, (n, aid, p, stage, starts, marker) in cases.items():
            if stage is None:
                groups[name] = self.record(f"k{n}", p)["pgid"]
            else:
                self.wait_for(marker.exists, f"the launcher to reach {name}")
            self.kill(p)
            proc = self.adir(n, aid) / "proc.json"
            if proc.exists():
                groups[name] = json.loads(proc.read_text())["pid"]
                self.pgids.add(groups[name])
        self.assertEqual(set(groups), set(cases) - {"claim"})
        self.assertEqual(len(self.events_of("5")), 1)  # recorded before the kill
        for name, (n, *_rest) in cases.items():
            if name != "recorded":
                self.assertEqual(self.events_of(n), [], name)

        self.recover()
        for name, (n, aid, _p, _stage, starts, _marker) in cases.items():
            with self.subTest(name):
                e = self.event_of(n, aid)
                if name in ("result", "recorded"):
                    self.assertEqual((e["type"], e["data"]), ("branch-ready", {}))
                else:
                    self.assertEqual(e["type"], "agent-exited")
                    self.assertIs(e["data"]["recovered"], True)
                if name in groups:
                    self.assertFalse(run_tests.alive_group(groups[name]), "a process is left")
                count = len(starts.read_text().splitlines()) if starts.exists() else 0
                self.assertEqual(count, 0 if name in ("claim", "before go") else 1)
        self.same_again([])

    def test_go_only_after_proc_record(self):
        aid = self.new_task("1")
        slow, marker = write(self.tmp, "slow.py", SLOW), self.path("marker")
        fields = {"argv": self.argv(["result", run_tests.result("branch-ready")])}
        r = subprocess.run([sys.executable, str(slow), str(marker), str(self.adir("1", aid)), ACTION, "run",
                            str(self.dir), "1", aid, "--spec", str(self.spec(fields))],
                           cwd=self.repo, env=self.env, stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=40)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(marker.read_text(), "True")
        self.assert_event("1", aid, "branch-ready", {})

    def test_no_kill_of_a_group_that_became_unproven(self):
        module = load_action()
        with mock.patch.object(module, "STOP_WAIT", 0), \
                mock.patch.object(module, "group_state", return_value="unproven"), \
                mock.patch.object(module, "signal_group") as signalled:
            module.stop_orphan(self.tmp, 12345)
        self.assertEqual(signalled.call_args_list, [mock.call(12345, signal.SIGTERM)])

    def test_accepted_snapshot_is_compact_utf8(self):
        aid = self.new_task("1")
        data = {"note": "\u6f22" * 1500, "more": "\u5b57" * 1500}
        module, held = load_action(), self.claimed("1", aid)
        (held["folder"] / "result.json").write_text(
            json.dumps({"type": "branch-ready", "data": data}, ensure_ascii=False), encoding="utf-8")
        result = module.Result(self.dir, "1", held)
        with mock.patch.dict(os.environ, self.env, clear=True):
            result.poll()
        self.assertEqual(result.accepted, {"type": "branch-ready", "data": data})
        self.assertEqual(parse_result(read_small(held["folder"] / "accepted.json"))[0], result.accepted)

    def test_recover_result_check_lock_busy(self):
        aid = self.new_task("1")
        self.dead("1", aid, result=run_tests.result("branch-ready"))
        module = load_action()
        real = module.state_event

        def busy(*args):
            with run_tests.state_lock(self.dir):
                return real(*args)

        out, err = io.StringIO(), io.StringIO()
        with mock.patch.dict(os.environ, dict(self.env, FLOWY_STATE_LOCK_TIMEOUT="1"), clear=True), \
                mock.patch.object(module, "state_event", busy), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = module.main(["recover", str(self.dir), "1"])
        self.assertEqual(code, 1, out.getvalue() + err.getvalue())
        self.assertIn("lock busy", err.getvalue())
        self.assertEqual(self.events_of("1"), [])
        lines = self.recover("1")
        e = self.assert_event("1", aid, "branch-ready", {})
        self.assertEqual(lines, [f"RECORDED {e['id']} branch-ready"])

    def test_recover_stops_a_process_with_a_logged_event(self):
        aid = self.new_task("1")
        p, pgid = self.running("1", aid, "a")
        os.kill(pgid, signal.SIGSTOP)
        self.kill(p)
        self.accept(self.make("branch-ready", aid))
        self.assertEqual(self.recover("1"), ["STOPPED"])
        self.assertFalse(run_tests.alive_group(pgid))
        self.assertEqual(len(self.events_of("1")), 1)

    def test_lock_not_inherited(self):
        aid = self.new_task("1")
        p, pgid = self.running("1", aid, "a", ["ignore-term"])
        self.kill(p)
        with open(self.adir("1", aid) / "claim.json") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises while a child holds it
        self.wait_for(lambda: not run_tests.alive_group(pgid), "the group to end without recover")

    # AC-14

    def test_recover_closed_actions(self):
        names = ("blocked", "attempt", "closed")
        aids, groups = {}, {}
        for i, name in enumerate(names, 1):
            n = str(i)
            aids[n] = self.new_task(n)
            p, groups[n] = self.running(n, aids[n], name)
            os.kill(groups[n], signal.SIGSTOP)
            self.kill(p)
        self.set_flow("1", step="blocked", open=[])
        self.ok("attempt", "2")
        self.patch_task("3", stage="closed")
        for n, pgid in groups.items():
            self.assertTrue(run_tests.alive_group(pgid), n)
        before = self.state_bytes(), self.log_bytes()
        running = {n: self.recover_process(n) for n in groups}
        for n, p in running.items():
            with self.subTest(names[int(n) - 1]):
                lines = self.finish(p)
                self.assertEqual(lines, ["STOPPED"])
                self.assertFalse(run_tests.alive_group(groups[n]))
                self.assertEqual(self.events_of(n), [])
        self.assertEqual(self.recover(), [])
        self.assertEqual((self.state_bytes(), self.log_bytes()), before)

    # AC-15

    def test_continue(self):
        self.new_task("1")
        finding = {"id": "F1", "severity": "major"}
        self.set_flow("1", step="implement", count=7, fixes=2, round=1, retries={"implement": 1},
                      findings=[finding], unresolved=[finding], failures=["lint"], reviewed=True,
                      pr="https://github.com/o/r/pull/1",
                      open=[{"kind": "implement", "id": "x.0", "status": "pending", "timeout": 30}],
                      last={"event": "old-event", "step": "implement", "actions": ["x.0"]})
        before, attempt = self.flow(), self.task()["attempt"]
        self.assertEqual(self.decisions("old-event"), [])
        module = flow_state.load_state_script()
        with mock.patch.object(module, "write_state", wraps=module.write_state) as writes:
            actions = json.loads(self.in_process(module, "flow-continue", "1"))
        self.assertEqual(writes.call_count, 1)
        self.assertEqual(self.task()["attempt"], attempt + 1)
        self.assertEqual([a["kind"] for a in actions], ["implement"])
        self.assert_continued("1", before, actions)
        self.assertEqual(len(self.decisions("old-event")), 1)

    def test_continue_from_stop(self):
        with self.subTest("a: decider says fail, a check sibling is open"):
            self.patch_task("1", stage="implementation", branch=events.BRANCH, attempt=1)
            self.to_checks("1")
            lint = self.action("check", "1", "lint")
            self.step("question", lint, {"k": 1, "text": "q"}, n="1")
            self.step("decided", self.action("decider", "1"), {"decision": "fail"}, n="1")
            self.assertEqual(self.flow("1")["step"], "failed")
            before = self.continue_stopped("1")
            self.assertEqual(before["step"], "decider")
            self.assertEqual(sorted(a["kind"] for a in self.open_actions("1")), ["check", "decider"])
            self.assertEqual(self.flow("1")["continuation"]["id"], lint)
            self.assertEqual(self.flow("1")["question"], "question")

        with self.subTest("b: blocked from waiting with a reviewer open"):
            self.patch_task("2", stage="implementation", branch=events.BRANCH, attempt=1)
            self.to_reviews("2")
            first, second = (self.action("review", "2", name) for name in ("a", "b"))
            self.step("question", first, {"k": 1, "text": "q"}, n="2")
            self.step("decided", self.action("decider", "2"), {"decision": "ask"}, n="2")
            self.step("blocked", second, {"text": "x", "cause": "scope"}, n="2")
            self.assertEqual(self.flow("2")["step"], "blocked")
            before = self.continue_stopped("2")
            self.assertEqual(before["step"], "waiting")
            self.assertEqual(self.flow("2")["continuation"]["id"], first)
            self.assertEqual(self.step("review-done", self.action("review", "2", "b"), {"findings": []},
                                       n="2"), [])
            self.assertEqual(self.flow("2")["step"], "waiting")  # no ship before reviewer a reported
            actions = self.step("answered", first, {"answer": "go"}, n="2")
            self.assertEqual([(a["kind"], a["name"]) for a in actions], [("review", "a")])
            actions = self.step("review-done", actions[0]["id"], {"findings": []}, n="2")
            self.assertEqual([a["kind"] for a in actions], ["ship"])

        with self.subTest("c: the answer hits the action limit"):
            aid = self.new_task("3")
            self.step("question", aid, {"k": 1, "text": "q"}, n="3")
            self.step("decided", self.action("decider", "3"), {"decision": "ask"}, n="3")
            self.set_flow("3", count=flow_state.CONFIG["max_actions"])
            self.step("answered", aid, {"answer": "go"}, n="3")
            self.assertEqual((self.flow("3")["step"], self.flow("3")["reason"]), ("blocked", "action limit"))
            before = self.continue_stopped("3")
            self.assertEqual((before["step"], self.open_actions("3")), ("waiting", []))
            actions = self.step("answered", aid, {"answer": "go"}, n="3")
            self.assertEqual([a["kind"] for a in actions], ["branch"])

        with self.subTest("d: a queued sibling question"):
            self.patch_task("4", stage="implementation", branch=events.BRANCH, attempt=1)
            self.to_checks("4")
            lint, unit = (self.action("check", "4", name) for name in ("lint", "unit"))
            self.step("question", lint, {"k": 1, "text": "q1"}, n="4")
            self.step("question", unit, {"k": 1, "text": "q2"}, n="4")
            queued = self.flow("4")["queued"]
            self.assertEqual(len(queued), 1)
            self.step("decided", self.action("decider", "4"), {"decision": "fail"}, n="4")
            self.continue_stopped("4")
            self.assertEqual(self.flow("4")["queued"], queued)
            self.assertEqual(self.flow("4")["continuation"]["id"], lint)

    def test_continue_refusals(self):
        names = ("live", "unproven", "claimed", "logged", "done", "closed", "merged", "released",
                 "merged no flow", "no flow", "inactive")
        n = {name: str(i) for i, name in enumerate(names, 1)}
        aids = {name: self.new_task(n[name]) for name in names if name not in ("no flow", "merged no flow")}
        self.patch_task(n["no flow"], stage="implementation", branch=events.BRANCH, attempt=1)
        self.patch_task(n["merged no flow"], stage="merged", branch=events.BRANCH, attempt=1)
        self.claimed(n["live"], aids["live"])
        self.orphan_group(n["unproven"], aids["unproven"])
        self.dead(n["claimed"], aids["claimed"])
        self.accept(self.make("branch-ready", aids["logged"], n=n["logged"]))
        self.set_flow(n["done"], step="done", open=[])
        self.patch_task(n["closed"], stage="closed")
        self.patch_task(n["merged"], stage="merged")
        self.patch_task(n["released"], stage="released")
        self.ok("attempt", n["inactive"])
        reasons = {"live": aids["live"], "unproven": aids["unproven"], "claimed": "run recover and decide first",
                   "logged": "run recover and decide first", "done": "done",
                   "closed": f"task {n['closed']} is closed", "merged": f"task {n['merged']} is merged",
                   "released": f"task {n['released']} is released",
                   "merged no flow": f"task {n['merged no flow']} is merged",
                   "no flow": "has no active flow", "inactive": "has no active flow"}
        for name in names:
            with self.subTest(name):
                before = self.state_bytes()
                r = self.proceed(n[name], code=1)
                self.assertRegex(r.stderr, r"^flowy-state: flow-continue: ")
                self.assertIn(reasons[name], r.stderr)
                self.assertEqual(r.stdout, "")
                self.assertEqual(self.state_bytes(), before)

    def test_start_refused_while_alive(self):
        def refused(n, aid):
            self.ok("attempt", n)
            before = self.state_bytes()
            r = self.cmd("flow-start", n, "--config", json.dumps(flow_state.CONFIG))
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn(aid, r.stderr)
            self.assertEqual(self.state_bytes(), before)

        with self.subTest("stopped launcher"):
            aid = self.new_task("1")
            p, _pgid = self.running("1", aid, "a")
            os.kill(p.pid, signal.SIGSTOP)
            refused("1", aid)
        with self.subTest("unproven group"):
            aid = self.new_task("2")
            pgid = self.orphan_group("2", aid)
            refused("2", aid)
            os.killpg(pgid, signal.SIGKILL)
            self.assert_gone(pgid)
            self.assertEqual([a["kind"] for a in self.start("2")], ["branch"])

    # AC-16

    def test_late_event_after_continue(self):
        with self.subTest("sent after the continue"):
            aid = self.new_task("1")
            late = self.make("branch-ready", aid)
            self.proceed("1")
            before = self.snapshot()
            r = self.send(late)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertEqual(self.snapshot(), before)
        with self.subTest("logged before, decided after a new start"):
            aid = self.new_task("2")
            late = self.make("branch-ready", aid, n="2")
            self.accept(late)
            self.ok("attempt", "2")
            self.start("2")
            flow = self.flow("2")
            self.assertEqual(self.decide("2"), [])
            for key in ("step", "open", "count"):
                self.assertEqual(self.flow("2")[key], flow[key], key)
            [line] = self.decisions(late["id"])
            self.assertTrue(line["refused"])

    # AC-18

    def test_continue_lock_busy(self):
        self.new_task("1")
        before = self.snapshot()
        self.env["FLOWY_STATE_LOCK_TIMEOUT"] = "1"
        with run_tests.state_lock(self.dir):
            r = self.proceed("1", code=2)
        self.assertIn("lock busy", r.stderr)
        self.assertEqual(self.snapshot(), before)


if __name__ == "__main__":
    import unittest
    unittest.main()
