"""The board queues the starts of tick tasks and triggers passes (ADR 0017, 0038 point 6, 0040).

A start or retry of a tick task records the request and runs a plain `flowy tick <feature>`; the pass decides. The board
then waits for the request and says what happened. After its sync, and after an answer to a `tq-`, `dep-` or `budget`
need, it starts a pass where a dry run of `claim-next` has work."""
import io
import json
import os
import subprocess
import sys
import threading
import unittest
from unittest import mock

from tests import test_board_poll, tick_case
from tests.helpers import ROOT
from tests.test_board_headless import spec
from tests.test_board_screens import board, notes, open_task, screen_name, settle, workspaces
from tests.test_board_sync import FakeRun, feature
from tests.test_board_tick_start import Tick, TickScreenCase, running_flow
from tests.state_helper import read_state

sys.path.insert(0, str(ROOT / "tui"))
import agterm  # noqa: E402
import board_sync  # noqa: E402
import headless  # noqa: E402

MERGED = {"stage": "merged", "runner": "tick", "attempt": 1}
EMPTY = {"picks": [], "requests": [], "needs": []}


@unittest.skipIf(board is None, "textual is not installed")
class QueueTest(TickScreenCase):
    TICK_TASKS = {"1": {"stage": "todo", "runner": "tick"}}
    TASKS = {"1": MERGED, "3": MERGED, "2": {"stage": "todo", "title": "second", "depends": [1, 3]}}
    send = test_board_poll.PollTest.send

    def open_pass(self, t, *, effect="none", seen=0, **payload):
        """A start request that is still open (effect none) or closed as `effect` says, then the board's start."""
        t.requests = [t.request(status="open", seen=seen, **payload)]
        t.effect = effect
        t.save()
        return t.tick(payload={"task": 2, **payload})

    def test_board_start_plain_pass(self):
        for kind, payload in (("start-task", {"task": 2, "force": False}), ("retry", {"task": 2})):
            with self.subTest(kind):
                t = Tick(self)
                t.requests = [t.request(status="open", kind=kind)]
                t.save()
                self.assertEqual(t.tick(payload=payload), ("information", ""))
                self.assertEqual([argv for argv, _ in t.ticks()], [t.tick_argv()])
                self.assertEqual(t.log, [("tick", "feat")], "no note, no request-done, no done")
                self.assertEqual(t.popens, [])

    def test_board_queued(self):
        with self.subTest("cap reached"):
            t = Tick(self)
            t.runtime, t.settings["planning.max_parallel_tasks"] = "agterm", "2"
            t.st["tasks"].update({"1": running_flow(), "3": running_flow()})
            self.assertEqual(self.open_pass(t), ("information", "queued: 2 of 2 running"))
        with self.subTest("unmet dependency"):
            t = Tick(self, depends=[1])
            t.st["tasks"]["1"] = running_flow()
            self.assertEqual(self.open_pass(t), ("information", "waits for task 1"))
        with self.subTest("forced start ignores the dependency"):
            t = Tick(self, depends=[1])
            t.st["tasks"]["1"] = running_flow()
            self.assertEqual(self.open_pass(t, force=True), ("information", "queued: 1 of 1 running"))

    def test_board_refusal_shown(self):
        t = Tick(self, stage="todo")
        self.assertEqual(self.open_pass(t, effect="refuse"), ("error", "x"))
        self.assertEqual(t.log, [("tick", "feat")])
        t = Tick(self)
        t.tick_result = (1, "flowy-tick: lock busy\n")
        self.assertEqual(self.open_pass(t), ("error", "lock busy; the request stays queued"))

    def test_board_failure_of_another_task(self):
        """The pass exits 1 for task 1 (UNPROVEN) but handled the request: the outcome comes from the request."""
        err = "flowy-tick: task 1: recover: UNPROVEN\n"
        for effect, seen, expect in (("start", 0, ("information", "")),
                                     ("closed", 0, ("warning", "nothing started: the task was already running")),
                                     ("keep_note", 0, ("error", "PR #12 closed unmerged"))):
            with self.subTest(effect):
                t = Tick(self)
                t.tick_result, t.effect_on_failure = (1, err), True
                self.assertEqual(self.open_pass(t, effect=effect, seen=seen), expect)
        with self.subTest("still open"):
            t = Tick(self)
            t.tick_result, t.effect_on_failure = (1, err), True
            self.assertEqual(self.open_pass(t), ("error", "task 1: recover: UNPROVEN; the request stays queued"))

    def test_board_refusal_reason_of_the_request(self):
        """A refusal that keeps the task note (closed PR) has its reason on the request only."""
        t = Tick(self, stage="failed", attempt=1, note="PR #12 closed unmerged")
        self.assertEqual(self.open_pass(t, effect="keep_note", seen=1), ("error", "PR #12 closed unmerged"))
        self.assertEqual(t.st["tasks"]["2"]["note"], "PR #12 closed unmerged")

    def test_board_stale_refusal_note_is_not_a_reason(self):
        """A closed request without a reason was not refused: an older `start refused:` note is not its reason."""
        t = Tick(self, note="start refused: task 2: no plan", attempt=1)
        self.assertEqual(self.open_pass(t, effect="closed", seen=1),
                         ("warning", "nothing started: the task was already running"))

    def test_board_closed_without_start(self):
        t = Tick(self)
        self.assertEqual(self.open_pass(t, effect="closed"),
                         ("warning", "nothing started: the task was already running"))
        t = Tick(self, attempt=2)  # started by the pass: above what the request saw
        self.assertEqual(self.open_pass(t, effect="closed", seen=1), ("information", ""))
        for closed, severity, attempt, seen in (
                ("already running (step red)", "warning", 0, 0),
                ("its agent had died: step red runs again", "information", 0, 0),
                ("the task stopped after this request: start it again", "warning", 1, None)):
            with self.subTest(closed):
                t = Tick(self, attempt=attempt)
                request = t.request(status="open", seen=seen or 0)
                if seen is None:  # the coordinator stores no `seen`
                    del request["payload"]["seen"]
                request["closed"] = closed
                t.requests, t.effect = [request], "closed"
                t.save()
                self.assertEqual(t.tick(payload={"task": 2}), (severity, closed))

    def test_board_pass_at_work(self):
        t = Tick(self)
        t.runtime, t.settings["planning.max_parallel_tasks"] = "agterm", "3"
        t.st["tasks"]["1"] = running_flow()
        self.assertEqual(self.open_pass(t), ("information", "a pass is at work, see the task note"))

    def test_board_logs_the_error_it_hides(self):
        t = Tick(self)
        t.config = (2, "flowy: broken engine\n")
        err = io.StringIO()
        with mock.patch.object(sys, "stderr", err):
            self.assertEqual(self.open_pass(t), ("information", "a pass is at work, see the task note"))
        self.assertIn("broken engine", err.getvalue())

    def test_board_waits_for_approval(self):
        t = Tick(self, needs=["approve-plan"])
        self.assertEqual(self.open_pass(t), ("information", "waits for the plan approval"))

    def test_board_core_path_cap(self):
        t = Tick(self)
        t.st["tasks"]["1"] = running_flow()
        t.settings["planning.max_parallel_tasks"] = "3"  # the harness runtime allows one whatever is set
        self.assertEqual(self.open_pass(t), ("information", "queued: 1 of 1 running"))
        self.assertIn(["ws", "planning.max_parallel_tasks"], [argv[1:] for argv, _ in t.runs])


    def run_sync(self, features, dry, gh=None):
        """board_sync.run_tick with `dry(feature name)` -> (exit, stdout, stderr) for the dry runs: (result, passes)."""
        def state(argv, kwargs):
            if "claim-next" in argv:
                self.assertEqual(argv[-2:], ["claim-next", "--dry-run"])
                self.assertEqual(kwargs.get("timeout"), 20)
                return dry(argv[1].rsplit("/", 1)[-1])
            return 0, "ok\n", ""

        fake = FakeRun(state=state, gh=gh)
        with mock.patch.object(subprocess, "run", fake), mock.patch.object(agterm, "trigger_tick",
                                                                           return_value="") as trigger:
            result = board_sync.run_tick(features, run=fake)
        return result, [c.args[0]["feature"] for c in trigger.call_args_list], fake

    def test_sync_triggers_feature_with_work(self):
        work = {"picks": [{"task": 1, "mode": "start", "request": None, "attempt": 1}],
                "needs": ["dep-2"], "requests": [{"request": "r1", "do": "close"}]}
        for label, lists in (("pick", {"picks": work["picks"]}), ("need", {"needs": work["needs"]}),
                             ("request", {"requests": work["requests"]})):
            with self.subTest(label):
                features = [feature("a", tasks=self.TICK_TASKS), feature("b", tasks=self.TICK_TASKS)]
                result, passes, fake = self.run_sync(
                    features, lambda name: (0, json.dumps({**EMPTY, **lists}) if name == "a" else json.dumps(EMPTY), ""))
                self.assertEqual(passes, ["a"], "one detached pass for the feature with work")
                self.assertEqual(result.failures, [])
                dry = [argv for argv, _ in fake.state_calls if "claim-next" in argv]
                self.assertEqual(sorted(a[1].rsplit("/", 1)[-1] for a in dry), ["a", "b"])

    def test_failed_listing_still_probes(self):
        """The dry run reads local state: a merge recorded elsewhere is not left waiting for a PR listing."""
        work = json.dumps({**EMPTY, "picks": [{"task": 1, "mode": "start", "request": None, "attempt": 1}]})
        result, passes, _ = self.run_sync([feature("a", tasks=self.TICK_TASKS)], lambda name: (0, work, ""),
                                          gh=lambda argv, kwargs: (1, "", "gh broke\n"))
        self.assertEqual(passes, ["a"])
        self.assertEqual(len([f for f in result.failures if "gh broke" in f]), 1, result.failures)

    def test_no_trigger_without_work(self):
        todo = {"1": {"stage": "todo"}}  # no runner, no attempt: the config may make it a tick task
        for label, features, dry, dry_runs, failures in (
                ("empty lists", [feature("a", tasks=todo)], lambda n: (0, json.dumps(EMPTY), ""), 1, 0),
                ("failing dry run", [feature("a", tasks=self.TICK_TASKS)], lambda n: (1, "", "boom\n"), 1, 1),
                ("closed feature", [feature("a", stage="closed", tasks=self.TICK_TASKS)], None, 0, 0),
                ("only started model tasks",
                 [feature("a", tasks={"1": {"stage": "implementation", "attempt": 1, "runner": "model"},
                                      "2": {"stage": "todo", "attempt": 1}})], None, 0, 0)):
            with self.subTest(label):
                result, passes, fake = self.run_sync(features, dry or (lambda n: self.fail("dry run")))
                self.assertEqual(passes, [])
                self.assertEqual(len([1 for argv, _ in fake.state_calls if "claim-next" in argv]), dry_runs)
                found = [f for f in result.failures if "boom" in f]
                self.assertEqual(len(found), failures, result.failures)
                if failures:
                    self.assertTrue(found[0].startswith("a: "), found)

    async def test_need_answer_triggers_pass(self):
        for nid, passes in (("tq-1-1", 1), ("dep-2", 1), ("budget", 1), ("spec-lint-1", 0)):
            with self.subTest(nid), test_board_poll.feature(test_board_poll.polled(nid)) as fdir, \
                    test_board_poll.processes() as seen:
                async with board.Board().run_test(size=test_board_poll.SIZE) as pilot:
                    await test_board_poll.screens.open_inbox(pilot)
                    await self.send(pilot, nid, "use A")
                    self.assertEqual(test_board_poll.stored(fdir)["answer"], "use A")
                    self.assertEqual([argv for argv, _ in seen],
                                     [[test_board_poll.FLOWY, "tick", "feat"]] * passes)


    async def test_board_no_start_gate(self):
        for on in (True, False):
            with self.subTest(agterm=on), workspaces(spec(self.TASKS)):
                self.use_agterm(on)
                self.fakes(tick=True)
                with mock.patch.object(headless, "start_gate", side_effect=AssertionError("gate")) as gate, \
                        mock.patch("subprocess.run", wraps=subprocess.run) as run:
                    await self.confirm_start()
                gate.assert_not_called()
                self.assertEqual([c for c in run.call_args_list if "flowy-task-step" in str(c.args[0][0])], [])
                self.assert_tick_started("start-task", {"task": 2, "force": False})

    async def test_board_retry_has_no_start_gate(self):
        tasks = {**self.TASKS, "2": {"stage": "failed", "title": "second", "attempt": 1, "depends": [1, 3]}}
        with workspaces(spec(tasks)):
            self.use_agterm(False)
            self.fakes(tick=True)
            with mock.patch.object(headless, "start_gate", return_value="gate says no") as gate:
                await self.press_retry()
            gate.assert_not_called()
            self.assert_tick_started("retry", {"task": 2})

    async def test_board_shows_the_outcome(self):
        """The text and severity of a tick start or retry as the screens show them."""
        for press, verb in (("start", "started"), ("retry", "retried")):
            for outcome, expect in ((("error", "lock busy"), f"task 2 not {verb}: lock busy"),
                                    (("information", "queued: 1 of 1 running"), "task 2: queued: 1 of 1 running"),
                                    (("information", ""), f"task 2 {verb} on tick")):
                task = ({"stage": "todo", "title": "second"} if press == "start"
                        else {"stage": "failed", "title": "second", "attempt": 1})
                with self.subTest(press=press, outcome=outcome), workspaces(spec({"2": task})):
                    self.use_agterm(False)
                    self.fakes(tick=True)
                    self.outcome = outcome
                    found = await (self.confirm_start() if press == "start" else self.press_retry())
                    self.assertIn(expect, found)

    async def test_board_tick_start_without_worktree_is_refused_at_once(self):
        """The tick refuses a start without a worktree only once it picks it: a queued one would block other starts."""
        with workspaces(spec(self.TASKS)):
            self.use_agterm(False)
            self.fakes(tick=True)
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_task(pilot, "2")
                await pilot.press("s")
                await settle(pilot)
                pilot.app.screen.query_one("#worktree").value = False
                pilot.app.screen.query_one("#confirm").press()
                await settle(pilot)
                self.assertIn("a tick task always uses a worktree", notes(pilot.app))
            self.assertEqual(self.requests(), [])
            self.start_tick.assert_not_called()

    async def test_board_dialog_opens_without_gate(self):
        with workspaces(spec(self.TASKS)):
            self.use_agterm(False)
            self.fakes(tick=True)
            with mock.patch.object(headless, "start_gate", return_value="gate says no") as gate:
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await open_task(pilot, "2")
                    await pilot.press("s")
                    await settle(pilot)
                    self.assertEqual(screen_name(pilot.app), "StartDialog", notes(pilot.app))
            gate.assert_not_called()
            self.assertEqual(self.requests(), [], "no note and no request before the dialog is confirmed")
        with self.subTest("model task"), workspaces(spec(self.TASKS)):
            self.fakes(tick=False)
            with mock.patch.object(headless, "start_gate", return_value="gate says no") as gate:
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await open_task(pilot, "2")
                    await pilot.press("s")
                    await settle(pilot)
                    self.assertNotEqual(screen_name(pilot.app), "StartDialog")
                    self.assertIn("gate says no", notes(pilot.app))
            gate.assert_called_once()
            self.start_tick.assert_not_called()

    async def test_model_start_unchanged(self):
        for on in (True, False):
            for press in ("start", "retry"):
                task = ({"stage": "todo", "title": "second"} if press == "start"
                        else {"stage": "failed", "title": "second", "attempt": 1})
                with self.subTest(agterm=on, press=press), workspaces(spec({"2": task})):
                    self.use_agterm(on)
                    self.fakes(tick=False)
                    module = "screens.task" if press == "start" else "screens.feature"
                    kind, payload = (("start-task", {"task": 2, "force": False}) if press == "start"
                                     else ("retry", {"task": 2}))
                    with mock.patch(f"{module}.send_request", return_value=("r9", "", True)) as send, \
                            mock.patch.object(headless, "start_gate", return_value="") as gate:
                        found = await (self.confirm_start() if press == "start" else self.press_retry())
                    self.start_tick.assert_not_called()
                    if on:
                        send.assert_called_once()
                        self.assertEqual(send.call_args.args[1:], (kind, payload))
                        self.start_headless.assert_not_called()
                    elif press == "start":
                        send.assert_not_called()
                        gate.assert_called()  # the model path keeps the gate
                        self.start_headless.assert_called_once()
                        self.assertEqual(self.start_headless.call_args.args[1:], (2, "r9", payload))
                    else:
                        self.assertIn("needs agterm", found)
                        send.assert_not_called()


    def lock_fixture(self):
        """The fixture of tests/tick_case.py (fake agents, a real `flowy tick`), as a helper of this test."""
        if not tick_case.HAS_YQ:
            self.skipTest("yq is required")
        cls = type("LockFixture", (tick_case.TickCase,), {})
        cls.setUpClass()
        self.addCleanup(cls.doClassCleanups)
        fixture = cls("runTest")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        return fixture

    def test_board_lock_held_starts_once(self):
        """The board's pass finds the tick lock held: it leaves its work to the holder, which starts the request."""
        f = self.lock_fixture()
        f.waits_then_stops()
        f.hold("unlock")
        holder = f.start_tick()  # a pass at work: it holds the lock until its hook is released
        f.reached("unlock")
        f.add_task(2)
        rid = f.state("request", "start-task", json.dumps({"task": 2})).stdout.strip()
        st = {"_dir": f.feature, "_ws": "ws", "feature": "demo"}
        result = []

        def board_start():
            with mock.patch.object(headless, "ROOT", f.fh), mock.patch.dict(os.environ, f.env), \
                    mock.patch.object(headless, "WAIT_LIMIT", tick_case.WAIT):
                result.append(headless.start_tick(st, 2, rid, {"task": 2}))

        worker = threading.Thread(target=board_start)
        worker.start()
        f.until(f.again().exists, "the board's pass to leave its work")
        self.assertEqual(f.tstate(2).get("attempt") or 0, 0, "the board's pass started nothing")
        (f.hook / "unlock.go").write_text("")  # the holder goes on: it sees the work left for it
        worker.join(timeout=tick_case.WAIT)
        holder.wait(timeout=tick_case.WAIT)
        self.assertEqual(result, [("information", "")])
        self.assertEqual(f.tstate(2).get("attempt"), 1)
        f.until(lambda: f.agents(2), "the branch agent of task 2")
        self.assertEqual(f.agents(2).count("branch"), 1, f.agents(2))
        state = read_state(f.feature)
        self.assertEqual([r["status"] for r in state["requests"] if r["id"] == rid], ["done"])
        f.release(2)
        f.until(lambda: not f.running(), "the runners to end")


if __name__ == "__main__":
    unittest.main()
