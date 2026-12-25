"""`flowy-tick` with agterm sessions, part two: the restart counter, the kept parent and the close of leftovers.

Split from test_flowy_tick_sessions so that run-parallel balances the two halves; the fixture is shared."""
import json
import os
import re
import shlex
import subprocess
import sys
import unittest

from tests.helpers import BIN
from tests.test_flowy_task_worktree import HAS_YQ
from tests.test_flowy_tick_sessions import STOP, SessionBase

sys.path.insert(0, str(BIN))
import flowy_events  # noqa: E402


@unittest.skipUnless(HAS_YQ, "yq is required")
class TickSessionCloseTest(SessionBase, unittest.TestCase):
    def test_dead_view_restarted_max_3(self):
        self.layout("tui")
        self.start("agterm")
        record = self.parent_record()
        self.assertEqual(record["pane"], "P-" + record["id"], self.tick_log())
        for k in (1, 2, 3):
            self.kill_view()
            self.tick()
            calls = self.restarts()
            self.assertEqual(len(calls), k, self.tick_log())
            argv = calls[-1]["argv"]
            self.assertEqual(argv[:6], ["session", "restart", "--target", record["id"], "--pane-id", record["pane"]])
            self.assertEqual(argv[6], "--command")
            command = shlex.split(argv[7])
            self.assertEqual(os.path.basename(command[0]), "flowy-task-view")
            self.assertEqual(command[1:], [str(self.feature), "3"])
            self.assertEqual(self.restarts_file(), str(k))
            self.assertNotIn("exhausted", self.tick_log())
        for _ in (4, 5):
            self.kill_view()
            self.tick()
            self.assertEqual(len(self.restarts()), 3, self.tick_log())
            self.assertEqual(self.tick_log().count("view restarts exhausted"), 1, self.tick_log())
        self.assertEqual(self.parent_record()["id"], record["id"])
        self.assertEqual(len(self.parents()), 1)

    def test_exhausted_counter_does_not_call_when_unwritable(self):
        self.layout("tui")
        self.start("agterm")
        (self.task / ".run" / "view-restarts").mkdir()
        self.kill_view()
        for _ in range(3):
            self.tick()
        self.assertEqual(self.restarts(), [], self.tick_log())

    def test_new_parent_resets_restart_counter(self):
        sys.path.insert(0, str(self.fh / "bin"))
        import flowy_actions
        (self.task / ".run").mkdir(parents=True, exist_ok=True)
        counter = self.task / ".run" / "view-restarts"
        counter.write_text("4")
        sid = "S-new"
        orig = (flowy_actions.session_new, flowy_actions.pane_id)
        flowy_actions.session_new = lambda *a, **k: sid
        flowy_actions.pane_id = lambda *a, **k: "P-" + sid
        try:
            self.assertEqual(flowy_actions.task_session(self.task, "", lambda m: None, "tui"), sid)
        finally:
            flowy_actions.session_new, flowy_actions.pane_id = orig
        self.assertFalse(counter.exists())

    def test_blocked_flow_keeps_parent(self):
        self.layout("tui")
        self.start("agterm")
        record = self.parent_record()
        original = (self.feature / "state.json").read_text()
        listed = lambda: [r["id"] for r in self.tree()]  # noqa: E731
        with self.subTest("blocked with an open need"):
            self.state("need", "q1", "what now?")
            self.tick()
            self.assertEqual(self.closes_of_parent(), [], self.tick_log())
            self.assertIn(record["id"], listed())
            self.assertFalse(self.parent_record()["closed"])
        with self.subTest("failed"):
            self.set_step("failed")
            self.tick()
            self.assertEqual(self.closes_of_parent(), [], self.tick_log())
            self.assertIn(record["id"], listed())
        with self.subTest("a retry reuses the parent"):
            (self.feature / "state.json").write_text(original)
            self.state("flow-continue", "3")
            self.tick()
            self.ended("blocked")
            self.assertEqual(len(self.parents()), 1, self.calls("session", "new"))
            self.assertEqual(self.parent_record()["id"], record["id"])
            actions = [c for c in self.calls("session", "new") if "--parent" in c["argv"]]
            self.assertGreater(len(actions), 1)
            self.assertEqual({c["argv"][c["argv"].index("--parent") + 1] for c in actions}, {record["id"]})
            self.assertEqual(self.closes_of_parent(), [])
        with self.subTest("a closed task keeps it (AC-37)"):
            self.close_task()
            self.tick()
            self.assertEqual(self.closes_of_parent(), [], self.tick_log())
            self.assertIn(record["id"], listed())
            self.assertFalse(self.parent_record()["closed"])

    def test_pass_closes_leftover(self):
        fails = self.stub / "close-fails"
        fails.write_text("1000")  # every close fails until the file is rewritten
        self.start("agterm")
        self.assertEqual(len(self.tree()), 2, self.tick_log())  # the action and the parent
        (session,) = self.sessions()
        self.assertFalse(session["closed"])
        self.assertIn("session not closed", self.tick_log())
        task, events = self.task_state(), flowy_events.read_events(self.feature)

        self.close_task()  # the parent stays open (AC-37)
        task = self.task_state()
        parent = self.parent_record()["id"]
        fails.write_text("0")
        self.tick()
        self.assertEqual([r["id"] for r in self.tree()], [parent], self.tick_log())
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

        parent = self.parent_record()["id"]
        fails.write_text("0")
        self.tick()
        self.assertEqual([r["id"] for r in self.tree()], [parent], self.tick_log())  # the parent stays (AC-37)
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
        self.set_step("done")
        self.tick()
        self.assertEqual(len(self.calls("session", "close")), 2 * count, self.calls())  # the parent is not closed (AC-37)
        self.assertLessEqual(len(self.calls("tree")), 2,  # the close of the actions reads the tree once
                              self.calls())
        self.assertEqual([s["closed"] for s in self.sessions()], [False] * count)

    def test_failed_close_reads_the_tree_once(self):
        self.leftover_tick(STOP, 1)

    def test_leftovers_share_one_tree(self):
        self.leftover_tick(["branch-ready", {}], 2)

    def test_agtermctl_call_counts(self):
        self.start("agterm")
        with self.subTest("tui: one extra tree read per pass"):
            record = self.parent_record()
            (self.task / ".run" / "task-session.json").write_text(json.dumps(dict(record, pane="P-" + record["id"])))
            self.layout("tui")
            self.set_tree(foreground=self.view_argv(), commandWait=True)
            reads = len(self.calls("tree"))
            self.tick()
            self.assertEqual(len(self.calls("tree")) - reads, 1, self.calls())
            self.assertEqual(self.restarts(), [], self.calls())
            self.layout("standard")
        self.set_step("done")
        self.tick()  # closes the action; the parent stays (AC-37)
        self.assertEqual(len(self.calls("session", "new")), 2, self.tick_log())  # the parent and the action
        self.assertEqual(len(self.calls("session", "close")), 1, self.tick_log())
        before = len(self.calls())
        for _ in range(2):  # a live parent is read once per pass (AC-37); nothing is made, closed or restarted
            self.tick()
        after = self.calls()[before:]
        self.assertEqual([c for c in after if c["argv"][0] != "tree"], [], after)
        self.assertLessEqual(len(after), 2, after)


if __name__ == "__main__":
    unittest.main()
