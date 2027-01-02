"""Shared case of the tick tests that run several tasks (ADR 0040): a fake agent per task, a fake `gh`, an agterm stub.

The module `tests.test_flowy_tick` is imported and its helpers are borrowed, as `tests/test_flowy_tick_sessions.py`
does; `TickTest` itself is never imported by name, which would run the whole slow file again.

- The fake agent takes the task number from FLOWY_TASK_DIR. `fake.json` maps a kind (or `<n>:<kind>`) to the steps of
  its calls: None (success), "none" (no result), "wait" (success once `release-<n>` or `release` exists) or
  [type, data]. Every call is a line `<n> <kind>` of agents.log; every spec a line `<n> <kind> <action>` of specs.log.
- The fake `gh` answers `pr view <n> --json ...` from `gh-states.json` ({"<n>": "MERGED"}, OPEN when missing), logs
  the number in gh.log and fails while `gh-fail` exists.
- The PR number of task n is 100 + n."""
import json
import shutil
import subprocess
import sys
import unittest

from tests import test_flowy_tick as tick_tests
from tests.helpers import BIN, write_exec
from tests.tick_world import queue_request
from tests.test_flowy_action_session import AGTERMCTL_STUB
from tests.test_flowy_task_worktree import HAS_YQ, PLAN, Fixture
from tests.state_helper import read_state, write_state

sys.path.insert(0, str(BIN))
import flowy_events  # noqa: E402

WAIT = tick_tests.WAIT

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
    note("specs.log", n + " " + kind + " " + action)
    print(json.dumps({{"argv": [sys.argv[0], "agent", kind], "cwd": FEATURE, "grace": 0, "name": kind}}))
    sys.exit(0)

kind = sys.argv[2]
n = pathlib.Path(os.environ["FLOWY_TASK_DIR"]).name
log = T / "agents.log"
calls = [l.split()[:2] for l in log.read_text().splitlines()] if log.exists() else []
note("agents.log", n + " " + kind)
steps = table.get(n + ":" + kind) or table.get(kind) or [None]
step = steps[min(calls.count([n, kind]), len(steps) - 1)]
if step == "none":
    sys.exit(0)
if step == "wait":
    end = time.monotonic() + 40
    while not ((T / ("release-" + n)).exists() or (T / "release").exists()) and time.monotonic() < end:
        time.sleep(0.005)
    if (T / "stop").exists():
        sys.exit(0)
    step = None
ENV = {{k: v for k, v in os.environ.items() if k != "FLOWY_RESULT"}}
if kind == "branch":
    subprocess.run([STATE, FEATURE, "task", n, "stage=implementation"], check=True, capture_output=True, env=ENV)
if kind == "ship":
    subprocess.run([STATE, FEATURE, "task", n, "stage=pr-review", "pr=" + str(100 + int(n))], check=True,
                   capture_output=True, env=ENV)
ok = {{"branch": ("branch-ready", {{}}), "tests": ("tests-written", {{}}), "red": ("red-ok", {{}}),
      "commit-tests": ("committed", {{}}), "implement": ("implemented", {{}}), "generate": ("generated", {{}}),
      "check": ("checks-passed", {{"result": "GATE-OK"}}), "gate": ("checks-passed", {{"result": "GATE-OK"}}),
      "commit": ("committed", {{}}), "review": ("review-done", {{"findings": []}}),
      "verify": ("verified", {{"verdicts": []}}),
      "fix": ("fixed", {{"unresolved": []}}), "ship": ("shipped", {{"pr": 100 + int(n)}}), "ci": ("ci-passed", {{}}),
      "final": ("final-checked", {{"ok": True}}), "decider": ("decided", {{"decision": "fail"}}),
      "pr-fix": ("pr-fixed", {{"changed": False}})}}
