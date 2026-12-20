"""`flowy-tick`: lock, pass, launch and stages, run as subprocesses with fake agents (ADR 0025).

With FLOWY_TEST=1:
- FLOWY_TICK_FAKE=<script> replaces the spec builder: `<script> spec <kind> <n> <action> <name>` prints the spec
  (exit 1: the builder failed).
- FLOWY_TICK_HOOK=<dir> stops a process at `unlock` (the holder, after its last flag check) or `run` (`--run`
  before the claim): when <dir>/<point>.hold exists it is consumed, <dir>/<point>.at gets the pid and the
  process waits for <dir>/<point>.go.
The tests synchronise on files with a bounded poll."""
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
import unittest

from tests.helpers import BIN
from tests.test_flowy_task_worktree import HAS_YQ, Fixture

sys.path.insert(0, str(BIN))
import flowy_events  # noqa: E402

WAIT = 60
CONFIG = {"timeout": 30, "max_actions": 60, "checks": ["unit"], "reviewers": ["reviewer"]}
FINDING = {"id": "f1", "severity": "major", "text": "bug"}

FAKE = r'''#!{python}
import json, os, pathlib, subprocess, sys, time
T = pathlib.Path({t!r})
FEATURE, STATE = {feature!r}, {state!r}
table = json.loads((T / "fake.json").read_text())


def note(name, line):
    with open(T / name, "a") as f:
        f.write(line + "\n")


if sys.argv[1] == "spec":
    kind, n, action, name = sys.argv[2:6]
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
        time.sleep(0.02)
    step = None
if kind == "branch":
    subprocess.run([STATE, FEATURE, "task", "3", "stage=implementation"], check=True, capture_output=True)
if kind == "ship":
    subprocess.run([STATE, FEATURE, "task", "3", "stage=pr-review", "pr=7"], check=True, capture_output=True)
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
    def setUp(self):
        self.fresh()

    def fresh(self):
        """A feature whose task 3 has a new flow: one open `branch` action."""
        self.doCleanups()  # stops the processes of an earlier subtest while its folder is still there
        self.make_fixture()
        (self.fh / "docs").mkdir()
        shutil.copy2(flowy_events.SCHEMA_PATH, self.fh / "docs" / flowy_events.SCHEMA_PATH.name)
        self.fake = self.t / "fake-agent"
        self.fake.write_text(FAKE.format(python=sys.executable, t=str(self.t), feature=str(self.feature),
                                         state=str(self.fh / "bin" / "flowy-state")))
        self.fake.chmod(0o755)
        self.hook = self.t / "hook"
        self.hook.mkdir()
        self.behave()
        for name in ("FLOWY_AGENT_SESSION", "FLOWY_RESULT"):
            self.env.pop(name, None)
        self.env.update(FLOWY_TEST="1", FLOWY_TICK_FAKE=str(self.fake), FLOWY_TICK_HOOK=str(self.hook))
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

    def tick(self, *args):
        r = subprocess.run(self.command(*args), cwd=self.repo, env=self.env, capture_output=True, text=True,
                           timeout=WAIT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def start_tick(self, *args):
        p = subprocess.Popen(self.command(*args), cwd=self.repo, env=self.env, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        self.procs.append(p)
        return p

    def until(self, condition, what):
        end = time.monotonic() + WAIT
        while not condition():
            if time.monotonic() > end:
                log = self.task / ".run" / "tick.log"
                self.fail(f"timed out waiting for {what}: {self.task_state()}\n"
                          f"{log.read_text()[-4000:] if log.exists() else ''}")
            time.sleep(0.02)

    def flow(self):
        return self.task_state()["flow"]

    def ended(self, step):
        """Wait for the flow to stop at `step` and for every runner to be gone."""
        self.until(lambda: self.flow()["step"] in ("done", "blocked", "failed"), f"the flow to reach {step}")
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

    def running(self):
        pids = [str(r["pid"]) for r in self.launched()]
        if not pids:
            return []
        out = subprocess.run(["ps", "-o", "pid=,stat=", "-p", ",".join(pids)], capture_output=True, text=True).stdout
        return [int(pid) for pid, stat in (l.split() for l in out.splitlines()) if not stat.startswith("Z")]

    def stop_all(self):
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

    def post(self, type_, data):
        """Record the result of the only open action, as a launcher would; returns the event id."""
        (action,) = self.flow()["open"]
        event_id = flowy_events.action_event_id("3", 1, action["id"])
        self.state("event", json.dumps({
            "v": "1.1", "id": event_id, "feature": "demo", "task": "3", "attempt": 1, "type": type_,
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

    # --- tests

    def test_busy_lock_sets_again(self):
        self.behave(tests=["wait"])
        event_id = self.post("branch-ready", {})
        (self.feature / ".run").mkdir(exist_ok=True)
        with open(self.feature / ".run" / "tick.lock", "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.tick()
            self.assertTrue(self.again().exists())
            self.assertNotIn(event_id, self.handled())
            self.assertEqual(self.lines("specs.log"), [])
        self.tick()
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
        self.tick()
        self.assertIn(event_id, self.handled())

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
            "checks": ({"check": [["checks-failed", {"failed": ["unit"]}]]}, "failed", "validation limit"),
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
            self.tick("--run", "3", action["id"])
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
        self.tick()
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
