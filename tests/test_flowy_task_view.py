"""bin/flowy_task_view.py and bin/flowy-task-view: the read-only data of a task page (header, stages, logs, --once)."""
import contextlib
import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import types
import unittest
from importlib.machinery import SourceFileLoader
from unittest.mock import patch

from tests.helpers import BIN
from tests.state_helper import write_state

SCRIPT = BIN / "flowy-task-view"
STAGE_NAMES = ("plan", "implementation", "validate", "review", "fix", "pr-review", "pr-fixes", "merged")
MARK = "————"
VISUAL_MD = """# Visual check: task 3 (round 1)

## work
diff=0.031 (max 0.050)
![work side-by-side](visual/r1/work/side-by-side.png)
[diff](visual/r1/work/diff.png)
missing: visual/r1/work/diff.png

## list
diff=0.020 (no max)
![list side-by-side](visual/r1/list/side-by-side.png)
missing: visual/r1/list/side-by-side.png
[diff](visual/r1/list/diff.png)
missing: visual/r1/list/diff.png
"""


def load_module(path=BIN / "flowy_task_view.py", name="flowy_task_view_under_test"):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(pathlib.Path(path).parent))
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.path.pop(0)
    return mod


def load_script(path=SCRIPT, name="flowy_task_view_script"):
    loader = SourceFileLoader(name, str(path))
    mod = importlib.util.module_from_spec(importlib.util.spec_from_loader(name, loader))
    sys.path.insert(0, str(pathlib.Path(path).parent))
    try:
        loader.exec_module(mod)
    finally:
        sys.path.pop(0)
    return mod


def real_id(attempt, digest, i=0):
    """The shape of bin/flowy_events.py action_event_id: t<n>-a<attempt>-<16 hex>.<i>."""
    return f"t1-a{attempt}-{digest}.{i}"


class Case(unittest.TestCase):
    """A temp feature dir with task 1."""

    def setUp(self):
        self.view = load_module()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name)
        self.fdir = self.root / "feat"
        self.task = self.fdir / "tasks" / "1"
        self.task.mkdir(parents=True)
        self.procs = []
        self.addCleanup(self.reap)
        self.live_pids = set()
        if self.fake_live:
            patcher = patch.object(self.view, "_process_alive", side_effect=self.fake_process_alive)
            patcher.start()
            self.addCleanup(patcher.stop)

    # A live action is a fake pid the view is told is alive, so no process starts; RealProcessTest uses real ones.
    fake_live = True

    def fake_process_alive(self, folder):
        record = json.loads((folder / "proc.json").read_text())
        return record.get("pid") in self.live_pids

    def reap(self):
        for p in self.procs:
            p.kill()
            p.wait()

    def state(self, task=None, needs=None):
        base = {"stage": "implementation", "attempt": 1}
        base.update(task or {})
        write_state(self.fdir, {"feature": "f", "tasks": {"1": base}, "needs": needs or []})

    def flow(self, step="check", open_ids=(), attempt=1, **extra):
        flow = {"attempt": attempt, "step": step, "open": [{"id": i} for i in open_ids]}
        flow.update(extra)
        self.state({"attempt": attempt, "flow": flow})

    def action(self, aid, kind, attempt=1, started=100, log=None, ended=True, **extra):
        """An action folder; `started` is the mtime of its claim.json (the start order); a live one has a real process.
        `extra` goes into the spec (source, name)."""
        folder = self.task / ".run" / "actions" / aid
        folder.mkdir(parents=True)
        specs = self.task / ".run" / "specs"
        specs.mkdir(parents=True, exist_ok=True)
        (specs / f"{aid}.json").write_text(json.dumps({"kind": kind, "attempt": attempt, **extra}))
        claim = folder / "claim.json"
        claim.write_text("{}")
        os.utime(claim, (started, started))
        if log is not None:
            (folder / "output.log").write_text(log)
        if ended:
            (folder / "exit").write_text("0\n")
        elif self.fake_live:
            pid = 4_000_000 + len(self.live_pids)
            self.live_pids.add(pid)
            (folder / "proc.json").write_text(json.dumps({"pid": pid, "boot": "boot", "started": "t", "nonce": "n"}))
        else:
            actions = load_module(BIN / "flowy_actions.py", "flowy_actions_for_view_test")
            proc = subprocess.Popen(["sleep", "60"])
            self.procs.append(proc)
            (folder / "proc.json").write_text(json.dumps(
                {"pid": proc.pid, "boot": actions.boot_id(), "started": actions.start_time(proc.pid), "nonce": "n"}))
        return folder

    def cost(self, *totals):
        d = self.task / "cost"
        d.mkdir(parents=True, exist_ok=True)
        for i, usd in enumerate(totals):
            (d / f"s{i}.json").write_text(json.dumps(
                {"step": "implement", "session_id": f"s{i}", "models": {"m": {"input": 10, "output": 5, "usd": usd}}}))

    def snapshot(self):
        return sorted((str(p), p.stat().st_mtime_ns, p.stat().st_size) for p in self.fdir.rglob("*"))

    def loaded(self):
        return self.view.load(self.fdir, 1)

    def text(self, stage, lines=200):
        return self.view.stage_log(self.loaded(), stage, lines)

    T0 = 1_700_000_000

    def finish(self, aid, result=None, code=0, took=None, session=None):
        """result.json / exit (mtime = start + took) of an action; a cost file `session` is linked to it."""
        folder = self.task / ".run" / "actions" / aid
        if result is not None:
            (folder / "result.json").write_text(json.dumps(result))
        if code is not None:
            (folder / "exit").write_text(f"{code}\n")
            if took is not None:
                start = (folder / "claim.json").stat().st_mtime
                os.utime(folder / "exit", (start + took, start + took))
        if session:
            (folder / "session.json").write_text(json.dumps({"session_id": session, "id": session}))
            with open(self.task / ".run" / "sessions.jsonl", "a") as f:
                f.write(json.dumps({"spawn": aid, "step": "x", "session_id": session}) + "\n")

    def cost_for(self, session, usd):
        d = self.task / "cost"
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{session}.json").write_text(json.dumps(
            {"step": "implement", "session_id": session, "models": {"m": {"input": 10, "output": 5, "usd": usd}}}))

    def rows(self, stage):
        return self.view.journal(self.loaded(), stage)

    def codex_cost(self, name, spawn=None, **models):
        """A cost file in the shape codex writes: `usd: null` on a subscription."""
        d = self.task / "cost"
        d.mkdir(parents=True, exist_ok=True)
        rec = {"step": "review", "session_id": f"sess-{name}", "models": models}
        if spawn:
            rec["spawn"] = spawn
        (d / f"{name}.json").write_text(json.dumps(rec))


