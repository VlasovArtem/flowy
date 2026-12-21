"""START and RETRY from the board run `flowy tick` for a tick task (tui/headless.py)."""
import fcntl
import json
import subprocess
import threading
import unittest
from unittest import mock

from tests import test_board_headless
from tests.board_case import BoardCase
from tests.test_board_headless import Launch, spec
from tests.test_board_screens import (agterm, board, notes, open_feature, open_task, screen_name, settle,
                                      state_result, workspaces)
from tests.test_board_screens import highlight

import headless  # noqa: E402  (test_board_headless puts tui on sys.path)

UNSET = (2, "flowy: planning.runner not set\n")


class Tick(Launch):
    """Launch with a task in state.json, a fake `flowy ws planning.runner` and a fake `flowy tick`.

    `log` holds the state writes and the tick runs in order."""

    def __init__(self, case, config="tick", needs=(), **task):
        super().__init__(case)
        self.st["tasks"]["2"] = {"branch": test_board_headless.BRANCH, "base": "main", "stage": "todo", **task}
        self.st["needs"] = [{"id": i, "text": "t", "task": 2} for i in needs]
        self.config = config  # planning.runner: a string, or (exit, stderr)
        self.tick_result = (0, "")
        self.tick_error = None
        self.log = []
        self.save()

    def save(self):
        state = {"feature": "feat", "stage": "in-progress", "tasks": self.st["tasks"], "needs": self.st["needs"],
                 "requests": []}
        (self.F / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def run(self, argv, **kwargs):
        if argv[1:2] == ["ws"]:
            self.runs.append((argv, kwargs))
            if isinstance(self.config, tuple):
                return subprocess.CompletedProcess(argv, self.config[0], "", self.config[1])
            return subprocess.CompletedProcess(argv, 0, f"{self.config}\n", "")
        if argv[1:2] == ["tick"]:
            self.runs.append((argv, kwargs))
            self.log.append(("tick", *argv[2:]))
            if self.tick_error:
                raise self.tick_error
            return subprocess.CompletedProcess(argv, self.tick_result[0], "", self.tick_result[1])
        return super().run(argv, **kwargs)

    def state(self, fdir, cmd, *args, **kwargs):
        self.log.append((cmd, *args))
        return super().state(fdir, cmd, *args, **kwargs)

    def tick(self, rid="r5", payload=None):
        with self.patched():
            return headless.start_tick(self.st, 2, rid, payload or {"task": 2})

    def is_tick(self):
        with self.patched():
            return headless.tick_task(self.st, 2)

    def ticks(self):
        return [(argv, kwargs) for argv, kwargs in self.runs if argv[1:2] == ["tick"]]

    def tick_argv(self, *extra):
        return [str(headless.ROOT / "bin" / "flowy"), "tick", "feat", *extra]

    def claim(self):
        """An action of task 2 with a claim file, as `flowy-action run` leaves it."""
        folder = self.T / ".run" / "actions" / "a1"
        folder.mkdir(parents=True)
        (folder / "claim.json").write_text('{"spawn": "s1"}', encoding="utf-8")
        return folder / "claim.json"

    def note(self):
        found = [c[2][len("note="):] for c in self.log if c[0] == "task" and c[2].startswith("note=")]
        return found[-1] if found else None


def running_flow(step="implement", attempt=1):
    return {"runner": "tick", "stage": "implementation", "attempt": attempt,
            "flow": {"attempt": attempt, "step": step, "open": [{"id": "a1"}]}}


class Refusals(unittest.TestCase):
    def assert_refused(self, t, result, *words):
        ok, error = result
        self.assertFalse(ok)
        self.assertEqual(t.ticks(), [], "no tick runs")
        self.assertEqual(t.popens, [], "no coordinator starts")
        note = t.note()
        self.assertIsNotNone(note, t.log)
        for word in words:
            self.assertIn(word, note)
            self.assertIn(word, error)
        self.assertIn(("request-done", "r5"), t.log)


class StartTest(Refusals):
    def test_start_tick_runs_flowy_tick(self):
        for name, task in (("config", {}), ("recorded", {"runner": "tick"})):
            with self.subTest(name):
                t = Tick(self, **task)
                self.assertIs(t.is_tick(), True)
                self.assertEqual(t.start(), (True, ""))
                [(argv, kwargs)] = t.ticks()
                self.assertEqual(argv, t.tick_argv("--task", "2"))
                self.assertEqual(kwargs["timeout"], 330)
                self.assertEqual(kwargs["env"]["FLOWY_WS"], "alpha")
                self.assertFalse((t.T / ".run" / "coordinator.md").exists())
                self.assertFalse((t.T / ".run" / "coordinator.pid").exists())
                self.assertEqual(t.popens, [])
                self.assertEqual([a for a, _ in t.runs if str(a[0]).endswith(("fill.sh", "flowy-task-step"))], [])
                self.assertEqual(t.log, [("tick", "feat", "--task", "2"), ("request-done", "r5")])

    def test_runner_is_read_from_the_workspace_config(self):
        t = Tick(self)
        t.is_tick()
        self.assertEqual(len(t.runs), 1, t.runs)
        [(argv, kwargs)] = t.runs
        self.assertEqual(argv, [str(headless.ROOT / "bin" / "flowy"), "ws", "planning.runner"])
        self.assertEqual(kwargs["env"]["FLOWY_WS"], "alpha")

    def test_start_tick_refusal_note(self):
        reason = "task 2 depends on task 1, which is not merged"
        t = Tick(self)
        t.tick_result = (1, f"flowy-tick: {reason}\n")
        ok, error = t.start()
        self.assertFalse(ok)
        self.assertIn(reason, error)
        self.assertEqual(t.note(), f"start refused: {reason}")
        self.assertEqual(t.log, [("tick", "feat", "--task", "2"), ("task", "2", f"note=start refused: {reason}"),
                                 ("request-done", "r5")])
        self.assertEqual(t.popens, [])

    def test_start_tick_refusal_note_is_one_short_line(self):
        t = Tick(self)
        t.tick_result = (1, "flowy-tick: " + "word\n" * 200)
        self.assertFalse(t.start()[0])
        self.assertTrue(t.note().startswith("start refused: word word"), t.note())
        self.assertNotIn("\n", t.note())
        self.assertLessEqual(len(t.note()), 300)

    def test_start_tick_that_cannot_run_is_reported(self):
        for error in (OSError("no flowy"), subprocess.TimeoutExpired("flowy", 330)):
            with self.subTest(error=type(error).__name__):
                t = Tick(self)
                t.tick_error = error
                ok, why = t.start()
                self.assertFalse(ok)
                self.assertTrue(why)
                self.assertIsNotNone(t.note())
                self.assertIn(("request-done", "r5"), t.log)
                self.assertEqual(t.popens, [])

    def test_start_model_unchanged(self):
        for name, runner in (("unset", UNSET), ("model", "model")):
            with self.subTest(name):
                t = Tick(self, config=runner)
                self.assertIs(t.is_tick(), False)
                self.assertEqual(t.start(), (True, ""))
                self.assertEqual(t.ticks(), [])
                self.assertEqual(len(t.popens), 1)
                self.assertTrue(t.fill_argv())
                self.assertIn(("attempt", "2"), t.log)

    def test_unreadable_runner_config_starts_nothing(self):
        t = Tick(self, config=(2, "flowy: broken flowy.yaml\n"))
        ok, error = t.start()
        self.assertFalse(ok)
        self.assertIn("broken flowy.yaml", error)
        self.assertEqual((t.ticks(), t.popens), ([], []))
        self.assertIn(("request-done", "r5"), t.log)

    def test_active_flow_dead_launcher_continues(self):
        t = Tick(self, **running_flow())
        t.claim()  # nobody holds it: the launcher is gone
        self.assertEqual(t.start(), (True, ""))
        self.assertEqual([argv for argv, _ in t.ticks()], [t.tick_argv()])
        self.assertEqual(t.log, [("tick", "feat"), ("request-done", "r5")])

    def test_existing_suite_unchanged(self):
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(test_board_headless.HeadlessTests)
        result = unittest.TestResult()
        suite.run(result)
        self.assertGreater(result.testsRun, 0)
        self.assertEqual([str(test) for test, _ in result.failures + result.errors], [])


class TextTest(Refusals):
    TEXT = "use the existing helper ```now```"

    def plan(self, t):
        path = t.T / "0_plan.md"
        path.write_text("# Task 2\n", encoding="utf-8")
        return path

    def test_text_is_appended_to_the_plan_before_the_tick(self):
        t = Tick(self)
        plan, seen = self.plan(t), []
        run = t.run

        def fake_run(argv, **kwargs):
            if argv[1:2] == ["tick"]:
                seen.append(plan.read_text(encoding="utf-8"))
            return run(argv, **kwargs)

        t.run = fake_run
        self.assertEqual(t.tick(payload={"task": 2, "text": f"  {self.TEXT}\n"}), (True, ""))
        self.assertEqual(seen, [f"# Task 2\n\n{headless._dev_note(self.TEXT)}\n"])

    def test_text_is_not_appended_by_a_refused_start(self):
        t = Tick(self)
        plan = self.plan(t)
        self.assert_refused(t, t.tick(payload={"task": 2, "worktree": False, "text": self.TEXT}), "worktree")
        self.assertEqual(plan.read_text(encoding="utf-8"), "# Task 2\n")

    def test_text_is_refused_on_an_active_flow(self):
        t = Tick(self, needs=["task-2"], **running_flow())
        t.claim()
        plan = self.plan(t)
        self.assert_refused(t, t.tick(payload={"task": 2, "text": self.TEXT}), "text")
        self.assertEqual(plan.read_text(encoding="utf-8"), "# Task 2\n")
        self.assertNotIn(("done", "task-2"), t.log)


class ClosedPrTest(unittest.TestCase):
    def test_refused_tick_start_drops_the_closed_pr(self):
        for note, extra in (("PR #12 closed unmerged", ["pr="]), ("PR #12 closed unmerged, see log", [])):
            with self.subTest(note):
                t = Tick(self, runner="tick", stage="failed", attempt=1, pr="12", note=note)
                t.tick_result = (1, "flowy-tick: done\n")
                self.assertFalse(t.tick()[0])
                self.assertEqual([c for c in t.log if c[0] == "task"],
                                 [("task", "2", "note=start refused: done", *extra)])


class RetryTest(Refusals):
    def test_retry_tick_task(self):
        for needs, stage in ((["task-2"], "failed"), ([], "blocked")):
            with self.subTest(needs=needs, stage=stage):
                t = Tick(self, needs=needs, **{**running_flow("failed"), "stage": stage})
                self.assertIs(t.is_tick(), True)
                self.assertEqual(t.tick(), (True, ""))
                done = [("done", "task-2")] if needs else []
                self.assertEqual(t.log, [*done, ("tick", "feat", "--task", "2"), ("request-done", "r5")])
                self.assertEqual(t.popens, [])

    def test_started_model_task_stays(self):
        for name, task in (("no runner key", {"stage": "failed", "attempt": 1}),
                           ("implementation", {"stage": "implementation", "attempt": 1}),
                           ("todo with an attempt", {"stage": "todo", "attempt": 1}),
                           ("model runner", {"stage": "todo", "runner": "model"})):
            with self.subTest(name):
                t = Tick(self, **task)
                self.assertIs(t.is_tick(), False)
                self.assertEqual(t.start(), (True, ""))
                self.assertEqual(t.ticks(), [])
                self.assertEqual(len(t.popens), 1)

    def test_tick_worktree_false_refused(self):
        t = Tick(self)
        self.assert_refused(t, t.tick(payload={"task": 2, "worktree": False}), "worktree")

    def test_start_already_running(self):
        t = Tick(self, needs=["task-2"], **running_flow())
        with open(t.claim()) as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)  # the launcher holds it for its whole life
            self.assert_refused(t, t.tick(), "already running")
        self.assertNotIn(("done", "task-2"), t.log)

    def test_missing_worktree_refused(self):
        with self.subTest("recorded worktree is gone"):
            t = Tick(self, **running_flow("failed"))
            t.st["tasks"]["2"]["worktree"] = str(t.root / "gone")
            t.save()
            self.assert_refused(t, t.tick(), "worktree")


