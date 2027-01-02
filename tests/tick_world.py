"""`flowy-tick` with its flow run in this process (ADR 0025): for the decision tests of the tick.

The engine, `flowy-state` and `flowy-action record` are the real code over real files. Faked: the start of a runner
(queued instead of spawned), `flowy-action run` (claims the action and records the fake agent's result), `flowy ws`,
`yq` and `git`. A runner left in the queue runs in `run_runners`, so there is nothing to poll or wait for.
Processes, signals and lock contention between processes stay in test_flowy_tick."""
import contextlib
import datetime
import importlib.machinery
import importlib.util
import io
import itertools
import json
import os
import pathlib
import subprocess
import sys
import tempfile
from unittest import mock

from tests.helpers import BIN, use_wsroot
from tests.state_inproc import run_state
from tests.test_flowy_task_worktree import PLAN
from tests.state_helper import read_state, write_state

sys.path.insert(0, str(BIN))
import flowy_actions  # noqa: E402
import flowy_events  # noqa: E402
import flowy_schedule  # noqa: E402
import flowy_schedule_inputs  # noqa: E402

CONFIG = {"timeout": 30, "max_actions": 60, "checks": ["unit"], "reviewers": ["reviewer"]}
OK = {"branch": ("branch-ready", {}), "tests": ("tests-written", {}), "red": ("red-ok", {}),
      "commit-tests": ("committed", {}), "implement": ("implemented", {}), "generate": ("generated", {}),
      "check": ("checks-passed", {"result": "GATE-OK"}), "gate": ("checks-passed", {"result": "GATE-OK"}),
      "commit": ("committed", {}), "review": ("review-done", {"findings": []}),
      "verify": ("verified", {"verdicts": [{"id": "f1", "verdict": "CONFIRMED", "path": "a.py"}]}),
      "fix": ("fixed", {"unresolved": []}), "ship": ("shipped", {"pr": 7}), "ci": ("ci-passed", {}),
      "final": ("final-checked", {"ok": True}), "decider": ("decided", {"decision": "fail"})}
_codes = {}


def load(name):
    """bin/<name> as a fresh module; the source is compiled once per process."""
    loader = importlib.machinery.SourceFileLoader(f"world_{name.replace('-', '_')}", str(BIN / name))
    if name not in _codes:
        _codes[name] = loader.get_code(loader.name)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    exec(_codes[name], module.__dict__)
    return module


def done(argv, code=0, out="", err=""):
    return subprocess.CompletedProcess(argv, code, out, err)


class Killed(BaseException):
    """The tick process died at a hook point: nothing after it runs, its locks are released."""


class Runner:
    """What `Popen` of `flowy-tick --run` returns."""

    def __init__(self, pid, args):
        self.pid, self.args = pid, args

    def poll(self):
        return None


def queue_request(feature, home, kind, payload):
    """Write an open request record into state.json as the `request` branch of bin/flowy-state builds it
    (no refusal of a tick task, which `flowy-state request` now makes); returns its id `r<k>`."""
    state = read_state(feature, home=home)
    requests = state.setdefault("requests", [])
    payload = dict(payload)
    if kind in flowy_schedule.REQUEST_KINDS:  # what the request saw under the lock
        task = state["tasks"][str(payload["task"])]
        seen = {"attempt": task.get("attempt") or 0, "stopped": flowy_schedule.stopped(task)}
        dead = flowy_actions.dead_actions(pathlib.Path(feature) / "tasks" / str(payload["task"]),
                                          (flowy_events.active_flow(task) or {}).get("open"), task.get("attempt") or 0)
        if dead:
            seen["dead"] = dead
        payload["seen"] = seen
    rid = f"r{len(requests) + 1}"
    requests.append({"id": rid, "kind": kind, "payload": payload, "status": "open",
                     "since": datetime.datetime.now().isoformat(timespec="seconds")})
    write_state(feature, state, home=home)
    return rid


