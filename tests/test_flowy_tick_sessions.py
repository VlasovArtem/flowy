"""`flowy-tick` with agterm sessions: the spec key, the close of leftover sessions and the call counts.

The real spec builder runs (FLOWY_TICK_FAKE unset); `flowy-tick-step` of the copied engine and `claude` are fakes,
and `agtermctl` is the fake of test_flowy_action_session."""
import json
import os
import re
import signal
import shutil
import subprocess
import sys
import unittest

from tests import test_flowy_tick as tick_tests
from tests.helpers import BIN, write_exec
from tests.test_flowy_action_session import AGTERMCTL_STUB
from tests.test_flowy_task_worktree import HAS_YQ, Fixture

sys.path.insert(0, str(BIN))
import flowy_events  # noqa: E402

# the script step: `branch` records the repo as the worktree, then reports what step.json says
STEP = r'''#!{python}
import json, os, pathlib, subprocess, sys
if sys.argv[1] != "branch":
    sys.exit("unexpected step " + sys.argv[1])
T = pathlib.Path(__file__).resolve().parents[2]
type_, data = json.loads((T / "step.json").read_text())
env = {{k: v for k, v in os.environ.items() if k != "FLOWY_RESULT"}}
subprocess.run([T / {state!r}, T / {feature!r}, "task", "3", "stage=implementation", "worktree=" + str(T / {repo!r})],
               check=True, capture_output=True, env=env)
pathlib.Path(os.environ["FLOWY_RESULT"]).write_text(json.dumps({{"type": type_, "data": data}}))
'''

# the agent of the `tests` action: stops the flow
CLAUDE = r'''#!{python}
import json, os
result = os.environ["FLOWY_RESULT"]
with open(result + ".tmp", "w") as f:
    json.dump({{"type": "blocked", "data": {{"text": "stop here", "cause": "scope"}}}}, f)
os.replace(result + ".tmp", result)
'''

STOP = ["blocked", {"text": "stop here", "cause": "scope"}]


