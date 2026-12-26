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


# the fixture and helpers of the session tests; the tests are in this module and in test_flowy_tick_sessions_close
class SessionBase(Fixture):
    # only the module is imported, so that its tests stay out of this one; the helpers are borrowed
    copy_template = tick_tests.TickTest.copy_template
    command = tick_tests.TickTest.command
    until = tick_tests.TickTest.until
    flow = tick_tests.TickTest.flow
    ended = tick_tests.TickTest.ended
    launched = tick_tests.TickTest.launched
    running = tick_tests.TickTest.running
    stop_all = tick_tests.TickTest.stop_all
    events = tick_tests.TickTest.events
    handled = tick_tests.TickTest.handled

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._template = cls("runTest")  # a case with no test of its own: only the fixture is made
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

    def tick(self, *args):
        """The session tests keep the real subprocess (stub agterm on PATH, per-process state)."""
        return tick_tests.TickTest.tick(self, *args, process=True)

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

    def set_step(self, step):
        """Write the flow step of task 3 into state.json (no tick runs meanwhile)."""
        path = self.feature / "state.json"
        data = json.loads(path.read_text())
        data["tasks"]["3"]["flow"]["step"] = step
        path.write_text(json.dumps(data))

    def close_task(self):
        plan = self.state("close", "--task", "3", "--dry-run").stdout
        self.state("close", "--task", "3", "--expect", re.search(r"(?m)^expect (\w+)", plan).group(1))

    def layout(self, value):
        config = self.ws_dir / "flowy.yaml"
        text = re.sub(r"(?m)^tick:\n  companion_layout: \w+\n", "", config.read_text())
        config.write_text(text + f"tick:\n  companion_layout: {value}\n")

    def parents(self):
        """The `session new` calls of the parent sessions."""
        return [c for c in self.calls("session", "new") if "--parent" not in c["argv"]]

    def set_tree(self, **fields):
        """Set (None: remove) fields of the parent entry of the stub tree."""
        sid = self.parent_record()["id"]
        rows = self.tree()
        for row in rows:
            if row["id"] == sid:
                for key, value in fields.items():
                    if value is None:
                        row.pop(key, None)
                    else:
                        row[key] = value
        (self.stub / "tree.json").write_text(json.dumps(rows))

    def kill_view(self):
        """The view process of the parent died: listed, waiting for its command, no foreground."""
        self.set_tree(foreground=None, commandWait=True)

    def view_argv(self):
        return [str(self.fh / "bin" / "flowy-task-view"), str(self.feature), "3"]

    def closes_of_parent(self):
        sid = self.parent_record()["id"]
        return [c for c in self.calls("session", "close") if self.target(c) == sid]

    def restarts(self):
        return self.calls("session", "restart")

    def restarts_file(self):
        path = self.task / ".run" / "view-restarts"
        return path.read_text().strip() if path.exists() else None