class World:
    """A feature whose task 3 has a plan; `flow=True` starts its flow (one open `branch` action)."""

    def __init__(self, case, flow=True):
        tmp = tempfile.TemporaryDirectory(prefix="flowy-tick-world-")
        case.addCleanup(tmp.cleanup)
        self.t = pathlib.Path(tmp.name).resolve()
        self.ws_dir = self.t / "workspaces" / "ws"
        self.ws_dir.mkdir(parents=True)
        use_wsroot(case, self.t / "workspaces")  # the workspace is registered: flowy-state fails closed otherwise
        self.feature = self.ws_dir / "features" / "demo"
        self.task = self.feature / "tasks" / "3"
        self.task.mkdir(parents=True)
        (self.task / "0_plan.md").write_text(PLAN)
        self.worktree = self.t / "wt"
        self.worktree.mkdir()
        write_state(self.feature, {"feature": "demo", "stage": "in-progress", "repo": str(self.worktree), "needs": [], "requests": [],
             "tasks": {"3": {"stage": "implementation", "worktree": str(self.worktree)}}}, home=self.t)
        self.case = case
        self.env = {"PATH": os.environ["PATH"], "HOME": str(self.t), "FLOWY_TEST": "1", "FLOWY_WS": "ws",
                    "FLOWY_TICK_FAKE": "fake-agent", "FLOWY_RUNTIME": "harness", "FLOWY_NOTIFY": "off",
                    "FLOWY_SYNC_NO_FEATURE_PR": "1"}
        self.queue, self.live, self.table = [], set(), {}
        self.specs, self.log, self.released, self.hooks, self.gh = [], [], set(), {}, {}
        self.coordinators = set()
        self.log_calls = []  # ("task-step", argv), ("state", argv), ("action", argv) in call order
        self.task_steps, self.continue_answer = [], None  # the `flowy-task-step worktree --continue` calls and their answer
        self.pids = itertools.count(1000)
        self.configure()
        if flow:
            self.state("flow-start", "3", "--config", json.dumps(CONFIG))

    # -- setup

    def configure(self, runner="tick", max_fixes=None, steps=("lint", "build", "unit"), legacy=False, cap=None):
        """A workspace with check commands, `engine` (None: unset; legacy: `planning.runner`) and `tick.max_fixes`."""
        config = {"commands": {name: "true" for name in steps}}
        if runner is not None:
            config.update({"planning": {"runner": runner}} if legacy else {"engine": runner})
        if max_fixes is not None:
            config["tick"] = {"max_fixes": max_fixes}
        if cap is not None:
            config.setdefault("planning", {})["max_parallel_tasks"] = cap
        (self.ws_dir / "flowy.yaml").write_text(json.dumps(config))
        self.store_engine(runner)

    def store_engine(self, runner):
        """The feature's engine is the stored one (ADR 0080): the configured runner is written into state.json too;
        a value that is neither model nor tick leaves the stored engine as it is."""
        state = self.read()
        if runner is None:
            state.pop("engine", None)
        elif runner in ("model", "tick"):
            state["engine"] = runner
        else:
            return
        write_state(self.feature, state, home=self.t)

    def behave(self, **table):
        """Per kind (or `<n>:<kind>` through **{...}) a list of steps, one per call (the last repeats): None (success), "none" (no result),
        "wait" (success after `release`), or (type, data). `broken` lists kinds whose spec fails."""
        self.table = {k.replace("_", "-"): v for k, v in table.items()}

    def todo(self, **configuration):
        """Make task 3 one that was never started."""
        self.configure(**configuration)
        state = self.read()
        for key in ("flow", "attempt", "handled", "runner", "plan_hash"):
            state["tasks"]["3"].pop(key, None)
        state["tasks"]["3"]["stage"] = "todo"
        write_state(self.feature, state, home=self.t)
        (self.feature / "events.jsonl").unlink(missing_ok=True)

    def release(self, n=None):
        """Waiting agents of task n (None: of every task) may answer."""
        self.released.add(n if n is None else str(n))

    def agterm(self, cap=2):
        """The runtime is agterm and `planning.max_parallel_tasks` is `cap`."""
        self.env.update(FLOWY_RUNTIME="agterm", AGTERM_ENABLED="1")
        self.configure(cap=cap)

    def add_task(self, n, depends=(), pr=None, stage="todo"):
        """Register task n with a plan file; `pr` sets the PR number."""
        folder = self.feature / "tasks" / str(n)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "0_plan.md").write_text(PLAN.replace("task: 3", f"task: {n}"))
        fields = [f"stage={stage}", f"title=Task {n}"]
        if depends:
            fields.append("depends=" + ",".join(str(d) for d in depends))
        if pr:
            fields.append(f"pr={pr}")
        self.state("task", str(n), *fields)

    def adopt_without_worktree(self):
        """The feature is adopted on this device and task 3 has no worktree recorded here."""
        import flowy_statefile
        local = json.loads(flowy_statefile.local_path(self.feature).read_text())
        local["adopted"] = "2027-01-01T00:00:00Z"
        local["tasks"]["3"].pop("worktree", None)
        flowy_statefile.local_path(self.feature).write_text(json.dumps(local, indent=1) + "\n")

    def alone(self):
        """Task 3 of the fixture is out of the way, as tests.tick_case does: tests add their own tasks."""
        self.state("task", "3", "stage=merged")

    # -- the fakes

    def run(self, argv, *args, **kwargs):
        argv = [str(a) for a in argv]
        name = pathlib.Path(argv[0]).name
        if name == "flowy-state":
            self.log_calls.append(("state", argv))
            env = kwargs.get("env")
            with mock.patch.object(flowy_schedule_inputs, "_warned", False):  # a process of its own warns again
                try:
                    r = run_state(argv[1], *argv[2:], env=dict(os.environ) if env is None else env,
                                  tools=self.tools(), clock=getattr(self, "clock", None))
                except Exception as exc:  # as a process: a traceback and exit 1
                    return done(argv, 1, "", f"{type(exc).__name__}: {exc}\n")
            return done(argv, r.returncode, r.stdout, r.stderr)
        if name == "flowy":
            return self.flowy(argv)
        if (name == "flowy-task-step" or any(a.endswith("flowy-task-step") for a in argv[:2])) and "worktree" in argv and "--continue" in argv:
            self.task_steps.append(argv)
            self.log_calls.append(("task-step", argv))
            if self.continue_answer is not None:
                return done(argv, *self.continue_answer)
            n = pathlib.Path(argv[argv.index("--task-dir") + 1]).name
            self.state("task", n, f"worktree={self.worktree}")  # as the real step records it
            return done(argv, 0, f"{self.worktree}\n")
        if name == "yq":
            return self.yq(argv)
        if name == "gh":
            return self.gh_answer(argv)
        if name == "git":
            return done(argv, 128, "", "fatal: not a git repository\n")
        if len(argv) > 1 and argv[1].endswith("flowy-task-view"):
            return done(argv, 0, "page\n")
        if name == "fake-agent":
            kind, action = argv[2], argv[4]
            if kind in self.table.get("broken", []):
                return done(argv, 1, "", "fake builder failed\n")
            self.specs.append((kind, action))
            return done(argv, 0, json.dumps({"argv": ["fake-agent", "agent", kind], "cwd": str(self.feature),
                                             "grace": 0, "name": kind}))
        if name == "flowy-action" and argv[1] == "recover":
            return done(argv)
        if name == "flowy-action" and argv[1] == "run":
            self.log_calls.append(("action", argv))
            return self.agent(argv)
        raise AssertionError(f"unexpected subprocess call: {argv}")

    def tools(self):
        flowy = lambda argv, kw: self.flowy(argv)
        return {"flowy": flowy, str(BIN / "flowy"): flowy, "yq": lambda argv, kw: self.yq(argv),
                "gh": lambda argv, kw: self.gh_answer(argv)}

    def gh_answer(self, argv):
        """`gh pr view <n> --json ...` from `self.gh` ({"<n>": "MERGED"}, OPEN when missing)."""
        if argv[1:3] != ["pr", "view"]:
            return done(argv, 1, "", "gh: unexpected call\n")
        return done(argv, 0, json.dumps({"state": self.gh.get(argv[3], "OPEN"), "mergedAt": None}))

    def flowy(self, argv):
        """`flowy runtime` and `flowy ws <key>` answered from the workspace's flowy.yaml."""
        if argv[1:2] == ["runtime"]:
            return done(argv, 0, self.env["FLOWY_RUNTIME"] + "\n")
        answers = {"features": self.ws_dir / "features", "dir": self.ws_dir, "repo": self.worktree}
        key = argv[2]
        if key == "effective_agent_accounts":
            return done(argv, 0, json.dumps({"claude": ["default"]}))
        if key.startswith("github."):  # no token command, no override: gh uses its own login
            return done(argv, 0, "\n")
        if key in answers:
            return done(argv, 0, f"{answers[key]}\n")
        config = json.loads((self.ws_dir / "flowy.yaml").read_text())
        if key == "engine":
            value, warning = config.get("engine"), ""
            if value is None and "planning" in config:
                value, warning = config["planning"].get("runner"), "planning.runner is deprecated, use engine\n"
            if value is not None and value not in ("model", "tick"):
                return done(argv, 1, "", f"flowy: invalid engine '{value}' (allowed values: model, tick)\n")
        else:
            section, _, name = key.partition(".")
            value, warning = (config.get(section) or {}).get(name, 3 if key == "tick.max_fixes" else None), ""
        if value is None:
            return done(argv, 1, "", f"flowy: {key} not set\n")
        return done(argv, 0, f"{value}\n", warning)

    def yq(self, argv):
        data = json.loads(pathlib.Path(argv[-1]).read_text())
        for part in filter(None, argv[-2].split(".")):
            data = (data or {}).get(part)
        return done(argv, 0, json.dumps(data))

    def popen_class(self):
        """A stand-in for `subprocess.Popen` that can be subclassed, as flowy-action does."""
        world = self

        class Popen:
            def __new__(cls, argv, *args, **kwargs):
                return world.popen(argv)

        return Popen

    def popen(self, argv):
        runner = Runner(next(self.pids), [str(a) for a in argv])
        self.live.add(runner.pid)
        self.queue.append(runner)
        return runner

    def agent(self, argv):
        """`flowy-action run`: claim the action and record what the fake agent answered."""
        fdir, n, action_id = pathlib.Path(argv[2]), argv[3], argv[4]
        task = self.read()["tasks"][n]
        action = flowy_events.open_action(task, action_id)
        if action is None:
            return done(argv, 0, "STOPPED\n")
        folder = fdir / "tasks" / n / ".run" / "actions" / action_id
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "claim.json").write_text(json.dumps({"spawn": f"test-{action_id}"}))
        kind = action["kind"]
        step = self.step_of(n, kind)
        self.log.append((n, kind, task.get("stage")))
        pr = 7 if n == "3" else 100 + int(n)
        if kind == "branch":
            self.state("task", n, "stage=implementation")
        if kind == "ship":
            self.state("task", n, "stage=pr-review", f"pr={pr}")
        held = {"folder": folder, "action": action, "attempt": task.get("attempt", 0), "spawn": f"test-{action_id}"}
        type_, data = ("agent-exited", {"code": 0}) if step == "none" else (step if step not in (None, "wait") else OK[kind])
        if kind == "ship" and step in (None, "wait"):
            data = {"pr": pr}
        with contextlib.redirect_stdout(io.StringIO()):
            code = load("flowy-action").record(fdir, n, held, type_, data)
        return done(argv, code)

    def step_of(self, n, kind):
        steps = self.table.get(f"{n}:{kind}") or self.table.get(kind) or [None]
        return steps[min(self.agents_of(n).count(kind), len(steps) - 1)]

    @property
    def agents(self):
        return [kind for _, kind, _ in self.log]

    @property
    def stages(self):
        return [(kind, stage) for _, kind, stage in self.log]

    def agents_of(self, n):
        return [kind for number, kind, _ in self.log if number == str(n)]

    # -- running

    @contextlib.contextmanager
    def faked(self):
        with mock.patch.dict(os.environ, self.env, clear=True), mock.patch.object(subprocess, "run", self.run), \
                mock.patch.object(subprocess, "Popen", self.popen_class()), \
                mock.patch.object(flowy_schedule_inputs, "IN_PROCESS", False):  # `flowy ws` is answered by self.flowy
            yield

    def call(self, *args):
        """`flowy-tick demo *args` in this process; queued runners do not run."""
        out, err = io.StringIO(), io.StringIO()
        with self.faked(), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch.object(flowy_schedule_inputs, "_warned", False):
            module = load("flowy-tick")
            module.start_time = lambda pid: "started" if pid in self.live else ""
            module.hook = self.hook
            code = module.main(["demo", *args])
        return done(["flowy-tick", "demo", *args], code, out.getvalue(), err.getvalue())

    def hook(self, point):
        """A hook of the tick (`claimed`, `hashed`, `started`, `unlock`): run what the test put there, once."""
        action = self.hooks.pop(point, None)
        if action:
            action()

    def kill_at(self, point, *args):
        """`flowy-tick demo *args` that dies at the hook point."""
        def die():
            raise Killed(point)

        self.hooks[point] = die
        with self.case.assertRaises(Killed):
            self.call(*args)

    def run_runners(self):
        """Run every queued runner whose agent does not wait, and the runners their passes start."""
        for _ in range(200):
            ready = [r for r in self.queue if self.ready(r)]
            if not ready:
                return
            runner = ready[0]
            self.queue.remove(runner)
            r = self.call("--run", *runner.args[-2:])
            self.live.discard(runner.pid)
            self.case.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.case.fail("the flow did not settle")

    def ready(self, runner):
        n = runner.args[-2]
        action = flowy_events.open_action(self.read()["tasks"][n], runner.args[-1])
        if action is None or self.released & {None, n}:
            return True
        return self.step_of(n, action["kind"]) != "wait"

    def tick(self, *args, drain=True):
        r = self.call(*args)
        self.case.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        if drain:
            self.run_runners()
        return r

    def refused(self, *args):
        r = self.call(*args)
        self.case.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        return r

    def raw_state(self, *args, **env):
        with self.faked():
            return self.run([str(BIN / "flowy-state"), str(self.feature), *args], env={**self.env, **env})

    def state(self, *args):
        with self.faked():
            r = self.run([str(BIN / "flowy-state"), str(self.feature), *args])
        self.case.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def request(self, kind, payload):
        """Queue an open request straight into state.json (as `flowy-state request` records it); returns its id."""
        return queue_request(self.feature, self.t, kind, payload)

    # -- observations

    def read(self):
        return read_state(self.feature, home=self.t)

    def task_state(self, n=3):
        return self.read()["tasks"][str(n)]

    def step(self, n):
        return (self.task_state(n).get("flow") or {}).get("step")

    def active(self, n):
        """The flow of task n has started and not ended."""
        return self.step(n) is not None and self.step(n) not in flowy_events.ENDED_STEPS

    def started(self, n):
        task = self.task_state(n)
        return task.get("runner") == "tick" and task.get("attempt") == 1 and bool(task.get("flow"))

    def untouched(self, n):
        task = self.task_state(n)
        return not (task.get("flow") or task.get("attempt") or task.get("run") or task.get("runner"))

    def needs(self, prefix=""):
        return [n for n in self.read()["needs"] if n["id"].startswith(prefix)]

    def need(self, need_id):
        found = [n for n in self.needs() if n["id"] == need_id]
        self.case.assertLessEqual(len(found), 1, found)
        return found[0] if found else None

    def flow(self):
        return self.task_state()["flow"]

    def set_task(self, **fields):
        state = self.read()
        state["tasks"]["3"].update(fields)
        write_state(self.feature, state, home=self.t)

    def events(self, kind=None):
        return [r for r in flowy_events.read_events(self.feature) if kind is None or r["type"] == kind]

    def snapshot(self):
        log = self.feature / "events.jsonl"
        return (self.feature / "state.json").read_bytes(), log.read_bytes() if log.exists() else b""  # raw-state-ok

    def claims(self):
        return sorted(str(p) for p in (self.task / ".run" / "actions").glob("*/claim.json"))

    def post(self, type_, data):
        """Record the result of the only open action, as a launcher would."""
        (action,) = self.flow()["open"]
        attempt = self.task_state()["attempt"]
        event_id = flowy_events.action_event_id("3", attempt, action["id"])
        self.state("event", json.dumps({
            "v": "1.1", "id": event_id, "feature": "demo", "task": "3", "attempt": attempt, "type": type_,
            "producer": {"role": "launcher", "session": "test"}, "ts": "2026-12-20T00:00:00",
            "action": action["id"], "data": data}))
        return event_id