@unittest.skipIf(board is None, "textual is not installed")
class TickScreenCase(BoardCase):
    def fakes(self, tick):
        """tick_task answers `tick`; start_tick records its arguments; no request is delivered."""
        self.threads = []

        def fake_tick_task(st, n):
            self.threads.append(threading.current_thread())
            return tick

        def fake_start_tick(st, n, rid, payload):
            self.threads.append(threading.current_thread())
            return True, ""

        def patch(target, name, **kwargs):
            patcher = mock.patch.object(target, name, **kwargs)
            self.addCleanup(patcher.stop)
            return patcher.start()

        self.state = patch(agterm, "run_flowy_state", return_value=state_result("r9\n"))
        self.deliver = patch(agterm, "deliver", return_value=True)
        patch(headless, "tick_task", side_effect=fake_tick_task)
        self.start_tick = patch(headless, "start_tick", side_effect=fake_start_tick)
        self.start_headless = patch(headless, "start_headless", return_value=(True, ""))

    def use_agterm(self, on):
        patcher = mock.patch.object(agterm, "has_agterm", return_value=on)
        patcher.start()
        self.addCleanup(patcher.stop)

    def requests(self):
        return [(c.args[2], json.loads(c.args[3])) for c in self.state.call_args_list if c.args[1] == "request"]

    def assert_tick_started(self, kind, payload):
        self.assertEqual(self.requests(), [(kind, payload)])
        self.start_tick.assert_called_once()
        self.assertEqual(self.start_tick.call_args.args[1:], (2, "r9", payload))
        self.start_headless.assert_not_called()
        self.deliver.assert_not_called()
        self.assertNotIn(threading.main_thread(), self.threads, "tick_task and start_tick run in the worker")

    async def confirm_start(self):
        async with board.Board().run_test(size=(160, 50)) as pilot:
            await open_task(pilot, "2")
            await pilot.press("s")
            await settle(pilot)
            self.assertEqual(screen_name(pilot.app), "StartDialog", notes(pilot.app))
            pilot.app.screen.query_one("#confirm").press()
            await settle(pilot)
            return notes(pilot.app)

    async def press_retry(self):
        async with board.Board().run_test(size=(160, 50)) as pilot:
            await open_feature(pilot)
            await highlight(pilot, "t:2")
            await pilot.press("t")
            await settle(pilot)
            return notes(pilot.app)


