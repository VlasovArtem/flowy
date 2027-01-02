"""flowy-state claim-next / claim-refuse and the requests around them (ADR 0040, task 2 of event-driven-coordinator-5).

The command runs from a copy of bin/ whose `flowy` is a fake that answers `runtime` and `ws planning.*` from
<root>/cfg/<workspace>.json and logs every call (with FLOWY_WS) to <root>/calls.log. The write counts come from
running `main` in process with `write_state` spied on.
"""
import contextlib
import copy
import fcntl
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
import unittest
from unittest import mock

from tests.helpers import BIN, ROOT
from tests.state_helper import read_state, write_state

sys.path.insert(0, str(BIN))
import flowy_actions  # noqa: E402
import flowy_events  # noqa: E402

FAKE_FLOWY = r'''#!{python}
import json, os, pathlib, sys, time
root = pathlib.Path({root!r})
ws = os.environ.get("FLOWY_WS", "")
with open(root / "calls.log", "a") as f:
    f.write(ws + " " + " ".join(sys.argv[1:]) + "\n")
path = root / "cfg" / (ws + ".json")
if not path.exists():
    sys.exit("fake flowy: no workspace " + repr(ws))
cfg = json.loads(path.read_text())
if cfg.get("gate"):  # block until the test releases this call (its number in calls.log)
    gate = root / ("release-" + str(len((root / "calls.log").read_text().splitlines())))
    deadline = time.time() + 30
    while not gate.exists() and time.time() < deadline:
        time.sleep(0.01)
args = sys.argv[1:]
if args == ["runtime"]:
    if cfg.get("runtime") == "fail":
        sys.exit("fake flowy: runtime failed")
    print(cfg.get("runtime", "agterm"))
elif len(args) == 2 and args[0] == "ws":
    value = cfg.get(args[1])
    if value is None:
        sys.stderr.write(args[1] + " not set in flowy.yaml\n")
        sys.exit(1)
    print(value)
else:
    sys.exit("fake flowy: unexpected " + " ".join(args))
'''

FAKE_AGTERMCTL = '''#!/bin/sh
echo "$@" >> "{log}"
echo '{{"result": {{}}}}'
'''

CONFIG = {"timeout": 30, "max_actions": 50, "checks": ["lint", "unit"], "reviewers": ["a", "b"]}


