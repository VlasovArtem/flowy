"""START and RETRY from the board run `flowy tick` for a tick task (tui/headless.py)."""
import contextlib
import io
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
import flowy_schedule_inputs  # noqa: E402

UNSET = "model"  # the real `flowy ws engine` prints `model` when no level sets it


class Tick(Launch):
    """Launch with a task in state.json, a fake `flowy ws engine` and a fake `flowy tick`.

    `log` holds the state writes and the tick runs in order."""

    def __init__(self, case, config="tick", needs=(), **task):
        super().__init__(case)
        self.st["tasks"]["2"] = {"branch": test_board_headless.BRANCH, "base": "main", "stage": "todo", **task}
        self.st["needs"] = [{"id": i, "text": "t", "task": 2} for i in needs]
        self.config = config  # engine: a string, or (exit, stderr)
        self.config_warning = ""  # stderr of a successful `flowy ws engine` (the deprecation warning)
        self.settings = {}  # other `flowy ws` keys; a missing one is "not set"
        self.runtime = "harness"
        self.tick_result = (0, "")
        self.tick_error = None
        self.effect = "start"  # what the pass did to the request: start, refuse, keep_note, closed (nothing), none
        self.effect_on_failure = False  # the pass ended with a non-zero exit, but still acted on the request
        self.requests = [self.request()]
        self.log = []
        self.save()

    def request(self, status="done", seen=0, kind="start-task", rid="r5", **extra):
        """A request of task 2 as `flowy-state request` records it."""
        return {"id": rid, "kind": kind, "status": status, "since": "t",
                "payload": {"task": 2, "seen": {"attempt": seen, "stopped": False}, **extra}}

    def apply_effect(self):
        """The pass of the fake tick: the request closed and, for `start`, the attempt raised."""
        task = self.st["tasks"]["2"]
        if self.effect == "none":
            return
        for r in self.requests:
            r["status"] = "done"
        if self.effect == "start":
            task["attempt"] = (task.get("attempt") or 0) + 1
        elif self.effect in ("refuse", "keep_note"):
            for r in self.requests:
                r["reason"] = "x" if self.effect == "refuse" else "PR #12 closed unmerged"
            if self.effect == "refuse":
                task["note"] = "start refused: x"
        self.save()

    @contextlib.contextmanager
    def patched(self):
        # `flowy ws` is answered by self.run: without this the in-process config reader bypasses the fake
        with super().patched(), mock.patch.object(flowy_schedule_inputs, "IN_PROCESS", False):
            yield

    def save(self):
        state = {"feature": "feat", "stage": "in-progress", "tasks": self.st["tasks"], "needs": self.st["needs"],
                 "requests": self.requests}
        (self.F / "state.json").write_text(json.dumps(state), encoding="utf-8")

    def run(self, argv, **kwargs):
        if argv[1:2] == ["runtime"]:
            self.runs.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, f"{self.runtime}\n", "")
        if argv[1:2] == ["ws"] and argv[2] != "engine":
            self.runs.append((argv, kwargs))
            if argv[2] in self.settings:
                return subprocess.CompletedProcess(argv, 0, f"{self.settings[argv[2]]}\n", "")
            return subprocess.CompletedProcess(argv, 2, "", f"flowy: {argv[2]} not set\n")
        if argv[1:2] == ["ws"]:  # `engine`
            self.runs.append((argv, kwargs))
            if isinstance(self.config, tuple):
                return subprocess.CompletedProcess(argv, self.config[0], "", self.config[1])
            return subprocess.CompletedProcess(argv, 0, f"{self.config}\n", self.config_warning)
        if argv[1:2] == ["tick"]:
            self.runs.append((argv, kwargs))
            self.log.append(("tick", *argv[2:]))
            if self.tick_error:
                raise self.tick_error
            if self.tick_result[0] == 0 or self.effect_on_failure:
                self.apply_effect()
            return subprocess.CompletedProcess(argv, self.tick_result[0], "", self.tick_result[1])
        return super().run(argv, **kwargs)

    def state(self, fdir, cmd, *args, **kwargs):
        self.log.append((cmd, *args))
        return super().state(fdir, cmd, *args, **kwargs)

    def tick(self, rid="r5", payload=None):
        """headless.start_tick: (severity, text)."""
        with self.patched(), mock.patch.object(headless, "WAIT_LIMIT", 0.3), \
                mock.patch.object(headless, "WAIT_STEP", 0.01):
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


