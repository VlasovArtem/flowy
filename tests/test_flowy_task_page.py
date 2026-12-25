"""tui/task_page.py: the Textual page of one task (read-only), driven with App.run_test (ADR 0035: no sleeps)."""
import json
import os
import pathlib
import sys
import tempfile
import threading
import unittest
from unittest import mock

from tests.board_case import BoardCase
from tests.helpers import BIN, ROOT

sys.path.insert(0, str(ROOT / "tui"))
sys.path.insert(0, str(BIN))
try:
    from textual.widgets import Button, Input, TextArea
    from task_header import TaskDetails, TaskHeader
    from task_page import TaskPage
except ImportError:
    TaskPage = None
import flowy_task_status  # noqa: E402
import flowy_task_view as tv  # noqa: E402

STAGE_IDS = ("plan", "implementation", "validate", "review", "fix", "pr-review", "pr-fixes", "merged")


def log_text(app):
    return "\n".join(strip.text for strip in app.query_one("#log").lines)


def screen_text(app):
    """The text of every shown log, table and static of the page (the journal or the raw log, whichever is on)."""
    out = []
    for w in app.query("RichLog, DataTable, Static"):
        if not (w.display and w.visible and w.region.area):
            continue
        if w.__class__.__name__ == "RichLog":
            out += [strip.text for strip in w.lines]
        elif w.__class__.__name__ == "DataTable":
            out += [" ".join(str(c) for c in w.get_row_at(i)) for i in range(w.row_count)]
        else:
            out.append(w.render().plain if hasattr(w.render(), "plain") else str(w.render()))
    return "\n".join(out)


def header_text(app):
    return app.query_one("#task-header", TaskHeader).render().plain


def button(app, stage):
    return app.query_one(f"#stage-{stage}", Button)


def active_stages(app):
    return [s for s in STAGE_IDS if button(app, s).has_class("-shown")]