if kind == "pr-fix":  # the round file of the round, as the fixer writes it
    rounds = json.loads((pathlib.Path(FEATURE) / "state.json").read_text())["tasks"][n]["flow"]["pr_round"]["round"]  # raw-state-ok
    (pathlib.Path(os.environ["FLOWY_TASK_DIR"]) / "pr").mkdir(exist_ok=True)
    (pathlib.Path(os.environ["FLOWY_TASK_DIR"]) / "pr" / f"round-{{rounds}}.md").write_text("round\n")
type_, data = step or ok[kind]
result = pathlib.Path(os.environ["FLOWY_RESULT"])
part = result.with_name(result.name + ".part")  # whole or absent: the launcher reads with no grace
part.write_text(json.dumps({{"type": type_, "data": data}}))
os.replace(part, result)
'''

GH = r'''#!{python}
import json, os, pathlib, sys
root = pathlib.Path(os.environ["GH_DIR"])
argv = sys.argv[1:]
with open(root / "gh.log", "a") as f:
    f.write((argv[2] if argv[:2] == ["pr", "view"] else " ".join(argv)) + "\n")
if (root / "gh-fail").exists():
    sys.exit("gh: the fake is told to fail")
if argv[:2] != ["pr", "view"]:
    sys.exit("gh: unexpected call " + " ".join(argv))
