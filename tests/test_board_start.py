"""Starting a task from the board's task screen under agterm (key `s`). Needs textual; skipped without it."""
import json
import os
import pathlib
import sys
import threading
import unittest
from unittest import mock

from tests.board_case import BoardCase
from tests.helpers import write
from tests.test_flowy_task_worktree import HAS_YQ
from tests.test_board_screens import (agterm, board, notes, open_task, screen_name, screen_text, settle,
                                      state_result, workspaces)

if board is not None:
    import headless
    from textual.widgets import Button, Input, Static, Switch

REFUSED = ("pr-review", "testing", "release-ready", "merged", "released", "closed")
CONTINUED = ("implementation", "ai-review", "blocked", "failed", "stalled")
STARTABLE = ("todo", "failed", "stalled")


def spec(tasks, requests=()):
    return {"alpha": {"feat": {"stage": "in-progress", "tasks": tasks, "requests": list(requests)}}}


def start_request(rid, task, status="open", force=False):
    return {"id": rid, "kind": "start-task", "status": status, "payload": {"task": task, "force": force}}


def dialog_text(app):
    return "\n".join(w.render().plain for w in app.screen.query(Static))


@unittest.skipIf(board is None, "textual is not installed")
class StartTests(BoardCase):
    def patched(self, root=None, rid="r7", has=True, real_gate=False):
        """Patch flowy-state (it writes the recorded request into state.json) and deliver; yields the mocks."""
        calls = []

        def run_state(fdir, *args, **kwargs):
            calls.append(args)
            if args[:2] == ("request", "start-task") and root is not None:
                path = pathlib.Path(fdir) / "state.json"
                state = json.loads(path.read_text(encoding="utf-8"))
                state.setdefault("requests", []).append(
                    {"id": rid, "kind": "start-task", "status": "open", "payload": json.loads(args[2])})
                path.write_text(json.dumps(state), encoding="utf-8")
            return state_result(f"{rid}\n")

        stack = [mock.patch.object(agterm, "has_agterm", return_value=has),
                 mock.patch.object(agterm, "run_flowy_state", side_effect=run_state),
                 mock.patch.object(agterm, "deliver", return_value=True)]
        if real_gate:
            self.real_start_gate()
        started = [p.start() for p in stack]
        for p in stack:
            self.addCleanup(p.stop)
        return mock.Mock(state=started[1], deliver=started[2], calls=calls)

    def assert_note(self, app, text, severity=None):
        found = [n for n in app._notifications if text in n.message]
        self.assertTrue(found, f"{text!r} not in {notes(app)}")
        if severity:
            self.assertEqual(found[0].severity, severity)

    async def confirm(self, pilot):
        pilot.app.screen.query_one("#confirm", Button).press()
        await settle(pilot)

    async def test_start_agterm_records_and_delivers(self):
        with workspaces(spec({"2": {"stage": "todo", "title": "second"}})) as root:
            flowy = self.patched(root)
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_task(pilot, "2")
                await pilot.press("s")
                await settle(pilot)
                self.assertEqual(screen_name(pilot.app), "StartDialog")
                await self.confirm(pilot)
                flowy.state.assert_called_once()
                fdir, cmd, kind, payload = flowy.state.call_args.args
                self.assertEqual((pathlib.Path(fdir), cmd, kind), (root / "alpha/features/feat", "request", "start-task"))
                self.assertEqual(payload, '{"task": 2, "force": false}')
                flowy.deliver.assert_called_once()
                self.assertEqual(flowy.deliver.call_args.args[1], "START r7")
                kwargs = flowy.deliver.call_args.kwargs
                self.assertEqual((kwargs["brief_kind"], kwargs["brief_ref"]), ("request", "r7"))
                self.assertEqual(screen_name(pilot.app), "TaskScreen")
                await pilot.press("g")
                await settle(pilot)
                self.assertIn("start requested", screen_text(pilot.app))
                self.assertEqual([(r["kind"], r["status"], r["payload"]["task"])
                                  for r in pilot.app.screen.st["requests"]], [("start-task", "open", 2)])

    async def test_start_twice_shows_existing(self):
        tasks = {"2": {"stage": "todo", "title": "second"}, "4": {"stage": "todo", "title": "fourth"}}
        with workspaces(spec(tasks, [start_request("r3", 2), start_request("r5", 4, status="done")])):
            flowy = self.patched(has=False)  # the existing request is reported before the agterm check
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_task(pilot, "2")
                await pilot.press("s")
                await settle(pilot)
                self.assert_note(pilot.app, "start already requested (r3)", "warning")
                self.assertEqual(screen_name(pilot.app), "TaskScreen")
                flowy.state.assert_not_called()
                flowy.deliver.assert_not_called()
        # a request for another task does not block: task 4's open request leaves task 2 startable
        with workspaces(spec(tasks, [start_request("r6", 4)])):
            flowy = self.patched()
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_task(pilot, "2")
                await pilot.press("s")
                await settle(pilot)
                self.assertEqual(screen_name(pilot.app), "StartDialog")
                self.assertNotIn("already requested", " ".join(notes(pilot.app)))
                flowy.state.assert_not_called()

    async def test_start_done_request_does_not_block(self):
        tasks = {"2": {"stage": "todo", "title": "second"}}
        with workspaces(spec(tasks, [start_request("r3", 2, status="done")])):
            flowy = self.patched()
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_task(pilot, "2")
                await pilot.press("s")
                await settle(pilot)
                self.assertEqual(screen_name(pilot.app), "StartDialog")
                self.assertNotIn("already requested", " ".join(notes(pilot.app)))
                flowy.state.assert_not_called()

    async def test_start_busy(self):
        tasks = {"2": {"stage": "todo", "title": "second"}}
        with workspaces(spec(tasks)):
            flowy = self.patched()
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_task(pilot, "2")
                pilot.app.screen._starting = True
                await pilot.press("s")
                await settle(pilot)
                self.assert_note(pilot.app, "start already running", "warning")
                self.assertEqual(screen_name(pilot.app), "TaskScreen")
                flowy.state.assert_not_called()
                flowy.deliver.assert_not_called()

    async def test_start_unmet_deps_requires_force(self):
        def tasks(dep):
            return {"1": {"stage": dep, "title": "first"}, "2": {"stage": "todo", "title": "second", "depends": [1]}}

        with workspaces(spec(tasks("todo"))) as root:
            flowy = self.patched(root)
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_task(pilot, "2")
                await pilot.press("s")
                await settle(pilot)
                self.assertEqual(screen_name(pilot.app), "StartDialog")
                text = dialog_text(pilot.app)
                self.assertIn("#1", text)
                self.assertIn("start anyway", text)
                pilot.app.screen.query_one("#cancel", Button).press()
                await settle(pilot)
                self.assertEqual(screen_name(pilot.app), "TaskScreen")
                flowy.state.assert_not_called()
                flowy.deliver.assert_not_called()
                await pilot.press("s")
                await settle(pilot)
                await self.confirm(pilot)
                self.assertEqual(flowy.state.call_args.args[3], '{"task": 2, "force": true}')
        with workspaces(spec(tasks("merged"))) as root:
            flowy = self.patched(root)
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_task(pilot, "2")
                await pilot.press("s")
                await settle(pilot)
                self.assertEqual(screen_name(pilot.app), "StartDialog")
                self.assertNotIn("start anyway", dialog_text(pilot.app).lower())
                await self.confirm(pilot)
                self.assertEqual(flowy.state.call_args.args[3], '{"task": 2, "force": false}')

    async def test_start_refused_stages(self):
        for stage in (*REFUSED, *STARTABLE):
            with self.subTest(stage), workspaces(spec({"2": {"stage": stage, "title": "second"}})):
                flowy = self.patched()
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    pilot.app.show_released = True  # closed tasks are hidden otherwise
                    await open_task(pilot, "2")
                    await pilot.press("s")
                    await settle(pilot)
                    if stage in REFUSED:
                        self.assert_note(pilot.app, f"cannot start: task is {stage}", "warning")
                        self.assertEqual(screen_name(pilot.app), "TaskScreen")
                    else:
                        self.assertEqual(screen_name(pilot.app), "StartDialog")
                    flowy.state.assert_not_called()
                    flowy.deliver.assert_not_called()
        for stage in ("pr-review", "testing", "release-ready"):  # the stage wins over the running check
            task = {"stage": stage, "title": "second", "session": "SID-2"}
            with self.subTest(stage=stage, session="live"), workspaces(spec({"2": task})):
                flowy = self.patched()
                with mock.patch.object(agterm, "live_snapshot", return_value=(self.live("SID-2"), True)), \
                        mock.patch.object(agterm, "jump", return_value=True) as jump:
                    async with board.Board().run_test(size=(160, 50)) as pilot:
                        await open_task(pilot, "2")
                        await pilot.press("s")
                        await settle(pilot)
                        self.assert_note(pilot.app, f"cannot start: task is {stage}", "warning")
                        self.assertEqual(screen_name(pilot.app), "TaskScreen")
                        jump.assert_not_called()
                        flowy.state.assert_not_called()

    def live(self, sid):
        return {sid: {"id": sid, "status": "running", "window": None, "foreground": ["claude"], "commandWait": False}}

    async def open_dialog(self, pilot):
        await open_task(pilot, "2")
        await pilot.press("s")
        await settle(pilot)
        self.assertEqual(screen_name(pilot.app), "StartDialog", notes(pilot.app))
        return pilot.app.screen

    async def test_start_closed_session_offers_continue(self):
        cases = [{"stage": stage} for stage in CONTINUED] + [{"stage": "todo", "attempt": 1}]
        for case in cases:
            task = {"title": "second", "session": "SID-2", **case}
            with self.subTest(**case), workspaces(spec({"2": task})) as root:
                flowy = self.patched(root)
                with mock.patch.object(agterm, "live_snapshot", return_value=({}, True)):
                    async with board.Board().run_test(size=(160, 50)) as pilot:
                        screen = await self.open_dialog(pilot)
                        self.assertEqual(screen.heading, "Continue task #2")
                        self.assertEqual(str(screen.query_one("#confirm", Button).label), "Continue ⌃s")
                        text = dialog_text(pilot.app)
                        for needle in (case["stage"], "new session", "reset"):
                            self.assertIn(needle, text)
                        flowy.state.assert_not_called()
                        await self.confirm(pilot)
                        self.assertEqual(flowy.state.call_args.args[1:3], ("request", "start-task"))
                        self.assertEqual(self.sent(flowy), {"task": 2, "force": False})
                        flowy.deliver.assert_called_once()
        # a task never started is still a plain start, with a free worktree switch
        with workspaces(spec({"2": {"stage": "todo", "title": "second"}})):
            self.patched()
            async with board.Board().run_test(size=(160, 50)) as pilot:
                screen = await self.open_dialog(pilot)
                self.assertEqual(screen.heading, "Start task #2")
                self.assertEqual(str(screen.query_one("#confirm", Button).label), "Start ⌃s")
                self.assertFalse(screen.query_one("#worktree", Switch).disabled)
        # unmet dependencies still need the "anyway" button
        tasks = {"1": {"stage": "todo", "title": "first"},
                 "2": {"stage": "stalled", "title": "second", "depends": [1]}}
        with workspaces(spec(tasks)) as root:
            flowy = self.patched(root)
            async with board.Board().run_test(size=(160, 50)) as pilot:
                screen = await self.open_dialog(pilot)
                self.assertEqual(str(screen.query_one("#confirm", Button).label), "Continue anyway ⌃s")
                await self.confirm(pilot)
                self.assertEqual(self.sent(flowy), {"task": 2, "force": True})
        # AC-14: the switch is fixed to the recorded folder, with and without agterm
        folders = (({"run_in": "checkout"}, False), ({"run_in": "worktree"}, True),
                   ({"run_in": "checkout", "worktree": "/gone/wt"}, False), ({"worktree": "/gone/wt"}, True),
                   ({}, None))
        for has in (True, False):
            for extra, fixed in folders:
                task = {"stage": "implementation", "title": "second", **extra}
                with self.subTest(has=has, **extra), workspaces(spec({"2": task})) as root:
                    flowy = self.patched(root, has=has)
                    with mock.patch.object(headless, "start_headless", return_value=(True, "")) as launch:
                        async with board.Board().run_test(size=(160, 50)) as pilot:
                            screen = await self.open_dialog(pilot)
                            self.assertEqual(screen.heading, "Continue task #2")
                            switch = screen.query_one("#worktree", Switch)
                            self.assertEqual(switch.disabled, fixed is not None)
                            self.assertIs(switch.value, fixed is not False)
                            await self.confirm(pilot)
                            self.assertEqual(self.sent(flowy).get("worktree", True), fixed is not False)
                            self.assertEqual(launch.call_count, 0 if has else 1)

    async def test_start_open_question_refused(self):
        def question(nid):
            return {"id": nid, "text": "which?", "kind": "question", "reply": "board"}

        for stage in ("implementation", "stalled", "todo"):
            task = {"stage": stage, "title": "second", "session": "SID-2", "attempt": 1}
            state = spec({"2": task})
            state["alpha"]["feat"]["needs"] = [question("q-2-1")]
            with self.subTest(stage), workspaces(state):
                flowy = self.patched()
                with mock.patch.object(agterm, "live_snapshot", return_value=({}, True)):
                    async with board.Board().run_test(size=(160, 50)) as pilot:
                        await open_task(pilot, "2")
                        await pilot.press("s")
                        await settle(pilot)
                        self.assert_note(pilot.app, "answer its question in the Inbox first", "warning")
                        self.assertEqual(screen_name(pilot.app), "TaskScreen")
                        flowy.state.assert_not_called()
                        flowy.deliver.assert_not_called()
        # questions of other tasks do not block
        state = spec({"2": {"stage": "stalled", "title": "second"}})
        state["alpha"]["feat"]["needs"] = [question("q-12-1"), question("q-3-2")]
        with workspaces(state):
            self.patched()
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await self.open_dialog(pilot)

    async def test_start_live_session_jumps(self):
        for stage in ("todo", "implementation"):
            task = {"stage": stage, "title": "second", "session": "SID-2"}
            with self.subTest(stage), workspaces(spec({"2": task})):
                flowy = self.patched()
                with mock.patch.object(agterm, "live_snapshot", return_value=(self.live("SID-2"), True)), \
                        mock.patch.object(agterm, "jump", return_value=True) as jump:
                    async with board.Board().run_test(size=(160, 50)) as pilot:
                        await open_task(pilot, "2")
                        await pilot.press("s")
                        await settle(pilot)
                        jump.assert_called_once()
                        self.assertEqual(jump.call_args.args[0], "SID-2")
                        self.assertEqual(screen_name(pilot.app), "TaskScreen")
                        self.assertNotIn("cannot start", " ".join(notes(pilot.app)))
                        flowy.state.assert_not_called()
                        flowy.deliver.assert_not_called()

    async def test_start_live_session_jumps_with_fresh_snapshot(self):
        task = {"stage": "todo", "title": "second", "session": "SID-2"}
        for selected in (True, False):
            with self.subTest(selected=selected), workspaces(spec({"2": task})):
                self.patched()
                with mock.patch.object(agterm, "live_snapshot", return_value=({}, True)), \
                        mock.patch.object(agterm, "jump", return_value=selected) as jump:
                    async with board.Board().run_test(size=(160, 50)) as pilot:
                        await open_task(pilot, "2")
                        # the session appears only after the board has loaded
                        with mock.patch.object(agterm, "live_snapshot", return_value=(self.live("SID-2"), True)):
                            await pilot.press("s")
                            await settle(pilot)
                        jump.assert_called_once_with("SID-2", self.live("SID-2"))
                        self.assertNotIn("no live session", " ".join(notes(pilot.app)))
                        if not selected:
                            self.assert_note(pilot.app, "could not select session", "error")

    async def test_start_unknown_session_refused(self):
        task = {"stage": "todo", "title": "second", "session": "SID-2"}
        for complete in (False, True):
            with self.subTest(complete=complete), workspaces(spec({"2": task})):
                flowy = self.patched()
                with mock.patch.object(agterm, "live_snapshot", return_value=({}, complete)):
                    async with board.Board().run_test(size=(160, 50)) as pilot:
                        await open_task(pilot, "2")
                        await pilot.press("s")
                        await settle(pilot)
                        if complete:
                            self.assertEqual(screen_name(pilot.app), "StartDialog")
                        else:
                            self.assert_note(pilot.app, "may be live", "warning")
                            self.assert_note(pilot.app, "cannot verify", "warning")
                            self.assertEqual(screen_name(pilot.app), "TaskScreen")
                        flowy.state.assert_not_called()
                        flowy.deliver.assert_not_called()

    async def test_start_running_after_dialog_opened_records_nothing(self):
        task = {"stage": "todo", "title": "second", "session": "SID-2"}
        for has in (True, False):  # agterm: the session comes alive; headless: a coordinator pid appears
            for live, complete in ((True, True), (False, False)) if has else ((False, True),):
                with self.subTest(has=has, live=live, complete=complete), workspaces(spec({"2": task})) as root:
                    flowy = self.patched(root, has=has)
                    with mock.patch.object(headless, "start_headless", return_value=(True, "")) as launch, \
                            mock.patch.object(agterm, "jump", return_value=True):
                        async with board.Board().run_test(size=(160, 50)) as pilot:
                            await open_task(pilot, "2")
                            await pilot.press("s")
                            await settle(pilot)
                            self.assertEqual(screen_name(pilot.app), "StartDialog")
                            snapshot = (self.live("SID-2") if live else {}, complete)
                            if not has:
                                write(root, "alpha/features/feat/tasks/2/.run/coordinator.pid", str(os.getpid()))
                            with mock.patch.object(agterm, "live_snapshot", return_value=snapshot):
                                await self.confirm(pilot)
                            self.assert_note(pilot.app, "may be live" if has and not live else "already running",
                                             "warning")
                            flowy.state.assert_not_called()
                            flowy.deliver.assert_not_called()
                            launch.assert_not_called()

    async def test_start_request_race_warns(self):
        for has in (True, False):
            with self.subTest(has=has), workspaces(spec({"2": {"stage": "todo", "title": "second"}})) as root:
                stack = [mock.patch.object(agterm, "has_agterm", return_value=has),
                         mock.patch.object(agterm, "deliver", return_value=True),
                         mock.patch.object(headless, "start_headless", return_value=(True, ""))]
                _, deliver, launch = [p.start() for p in stack]
                try:
                    async with board.Board().run_test(size=(160, 50)) as pilot:
                        await open_task(pilot, "2")
                        await pilot.press("s")
                        await settle(pilot)
                        self.assertEqual(screen_name(pilot.app), "StartDialog")
                        # recorded after the dialog opened; the real flowy-state refuses the second one
                        self.change_state(root, lambda s: s.setdefault("requests", []).append(start_request("r1", 2)))
                        await self.confirm(pilot)
                        self.assert_note(pilot.app, "start already requested (r1)", "warning")
                        self.assertNotIn("request not recorded", " ".join(notes(pilot.app)))
                        deliver.assert_not_called()
                        launch.assert_not_called()
                        state = json.loads((root / "alpha/features/feat/state.json").read_text(encoding="utf-8"))
                        self.assertEqual([r["id"] for r in state["requests"]], ["r1"])
                finally:
                    for p in reversed(stack):
                        p.stop()

    async def start_with(self, pilot, text=None, worktree=None):
        await open_task(pilot, "2")
        await pilot.press("s")
        await settle(pilot)
        self.assertEqual(screen_name(pilot.app), "StartDialog")
        if text is not None:
            pilot.app.screen.query_one("#text", Input).value = text
        if worktree is not None:
            pilot.app.screen.query_one("#worktree", Switch).value = worktree
        await self.confirm(pilot)

    def sent(self, flowy):
        return json.loads(flowy.state.call_args.args[3])

    async def test_dialog_text_is_trimmed_and_sent(self):
        with workspaces(spec({"2": {"stage": "todo", "title": "second"}})) as root:
            flowy = self.patched(root)
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await self.start_with(pilot, text="  do X  ")
                self.assertEqual(self.sent(flowy), {"task": 2, "force": False, "text": "do X"})

    async def test_whitespace_text_is_empty(self):
        with workspaces(spec({"2": {"stage": "todo", "title": "second"}})) as root:
            flowy = self.patched(root)
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await self.start_with(pilot, text="   ")
                self.assertEqual(self.sent(flowy), {"task": 2, "force": False})
                self.assertNotIn("worktree", self.sent(flowy))

    async def test_switch_default_is_on_and_off_records_worktree_false(self):
        with workspaces(spec({"2": {"stage": "todo", "title": "second"}})) as root:
            flowy = self.patched(root)
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_task(pilot, "2")
                await pilot.press("s")
                await settle(pilot)
                self.assertIs(pilot.app.screen.query_one("#worktree", Switch).value, True)
                self.assertIs(pilot.app.screen.worktree, True)
                pilot.app.screen.query_one("#worktree", Switch).value = False
                self.assertIs(pilot.app.screen.worktree, False)
                pilot.app.screen.query_one("#text", Input).value = " hi "
                self.assertEqual(pilot.app.screen.text.strip(), "hi")
                await self.confirm(pilot)
                self.assertEqual(self.sent(flowy), {"task": 2, "force": False, "text": "hi", "worktree": False})

    def other_coordinator(self, root, run_in=None, pid=None):
        feature = root / "alpha/features/feat"
        state = json.loads((feature / "state.json").read_text(encoding="utf-8"))
        state["tasks"]["3"] = {"stage": "implementation", "title": "third", **({"run_in": run_in} if run_in else {})}
        (feature / "state.json").write_text(json.dumps(state), encoding="utf-8")
        run = feature / "tasks/3/.run"
        run.mkdir(parents=True, exist_ok=True)
        (run / "coordinator.pid").write_text(str(pid or os.getpid()), encoding="utf-8")

    async def test_checkout_refused_while_other_coordinator_runs(self):
        tasks = {"2": {"stage": "todo", "title": "second"}}
        with workspaces(spec(tasks)) as root:
            self.other_coordinator(root, run_in="worktree")
            flowy = self.patched(root)
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await self.start_with(pilot, worktree=False)
                self.assert_note(pilot.app, "current folder", "warning")
                flowy.state.assert_not_called()
                flowy.deliver.assert_not_called()
        with workspaces(spec(tasks)) as root:  # a live agterm session counts as a running coordinator
            feature = root / "alpha/features/feat"
            state = json.loads((feature / "state.json").read_text(encoding="utf-8"))
            state["tasks"]["3"] = {"stage": "implementation", "title": "third", "session": "SID-3"}
            (feature / "state.json").write_text(json.dumps(state), encoding="utf-8")
            flowy = self.patched(root)
            live = {"SID-3": {"id": "SID-3", "status": "running", "window": None, "foreground": ["claude"],
                              "commandWait": False}}
            with mock.patch.object(agterm, "live_snapshot", return_value=(live, True)):
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await self.start_with(pilot, worktree=False)
                    self.assert_note(pilot.app, "current folder", "warning")
                    flowy.state.assert_not_called()
        with workspaces(spec(tasks)) as root:  # a dead pid does not
            self.other_coordinator(root, run_in="worktree", pid=self.dead_pid())
            flowy = self.patched(root)
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await self.start_with(pilot, worktree=False)
                self.assertFalse([n for n in pilot.app._notifications if "current folder" in n.message])
                self.assertEqual(self.sent(flowy)["worktree"], False)

    @unittest.skipUnless(HAS_YQ, "yq is required")
    async def test_gate_refusal_shown_in_dialog_no_request(self):
        tasks = {"1": {"stage": "merged", "title": "first"}, "3": {"stage": "merged", "title": "third"},
                 "2": {"stage": "todo", "title": "second", "base": "main", "depends": [1, 3]}}
        with workspaces(spec(tasks)) as root:
            flowy = self.patched(root, real_gate=True)
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_task(pilot, "2")
                await pilot.press("s")
                await settle(pilot)
                self.assert_note(pilot.app, "multiple dependencies not supported yet", "warning")
                self.assertEqual(screen_name(pilot.app), "TaskScreen")
                flowy.state.assert_not_called()
                flowy.deliver.assert_not_called()
                state = json.loads((root / "alpha/features/feat/state.json").read_text(encoding="utf-8"))
                self.assertFalse(state.get("requests"))

    @unittest.skipUnless(HAS_YQ, "yq is required")
    async def test_one_dep_default_start_unchanged(self):
        tasks = {"1": {"stage": "merged", "title": "first"},
                 "2": {"stage": "todo", "title": "second", "base": "main", "depends": [1]}}
        with workspaces(spec(tasks)) as root:
            flowy = self.patched(root, real_gate=True)
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await self.start_with(pilot)
                self.assertEqual(self.sent(flowy), {"task": 2, "force": False})

    async def test_headless_confirm_reruns_gate_before_recording(self):
        with workspaces(spec({"2": {"stage": "todo", "title": "second"}})) as root:
            flowy = self.patched(root, has=False)
            with mock.patch.object(headless, "start_gate", side_effect=["", "no longer startable"]), \
                    mock.patch.object(headless, "start_headless", return_value=(True, "")) as launch:
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await self.start_with(pilot)
                    self.assert_note(pilot.app, "no longer startable", "warning")
                    flowy.state.assert_not_called()
                    launch.assert_not_called()

    async def test_gate_exception_shown_as_warning(self):
        with workspaces(spec({"2": {"stage": "todo", "title": "second"}})):
            flowy = self.patched()
            with mock.patch.object(headless, "start_gate", side_effect=RuntimeError("boom")):
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await open_task(pilot, "2")
                    await pilot.press("s")
                    await settle(pilot)
                    self.assert_note(pilot.app, "start gate failed: boom", "warning")
                    self.assertEqual(screen_name(pilot.app), "TaskScreen")
                    flowy.state.assert_not_called()

    def test_resolve_takes_the_base_from_state_on_disk(self):
        with workspaces(spec({"2": {"stage": "todo", "title": "second", "base": "dev"}})) as root:
            st = {"tasks": {"2": {"stage": "todo"}}}  # loaded before the gate filled the base
            self.assertEqual(headless._resolve(st, 2, root / "alpha/features/feat")[1], "dev")

    def dead_pid(self):
        import subprocess
        child = subprocess.Popen(["true"])
        child.wait()
        return child.pid

    def change_state(self, root, change):
        path = root / "alpha/features/feat/state.json"
        state = json.loads(path.read_text(encoding="utf-8"))
        change(state)
        path.write_text(json.dumps(state), encoding="utf-8")

    async def test_start_in_flight_counts_as_running(self):
        tasks = {"2": {"stage": "todo", "title": "second"}, "3": {"stage": "todo", "title": "third"}}
        cases = (  # (other request status, its worktree, the new start's worktree, refused)
            ("open", True, False, True), ("open", False, False, True), ("open", False, True, True),
            ("open", True, True, False), ("done", False, False, False), ("failed", False, True, False))
        for status, other, mine, refused in cases:
            with self.subTest(status=status, other=other, mine=mine), workspaces(spec(tasks)) as root:
                flowy = self.patched(root)
                request = start_request("r3", 3, status=status)
                if not other:
                    request["payload"]["worktree"] = False
                async with board.Board().run_test(size=(160, 50)) as pilot:
                    await open_task(pilot, "2")
                    await pilot.press("s")
                    await settle(pilot)
                    # recorded after the screen loaded its state
                    self.change_state(root, lambda s: s["requests"].append(request))
                    pilot.app.screen.query_one("#worktree", Switch).value = mine
                    await self.confirm(pilot)
                    if refused:
                        self.assert_note(pilot.app, "current folder", "warning")
                        flowy.state.assert_not_called()
                        flowy.deliver.assert_not_called()
                    else:
                        self.assertEqual(self.sent(flowy)["task"], 2)

    async def test_incomplete_snapshot_refuses_when_session_missing(self):
        tasks = {"2": {"stage": "todo", "title": "second"},
                 "3": {"stage": "implementation", "title": "third", "session": "SID-3"}}
        for complete in (False, True):
            with self.subTest(complete=complete), workspaces(spec(tasks)) as root:
                flowy = self.patched(root)
                with mock.patch.object(agterm, "live_snapshot", return_value=({}, complete)):
                    async with board.Board().run_test(size=(160, 50)) as pilot:
                        await self.start_with(pilot, worktree=False)
                        if complete:
                            self.assertEqual(self.sent(flowy)["worktree"], False)
                        else:
                            self.assert_note(pilot.app, "cannot verify running coordinators", "warning")
                            flowy.state.assert_not_called()

    async def test_check_runs_off_the_ui_thread_and_holds_until_recorded(self):
        tasks = {"2": {"stage": "todo", "title": "second"},
                 "3": {"stage": "implementation", "title": "third", "session": "SID-3"}}
        with workspaces(spec(tasks)) as root:
            flowy = self.patched(root)
            checked, recorded = [], []
            record = flowy.state.side_effect

            def snapshot():
                checked.append((threading.current_thread() is threading.main_thread(), task_screen._start_lock.locked()))
                return {}, True

            def run_state(*args, **kwargs):
                recorded.append(task_screen._start_lock.locked())
                return record(*args, **kwargs)

            flowy.state.side_effect = run_state
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await open_task(pilot, "2")
                await pilot.press("s")
                await settle(pilot)
                task_screen = sys.modules[type(pilot.app.screen_stack[-2]).__module__]
                with mock.patch.object(agterm, "live_snapshot", side_effect=snapshot):
                    await self.confirm(pilot)
            self.assertEqual(checked[0], (False, True))
            self.assertEqual(recorded, [True])

    async def test_worktree_start_refused_while_checkout_coordinator_alive(self):
        tasks = {"2": {"stage": "todo", "title": "second"}}
        with workspaces(spec(tasks)) as root:
            self.other_coordinator(root, run_in="checkout")
            flowy = self.patched(root)
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await self.start_with(pilot)
                self.assertTrue([n for n in pilot.app._notifications if n.severity == "warning"], notes(pilot.app))
                flowy.state.assert_not_called()
                flowy.deliver.assert_not_called()
        with workspaces(spec(tasks)) as root:  # a worktree coordinator does not block a worktree start
            self.other_coordinator(root, run_in="worktree")
            flowy = self.patched(root)
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await self.start_with(pilot)
                self.assertEqual(self.sent(flowy), {"task": 2, "force": False})
        with workspaces(spec(tasks)) as root:  # a finished checkout task does not block
            self.other_coordinator(root, run_in="checkout", pid=self.dead_pid())
            flowy = self.patched(root)
            async with board.Board().run_test(size=(160, 50)) as pilot:
                await self.start_with(pilot)
                self.assertEqual(self.sent(flowy), {"task": 2, "force": False})


if __name__ == "__main__":
    unittest.main()
