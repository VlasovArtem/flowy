"""tui/task_page.py: the Textual page of one task (read-only), driven with App.run_test (ADR 0035: no sleeps)."""
import json
import os
import pathlib
import sys
import tempfile
import asyncio
import subprocess
import threading
import unittest
from unittest import mock

from tests.board_case import BoardCase
from tests.helpers import BIN, ROOT, register_workspace
from tests.state_helper import read_state, write_state

sys.path.insert(0, str(ROOT / "tui"))
sys.path.insert(0, str(BIN))
try:
    from textual.widgets import Button, DataTable, Input, Markdown, RadioButton, RadioSet, Static, TextArea
    from textual.widgets._markdown import MarkdownBulletList, MarkdownFence, MarkdownTable
    from task_header import TaskDetails, TaskHeader, header_fields
    from task_page import AnswerDialog, TaskPage
    from theme import BLUE, GREEN, RED, YELLOW
except ImportError:
    TaskPage = None
import flowy_engine  # noqa: E402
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


def plan_source(app):
    return app.query_one("#plan-md", Markdown).source


def header_colours(app):
    """The RED / GREEN / BLUE / YELLOW colours of the non-dim parts of the rendered header."""
    text = app.query_one("#task-header", TaskHeader).render()
    styles = [str(text.style)] + [str(sp.style) for sp in text.spans if "dim" not in str(sp.style)]
    return {c for c in (RED, GREEN, BLUE, YELLOW) if any(c.lower() in st.lower() for st in styles)}


def _rgb(colour):
    return "rgb({},{},{})".format(*(int(colour[i:i + 2], 16) for i in (1, 3, 5)))


def status_colours(app):
    """The colours of the text of `#task-status` (a hex or an rgb form of the style)."""
    text = app.query_one("#task-status").render()
    styles = [str(getattr(text, "style", ""))] + [str(sp.style) for sp in text.spans]
    flat = [s.lower().replace(" ", "") for s in styles]
    return {c for c in (RED, GREEN, BLUE, YELLOW) if any(c.lower() in s or _rgb(c) in s for s in flat)}


def widget_text(w):
    r = w.render()
    return r.plain if hasattr(r, "plain") else str(r)


def button(app, stage):
    return app.query_one(f"#stage-{stage}", Button)


def active_stages(app):
    return [s for s in STAGE_IDS if button(app, s).has_class("-shown")]


