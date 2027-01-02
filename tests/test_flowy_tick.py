"""`flowy-tick` across real processes, with fake agents (ADR 0025): the happy path, runners that die or cannot claim,
and the tick lock between processes. The flow's decisions are in test_flowy_tick_flow_unit (tests.tick_world).

With FLOWY_TEST=1:
- FLOWY_TICK_FAKE=<script> replaces the spec builder: `<script> spec <kind> <n> <action> <name>` prints the spec
  (exit 1: the builder failed).
- FLOWY_TICK_HOOK=<dir> stops a process at `unlock` (the holder, after its last flag check) or `run` (`--run`
  before the claim): when <dir>/<point>.hold exists it is consumed, <dir>/<point>.at gets the pid and the
  process waits for <dir>/<point>.go.
The tests synchronise on files with a bounded poll."""
import contextlib
import fcntl
import hashlib
import importlib.machinery
import importlib.util
import io
import itertools
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests.helpers import BIN, clone_fixture, write_exec
from tests.test_flowy_task_worktree import HAS_YQ, Fixture
from tests.state_helper import read_state, write_state

sys.path.insert(0, str(BIN))
import flowy_events  # noqa: E402

WAIT = 60
IN_PROCESS = itertools.count()


def ours(name):
    """Modules an in-process tick loads from the fixture: `flowy_*` and the board modules `--task` imports."""
    return name.startswith("flowy_") or name in ("board_model", "board_links")
CONFIG = {"timeout": 30, "max_actions": 60, "checks": ["unit"], "reviewers": ["reviewer"]}
FINDING = {"id": "f1", "severity": "major", "text": "bug"}

FAKE = r'''#!{python}
import json, os, pathlib, subprocess, sys, time
T = pathlib.Path(__file__).resolve().parent
FEATURE, STATE = str(T / {feature!r}), str(T / {state!r})
table = json.loads((T / "fake.json").read_text())


def note(name, line):
    with open(T / name, "a") as f:
        f.write(line + "\n")


if sys.argv[1] == "spec":
    kind, n, action, name = sys.argv[2:6]
    if (T / "stop").exists():  # the test is over: the flow blocks here instead of running to its end
        sys.exit("the test is over")
    note("specs.log", kind + " " + action)
    note("ws.log", os.environ.get("FLOWY_WS", ""))
    if kind in table.get("broken", []):
        sys.exit("fake builder failed")
    print(json.dumps({{"argv": [sys.argv[0], "agent", kind], "cwd": FEATURE, "grace": 0, "name": kind}}))
    sys.exit(0)

kind = sys.argv[2]
note("ws.log", os.environ.get("FLOWY_WS", ""))
log = T / "agents.log"
calls = [l.split()[0] for l in log.read_text().splitlines()] if log.exists() else []
task = json.loads((pathlib.Path(FEATURE) / "state.json").read_text())["tasks"]["3"]  # raw-state-ok
note("agents.log", kind + " " + str(task.get("stage")))
steps = table.get(kind) or [None]
step = steps[min(calls.count(kind), len(steps) - 1)]
if step == "none":
    sys.exit(0)
if step == "wait":
    end = time.monotonic() + 40
    while not (T / "release").exists() and time.monotonic() < end:
        time.sleep(0.005)
    if (T / "stop").exists():
        sys.exit(0)
    step = None
# a script step runs its own commands without it, as `flowy-tick-step` does
ENV = {{k: v for k, v in os.environ.items() if k != "FLOWY_RESULT"}}
if kind == "branch":
    subprocess.run([STATE, FEATURE, "task", "3", "stage=implementation"], check=True, capture_output=True, env=ENV)
if kind == "ship":
    subprocess.run([STATE, FEATURE, "task", "3", "stage=pr-review", "pr=7"], check=True, capture_output=True,
                   env=ENV)
ok = {{"branch": ("branch-ready", {{}}), "tests": ("tests-written", {{}}), "red": ("red-ok", {{}}),
      "commit-tests": ("committed", {{}}), "implement": ("implemented", {{}}), "generate": ("generated", {{}}),
      "check": ("checks-passed", {{"result": "GATE-OK"}}), "gate": ("checks-passed", {{"result": "GATE-OK"}}),
      "commit": ("committed", {{}}), "review": ("review-done", {{"findings": []}}),
      "verify": ("verified", {{"verdicts": [{{"id": "f1", "verdict": "CONFIRMED", "path": "a.py"}}]}}),
      "fix": ("fixed", {{"unresolved": []}}), "ship": ("shipped", {{"pr": 7}}), "ci": ("ci-passed", {{}}),
      "final": ("final-checked", {{"ok": True}}), "decider": ("decided", {{"decision": "fail"}})}}
type_, data = step or ok[kind]
result = pathlib.Path(os.environ["FLOWY_RESULT"])
part = result.with_name(result.name + ".part")  # whole or absent: the launcher reads with no grace
part.write_text(json.dumps({{"type": type_, "data": data}}))
os.replace(part, result)
'''