@unittest.skipUnless(HAS_YQ, "yq is required")
class TickSessionTest(SessionBase, unittest.TestCase):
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
        self.set_step("done")
        self.tick()  # closes the actions; the parent stays until the developer closes it (AC-37)
        self.assertEqual(len(self.calls("session", "new")), 3, self.tick_log())  # the parent and two actions
        self.assertEqual(len(self.calls("session", "close")), 2, self.tick_log())
        self.assertEqual([r["id"] for r in self.tree()], [self.parent_record()["id"]])
        self.assertEqual([s["closed"] for s in self.sessions()], [True, True])
        self.assertNotIn("running as a child", self.tick_log())

    def set_task(self, **fields):
        """Set fields of task 3 in state.json (no tick runs meanwhile)."""
        path = self.feature / "state.json"
        data = json.loads(path.read_text())
        data["tasks"]["3"].update(fields)
        path.write_text(json.dumps(data))

    def test_parent_stays_after_pr_review(self):
        self.layout("tui")
        self.start("agterm", ["branch-ready", {}])
        record = self.parent_record()
        listed = lambda: [r["id"] for r in self.tree()]  # noqa: E731
        with self.subTest("flow done, PR review"):
            self.set_step("done")
            self.set_task(stage="pr-review", pr=7)
            self.tick()
            self.assertEqual(self.closes_of_parent(), [], self.tick_log())
            self.assertIn(record["id"], listed())
            self.assertFalse(self.parent_record()["closed"])
        with self.subTest("merged"):
            self.set_task(stage="merged")
            self.tick()
            self.tick()
            self.assertEqual(self.closes_of_parent(), [], self.tick_log())
            self.assertIn(record["id"], listed())
            self.assertFalse(self.parent_record()["closed"])

    def test_snapshot_on_pr_review(self):
        self.layout("tui")
        self.start("agterm", ["branch-ready", {}])
        page = self.task / ".run" / "page.txt"
        with self.subTest("no PR yet: no snapshot"):
            self.tick()
            self.assertFalse(page.exists(), self.tick_log())
        with self.subTest("the flow passed ship with a PR"):
            self.set_step("done")
            self.set_task(stage="pr-review", pr=7)
            self.tick()
            self.assertTrue(page.is_file(), self.tick_log())
            text = page.read_text()
            self.assertIn("stage: pr-review", text)
            self.assertIn("pr: #7", text)
        with self.subTest("written once"):
            page.write_text("KEPT\n")
            self.tick()
            self.assertEqual(page.read_text(), "KEPT\n", self.tick_log())

    def test_snapshot_has_no_raw_log(self):
        self.layout("tui")
        self.start("agterm", ["branch-ready", {}])
        for folder in (self.task / ".run" / "actions").glob("*"):
            (folder / "output.log").write_text("RAW-DISTINCT-LINE\n")
        self.set_step("done")
        self.set_task(stage="pr-review", pr=7)
        self.tick()
        text = (self.task / ".run" / "page.txt").read_text()
        self.assertIn("stage: pr-review", text)
        self.assertNotIn("RAW-DISTINCT-LINE", text)

    def test_standard_parent_closed_by_hand_is_recorded(self):
        self.layout("standard")
        self.start("agterm", ["branch-ready", {}])
        record = self.parent_record()
        (self.stub / "tree.json").write_text(json.dumps([r for r in self.tree() if r["id"] != record["id"]]))
        self.tick()
        self.assertIs(self.parent_record()["closed"], True, self.tick_log())
        self.assertEqual(self.restarts(), [], self.tick_log())

    def test_close_logs_stay(self):
        self.layout("tui")
        self.start("agterm", ["branch-ready", {}])
        record = self.parent_record()
        logs = []
        for folder in (self.task / ".run" / "actions").glob("*"):
            (folder / "output.log").write_text("kept-out\n")
            logs.append(folder / "output.log")
        self.assertTrue(logs)
        self.set_step("done")
        self.set_task(stage="pr-review", pr=7)
        self.tick()
        page = self.task / ".run" / "page.txt"
        self.assertTrue(page.is_file(), self.tick_log())
        text = page.read_text()
        r = subprocess.run(["agtermctl", "session", "close", "--target", record["id"]], env=self.env,
                           capture_output=True, text=True)  # the developer closes the parent
        self.assertEqual(r.returncode, 0, r.stderr)
        self.tick()
        self.assertEqual(page.read_text(), text)
        for path in logs:
            self.assertEqual(path.read_text(), "kept-out\n")
        self.assertIs(self.parent_record()["closed"], True, self.tick_log())  # recorded, not recreated
        self.assertEqual(len(self.parents()), 1, self.calls("session", "new"))
        self.assertEqual(self.restarts(), [], self.tick_log())

    def test_restart_reuses_parent(self):
        self.layout("tui")
        self.start("agterm")
        record = self.parent_record()
        with self.subTest("a live view is left alone"):
            self.set_tree(foreground=self.view_argv(), commandWait=True)
            self.tick()
            self.assertEqual(self.restarts(), [], self.tick_log())
            self.assertEqual([r["id"] for r in self.tree()].count(record["id"]), 1)
        with self.subTest("layout standard makes no tree-based restart"):
            self.kill_view()
            self.layout("standard")
            self.tick()
            self.assertEqual(self.restarts(), [], self.tick_log())
        with self.subTest("a parent that is not listed is not restarted nor made by the pass"):
            self.layout("tui")
            (self.stub / "tree.json").write_text(json.dumps([r for r in self.tree() if r["id"] != record["id"]]))
            before = len(self.calls("session", "new"))
            self.tick()
            self.assertEqual(self.restarts(), [], self.tick_log())
            self.assertEqual(len(self.calls("session", "new")), before)
        self.assertEqual(len(self.parents()), 1)

    def test_swapped_panes_follow_recorded_pane(self):
        self.layout("tui")
        self.start("agterm")
        record = self.parent_record()
        other = {"kind": "left", "paneID": "P-other"}
        # the page now lives in the right pane: its command is in splitForeground
        self.set_tree(foreground=["zsh"], commandWait=True, splitForeground=self.view_argv(),
                      surfaces=[other, {"kind": "right", "paneID": record["pane"]}])
        self.tick()
        self.assertEqual(self.restarts(), [], self.tick_log())
        self.set_tree(splitForeground=None)  # now that page died
        self.tick()
        self.assertEqual(len(self.restarts()), 1, self.tick_log())


if __name__ == "__main__":
    unittest.main()