class HeaderTest(Case):
    def test_header_fields_from_state(self):
        self.state({"stage": "implementation", "attempt": 2, "pr": 41, "flow": {"attempt": 2, "step": "review"}},
                   needs=[{"id": "q-1-1", "task": 1, "text": "which db?"}])
        h = self.view.header(self.loaded())
        self.assertEqual((h["stage"], h["step"], h["attempt"], h["pr"]), ("implementation", "review", "2", "#41"))
        self.assertEqual(h["need"], "q-1-1: which db?")
        self.state({"stage": "implementation", "attempt": 2, "flow": {"attempt": 2, "step": "review"}},
                   needs=[{"id": "q-2-1", "task": 2, "text": "other task"},
                          {"id": "q-1-2", "task": 1, "text": "answered", "answer": "x"}])
        h = self.view.header(self.loaded())
        self.assertEqual((h["pr"], h["need"]), ("-", "-"))

    def test_cost_sum_and_dash(self):
        self.state()
        with self.subTest("no cost dir"):
            self.assertEqual(self.view.header(self.loaded())["cost"], "-")
        with self.subTest("two files"):
            self.cost(1.0, 0.5)
            self.assertEqual(self.view.header(self.loaded())["cost"], "$1.50")
        with self.subTest("zero"):
            shutil.rmtree(self.task / "cost")
            self.cost(0, 0)
            self.assertEqual(self.view.header(self.loaded())["cost"], "$0.00")

    def test_header_cost_unpriced_model(self):
        self.state()
        self.cost(2.14)
        self.codex_cost("c1", **{"gpt-6.3-astra": {"input": 33698, "cache_read": 265063, "cache_write_5m": 0,
                                                    "cache_write_1h": 0, "output": 1912, "usd": None}})
        self.assertEqual(self.view.cost(self.loaded()), "$2.14 + sub 299k in / 2k out")
        self.assertEqual(self.view.header(self.loaded())["cost"], "$2.14 + sub 299k in / 2k out")
        with self.subTest("only the codex file"):
            (self.task / "cost" / "s0.json").unlink()
            self.assertEqual(self.view.cost(self.loaded()), "sub 299k in / 2k out")
        with self.subTest("only the priced file"):
            shutil.rmtree(self.task / "cost")
            self.cost(2.14)
            self.assertEqual(self.view.cost(self.loaded()), "$2.14")

    def test_colour_per_state(self):
        step = lambda s: {"attempt": 1, "step": s, "open": []}
        need = [{"id": "q-1-1", "task": 1, "text": "which db?"}]
        cases = (("implement running", {"flow": step("implement")}, None, "green"),
                 ("blocked step", {"flow": step("blocked")}, None, "red"),
                 ("failed step", {"flow": step("failed")}, None, "red"),
                 ("open need", {"flow": step("implement")}, need, "yellow"),
                 ("pr review, step done", {"stage": "pr-review", "flow": step("done")}, None, "yellow"),
                 ("pr review, step done, open need", {"stage": "pr-review", "flow": step("done")}, need, "yellow"),
                 ("merged", {"stage": "merged", "flow": step("done")}, None, "blue"),
                 ("released", {"stage": "released", "flow": step("done")}, None, "blue"),
                 ("merged with an open need", {"stage": "merged", "flow": step("done")}, need, "blue"))
        for name, task, needs, want in cases:
            with self.subTest(name):
                self.state({"attempt": 1, **task}, needs=needs)
                self.assertEqual(self.view.colour(self.loaded()), want)

    def test_task_status_table(self):
        step = lambda s, **extra: {"attempt": 1, "step": s, "open": [], **extra}
        need = [{"id": "q-1-1", "task": 1, "text": "which db?"}]
        answered = [{"id": "q-1-1", "task": 1, "text": "which db?", "answer": "pg"}]
        paused = step("blocked", paused=True, reason="paused by the developer", before=step("implement"))
        cases = (("merged with an open need", {"stage": "merged", "flow": step("done")}, need, "Completed", "blue"),
                 ("paused with an open need", {"stage": "blocked", "flow": paused}, need, "Paused", "yellow"),
                 ("blocked with an open need", {"stage": "blocked", "flow": step("blocked")}, need, "Blocked", "red"),
                 ("stage blocked, no flow", {"stage": "blocked"}, None, "Blocked", "red"),
                 ("step waiting", {"flow": step("waiting")}, None, "Waiting for response", "yellow"),
                 ("an answered need", {"flow": step("implement")}, answered, "Running", "green"),
                 ("pr-review, step done", {"stage": "pr-review", "flow": step("done")}, None,
                  "Waiting for review", "yellow"),
                 ("pr-review, step done, open need", {"stage": "pr-review", "flow": step("done")}, need,
                  "Waiting for response", "yellow"),
                 ("stage blocked not yet rewritten", {"stage": "blocked", "flow": step("implement")}, None,
                  "Running", "green"),
                 ("todo", {"stage": "todo", "attempt": 0}, None, "Not started", "default"),
                 ("unreadable state", None, None, "Not started", "default"),
                 ("step done, stage failed", {"stage": "failed", "flow": step("done")}, None, "Blocked", "red"))
        for name, task, needs, label, colour in cases:
            with self.subTest(name):
                if task is None:
                    (self.fdir / "state.json").write_text("{not json")  # raw-state-ok
                else:
                    self.state({"attempt": 1, **task}, needs=needs)
                self.assertEqual(self.view.task_status(self.loaded()), (label, colour))

    def full_state(self, task, needs=None, engine=None):
        base = {"stage": "implementation", "attempt": 1}
        base.update(task)
        state = {"feature": "f", "tasks": {"1": base}, "needs": needs or []}
        if engine:
            state["engine"] = engine
        write_state(self.fdir, state)

    def test_controls_per_status(self):
        step = lambda s, **extra: {"attempt": 1, "step": s, "open": [], **extra}
        need = [{"id": "q-1-1", "task": 1, "text": "which db?"}]
        paused = step("blocked", paused=True, before=step("implement"))
        stopped = step("blocked", before=step("implement"))
        tick = {"runner": "tick"}
        cases = (  # name, task, needs, engine, pause, start, choice
            ("running", {**tick, "flow": step("implement")}, None, None, True, False, None),
            ("paused", {**tick, "stage": "blocked", "flow": paused}, None, None, False, True, "retry"),
            ("blocked, stopped flow", {**tick, "stage": "blocked", "flow": stopped}, None, None, False, True, "retry"),
            ("blocked flow, open need", {**tick, "flow": stopped}, need, None, False, True, "retry"),
            ("failed flow", {**tick, "stage": "failed", "flow": step("failed", before=step("check"))}, None, None,
             False, True, "retry"),
            ("blocked stage, no flow", {**tick, "stage": "blocked"}, None, None, False, True, "nothing"),
            ("open need", {**tick, "flow": step("implement")}, need, None, False, True, "answer"),
            ("blocked stage, done flow, open need", {**tick, "stage": "failed", "flow": step("done")}, need, None,
             False, True, "nothing"),
            ("waiting, no open need", {**tick, "flow": step("waiting")}, None, None, False, True, "engine"),
            ("merged", {**tick, "stage": "merged", "flow": step("done")}, None, None, False, False, None),
            ("waiting for review", {**tick, "stage": "pr-review", "flow": step("done")}, None, None,
             False, False, None),
            ("not started", {"stage": "todo", "attempt": 0}, None, "tick", False, False, None),
            ("coordinator feature", {"flow": step("implement")}, None, "coordinator", True, False, None),
            ("coordinator, paused", {"stage": "blocked", "flow": paused}, None, "coordinator", False, True, "retry"))
        for name, task, needs, engine, pause, start, choice in cases:
            with self.subTest(name):
                self.full_state(task, needs, engine)
                view = self.loaded()
                got = self.view.controls(view)
                self.assertEqual((got["pause"], got["start"]), (pause, start))
                if choice:
                    self.assertEqual(self.view.start_choice(view), choice)
        models = (("runner model, running", {"runner": "model", "flow": step("implement")}, None),
                  ("runner model, blocked", {"runner": "model", "stage": "blocked", "flow": stopped}, None),
                  ("engine model, stage blocked, no runner, no attempt", {"stage": "blocked", "attempt": 0}, "model"))
        for name, task, engine in models:
            with self.subTest(name):
                self.full_state(task, None, engine)
                got = self.view.controls(self.loaded())
                self.assertEqual((got["pause"], got["start"]), (False, False))
                self.assertIn("controlled from the board", got["why"])

    def test_cost_malformed_marks_tilde(self):
        self.state()
        self.cost(1.0)
        (self.task / "cost" / "bad.json").write_text("[1, 2]")
        self.assertEqual(self.view.header(self.loaded())["cost"], "~$1.00")
        (self.task / "cost" / "bad.json").write_text("{not json")
        self.assertEqual(self.view.header(self.loaded())["cost"], "~$1.00")

    def test_missing_state_placeholders(self):
        fields = ("stage", "step", "attempt", "pr", "need", "cost")
        cases = {"no state.json": None, "invalid json": '{"feature": ', "task without flow": json.dumps(
            {"feature": "f", "tasks": {"1": {"title": "t"}}, "needs": []})}
        for name, text in cases.items():
            with self.subTest(name):
                state = self.fdir / "state.json"
                state.unlink(missing_ok=True)
                if text is not None:
                    state.write_text(text)
                h = self.view.header(self.loaded())
                self.assertEqual({f: h[f] for f in fields}, {f: "-" for f in fields})
                self.assertIsInstance(h["error"], str)
                self.assertTrue(h["error"])

    def test_lifecycle_states(self):
        cases = (("implement running", {"flow": {"attempt": 1, "step": "implement", "open": []}}, None, "active"),
                 ("blocked step", {"flow": {"attempt": 1, "step": "blocked", "open": [], "before": {"step": "check"}}},
                  None, "blocked"),
                 ("failed step", {"flow": {"attempt": 1, "step": "failed", "open": [], "before": {"step": "check"}}},
                  None, "blocked"),
                 ("open need", {"flow": {"attempt": 1, "step": "implement", "open": []}},
                  [{"id": "q-1-1", "task": 1, "text": "which db?"}], "blocked"),
                 ("pr review, step done", {"stage": "pr-review", "flow": {"attempt": 1, "step": "done", "open": []}},
                  None, "waiting"),
                 ("merged", {"stage": "merged", "flow": {"attempt": 1, "step": "done", "open": []}}, None, "done"),
                 ("released", {"stage": "released", "flow": {"attempt": 1, "step": "done", "open": []}}, None, "done"),
                 ("released with open need", {"stage": "released", "flow": {"attempt": 1, "step": "done", "open": []}},
                  [{"id": "q-1-1", "task": 1, "text": "which db?"}], "done"))
        for name, task, needs, want in cases:
            with self.subTest(name):
                self.state({"attempt": 1, **task}, needs=needs)
                self.assertEqual(self.view.lifecycle(self.loaded()), want)
        with self.subTest("an answered need does not block"):
            self.state({"attempt": 1, "flow": {"attempt": 1, "step": "check", "open": []}},
                       needs=[{"id": "q-1-1", "task": 1, "text": "x", "answer": "y"}])
            self.assertEqual(self.view.lifecycle(self.loaded()), "active")
        with self.subTest("unreadable state is active"):
            (self.fdir / "state.json").write_text("{not json")  # raw-state-ok
            self.assertEqual(self.view.lifecycle(self.loaded()), "active")

    def test_progress_includes_fix_and_pr_stages(self):
        order = ("review", "fix", "ship", "pr-fix", "merged")
        done = []
        for step in order:
            self.flow(step)
            p = self.view.progress(self.loaded())
            self.assertIsNotNone(p, step)
            self.assertLessEqual(p[0], p[1], step)
            done.append(p[0])
        self.assertEqual(done, sorted(set(done)), "strictly increasing along the flow")
        self.assertEqual((done[-1], self.view.progress(self.loaded())[1]), (self.view.progress(self.loaded())[1],) * 2)
        with self.subTest("task stage merged is complete"):
            self.state({"stage": "merged", "attempt": 1, "flow": {"attempt": 1, "step": "done", "open": []}})
            total = len(self.view.PROGRESS_PHASES)
            self.assertEqual(self.view.progress(self.loaded()), (total, total))
        with self.subTest("a review fix returning to review never goes backwards"):
            self.flow("fix")
            at_fix = self.view.progress(self.loaded())[0]
            fx = real_id(1, "a" * 16)
            self.action(fx, "fix", started=200, log="f\n", source="review")
            self.flow("review")
            self.assertGreaterEqual(self.view.progress(self.loaded())[0], at_fix)

    def test_strip_and_elapsed(self):
        import datetime
        start = datetime.datetime.fromtimestamp(self.T0).isoformat(timespec="seconds")
        (self.task / "0_plan.md").write_text("# plan\n")
        impl, chk, rev = (real_id(1, d * 16) for d in "abc")
        self.action(impl, "implement", started=100, log="i\n")
        self.action(chk, "check", started=200, log="c\n")
        self.action(rev, "review", started=300, log="r\n", name="reviewer")
        self.finish(rev, {"type": "review-done", "data": {"findings": []}})
        task = {"attempt": 1, "run": {"attempt": 1, "started": start}}

        def marks():
            return self.view.strip(self.loaded())

        with self.subTest("review done without findings: fix skipped, PR review active"):
            self.state({**task, "flow": {"attempt": 1, "step": "ship", "open": []}})
            self.assertEqual(marks(), list(zip(STAGE_NAMES, ("✓", "✓", "✓", "✓", "–", "●", "·", "·"))))
        with self.subTest("review active"):
            self.state({**task, "flow": {"attempt": 1, "step": "review", "open": [rev]}})
            (self.task / ".run" / "actions" / rev / "exit").unlink()
            self.assertEqual(marks()[:5], list(zip(STAGE_NAMES[:5], ("✓", "✓", "✓", "●", "·"))))
        with self.subTest("merged"):
            self.state({**task, "stage": "merged", "flow": {"attempt": 1, "step": "done", "open": []}})
            self.assertEqual(marks()[-1], ("merged", "✓"))
        with self.subTest("elapsed"):
            self.state({**task, "flow": {"attempt": 1, "step": "ship", "open": []}})
            with patch.object(time, "time", return_value=self.T0 + 14 * 60 + 20):
                self.assertEqual(self.view.elapsed(self.loaded()), "14m")
            with patch.object(time, "time", return_value=self.T0 + 3600 * 2 + 5 * 60):
                self.assertEqual(self.view.elapsed(self.loaded()), "2h05m")
        with self.subTest("no start gives a dash"):
            self.state({"attempt": 1, "flow": {"attempt": 1, "step": "ship", "open": []}})
            self.assertEqual(self.view.elapsed(self.loaded()), "-")
        with self.subTest("no state gives placeholders, never raises"):
            (self.fdir / "state.json").write_text("{not json")  # raw-state-ok
            self.assertEqual(self.view.elapsed(self.loaded()), "-")
            self.assertIsInstance(self.view.strip(self.loaded()), list)
    def test_elapsed_stops_when_merged(self):
        import datetime
        end = self.T0 + 3 * 3600
        iso = lambda ts: datetime.datetime.fromtimestamp(ts).isoformat(timespec="seconds")
        self.state({"stage": "merged", "run": {"attempt": 1, "started": iso(self.T0)}, "updated": iso(end),
                    "flow": {"attempt": 1, "step": "done", "open": []}})
        with patch.object(time, "time", return_value=end + 2 * 86400):
            self.assertEqual(self.view.elapsed(self.loaded()), "3h00m")

    def test_need_panel(self):
        self.state(needs=[
            {"id": "q-1-1", "task": 1, "kind": "question", "text": "which db? " * 20, "options": ["pg", "sqlite"],
             "since": "2026-01-02T03:04:05Z"},
            {"id": "q-1-2", "task": 1, "kind": "question", "text": "answered", "answer": "x"}])
        panel = self.view.need_panel(self.loaded())
        self.assertEqual(panel["id"], "q-1-1")
        self.assertEqual(panel["kind"], "question")
        self.assertEqual(panel["text"], "which db? " * 20)  # whole, not cut
        self.assertEqual(list(panel["options"]), ["pg", "sqlite"])
        self.assertEqual(panel["since"], "2026-01-02T03:04:05Z")
        self.assertNotIn("images", panel)
        with self.subTest("visual-ok lists the answers and the images"):
            self.state(needs=[{"id": "tq-1-1", "task": 1, "kind": "visual-ok", "text": "sign off?"}])
            png = self.task / "visual" / "r1" / "work" / "side-by-side.png"
            png.parent.mkdir(parents=True)
            png.write_bytes(b"png")
            outside = self.fdir / "side-by-side.png"  # ../../ from the task folder: outside it
            outside.write_bytes(b"png")
            (self.task / "visual.md").write_text(
                VISUAL_MD + "\n## x\n![x side-by-side](../../side-by-side.png)\n", encoding="utf-8")
            panel = self.view.need_panel(self.loaded())
            self.assertEqual(panel["kind"], "visual-ok")
            self.assertEqual(list(panel["options"]), ["Approve", "Request changes", "Accept as is"])
            self.assertEqual(list(panel["images"]), [
                f"work: {os.path.abspath(png)}",
                f"list: missing {os.path.abspath(self.task / 'visual/r1/list/side-by-side.png')}",
                f"x: missing {os.path.abspath(self.task / '../../side-by-side.png')}"])
        with self.subTest("visual-ok without visual.md"):
            (self.task / "visual.md").unlink()
            panel = self.view.need_panel(self.loaded())
            self.assertEqual(list(panel["options"]), ["Approve", "Request changes", "Accept as is"])
            self.assertEqual(list(panel["images"]), [f"missing {self.task / 'visual.md'}"])
        with self.subTest("answered only"):
            self.state(needs=[{"id": "q-1-2", "task": 1, "text": "answered", "answer": "x"},
                              {"id": "q-2-1", "task": 2, "text": "other task"}])
            self.assertIsNone(self.view.need_panel(self.loaded()))
        with self.subTest("no state"):
            (self.fdir / "state.json").unlink()
            self.assertIsNone(self.view.need_panel(self.loaded()))
        with self.subTest("a scheduler question is preferred"):
            self.state(needs=[{"id": "q-1-1", "task": 1, "text": "coordinator"},
                              {"id": "tq-1-2", "task": 1, "text": "scheduler"}])
            self.assertEqual(self.view.open_need(self.loaded())["id"], "tq-1-2")
            self.assertEqual(self.view.need_panel(self.loaded())["id"], "tq-1-2")
            self.state(needs=[{"id": "q-1-1", "task": 1, "text": "coordinator"}])
            self.assertEqual(self.view.open_need(self.loaded())["id"], "q-1-1")
            self.assertEqual(self.view.need_panel(self.loaded())["id"], "q-1-1")