states = json.loads((root / "gh-states.json").read_text()) if (root / "gh-states.json").exists() else {{}}
print(json.dumps({{"state": states.get(argv[2], "OPEN"), "mergedAt": None}}))
'''


@unittest.skipUnless(HAS_YQ, "yq is required")
class TickCase(Fixture, unittest.TestCase):
    copy_template = tick_tests.TickTest.copy_template
    command = tick_tests.TickTest.command
    tick = tick_tests.TickTest.tick
    refused = tick_tests.TickTest.refused
    start_tick = tick_tests.TickTest.start_tick
    until = tick_tests.TickTest.until
    running = tick_tests.TickTest.running
    stop_all = tick_tests.TickTest.stop_all
    lines = tick_tests.TickTest.lines
    hold = tick_tests.TickTest.hold
    reached = tick_tests.TickTest.reached
    again = tick_tests.TickTest.again

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._template = cls("runTest")  # a case with no test of its own: only the fixture is made
        cls._template.addCleanup = cls.addClassCleanup
        cls._template.make_fixture()
        (cls._template.fh / "docs").mkdir()
        shutil.copy2(flowy_events.SCHEMA_PATH, cls._template.fh / "docs" / flowy_events.SCHEMA_PATH.name)
        shutil.copytree(BIN.parent / "tui", cls._template.fh / "tui",  # `--task` and `claim-next` read the plan's deps
                        ignore=shutil.ignore_patterns("__pycache__"))

    def run_tick(self, *args):
        """`flowy-tick demo *args` as a real process (these cases lock, hold hooks and run `--pr-round`)."""
        return subprocess.run(self.command(*args), cwd=self.repo, env=self.env, capture_output=True, text=True,
                              timeout=WAIT)

    def setUp(self):
        self.copy_template()
        self.hook = self.t / "hook"
        self.hook.mkdir()
        self.stub = self.t / "stub"
        self.stub.mkdir()
        self.path_bin = self.t / "path-bin"
        self.path_bin.mkdir()
        write_exec(self.path_bin / "gh", GH.format(python=sys.executable))
        write_exec(self.path_bin / "agtermctl", AGTERMCTL_STUB)
        self.fake = self.t / "fake-agent"
        write_exec(self.fake, FAKE.format(python=sys.executable, feature=str(self.feature.relative_to(self.t)),
                                          state=str((self.fh / "bin" / "flowy-state").relative_to(self.t))))
        self.behave()
        self.env = {k: v for k, v in self.env.items() if not k.startswith(("FLOWY_", "AGTERM", "STUB_"))}
        self.env.update(FLOWY_WS="ws", FLOWY_TEST="1", FLOWY_NOTIFY="off", FLOWY_STATE_LOCK_TIMEOUT="30",
                        FLOWY_TICK_FAKE=str(self.fake), FLOWY_TICK_HOOK=str(self.hook), FLOWY_RUNTIME="harness",
                        STUB_DIR=str(self.stub), GH_DIR=str(self.t),
                        PATH=f"{self.path_bin}:{self.fh / 'bin'}:{self.env['PATH']}")  # gh, then the copied flowy
        self.procs = []
        self.addCleanup(self.stop_all)  # runs before the temp dir is removed
        self.state("need", "approve-plan", "approve the plan")
        self.state("answer", "approve-plan", "reviewed x")
        self.state("done", "approve-plan")
        self.state("stage", "in-progress")
        self.state("task", "3", "stage=merged")  # the fixture's task is out of the way; add_task(3) brings it back
        self.configure()

    # --- setup

    def configure(self, runner="tick", cap=None, checks=("lint", "build", "unit")):
        """A workspace with check commands, `engine` (None: unset) and `planning.max_parallel_tasks`."""
        self.write_config(extra_steps=[f"  {name}: 'true'" for name in checks])
        with open(self.ws_dir / "flowy.yaml", "a") as f:
            if runner:
                f.write(f"engine: {runner}\n")
            if cap:
                f.write(f"planning:\n  max_parallel_tasks: {cap}\n")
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

    def agterm(self, cap=2):
        """The runtime is agterm (the stub) and `planning.max_parallel_tasks` is `cap`."""
        self.env.update(FLOWY_RUNTIME="agterm", AGTERM_ENABLED="1")
        self.configure(cap=cap)

    def behave(self, **table):
        """Per kind (or `<n>:<kind>` through **{...}) a list of steps, one per call (the last repeats)."""
        table = {k.replace("_", "-"): v for k, v in table.items()}
        (self.t / "fake.json").write_text(json.dumps(table))

    def waits_then_stops(self):
        """Every branch waits for its release file, then the next action (`tests`) stops the flow: a short flow."""
        self.behave(branch=["wait"], tests=[["blocked", {"text": "stop here", "cause": "scope"}]])

    def request(self, kind, payload):
        """Queue an open request straight into state.json (as `flowy-state request` records it); returns its id."""
        return queue_request(self.feature, self.t, kind, payload)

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

    def gh_states(self, **states):
        """The state of PRs by number: gh_states(**{"101": "MERGED"})."""
        (self.t / "gh-states.json").write_text(json.dumps(states))

    def gh_fails(self, fails=True):
        flag = self.t / "gh-fail"
        flag.touch() if fails else flag.unlink(missing_ok=True)

    def release(self, n):
        (self.t / f"release-{n}").write_text("")

    # --- observations

    def tstate(self, n):
        return read_state(self.feature)["tasks"][str(n)]

    def step(self, n):
        return (self.tstate(n).get("flow") or {}).get("step")

    def active(self, n):
        """The flow of task n has started and not ended."""
        step = self.step(n)
        return step is not None and step not in flowy_events.ENDED_STEPS

    def untouched(self, n):
        task = self.tstate(n)
        return not (task.get("flow") or task.get("attempt") or task.get("run") or task.get("runner"))

    def launched(self, n="*"):
        records = []
        for path in (self.feature / "tasks").glob(f"{n}/.run/specs/*.launched"):
            try:
                records.append(json.loads(path.read_text()))
            except (OSError, ValueError):
                pass
        return records

    def agents(self, n=None):
        """The kinds the fake agent was called with, of task n or of all tasks, in order."""
        rows = [line.split()[:2] for line in self.lines("agents.log")]
        return [kind for number, kind in rows if n is None or number == str(n)]

    def gh_calls(self, pr):
        return self.lines("gh.log").count(str(pr))

    def feature_log(self):
        path = self.feature / ".run" / "tick.log"
        return path.read_text() if path.exists() else ""

    def ended(self, n, step="done"):
        self.until(lambda: self.step(n) in flowy_events.ENDED_STEPS, f"the flow of task {n} to end")
        self.until(lambda: not self.running(), "the runners to end")
        self.assertEqual(self.step(n), step, self.tstate(n))

    def tasks_state(self):
        return read_state(self.feature)["tasks"]
