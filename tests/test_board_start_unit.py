"""The start decisions of the board's task screen without an app: refusals, shared-folder conflicts, the dialog, the payload."""
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from tests.board_case import agterm, board, headless
from tests import fakes
from tests.fakes import feature_state
from tests.state_helper import write_state

if board is not None:
    import flowy_engine
    from screens import task as task_screen
    from screens.start import CONTINUED, REFUSED, StartDialog, unmet

STARTABLE = ("todo", "failed", "stalled")


def task_state(n, stage="todo", depends=(), attempt=0, **extra):
    """fakes.task_state plus the fields the builder does not know (session, run_in, worktree)."""
    return {**fakes.task_state(n, stage, depends, attempt=attempt), **extra}


def live(sid, status="running"):
    return {sid: {"id": sid, "status": status, "window": None, "foreground": ["claude"], "commandWait": False}}


def request(task, status="open", worktree=None):
    payload = {"task": task, "force": False}
    if worktree is not None:
        payload["worktree"] = worktree
    return {"id": f"r{task}", "kind": "start-task", "status": status, "payload": payload}


def question(n, i=1, **extra):
    return {"id": f"q-{n}-{i}", "text": "which?", "kind": "question", "reply": "board", **extra}


REAL_TICK_TASK = headless.tick_task if headless is not None else None


@unittest.skipIf(board is None, "textual is not installed")
class StartUnitCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = mock.patch.dict(os.environ, {"HOME": tempfile.mkdtemp(prefix="flowy-home-")})  # one device for the fixture and the engine
        home.start()
        self.addCleanup(home.stop)
        self.dir = pathlib.Path(tmp.name)
        self.pids = {}  # task number -> pid of a "running coordinator"
        for target, kw in (
                (headless, dict(name="headless_alive", side_effect=lambda d: self.pids.get(d.name))),
                (agterm, dict(name="has_agterm", return_value=True)),
                (agterm, dict(name="live_snapshot", return_value=({}, True)))):
            name = kw.pop("name")
            patcher = mock.patch.object(target, name, **kw)
            setattr(self, name, patcher.start())
            self.addCleanup(patcher.stop)
        self.start_gate = self.patch(headless, "start_gate", return_value="")
        self.tick_task = self.patch(headless, "tick_task", return_value=False)

    def patch(self, target, name, **kw):
        patcher = mock.patch.object(target, name, **kw)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def state(self, tasks, requests=(), needs=(), write=True):
        st = feature_state(tasks, requests=list(requests), needs=list(needs))
        st["_dir"], st["_ws"] = self.dir, "alpha"
        if write:
            write_state(self.dir, json.loads(json.dumps({k: v for k, v in st.items() if not k.startswith("_")}, default=str)))
        return st