class StartScreenTest(TickScreenCase):
    async def test_agterm_start_tick_no_request_to_orchestrator(self):
        for on in (True, False):
            with self.subTest(agterm=on), workspaces(spec({"2": {"stage": "todo", "title": "second"}})):
                self.use_agterm(on)
                self.fakes(tick=True)
                with mock.patch("screens.task.send_request", return_value=("r9", "", True)) as send:
                    await self.confirm_start()
                send.assert_not_called()
                self.assert_tick_started("start-task", {"task": 2, "force": False})

    async def test_agterm_start_model_task_sends_request(self):
        with workspaces(spec({"2": {"stage": "todo", "title": "second"}})):
            self.use_agterm(True)
            self.fakes(tick=False)
            with mock.patch("screens.task.send_request", return_value=("r9", "", True)) as send:
                await self.confirm_start()
            send.assert_called_once()
            self.assertEqual(send.call_args.args[1:], ("start-task", {"task": 2, "force": False}))
            self.start_tick.assert_not_called()

    async def test_tick_start_keeps_the_start_gate(self):
        for on in (True, False):
            with self.subTest(agterm=on), workspaces(spec({"2": {"stage": "todo", "title": "second"}})):
                self.use_agterm(on)
                self.fakes(tick=True)
                # passes when the dialog opens, refuses at the confirm
                with mock.patch.object(headless, "start_gate", side_effect=["", "gate says no"]):
                    found = await self.confirm_start()
                self.assertTrue([m for m in found if "gate says no" in m], found)
                self.start_tick.assert_not_called()
                self.assertEqual(self.requests(), [])