class StartTest(unittest.TestCase):
    """The board runs a plain `flowy tick <feature>`; the refusals, the text and the closing are the tick's."""

    def assert_nothing_written(self, t):
        self.assertEqual([c for c in t.log if c[0] != "tick"], [], "the board writes no note, request or need")

    def test_start_tick_runs_flowy_tick(self):
        for name, task in (("config", {}), ("recorded", {"runner": "tick"})):
            with self.subTest(name):
                t = Tick(self, **task)
                self.assertIs(t.is_tick(), True)
                self.assertEqual(t.start(), (True, ""))
                [(argv, kwargs)] = t.ticks()
                self.assertEqual(argv, t.tick_argv())
                self.assertEqual(kwargs["timeout"], 330)
                self.assertEqual(kwargs["env"]["FLOWY_WS"], "alpha")
                self.assertFalse((t.T / ".run" / "coordinator.md").exists())
                self.assertFalse((t.T / ".run" / "coordinator.pid").exists())
                self.assertEqual(t.popens, [])
                self.assertEqual([a for a, _ in t.runs if str(a[0]).endswith(("fill.sh", "flowy-task-step"))], [])
                self.assertEqual(t.log, [("tick", "feat")])

    def test_runner_is_read_from_the_workspace_config(self):
        warning = "planning.runner is deprecated, use engine"
        flowy_schedule_inputs._warned = False  # once per process: start from a process that has not warned
        t = Tick(self)
        t.config_warning = warning + "\n"
        with contextlib.redirect_stderr(io.StringIO()) as err:
            t.is_tick()
            self.assertEqual(len(t.runs), 1, t.runs)
            [(argv, kwargs)] = t.runs
            self.assertEqual(argv, [str(headless.ROOT / "bin" / "flowy"), "ws", "engine"])
            self.assertEqual(kwargs["env"]["FLOWY_WS"], "alpha")
            t.is_tick()  # a second read
        self.assertEqual(err.getvalue().count(warning), 1, err.getvalue())  # forwarded once

    def test_a_validation_error_naming_the_missing_text_is_not_unset(self):
        t = Tick(self, config=(1, "flowy: invalid engine 'engine not set' (model|tick)\n"))
        with t.patched(), self.assertRaises(RuntimeError) as caught:
            headless.configured_runner(t.st)
        self.assertIn("model|tick", str(caught.exception))
        self.assertEqual(len(t.runs), 1)

    def test_the_warning_is_forwarded_once_across_both_readers(self):
        warning = "planning.runner is deprecated, use engine"
        flowy_schedule_inputs._warned = False
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(flowy_schedule_inputs.forward_warning(f"{warning}\nboom\n"), "boom")
            self.assertEqual(flowy_schedule_inputs.forward_warning(f"{warning}\n"), "")
        self.assertEqual(err.getvalue().count(warning), 1)

    def test_start_tick_failure_is_the_tick_stderr(self):
        reason = "lock busy: another tick is at work, try again"
        t = Tick(self)
        t.tick_result = (1, f"flowy-tick: {reason}\n")
        t.effect = "none"
        t.requests = [t.request(status="open")]  # the pass did not get to it
        t.save()
        ok, error = t.start()
        self.assertFalse(ok)
        self.assertEqual(error, f"{reason}; the request stays queued")
        self.assertEqual(t.tick(), ("error", f"{reason}; the request stays queued"))
        self.assertEqual(t.popens, [])
        self.assert_nothing_written(t)

    def test_start_tick_timeout_with_open_request_says_it_stays_queued(self):
        t = Tick(self)
        t.tick_error = subprocess.TimeoutExpired("flowy", 330)
        t.effect = "none"
        t.requests = [t.request(status="open")]
        t.save()
        severity, text = t.tick()
        self.assertEqual(severity, "error")
        self.assertIn("the request stays queued", text)

    def test_start_tick_that_cannot_run_is_reported(self):
        for error in (OSError("no flowy"), subprocess.TimeoutExpired("flowy", 330)):
            with self.subTest(error=type(error).__name__):
                t = Tick(self)
                t.tick_error = error
                ok, why = t.start()
                self.assertFalse(ok)
                self.assertTrue(why)
                self.assertEqual(t.tick()[0], "error")
                self.assertEqual(t.popens, [])
                self.assert_nothing_written(t)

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
        t.effect = "closed"
        t.requests[0] = t.request(seen=1)
        self.assertEqual(t.tick()[0], "warning")
        self.assertEqual([argv for argv, _ in t.ticks()], [t.tick_argv()])
        self.assertEqual(t.log, [("tick", "feat")])

    def test_existing_suite_unchanged(self):
        suite = unittest.defaultTestLoader.loadTestsFromTestCase(test_board_headless.HeadlessTests)
        result = unittest.TestResult()
        suite.run(result)
        self.assertGreater(result.testsRun, 0)
        self.assertEqual([str(test) for test, _ in result.failures + result.errors], [])