@unittest.skipUnless(HAS_YQ, "yq is required")
class TickSessionTest(Fixture, unittest.TestCase):
    # only the module is imported, so that its tests stay out of this one; the helpers are borrowed
    copy_template = tick_tests.TickTest.copy_template
    command = tick_tests.TickTest.command
    tick = tick_tests.TickTest.tick
    until = tick_tests.TickTest.until
    flow = tick_tests.TickTest.flow
    ended = tick_tests.TickTest.ended
    launched = tick_tests.TickTest.launched
    running = tick_tests.TickTest.running
    stop_all = tick_tests.TickTest.stop_all
    events = tick_tests.TickTest.events

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._template = cls("test_harness_unchanged")
        cls._template.addCleanup = cls.addClassCleanup
        cls._template.make_fixture()
        (cls._template.fh / "docs").mkdir()
        shutil.copy2(flowy_events.SCHEMA_PATH, cls._template.fh / "docs" / flowy_events.SCHEMA_PATH.name)
        shutil.copytree(BIN.parent / "skills" / "flowy-task", cls._template.fh / "skills" / "flowy-task")  # briefs

    def setUp(self):
        self.copy_template()
        self.hook = self.t / "hook"
        self.hook.mkdir()
        self.stub = self.t / "stub"
        self.stub.mkdir()
        self.path_bin = self.t / "path-bin"
        self.path_bin.mkdir()
        write_exec(self.path_bin / "agtermctl", AGTERMCTL_STUB)
        claude = write_exec(self.path_bin / "claude", CLAUDE.format(python=sys.executable))
        step = self.fh / "bin" / "flowy-tick-step"
        write_exec(step, STEP.format(python=sys.executable, **{
            name: str(path.relative_to(self.t)) for name, path in
            (("feature", self.feature), ("state", self.fh / "bin" / "flowy-state"), ("repo", self.repo))}))
        config = self.ws_dir / "flowy.yaml"
        config.write_text(config.read_text().replace(
            "agents:\n", "agents:\n  implementer: {provider: claude, model: claude-sonnet-5-5}\n"))
        self.env = {k: v for k, v in self.env.items() if not k.startswith(("FLOWY_", "AGTERM", "STUB_"))}
        self.env.update(FLOWY_WS="ws", FLOWY_TEST="1", FLOWY_NOTIFY="off", FLOWY_STATE_LOCK_TIMEOUT="30",
                        FLOWY_CLAUDE_BIN=str(claude), AGTERM_ENABLED="1", STUB_DIR=str(self.stub),
                        PATH=f"{self.path_bin}:{self.env['PATH']}")
        self.procs = []
        self.addCleanup(self.kill_stub_sessions)
        self.addCleanup(self.stop_all)  # runs before the temp dir is removed
        self.state("flow-start", "3", "--config", json.dumps(tick_tests.CONFIG))

    # --- helpers

    def kill_stub_sessions(self):
        """The `tail -F` of the parent sessions is a real process of the stub."""
        pids = self.stub / "pids"
        for pid in pids.read_text().split() if pids.exists() else []:
            try:
                os.killpg(int(pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass

    def parent_record(self):
        """The task-session.json of task 3."""
        return json.loads((self.task / ".run" / "task-session.json").read_text())

    def target(self, call):
        return call["argv"][call["argv"].index("--target") + 1]

    def start(self, runtime, branch=STOP):
        """Run the flow to its stop; `branch` is what the first action reports."""
        self.env["FLOWY_RUNTIME"] = runtime
        (self.t / "step.json").write_text(json.dumps(branch))
        self.tick()
        self.ended("blocked")

    def specs(self):
        """{action kind: spec} of the specs the builder wrote."""
        found = {}
        for path in (self.task / ".run" / "specs").glob("*.json"):
            spec = json.loads(path.read_text())
            found["script" if "argv" in spec else "agent"] = spec
        return found

    def calls(self, *verb):
        log = self.stub / "calls.jsonl"
        rows = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return [r for r in rows if r["argv"][:len(verb)] == list(verb)]

    def tree(self):
        path = self.stub / "tree.json"
        return json.loads(path.read_text()) if path.exists() else []

    def sessions(self):
        """The session.json records of the task's actions."""
        return [json.loads(p.read_text()) for p in (self.task / ".run" / "actions").glob("*/session.json")]

    def tick_log(self):
        path = self.task / ".run" / "tick.log"
        return path.read_text() if path.exists() else ""

    # --- tests

    def test_harness_unchanged(self):
        self.start("harness", ["branch-ready", {}])
        specs = self.specs()
        self.assertEqual(sorted(specs), ["agent", "script"], self.tick_log())
        for spec in specs.values():
            self.assertNotIn("agterm", spec)
        self.assertEqual(self.calls(), [])
        self.assertEqual(self.sessions(), [])
        self.assertFalse((self.task / ".run" / "task-session.json").exists())
        self.assertEqual([e["data"]["text"] for e in self.events("blocked")], ["stop here"])

    def test_agterm_spec_key(self):
        self.start("agterm", ["branch-ready", {}])
        specs = self.specs()
        self.assertEqual(sorted(specs), ["agent", "script"], self.tick_log())
        for kind, spec in specs.items():
            self.assertIs(spec.get("agterm"), True, kind)
        self.tick()  # the pass that closes the parent once the actions are gone
        self.assertEqual(len(self.calls("session", "new")), 3, self.tick_log())  # the parent and two actions
        self.assertEqual(len(self.calls("session", "close")), 3, self.tick_log())
        self.assertEqual(self.tree(), [])
        self.assertEqual([s["closed"] for s in self.sessions()], [True, True])
        self.assertNotIn("running as a child", self.tick_log())

    def test_parent_closed_after_flow_ends(self):
        with self.subTest("a failing close is retried by the next pass"):
            (self.stub / "close-fails").write_text("1000")
            self.start("agterm", ["branch-ready", {}])
            self.tick()
            record = self.parent_record()
            self.assertFalse(record["closed"], self.tick_log())
            self.assertIn(f"task session {record['id']} not closed", self.tick_log())
            (self.stub / "close-fails").write_text("0")
            self.tick()
        record = self.parent_record()
        self.assertIs(record["closed"], True, self.tick_log())
        self.assertEqual(self.tree(), [])
        self.assertEqual(self.target(self.calls("session", "close")[-1]), record["id"])
        self.assertFalse(self.task_state().get("session"))  # AC-8: never recorded in state.json
        count = len(self.calls("session", "close"))
        self.tick()
        self.assertEqual(len(self.calls("session", "close")), count, self.calls("session", "close"))

    def test_pass_closes_leftover(self):
        fails = self.stub / "close-fails"
        fails.write_text("1000")  # every close fails until the file is rewritten
        self.start("agterm")
        self.assertEqual(len(self.tree()), 2, self.tick_log())  # the action and the parent
        (session,) = self.sessions()
        self.assertFalse(session["closed"])
        self.assertIn("session not closed", self.tick_log())
        task, events = self.task_state(), flowy_events.read_events(self.feature)

        fails.write_text("0")
        self.tick()
        self.assertEqual(self.tree(), [], self.tick_log())
        (session,) = self.sessions()
        self.assertTrue(session["closed"])
        self.assertEqual(self.task_state(), task)
        self.assertEqual(flowy_events.read_events(self.feature), events)

    def test_openai_agent_has_no_agterm_key(self):
        config = self.ws_dir / "flowy.yaml"
        config.write_text(config.read_text().replace(
            "implementer: {provider: claude, model: claude-sonnet-5-5}", "implementer: {provider: openai, model: m}"))
        self.state("task", "3", f"worktree={self.repo}")
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import flowy_tick_spec as s; "
                "print(s.build_spec(sys.argv[2], '3', {'id': 'a1', 'kind': 'tests'}, {}, agterm=True))")
        r = subprocess.run([sys.executable, "-B", "-c", code, str(self.fh / "bin"), str(self.feature)],
                           cwd=self.repo, env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        spec = self.specs()["agent"]
        self.assertEqual(spec["provider"], "openai")
        self.assertNotIn("agterm", spec)

    def test_closed_task_leftover_is_closed(self):
        fails = self.stub / "close-fails"
        fails.write_text("1000")
        self.start("agterm")
        self.assertEqual(len(self.tree()), 2, self.tick_log())  # the action and the parent
        plan = self.state("close", "--task", "3", "--dry-run").stdout
        self.state("close", "--task", "3", "--expect", re.search(r"(?m)^expect (\w+)", plan).group(1))
        self.assertEqual(self.task_state()["stage"], "closed")
        task, events = self.task_state(), flowy_events.read_events(self.feature)

        fails.write_text("0")
        self.tick()
        self.assertEqual(self.tree(), [], self.tick_log())
        (session,) = self.sessions()
        self.assertTrue(session["closed"])
        self.assertEqual(self.task_state(), task)
        self.assertEqual(flowy_events.read_events(self.feature), events)

    def test_runtime_error_is_logged(self):
        del self.env["AGTERM_ENABLED"]
        self.start("agterm", ["branch-ready", {}])
        specs = self.specs()
        self.assertEqual(sorted(specs), ["agent", "script"], self.tick_log())
        for spec in specs.values():
            self.assertNotIn("agterm", spec)
        r = subprocess.run([str(self.fh / "bin" / "flowy"), "runtime"], cwd=self.repo, env=self.env,
                           capture_output=True, text=True)
        self.assertTrue(r.stderr.strip())
        self.assertIn(f"flowy-tick: flowy runtime: {flowy_events.one_line(r.stderr)}", self.tick_log())

    def leftover_tick(self, branch, count):
        """Leave `count` sessions that cannot be closed, then count the calls of one pass."""
        (self.stub / "close-fails").write_text("1000")
        self.start("agterm", branch)
        self.assertEqual(len(self.tree()), count + 1, self.tick_log())  # and the parent
        (self.stub / "calls.jsonl").unlink()
        self.tick()
        self.assertEqual(len(self.calls("session", "close")), 2 * (count + 1), self.calls())
        self.assertLessEqual(len(self.calls("tree")), 2,  # one read each: the closes of the actions, the close of the parent
                              self.calls())
        self.assertEqual([s["closed"] for s in self.sessions()], [False] * count)

    def test_failed_close_reads_the_tree_once(self):
        self.leftover_tick(STOP, 1)

    def test_leftovers_share_one_tree(self):
        self.leftover_tick(["branch-ready", {}], 2)

    def test_agtermctl_call_counts(self):
        self.start("agterm")
        self.tick()  # the pass that closes the parent once the action is gone
        self.assertEqual(len(self.calls("session", "new")), 2, self.tick_log())  # the parent and the action
        self.assertEqual(len(self.calls("session", "close")), 2, self.tick_log())
        self.assertLessEqual(len(self.calls("tree")), 1, self.calls("tree"))
        before = len(self.calls())
        for _ in range(2):  # a closed session is not asked about again
            self.tick()
        self.assertEqual(len(self.calls()), before, self.calls()[before:])


if __name__ == "__main__":
    unittest.main()