def load_state_script():
    loader = importlib.machinery.SourceFileLoader("flowy_state_claim_script", str(BIN / "flowy-state"))
    spec = importlib.util.spec_from_loader("flowy_state_claim_script", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def todo(**extra):
    return {"stage": "todo", **extra}


class ClaimTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        shutil.copytree(BIN, self.root / "bin", ignore=shutil.ignore_patterns("__pycache__"))
        (self.root / "tui").symlink_to(ROOT / "tui")
        fake = self.root / "bin" / "flowy"
        fake.unlink()
        fake.write_text(FAKE_FLOWY.format(python=sys.executable, root=str(self.root)))
        fake.chmod(0o755)
        (self.root / "cfg").mkdir()
        self.cwd = self.root / "elsewhere"
        self.cwd.mkdir()
        self.env = {k: v for k, v in os.environ.items()
                    if k not in ("FLOWY_WS", "FLOWY_RESULT", "AGTERM_ENABLED", "AGTERM_SOCKET")}
        self.env.update(FLOWY_NOTIFY="off", FLOWY_STATE_LOCK_TIMEOUT="30", FLOWY_CONFIG_PROCESS="1")  # its `flowy` is a fake
        self.script = str(self.root / "bin" / "flowy-state")
        (self.root / "home").mkdir()
        self.env["HOME"] = str(self.root / "home")
        patcher = mock.patch.dict(os.environ, {"HOME": self.env["HOME"]})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.config(runner="tick", cap=2)
        self.dir = self.feature(tasks={})

    # helpers

    def config(self, ws="ws", **cfg):
        """The fake flowy's answers for a workspace: runner, cap, runtime, gate."""
        keys = {"runner": "engine", "cap": "planning.max_parallel_tasks"}
        answers = {keys.get(k, k): v for k, v in cfg.items() if v is not None}
        (self.root / "cfg" / f"{ws}.json").write_text(json.dumps(answers))

    def feature(self, ws="ws", tasks=None, requests=(), stage="in-progress", needs=(), engine="tick"):
        fdir = self.root / "workspaces" / ws / "features" / "feat"  # workspaces/<ws>/flowy.yaml registers it (ADR 0071)
        fdir.mkdir(parents=True, exist_ok=True)
        (fdir.parent.parent / "flowy.yaml").write_text("repo: /nowhere\n")
        st = {"feature": "feat", "title": "Feat", "stage": stage, "needs": list(needs), "requests": list(requests),
              "tasks": tasks or {}, "engine": engine}  # the stored engine decides (ADR 0080)
        write_state(fdir, st)
        return fdir

    def put(self, **fields):
        st = self.state()
        st.update(fields)
        write_state(self.dir, st)

    def state(self, fdir=None):
        return read_state((fdir or self.dir))

    def raw(self, fdir=None):
        return ((fdir or self.dir) / "state.json").read_bytes()  # raw-state-ok

    def cs(self, *args, fdir=None, env=None, **extra):
        return subprocess.run([self.script, str(fdir or self.dir), *args], cwd=self.cwd,
                              env={**self.env, **(env or {}), **extra}, capture_output=True, text=True, timeout=60)

    def ok(self, *args, **kw):
        r = self.cs(*args, **kw)
        self.assertEqual(r.returncode, 0, f"{args}: {r.stderr}")
        return r.stdout

    def inproc(self, *args, runner="tick", cap=2, now=None):
        """main() in this process with config faked: (exit code, stdout, stderr, number of state writes).
        `now` fixes the script's clock, so a test sees a rewritten timestamp without sleeping."""
        mod = load_state_script()
        writes = []
        real = mod.write_state

        def spy(fdir, st):
            writes.append(copy.deepcopy(st))
            return real(fdir, st)

        out, err = io.StringIO(), io.StringIO()
        code = 0
        with mock.patch.object(sys, "argv", ["flowy-state", str(self.dir), *args]), \
                mock.patch.object(mod, "write_state", spy), \
                mock.patch.object(mod.flowy_schedule_inputs, "runner", return_value=runner), \
                mock.patch.object(mod.flowy_schedule_inputs, "cap", return_value=cap), \
                mock.patch.object(mod, "now", **({"return_value": now} if now else {"wraps": mod.now})), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                mod.main()
            except SystemExit as e:
                code = e.code or 0
        return code, out.getvalue(), err.getvalue(), len(writes)

    def wait_calls(self, count):
        """Bounded polling until `flowy` ran `count` times (ADR 0025: no fixed sleeps)."""
        deadline = time.time() + 30
        while len(self.calls()) < count and time.time() < deadline:
            time.sleep(0.01)
        self.assertGreaterEqual(len(self.calls()), count, self.calls())

    def calls(self):
        log = self.root / "calls.log"
        return log.read_text().splitlines() if log.exists() else []

    def fast(self, *args, **kw):
        """A command that only reads the state and a faked config, run in this process (no CLI start-up): stdout.
        The CLI wiring, the lock, the environment and the exit codes stay with `ok` and `cs` (ADR 0025)."""
        code, out, err, _ = self.inproc(*args, **kw)
        self.assertEqual(code, 0, f"{args}: {err}")
        return out

    def request(self, kind, payload, **kw):
        return self.fast("request", kind, json.dumps(payload), **kw).strip()

    # tests

    def test_claim_written_once(self):
        self.put(tasks={"1": todo(), "2": todo(), "3": todo()})
        code, out, err, writes = self.inproc("claim-next")
        self.assertEqual(code, 0, err)
        picks = json.loads(out)
        self.assertEqual([p["task"] for p in picks], [1, 2])
        self.assertTrue(all(p["mode"] == "start" and p["attempt"] == 1 for p in picks), picks)
        self.assertEqual(writes, 1)
        tasks = self.state()["tasks"]
        for n in ("1", "2"):
            self.assertEqual(set(tasks[n]["run"]), {"attempt", "started"}, tasks[n])
            self.assertEqual(tasks[n]["run"]["attempt"], 1)
            self.assertTrue(tasks[n]["run"]["started"])
        self.assertNotIn("run", tasks["3"])

    def test_claim_moves_feature_to_in_progress_on_a_request(self):
        self.put(stage="planning", tasks={"1": todo()}, requests=[
            {"id": "r1", "kind": "start-task", "payload": {"task": 1}, "status": "open"}])
        picks = json.loads(self.fast("claim-next"))
        self.assertEqual([(p["task"], p["request"]) for p in picks], [(1, "r1")])
        st = self.state()
        self.assertEqual(st["stage"], "in-progress")
        self.assertEqual(st["tasks"]["1"]["run"]["request"], "r1")

    def test_request_records_seen(self):
        flow = lambda attempt, step: {"attempt": attempt, "step": step, "open": [], "count": 0}  # noqa: E731
        self.put(tasks={"1": todo(runner="model"),
                        "2": {"stage": "implementation", "runner": "model", "attempt": 1, "flow": flow(1, "run")},
                        "3": {"stage": "blocked", "runner": "model", "attempt": 2, "flow": flow(2, "blocked")},
                        "4": todo(runner="model")})
        self.assertEqual(self.request("start-task", {"task": 1}), "r1")
        self.assertEqual(self.request("start-task", {"task": 2}), "r2")
        self.assertEqual(self.request("start-task", {"task": 3}), "r3")
        self.assertEqual(self.request("retry", {"task": 3}), "r4")
        self.assertEqual(self.request("start-task", {"task": 4, "seen": {"attempt": 9, "stopped": True}}), "r5")
        seen = {r["id"]: r["payload"] for r in self.state()["requests"]}
        self.assertEqual(seen["r1"], {"task": 1, "seen": {"attempt": 0, "stopped": False}})
        self.assertEqual(seen["r2"], {"task": 2, "seen": {"attempt": 1, "stopped": False}})
        self.assertEqual(seen["r3"], {"task": 3, "seen": {"attempt": 2, "stopped": True}})
        self.assertEqual(seen["r4"], {"task": 3, "seen": {"attempt": 2, "stopped": True}})
        self.assertEqual(seen["r5"], {"task": 4, "seen": {"attempt": 0, "stopped": False}})  # the forged one is replaced

    def test_refused_request_written(self):
        done = {"attempt": 1, "step": "done", "open": [], "count": 0}
        stopped = {"attempt": 1, "step": "failed", "open": [], "count": 0}
        self.put(tasks={"1": {"stage": "failed", "runner": "tick", "attempt": 1, "flow": done},
                        "2": {"stage": "failed", "runner": "tick", "attempt": 1, "flow": stopped,
                              "note": "PR #7 closed unmerged"}})
        self.put(requests=[  # a tick task's request is refused now, so it is written as an old one
            {"id": f"r{n}", "kind": "retry", "status": "open", "since": "2026-12-21T10:00:00",
             "payload": {"task": n, "seen": {"attempt": 1, "stopped": True}}} for n in (1, 2)])
        self.assertEqual(json.loads(self.fast("claim-next")), [])
        st = self.state()
        reqs = {r["id"]: r for r in st["requests"]}
        self.assertEqual(reqs["r1"]["status"], "done")
        self.assertEqual(reqs["r1"]["reason"], "the flow is done")
        self.assertEqual(st["tasks"]["1"]["note"], "start refused: the flow is done")
        self.assertEqual(reqs["r2"]["status"], "done")
        self.assertEqual(reqs["r2"]["reason"], "PR #7 closed unmerged")
        self.assertEqual(st["tasks"]["2"]["note"], "PR #7 closed unmerged")  # the note of sync stays
        self.assertNotIn("run", st["tasks"]["1"])

    def test_two_processes_claim_once(self):
        self.put(tasks={"1": todo(), "2": todo(), "3": todo()})
        with open(self.dir / ".state.lock", "a") as hold:
            fcntl.flock(hold, fcntl.LOCK_EX)
            procs = [subprocess.Popen([self.script, str(self.dir), "claim-next"], cwd=self.cwd, env=self.env,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(2)]
            self.wait_calls(4)  # both read the state and the config, and wait for the lock
            flow = {"attempt": 1, "step": "run", "open": [], "count": 0}  # what a pass that ran first left behind
            tasks = self.state()["tasks"]
            tasks["3"] = {"stage": "implementation", "runner": "tick", "attempt": 1, "flow": flow}
            self.put(tasks=tasks)
            fcntl.flock(hold, fcntl.LOCK_UN)
        results = [p.communicate(timeout=60) + (p.returncode,) for p in procs]
        for out, err, code in results:
            self.assertEqual(code, 0, err)
        claimed = {n for n, t in self.state()["tasks"].items() if "run" in t}
        self.assertEqual(claimed, {"1"}, self.state()["tasks"])  # one slot was left: planned on the locked state
        for out, _, _ in results:
            self.assertEqual([p["task"] for p in json.loads(out)], [1])  # the second prints the open claim

    def test_start_closes_request_in_one_write(self):
        reqs = [{"id": "r1", "kind": "start-task", "payload": {"task": 1}, "status": "open", "waiting": "queued"},
                {"id": "r2", "kind": "start-task", "payload": {"task": 1}, "status": "open"},
                {"id": "r3", "kind": "add-task", "payload": {"title": "t", "what": "w", "depends_on": []},
                 "status": "open"},
                {"id": "r4", "kind": "start-task", "payload": {"task": 2}, "status": "open"}]
        self.put(tasks={"1": todo(run={"attempt": 1, "started": "2026-12-21T10:00:00", "request": "r1"}),
                        "2": todo()}, requests=reqs)
        code, out, err, writes = self.inproc("flow-start", "1", "--config", json.dumps(CONFIG))
        self.assertEqual(code, 0, err)
        self.assertEqual(writes, 1)
        st = self.state()
        self.assertEqual(st["tasks"]["1"]["attempt"], 1)
        self.assertEqual({r["id"]: r["status"] for r in st["requests"]},
                         {"r1": "done", "r2": "done", "r3": "open", "r4": "open"})
        self.assertEqual(st["tasks"]["1"]["run"]["attempt"], 1)  # sync and the next pass still read it
        by_id = {r["id"]: r for r in st["requests"]}
        self.assertNotIn("closed", by_id["r1"])
        self.assertNotIn("waiting", by_id["r1"])
        self.assertEqual(by_id["r2"]["closed"], "another start of the task is under way")
        self.assertNotIn("waiting", by_id["r2"])

    def test_request_sees_dead_agent(self):
        def flow(*ids, step="red"):
            return {"attempt": 1, "step": step, "open": [{"id": i, "kind": "implement"} for i in ids], "count": 0}

        def folder(n, action):
            path = flowy_actions.action_dir(self.dir, str(n), action)
            path.mkdir(parents=True)
            (path / "claim.json").write_text(json.dumps({"task": str(n), "attempt": 1, "action": action}))
            return path

        def tick(**kw):
            return {"stage": "implementation", "runner": "model", "attempt": 1, **kw}

        self.put(tasks={str(n): tick(flow=flow("a")) for n in range(2, 9)} | {"9": tick(flow=flow("a", "b")),
                                                                              "10": tick(flow=flow(step="blocked"))})
        folder(2, "a")  # claim.json only
        folder(3, "a").joinpath("proc.json").write_text(
            json.dumps({"pid": 4242, "boot": "not-our-boot", "started": "x"}))
        folder(4, "a").joinpath("result.json").write_text(json.dumps({"type": "implemented", "data": {}}))
        folder(5, "a").joinpath("result.json").write_text('{"type": "done", "da')  # partial
        held = folder(6, "a")  # a launcher holds the claim: the test
        folder(8, "a")  # no claim.json below
        (self.dir / "tasks" / "8" / ".run" / "actions" / "a" / "claim.json").unlink()
        folder(9, "a")  # dead
        folder(9, "b")
        (self.dir / "tasks" / "9" / ".run" / "actions" / "b" / "result.json").write_text(
            json.dumps({"type": "implemented", "data": {}}))  # one valid result: not all open actions are dead
        with open(held / "claim.json") as hold:
            fcntl.flock(hold, fcntl.LOCK_EX)
            self.request("start-task", {"task": 6})
            fcntl.flock(hold, fcntl.LOCK_UN)
        for n in (2, 3, 4, 5, 8, 9, 10):
            self.request("start-task", {"task": n})
        seen = {r["payload"]["task"]: r["payload"]["seen"] for r in self.state()["requests"]}
        self.assertEqual(seen[2].get("dead"), ["a"])
        self.assertEqual(seen[3].get("dead"), ["a"])
        self.assertEqual(seen[5].get("dead"), ["a"])
        for n in (4, 6, 8, 9, 10):
            self.assertNotIn("dead", seen[n], n)
        self.assertEqual(seen[2]["attempt"], 1)

    def test_request_sees_dead_agent_whose_result_would_be_refused(self):
        def tick(**kw):
            return {"stage": "implementation", "runner": "model", "attempt": 1, **kw}

        flow = {"attempt": 1, "step": "implement", "count": 0, "open": [{"id": "a", "kind": "implement"}]}
        results = {2: {"type": "review-done", "data": {}},  # not a result of an implement action
                   3: {"type": "implemented", "data": {}}}  # one that recovery records
        self.put(tasks={str(n): tick(flow=flow) for n in results})
        for n, value in results.items():
            path = flowy_actions.action_dir(self.dir, str(n), "a")
            path.mkdir(parents=True)
            (path / "claim.json").write_text(json.dumps({"task": str(n), "attempt": 1, "action": "a"}))
            (path / "result.json").write_text(json.dumps(value))
            self.request("start-task", {"task": n})
        seen = {r["payload"]["task"]: r["payload"]["seen"] for r in self.state()["requests"]}
        self.assertEqual(seen[2].get("dead"), ["a"])
        self.assertNotIn("dead", seen[3])

    def test_waiting_and_closed_reasons_are_stored(self):
        run = {"attempt": 1, "step": "run", "open": [], "count": 0}
        self.put(tasks={"1": {"stage": "implementation", "runner": "tick", "attempt": 1, "flow": run},
                        "2": todo(), "3": todo()}, requests=[
            {"id": "r1", "kind": "start-task", "payload": {"task": 1}, "status": "open"},
            {"id": "r2", "kind": "start-task", "payload": {"task": 2}, "status": "open"},
            {"id": "r3", "kind": "start-task", "payload": {"task": 3}, "status": "open"}])
        self.assertEqual(json.loads(self.fast("claim-next", cap=1)), [])
        reqs = {r["id"]: r for r in self.state()["requests"]}
        self.assertEqual((reqs["r1"]["status"], reqs["r1"].get("closed")), ("done", "already running (step run)"))
        self.assertNotIn("waiting", reqs["r1"])
        self.assertEqual(reqs["r2"]["waiting"], "queued: 1 of 1 running")
        self.assertEqual(reqs["r3"]["waiting"], "queued: 1 of 1 running")
        before = self.raw()
        code, out, err, writes = self.inproc("claim-next", cap=1)
        self.assertEqual((code, writes), (0, 0), err)
        self.assertEqual(self.raw(), before)
        tasks = self.state()["tasks"]
        tasks["1"]["stage"] = "merged"
        self.put(tasks=tasks)
        picks = json.loads(self.fast("claim-next", cap=1))
        self.assertEqual([(p["task"], p["request"]) for p in picks], [(2, "r2")])
        reqs = {r["id"]: r for r in self.state()["requests"]}
        self.assertNotIn("waiting", reqs["r2"])  # claimed
        self.assertEqual(reqs["r3"]["waiting"], "queued: 1 of 1 running")
        self.ok("flow-start", "2", "--config", json.dumps(CONFIG))
        self.ok("request-done", "r3")
        for r in self.state()["requests"]:
            self.assertNotIn("waiting", r, r)
            self.assertEqual(r["status"], "done")

    def test_open_claim_keeps_its_request(self):
        self.put(tasks={"1": todo()}, requests=[
            {"id": "r1", "kind": "start-task", "payload": {"task": 1}, "status": "open"}])
        first = json.loads(self.fast("claim-next"))
        started = self.state()["tasks"]["1"]["run"]["started"]
        second = json.loads(self.fast("claim-next", now="2099-01-01T00:00:00"))
        self.assertEqual(first, second)
        self.assertEqual([(p["task"], p["request"], p["attempt"]) for p in second], [(1, "r1", 1)])
        st = self.state()
        self.assertEqual(st["requests"][0]["status"], "open")
        self.assertEqual(st["tasks"]["1"]["run"]["started"], started)

    def test_claim_refuse(self):
        self.put(tasks={"1": todo(), "2": todo()}, requests=[
            {"id": "r1", "kind": "start-task", "payload": {"task": 1}, "status": "open"}])
        code, out, err, _ = self.inproc("claim-next", cap=1)
        self.assertEqual([p["task"] for p in json.loads(out)], [1])
        code, out, err, writes = self.inproc("claim-refuse", "1", "line one\nline two", cap=1)
        self.assertEqual(code, 0, err)
        self.assertEqual(writes, 1)
        st = self.state()
        run = st["tasks"]["1"]["run"]
        self.assertEqual(run["refused"], "line one line two")
        self.assertEqual(st["tasks"]["1"]["note"], "start refused: line one line two")
        self.assertEqual(st["requests"][0]["status"], "done")
        picks = json.loads(self.ok("claim-next"))  # task 1 is not picked again without a request
        self.assertNotIn(1, [p["task"] for p in picks])
        self.assertEqual(st["tasks"]["1"].get("attempt", 0), 0)

    def test_claim_refuse_cuts_the_reason_and_needs_a_claim(self):
        self.put(tasks={"1": todo(), "2": todo()})
        json.loads(self.fast("claim-next"))
        self.fast("claim-refuse", "1", "x" * 5000)
        self.assertLessEqual(len(self.state()["tasks"]["1"]["run"]["refused"]), 2000)
        self.put(tasks={"1": todo(), "2": todo()})
        before = self.raw()
        for args in (("claim-refuse", "2", "why"), ("claim-refuse", "9", "why")):
            with self.subTest(args=args):
                code, out, err, writes = self.inproc(*args)
                self.assertEqual((code, writes), (1, 0), out + err)
                self.assertEqual(self.raw(), before)

    def test_dry_run_writes_nothing(self):
        flow = {"attempt": 1, "step": "run", "open": [], "count": 0}
        self.put(tasks={"1": todo(), "2": {"stage": "implementation", "runner": "tick", "attempt": 1, "flow": flow}},
                 requests=[{"id": "r1", "kind": "start-task", "payload": {"task": 2}, "status": "open"}])
        before = self.raw()
        out = json.loads(self.fast("claim-next", "--dry-run"))
        self.assertIsInstance(out, dict)
        self.assertEqual([p["task"] for p in out["picks"]], [1])
        self.assertEqual(out["requests"], [{"request": "r1", "do": "close"}])
        self.assertEqual(out["needs"], [])
        self.assertEqual(self.raw(), before)
        self.assertEqual(sorted(set(os.listdir(self.dir)) - {".state.lock"}), ["state.json", "state.local.json"])  # no state.md either

    def test_dry_run_lists(self):
        refused = {"attempt": 1, "step": "done", "open": [], "count": 0}
        self.put(tasks={"1": {"stage": "failed", "runner": "tick", "attempt": 1, "flow": refused}},
                 requests=[{"id": "r1", "kind": "retry", "payload": {"task": 1}, "status": "open"}])
        out = json.loads(self.ok("claim-next", "--dry-run"))
        self.assertEqual(out, {"picks": [], "requests": [{"request": "r1", "do": "refuse"}], "needs": []})
        # a request that waits at the cap is no work
        self.put(tasks={"1": todo(), "2": todo()}, requests=[
            {"id": "r1", "kind": "start-task", "payload": {"task": 2}, "status": "open"}])
        self.config(runner="tick", cap=1, runtime="harness")
        self.put(tasks={"1": {"stage": "implementation", "runner": "tick", "attempt": 1,
                              "flow": {"attempt": 1, "step": "run", "open": [], "count": 0}}, "2": todo()})
        self.assertEqual(json.loads(self.ok("claim-next", "--dry-run")), {"picks": [], "requests": [], "needs": []})
        # nothing to do, also on the early return
        for tasks, stage in (({"1": {"stage": "merged", "runner": "tick", "attempt": 1}}, "in-progress"),
                             ({"1": todo()}, "closed")):
            self.put(tasks=tasks, stage=stage, requests=[])
            self.assertEqual(json.loads(self.ok("claim-next", "--dry-run")),
                             {"picks": [], "requests": [], "needs": []})

    def test_no_tick_task_writes_nothing(self):
        self.config(runner=None, cap="0")  # a cap that would be refused: it is never looked at
        model = {"stage": "implementation", "runner": "model", "attempt": 1}
        for tasks, stage in (({"1": model, "2": {"stage": "pr-review", "runner": "model", "attempt": 1}}, "in-progress"),
                             ({"1": model, "2": todo(runner="model")}, "in-progress"),  # a todo model task
                             ({"1": todo(runner="model")}, "in-progress"),
                             ({"1": todo(runner="tick")}, "closed"),  # a closed or released feature
                             ({"1": todo(runner="tick")}, "released")):
            with self.subTest(tasks=tasks, stage=stage):
                self.put(tasks=tasks, stage=stage)
                before = self.raw()
                r = self.cs("claim-next")
                self.assertEqual((r.returncode, json.loads(r.stdout)), (0, []), r.stderr)
                self.assertEqual(self.raw(), before)
        self.assertFalse([c for c in self.calls() if "max_parallel" in c or c.endswith("runtime")], self.calls())  # runner only

    def test_unknown_liveness_counts_as_running(self):
        bindir = self.root / "fakebin"
        bindir.mkdir()
        ctl = bindir / "agtermctl"
        ctl.write_text("#!/bin/sh\nexit 1\n")
        ctl.chmod(0o755)
        env = {"PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}", "AGTERM_ENABLED": "1"}
        self.config(runner="tick", cap=1)
        model = {"stage": "implementation", "runner": "model", "attempt": 1, "session": "S-2"}
        self.put(tasks={"1": todo(), "2": model})
        before = self.raw()
        self.assertEqual(json.loads(self.ok("claim-next", env=env)), [])  # agtermctl fails: the session may be at work
        self.assertEqual(self.raw(), before)
        self.config(runner="tick", cap=2)
        self.assertEqual([p["task"] for p in json.loads(self.ok("claim-next", env=env))], [1])  # one slot is left

    def test_graph_dependencies(self):
        self.put(tasks={"1": todo(), "2": todo(depends=[1]), "3": todo(), "4": todo()})
        picks = json.loads(self.fast("claim-next", cap=4))
        self.assertEqual([p["task"] for p in picks], [1, 3, 4])  # 2 waits for 1
        (self.dir / "1_plan.md").write_text("# P\n\n## Tasks\n| # | Title | Depends | Base | Review | Branch |\n"
                                           "|---|---|---|---|---|---|\n| 1 | a | - | m | s | b1 |\n"
                                           "| 2 | b | - | m | s | b2 |\n| 3 | c | 4 | m | s | b3 |\n"
                                           "| 4 | d | - | m | s | b4 |\n")
        self.put(tasks={"3": todo(), "4": todo()})  # 3 depends on 4 from the plan; the plan order is 3, 4
        dry = json.loads(self.fast("claim-next", "--dry-run", cap=4))
        self.assertEqual([p["task"] for p in dry["picks"]], [4])

    def test_graph_read_under_the_lock(self):
        self.put(tasks={"1": todo(), "2": todo()})
        with open(self.dir / ".state.lock", "a") as hold:
            fcntl.flock(hold, fcntl.LOCK_EX)
            proc = subprocess.Popen([self.script, str(self.dir), "claim-next"], cwd=self.cwd, env=self.env,
                                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            self.wait_calls(2)
            self.put(tasks={"1": todo(), "2": todo(depends=[1])})  # written while the pass waits for the lock
            fcntl.flock(hold, fcntl.LOCK_UN)
        out, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual([p["task"] for p in json.loads(out)], [1])

    def test_claim_refuse_uses_the_stored_engine(self):
        self.put(tasks={"1": todo()})
        self.ok("claim-next")
        self.config(runner="model", cap=2)  # the workspace changed its runner after the claim
        self.put(engine="model")  # the claim was not the tick's: the stored engine decides
        before = self.raw()
        r = self.cs("claim-refuse", "1", "why")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.raw(), before)
        asked = [c for c in self.calls() if " ws " in c]
        self.assertFalse(any(c.endswith("ws engine") for c in asked), asked)  # the stored engine decides
        self.assertFalse(any("ws planning.runner" in c for c in asked), asked)

    def test_non_canonical_task_key(self):
        self.put(tasks={"01": todo(runner="tick"), "2": todo()})
        picks = json.loads(self.fast("claim-next"))
        self.assertEqual([p["task"] for p in picks], [2])
        self.assertEqual(json.loads(self.fast("claim-next", "--dry-run"))["picks"], picks)

    def test_flow_continue_closes_requests_in_one_write(self):
        self.put(tasks={"1": todo()})
        self.fast("flow-start", "1", "--config", json.dumps(CONFIG))
        st = self.state()
        flow = st["tasks"]["1"]["flow"]
        before = {k: v for k, v in flow.items() if k not in ("config", "last", "before")}
        flow.update(step="blocked", reason="action limit", before=before)
        st["tasks"]["1"]["stage"] = "blocked"
        st["requests"] = [{"id": "r1", "kind": "retry", "payload": {"task": 1}, "status": "open"},
                          {"id": "r2", "kind": "start-task", "payload": {"task": 1}, "status": "open"},
                          {"id": "r3", "kind": "retry", "payload": {"task": 2}, "status": "open"}]
        write_state(self.dir, st)
        code, out, err, writes = self.inproc("flow-continue", "1")
        self.assertEqual(code, 0, err)
        self.assertEqual(writes, 1)
        st = self.state()
        self.assertEqual(st["tasks"]["1"]["attempt"], 2)
        self.assertEqual({r["id"]: r["status"] for r in st["requests"]}, {"r1": "done", "r2": "done", "r3": "open"})

    def test_pause_in_one_write_frees_the_slot(self):
        self.put(tasks={"1": todo(), "2": todo()})
        [action] = json.loads(self.fast("flow-start", "1", "--config", json.dumps(CONFIG)))
        flow = self.state()["tasks"]["1"]["flow"]
        before = {k: v for k, v in flow.items() if k not in ("config", "last", "before")}
        code, out, err, writes = self.inproc("pause", "1", cap=1)
        self.assertEqual((code, out, err, writes), (0, "ok\n", "", 1))
        task = self.state()["tasks"]["1"]
        flow = task["flow"]
        self.assertEqual((flow["step"], flow["paused"], flow["open"], flow["reason"]),
                         ("blocked", True, [], flowy_events.PAUSE_REASON))
        self.assertEqual(flow["before"], before)
        self.assertEqual((task["stage"], task["note"]), ("blocked", flowy_events.PAUSE_REASON))
        self.assertEqual(flowy_actions.claim(self.dir, "1", action["id"]), "NOT-OPEN")
        picks = json.loads(self.fast("claim-next", cap=1))
        self.assertEqual([p["task"] for p in picks], [2])

    def test_config_failures(self):
        self.put(tasks={"1": todo(), "2": todo(), "3": todo()})
        for runtime in ("harness", "fail"):  # the core path and a runtime that cannot be read: one at a time
            with self.subTest(runtime=runtime):
                self.config(runner="tick", cap=2, runtime=runtime)
                picks = json.loads(self.ok("claim-next", "--dry-run"))["picks"]
                self.assertEqual([p["task"] for p in picks], [1])
        other = self.feature("nowhere", tasks={"1": todo()})  # no config of its workspace: flowy fails
        before = self.raw(other)
        r = self.cs("claim-next", fdir=other)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.raw(other), before)

    def test_config_read_before_lock(self):
        self.config(runner="tick", cap=2, gate=True)
        self.put(tasks={"1": todo()})
        proc = subprocess.Popen([self.script, str(self.dir), "claim-next"], cwd=self.cwd, env=self.env,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        free = []
        with open(self.dir / ".state.lock", "a") as probe:
            for call in (1, 2):  # each fake flowy call waits for its release file
                self.wait_calls(call)
                try:
                    fcntl.flock(probe, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    free.append(True)
                    fcntl.flock(probe, fcntl.LOCK_UN)
                except BlockingIOError:
                    free.append(False)
                (self.root / f"release-{call}").write_text("")
        out, err = proc.communicate(timeout=60)
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual(free, [True, True], "the state lock was held while flowy ran")
        self.assertEqual(len(self.calls()), 2, self.calls())  # runtime, planning.max_parallel_tasks
        self.assertEqual([p["task"] for p in json.loads(out)], [1])

    def test_no_agtermctl_without_model_session(self):
        bindir = self.root / "fakebin"
        bindir.mkdir()
        log = self.root / "agtermctl.log"
        ctl = bindir / "agtermctl"
        ctl.write_text(FAKE_AGTERMCTL.format(log=log))
        ctl.chmod(0o755)
        env = {"PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}", "AGTERM_ENABLED": "1"}
        self.put(tasks={"1": todo(), "2": {"stage": "implementation", "runner": "model", "attempt": 1}})
        self.assertEqual([p["task"] for p in json.loads(self.ok("claim-next", env=env))], [1])
        self.assertFalse(log.exists(), "agtermctl ran without a model task that has a session")
        # with a model coordinator to look for, liveness is asked
        self.put(tasks={"1": todo(), "2": {"stage": "implementation", "runner": "model", "attempt": 1,
                                           "session": "S-2"}})
        json.loads(self.ok("claim-next", env=env))
        self.assertTrue(log.exists(), "agtermctl was not asked for the live sessions")

    def test_action_agent_refused_scheduling(self):
        self.put(tasks={"1": todo()}, requests=[
            {"id": "r1", "kind": "start-task", "payload": {"task": 1}, "status": "open"}])
        refused = (("claim-next",), ("claim-next", "--dry-run"), ("claim-refuse", "1", "x"),
                   ("answer", "q1", "A"), ("request", "start-task", '{"task": 1}'), ("request-done", "r1"),
                   ("init",), ("stage", "in-progress"), ("close", "1"), ("1", "sync"), ("sync",),
                   ("flow-start", "1", "--config", json.dumps(CONFIG)), ("flow-continue", "1"), ("decide", "1"),
                   ("done", "q1"), ("need", "q2", "other?"), ("task", "1", "note=x"), ("link", "issue=3"),
                   ("feature", "branch=b"), ("phase", "running"), ("release",), ("attempt", "1"), ("pause", "1"),
                   ("event-done", "x"), ("wait", "q1", "--timeout", "1"), ("bogus",))
        for args in refused:
            with self.subTest(args=args):
                before, listing = self.raw(), sorted(os.listdir(self.dir))
                r = self.cs(*args, FLOWY_RESULT=str(self.root / "result.json"))
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("FLOWY_RESULT", r.stderr)
                self.assertEqual(self.raw(), before)
                self.assertEqual(sorted(os.listdir(self.dir)), listing)
        for args in (("show",), ("events",), ("check-msg", "nothing"), ("event", "{}")):  # the allowed ones
            with self.subTest(allowed=args):
                r = self.cs(*args, FLOWY_RESULT=str(self.root / "result.json"))
                self.assertNotIn("refused inside an action", r.stderr)
        self.assertEqual(self.cs("show", FLOWY_RESULT="x").returncode, 0)

    def test_model_requests_unchanged(self):
        self.put(tasks={"1": {"stage": "implementation", "runner": "model", "attempt": 1},
                        "2": {"stage": "failed", "runner": "model", "attempt": 2}})
        self.assertEqual(self.request("start-task", {"task": 1}), "r1")
        self.assertEqual(self.request("retry", {"task": 2}), "r2")
        self.assertEqual(self.request("add-task", {"title": "t", "what": "w", "depends_on": [1]}), "r3")
        reqs = self.state()["requests"]
        for r in reqs:
            self.assertEqual(set(r), {"id", "kind", "payload", "status", "since"}, r)
            self.assertEqual(r["status"], "open")
        self.assertEqual(reqs[0]["payload"], {"task": 1, "seen": {"attempt": 1, "stopped": False}})
        self.assertEqual(reqs[1]["payload"], {"task": 2, "seen": {"attempt": 2, "stopped": False}})
        self.assertEqual(reqs[2]["payload"], {"title": "t", "what": "w", "depends_on": [1]})
        self.fast("request-done", "r1")
        self.assertEqual([r["status"] for r in self.state()["requests"]], ["done", "open", "open"])
        self.assertEqual(self.state()["tasks"]["1"].get("run"), None)

    def test_invalid_cap_refused(self):
        for cap in ("0", "two"):
            with self.subTest(cap=cap, tasks="tick"):
                self.config(runner="tick", cap=cap)
                self.put(tasks={"1": todo()})
                before = self.raw()
                r = self.cs("claim-next")
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("planning.max_parallel_tasks", r.stderr)
                self.assertEqual(self.raw(), before)
            for model in ({"stage": "implementation", "runner": "model", "attempt": 1}, todo(runner="model")):
                with self.subTest(cap=cap, tasks="model", stage=model["stage"]):
                    self.config(runner="model", cap=cap)
                    self.put(tasks={"1": model})
                    r = self.cs("claim-next")
                    self.assertEqual((r.returncode, json.loads(r.stdout)), (0, []), r.stderr)

    def test_workspace_of_the_feature_is_used(self):
        self.config("alpha", runner="tick", cap=1)
        self.config("beta", runner="model", cap=3)
        tasks = {"1": todo(), "2": todo(), "3": todo()}
        alpha = self.feature("alpha", tasks=tasks)
        beta = self.feature("beta", tasks=tasks, engine="model")
        self.assertEqual([p["task"] for p in json.loads(self.ok("claim-next", fdir=alpha))], [1])  # cap 1
        self.assertEqual(json.loads(self.ok("claim-next", fdir=beta)), [])  # the runner there is model
        self.assertEqual(self.state(beta)["tasks"], tasks)
        calls = self.calls()
        self.assertTrue(calls and all(c.split()[0] in ("alpha", "beta") for c in calls), calls)
        self.assertTrue(any(c.startswith("alpha ws planning.max_parallel_tasks") for c in calls), calls)


if __name__ == "__main__":
    unittest.main()