class StageTest(Case):
    def test_stage_mapping_table(self):
        flow_py = load_module(BIN / "flowy_flow.py", "flowy_flow_for_view_test")
        table = {
            "implementation": ("branch", "tests", "red", "commit-tests", "implement", "commit"),
            "validate": ("generate", "check", "gate", "visual", "ci", "fix"),
            "review": ("review", "verify", "decider"),
            "pr-review": ("ship", "merge-base", "signoff", "final"),
            "pr-fixes": ("pr-fix",),
        }
        expected = {kind: stage for stage, kinds in table.items() for kind in kinds}
        self.assertEqual(set(expected), set(flow_py.RESULTS))
        self.assertEqual(self.view.STAGES, STAGE_NAMES)
        for kind, stage in expected.items():
            with self.subTest(kind):
                self.assertEqual(self.view.stage_of(kind), stage)
                self.assertEqual(self.view.KIND_STAGE[kind], stage)
        with self.subTest("a fix of a sign-off is the Fix stage"):
            self.assertEqual(self.view.stage_of("fix", "signoff"), "fix")
        with self.subTest("unknown kind"):
            self.assertEqual(self.view.stage_of("mystery"), "mystery")
        with self.subTest("context"):
            self.flow("pr-fix", attempt=1)
            ids = [real_id(1, c * 16, i) for i, c in enumerate("abcde")]
            self.action(ids[0], "check", started=100, log="c\n")
            self.action(ids[1], "fix", started=110, log="f\n")  # a fix before any pr-fix
            self.action(ids[2], "pr-fix", started=200, log="p\n")
            self.action(ids[3], "fix", started=210, log="g\n")  # after a pr-fix of the same attempt
            self.action(ids[4], "check", started=220, log="h\n")
            later = real_id(2, "f" * 16)
            self.action(later, "fix", attempt=2, started=300, log="n\n")  # a new attempt: no pr-fix yet
            stages = {a.id: a.stage for a in self.view.actions(self.loaded())}
            self.assertEqual([stages[i] for i in ids], ["validate", "validate", "pr-fixes", "pr-fixes", "pr-fixes"])
            self.assertEqual(stages[later], "validate")

    def test_review_stage_only_review_actions(self):
        impl, rev, ver, dec = (real_id(1, d * 16) for d in "abcd")
        self.action(impl, "implement", started=100, log="IMPLEMENT-NOISE\n" * 500)
        self.action(rev, "review", started=200, log="review text\n", name="reviewer")
        self.action(ver, "verify", started=300, log="verify text\n")
        self.action(dec, "decider", started=400, log="decider text\n")
        for step, ids in (("review", [rev]), ("verify", [ver]), ("implement", [impl])):
            with self.subTest(f"flow {step}"):
                self.flow(step, open_ids=ids)
                rows = self.rows("review")
                self.assertEqual([r["step"].split()[0] for r in rows], ["review", "verify", "decider"])
                for text in (self.text("review"), self.view.stage_log(self.loaded(), "review", 200, follow=False)):
                    self.assertNotIn("IMPLEMENT-NOISE", text)
                    self.assertIn("review text", text)
                    self.assertIn("verify text", text)
        with self.subTest("implementation keeps its own"):
            self.assertEqual([r["step"].split()[0] for r in self.rows("implementation")], ["implement"])
        with self.subTest("review stage without review actions"):
            shutil.rmtree(self.task / ".run" / "actions" / rev)
            shutil.rmtree(self.task / ".run" / "actions" / ver)
            shutil.rmtree(self.task / ".run" / "actions" / dec)
            self.assertEqual(self.rows("review"), [])
            self.assertNotIn("IMPLEMENT-NOISE", self.text("review"))

    def test_fix_stage_mapping(self):
        check_fix, review_fix, ci_fix = (real_id(1, d * 16) for d in "abc")
        self.action(check_fix, "fix", started=100, log="a\n", source="check")
        self.action(review_fix, "fix", started=200, log="b\n", source="review")
        self.action(ci_fix, "fix", started=300, log="c\n", source="ci")
        self.flow("review")
        stages = {a.id: a.stage for a in self.view.actions(self.loaded())}
        self.assertEqual(stages[check_fix], "validate")
        self.assertEqual(stages[review_fix], "fix")
        self.assertEqual(stages[ci_fix], "validate")
        self.assertEqual([r["step"].split()[0] for r in self.rows("fix")], ["fix"])
        self.assertIn("b", self.text("fix"))
        with self.subTest("a fix without a source stays in validate"):
            old = real_id(1, "d" * 16)
            self.action(old, "fix", started=400, log="d\n")
            self.assertEqual({a.id: a.stage for a in self.view.actions(self.loaded())}[old], "validate")
        with self.subTest("a review fix after a pr-fix is a PR fix"):
            pr_fix, later = real_id(1, "e" * 16), real_id(1, "f" * 16)
            self.action(pr_fix, "pr-fix", started=500, log="p\n")
            self.action(later, "fix", started=600, log="q\n", source="review")
            self.assertEqual({a.id: a.stage for a in self.view.actions(self.loaded())}[later], "pr-fixes")

        with self.subTest("no findings: the Fix stage is skipped"):
            shutil.rmtree(self.task / ".run")
            rev = real_id(1, "a" * 16)
            self.action(rev, "review", started=100, log="r\n", name="reviewer")
            self.finish(rev, {"type": "review-done", "data": {"findings": []}})
            self.flow("ship")
            facts = " ".join(f"{k} {v}" for k, v in self.view.stage_facts(self.loaded(), "fix"))
            self.assertIn("skipped: review had no findings", facts)
            self.assertEqual(self.rows("fix"), [])
            fx = real_id(1, "b" * 16)
            self.action(fx, "fix", started=200, log="f\n", source="review")
            facts = " ".join(f"{k} {v}" for k, v in self.view.stage_facts(self.loaded(), "fix"))
            self.assertNotIn("skipped", facts)

    def test_stage_order_and_merged(self):
        self.assertEqual(self.view.STAGES, ("plan", "implementation", "validate", "review", "fix", "pr-review",
                                            "pr-fixes", "merged"))
        self.assertEqual([self.view.LABELS[s] for s in self.view.STAGES],
                         ["Plan", "Implementation", "Validate", "Review", "Fix", "PR review", "PR fixes", "Merged"])
        self.action(real_id(1, "a" * 16), "check", started=100, log="c\n")
        self.state({"stage": "merged", "attempt": 1, "pr": 7, "flow": {"attempt": 1, "step": "done", "open": []}})
        self.assertEqual(self.view.active_stage(self.loaded()), "merged")
        self.state({"stage": "pr-review", "attempt": 1, "pr": 7, "flow": {"attempt": 1, "step": "done", "open": []}})
        self.assertEqual(self.view.active_stage(self.loaded()), "validate")  # not merged: the last action decides

    def test_journal_cost_unpriced_model(self):
        a = real_id(1, "a" * 16)
        spawn = f"review-feat-{a}"
        self.action(a, "review", started=100, log="x\n", name="reviewer")
        (self.task / ".run" / "actions" / a / "claim.json").write_text(json.dumps({"spawn": spawn}))
        self.state({"stage": "implementation", "attempt": 1, "flow": {"attempt": 1, "step": "ship", "open": []}})
        codex = {"input": 33698, "cache_read": 265063, "cache_write_5m": 1000, "cache_write_1h": 500,
                 "output": 1912, "usd": None}

        def cost_of():
            return {r["id"]: r for r in self.rows("review")}[a]["cost"]

        def reset(**models):
            shutil.rmtree(self.task / "cost", ignore_errors=True)
            self.codex_cost("c1", spawn=spawn, **models)

        with self.subTest("(a) unpriced only"):
            reset(**{"gpt-6.3-astra": codex})
            self.assertEqual(cost_of(), "sub 300k in / 2k out")
        with self.subTest("(b) priced and unpriced"):
            reset(**{"gpt-6.3-astra": codex,
                     "claude-x": {"input": 10, "output": 5, "usd": 0.40}})
            self.assertEqual(cost_of(), "$0.40 + sub 300k in / 2k out")
        with self.subTest("(c) unpriced, no tokens"):
            reset(**{"gpt-6.3-astra": {"input": 0, "cache_read": 0, "cache_write_5m": 0, "cache_write_1h": 0,
                                       "output": 0, "usd": None}})
            self.assertEqual(cost_of(), "$0.00")
        with self.subTest("(d) unreadable file"):
            shutil.rmtree(self.task / "cost", ignore_errors=True)
            (self.task / "cost").mkdir()
            (self.task / "cost" / "c1.json").write_text("{not json")
            self.assertEqual(cost_of(), "-")
        for bad in ("lots", "33698"):
            with self.subTest(f"(e) input is the string {bad!r}"):
                reset(**{"gpt-6.3-astra": {**codex, "input": bad}})
                self.assertEqual(cost_of(), "-")
        with self.subTest("(f) rounding of _tokens"):
            got = [self.view._tokens(n) for n in (0, 999, 1000, 1499, 1500, 999999)]
            self.assertEqual(got, ["0", "999", "1k", "1k", "2k", "1000k"])

    def test_journal_cost_step_without_model(self):
        sys.path.insert(0, str(BIN))
        try:
            import flowy_tick_spec
        finally:
            sys.path.pop(0)
        kinds = tuple(flowy_tick_spec.SCRIPT_KINDS)
        self.assertTrue(kinds)
        ids = {}
        for i, kind in enumerate(kinds):
            ids[kind] = real_id(1, f"{i:x}" * 16)
            self.action(ids[kind], kind, started=100 + i, log="x\n")
        impl = real_id(1, "f" * 16)
        self.action(impl, "implement", started=500, log="i\n")
        self.state({"stage": "implementation", "attempt": 1, "flow": {"attempt": 1, "step": "ship", "open": []}})
        rows = {r["id"]: r for stage in STAGE_NAMES for r in self.rows(stage)}
        for kind in kinds:
            with self.subTest(kind):
                self.assertEqual(rows[ids[kind]]["cost"], "$0.00")
        with self.subTest("implement without a cost file"):
            self.assertEqual(rows[impl]["cost"], "-")

    def test_finished_second_attempt(self):
        import datetime
        end = datetime.datetime.fromisoformat("2026-12-20T15:42:00").timestamp()
        base = end - (5 * 3600 + 7 * 60)
        iso = lambda ts: datetime.datetime.fromtimestamp(ts).isoformat(timespec="seconds")
        (self.task / "0_plan.md").write_text("# plan\n")
        impl, chk, rev, ship = (real_id(a, d * 16) for a, d in ((1, "a"), (2, "b"), (2, "c"), (2, "d")))
        self.action(impl, "implement", attempt=1, started=base, log="i\n")
        self.action(chk, "check", attempt=2, started=base + 3600, log="c\n", name="unit")
        self.action(rev, "review", attempt=2, started=base + 3700, log="r\n", name="reviewer")
        self.finish(rev, {"type": "review-done", "data": {"findings": []}})
        self.action(ship, "ship", attempt=2, started=base + 3800, log="s\n")
        for stage in ("merged", "released"):
            with self.subTest(stage):
                self.state({"stage": stage, "attempt": 2, "pr": 7, "branch": "feature/x",
                            "updated": "2026-12-20T15:42:00", "run": {"attempt": 2, "started": iso(base + 3600)},
                            "flow": {"attempt": 2, "step": "done", "open": []}})
                view = self.loaded()
                self.assertEqual(self.view.elapsed(view), "5h07m")
                self.assertEqual(self.view.active_stage(view), "merged")
                self.assertEqual(self.view._current_stage(view, self.view.actions(view)), "merged")
                total = len(self.view.PROGRESS_PHASES)
                self.assertEqual(self.view.progress(view), (total, total))
                self.assertEqual(self.view.strip(view), list(zip(
                    STAGE_NAMES, ("✓", "✓", "✓", "✓", "–", "✓", "–", "✓"))))
                self.assertEqual(self.view.stage_facts(view, "merged"),
                                 [(stage, "2026-12-20 15:42"), ("PR", "#7"), ("branch", "feature/x")])
                self.assertIn("== merged ==", self.view.once_text(self.fdir, 1, 20))

    def test_journal_names_conflict_base_and_outcome(self):
        ids = [real_id(1, d * 16) for d in "abc"]
        outcomes = (("base-merged", {"text": "conflict: main merged cleanly"}),
                    ("merge-conflicted", {"files": ["a.txt"], "text": "conflict: main: agent to resolve a.txt"}),
                    ("base-merged", {"text": "conflict: main merged after resolution"}))
        for i, (aid, (rtype, data)) in enumerate(zip(ids, outcomes)):
            self.action(aid, "merge-base", started=self.T0 + 100 * i, log="m\n")
            self.finish(aid, {"type": rtype, "data": data}, took=5)
        rows = self.rows("pr-review")
        self.assertEqual([r["step"] for r in rows], ["merge-base"] * 3)
        self.assertEqual([r["outcome"] for r in rows], [data["text"] for _, data in outcomes])
        for row in rows:
            self.assertIn("conflict", row["outcome"])  # the cause
            self.assertIn("main", row["outcome"])  # the base
        self.assertIn("merged cleanly", rows[0]["outcome"])
        self.assertIn("agent to resolve", rows[1]["outcome"])
        self.assertIn("after resolution", rows[2]["outcome"])