class UnreadableRunnerScreenTest(TickScreenCase):
    TASKS = (("start", {"stage": "todo", "title": "second"}, "not started"),
             ("retry", {"stage": "failed", "title": "second", "attempt": 1}, "not retried"))

    async def test_unreadable_runner_keeps_the_app_running(self):
        for press, task, message in self.TASKS:
            with self.subTest(press), workspaces(spec({"2": task})):
                self.use_agterm(True)
                self.fakes(tick=True)
                headless.tick_task.side_effect = RuntimeError("broken flowy.yaml")
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    if press == "start":
                        await open_task(pilot, "2")
                        await pilot.press("s")
                        await settle(pilot)
                        pilot.app.screen.query_one("#confirm").press()
                    else:
                        await open_feature(pilot)
                        await highlight(pilot, "t:2")
                        await pilot.press("t")
                    await settle(pilot)
                    found = notes(pilot.app)
                    self.assertTrue(pilot.app.is_running)
                self.assertTrue([m for m in found if message in m and "broken flowy.yaml" in m], found)
                self.start_tick.assert_not_called()
                self.assertEqual(self.requests(), [])


class QuestionScreenTest(TickScreenCase):
    async def test_start_waits_for_an_unanswered_tick_question(self):
        for extra, blocked in (({}, True), ({"answer": "yes"}, False)):
            state = spec({"2": {"stage": "implementation", "title": "second", "runner": "tick", "attempt": 1}})
            state["alpha"]["feat"]["needs"] = [{"id": "tq-2-1", "text": "which?", "task": 2, **extra}]
            with self.subTest(blocked=blocked), workspaces(state):
                self.use_agterm(False)
                self.fakes(tick=True)
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await open_task(pilot, "2")
                    await pilot.press("s")
                    await settle(pilot)
                    screen, found = screen_name(pilot.app), notes(pilot.app)
                self.assertEqual("answer its question in the Inbox first" in found, blocked, found)
                self.assertEqual(screen == "StartDialog", not blocked, found)