class StartBlockTest(StartUnitCase):
    def block(self, tasks, n="2", requests=(), needs=(), running=None, rid=None):
        st = self.state(tasks, requests, needs)
        return task_screen.start_block(st, n, running, rid), st

    def test_a_running_task_is_refused_whatever_else_holds(self):
        for running, text in ((("live", "SID-2", {}), "already running"),
                              (("unknown", "SID-2", {}), "cannot verify: the session of task 2 may be live")):
            with self.subTest(running[0]):
                result, _ = self.block({2: task_state(2)}, running=running, rid="r1", needs=[question(2)])
                self.assertEqual(result, (text, "warning"))
        self.start_gate.assert_not_called()

    def test_no_task_number_is_refused(self):
        self.assertEqual(self.block({}, n="x")[0], ("start: task has no number", "warning"))

    def test_an_open_question_of_the_task_blocks_every_startable_stage(self):
        for stage in ("implementation", "stalled", "todo"):
            with self.subTest(stage):
                result, _ = self.block({2: task_state(2, stage, session="SID-2", attempt=1)}, needs=[question(2)])
                self.assertEqual(result, ("answer its question in the Inbox first", "warning"))
        self.start_gate.assert_not_called()

    def test_other_tasks_questions_and_answered_tick_questions_do_not_block(self):
        needs = [question(12), question(3, 2), {"id": "tq-2-1", "text": "?", "answer": "yes"}]
        self.assertEqual(self.block({2: task_state(2)}, needs=needs)[0], ("", "warning"))
        self.assertEqual(self.block({2: task_state(2)}, needs=[{"id": "tq-2-1", "text": "?"}])[0][0],
                         "answer its question in the Inbox first")

    def test_an_open_request_blocks_and_names_itself(self):
        self.assertEqual(self.block({2: task_state(2)}, rid="r3")[0], ("start already requested (r3)", "warning"))
        self.start_gate.assert_not_called()
        for extra, text in (({"waiting": "queued: 2 of 2 running"}, "start already requested (r2): queued: 2 of 2 running"),
                            ({}, "start already requested (r2)")):
            with self.subTest(extra):
                req = {**request(2, "open"), **extra}
                result, _ = self.block({2: task_state(2)}, requests=[req], rid="r2")
                self.assertEqual(result, (text, "warning"))

    def stored_tick(self, tasks):
        """A state with `engine: tick` stored, on disk and in memory; the tick check is the real one."""
        st = self.state(tasks)
        st["engine"] = "tick"
        write_state(self.dir, {k: v for k, v in st.items() if not k.startswith("_")})
        self.tick_task.side_effect = REAL_TICK_TASK
        return st

    def test_the_gate_decides_last_and_a_tick_task_skips_it(self):
        self.start_gate.return_value = "multiple dependencies not supported yet"
        self.assertEqual(self.block({2: task_state(2)})[0], ("multiple dependencies not supported yet", "warning"))
        self.start_gate.reset_mock()
        for name, tasks in (("a task with runner tick", {2: task_state(2, runner="tick")}),
                            ("a new task of a stored-tick feature", {2: task_state(2)})):
            with self.subTest(name):
                st = self.stored_tick(tasks)
                result = task_screen.start_block(st, "2", None, None)
                self.assertEqual(result, (flowy_engine.tick_refusal(st["_dir"], 2), "warning"))
                self.start_gate.assert_not_called()
        with self.subTest("a model task of the stored-tick feature still goes through the gate"):
            st = self.stored_tick({2: task_state(2, runner="model")})
            self.assertEqual(task_screen.start_block(st, "2", None, None)[0], "multiple dependencies not supported yet")

    def test_a_crash_of_the_gate_or_the_tick_check_is_a_refusal(self):
        self.start_gate.side_effect = RuntimeError("boom")
        self.assertEqual(self.block({2: task_state(2)})[0], ("start gate failed: boom", "warning"))
        with self.subTest("the tick check runs no process"):
            self.start_gate.side_effect = None
            self.start_gate.return_value = ""
            st = self.state({2: task_state(2)})
            self.tick_task.side_effect = REAL_TICK_TASK
            with mock.patch.object(headless.subprocess, "run", side_effect=AssertionError("a process was run")) as run:
                self.assertEqual(task_screen.start_block(st, "2", None, None), ("", "warning"))
            run.assert_not_called()

    def test_stages_that_cannot_start_are_refused_by_name(self):
        self.assertEqual(set(REFUSED), {"pr-review", "testing", "release-ready", "merged", "released", "closed"})
        self.assertFalse(set(REFUSED) & (set(STARTABLE) | set(CONTINUED)))
        for stage in REFUSED:
            self.assertEqual(task_screen.stage_refusal(stage), f"cannot start: task is {stage}")
        for stage in (*STARTABLE, *CONTINUED):
            self.assertEqual(task_screen.stage_refusal(stage), "")


class OpenStartRequestTest(StartUnitCase):
    def test_only_an_open_request_of_this_task_counts(self):
        cases = (("open", request(2), "r2"), ("done", request(2, "done"), None), ("failed", request(2, "failed"), None),
                 ("another task", request(4), None), ("other kind", {**request(2), "kind": "close"}, None))
        for name, req, expected in cases:
            with self.subTest(name):
                st = self.state({2: task_state(2)}, [req])
                self.assertEqual(task_screen.open_start_request(st, "2"), expected)

    def test_a_task_without_a_number_has_no_request(self):
        self.assertIsNone(task_screen.open_start_request(self.state({}, [request(2)]), "x"))