class LogTest(Case):
    def test_log_follows_active_action(self):
        first, second, third = (real_id(1, d * 16) for d in "abc")
        self.action(first, "implement", started=100, log="impl line\n")
        self.action(second, "check", started=200, log="check line\n", ended=False)
        self.flow("check", open_ids=[second])
        self.assertEqual(self.view.active_stage(self.loaded()), "validate")
        text = self.text("validate")
        self.assertIn("check line", text)
        self.assertNotIn(MARK, text)
        (self.task / ".run" / "actions" / second / "exit").write_text("0\n")
        self.action(third, "review", started=300, log="review line\n", ended=False)
        self.flow("review", open_ids=[third])
        self.assertEqual(self.view.active_stage(self.loaded()), "review")
        self.assertIn("review line", self.text("review"))

        shutil.rmtree(self.task / ".run" / "actions")
        phases = self.view.PROGRESS_PHASES
        total = len(phases)
        order = ("review", "fix", "ship", "ci", "pr-review", "pr-fixes", "merged")
        self.assertEqual([p for p in phases if p in order], list(order), "flow order")
        steps = {"branch": "branch", "tests": "tests", "red": "red", "commit-tests": "commit-tests",
                 "implement": "implement", "commit": "implement", "generate": "generate", "check": "check",
                 "gate": "check", "fix": "fix", "review": "review", "verify": "review", "decider": "review",
                 "ship": "ship", "ci": "ci", "pr-fix": "pr-fixes", "final": "final"}
        for step, phase in steps.items():
            with self.subTest(step):
                self.flow(step)
                self.assertEqual(self.view.progress(self.loaded()), (phases.index(phase), total))
        extra = {
            "start": ({}, (0, total)),
            "done": ({}, (total, total)),
            "blocked": ({"before": {"step": "check"}}, (phases.index("check"), total)),
            "failed": ({"before": {"step": "ship"}}, (phases.index("ship"), total)),
            "waiting": ({"continuation": {"kind": "review"}}, (phases.index("review"), total)),
            "mystery": ({}, None),
        }
        for step, (fields, want) in extra.items():
            with self.subTest(step):
                self.flow(step, **fields)
                self.assertEqual(self.view.progress(self.loaded()), want)

    def test_log_wait_bounded(self):
        ended, live = real_id(1, "a" * 16), real_id(1, "b" * 16)
        self.action(ended, "check", started=100, log=None, ended=True)
        self.flow("check", open_ids=[ended])
        self.assertIn("no log: action ended", self.text("validate"))
        shutil.rmtree(self.task / ".run")
        self.action(live, "check", started=100, log=None, ended=False)
        self.flow("check", open_ids=[live])
        text = self.text("validate")
        self.assertIn("waiting for log", text)
        self.assertNotIn("error", text.lower())
        self.assertIn("no log yet", self.text("review"))  # a pinned stage without a log

    def test_latest_attempt_log(self):
        # ids sort the reverse of the start order
        old = real_id(1, "f" * 16)
        late_first, late_second = real_id(2, "f" * 16), real_id(2, "0" * 16, 1)
        self.action(old, "check", attempt=1, started=100, log="A1-old\n")
        self.action(late_first, "check", attempt=2, started=200, log="A2-first\n")
        self.action(late_second, "gate", attempt=2, started=300, log="A2-second\n")
        self.flow("review", attempt=2)
        text = self.text("validate")
        self.assertNotIn("A1-old", text)
        self.assertLess(text.index("A2-first"), text.index("A2-second"))

    def test_combined_logs_delimiters(self):
        check, fix = real_id(1, "f" * 16), real_id(1, "0" * 16, 1)
        self.action(check, "check", started=100, log="check out\n")
        self.action(fix, "fix", started=200, log="fix out\n")
        self.flow("review")
        text = self.text("validate")
        first, second = f"{MARK} check {check} {MARK}", f"{MARK} fix {fix} {MARK}"
        self.assertIn(first, text)
        self.assertIn(second, text)
        self.assertLess(text.index(first), text.index("check out"))
        self.assertLess(text.index("check out"), text.index(second))
        self.assertLess(text.index(second), text.index("fix out"))

    def test_log_tail_200_lines(self):
        a = "".join(f"a-{i:03d}\n" for i in range(1, 151))
        b = "".join(f"b-{i:03d}\n" for i in range(1, 151))
        self.action(real_id(1, "f" * 16), "check", started=100, log=a)
        self.action(real_id(1, "0" * 16, 1), "fix", started=200, log=b)
        self.flow("review")
        lines = self.text("validate").splitlines()
        self.assertEqual(len(lines), 200)
        self.assertEqual(lines[-1], "b-150")
        self.assertIn("b-001", lines)
        self.assertNotIn("a-001", lines)

    def test_view_writes_no_file(self):
        aid = real_id(1, "a" * 16)
        self.action(aid, "check", started=100, log="x\ny\n")
        self.cost(1.0)
        self.flow("review", open_ids=[aid])
        before = self.snapshot()
        view = self.loaded()
        self.view.header(view)
        self.view.stage_log(view, "validate")
        self.view.once_text(self.fdir, 1, 20)
        self.assertEqual(self.snapshot(), before)

    def test_once_prints_header_and_logs(self):
        self.action(real_id(1, "a" * 16), "implement", started=100, log="i1\ni2\n")
        self.action(real_id(1, "b" * 16), "check", started=200, log="c1\nc2\nc3\n")
        self.state({"stage": "merged", "attempt": 1, "pr": 7, "flow": {"attempt": 1, "step": "done", "open": []}})
        before = self.snapshot()
        out = self.view.once_text(self.fdir, 1, lines=20)
        for key in ("stage", "step", "attempt", "pr", "need", "cost"):
            self.assertIn(f"{key}: ", out)
        self.assertIn("== implementation ==", out)
        self.assertIn("== validate ==", out)
        self.assertNotIn("== review ==", out)
        self.assertIn("c3", out)
        self.assertEqual(self.snapshot(), before)

    def test_journal_rows(self):
        impl, c1, fx, c2, c3 = (real_id(1, d * 16) for d in "abcde")
        t0 = self.T0
        self.action(impl, "implement", started=t0, log="i\n")
        self.finish(impl, {"type": "implemented", "data": {}}, took=240, session="s-impl")
        self.cost_for("s-impl", 0.12)
        self.action(c1, "check", started=t0 + 300, log="c\n", name="unit")
        self.finish(c1, {"type": "checks-failed", "data": {"failed": ["unit"], "sig": "test_alpha_breaks"}}, took=20)
        self.action(fx, "fix", started=t0 + 400, log="f\n", source="check")
        self.finish(fx, {"type": "fixed", "data": {}}, took=65)
        self.action(c2, "check", started=t0 + 500, log="c\n", name="unit")
        self.finish(c2, {"type": "checks-passed", "data": {"result": "ok"}}, took=15)
        self.action(c3, "check", started=t0 + 600, log="c\n", ended=False, name="lint")
        self.flow("check", open_ids=[c3])
        with self.subTest("implementation"):
            (row,) = self.rows("implementation")
            self.assertIn("implement", row["step"])
            self.assertEqual(row["status"], "ok")
            self.assertEqual(row["start"], time.strftime("%H:%M", time.localtime(t0)))
            self.assertEqual(row["duration"], "4m00s")
            self.assertEqual(row["cost"], "$0.12")
            self.assertEqual(row["attempt"], 1)
        with self.subTest("validate"):
            rows = self.rows("validate")
            self.assertEqual([r["status"] for r in rows], ["failed", "ok", "ok", "running"])
            self.assertEqual([r["step"].split()[0] for r in rows], ["check", "fix", "check", "check"])
            self.assertIn("unit failed", rows[0]["outcome"])
            self.assertIn("test_alpha_breaks", rows[0]["outcome"])
            self.assertEqual(rows[0]["duration"], "0m20s")
            self.assertEqual(rows[1]["duration"], "1m05s")
            self.assertEqual(rows[0]["cost"], "$0.00")  # check runs no model
            self.assertTrue(all(r["attempt"] == 1 for r in rows))

    def test_journal_missing_files(self):
        half, bare = real_id(1, "a" * 16), real_id(1, "b" * 16)
        self.action(half, "check", started=self.T0, log=None, ended=False)  # claimed, nothing written yet
        folder = self.task / ".run" / "actions" / bare  # a folder with no claim, spec, result or exit
        folder.mkdir(parents=True)
        self.flow("check", open_ids=[half])
        before = self.snapshot()
        rows = self.rows("validate")
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["status"], "running")
        for key in ("duration", "outcome"):
            self.assertEqual(rows[0][key], "-", key)
        self.assertEqual(rows[0]["cost"], "$0.00")  # check runs no model
        with self.subTest("garbage result.json"):
            (self.task / ".run" / "actions" / half / "result.json").write_text("{not json")
            (self.task / ".run" / "actions" / half / "exit").write_text("junk\n")
            rows = self.rows("validate")
            self.assertEqual(len(rows), 1)
            self.assertIn(rows[0]["status"], ("failed", "?", "running"))
            self.assertEqual(rows[0]["outcome"], "-")
        with self.subTest("no state"):
            (self.fdir / "state.json").unlink()
            self.assertIsInstance(self.rows("validate"), list)

    def test_stage_facts(self):
        impl, c1, rev, ver, fx, pf = (real_id(1, d * 16) for d in "abcdef")
        self.action(impl, "implement", started=100, log="i\n")
        self.action(c1, "check", started=200, log="c\n", name="unit")
        self.finish(c1, {"type": "checks-failed", "data": {"failed": ["unit"], "sig": "test_beta"}})
        self.action(rev, "review", started=300, log="r\n", name="reviewer")
        self.finish(rev, {"type": "review-done", "data": {"findings": [
            {"id": "reviewer-1", "severity": "major", "text": "a"}, {"id": "reviewer-2", "severity": "major", "text": "b"}]}})
        self.action(ver, "verify", started=400, log="v\n")
        self.action(fx, "fix", started=500, log="f\n", source="review")
        self.action(pf, "pr-fix", started=600, log="p\n")
        self.state({"stage": "merged", "attempt": 1, "pr": 12, "issue": 99, "branch": "feature/x", "base": "main-base",
                    "updated": "2026-12-20T10:00:00",
                    "flow": {"attempt": 1, "step": "done", "open": [], "round": 2, "fixes": 1}})
        view = self.loaded()

        def facts(stage):
            out = self.view.stage_facts(view, stage)
            self.assertTrue(all(isinstance(f, tuple) and len(f) == 2 for f in out), out)
            return " | ".join(f"{k}: {v}" for k, v in out)

        self.assertIn("feature/x", facts("implementation"))
        self.assertIn("main-base", facts("implementation"))
        validate = facts("validate")
        self.assertIn("test_beta", validate)
        self.assertIn("unit", validate)
        self.assertRegex(validate, r"2")  # rounds
        self.assertRegex(validate, r"\b1\b")  # fixes
        review = facts("review")
        self.assertIn("reviewer", review)
        self.assertRegex(review, r"major\D*2|2\D*major")
        self.assertIn("12", facts("pr-review"))
        self.assertTrue(facts("pr-fixes"))
        self.assertIn("2026-12-20", facts("merged"))
        self.assertEqual(self.view.stage_facts(view, "plan"), self.view.stage_facts(view, "plan"))  # never raises
        with self.subTest("no state"):
            (self.fdir / "state.json").unlink()
            for stage in self.view.STAGES:
                self.assertIsInstance(self.view.stage_facts(self.loaded(), stage), list)

    def test_journal_groups_attempts(self):
        a1, a2, a3 = (real_id(att, d * 16) for att, d in ((1, "a"), (2, "b"), (2, "c")))
        self.action(a1, "check", attempt=1, started=100, log="x\n", name="unit")
        self.finish(a1, {"type": "checks-failed", "data": {"failed": ["unit"]}})
        self.action(a2, "check", attempt=2, started=300, log="y\n", name="unit")
        self.finish(a2, {"type": "checks-passed", "data": {"result": "ok"}})
        self.action(a3, "fix", attempt=2, started=200, log="z\n", source="check")  # started before a2, still attempt 2
        self.state({"stage": "implementation", "attempt": 2, "flow": {"attempt": 2, "step": "review", "open": []}})
        rows = self.rows("validate")
        self.assertEqual([r["attempt"] for r in rows], [1, 2, 2])
        self.assertEqual([r["step"].split()[0] for r in rows[1:]], ["fix", "check"])
        out = self.view.once_text(self.fdir, 1, 20)
        self.assertIn("attempt: 2 of 2", out)
        self.assertIn("attempt 2", out.replace("attempt: 2 of 2", ""))  # the group line of the journal

    def test_journal_cost_by_spawn_and_result_status(self):
        a, b, c = (real_id(1, d * 16) for d in "abc")
        self.action(a, "implement", started=100, log="x\n")
        (self.task / ".run" / "actions" / a / "claim.json").write_text(json.dumps({"spawn": f"implement-feat-{a}"}))
        self.cost_for("sess-1", 0.12)
        rec = json.loads((self.task / "cost" / "sess-1.json").read_text())
        (self.task / "cost" / "sess-1.json").write_text(json.dumps({**rec, "spawn": f"implement-feat-{a}"}))
        self.action(b, "red", started=200, log="y\n")
        self.finish(b, {"type": "red-invalid", "data": {}})  # exit 0, but the flow sends the task back
        self.action(c, "check", started=300, log="z\n", name="unit")  # exit 0 without a result
        self.state({"stage": "implementation", "attempt": 1, "flow": {"attempt": 1, "step": "review", "open": []}})
        rows = {r["id"]: r for r in self.rows("implementation") + self.rows("validate")}
        self.assertEqual(rows[a]["cost"], "$0.12")
        self.assertEqual(rows[b]["status"], "failed")
        self.assertNotEqual(rows[c]["status"], "ok")

    def test_issues_fixed_needs_evidence(self):
        v, f = real_id(1, "a" * 16), real_id(1, "b" * 16)
        self.action(v, "verify", started=100, log="v\n")
        self.finish(v, {"type": "verified", "data": {"verdicts": [
            {"id": "r-1", "verdict": "CONFIRMED"}, {"id": "r-2", "verdict": "CONFIRMED"}]}})
        self.action(f, "fix", started=200, ended=False, source="review")
        self.state({"stage": "implementation", "attempt": 1, "flow": {"attempt": 1, "step": "fix", "open": []}})
        self.assertIn(("issues fixed", "-"), self.view.stage_facts(self.loaded(), "fix"))
        (self.task / ".run" / "actions" / f / "exit").write_text("0\n")
        self.finish(f, {"type": "fixed", "data": {"unresolved": ["r-2"]}})
        self.assertIn(("issues fixed", "1"), self.view.stage_facts(self.loaded(), "fix"))

    def test_fix_fact_counts_fixed_issues(self):
        rev, fx = real_id(1, "a" * 16), real_id(1, "b" * 16)
        self.action(rev, "review", started=100, log="r\n", name="reviewer")
        self.finish(rev, {"type": "review-done", "data": {"findings": [
            {"id": f"reviewer-{i}", "severity": "major", "text": str(i)} for i in (1, 2, 3)]}})
        self.action(fx, "fix", started=200, log="f\n", source="review", ended=False)
        self.state({"stage": "implementation", "attempt": 1, "flow": {"attempt": 1, "step": "fix", "open": [{"id": fx}]}})
        with self.subTest("still running: nothing fixed yet"):
            self.assertIn(("issues fixed", "0"), self.view.stage_facts(self.loaded(), "fix"))
        (self.task / ".run" / "actions" / fx / "exit").write_text("0\n")
        self.finish(fx, {"type": "fixed", "data": {"unresolved": ["reviewer-3"]}})
        with self.subTest("3 findings, 1 unresolved: 2 fixed"):
            self.assertIn(("issues fixed", "2"), self.view.stage_facts(self.loaded(), "fix"))
        with self.subTest("all fixed"):
            self.finish(fx, {"type": "fixed", "data": {"unresolved": []}})
            self.assertIn(("issues fixed", "3"), self.view.stage_facts(self.loaded(), "fix"))

    def test_fix_fact_partial_verify(self):
        rev, ver, fx = (real_id(1, d * 16) for d in "abc")
        self.action(rev, "review", started=100, log="r\n", name="reviewer")
        self.finish(rev, {"type": "review-done", "data": {"findings": [
            {"id": "reviewer-A", "severity": "major", "text": "a"}, {"id": "reviewer-B", "severity": "major", "text": "b"}]}})
        self.action(ver, "verify", started=150, log="v\n")
        self.finish(ver, {"type": "verified", "data": {"verdicts": [
            {"id": "reviewer-A", "verdict": "REFUTED"}, {"id": "reviewer-B", "verdict": "UNSETTLED"}]}})
        self.action(fx, "fix", started=200, log="f\n", source="review")
        self.finish(fx, {"type": "fixed", "data": {"unresolved": []}})  # B's reproducing test failed, then passed
        self.state({"stage": "implementation", "attempt": 1, "flow": {"attempt": 1, "step": "review", "open": []}})
        self.assertIn(("issues fixed", "1"), self.view.stage_facts(self.loaded(), "fix"))

    def test_journal_names_parallel_checks(self):
        lint, unit = real_id(1, "a" * 16), real_id(1, "b" * 16)
        self.action(lint, "check", started=100, log="l\n", ended=False, name="check",
                    argv=["flowy-run", "--name", "lint", "--", "make", "lint"])
        self.action(unit, "check", started=101, log="u\n", ended=False, name="check",
                    argv=["flowy-run", "--name", "unit", "--", "make", "unit"])
        self.flow("check", open_ids=[lint, unit])
        rows = self.rows("validate")
        self.assertEqual([r["step"] for r in rows], ["check lint", "check unit"])
        self.assertEqual([r["status"] for r in rows], ["running", "running"])

    def test_validate_rounds_after_fix(self):
        c1, fx, c2 = (real_id(1, d * 16) for d in "abc")
        self.action(c1, "check", started=100, log="c\n", name="unit")
        self.finish(c1, {"type": "checks-failed", "data": {"failed": ["unit"], "sig": "test_beta"}})
        self.action(fx, "fix", started=200, log="f\n", source="check")
        self.action(c2, "check", started=300, log="c2\n", name="unit")  # the targeted rerun
        self.finish(c2, {"type": "checks-passed", "data": {"result": "ok"}})
        self.state({"stage": "implementation", "attempt": 1,
                    "flow": {"attempt": 1, "step": "review", "open": [], "round": 5, "fixes": 1}})
        facts = dict(self.view.stage_facts(self.loaded(), "validate"))
        self.assertEqual(facts["rounds"], "2")  # two validation runs, not the review round (5)
        self.assertEqual(facts["fixes"], "1")
        with self.subTest("a run of an older attempt does not count"):
            old = real_id(2, "d" * 16)
            self.action(old, "check", attempt=2, started=400, log="o\n", name="unit")
            self.assertEqual(dict(self.view.stage_facts(self.loaded(), "validate"))["rounds"], "2")

    def test_pr_review_facts_use_board_conventions(self):
        self.state({"stage": "pr-review", "attempt": 1, "pr": 12,
                    "flow": {"attempt": 1, "step": "done", "open": []}})
        facts = dict(self.view.stage_facts(self.loaded(), "pr-review"))
        self.assertEqual(facts["PR"], "#12")  # as the board's detail line without a repo link
        self.assertEqual(facts["state"], "open")
        self.assertEqual(facts["unresolved threads"], "-")  # nothing writes `threads`: unknown, not "not recorded"
        with self.subTest("merged"):
            self.state({"stage": "merged", "attempt": 1, "pr": 12, "flow": {"attempt": 1, "step": "done", "open": []}})
            self.assertEqual(dict(self.view.stage_facts(self.loaded(), "pr-review"))["state"], "merged")
        with self.subTest("no PR"):
            self.state({"stage": "implementation", "attempt": 1, "flow": {"attempt": 1, "step": "check", "open": []}})
            self.assertEqual(dict(self.view.stage_facts(self.loaded(), "pr-review"))["PR"], "-")