@unittest.skipIf(TaskPage is None, "textual is not installed")
class TaskPageTest(BoardCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fdir = pathlib.Path(tmp.name) / "feat"
        self.task = self.fdir / "tasks" / "1"
        (self.task / ".run" / "actions").mkdir(parents=True)
        (self.task / ".run" / "specs").mkdir()
        env = {k: v for k, v in os.environ.items() if k not in ("AGTERM_SESSION_ID", "TERM_PROGRAM")}
        patcher = mock.patch.dict(os.environ, env, clear=True)  # no agtermctl call, no escape on the real tty
        patcher.start()
        self.addCleanup(patcher.stop)
        self.flow("implement")

    def flow(self, step, pr=None, need=None):
        task = {"stage": "implementation", "attempt": 1, "flow": {"attempt": 1, "step": step, "open": []}}
        if pr:
            task["pr"] = pr
        needs = [{"id": "q-1-1", "task": 1, "text": need}] if need else []
        (self.fdir / "state.json").write_text(json.dumps({"feature": "f", "tasks": {"1": task}, "needs": needs}))

    def action(self, i, kind, started, text, attempt=1):
        aid = f"t{attempt}-a{attempt}-{i:016x}.0" if attempt != 1 else f"t1-a1-{i:016x}.0"
        folder = self.task / ".run" / "actions" / aid
        folder.mkdir(parents=True)
        (self.task / ".run" / "specs" / f"{aid}.json").write_text(json.dumps({"kind": kind, "attempt": attempt}))
        claim = folder / "claim.json"
        claim.write_text("{}")
        os.utime(claim, (started, started))
        (folder / "output.log").write_text(text)
        (folder / "exit").write_text("0\n")

    def snapshot(self):
        return sorted((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in self.fdir.rglob("*"))

    async def settle(self, pilot):
        await pilot.pause()
        await pilot.app.workers.wait_for_complete()
        await pilot.pause()

    async def refresh(self, pilot):
        pilot.app.refresh_now()
        await self.settle(pilot)

    def page(self, **kw):
        kw.setdefault("interval", 3600)  # tests refresh by hand
        return TaskPage(self.fdir, 1, **kw)

    def two_stages(self):
        self.action(1, "implement", 100, "impl line 1\nimpl line 2\n")
        self.action(2, "check", 200, "check line 1\ncheck line 2\n")
        self.flow("check")

    async def test_buttons_and_keys(self):
        self.two_stages()
        async with self.page().run_test(size=(120, 40)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            buttons = [b for b in app.query(Button) if b.id and b.id.startswith("stage-")]
            self.assertEqual([b.id for b in buttons], [f"stage-{s}" for s in STAGE_IDS])
            self.assertEqual([str(b.label) for b in buttons],
                             ["Plan", "Implementation", "Validate", "Review", "Fix", "PR review", "PR fixes",
                              "Merged"])
            self.assertEqual(active_stages(app), ["validate"])
            await pilot.press("4")  # the stage keys follow the button order (AC-27): 4 is Review
            await self.settle(pilot)
            self.assertEqual(active_stages(app), ["review"])
            self.assertEqual(app.pinned, "review")
            await pilot.press("0")
            await self.settle(pilot)
            self.assertEqual(active_stages(app), ["validate"])
            self.assertIsNone(app.pinned)

    def finish(self, i, result, attempt=1):
        (self.task / ".run" / "actions" / f"t{attempt}-a{attempt}-{i:016x}.0" / "result.json").write_text(json.dumps(result))

    async def test_number_keys_switch_stage(self):
        self.two_stages()
        async with self.page().run_test(size=(120, 40)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            for i, stage in enumerate(STAGE_IDS, 1):
                await pilot.press(str(i))
                await self.settle(pilot)
                self.assertEqual(app.pinned, stage, f"key {i}")
                self.assertEqual(active_stages(app), [stage])
            with self.subTest("whatever has focus"):
                app.query_one("#log").focus()
                await pilot.pause()
                await pilot.press("3")
                await self.settle(pilot)
                self.assertEqual(app.pinned, "validate")
                await pilot.press("2")
                await self.settle(pilot)
                self.assertEqual(app.pinned, "implementation")
            with self.subTest("left and right move one stage"):
                await pilot.press("right")
                await self.settle(pilot)
                self.assertEqual(app.pinned, "validate")
                await pilot.press("right", "right")
                await self.settle(pilot)
                self.assertEqual(app.pinned, "fix")
                await pilot.press("left")
                await self.settle(pilot)
                self.assertEqual(app.pinned, "review")
            with self.subTest("the ends stay"):
                await pilot.press("8")
                await pilot.press("right")
                await self.settle(pilot)
                self.assertEqual(app.pinned, "merged")
                await pilot.press("1", "left")
                await self.settle(pilot)
                self.assertEqual(app.pinned, "plan")
            with self.subTest("0 and f follow"):
                for key in ("0", "f"):
                    await pilot.press("4")
                    await pilot.press(key)
                    await self.settle(pilot)
                    self.assertIsNone(app.pinned)
                    self.assertEqual(active_stages(app), ["validate"])

    async def test_details_and_selected_step_log(self):
        self.action(1, "check", 100, "FIRST-FAIL\n")
        self.finish(1, {"type": "checks-failed", "data": {"failed": ["unit"]}})
        self.action(2, "check", 200, "SECOND-PASS\n")
        self.finish(2, {"type": "checks-passed", "data": {"result": "ok"}})
        state = json.loads((self.fdir / "state.json").read_text())
        state["tasks"]["1"].update(issue=99, branch="feature/x", base="main-b", attempt=1)
        (self.fdir / "state.json").write_text(json.dumps(state))
        async with self.page().run_test(size=(120, 40)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            text = app.query_one(TaskDetails).render().plain
            for part in ("#99", "feature/x", "main-b", "attempt 1 of 1"):
                self.assertIn(part, text)
            app.query_one("#journal").move_cursor(row=0)
            await self.settle(pilot)
            await pilot.press("l")
            await self.settle(pilot)
            self.assertIn("FIRST-FAIL", screen_text(app))
            self.assertNotIn("SECOND-PASS", screen_text(app))

    async def test_raw_log_toggle(self):
        self.action(1, "implement", 100, "impl line 1\nimpl line 2\n")
        self.action(2, "check", 200, "RAW-CHECK-OUTPUT\n")
        self.finish(2, {"type": "checks-failed", "data": {"failed": ["unit"], "sig": "test_alpha_breaks"}})
        self.flow("check")
        async with self.page().run_test(size=(120, 40)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            journal = screen_text(app)
            self.assertIn("check", journal)  # the journal row of the step
            self.assertIn("unit failed", journal)
            self.assertNotIn("RAW-CHECK-OUTPUT", journal)  # the raw output is not the default view
            await pilot.press("l")
            await self.settle(pilot)
            self.assertIn("RAW-CHECK-OUTPUT", screen_text(app))
            self.assertNotIn("unit failed", screen_text(app))
            await pilot.press("l")
            await self.settle(pilot)
            self.assertNotIn("RAW-CHECK-OUTPUT", screen_text(app))
            self.assertIn("unit failed", screen_text(app))
            with self.subTest("a pinned stage keeps the toggle"):
                await pilot.press("2", "l")
                await self.settle(pilot)
                self.assertIn("impl line 2", screen_text(app))
                self.assertNotIn("RAW-CHECK-OUTPUT", screen_text(app))

    async def test_raw_log_of_selected_step(self):
        self.action(1, "implement", 100, "impl line 1\n")
        self.action(2, "check", 200, "RAW-CHECK-OUTPUT\n")
        self.finish(2, {"type": "checks-failed", "data": {"failed": ["unit"]}})
        self.action(3, "check", 300, "THIRD-RAW\n")
        self.finish(3, {"type": "checks-passed", "data": {"result": "ok"}})
        self.flow("check")
        async with self.page().run_test(size=(120, 40)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            await pilot.press("3")
            await self.settle(pilot)
            for row, want, other in ((0, "RAW-CHECK-OUTPUT", "THIRD-RAW"), (1, "THIRD-RAW", "RAW-CHECK-OUTPUT")):
                app.query_one("#journal").move_cursor(row=row)
                await self.settle(pilot)
                await pilot.press("l")
                await self.settle(pilot)
                self.assertIn(want, screen_text(app))
                self.assertNotIn(other, screen_text(app))
                await pilot.press("l")
                await self.settle(pilot)

    async def test_journal_attempt_group_line(self):
        import re
        self.action(1, "check", 100, "a1\n")
        self.finish(1, {"type": "checks-failed", "data": {"failed": ["unit"]}})
        self.action(2, "check", 200, "a2\n", attempt=2)
        self.finish(2, {"type": "checks-passed", "data": {"result": "ok"}}, attempt=2)
        state = json.loads((self.fdir / "state.json").read_text())
        state["tasks"]["1"]["attempt"] = 2
        state["tasks"]["1"]["flow"] = {"attempt": 2, "step": "check", "open": []}
        (self.fdir / "state.json").write_text(json.dumps(state))
        async with self.page().run_test(size=(120, 40)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            text = screen_text(app)
            first = re.search(r"(?m)^\s*attempt 1\s*$", text)
            second = re.search(r"(?m)^\s*attempt 2\s*$", text)
            self.assertTrue(first and second, text)
            self.assertLess(first.start(), text.index("unit failed"))
            self.assertLess(text.index("unit failed"), second.start())

    async def test_pin_holds_stage(self):
        self.two_stages()
        async with self.page().run_test(size=(120, 40)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            await pilot.press("2")
            await self.settle(pilot)
            self.assertIn("impl line 2", log_text(app))
            self.action(3, "review", 300, "review line 1\n")
            self.flow("review")
            await self.refresh(pilot)
            self.assertEqual(app.pinned, "implementation")
            self.assertIn("impl line 2", log_text(app))
            self.assertNotIn("review line 1", log_text(app))
            self.assertIn("review", header_text(app))

    async def test_button_click_pins(self):
        self.two_stages()
        self.action(3, "review", 300, "review line 1\n")
        self.flow("review")
        async with self.page().run_test(size=(120, 40)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            self.assertIn("review line 1", log_text(app))
            await pilot.click("#stage-validate")
            await self.settle(pilot)
            self.assertEqual(app.pinned, "validate")
            self.assertIn("check line 2", log_text(app))
            self.assertNotIn("review line 1", log_text(app))

    async def test_log_follows_active_action(self):
        self.action(1, "implement", 100, "impl line 1\nimpl line 2\n")
        async with self.page().run_test(size=(120, 40)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            self.assertIn("impl line 2", log_text(app))
            self.action(2, "check", 200, "check line 1\ncheck line 2\n")
            self.flow("check")
            await self.refresh(pilot)
            self.assertIsNone(app.pinned)
            self.assertEqual(active_stages(app), ["validate"])
            self.assertIn("check line 2", log_text(app))
            self.assertNotIn("impl line", log_text(app))  # cleared on the switch (AC-24)

    async def test_plan_tab_readonly(self):
        plan = self.task / "0_plan.md"
        plan.write_text("# Task 1\nthe plan text\n")
        before = plan.stat().st_mtime_ns
        self.two_stages()
        async with self.page().run_test(size=(120, 40)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            await pilot.press("1")
            await self.settle(pilot)
            self.assertEqual(app.pinned, "plan")
            self.assertIn("the plan text", log_text(app))
            self.assertEqual(len(app.query(Input)) + len(app.query(TextArea)), 0)
            await pilot.press("a", "b", "enter")
            await self.settle(pilot)
            self.assertNotIn("ab", log_text(app))
        self.assertEqual(plan.stat().st_mtime_ns, before)
        self.assertEqual(plan.read_text(), "# Task 1\nthe plan text\n")

    async def test_narrow_layout_stacks(self):
        self.two_stages()
        self.flow("check", pr=7, need="which db?")
        expected = tv.header(tv.load(self.fdir, 1))
        async with self.page().run_test(size=(120, 40)) as pilot:
            await self.settle(pilot)
            wide = pilot.app.query_one("#task-header", TaskHeader).fields
            self.assertEqual({k: wide[k] for k in expected if k != "error"},
                             {k: expected[k] for k in expected if k != "error"})
            self.assertFalse(pilot.app.has_class("-narrow"))
            self.assertEqual(header_text(pilot.app).count("\n"), 0)
        async with self.page().run_test(size=(60, 30)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            self.assertTrue(app.has_class("-narrow"))
            lines = header_text(app).splitlines()
            self.assertEqual(len(lines), 2)
            for part in ("implementation", "check", "q-1-1"):
                self.assertIn(part, lines[0])
            for part in ("#7", expected["cost"]):
                self.assertIn(part, lines[1])
            self.assertEqual(app.query_one("#task-header", TaskHeader).fields["pr"], "#7")
            regions = [button(app, s).region for s in STAGE_IDS]
            self.assertEqual({r.x for r in regions}, {regions[0].x})
            self.assertEqual([r.y for r in regions], sorted({r.y for r in regions}))

    async def test_strip_rendered_narrow(self):
        import datetime
        self.two_stages()
        started = (datetime.datetime.now() - datetime.timedelta(minutes=14, seconds=30)).isoformat(timespec="seconds")
        (self.fdir / "state.json").write_text(json.dumps({"feature": "f", "tasks": {"1": {
            "stage": "implementation", "attempt": 1, "run": {"attempt": 1, "started": started},
            "flow": {"attempt": 1, "step": "check", "open": []}}}, "needs": []}))
        for width in (70, 120):
            with self.subTest(width=width):
                async with self.page().run_test(size=(width, 40)) as pilot:
                    app = pilot.app
                    await self.settle(pilot)
                    lines = [ln for ln in screen_text(app).splitlines() if "●" in ln]
                    self.assertEqual(len(lines), 1, lines)
                    self.assertIn("✓", lines[0])
                    self.assertIn("·", lines[0])
                    self.assertIn("14m", header_text(app))

    async def test_header_keeps_elapsed_at_80_columns(self):
        import datetime
        self.action(1, "implement", 100, "impl line 1\n")
        (self.task / "cost").mkdir(parents=True, exist_ok=True)
        (self.task / "cost" / "s0.json").write_text(json.dumps(
            {"step": "implement", "session_id": "s0", "models": {"m": {"input": 10, "output": 5, "usd": 1.0}}}))
        started = (datetime.datetime.now() - datetime.timedelta(minutes=14, seconds=30)).isoformat(timespec="seconds")
        (self.fdir / "state.json").write_text(json.dumps({"feature": "f", "tasks": {"1": {
            "stage": "implementation", "attempt": 1, "run": {"attempt": 1, "started": started},
            "flow": {"attempt": 1, "step": "implement", "open": []}}}, "needs": []}))
        for width in (79, 80):
            with self.subTest(width=width):
                async with self.page().run_test(size=(width, 40)) as pilot:
                    await self.settle(pilot)
                    self.assertIn("14m", header_text(pilot.app))

    async def test_resize_switches(self):
        self.two_stages()
        async with self.page().run_test(size=(120, 40)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            fields = dict(app.query_one("#task-header", TaskHeader).fields)
            self.assertFalse(app.has_class("-narrow"))
            await pilot.resize_terminal(60, 30)
            await self.settle(pilot)
            self.assertTrue(app.has_class("-narrow"))
            self.assertEqual(len(header_text(app).splitlines()), 2)
            await pilot.resize_terminal(120, 40)
            await self.settle(pilot)
            self.assertFalse(app.has_class("-narrow"))
            self.assertEqual(len(header_text(app).splitlines()), 1)
            self.assertEqual(app.query_one("#task-header", TaskHeader).fields, fields)

    async def test_view_writes_no_file(self):
        self.two_stages()
        (self.task / "0_plan.md").write_text("plan\n")
        before = self.snapshot()
        async with self.page().run_test(size=(120, 40)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            self.assertIn("check line 2", log_text(app))  # the page ran
            for key in ("2", "1", "0", "f", "3"):
                await pilot.press(key)
                await self.refresh(pilot)
            await pilot.click("#stage-review")
            await self.refresh(pilot)
        self.assertEqual(self.snapshot(), before)

    async def test_unknown_key_ignored(self):
        self.two_stages()
        async with self.page().run_test(size=(120, 40)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            self.assertEqual(active_stages(app), ["validate"])
            await pilot.press("x", "9")
            await self.settle(pilot)
            self.assertIsNone(app.pinned)
            self.assertEqual(active_stages(app), ["validate"])
            self.assertIn("check line 2", log_text(app))

    async def test_click_highlighted_stage_pins(self):
        self.two_stages()
        async with self.page().run_test(size=(120, 40)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            self.assertEqual(active_stages(app), ["validate"])
            await pilot.click("#stage-validate")
            await self.settle(pilot)
            self.assertEqual(app.pinned, "validate")

    async def test_long_need_stays_bounded(self):
        self.two_stages()
        self.flow("check", pr=7, need="word " * 300)
        for size, rows in (((120, 40), 1), ((60, 30), 2)):
            async with self.page().run_test(size=size) as pilot:
                await self.settle(pilot)
                header = pilot.app.query_one("#task-header", TaskHeader)
                self.assertEqual(header.size.height, rows)
                self.assertIn("cost", header_text(pilot.app).splitlines()[-1])
                self.assertIn("check line 2", log_text(pilot.app))

    def set_need(self, answer=None):
        need = {"id": "q-1-1", "task": 1, "kind": "question", "text": "which database should we use?",
                "options": ["postgres", "sqlite"], "since": "2026-01-02T03:04:05Z"}
        if answer:
            need["answer"] = answer
        state = json.loads((self.fdir / "state.json").read_text())
        state["needs"] = [need]
        (self.fdir / "state.json").write_text(json.dumps(state))

    async def test_need_panel_shown_and_cleared(self):
        self.two_stages()
        async with self.page().run_test(size=(120, 40)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            self.assertNotIn("which database", screen_text(app))
            self.assertIn("check line 2", log_text(app))
            self.set_need()
            await self.refresh(pilot)
            text = screen_text(app)
            for part in ("q-1-1", "which database should we use?", "postgres", "sqlite"):
                self.assertIn(part, text)
            self.assertIn("check line 2", log_text(app))  # the log area keeps its place
            self.set_need(answer="postgres")
            await self.refresh(pilot)
            self.assertNotIn("which database", screen_text(app))
            self.assertIn("check line 2", log_text(app))

    async def test_key_a_opens_need(self):
        self.two_stages()
        self.set_need()
        calls = []
        page = self.page(opener=lambda *a: calls.append(a))
        before = self.snapshot()
        async with page.run_test(size=(120, 40)) as pilot:
            await self.settle(pilot)
            await pilot.press("a")
            await self.settle(pilot)
            for _ in range(50):  # the opener runs in a thread
                if calls:
                    break
                await pilot.pause(0.05)
        self.assertEqual(len(calls), 1)
        fdir, n, need_id = calls[0]
        self.assertEqual((pathlib.Path(fdir), int(n), need_id), (self.fdir, 1, "q-1-1"))
        self.assertEqual(self.snapshot(), before)  # the page wrote no answer and no file

    def run_default_opener(self, stdout, returncode=0):
        import task_page
        done = mock.Mock(returncode=returncode, stdout=stdout, stderr="")
        with mock.patch.object(task_page.subprocess, "run", return_value=done):
            return task_page.default_opener(self.fdir, 1, "q-1-1")

    def test_default_opener_returns_board_hint(self):
        self.assertEqual(self.run_default_opener("answer need q-1-1 in the board"), "answer need q-1-1 in the board")

    def test_default_opener_nonzero_exit_is_one_line_error(self):
        import task_page
        with mock.patch.object(task_page, "LAUNCH_WAIT", 5):
            with self.assertRaises(RuntimeError) as cm:
                self.run_default_opener("run: sh -c 'echo boom >&2; exit 3'")
        self.assertEqual(str(cm.exception), "exit 3: boom")

    def test_default_opener_command_not_found_raises(self):
        with self.assertRaises(OSError):
            self.run_default_opener("run: /nonexistent/flowy-webrev review x")

    def test_default_opener_running_tool_is_success(self):
        import task_page
        with mock.patch.object(task_page, "LAUNCH_WAIT", 0.2):
            self.assertIsNone(self.run_default_opener("run: sleep 1"))

    def test_default_opener_passes_id_as_one_option(self):
        import task_page
        done = mock.Mock(returncode=0, stdout="hint", stderr="")
        with mock.patch.object(task_page.subprocess, "run", return_value=done) as run:
            task_page.default_opener(self.fdir, 1, "-question")
        self.assertIn("--open-need=-question", run.call_args[0][0])

    async def test_opener_failure_goes_to_tick_log(self):
        self.two_stages()
        self.set_need()

        def boom(*a):
            raise RuntimeError("exit 3: boom")

        async with self.page(opener=boom).run_test(size=(120, 40)) as pilot:
            await self.settle(pilot)
            await pilot.press("a")
            for _ in range(50):
                if (self.task / ".run" / "tick.log").exists():
                    break
                await pilot.pause(0.05)
        self.assertIn("open need q-1-1 failed: exit 3: boom", (self.task / ".run" / "tick.log").read_text())

    async def test_opener_hint_is_shown_on_the_page(self):
        self.two_stages()
        self.set_need()
        async with self.page(opener=lambda *a: "answer need q-1-1 in the board").run_test(size=(120, 40)) as pilot:
            await self.settle(pilot)
            await pilot.press("a")
            for _ in range(50):
                if pilot.app._notifications:
                    break
                await pilot.pause(0.05)
            self.assertIn("answer need q-1-1", " ".join(n.message for n in pilot.app._notifications))

    async def test_narrow_header_shows_attempt(self):
        self.two_stages()
        async with self.page().run_test(size=(60, 30)) as pilot:
            await self.settle(pilot)
            self.assertIn("attempt 1", header_text(pilot.app).splitlines()[1])

    async def test_hung_status_does_not_delay_page(self):
        self.two_stages()
        gate, calls = threading.Event(), []
        self.addCleanup(gate.set)

        def slow(status, view):
            calls.append(view)
            gate.wait(10)

        with mock.patch.object(flowy_task_status.Status, "update", slow), \
                mock.patch.object(flowy_task_status.Status, "clear"):
            async with self.page().run_test(size=(120, 40)) as pilot:
                await self.settle(pilot)
                self.assertIn("check line 2", log_text(pilot.app))
                for _ in range(3):
                    await self.refresh(pilot)  # queued behind the hung call: coalesced, not stacked
                await pilot.press("2")
                await self.settle(pilot)
                self.assertIn("impl line 2", log_text(pilot.app))
                self.assertEqual(len(calls), 1)
                gate.set()

    async def test_status_updated_and_cleared_on_unmount(self):
        self.two_stages()
        updated = threading.Event()
        with mock.patch.object(flowy_task_status.Status, "update", lambda s, v: updated.set()), \
                mock.patch.object(flowy_task_status.Status, "clear") as clear:
            async with self.page().run_test(size=(120, 40)) as pilot:
                await self.settle(pilot)
                self.assertTrue(updated.wait(5))
            for _ in range(100):
                if clear.called:
                    break
                threading.Event().wait(0.05)
            clear.assert_called_once()

    async def test_sigterm_exits_and_clears(self):
        import signal
        self.two_stages()
        with mock.patch.object(flowy_task_status.Status, "update"), \
                mock.patch.object(flowy_task_status.Status, "clear") as clear:
            app = self.page()
            async with app.run_test(size=(120, 40)) as pilot:
                await self.settle(pilot)
                os.kill(os.getpid(), signal.SIGTERM)
                for _ in range(100):
                    await pilot.pause()
                    if not app.is_running:
                        break
            for _ in range(100):
                if clear.called:
                    break
                threading.Event().wait(0.05)
            clear.assert_called()

    async def test_plan_shown_whole(self):
        (self.task / "0_plan.md").write_text("".join(f"plan line {i}\n" for i in range(300)))
        self.two_stages()
        async with self.page().run_test(size=(120, 40)) as pilot:
            await self.settle(pilot)
            await pilot.press("1")
            await self.settle(pilot)
            self.assertIn("plan line 0", log_text(pilot.app))
            self.assertGreater(len(pilot.app.query_one("#log").lines), 250)


if __name__ == "__main__":
    unittest.main()