class RunningStateTest(StartUnitCase):
    def test_not_running_without_a_session_or_agterm(self):
        self.assertIsNone(task_screen.running_state(self.state({2: task_state(2)}), "2"))
        st = self.state({2: task_state(2, session="SID-2")})
        self.has_agterm.return_value = False
        self.assertIsNone(task_screen.running_state(st, "2"))
        self.live_snapshot.assert_not_called()

    def test_a_headless_pid_is_live_without_a_session(self):
        self.pids["2"] = 42
        self.assertEqual(task_screen.running_state(self.state({2: task_state(2)}), "2"), ("live", None, {}))

    def test_live_exited_missing_and_unverifiable_sessions(self):
        st = self.state({2: task_state(2, session="SID-2")})
        cases = (("live", live("SID-2"), True, ("live", "SID-2", live("SID-2"))),
                 ("exited", {"SID-2": {**live("SID-2")["SID-2"], "commandWait": True, "foreground": []}}, True, None),
                 ("missing, complete snapshot", {}, True, None),
                 ("missing, partial snapshot", {}, False, ("unknown", "SID-2", {})))
        for name, snapshot, complete, expected in cases:
            with self.subTest(name):
                self.live_snapshot.return_value = (snapshot, complete)
                self.assertEqual(task_screen.running_state(st, "2"), expected)

    def test_the_session_is_read_from_the_state_on_disk(self):
        st = self.state({2: task_state(2)}, write=False)
        self.state({2: task_state(2, session="SID-2")})
        self.live_snapshot.return_value = (live("SID-2"), True)
        st["_dir"] = self.dir
        self.assertEqual(task_screen.running_state(st, "2")[0], "live")


class SharedFolderTest(StartUnitCase):
    def conflict(self, tasks, worktree, requests=(), n="2"):
        return task_screen.shared_folder_conflict(self.state(tasks, requests), n, worktree)

    def test_unreadable_state_cannot_be_verified(self):
        st = self.state({}, write=False)
        self.assertEqual(task_screen.shared_folder_conflict(st, "2", True),
                         "cannot verify running coordinators: state.json unreadable")

    def test_current_folder_start_needs_no_other_running_coordinator(self):
        tasks = {2: task_state(2), 3: task_state(3, "implementation", run_in="worktree")}
        self.assertIsNone(self.conflict(tasks, False))  # task 3 is not running
        self.pids["3"] = 7
        self.assertEqual(self.conflict(tasks, False), "cannot start in the current folder: task 3 is running")

    def test_a_worktree_start_conflicts_only_with_a_current_folder_coordinator(self):
        for run_in, refused in (("checkout", True), ("worktree", False)):
            with self.subTest(run_in):
                self.pids["3"] = 7
                tasks = {2: task_state(2), 3: task_state(3, "implementation", run_in=run_in)}
                self.assertEqual(self.conflict(tasks, True),
                                 "cannot start: task 3 is running in the current folder" if refused else None)

    def test_a_dead_pid_and_finished_tasks_do_not_conflict(self):
        tasks = {2: task_state(2), 3: task_state(3, "implementation", run_in="checkout"),
                 4: task_state(4, "merged", run_in="checkout")}
        self.pids["4"] = 7
        self.assertIsNone(self.conflict(tasks, True))
        self.assertIsNone(self.conflict(tasks, False))

    def test_an_open_start_request_counts_as_running(self):
        tasks = {2: task_state(2), 3: task_state(3)}
        cases = (  # (status, its worktree, the new start's worktree, refused)
            ("open", True, False, True), ("open", False, False, True), ("open", False, True, True),
            ("open", True, True, False), ("done", False, False, False), ("failed", False, True, False))
        for status, other, mine, refused in cases:
            with self.subTest(status=status, other=other, mine=mine):
                req = request(3, status, worktree=None if other else False)
                self.assertEqual(bool(self.conflict(tasks, mine, [req])), refused)

    def test_a_live_session_counts_and_a_partial_snapshot_cannot_verify(self):
        tasks = {2: task_state(2), 3: task_state(3, "implementation", session="SID-3")}
        for snapshot, complete, expected in (
                (live("SID-3"), True, "cannot start in the current folder: task 3 is running"),
                ({}, True, None),
                ({}, False, "cannot verify running coordinators: the session of task 3 may be live")):
            with self.subTest(complete=complete, live=bool(snapshot)):
                self.live_snapshot.return_value = (snapshot, complete)
                self.assertEqual(self.conflict(tasks, False), expected)

    def test_no_snapshot_is_taken_when_no_other_task_has_a_session(self):
        self.assertIsNone(self.conflict({2: task_state(2), 3: task_state(3, "implementation")}, False))
        self.live_snapshot.assert_not_called()

    def test_start_refusal_orders_running_then_folder_then_gate(self):
        st = self.state({2: task_state(2), 3: task_state(3, "implementation", run_in="checkout")})
        self.pids["3"] = 7
        self.assertEqual(task_screen.start_refusal(st, 2, True), "cannot start: task 3 is running in the current folder")
        self.start_gate.assert_not_called()
        self.pids.clear()
        self.start_gate.return_value = "no"
        self.assertEqual(task_screen.start_refusal(st, 2, True), "no")
        self.assertEqual(task_screen.start_refusal(st, 2, True, gate=False), "")
        self.pids["2"] = 9
        self.assertEqual(task_screen.start_refusal(st, 2, True), "already running")