@unittest.skipIf(TaskPage is None, "textual is not installed")
class TaskPageTest(BoardCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ws = pathlib.Path(tmp.name) / "ws"
        (ws / "flowy.yaml").parent.mkdir()
        (ws / "flowy.yaml").write_text("repo: /r\n")
        register_workspace(self, ws)  # the feature belongs to a registered workspace (ADR 0071)
        self.fdir = ws / "features" / "feat"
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
        write_state(self.fdir, {"feature": "f", "tasks": {"1": task}, "needs": needs})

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
        state = read_state(self.fdir)
        state["tasks"]["1"].update(issue=99, branch="feature/x", base="main-b", attempt=1)
        write_state(self.fdir, state)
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
        state = read_state(self.fdir)
        state["tasks"]["1"]["attempt"] = 2
        state["tasks"]["1"]["flow"] = {"attempt": 2, "step": "check", "open": []}
        write_state(self.fdir, state)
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
            await self.settle(pilot)
            self.assertEqual(app.pinned, "plan")
            self.assertIn("the plan text", plan_source(app))
            self.assertEqual(len(app.query(Input)) + len(app.query(TextArea)), 0)
            await pilot.press("a", "b", "enter")
            await self.settle(pilot)
            self.assertNotIn("ab", plan_source(app))
        self.assertEqual(plan.stat().st_mtime_ns, before)
        self.assertEqual(plan.read_text(), "# Task 1\nthe plan text\n")

    async def test_narrow_stages_one_line(self):
        self.two_stages()
        self.flow("check", pr=7, need="which db?")
        expected = tv.header(tv.load(self.fdir, 1))
        marks = [f"{i + 1}{m}" for i, (_, m) in enumerate(tv.strip(tv.load(self.fdir, 1)))]
        self.assertEqual(marks, ["1✓", "2✓", "3●", "4·", "5·", "6·", "7·", "8·"])
        async with self.page().run_test(size=(60, 30)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            self.assertTrue(app.has_class("-narrow"))
            lines = header_text(app).splitlines()
            self.assertEqual(len(lines), 2)
            for part in ("#7", expected["cost"]):
                self.assertIn(part, lines[1])
            self.assertEqual({button(app, s).region.y for s in STAGE_IDS}, {button(app, "plan").region.y})
            self.assertEqual([str(button(app, s).label) for s in STAGE_IDS], marks)
            self.assertFalse(app.query_one("#strip-line").display)
            await pilot.click(button(app, "implementation"))
            await self.settle(pilot)
            self.assertEqual(app.pinned, "implementation")
            await pilot.press("0")
            await pilot.resize_terminal(120, 40)
            await self.settle(pilot)
            self.assertFalse(app.has_class("-narrow"))
            self.assertEqual([str(button(app, s).label) for s in STAGE_IDS], [tv.LABELS[s] for s in STAGE_IDS])
            self.assertEqual({button(app, s).region.y for s in STAGE_IDS}, {button(app, "plan").region.y})
            self.assertTrue(app.query_one("#strip-line").display)
            await pilot.resize_terminal(60, 30)
            await self.settle(pilot)
            self.assertEqual([str(button(app, s).label) for s in STAGE_IDS], marks)
            self.assertFalse(app.query_one("#strip-line").display)
        with self.subTest("cost uncut at 40 columns"):
            cost = self.task / "cost"
            cost.mkdir(parents=True, exist_ok=True)
            (cost / "s0.json").write_text(json.dumps({"step": "implement", "session_id": "s0", "models": {
                "m": {"input": 10, "output": 5, "usd": 2.14}}}))
            (cost / "c1.json").write_text(json.dumps({"step": "review", "session_id": "sess-c1", "models": {
                "gpt-6.3-astra": {"input": 33698, "cache_read": 265063, "cache_write_5m": 0, "cache_write_1h": 0,
                                  "output": 1912, "usd": None}}}))
            text = "$2.14 + sub 299k in / 2k out"
            self.assertEqual(tv.header(tv.load(self.fdir, 1))["cost"], text)
            async with self.page().run_test(size=(40, 30)) as pilot:
                await self.settle(pilot)
                self.assertTrue(any(text in ln for ln in header_text(pilot.app).splitlines()),
                                header_text(pilot.app))

    async def test_strip_rendered_narrow(self):
        import datetime
        self.two_stages()
        started = (datetime.datetime.now() - datetime.timedelta(minutes=14, seconds=30)).isoformat(timespec="seconds")
        write_state(self.fdir, {"feature": "f", "tasks": {"1": {
            "stage": "implementation", "attempt": 1, "run": {"attempt": 1, "started": started},
            "flow": {"attempt": 1, "step": "check", "open": []}}}, "needs": []})
        for width in (70, 120):
            with self.subTest(width=width):
                async with self.page().run_test(size=(width, 40)) as pilot:
                    app = pilot.app
                    await self.settle(pilot)
                    if width < 80:  # narrow: the strip is the stage buttons
                        text = " ".join(str(button(app, s).label) for s in STAGE_IDS)
                    else:
                        text = screen_text(app)
                    lines = [ln for ln in text.splitlines() if "●" in ln]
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
        write_state(self.fdir, {"feature": "f", "tasks": {"1": {
            "stage": "implementation", "attempt": 1, "run": {"attempt": 1, "started": started},
            "flow": {"attempt": 1, "step": "implement", "open": []}}}, "needs": []})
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
        state = read_state(self.fdir)
        state["needs"] = [need]
        write_state(self.fdir, state)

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
            await self.settle(pilot)
            source = plan_source(pilot.app)
            for i in range(300):
                self.assertIn(f"plan line {i}", source)

    def state_of(self, task, needs=()):
        write_state(self.fdir, {"feature": "f", "tasks": {"1": task}, "needs": list(needs)})

    async def test_plan_rendered_as_markdown(self):
        plan = self.task / "0_plan.md"
        plan.write_text("---\ntask: 1\n---\n# Task 1\n- item\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n```py\nx = 1\n```\n")
        self.two_stages()
        async with self.page().run_test(size=(120, 40)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            await pilot.press("1")
            await self.settle(pilot)
            await pilot.pause()
            holder = app.query_one("#plan")
            self.assertTrue(holder.display)
            self.assertIn(app.query_one("#plan-md", Markdown), holder.query(Markdown))
            self.assertFalse(app.query_one("#log").display)
            self.assertFalse(app.query_one("#journal").display)
            source = plan_source(app)
            self.assertNotIn("task: 1", source)
            self.assertIn("# Task 1", source)
            self.assertTrue(len(app.query(MarkdownTable)))
            self.assertTrue(len(app.query(MarkdownBulletList)))
            self.assertTrue(len(app.query(MarkdownFence)))
            for name, content in (("empty", ""), ("missing", None)):
                with self.subTest(name):
                    if content is None:
                        plan.unlink()
                    else:
                        plan.write_text(content)
                    await self.refresh(pilot)
                    await pilot.pause()
                    self.assertEqual(plan_source(app).strip(), "no plan yet")

    async def test_plan_refresh_keeps_scroll(self):
        plan = self.task / "0_plan.md"
        plan.write_text("\n\n".join(f"plan line {i}" for i in range(200)) + "\n")
        self.two_stages()
        calls = []
        orig = Markdown.update

        def counting(widget, markdown):
            calls.append(markdown)
            return orig(widget, markdown)

        with mock.patch.object(Markdown, "update", counting):
            async with self.page().run_test(size=(100, 30)) as pilot:
                app = pilot.app
                await self.settle(pilot)
                await pilot.press("1")
                await self.settle(pilot)
                await pilot.pause()
                holder = app.query_one("#plan")
                self.assertGreater(holder.max_scroll_y, 50)
                holder.scroll_to(y=50, animate=False)
                await pilot.pause()
                self.assertEqual(holder.scroll_y, 50)
                seen = len(calls)
                for _ in range(2):
                    await self.refresh(pilot)
                    await pilot.pause()
                self.assertEqual(holder.scroll_y, 50)
                self.assertEqual(len(calls), seen)
                plan.write_text("# changed plan\n")
                await self.refresh(pilot)
                await pilot.pause()
                self.assertGreater(len(calls), seen)
                self.assertIn("changed plan", plan_source(app))

    async def test_finished_header_green(self):
        self.action(1, "implement", 100, "impl\n", attempt=1)
        self.action(2, "check", 200, "check\n", attempt=2)
        for stage in ("merged", "released"):
            with self.subTest(stage):
                self.state_of({"stage": stage, "attempt": 2, "pr": 7, "branch": "feature/x",
                               "updated": "2026-12-20T15:42:00", "flow": {"attempt": 2, "step": "done", "open": []}})
                async with self.page().run_test(size=(120, 40)) as pilot:
                    app = pilot.app
                    await self.settle(pilot)
                    self.assertEqual(app.stage_now, "merged")
                    head = header_text(app)
                    self.assertIn(stage, head)
                    self.assertIn("#7", head)
                    facts = widget_text(app.query_one("#facts-line"))
                    for part in (f"{stage} 2026-12-20 15:42", "#7", "feature/x"):
                        self.assertIn(part, facts)
                    strip = widget_text(app.query_one("#strip-line"))
                    self.assertEqual(strip.split()[-1], "✓")
                    self.assertNotIn("·", strip)
                    self.assertEqual(header_colours(app), {BLUE})

    async def test_header_colour_per_state(self):
        step = lambda s: {"attempt": 1, "step": s, "open": []}
        need = [{"id": "q-1-1", "task": 1, "text": "which db?"}]
        paused = {"attempt": 1, "step": "blocked", "paused": True, "open": [], "before": step("implement")}
        cases = (("implement running", {"flow": step("implement")}, (), {GREEN}, "green", "Running"),
                 ("blocked step", {"flow": step("blocked")}, (), {RED}, "red", "Blocked"),
                 ("paused", {"stage": "blocked", "flow": paused}, (), {YELLOW}, "yellow", "Paused"),
                 ("open need", {"flow": step("implement")}, need, {YELLOW}, "yellow", "Waiting for response"),
                 ("review, step done", {"stage": "pr-review", "flow": step("done")}, (), {YELLOW}, "yellow",
                  "Waiting for review"),
                 ("review, open need", {"stage": "pr-review", "flow": step("done")}, need, {YELLOW}, "yellow",
                  "Waiting for response"),
                 ("merged", {"stage": "merged", "flow": step("done")}, (), {BLUE}, "blue", "Completed"))
        self.two_stages()
        async with self.page().run_test(size=(120, 40)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            self.assertEqual(len(app.query("#task-status")), 1)
            for name, task, needs, want, colour, label in cases:
                with self.subTest(name):
                    self.state_of({"stage": "implementation", "attempt": 1, **task}, needs)
                    await self.refresh(pilot)
                    view = tv.load(self.fdir, 1)
                    self.assertEqual(tv.task_status(view), (label, colour))
                    self.assertEqual(widget_text(app.query_one("#task-status")).strip(), label)
                    self.assertEqual(header_colours(app), want)
                    self.assertEqual(status_colours(app), want)
                    self.assertEqual(header_fields(view)["colour"], tv.colour(view))
                    self.assertEqual(header_fields(view)["colour"], colour)
                    self.assertEqual(header_fields(view)["status"], label)

    async def refresh_only(self, pilot):
        """One refresh of the page, without waiting for the other workers (a pause may still run)."""
        worker = pilot.app._refresh()
        await worker.wait()
        await pilot.pause()

    def paused_flow(self):
        return {"attempt": 1, "step": "blocked", "paused": True, "open": [],
                "before": {"attempt": 1, "step": "implement", "open": []}}

    async def test_pause_and_start_controls(self):
        import task_page
        from screens.confirm import ConfirmDialog
        self.flow("implement")
        opened, gate, entered = [], threading.Event(), threading.Event()

        def slow_pause(st, n):
            entered.set()
            gate.wait(10)
            return "information", "task 1 paused"

        with mock.patch.object(task_page, "pause_task", side_effect=slow_pause) as pause, \
                mock.patch.object(task_page, "start_task", return_value=("information", "task 1 started")) as start, \
                mock.patch.object(task_page.agterm, "trigger_tick", return_value="") as tick:
            self.addCleanup(gate.set)
            async with self.page(opener=lambda fdir, n, need_id: opened.append(need_id)).run_test(
                    size=(120, 40)) as pilot:
                app = pilot.app
                await self.settle(pilot)
                self.assertEqual(len(app.query("#pause-task")), 1)
                self.assertEqual(len(app.query("#start-task")), 1)
                self.assertFalse(app.query_one("#pause-task", Button).disabled)
                self.assertTrue(app.query_one("#start-task", Button).disabled)
                with self.subTest("start while running"):
                    await pilot.press("s")
                    await self.settle(pilot)
                    self.assertTrue(any("Running" in n for n in self.notes(app)))
                    start.assert_not_called()
                    tick.assert_not_called()
                with self.subTest("cancel the confirmation"):
                    await pilot.press("z")
                    await self.settle(pilot)
                    self.assertIsInstance(app.screen, ConfirmDialog)
                    text = " ".join([app.screen.heading, *app.screen.lines]).lower()
                    self.assertIn("stops", text)
                    self.assertIn("runs again", text)
                    await pilot.press("escape")
                    await self.settle(pilot)
                    pause.assert_not_called()
                with self.subTest("confirm: one call, the page keeps refreshing"):
                    await pilot.press("z")
                    await self.settle(pilot)
                    self.assertIsInstance(app.screen, ConfirmDialog)
                    await pilot.press("ctrl+s")
                    await pilot.pause()
                    self.assertTrue(await asyncio.to_thread(entered.wait, 5))
                    await pilot.press("z")
                    await pilot.pause()
                    self.assertNotIsInstance(app.screen, ConfirmDialog)
                    self.state_of({"stage": "blocked", "attempt": 1, "flow": self.paused_flow()})
                    await self.refresh_only(pilot)
                    self.assertEqual(widget_text(app.query_one("#task-status")).strip(), "Paused")
                    gate.set()
                    await self.settle(pilot)
                    self.assertEqual(pause.call_count, 1)
                    self.assertTrue(any("task 1 paused" in n for n in self.notes(app)))
                with self.subTest("start a paused task"):
                    await self.refresh(pilot)
                    await pilot.press("s")
                    await self.settle(pilot)
                    self.assertEqual(start.call_count, 1)
                    self.assertNotIsInstance(app.screen, ConfirmDialog)
                with self.subTest("start with an open need opens the need"):
                    self.flow("implement", need="which db?")
                    await self.refresh(pilot)
                    await pilot.press("s")
                    await self.settle(pilot)
                    self.assertEqual(opened, ["q-1-1"])
                    self.assertEqual(start.call_count, 1)
                with self.subTest("click Start on a waiting flow"):
                    self.flow("waiting")
                    await self.refresh(pilot)
                    await pilot.click("#start-task")
                    await self.settle(pilot)
                    tick.assert_called_once()
                    self.assertEqual(start.call_count, 1)

    async def test_status_and_buttons_fit_40_columns(self):
        self.flow("waiting")
        async with self.page().run_test(size=(40, 30)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            for wid in ("#task-status", "#pause-task", "#start-task"):
                self.assertEqual(len(app.query(wid)), 1, wid)
            status = app.query_one("#task-status")
            pause, start = app.query_one("#pause-task", Button), app.query_one("#start-task", Button)
            self.assertEqual(widget_text(status).strip(), "Waiting for response")
            self.assertEqual((str(pause.label), str(start.label)), ("Pause", "Start"))
            regions = [(w, w.region) for w in (status, pause, start)]
            for w, r in regions:
                self.assertLessEqual(r.right, 40, w.id)
                self.assertEqual(r.height, 1, w.id)
                self.assertEqual(r.y, regions[0][1].y, w.id)
            self.assertGreaterEqual(status.region.width, len("Waiting for response"))
            self.assertGreaterEqual(pause.region.width, len("Pause"))
            self.assertGreaterEqual(start.region.width, len("Start"))
            ordered = sorted((r for _, r in regions), key=lambda r: r.x)
            for left, right in zip(ordered, ordered[1:]):
                self.assertLessEqual(left.right, right.x)

    async def test_q_quits(self):
        self.two_stages()
        for size in ((120, 40), (40, 30)):
            with self.subTest(size=size):
                async with self.page().run_test(size=size) as pilot:
                    await self.settle(pilot)
                    await pilot.press("q")
                    await pilot.pause()
                    self.assertTrue(pilot.app._exit)

    async def test_hint_row_clickable(self):
        self.two_stages()
        self.flow("check", pr=7, need="which db?")
        self.set_state(repo="o/r")
        opened = []
        page = self.page(opener=lambda fdir, n, need_id: opened.append(need_id))
        import task_page
        with mock.patch.object(task_page.board_links, "open_url", return_value=True) as open_url:
            await self.hint_row(page, opened, open_url)

    async def hint_row(self, page, opened, open_url):
        async with page.run_test(size=(40, 30)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            hints = app.query_one("#hints")
            self.assertEqual(hints.region.height, 1)
            entries = list(hints.query(Static))
            text = " ".join(widget_text(w) for w in entries)
            for word in ("answer", "PR", "raw log", "quit"):
                self.assertIn(word, text)
            self.assertTrue(all(w.region.right <= 40 and w.region.height == 1 for w in entries))
            entry = lambda word: next(w for w in hints.query(Static) if word in widget_text(w))
            self.assertFalse(app.raw)
            await pilot.click(entry("raw log"))
            await self.settle(pilot)
            self.assertTrue(app.raw)
            await pilot.click(entry("answer"))
            await self.settle(pilot)
            for _ in range(50):
                if opened:
                    break
                await pilot.pause(0.05)
            self.assertEqual(opened, ["q-1-1"])
            await pilot.click(entry("PR"))
            await self.settle(pilot)
            open_url.assert_called_once_with("https://github.com/o/r/pull/7")
            await pilot.click(entry("quit"))
            await pilot.pause()
            self.assertTrue(app._exit)

    # -- actions: answer a scheduler question, open the PR (AC-4, AC-5, AC-6, AC-13)
    def set_state(self, stage=None, pr=None, repo=None, needs=None):
        """Change state.json by hand (the page itself never writes it)."""
        state = read_state(self.fdir)
        task = state["tasks"]["1"]
        if stage:
            task["stage"] = stage
        if pr:
            task["pr"] = pr
        if repo:
            state["github_repo"] = repo
        if needs is not None:
            state["needs"] = needs
        write_state(self.fdir, state)

    def tick_need(self, nid="tq-1-2", **extra):
        return {"id": nid, "task": 1, "kind": "question", "text": "use the cache?", "options": ["yes", "no"],
                "poll": True, "reply": "board", "since": "2026-01-02T03:04:05Z", **extra}

    def foreign_need(self, nid, **extra):
        return {"id": nid, "task": 1, "kind": "question", "text": f"text of {nid}", "since": "2026-01-02T03:04:05Z",
                **extra}

    def notes(self, app, severity=None):
        return [n.message for n in app._notifications if severity is None or n.severity == severity]

    def dialogs(self, app):
        return [s for s in app.screen_stack if isinstance(s, AnswerDialog)]

    async def open_dialog(self, pilot):
        await self.settle(pilot)
        await pilot.press("a")
        await self.settle(pilot)
        self.assertIsInstance(pilot.app.screen, AnswerDialog)
        return pilot.app.screen

    def choose_first(self, dialog):
        dialog.query_one(RadioSet).query(RadioButton).first().value = True

    async def send(self, pilot, note="fine"):
        """Open the dialog, pick option 1, type the note and press ctrl+s."""
        dialog = await self.open_dialog(pilot)
        self.choose_first(dialog)
        dialog.query_one("#note", Input).value = note
        await self.settle(pilot)
        await pilot.press("ctrl+s")
        await self.settle(pilot)
        return dialog

    async def test_answer_dialog_records_and_ticks(self):
        import task_page
        for nid, note, sent in (("tq-1-2", "fine", "yes — fine"), ("dep-3", "", "yes")):
            with self.subTest(need=nid):
                self.flow("implement")
                self.set_state(needs=[self.tick_need(nid)])
                with mock.patch.object(task_page, "record_answer", return_value=(sent, "")) as rec, \
                        mock.patch.object(task_page.agterm, "trigger_tick", return_value="") as tick:
                    async with self.page().run_test(size=(120, 40)) as pilot:
                        app = pilot.app
                        await self.settle(pilot)
                        self.assertTrue(app.query_one("#need-panel").display)
                        dialog = await self.open_dialog(pilot)
                        shown = " ".join(widget_text(w) for w in dialog.query(Static))
                        self.assertIn("use the cache?", shown)
                        self.assertIn(nid, shown)
                        self.assertEqual([str(b.label) for b in dialog.query(RadioButton)], ["yes", "no", "Other"])
                        self.choose_first(dialog)
                        dialog.query_one("#note", Input).value = note
                        await self.settle(pilot)
                        await pilot.press("ctrl+s")
                        await self.settle(pilot)
                        rec.assert_called_once()
                        st, need_id, text = rec.call_args[0]
                        self.assertEqual((need_id, text), (nid, sent))
                        self.assertEqual(pathlib.Path(st["_dir"]).resolve(), self.fdir.resolve())
                        self.assertEqual(st["_ws"], self.fdir.resolve().parent.parent.name)
                        self.assertEqual(st["feature"], self.fdir.resolve().name)
                        tick.assert_called_once()
                        self.assertEqual(tick.call_args[0][0], st)
                        self.assertFalse(self.dialogs(app))
                        self.assertEqual(self.notes(app).count(f"{nid} recorded"), 1, self.notes(app))
                        answered = dict(self.tick_need(nid), answer=sent)
                        self.set_state(needs=[answered])
                        await self.refresh(pilot)
                        self.assertFalse(app.query_one("#need-panel").display)

    async def test_answer_dialog_takes_page_keys(self):
        import task_page
        self.set_state(pr=7, repo="o/r", needs=[self.tick_need()])
        with mock.patch.object(task_page, "record_answer", return_value=("x", "")) as rec, \
                mock.patch.object(task_page.agterm, "trigger_tick", return_value=""), \
                mock.patch.object(task_page.board_links, "open_url", return_value=True) as open_url:
            async with self.page().run_test(size=(120, 40)) as pilot:
                app = pilot.app
                dialog = await self.open_dialog(pilot)
                self.assertIsInstance(dialog.focused, RadioSet)
                await pilot.press("q", "1", "a", "p", "l")
                await self.settle(pilot)
                self.assertFalse(app._exit)
                self.assertIsNone(app.pinned)
                self.assertEqual(len(self.dialogs(app)), 1)
                self.assertIs(app.screen, dialog)
                open_url.assert_not_called()
                self.assertFalse(app.raw)
                dialog.query_one(RadioSet).query(RadioButton).last().value = True
                other = dialog.query_one("#other", Input)
                other.focus()
                await pilot.pause()
                await pilot.press("q", "1")
                await pilot.press("left")
                await self.settle(pilot)
                self.assertEqual(other.value, "q1")
                self.assertEqual(other.cursor_position, 1)
                self.assertFalse(app._exit)
                self.assertIsNone(app.pinned)
                self.assertEqual(len(self.dialogs(app)), 1)
            rec.assert_not_called()
            async with self.page().run_test(size=(120, 40)) as pilot:
                app = pilot.app
                await self.open_dialog(pilot)
                await pilot.press("escape")
                await self.settle(pilot)
                self.assertFalse(self.dialogs(app))
                self.assertFalse(app._exit)
            rec.assert_not_called()

    async def test_answer_failures_are_notices(self):
        import task_page
        cases = (
            ("nothing chosen", ("yes", ""), "", False),
            ("refused", (None, "need tq-1-2 already answered"), "", True),
            ("coordinator not started", ("yes — fine", ""), "no flowy", True),
            ("record raises", OSError("disk gone"), "", True),
        )
        for name, record, tick_error, choose in cases:
            with self.subTest(name):
                self.set_state(needs=[self.tick_need()])
                rec = mock.Mock(side_effect=record) if isinstance(record, Exception) else mock.Mock(return_value=record)
                with mock.patch.object(task_page, "record_answer", rec), \
                        mock.patch.object(task_page.agterm, "trigger_tick", return_value=tick_error) as tick:
                    async with self.page().run_test(size=(120, 40)) as pilot:
                        app = pilot.app
                        if choose:
                            await self.send(pilot)
                        else:
                            await self.open_dialog(pilot)
                            await pilot.press("ctrl+s")
                            await self.settle(pilot)
                        notes = self.notes(app)
                        self.assertFalse(app._exit)
                        if name == "nothing chosen":
                            rec.assert_not_called()
                            tick.assert_not_called()
                            self.assertTrue(any("choose an option" in m for m in notes), notes)
                            self.assertEqual(len(self.dialogs(app)), 1)
                        elif name == "refused":
                            rec.assert_called_once()
                            tick.assert_not_called()
                            errors = self.notes(app, "error")
                            self.assertEqual(len(errors), 1, notes)
                            self.assertIn("need tq-1-2 already answered", errors[0])
                            await self.refresh(pilot)
                            self.assertTrue(app.query_one("#need-panel").display)
                            self.assertIn("tq-1-2", widget_text(app.query_one("#need-panel")))
                        elif name == "coordinator not started":
                            rec.assert_called_once()
                            tick.assert_called_once()
                            self.assertEqual(notes.count("tq-1-2 recorded, coordinator not started: no flowy"), 1, notes)
                            self.assertEqual(self.notes(app, "error"), [])
                        else:
                            rec.assert_called_once()
                            tick.assert_not_called()
                            errors = self.notes(app, "error")
                            self.assertEqual(len(errors), 1, notes)
                            self.assertIn("disk gone", errors[0])

    async def test_key_a_other_needs(self):
        calls = []
        with self.subTest("plan-review keeps the opener"):
            self.set_state(needs=[self.foreign_need("plan-review-1", kind="plan-review")])
            async with self.page(opener=lambda *a: calls.append(a)).run_test(size=(120, 40)) as pilot:
                await self.settle(pilot)
                await pilot.press("a")
                await self.settle(pilot)
                for _ in range(50):
                    if calls:
                        break
                    await pilot.pause(0.05)
                self.assertEqual([c[2] for c in calls], ["plan-review-1"])
                self.assertFalse(self.dialogs(pilot.app))
        with self.subTest("the first tq- need wins"):
            calls.clear()
            self.set_state(needs=[self.foreign_need("q-1-1"), self.tick_need("tq-1-2")])
            async with self.page(opener=lambda *a: calls.append(a)).run_test(size=(120, 40)) as pilot:
                dialog = await self.open_dialog(pilot)
                self.assertIn("tq-1-2", " ".join(widget_text(w) for w in dialog.query(Static)))
                self.assertEqual(calls, [])
        with self.subTest("no open need"):
            self.set_state(needs=[])
            async with self.page(opener=lambda *a: calls.append(a)).run_test(size=(120, 40)) as pilot:
                await self.settle(pilot)
                await pilot.press("a")
                await self.settle(pilot)
                self.assertIn("no open need", self.notes(pilot.app))
                self.assertFalse(self.dialogs(pilot.app))
                self.assertEqual(calls, [])

    async def test_visual_need_shows_images_and_answers(self):
        import agterm
        png = self.task / "visual" / "r1" / "work" / "side-by-side.png"
        png.parent.mkdir(parents=True)
        png.write_bytes(b"png")
        (self.task / "visual.md").write_text(
            "# Visual check\n\n## work\n![work side-by-side](visual/r1/work/side-by-side.png)\n"
            "[diff](visual/r1/work/diff.png)\n", encoding="utf-8")
        rows = [{"name": "work", "path": os.path.abspath(png), "exists": True}]
        needs = {"tq-1-2": self.tick_need("tq-1-2", kind="visual-ok", text="sign off?", options=[]),
                 "s.0": {"id": "s.0", "kind": "visual-ok", "task": "1", "text": "sign off?", "reply": "board",
                         "poll": True, "since": "2026-01-02T03:04:05Z"}}
        for nid, need in needs.items():
            with self.subTest(need=nid), mock.patch.object(agterm, "show_visual", return_value=True) as show:
                self.set_state(needs=[need])
                calls = []
                async with self.page(opener=lambda *a: calls.append(a)).run_test(size=(120, 40)) as pilot:
                    await self.settle(pilot)
                    panel = widget_text(pilot.app.query_one("#need-panel", Static))
                    self.assertIn(f"work: {os.path.abspath(png)}", panel)
                    dialog = await self.open_dialog(pilot)
                    await self.settle(pilot)
                    for _ in range(50):  # the images open in a thread
                        if show.call_count:
                            break
                        await pilot.pause(0.05)
                    show.assert_called_once()
                    ws, shown = show.call_args.args
                    self.assertEqual(ws, self.fdir.resolve().parent.parent.name)
                    self.assertEqual(shown, rows)
                    self.assertEqual([b.label.plain for b in dialog.query_one(RadioSet).query(RadioButton)][:3],
                                     ["Approve", "Request changes", "Accept as is"])
                    self.assertEqual(calls, [])

    async def press_p(self, url_result=True):
        import task_page
        with mock.patch.object(task_page.board_links, "open_url", return_value=url_result) as open_url:
            async with self.page().run_test(size=(120, 40)) as pilot:
                await self.settle(pilot)
                await pilot.press("p")
                await self.settle(pilot)
                return open_url, self.notes(pilot.app)

    async def test_key_p_opens_pr(self):
        url = "https://github.com/o/r/pull/7"
        for stage in ("pr-review", "merged"):
            with self.subTest(stage=stage):
                self.flow("done", pr=7)
                self.set_state(stage=stage, repo="o/r")
                open_url, notes = await self.press_p()
                open_url.assert_called_once_with(url)
        with self.subTest("no PR"):
            self.flow("done")
            self.set_state(repo="o/r")
            open_url, notes = await self.press_p()
            open_url.assert_not_called()
            self.assertIn("no PR yet", notes)
        with self.subTest("bad repo"):
            self.flow("done", pr=7)
            self.set_state(repo="bad repo")
            open_url, notes = await self.press_p()
            open_url.assert_not_called()
            self.assertTrue(any("7" in m for m in notes), notes)
        with self.subTest("the browser does not start"):
            self.flow("done", pr=7)
            self.set_state(repo="o/r")
            open_url, notes = await self.press_p(url_result=False)
            open_url.assert_called_once_with(url)
            self.assertTrue(any(url in m for m in notes), notes)

    async def test_key_p_workspace_repo(self):
        import shutil
        import task_page
        ws = self.fdir.parent / "ws"
        fdir = ws / "features" / "feat"
        (fdir / "tasks" / "1" / ".run" / "actions").mkdir(parents=True)
        (fdir / "tasks" / "1" / ".run" / "specs").mkdir()
        task = {"stage": "pr-review", "attempt": 1, "pr": 9, "flow": {"attempt": 1, "step": "done", "open": []}}
        write_state(fdir, {"feature": "f", "tasks": {"1": task}, "needs": []})
        (ws / "flowy.yaml").write_text("github:\n  repo: w/r\n")
        threads = []

        def spy(folder):
            threads.append(threading.current_thread() is threading.main_thread())
            return "w/r"

        with mock.patch.object(task_page, "_workspace_repo", spy), \
                mock.patch.object(task_page.board_links, "open_url", return_value=True) as open_url:
            async with TaskPage(fdir, 1, interval=3600).run_test(size=(120, 40)) as pilot:
                await self.settle(pilot)
                await pilot.press("p")
                await self.settle(pilot)
        open_url.assert_called_once_with("https://github.com/w/r/pull/9")
        self.assertEqual(threads, [False])
        if shutil.which("yq"):
            self.assertEqual(task_page._workspace_repo(fdir), "w/r")

    async def test_page_writes_nothing_without_answer(self):
        import task_page
        self.two_stages()
        self.set_state(pr=7, repo="o/r", needs=[self.foreign_need("q-1-1")])
        before = self.snapshot()
        with mock.patch.object(task_page, "record_answer", return_value=("x", "")) as rec, \
                mock.patch.object(task_page.agterm, "trigger_tick", return_value="") as tick, \
                mock.patch.object(task_page.board_links, "open_url", return_value=True):
            async with self.page(opener=lambda *a: None).run_test(size=(120, 40)) as pilot:
                app = pilot.app
                await self.settle(pilot)
                await pilot.press("p")
                await self.settle(pilot)
                await pilot.press("a")
                await self.settle(pilot)
                self.assertEqual(self.snapshot(), before)
                self.set_state(needs=[self.tick_need()])
                await self.refresh(pilot)
                before = self.snapshot()
                await self.open_dialog(pilot)
                await pilot.press("escape")
                await self.settle(pilot)
                self.assertFalse(self.dialogs(app))
                await pilot.press("l")
                await pilot.press("1")
                await self.settle(pilot)
        rec.assert_not_called()
        tick.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    async def test_narrow_journal_columns(self):
        self.two_stages()
        narrow, wide = ["step", "status", "duration", "cost"], ["step", "status", "start", "duration", "cost",
                                                                "outcome", "attempt"]

        def columns(app):
            return [str(c.label) for c in app.query_one("#journal", DataTable).columns.values()]

        async with self.page().run_test(size=(60, 30)) as pilot:
            app = pilot.app
            await self.settle(pilot)
            await pilot.press("2")
            await self.settle(pilot)
            self.assertGreater(app.query_one("#journal", DataTable).row_count, 0)
            self.assertEqual(columns(app), narrow)
            await pilot.resize_terminal(120, 40)
            await self.settle(pilot)
            self.assertEqual(columns(app), wide)
            await pilot.resize_terminal(60, 30)
            await self.settle(pilot)
            self.assertEqual(columns(app), narrow)


@unittest.skipIf(TaskPage is None, "textual is not installed")
class ControlCallsTest(unittest.TestCase):
    """pause_task and start_task: the calls the page workers make; run_state and the tick are mocked."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fdir = pathlib.Path(tmp.name) / "feat"
        self.fdir.mkdir()
        self.st = {"_dir": self.fdir, "_ws": "ws", "feature": "feat"}
        self.write_state([])

    def write_state(self, requests):
        write_state(self.fdir, {"feature": "feat", "tasks": {"1": {"stage": "blocked", "attempt": 1}}, "needs": [],
             "requests": requests})

    def done(self, code, out="", err=""):
        return subprocess.CompletedProcess([], code, out, err), ""

    def test_a_close_task_answer_waits_as_long_as_the_close_dialog(self):
        import agterm
        from screens import answer, close
        ok = subprocess.CompletedProcess([], 0, "ok\n", "")
        with mock.patch.object(agterm, "run_flowy_state", autospec=True, return_value=ok) as run:
            self.assertEqual(answer.record_answer(self.st, "dep-3", "close task 3"), ("ok", ""))
            self.assertEqual(run.call_args.kwargs.get("timeout"), close.TIMEOUT)
            self.assertEqual(close.TIMEOUT, 600)
            run.reset_mock()
            self.assertEqual(answer.record_answer(self.st, "q-1-1", "yes"), ("ok", ""))
            self.assertNotIn("timeout", run.call_args.kwargs)  # the default of run_flowy_state: 60 s
            run.reset_mock()
            answer.record_answer(self.st, "dep-3", "drop dependency")
            self.assertNotIn("timeout", run.call_args.kwargs)

    def test_pause_results(self):
        import task_page
        cases = (("ok", self.done(0, "ok\n"), "information", ("task 1 paused",)),
                 ("refused", self.done(1, "", "task 1 is not running"), "error", ("task 1 is not running",)),
                 ("queued", self.done(124, "", "queued"), "warning", ("queued",)),
                 ("no run", (None, "timeout"), "error", ("timeout",)))
        for name, result, severity, words in cases:
            with self.subTest(name), mock.patch.object(task_page, "run_state", return_value=result) as run:
                got = task_page.pause_task(self.st, 1)
                self.assertEqual(got[0], severity)
                for word in words:
                    self.assertIn(word, got[1])
                if name == "ok":
                    self.assertEqual(got, ("information", "task 1 paused"))
                self.assertEqual(run.call_args.args, (self.st, "pause", "1"))

    def test_start_results(self):
        import task_page
        payload = json.dumps({"task": 1})
        with self.subTest("recorded, then started"), \
                mock.patch.object(task_page, "run_state", return_value=self.done(0, "r3\n")) as run, \
                mock.patch.object(task_page.headless, "start_tick", return_value=("information", "")) as tick:
            self.assertEqual(task_page.start_task(self.st, 1), ("information", "task 1 started"))
            run.assert_called_once_with(self.st, "request", "retry", payload)
            tick.assert_called_once_with(self.st, 1, "r3", {"task": 1})
        with self.subTest("refused by flowy-state"), \
                mock.patch.object(task_page, "run_state", return_value=self.done(1, "", "no stopped flow")), \
                mock.patch.object(task_page.headless, "start_tick") as tick:
            got = task_page.start_task(self.st, 1)
            self.assertEqual(got[0], "error")
            self.assertIn("no stopped flow", got[1])
            tick.assert_not_called()
        with self.subTest("queued for the coordinator"), \
                mock.patch.object(task_page, "run_state", return_value=self.done(124, "", "queued")), \
                mock.patch.object(task_page.headless, "start_tick") as tick:
            got = task_page.start_task(self.st, 1)
            self.assertEqual(got[0], "warning")
            self.assertIn("queued", got[1])
            tick.assert_not_called()
        with self.subTest("an open retry request is used again"):
            self.write_state([{"id": "r2", "kind": "retry", "status": "open", "payload": {"task": 1}}])
            with mock.patch.object(task_page, "run_state") as run, \
                    mock.patch.object(task_page.headless, "start_tick", return_value=("information", "")) as tick:
                self.assertEqual(task_page.start_task(self.st, 1), ("information", "task 1 started"))
                run.assert_not_called()
                tick.assert_called_once_with(self.st, 1, "r2", {"task": 1})
        self.write_state([])
        for severity, text in (("error", "cap reached"), ("information", "waits for a free slot")):
            with self.subTest(severity), \
                    mock.patch.object(task_page, "run_state", return_value=self.done(0, "r4\n")), \
                    mock.patch.object(task_page.headless, "start_tick", return_value=(severity, text)):
                self.assertEqual(task_page.start_task(self.st, 1), (severity, text))
        with self.subTest("a tick task is refused and nothing is written"):
            write_state(self.fdir, {"feature": "feat", "engine": "tick", "needs": [], "requests": [],
                                    "tasks": {"1": {"stage": "blocked", "attempt": 1, "runner": "tick"}}})
            with mock.patch.object(task_page, "run_state", return_value=self.done(0, "r5\n")) as run, \
                    mock.patch.object(task_page.headless, "start_tick", return_value=("information", "")) as tick:
                self.assertEqual(task_page.start_task(self.st, 1), ("error", flowy_engine.tick_refusal(self.fdir, 1)))
                run.assert_not_called()
                tick.assert_not_called()


if __name__ == "__main__":
    unittest.main()