class FindingsTest(Case):
    def test_claimed_without_proc_is_live(self):
        aid = real_id(1, "a" * 16)
        folder = self.action(aid, "check", ended=True)
        (folder / "exit").unlink()
        self.flow("check", open_ids=[aid])
        self.assertIn("waiting for log", self.text("validate"))

    def test_spec_without_kind_falls_back_to_open_entry(self):
        aid = real_id(2, "a" * 16)
        folder = self.action(aid, "check", attempt=2)
        (self.task / ".run" / "specs" / f"{aid}.json").write_text('{"x": 1}')
        self.state({"attempt": 2, "flow": {"attempt": 2, "step": "check", "open": [{"id": aid, "kind": "check"}]}})
        a = self.view.actions(self.loaded())[0]
        self.assertEqual((a.kind, a.attempt, a.stage), ("check", 2, "validate"))

    def test_current_missing_log_beats_older_log(self):
        old, new = real_id(1, "a" * 16), real_id(2, "b" * 16)
        self.action(old, "check", attempt=1, started=100, log="OLD\n")
        self.action(new, "check", attempt=2, started=200, log=None)
        self.flow("check", attempt=2, open_ids=[new])
        self.assertEqual(self.text("validate"), "no log: action ended")
        self.assertIn("OLD", self.view.stage_log(self.loaded(), "validate", 20, follow=False))

    def test_malformed_open_id_does_not_crash(self):
        self.action(real_id(1, "a" * 16), "check", log="x\n")
        self.state({"attempt": 1, "flow": {"attempt": 1, "step": "check", "open": [{"id": []}]}})
        self.assertTrue(self.view.header(self.loaded())["error"])
        self.view.once_text(self.fdir, 1, 20)


