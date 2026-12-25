"""`flowy-tick`: lock, pass, launch and stages, run as subprocesses with fake agents (ADR 0025).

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
    if kind in table.get("broken", []):
        sys.exit("fake builder failed")
    print(json.dumps({{"argv": [sys.argv[0], "agent", kind], "cwd": FEATURE, "grace": 0, "name": kind}}))
    sys.exit(0)

kind = sys.argv[2]
log = T / "agents.log"
calls = [l.split()[0] for l in log.read_text().splitlines()] if log.exists() else []
task = json.loads((pathlib.Path(FEATURE) / "state.json").read_text())["tasks"]["3"]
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
pathlib.Path(os.environ["FLOWY_RESULT"]).write_text(json.dumps({{"type": type_, "data": data}}))
'''


@unittest.skipUnless(HAS_YQ, "yq is required")
class TickTest(Fixture, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._template = cls("test_pass_is_idempotent")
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

    def drive(self, *results):
        """Post and decide results without agents."""
        for type_, data in results:
            self.post(type_, data)
            self.state("decide", "3")

    def set_task(self, **fields):
        path = self.feature / "state.json"
        state = json.loads(path.read_text())
        state["tasks"]["3"].update(fields)
        path.write_text(json.dumps(state))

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

    def todo(self, runner="tick", max_fixes=None, steps=("lint", "build", "unit"), legacy=False):
        """A fresh fixture whose task 3 was never started."""
        self.fresh()
        self.configure(runner, max_fixes, steps, legacy=legacy)
        path = self.feature / "state.json"
        state = json.loads(path.read_text())
        for key in ("flow", "attempt", "handled", "runner", "plan_hash"):
            state["tasks"]["3"].pop(key, None)
        state["tasks"]["3"]["stage"] = "todo"
        path.write_text(json.dumps(state))
        (self.feature / "events.jsonl").unlink(missing_ok=True)

    def plan_hash(self):
        return hashlib.sha256((self.task / "0_plan.md").read_bytes()).hexdigest()

    def snapshot(self):
        log = self.feature / "events.jsonl"
        return (self.feature / "state.json").read_bytes(), log.read_bytes() if log.exists() else b""

    def raw_state(self, *args, **env):
        return subprocess.run([str(self.fh / "bin" / "flowy-state"), str(self.feature), *args], cwd=self.repo,
                              env={**self.env, **env}, capture_output=True, text=True, timeout=WAIT)

    def refused_unchanged(self, *args, says=(), process=False):
        before = self.snapshot()
        r = self.refused(*args, process=process)
        self.assertNotIn("not implemented", r.stderr)
        for text in says:
            self.assertIn(text, r.stderr)
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.claims(), [])
        return r

    def needs(self):
        return json.loads((self.feature / "state.json").read_text())["needs"]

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

    def final_rows(self):
        rows = [json.loads(line) for line in self.state("events").stdout.splitlines()]
        return [row for row in rows if row["id"].startswith("flow-")]

    # --- tests

    def test_runner_values(self):
        for runner, named in ((None, "model"), ("model", "model"), ("bogus", "bogus")):
            with self.subTest(runner):
                self.todo(runner)
                self.refused_unchanged("--task", "3", says=("engine", named), process=True)
                if runner == "bogus":
                    self.assertIn("allowed values: model, tick", self.refused("--task", "3", process=True).stderr)

    def test_invalid_engine_fails_the_plain_tick_and_the_any_wait(self):
        self.todo("bogus")
        before = self.snapshot()
        r = subprocess.run(self.command(), cwd=self.repo, env=self.env, capture_output=True, text=True, timeout=WAIT)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("bogus", r.stderr)
        self.assertEqual((self.snapshot(), self.claims()), (before, []))
        w = self.raw_state("wait", "--any", "--timeout", "1")
        self.assertEqual(w.returncode, 1, w.stdout + w.stderr)
        self.assertIn("bogus", w.stderr)

    def test_legacy_plain_tick_forwards_the_warning_once(self):
        self.todo("tick", legacy=True)
        self.behave(branch=["wait"])
        r = self.tick(process=True)
        self.assertEqual(r.stderr.count("planning.runner is deprecated, use engine"), 1, r.stderr)

    def test_legacy_planning_runner_starts_with_one_warning(self):
        self.todo("tick", legacy=True)  # `planning:\n  runner: tick`, no top-level engine
        self.behave(branch=["wait"])
        r = self.tick("--task", "3", process=True)
        self.until(lambda: len(self.claims()) == 1 and self.agents() == ["branch"], "the branch claim")
        self.assertEqual(self.task_state()["runner"], "tick")
        warning = "planning.runner is deprecated, use engine"
        self.assertEqual(r.stderr.count(warning), 1, r.stderr)

    def test_start_records_runner_and_launches(self):
        self.todo()
        self.behave(branch=["wait"])
        self.tick("--task", "3")
        self.until(lambda: len(self.claims()) == 1 and self.agents() == ["branch"], "the branch claim")
        task = self.task_state()
        self.assertEqual((task["runner"], task["attempt"], task["plan_hash"]), ("tick", 1, self.plan_hash()))
        config = task["flow"]["config"]
        self.assertEqual((config["timeout"], config["max_actions"], config["level"]), (3600, 48, "standard"))
        self.assertEqual(config["max_fixes"], 3)
        self.assertEqual(config["checks"], ["lint", "build", "unit"])
        self.assertEqual(config["reviewers"][0], "reviewer")
        r = self.refused("--task", "3")
        self.assertIn("already running", r.stderr)
        self.assertEqual((self.task_state()["attempt"], len(self.claims())), (1, 1))
        (self.t / "release").write_text("")
        self.ended("done")
        r = self.refused("--task", "3")
        self.assertIn("runner=model", r.stderr)
        self.assertEqual(self.task_state()["attempt"], 1)

    def test_start_max_fixes_setting(self):
        with self.subTest("tick.max_fixes: 5 raises the action limit by 6 per unit above 3 plus the recheck term"):
            self.todo(max_fixes="5")
            self.behave(branch=["wait"])
            self.tick("--task", "3")
            self.until(lambda: len(self.claims()) == 1, "the branch claim")
            config = self.task_state()["flow"]["config"]
            self.assertEqual((config["max_fixes"], config["max_actions"]), (5, 64))
        with self.subTest("four checks at the default limit cover an always-failing CI (52 actions)"):
            self.todo(steps=("lint", "build", "unit", "integration"))
            self.behave(branch=["wait"])
            self.tick("--task", "3")
            self.until(lambda: len(self.claims()) == 1, "the branch claim")
            config = self.task_state()["flow"]["config"]
            self.assertEqual((config["max_fixes"], len(config["checks"]), config["max_actions"]), (3, 4, 52))
        with self.subTest("a limit below 3 keeps the base action limit plus the recheck term"):
            self.todo(max_fixes="1")
            self.behave(branch=["wait"])
            self.tick("--task", "3")
            self.until(lambda: len(self.claims()) == 1, "the branch claim")
            config = self.task_state()["flow"]["config"]
            self.assertEqual((config["max_fixes"], config["max_actions"]), (1, 44))
        for text in ("0", "11", "-1", "true", "3.0", '""', "abc", "2.5"):
            with self.subTest(refused=text):
                self.todo(max_fixes=text)
                self.refused_unchanged("--task", "3", says=("tick.max_fixes",))
                self.assertNotIn("runner", self.task_state())

    def test_start_refused_dependency(self):
        self.todo()
        self.state("task", "2", "stage=pr-review")
        self.state("task", "3", "depends=2")
        self.refused_unchanged("--task", "3", says=("depend",))
        self.assertEqual(json.loads((self.feature / "state.json").read_text()).get("requests", []), [])
        for stage in ("merged", "released"):
            with self.subTest(stage):
                self.todo()
                self.behave(branch=["wait"])
                self.state("task", "2", "stage=todo")
                self.state("task", "3", "depends=2")
                path = self.feature / "state.json"
                state = json.loads(path.read_text())
                state["tasks"]["2"]["stage"] = stage
                path.write_text(json.dumps(state))
                self.tick("--task", "3")
                self.assertEqual(self.task_state()["runner"], "tick")

    def test_start_refused_approval(self):
        for need in ("approve-plan", "plan-ok"):
            with self.subTest(need):
                self.todo()
                self.state("need", need, "approve 1_plan.md")
                self.refused_unchanged("--task", "3", says=(need,))

    def test_started_model_task_refused(self):
        for fields in ({"attempt": 1}, {"stage": "implementation"}):
            with self.subTest(**fields):
                self.todo()
                self.set_task(**fields)
                self.refused_unchanged("--task", "3", says=("model",))

    def test_runner_kept(self):
        self.todo()
        self.behave(branch=[["blocked", {"text": "no access", "cause": "scope"}], None])
        self.tick("--task", "3")
        self.ended("blocked")
        self.configure("model")
        with open(self.task / "0_plan.md", "a") as f:
            f.write("\nchanged\n")
        self.tick("--task", "3")
        self.ended("done")
        task = self.task_state()
        self.assertEqual((task["runner"], task["attempt"], task["plan_hash"]), ("tick", 2, self.plan_hash()))

    def test_runner_ownership(self):
        self.set_task(runner="tick")
        for step in ("branch", "waiting"):
            with self.subTest(step):
                self.set_task(flow={**self.flow(), "step": step})
                for args in (("attempt", "3"), ("task", "3", "runner=model")):
                    before = self.snapshot()
                    r = self.raw_state(*args)
                    self.assertNotEqual(r.returncode, 0, (args, r.stdout))
                    self.assertEqual(self.snapshot(), before, args)
        self.set_task(flow={**self.flow(), "step": "branch"})
        self.drive(("blocked", {"text": "no access", "cause": "scope"}))
        self.assertEqual(self.flow()["step"], "blocked")
        self.assertNotEqual(self.raw_state("attempt", "3").returncode, 0)  # still a tick task
        self.assertNotEqual(self.raw_state("task", "3", "runner=bogus").returncode, 0)
        self.state("task", "3", "runner=model")
        self.state("attempt", "3")
        self.assertEqual((self.task_state()["runner"], self.task_state()["attempt"]), ("model", 2))

    def test_second_tick_task_refused(self):
        self.configure()
        self.behave(branch=["wait"])
        self.set_task(runner="tick")
        folder = self.feature / "tasks" / "4"
        folder.mkdir()
        (folder / "0_plan.md").write_text((self.task / "0_plan.md").read_text().replace("task: 3", "task: 4"))
        self.state("task", "4", "stage=todo", "title=Next")

        def fourth():
            return json.loads((self.feature / "state.json").read_text())["tasks"]["4"]

        before = fourth()
        r = self.refused("--task", "4")
        self.assertIn("task 3", r.stderr)
        self.assertIn("1 of 1", r.stderr)  # the cap of the core path
        self.assertEqual(fourth(), before)
        self.drive(("blocked", {"text": "no access", "cause": "scope"}))
        self.tick("--task", "4")
        self.assertEqual((fourth()["runner"], fourth()["attempt"]), ("tick", 1))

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

    def test_question_need_and_answer(self):
        question = ["question", {"k": 2, "text": "and then?"}]
        self.ask(question, None)
        seen = []
        for k, answer in ((1, "use A"), (2, "then B")):
            self.asked(f"tq-3-{k}")
            (need,) = self.needs()
            self.assertEqual(need["task"], "3")
            self.assertEqual(need.get("reply"), "board")
            self.assertIs(need.get("poll"), True)
            self.assertIn("which one?" if k == 1 else "and then?", need["text"])
            self.tick()  # one need per continuation
            self.assertEqual([n["id"] for n in self.needs()], [f"tq-3-{k}"])
            continuation = self.flow()["continuation"]["id"]
            seen.append((flowy_events.action_event_id("3", 1, continuation, "answered"), answer))
            self.state("answer", f"tq-3-{k}", answer)
            self.tick()
            self.assertNotIn(f"tq-3-{k}", [n["id"] for n in self.needs()])
            self.assertIn(seen[-1][0], [e["id"] for e in self.events("answered")])
        self.ended("done")
        self.assertEqual(self.needs(), [])
        self.assertEqual([(e["id"], e["data"]["answer"]) for e in self.events("answered")], seen)
        self.assertEqual(self.agents().count("tests"), 3)

    def test_unanswered_launches_nothing(self):
        self.ask(None)
        self.asked("tq-3-1")
        claims, launched = self.claims(), self.launched()
        r = self.tick()
        self.assertIn("tq-3-1", r.stdout + r.stderr)
        self.assertEqual((self.claims(), self.launched()), (claims, launched))
        long = "x" * (flowy_events.MAX_TEXT + 1)
        path = self.feature / "state.json"  # `answer` refuses it now: seed an answer stored by an older version
        data = json.loads(path.read_text())
        data["needs"][0]["answer"] = long
        path.write_text(json.dumps(data))
        r = self.tick()
        self.assertIn("tq-3-1", r.stdout + r.stderr)
        self.assertIn(str(flowy_events.MAX_TEXT), r.stdout + r.stderr)
        self.assertEqual([(n["id"], n["answer"]) for n in self.needs()], [("tq-3-1", long)])
        self.assertEqual(self.events("answered"), [])
        self.assertEqual(self.flow()["step"], "waiting")
        self.assertEqual((self.claims(), self.launched()), (claims, launched))
        self.state("answer", "tq-3-1", "shorter")  # what the message asks for
        self.tick()
        self.assertEqual([e["data"]["answer"] for e in self.events("answered")], ["shorter"])

    def test_plan_review_level_reaches_the_config(self):
        self.todo()
        self.behave(branch=["wait"])
        plan = self.task / "0_plan.md"
        plan.write_text(plan.read_text().replace("review: standard", "review: heavy"))
        self.tick("--task", "3")
        config = self.flow()["config"]
        self.assertEqual(config["level"], "heavy")
        self.assertIn("security", " ".join(config["reviewers"]))

    def test_start_reads_dependencies_from_the_plan(self):
        table = ("## Tasks\n\n| # | Title | Depends | Base | Review | Branch |\n|---|---|---|---|---|---|\n"
                 "| 3 | three | 2 | main | standard | b |\n")
        self.todo()
        (self.feature / "1_plan.md").write_text(table)
        self.state("task", "2", "stage=todo")
        path = self.feature / "state.json"
        state = json.loads(path.read_text())
        state["tasks"]["3"].pop("depends", None)
        path.write_text(json.dumps(state))
        self.refused_unchanged("--task", "3", says=("depends on task 2",))
        self.behave(branch=["wait"])
        self.set_task(depends=[])  # an explicit empty list wins over the plan
        self.tick("--task", "3")
        self.assertEqual(self.task_state()["runner"], "tick")

    def test_refused_task_runs_the_handed_over_pass(self):
        self.todo()
        self.behave(branch=["wait"])
        self.tick("--task", "3")
        self.until(lambda: self.agents() == ["branch"], "the agent")
        event_id = self.post("branch-ready", {})
        self.again().touch()  # as a caller that found the lock busy
        self.behave(tests=["wait"])
        self.assertIn("already running", self.refused("--task", "3").stderr)
        self.assertIn(event_id, self.handled())
        self.assertFalse(self.again().exists())

    def test_continue_writes_the_plan_hash_first(self):
        self.todo()
        self.behave(branch=[["blocked", {"text": "no access", "cause": "scope"}]])
        self.tick("--task", "3")
        self.ended("blocked")
        script = self.fh / "bin" / "flowy-state"
        script.rename(script.with_name("flowy-state-real"))
        script.write_text('#!/bin/sh\ncase "$*" in *plan_hash=*) echo no >&2; exit 2;; esac\n'
                          f'exec "{script.with_name("flowy-state-real")}" "$@"\n')
        script.chmod(0o755)
        self.refused("--task", "3")
        self.assertEqual((self.flow()["step"], self.task_state()["attempt"]), ("blocked", 1))

    def test_need_is_dropped_with_its_flow(self):
        for name, fields in (("merged", {"stage": "merged"}), ("released", {"stage": "released"}),
                             ("closed", {"stage": "closed"}), ("moved on", {"attempt": 9}),
                             ("stopped", None)):
            with self.subTest(name):
                self.fresh()
                self.ask(None)
                self.asked("tq-3-1")
                if fields is None:
                    self.set_task(flow={**self.flow(), "step": "blocked"})
                else:
                    self.set_task(**fields)
                self.tick()
                self.assertEqual(self.needs(), [])
                self.assertEqual(self.events("answered"), [])

    def test_need_of_a_recorded_answer_is_closed(self):
        self.ask(None)
        self.asked("tq-3-1")
        self.state("answer", "tq-3-1", "use A")
        action, attempt = self.flow()["continuation"]["id"], self.task_state()["attempt"]
        self.state("event", json.dumps({  # as a tick killed before `done`
            "v": "1.1", "id": flowy_events.action_event_id("3", attempt, action, "answered"), "feature": "demo",
            "task": "3", "attempt": attempt, "type": "answered", "producer": {"role": "tick"},
            "ts": "2026-12-20T00:00:00", "action": action, "data": {"answer": "use A"}}))
        self.tick()
        self.ended("done")
        self.assertEqual(self.needs(), [])
        self.assertEqual(len(self.events("answered")), 1)

    def test_one_final_row(self):
        self.set_task(runner="tick")
        self.assertEqual(self.final_rows(), [])
        self.tick()
        self.ended("done")
        (row,) = self.final_rows()
        attempt = self.task_state()["attempt"]
        self.assertEqual((row["id"], row["task"], row["attempt"], row["type"], row["status"]),
                         (f"flow-3-{attempt}", "3", attempt, "done", "new"))
        self.assertEqual(row["data"]["pr"], 7)
        self.assertIn("text", row["data"])
        self.state("event-done", row["id"])
        self.assertEqual(self.final_rows(), [])
        shown = [json.loads(line) for line in self.state("events", "--all").stdout.splitlines()]
        self.assertEqual([(r["id"], r["status"]) for r in shown if r["id"].startswith("flow-")],
                         [(row["id"], "handled")])
        with self.subTest("a blocked task moved to model"):
            self.fresh()
            self.set_task(runner="tick")
            self.drive(("blocked", {"text": "no access", "cause": "scope"}))
            (row,) = self.final_rows()
            self.assertEqual((row["id"], row["type"]), ("flow-3-1", "blocked"))
            self.assertIn("no access", row["data"]["text"])
            self.state("task", "3", "runner=model")
            self.state("attempt", "3")
            self.assertEqual(self.final_rows(), [])

    def test_wait(self):
        def wait(seconds):
            self.env["FLOWY_WAIT"] = str(seconds)
            return subprocess.run(self.command("--wait", "3"), cwd=self.repo, env=self.env, capture_output=True,
                                  text=True, timeout=WAIT)

        with self.subTest("running, short timeout"):
            self.set_task(runner="tick")
            self.behave(branch=["wait"])
            r = wait(1)
            self.assertEqual(r.returncode, 124, r.stdout + r.stderr)
            self.assertIn("step: branch", r.stdout)
            self.until(lambda: self.agents() == ["branch"], "the agent")  # --wait ran a pass
        with self.subTest("done"):
            self.fresh()
            self.set_task(runner="tick")
            r = wait(WAIT - 10)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(self.flow()["step"], "done")
            self.assertIn("done", r.stdout)
            self.assertIn("7", r.stdout)
        with self.subTest("waiting"):
            self.fresh()
            self.ask(None)
            self.asked("tq-3-1")
            r = wait(WAIT - 10)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("waiting", r.stdout)
        with self.subTest("killed runner"):
            self.fresh()
            self.set_task(runner="tick")
            self.hold("run")
            self.tick(process=True)
            pid = self.reached("run")
            os.kill(pid, signal.SIGKILL)
            self.until(lambda: pid not in self.running(), "the runner to die")
            self.assertEqual(self.claims(), [])
            r = wait(WAIT - 10)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(self.flow()["step"], "done")
            self.assertEqual(self.agents().count("branch"), 1)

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

    def test_wait_reports_a_failed_pass(self):
        with self.subTest("an answer that cannot be recorded"):
            self.ask(None)
            self.asked("tq-3-1")
            path = self.feature / "state.json"  # `answer` refuses it now: seed an answer stored by an older version
            data = json.loads(path.read_text())
            data["needs"][0]["answer"] = "AKIA" + "0" * 16
            path.write_text(json.dumps(data))
            r = self.refused("--wait", "3", process=True)
            self.assertIn("credential", r.stderr)
        with self.subTest("recover fails"):
            self.fresh()
            self.set_task(runner="tick")
            self.behave(branch=["wait"])
            script = self.fh / "bin" / "flowy-action"
            guard = 'if __name__ == "__main__":'
            head, _, tail = script.read_text().rpartition(guard)
            write_exec(script, f'{head}{guard}\n    if sys.argv[1:2] == ["recover"]:\n'
                              f'        sys.exit("UNPROVEN")\n{tail}')
            self.env["FLOWY_WAIT"] = "1"
            self.assertIn("UNPROVEN", self.refused("--wait", "3", process=True).stderr)

    def test_wait_returns_waiting_only_with_its_need(self):
        self.ask(None)
        self.asked("tq-3-1")
        self.state("done", "tq-3-1")  # as between the `waiting` step and its need
        (self.feature / ".run").mkdir(exist_ok=True)
        with open(self.feature / ".run" / "tick.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            p = self.start_wait(WAIT - 10)
            with self.assertRaises(subprocess.TimeoutExpired):
                p.wait(timeout=2)
        out, err = p.communicate(timeout=WAIT)
        self.assertEqual(p.returncode, 0, out + err)
        self.assertIn("waiting", out)
        self.assertEqual([n["id"] for n in self.needs()], ["tq-3-1"])

    def test_action_agent_refused(self):
        self.state("need", "q1", "which?", "--task", "3")
        config = json.dumps(CONFIG)
        for args in (("answer", "q1", "A"), ("flow-start", "3", "--config", config), ("flow-continue", "3"),
                     ("decide", "3"), ("done", "q1"), ("need", "q2", "other?"), ("task", "3", "note=x"),
                     ("wait", "q1", "--timeout", "1"), ("claim-next",), ("claim-refuse", "3", "x"),
                     ("request", "start-task", '{"task": 3}'), ("request-done", "r1"), ("sync",), ("3", "sync"),
                     ("event", "--done", "q1", "{}")):
            with self.subTest(args[0]):
                before = self.snapshot()
                r = self.raw_state(*args, FLOWY_RESULT=str(self.t / "result.json"))
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("FLOWY_RESULT", r.stderr)
                self.assertEqual(self.snapshot(), before)
        self.state("answer", "q1", "A")  # without the variable nothing is refused

    def test_runner_that_fails_before_claim_is_relaunched(self):
        self.env["FLOWY_STATE_LOCK_TIMEOUT"] = "0.2"
        self.hold("run")
        self.tick(process=True)
        self.reached("run")
        log = self.task / ".run" / "tick.log"
        with open(self.feature / ".state.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            (self.hook / "run.go").write_text("")
            self.until(lambda: "flowy-action: lock busy" in log.read_text(), "the launcher to give up")
        self.ended("done")
        self.assertEqual(self.agents().count("branch"), 1)

    def test_launches_without_claim_are_bounded(self):
        (self.task / ".run").mkdir(exist_ok=True)
        (self.task / ".run" / "actions").write_text("")  # no launcher can claim
        self.tick()
        self.ended("blocked")
        (event,) = self.events("blocked")
        self.assertIn("without claiming", event["data"]["text"])
        self.assertEqual((self.task / ".run" / "tick.log").read_text().count("Traceback"), 3)

    def test_stop_is_written_once(self):
        self.post("blocked", {"text": "no access", "cause": "scope"})
        self.state("decide", "3")  # as a tick killed before the stage write
        self.tick()
        self.assertEqual((self.task_state()["stage"], self.task_state()["note"]),
                         ("blocked", "developer required: no access"))
        for stage, note in (("pr-review", ""), ("merged", "by hand"), ("released", "out")):
            with self.subTest(stage):
                self.set_task(stage=stage, note=note)
                self.tick()
                self.assertEqual((self.task_state()["stage"], self.task_state()["note"]), (stage, note))

    def test_merged_task_keeps_its_stage(self):
        self.post("blocked", {"text": "no access", "cause": "scope"})
        self.state("decide", "3")
        self.set_task(stage="merged")
        self.tick()
        self.assertEqual(self.task_state()["stage"], "merged")

    def test_continue_sets_stage(self):
        cases = {"implement": "implementation", "ci": "pr-review"}
        for i, (kind, stage) in enumerate(cases.items()):
            with self.subTest(kind):
                if i:
                    self.fresh()
                self.behave(**{kind: [["blocked", {"text": "no access", "cause": "scope"}], None]})
                self.tick()
                self.ended("blocked")
                before = len(self.agents())
                self.state("flow-continue", "3")
                self.tick()
                self.ended("done")
                seen = [line.split() for line in self.lines("agents.log")][before:]
                self.assertEqual(seen[0], [kind, stage])
                self.assertNotIn("blocked", [s for _, s in seen])
                self.assertEqual((self.task_state()["stage"], self.task_state()["note"]), ("pr-review", ""))

    def test_note_is_from_the_event_that_stopped(self):
        self.set_task(flow=None)
        self.state("flow-start", "3", "--config", json.dumps({**CONFIG, "checks": ["unit", "lint"]}))
        self.drive(("branch-ready", {}), ("tests-written", {}), ("red-ok", {}), ("committed", {}),
                   ("implemented", {}), ("generated", {}))
        self.post("blocked", {"text": "no access", "cause": "scope"}, 0)
        self.post("checks-passed", {"result": "GATE-OK"}, 1)
        self.tick()
        self.assertEqual(self.task_state()["note"], "developer required: no access")

    def test_note_names_left_paths(self):
        self.drive(("branch-ready", {}), ("tests-written", {}), ("red-ok", {}))
        self.post("committed", {"left": ["foo.py", "bar.py"]})
        self.tick()
        self.assertEqual(self.task_state()["note"], "developer required: left foo.py, bar.py")

    def test_recover_failure_exits_1(self):
        self.behave(branch=["wait"])
        script = self.fh / "bin" / "flowy-action"
        guard = 'if __name__ == "__main__":'
        head, _, tail = script.read_text().rpartition(guard)
        write_exec(script, f'{head}{guard}\n    if sys.argv[1:2] == ["recover"]:\n'
                          f'        sys.exit("UNPROVEN")\n{tail}')
        r = self.refused()
        self.assertIn("UNPROVEN", r.stderr)
        self.until(lambda: self.agents() == ["branch"], "the agent")

    def test_finished_feature_is_refused(self):
        path = self.feature / "state.json"
        for stage in ("released", "closed"):
            with self.subTest(stage):
                state = json.loads(path.read_text())
                state["stage"] = stage
                path.write_text(json.dumps(state))
                before = path.read_bytes()
                self.assertIn(stage, self.refused().stderr)
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(self.lines("specs.log"), [])

    def test_busy_lock_sets_again(self):
        self.behave(tests=["wait"])
        event_id = self.post("branch-ready", {})
        (self.feature / ".run").mkdir(exist_ok=True)
        with open(self.feature / ".run" / "tick.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.tick(process=True)
            self.assertTrue(self.again().exists())
            self.assertNotIn(event_id, self.handled())
            self.assertEqual(self.lines("specs.log"), [])
        self.tick(process=True)
        self.assertIn(event_id, self.handled())
        self.assertFalse(self.again().exists())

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

    def test_pass_is_idempotent(self):
        self.behave(branch=["wait"])
        self.tick()
        self.until(lambda: self.agents() == ["branch"], "the agent")
        before = [(self.feature / name).read_bytes() for name in ("state.json", "events.jsonl")]
        claims, launched = self.claims(), self.launched()
        self.tick()
        self.tick()
        self.assertEqual([(self.feature / name).read_bytes() for name in ("state.json", "events.jsonl")], before)
        self.assertEqual((self.claims(), self.launched()), (claims, launched))
        self.assertEqual((len(claims), self.agents()), (1, ["branch"]))

    def test_one_call_reaches_done(self):
        self.tick()
        self.ended("done")
        self.assertEqual(self.agents(), ["branch", "tests", "red", "commit-tests", "implement", "generate",
                                         "check", "gate", "commit", "review", "ship", "ci", "final"])

    def test_failures_reach_end(self):
        major = ["review-done", {"findings": [FINDING]}]
        cases = {
            "checks": ({"gate": [["checks-failed", {"failed": ["unit"]}]]}, "failed", "validation limit"),
            "verify": ({"review": [major], "fix": [["fixed", {"unresolved": ["f1"]}]]}, "blocked", "review limit"),
            "ship": ({"ship": [["blocked", {"text": "no PR URL", "cause": "metadata"}]]}, "blocked", "no PR URL"),
            "ci": ({"ci": [["ci-failed", {"text": "boom"}]]}, "failed", "validation limit"),
        }
        for i, (name, (table, stage, note)) in enumerate(cases.items()):
            with self.subTest(name):
                if i:
                    self.fresh()
                self.behave(**table)
                self.tick()
                self.ended(stage)
                task = self.task_state()
                self.assertEqual(task["stage"], stage)
                self.assertIn(self.flow()["reason"], task["note"])
                self.assertIn(note, task["note"])

    def test_bad_spec_blocks(self):
        with self.subTest("the builder raises"):
            del self.env["FLOWY_TICK_FAKE"]
            (self.task / "0_plan.md").unlink()
            self.tick()
            self.ended("blocked")
            self.tick()
            (event,) = self.events("blocked")
            self.assertEqual(event["data"]["cause"], "metadata")
            self.assertEqual(self.task_state()["stage"], "blocked")
            self.assertIn("0_plan.md", self.task_state()["note"])
            self.assertEqual(self.claims(), [])
        with self.subTest("run exits 2"):
            self.fresh()
            (action,) = self.flow()["open"]
            specs = self.task / ".run" / "specs"
            specs.mkdir(parents=True)
            (specs / f"{action['id']}.json").write_text('{"argv": []}')
            self.tick("--run", "3", action["id"], process=True)
            self.ended("blocked")
            (event,) = self.events("blocked")
            self.assertEqual(event["data"]["cause"], "metadata")
            self.assertIn("argv", event["data"]["text"])
            self.assertEqual(self.task_state()["stage"], "blocked")
            self.assertEqual(self.agents(), [])
        with self.subTest("a decider spec fails"):
            self.fresh()
            self.behave(tests=[["question", {"k": 1, "text": "which?"}]], broken=["decider"])
            self.tick()
            self.ended("failed")
            self.tick()
            self.assertEqual(len(self.events("agent-exited")), 2)
            self.assertEqual(self.events("blocked"), [])
            self.assertEqual([l.split()[0] for l in self.lines("specs.log")].count("decider"), 2)
            self.assertEqual(self.task_state()["stage"], "failed")
            self.assertIn("retry limit", self.task_state()["note"])

    def test_runner_killed_before_claim(self):
        self.hold("run")
        self.tick(process=True)
        pid = self.reached("run")
        os.kill(pid, signal.SIGKILL)
        self.until(lambda: pid not in self.running(), "the runner to die")
        self.assertEqual(self.claims(), [])
        self.tick()
        self.ended("done")
        self.assertEqual(self.agents().count("branch"), 1)

    def test_stage_mapping(self):
        self.behave(review=[["review-done", {"findings": [FINDING]}]],
                    ci=[["ci-failed", {"text": "boom"}], None])
        self.tick()
        self.ended("done")
        seen = [tuple(line.split()) for line in self.lines("agents.log")]
        first_ship = [kind for kind, _ in seen].index("ship")
        before, after = seen[:first_ship], seen[first_ship + 1:]
        for kind, stage in before[1:]:
            want = "ai-review" if kind in ("review", "verify") else "implementation"
            self.assertEqual(stage, want, (kind, seen))
        self.assertEqual([k for k, _ in before if k in ("verify", "fix")], ["verify", "fix"])
        self.assertIn("fix", [k for k, _ in after])
        self.assertEqual({stage for _, stage in after}, {"pr-review"}, seen)
        with self.subTest("blocked with a note"):
            self.fresh()
            self.behave(implement=[["blocked", {"text": "no access", "cause": "scope"}]])
            self.tick()
            self.ended("blocked")
            self.assertEqual((self.task_state()["stage"], self.task_state()["note"]),
                             ("blocked", "developer required: no access"))

    def test_closed_task_no_action(self):
        self.behave(branch=["wait"])
        self.tick()
        self.until(lambda: self.agents() == ["branch"], "the agent")
        path = self.feature / "state.json"
        state = json.loads(path.read_text())
        state["tasks"]["3"]["stage"] = "closed"
        path.write_text(json.dumps(state))
        (self.t / "release").write_text("")
        self.until(lambda: not self.running(), "the runner to end")
        self.tick()
        self.assertEqual((len(self.claims()), len(self.lines("specs.log")), self.agents()), (1, 1, ["branch"]))
        self.assertEqual(self.task_state()["stage"], "closed")

    def test_agent_exit_retries_then_fails(self):
        self.behave(branch=["none"])
        self.tick()
        self.ended("failed")
        self.assertEqual(self.agents(), ["branch", "branch"])
        self.assertEqual(len(self.events("agent-exited")), 2)
        self.assertEqual(self.task_state()["stage"], "failed")
        self.assertIn("retry limit", self.task_state()["note"])


if __name__ == "__main__":
    unittest.main()