@unittest.skipUnless(HAS_YQ, "yq is required")
class TickTest(Fixture, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._template = cls("test_one_call_reaches_done")
        cls._template.addCleanup = cls.addClassCleanup
        cls._template.make_fixture()
        (cls._template.fh / "docs").mkdir()
        shutil.copy2(flowy_events.SCHEMA_PATH, cls._template.fh / "docs" / flowy_events.SCHEMA_PATH.name)
        shutil.copytree(BIN.parent / "tui", cls._template.fh / "tui",  # `--task` reads the plan's dependencies
                        ignore=shutil.ignore_patterns("__pycache__"))

    def setUp(self):
        self.fresh()

    def copy_template(self):
        """A copy of the class fixture with its absolute paths repointed (ADR 0025 rule 1)."""
        template = self._template
        base = pathlib.Path(tempfile.mkdtemp(prefix="flowy-tick-")).resolve()
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        root = base / "root"
        clone_fixture(template.t, root)
        self.t = root
        for attr in ("origin", "repo", "fh", "ws_dir", "feature", "task", "worktree_path"):
            setattr(self, attr, root / getattr(template, attr).relative_to(template.t))
        self.env = {k: v.replace(str(template.t), str(root)) for k, v in template.env.items()}

    def fresh(self):
        """A feature whose task 3 has a new flow: one open `branch` action."""
        self.doCleanups()  # stops the processes of an earlier subtest while its folder is still there
        self.copy_template()
        self.fake = self.t / "fake-agent"
        write_exec(self.fake, FAKE.format(python=sys.executable, feature=str(self.feature.relative_to(self.t)),
                                          state=str((self.fh / "bin" / "flowy-state").relative_to(self.t))))
        self.hook = self.t / "hook"
        self.hook.mkdir()
        self.behave()
        for name in ("FLOWY_AGENT_SESSION", "FLOWY_RESULT"):
            self.env.pop(name, None)
        self.env.update(FLOWY_TEST="1", FLOWY_TICK_FAKE=str(self.fake), FLOWY_TICK_HOOK=str(self.hook),
                        FLOWY_RUNTIME="harness")  # the cap is read in every pass: not from the developer's shell
        self.procs = []
        self.addCleanup(self.stop_all)  # runs before the temp dir is removed
        self.state("flow-start", "3", "--config", json.dumps(CONFIG))

    # --- helpers

    def behave(self, **table):
        """Per kind a list of steps, one per call (the last repeats): None (success), "none" (no result),
        "wait" (success after `release`), or (type, data). `broken` lists kinds whose spec fails."""
        table = {k.replace("_", "-"): v for k, v in table.items()}
        (self.t / "fake.json").write_text(json.dumps(table))

    def command(self, *args):
        return [str(self.fh / "bin" / "flowy-tick"), "demo", *args]

    def run_tick(self, *args):
        """`flowy-tick demo *args` run in this process on the fixture's bin, with the process state restored after.

        The `flowy_*` modules are loaded fresh from the fixture's bin (never the developer's workspaces); their `BIN`
        values are left in `self.last_bins`. The runners it launches are real processes."""
        saved_modules = {k: v for k, v in sys.modules.items() if ours(k)}
        saved_path, saved_cwd, saved_bytecode = list(sys.path), os.getcwd(), sys.dont_write_bytecode
        for name in saved_modules:
            del sys.modules[name]
        out, err, code = io.StringIO(), io.StringIO(), 0
        try:
            with mock.patch.dict(os.environ, self.env, clear=True), contextlib.redirect_stdout(out), \
                    contextlib.redirect_stderr(err):
                os.chdir(self.repo)
                path = self.fh / "bin" / "flowy-tick"
                name = f"flowy_tick_inproc_{next(IN_PROCESS)}"
                loader = importlib.machinery.SourceFileLoader(name, str(path))
                module = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
                loader.exec_module(module)
                try:
                    code = module.main(["demo", *args])
                except SystemExit as exc:
                    code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 1)
            self.last_bins = {"flowy-tick": module.BIN,
                              **{k: v.BIN for k, v in sys.modules.items() if ours(k) and hasattr(v, "BIN")}}
        finally:
            for name in [k for k in sys.modules if ours(k)]:
                del sys.modules[name]
            sys.modules.update(saved_modules)
            sys.path[:] = saved_path
            sys.dont_write_bytecode = saved_bytecode
            os.chdir(saved_cwd)
        return subprocess.CompletedProcess(self.command(*args), code or 0, out.getvalue(), err.getvalue())

    def tick(self, *args, process=False):
        if process:
            r = subprocess.run(self.command(*args), cwd=self.repo, env=self.env, capture_output=True, text=True,
                               timeout=WAIT)
        else:
            r = self.run_tick(*args)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def start_tick(self, *args):
        p = subprocess.Popen(self.command(*args), cwd=self.repo, env=self.env, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        self.procs.append(p)
        return p

    def until(self, condition, what, progress=None):
        """Poll `condition`; fail after WAIT s. With `progress`, the deadline restarts whenever it returns a new value."""
        end = time.monotonic() + WAIT
        last = progress() if progress else None
        while not condition():
            if progress:
                now = progress()
                if now != last:
                    last, end = now, time.monotonic() + WAIT
            if time.monotonic() > end:
                log = self.task / ".run" / "tick.log"
                self.fail(f"timed out waiting for {what}: {self.task_state()}\n"
                          f"{log.read_text()[-4000:] if log.exists() else ''}")
            time.sleep(0.005)

    def flow(self):
        return self.task_state()["flow"]

    def ended(self, step):
        """Wait for the flow to stop at `step` and for every runner to be gone."""
        self.until(lambda: self.flow()["step"] in ("done", "blocked", "failed"), f"the flow to reach {step}",
                   progress=lambda: (self.flow().get("step"), len(self.handled()), len(self.launched())))
        self.until(lambda: not self.running(), "the runners to end")
        self.assertEqual(self.flow()["step"], step, self.task_state())

    def launched(self):
        records = []
        for path in (self.task / ".run" / "specs").glob("*.launched"):
            try:
                records.append(json.loads(path.read_text()))
            except (OSError, ValueError):
                pass
        return records

    def running(self, launched=None):
        """The live runners, of all launches or of the given ones."""
        pids = [str(r["pid"]) for r in (self.launched() if launched is None else launched)]
        if not pids:
            return []
        out = subprocess.run(["ps", "-o", "pid=,stat=", "-p", ",".join(pids)], capture_output=True, text=True).stdout
        return [int(pid) for pid, stat in (l.split() for l in out.splitlines()) if not stat.startswith("Z")]

    def stop_all(self):
        (self.t / "stop").write_text("")
        (self.t / "release").write_text("")
        for point in ("unlock", "run"):
            (self.hook / f"{point}.hold").unlink(missing_ok=True)
            (self.hook / f"{point}.go").write_text("")
        end = time.monotonic() + 10
        while self.running() and time.monotonic() < end:
            time.sleep(0.05)
        for pid in [*self.running(), *(p.pid for p in self.procs if p.poll() is None)]:
            try:
                os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
        for p in self.procs:
            p.wait(timeout=10)

    def events(self, kind=None):
        rows = flowy_events.read_events(self.feature)
        return [r for r in rows if kind is None or r["type"] == kind]

    def lines(self, name):
        path = self.t / name
        return path.read_text().splitlines() if path.exists() else []

    def agents(self):
        return [line.split()[0] for line in self.lines("agents.log")]

    def claims(self):
        return sorted(str(p) for p in (self.task / ".run" / "actions").glob("*/claim.json"))

    def post(self, type_, data, index=None):
        """Record the result of an open action (the only one without `index`), as a launcher would."""
        if index is None:
            (action,) = self.flow()["open"]
        else:
            action = self.flow()["open"][index]
        attempt = self.task_state()["attempt"]
        event_id = flowy_events.action_event_id("3", attempt, action["id"])
        self.state("event", json.dumps({
            "v": "1.1", "id": event_id, "feature": "demo", "task": "3", "attempt": attempt, "type": type_,
            "producer": {"role": "launcher", "session": "test"}, "ts": "2026-12-20T00:00:00",
            "action": action["id"], "data": data}))
        return event_id

    def handled(self):
        return self.task_state().get("handled", [])

    def hold(self, point):
        (self.hook / f"{point}.hold").write_text("")

    def reached(self, point):
        path = self.hook / f"{point}.at"
        self.until(lambda: path.exists() and path.read_text().strip(), f"the {point} hook")
        return int(path.read_text())

    def again(self):
        return self.feature / ".run" / "tick.again"

    def set_task(self, **fields):
        path = self.feature / "state.json"
        state = read_state(self.feature, home=self.t)
        state["tasks"]["3"].update(fields)
        write_state(self.feature, state, home=self.t)

    def refused(self, *args, process=False):
        if process:
            r = subprocess.run(self.command(*args), cwd=self.repo, env=self.env, capture_output=True, text=True,
                               timeout=WAIT)
        else:
            r = self.run_tick(*args)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        return r

    def configure(self, runner="tick", max_fixes=None, steps=("lint", "build", "unit"), legacy=False):
        """A workspace with check commands, `engine` (None: unset; legacy: `planning.runner`) and `tick.max_fixes`."""
        self.write_config(extra_steps=[f"  {name}: 'true'" for name in steps])
        with open(self.ws_dir / "flowy.yaml", "a") as f:
            if runner is not None:
                f.write(f"planning:\n  runner: {runner}\n" if legacy else f"engine: {runner}\n")
            if max_fixes is not None:
                f.write(f"tick:\n  max_fixes: {max_fixes}\n")
        self.store_engine(runner)

    def store_engine(self, runner):
        """The feature's engine is the stored one (ADR 0080): the configured runner is written into state.json too."""
        if not (self.feature / "state.json").exists():
            return
        state = read_state(self.feature, home=self.t)
        if runner in ("model", "tick"):
            state["engine"] = runner
        elif runner is None or runner == "":
            state.pop("engine", None)
        else:
            return
        write_state(self.feature, state, home=self.t)

    def todo(self, runner="tick", max_fixes=None, steps=("lint", "build", "unit"), legacy=False):
        """A fresh fixture whose task 3 was never started."""
        self.fresh()
        self.configure(runner, max_fixes, steps, legacy=legacy)
        path = self.feature / "state.json"
        state = read_state(self.feature, home=self.t)
        for key in ("flow", "attempt", "handled", "runner", "plan_hash"):
            state["tasks"]["3"].pop(key, None)
        state["tasks"]["3"]["stage"] = "todo"
        write_state(self.feature, state, home=self.t)
        (self.feature / "events.jsonl").unlink(missing_ok=True)

    def snapshot(self):
        log = self.feature / "events.jsonl"
        return (self.feature / "state.json").read_bytes(), log.read_bytes() if log.exists() else b""  # raw-state-ok

    def needs(self):
        return read_state(self.feature, home=self.t)["needs"]

    def asked(self, need_id):
        """Wait until the flow waits for the developer under `need_id` and every runner ended."""
        self.until(lambda: [n["id"] for n in self.needs()] == [need_id], f"the need {need_id}")
        self.until(lambda: not self.running(), "the runners to end")
        self.assertEqual(self.flow()["step"], "waiting")

    def ask(self, *answers_after):
        """A tick task whose `tests` agent asks a question that the decider passes to the developer."""
        self.set_task(runner="tick")
        question = ["question", {"k": 1, "text": "which one?"}]
        self.behave(tests=[question, *answers_after], decider=[["decided", {"decision": "ask"}]])
        self.tick()

    # --- tests

    def test_task_waits_for_lock(self):
        self.todo()
        self.behave(branch=["wait"])
        (self.feature / ".run").mkdir(exist_ok=True)
        before = self.snapshot()
        with open(self.feature / ".run" / "tick.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            p = self.start_tick("--task", "3")
            with self.assertRaises(subprocess.TimeoutExpired):
                p.wait(timeout=1.5)
            self.assertEqual(self.snapshot(), before)
        self.assertEqual(p.wait(timeout=WAIT), 0)
        self.assertEqual((self.task_state()["runner"], self.task_state()["attempt"]), ("tick", 1))
        self.until(lambda: self.agents() == ["branch"], "the agent")

    def start_wait(self, seconds):
        self.env["FLOWY_WAIT"] = str(seconds)
        p = subprocess.Popen(self.command("--wait", "3"), cwd=self.repo, env=self.env, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, start_new_session=True)
        self.procs.append(p)
        return p

    def test_wait_recovers_a_runner_that_dies_during_the_wait(self):
        self.set_task(runner="tick")
        self.behave(branch=["wait"])
        self.hold("run")
        self.tick(process=True)
        pid = self.reached("run")
        p = self.start_wait(5)
        time.sleep(1.5)  # past its first pass, which found the runner alive
        os.kill(pid, signal.SIGKILL)
        out, err = p.communicate(timeout=WAIT)
        self.assertEqual(p.returncode, 124, out + err)
        self.until(lambda: self.agents() == ["branch"], "the relaunched agent")

    def test_runner_that_fails_before_claim_is_relaunched(self):
        self.behave(tests=[["blocked", {"text": "stop here", "cause": "scope"}]])  # a short flow
        self.env["FLOWY_STATE_LOCK_TIMEOUT"] = "0.2"
        self.hold("run")
        self.tick(process=True)
        self.reached("run")
        log = self.task / ".run" / "tick.log"
        with open(self.feature / ".state.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            (self.hook / "run.go").write_text("")
            self.until(lambda: "flowy-action: lock busy" in log.read_text(), "the launcher to give up")
        self.ended("blocked")
        self.assertEqual(self.agents().count("branch"), 1)

    def test_again_interleaving(self):
        self.behave(branch=["wait"], tests=["wait"])
        self.hold("unlock")
        holder = self.start_tick()
        self.reached("unlock")
        event_id = self.post("branch-ready", {})
        self.tick()
        self.assertNotIn(event_id, self.handled())
        self.assertTrue(self.again().exists())
        (self.hook / "unlock.go").write_text("")
        self.assertEqual(holder.wait(timeout=WAIT), 0)
        self.assertIn(event_id, self.handled())
        self.assertFalse(self.again().exists())

    def test_lock_of_dead_holder(self):
        self.behave(branch=["wait"], tests=["wait"])
        self.hold("unlock")
        holder = self.start_tick()
        self.reached("unlock")
        event_id = self.post("branch-ready", {})
        holder.kill()
        holder.wait(timeout=WAIT)
        self.assertNotIn(event_id, self.handled())
        self.tick(process=True)
        self.assertIn(event_id, self.handled())

    def test_in_process_tick_is_isolated(self):
        self.behave(branch=["wait"])  # the agent stays open: no second launch races the count below
        before = (dict(os.environ), os.getcwd(), list(sys.path),
                  {k: v for k, v in sys.modules.items() if ours(k)})
        r = self.run_tick()
        self.assertEqual(len(self.launched()), 1)
        self.until(lambda: self.agents() == ["branch"], "the branch agent")
        self.todo()
        self.state("task", "2", "stage=pr-review")
        self.state("task", "3", "depends=2")
        r2 = self.run_tick("--task", "3")  # a dependency check imports the board modules
        self.assertEqual(r2.returncode, 1, r2.stdout + r2.stderr)
        self.assertIn("depend", r2.stderr)
        self.assertEqual((r.returncode, type(r.stdout), type(r.stderr)), (0, str, str), r.stdout + r.stderr)
        self.assertTrue(self.last_bins)
        for name, bin_dir in self.last_bins.items():
            self.assertEqual(pathlib.Path(bin_dir).resolve(), (self.fh / "bin").resolve(), name)
        self.assertEqual(
            (dict(os.environ), os.getcwd(), list(sys.path),
             {k: v for k, v in sys.modules.items() if ours(k)}), before)
        self.assertIs(sys.modules["flowy_events"], flowy_events)
        self.assertEqual(pathlib.Path(flowy_events.__file__).resolve().parent, pathlib.Path(BIN).resolve())

    def test_one_call_reaches_done(self):
        self.tick()
        self.ended("done")
        self.assertEqual(self.agents(), ["branch", "tests", "red", "commit-tests", "implement", "generate",
                                         "check", "gate", "commit", "review", "ship", "ci", "final"],
                         [(e["type"], e.get("action"), e.get("data")) for e in self.events()])  # a repeat says why

    def test_tick_starts_task_in_symlinked_workspace(self):
        real = self.t / "specs"  # outside workspaces/: the registered name is the link's, not the folder's
        link = self.fh / "workspaces" / "ws"  # the fake agent finds the feature under this name
        os.rename(self.ws_dir, real)
        link.symlink_to(real)
        self.ws_dir, self.feature, self.task = link, link / "features" / "demo", link / "features" / "demo" / "tasks" / "3"
        write_state(self.feature, read_state(self.feature, home=self.t), home=self.t)  # the folder moved
        self.behave(branch=["wait"])
        self.tick()
        self.until(lambda: self.agents() == ["branch"], "the branch agent")
        seen = set((self.t / "ws.log").read_text().split())
        self.assertEqual(seen, {"ws"})

    def test_tick_starts_task_in_renamed_workspace(self):
        real = self.t / "a"  # a folder whose name differs from `name:`; registered as workspaces/ws
        link = self.fh / "workspaces" / "ws"
        os.rename(self.ws_dir, real)
        with open(real / "flowy.yaml", "a", encoding="utf-8") as handle:
            handle.write("\nname: b\n")
        link.symlink_to(real)
        self.ws_dir, self.feature, self.task = link, link / "features" / "demo", link / "features" / "demo" / "tasks" / "3"
        write_state(self.feature, read_state(self.feature, home=self.t), home=self.t)  # the folder moved
        self.env["FLOWY_WS"] = "b"
        self.behave(branch=["wait"])
        self.tick()
        self.until(lambda: self.agents() == ["branch"], "the branch agent")
        seen = set((self.t / "ws.log").read_text().split())
        self.assertEqual(seen, {"b"})

    def test_runner_killed_before_claim(self):
        self.behave(tests=[["blocked", {"text": "stop here", "cause": "scope"}]])  # a short flow
        self.hold("run")
        self.tick(process=True)
        pid = self.reached("run")
        os.kill(pid, signal.SIGKILL)
        self.until(lambda: pid not in self.running(), "the runner to die")
        self.assertEqual(self.claims(), [])
        self.tick()
        self.ended("blocked")
        self.assertEqual(self.agents().count("branch"), 1)

if __name__ == "__main__":
    unittest.main()