class TextTest(unittest.TestCase):
    def test_text_is_left_to_the_tick(self):
        """The board never writes the start text: the tick adds it to the plan when it starts or continues the task
        (tests/test_flowy_tick_requests); a request on a running flow is closed and its text is not used."""
        for task in ({}, running_flow()):
            with self.subTest(active=bool(task)):
                t = Tick(self, **task)
                plan = t.T / "0_plan.md"
                plan.write_text("# Task 2\n", encoding="utf-8")
                t.tick(payload={"task": 2, "text": "use the helper", "worktree": False})
                self.assertEqual(plan.read_text(encoding="utf-8"), "# Task 2\n")
                self.assertEqual([argv for argv, _ in t.ticks()], [t.tick_argv()])
                self.assertEqual(t.log, [("tick", "feat")])


class ClosedPrTest(unittest.TestCase):
    def test_refused_tick_start_leaves_the_closed_pr_to_the_tick(self):
        for note in ("PR #12 closed unmerged", "PR #12 closed unmerged, see log"):
            with self.subTest(note):
                t = Tick(self, runner="tick", stage="failed", attempt=1, pr="12", note=note)
                t.effect = "keep_note"  # the real refusal: the reason is on the request, the PR note stays
                t.requests[0]["payload"]["seen"]["attempt"] = 1
                self.assertEqual(t.tick(), ("error", "PR #12 closed unmerged"))
                self.assertEqual([c for c in t.log if c[0] == "task"], [])
                self.assertEqual(t.st["tasks"]["2"]["note"], note)


class RetryTest(unittest.TestCase):
    def test_retry_tick_task(self):
        for needs, stage in ((["task-2"], "failed"), ([], "blocked")):
            with self.subTest(needs=needs, stage=stage):
                t = Tick(self, needs=needs, **{**running_flow("failed"), "stage": stage})
                self.assertIs(t.is_tick(), True)
                t.requests[0] = t.request(kind="retry", seen=1)
                self.assertEqual(t.tick(payload={"task": 2}), ("information", ""))
                self.assertEqual(t.log, [("tick", "feat")])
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


@unittest.skipIf(board is None, "textual is not installed")
class TickScreenCase(BoardCase):
    def fakes(self, tick):
        """tick_task answers `tick`; start_tick records its arguments; no request is delivered."""
        self.threads = []

        def fake_tick_task(st, n):
            self.threads.append(threading.current_thread())
            return tick

        self.outcome = ("information", "")

        def fake_start_tick(st, n, rid, payload):
            self.threads.append(threading.current_thread())
            return self.outcome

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
                        self.assertNotEqual(screen_name(pilot.app), "StartDialog", "no dialog opens")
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