@unittest.skipIf(board is None, "textual is not installed")
class StartDialogTest(unittest.TestCase):
    def dialog(self, tasks, n=2):
        return StartDialog(feature_state(tasks), n)

    def test_unmet_lists_dependencies_not_merged_or_released(self):
        tasks = {1: task_state(1, "todo"), 3: task_state(3, "merged"), 4: task_state(4, "released"),
                 2: task_state(2, "todo", depends=[1, 3, 4, 9])}
        self.assertEqual(unmet(feature_state(tasks), 2), [("1", "todo"), ("9", "unknown")])

    def test_plain_start_heading_label_and_free_switch(self):
        dialog = self.dialog({2: task_state(2, "todo")})
        self.assertEqual((dialog.heading, dialog.label, dialog.unmet), ("Start task #2", "Start", []))
        self.assertFalse(dialog._worktree.disabled)
        self.assertIs(dialog.worktree, True)
        self.assertNotIn("nothing is reset", "\n".join(dialog.lines))

    def test_any_started_task_continues(self):
        cases = [{"stage": stage} for stage in CONTINUED] + [{"stage": "todo", "attempt": 1}]
        for case in cases:
            with self.subTest(**case):
                dialog = self.dialog({2: task_state(2, **case)})
                self.assertEqual((dialog.heading, dialog.label), ("Continue task #2", "Continue"))
                text = "\n".join(dialog.lines)
                self.assertIn(case["stage"], text)
                self.assertIn("nothing is reset", text)

    def test_unmet_dependencies_need_the_anyway_button_and_force(self):
        for stage, label in (("todo", "Start anyway"), ("stalled", "Continue anyway")):
            tasks = {1: task_state(1, "todo"), 2: task_state(2, stage, depends=[1])}
            dialog = self.dialog(tasks)
            self.assertEqual(dialog.label, label)
            self.assertIn("Dependencies not done: #1 todo.", "\n".join(dialog.lines))
            self.assertTrue(task_screen.start_payload(dialog, 2)["force"])
        merged = self.dialog({1: task_state(1, "merged"), 2: task_state(2, "todo", depends=[1])})
        self.assertEqual(merged.label, "Start")
        self.assertNotIn("Dependencies not done", "\n".join(merged.lines))
        self.assertFalse(task_screen.start_payload(merged, 2)["force"])

    def test_the_switch_is_fixed_to_the_recorded_folder(self):
        folders = (({"run_in": "checkout"}, False), ({"run_in": "worktree"}, True),
                   ({"run_in": "checkout", "worktree": "/gone/wt"}, False), ({"worktree": "/gone/wt"}, True),
                   ({}, None))
        for extra, fixed in folders:
            with self.subTest(**extra):
                dialog = self.dialog({2: task_state(2, "implementation", **extra)})
                self.assertEqual(dialog._worktree.disabled, fixed is not None)
                self.assertIs(dialog.worktree, fixed is not False)
        # a task never started keeps a free switch whatever it recorded
        free = self.dialog({2: task_state(2, "todo", run_in="checkout")})
        self.assertFalse(free._worktree.disabled)


@unittest.skipIf(board is None, "textual is not installed")
class StartPayloadTest(unittest.TestCase):
    def payload(self, text="", worktree=True, depends=()):
        tasks = {1: task_state(1, "todo"), 2: task_state(2, "todo", depends=list(depends))}
        dialog = StartDialog(feature_state(tasks), 2)
        dialog._text = mock.Mock(value=text)
        dialog._worktree = mock.Mock(value=worktree)
        return task_screen.start_payload(dialog, 2)

    def test_defaults_record_only_the_task_and_force(self):
        self.assertEqual(self.payload(), {"task": 2, "force": False})

    def test_text_is_trimmed_and_whitespace_is_empty(self):
        self.assertEqual(self.payload("  do X  "), {"task": 2, "force": False, "text": "do X"})
        self.assertEqual(self.payload("   "), {"task": 2, "force": False})

    def test_worktree_is_recorded_only_when_off(self):
        self.assertEqual(self.payload(" hi ", worktree=False),
                         {"task": 2, "force": False, "text": "hi", "worktree": False})
        self.assertNotIn("worktree", self.payload(worktree=True))

    def test_unmet_dependencies_force_the_start(self):
        self.assertEqual(self.payload(depends=[1]), {"task": 2, "force": True})


if __name__ == "__main__":
    unittest.main()