class RetryScreenTest(TickScreenCase):
    TICK_TASK = {"stage": "failed", "title": "second", "runner": "tick", "attempt": 1}

    async def test_retry_tick_task_calls_start_tick(self):
        for on in (True, False):
            with self.subTest(agterm=on), workspaces(spec({"2": self.TICK_TASK})):
                self.use_agterm(on)
                self.fakes(tick=True)
                with mock.patch("screens.feature.send_request", return_value=("r9", "", True)) as send:
                    await self.press_retry()
                send.assert_not_called()
                self.assert_tick_started("retry", {"task": 2})

    async def test_tick_retry_keeps_the_start_gate(self):
        for on in (True, False):
            with self.subTest(agterm=on), workspaces(spec({"2": self.TICK_TASK})):
                self.use_agterm(on)
                self.fakes(tick=True)
                with mock.patch.object(headless, "start_gate", return_value="gate says no"):
                    found = await self.press_retry()
                self.assertTrue([m for m in found if "gate says no" in m], found)
                self.start_tick.assert_not_called()
                self.assertEqual(self.requests(), [])

    async def test_retry_model_task_sends_request(self):
        with workspaces(spec({"2": {"stage": "failed", "title": "second", "attempt": 1}})):
            self.use_agterm(True)
            self.fakes(tick=False)
            with mock.patch("screens.feature.send_request", return_value=("r9", "", True)) as send:
                await self.press_retry()
            send.assert_called_once()
            self.assertEqual(send.call_args.args[1:], ("retry", {"task": 2}))
            self.start_tick.assert_not_called()

    async def test_retry_model_task_outside_agterm_needs_agterm(self):
        with workspaces(spec({"2": {"stage": "failed", "title": "second", "attempt": 1}})):
            self.use_agterm(False)
            self.fakes(tick=False)
            with mock.patch("screens.feature.send_request", return_value=("r9", "", True)) as send:
                found = await self.press_retry()
            self.assertIn("needs agterm", found)
            send.assert_not_called()
            self.start_tick.assert_not_called()
            self.assertEqual(self.requests(), [])


if __name__ == "__main__":
    unittest.main()