class CliTest(Case):
    def run_cli(self, *args):
        """The real script in a child process: the CLI wiring."""
        r = subprocess.run([sys.executable, str(SCRIPT), *map(str, args)], capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout, r.stderr

    def call_cli(self, *args):
        """The script's main() in this process; its exit code and streams."""
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = load_script().main([str(a) for a in args])
            except SystemExit as e:  # argparse errors
                code = e.code
        return code, out.getvalue(), err.getvalue()

    def test_once_output_shape(self):
        self.action(real_id(1, "a" * 16), "implement", started=100, log="i1\ni2\ni3\ni4\n")
        self.action(real_id(1, "b" * 16), "check", started=200, log="c1\nc2\nc3\nc4\nc5\n")
        self.state({"stage": "implementation", "attempt": 1, "pr": 41, "flow": {"attempt": 1, "step": "review"}})
        code, out, _ = self.run_cli(self.fdir, 1, "--once", "--lines", 3)
        self.assertEqual(code, 0)
        lines = out.splitlines()
        self.assertEqual([x.split(":")[0] for x in lines[:6]], ["stage", "step", "attempt", "pr", "need", "cost"])
        self.assertEqual(lines[0], "stage: implementation")
        self.assertEqual(lines[3], "pr: #41")
        at = lines.index("== validate ==")
        self.assertEqual(lines[at + 1:at + 4], ["c3", "c4", "c5"])
        at = lines.index("== implementation ==")
        self.assertEqual(lines[at + 1:at + 4], ["i2", "i3", "i4"])

    def test_open_from_snapshot(self):
        self.state({"stage": "pr-review", "attempt": 1, "pr": 7})  # no action, no log: live data gives none
        run = self.task / ".run"
        run.mkdir(parents=True, exist_ok=True)
        (run / "page.txt").write_text("stage: pr-review\n== stored page ==\nSNAPSHOT-LINE\n")
        before = self.snapshot()
        code, out, _ = self.call_cli(self.fdir, 1, "--once")
        self.assertEqual(code, 0)
        self.assertIn("SNAPSHOT-LINE", out)
        self.assertEqual(self.snapshot(), before)  # the view writes no file
        with self.subTest("live logs win over the snapshot"):
            self.action(real_id(1, "a" * 16), "implement", log="live-line\n")
            code, out, _ = self.call_cli(self.fdir, 1, "--once")
            self.assertEqual(code, 0)
            self.assertIn("live-line", out)
            self.assertNotIn("SNAPSHOT-LINE", out)

    def test_once_unknown_task_exit1(self):
        self.state()
        with self.subTest("unknown task"):
            code, _, err = self.call_cli(self.fdir, 9, "--once")
            self.assertEqual(code, 1)
            self.assertTrue(err.strip())
        with self.subTest("partial state"):
            (self.fdir / "state.json").write_text('{"feature": "f", "tasks": ')  # raw-state-ok
            code, out, _ = self.call_cli(self.fdir, 1, "--once")
            self.assertEqual(code, 0)
            self.assertIn("stage: -", out)
        with self.subTest("unknown pin"):
            code, _, err = self.call_cli(self.fdir, 1, "--once", "--pin", "nosuch")
            self.assertEqual(code, 2)
            self.assertIn("nosuch", err)

    def test_pin_unknown_stage_exit2(self):
        script = load_script()
        err = io.StringIO()
        with contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as cm:
            script.parse_args(["fdir", "1", "--pin", "bogus"])
        self.assertEqual(cm.exception.code, 2)
        for stage in STAGE_NAMES:
            self.assertIn(stage, err.getvalue())

    def test_page_reexec_without_textual(self):
        repo = self.root / "repo"
        (repo / "bin").mkdir(parents=True)
        (repo / ".venv" / "bin").mkdir(parents=True)
        for name in ("flowy-task-view", "flowy_task_view.py"):
            shutil.copy(BIN / name, repo / "bin" / name)
        venv_python = repo / ".venv" / "bin" / "python"
        venv_python.write_text("#!/bin/sh\nexit 0\n")  # `import textual` passes in the fake venv
        venv_python.chmod(0o755)
        script = load_script(repo / "bin" / "flowy-task-view", "flowy_task_view_script_copy")
        args = types.SimpleNamespace(feature_dir=str(self.fdir), n=1, once=False, lines=20, pin=None)
        argv = [str(repo / "bin" / "flowy-task-view"), str(self.fdir), "1"]

        def call():
            try:
                return script.run_page(args)
            except SystemExit as e:
                return e.code

        env = {k: v for k, v in os.environ.items() if k != "FLOWY_TASK_VIEW_REEXEC"}
        out, err = io.StringIO(), io.StringIO()
        with patch.dict(os.environ, env, clear=True), patch.dict(sys.modules, {"textual": None}), \
                patch.object(sys, "argv", argv), patch.object(sys, "executable", "/usr/bin/python3"), \
                patch("os.execv") as execv, contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            call()
            execv.assert_called_once()
            path, new_argv = execv.call_args.args
            self.assertEqual(path, str(venv_python))
            self.assertEqual(new_argv[1:], argv)
        with patch.dict(os.environ, {**env, "FLOWY_TASK_VIEW_REEXEC": "1"}, clear=True), \
                patch.dict(sys.modules, {"textual": None}), patch.object(sys, "argv", argv), \
                patch.object(sys, "executable", "/usr/bin/python3"), patch("os.execv") as execv, \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = call()
            execv.assert_not_called()
        self.assertEqual(code, 3)
        self.assertIn("task page not available", out.getvalue() + err.getvalue())


class RealProcessTest(Case):
    """A live action is a real process: `_process_alive` follows the pid of proc.json."""
    fake_live = False

    def test_live_action_is_a_running_process_until_it_dies(self):
        self.state()
        aid = real_id(1, "a" * 16)
        folder = self.action(aid, "check", started=100, log="check line\n", ended=False)
        self.assertTrue(self.view._process_alive(folder))
        self.assertFalse(self.view._ended(folder))
        self.procs[0].kill()
        self.procs[0].wait()
        self.assertFalse(self.view._process_alive(folder))
        self.assertTrue(self.view._ended(folder))


if __name__ == "__main__":
    unittest.main()


class OpenNeedTest(Case):
    def setUp(self):
        super().setUp()
        self.script = load_script()

    def need(self, **kw):
        self.state(needs=[{"id": "n-1", "task": 1, "text": "t", **kw}])

    def test_plan_review_runs_webrev_as_an_argument_list(self):
        self.need(kind="plan-review")
        webrev = self.root / "scripts" / "webrev.py"
        with patch.object(self.script, "_review_script", return_value=webrev):
            cmd = self.script.open_need_command(self.fdir, 1, "n-1")
        import shlex
        argv = shlex.split(cmd.removeprefix("run: "))
        self.assertTrue(cmd.startswith("run: "))
        self.assertEqual(argv[:3], [str(webrev), "review", str(self.fdir / "tasks" / "1" / "0_plan.md")])
        self.assertNotIn("annotate-document", cmd)

    def test_question_gives_board_hint_with_answer_command(self):
        self.need()
        cmd = self.script.open_need_command(self.fdir, 1, "n-1")
        self.assertFalse(cmd.startswith("run: "))
        self.assertIn("answer n-1 -- <text>", cmd)
        self.assertEqual(len(cmd.split("\n")), 1)  # a plain question stays one line
        with self.subTest("visual-ok lists the images"):
            self.need(kind="visual-ok")
            png = self.task / "visual" / "r1" / "work" / "side-by-side.png"
            png.parent.mkdir(parents=True)
            png.write_bytes(b"png")
            (self.task / "visual.md").write_text(VISUAL_MD, encoding="utf-8")
            cmd = self.script.open_need_command(self.fdir, 1, "n-1")
            lines = cmd.split("\n")
            self.assertFalse(cmd.startswith("run: "))
            self.assertIn("answer n-1 -- <text>", lines[0])
            self.assertEqual(lines[1:], [
                f"work: {os.path.abspath(png)}",
                f"list: missing {os.path.abspath(self.task / 'visual/r1/list/side-by-side.png')}"])

    def test_plan_review_without_recipe_gives_hint(self):
        self.need(kind="plan-review")
        with patch.object(self.script, "_review_script", return_value=None):
            self.assertIn("flowy board", self.script.open_need_command(self.fdir, 1, "n-1"))

    def test_feature_approve_plan_goes_to_the_board(self):
        self.state(needs=[{"id": "approve-plan", "task": None, "kind": "plan-review", "text": "t"}])
        with patch.object(self.script, "_review_script", return_value=self.root / "w.py"):
            self.assertIn("flowy board", self.script.open_need_command(self.fdir, 1, "approve-plan"))

    def test_unknown_need_exits_1(self):
        self.need()
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            rc = self.script.main([str(self.fdir), "1", "--open-need=nope"])
        self.assertEqual(rc, 1)
        self.assertIn("unknown need", err.getvalue())

    def test_option_like_id_is_accepted_as_one_argument(self):
        self.need(id="-question")
        self.state(needs=[{"id": "-question", "task": 1, "text": "t"}])
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            rc = self.script.main([str(self.fdir), "1", "--open-need=-question"])
        self.assertEqual(rc, 0)
        self.assertIn("-question", out.getvalue())
