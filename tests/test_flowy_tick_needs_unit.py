"""How the tick executes the work `flowy-state needs-plan` plans for the needs `dep-<m>` and `budget`.

The rules that decide the work (`flowy_schedule.needs`) are tested in test_flowy_schedule; here `flowy-state` and the
close of a dependent are scripted, so every item, failure note and retry rule runs without a process."""
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.fakes import FakeCommandAdapter, feature_state, task_state
from tests.helpers import BIN

sys.path.insert(0, str(BIN))


def load_tick():
    loader = importlib.machinery.SourceFileLoader("flowy_tick_needs_unit_script", str(BIN / "flowy-tick"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


def done(out="ok\n"):
    return subprocess.CompletedProcess([], 0, out, "")


def failed(err="boom\n", code=1):
    return subprocess.CompletedProcess([], code, "", err)


RAISE = {"id": "dep-2", "do": "raise", "task": 2, "text": "Task 2 depends on task 1.", "options": ["drop", " ", "close"]}
DROP = {"id": "dep-2", "do": "apply", "act": "drop", "task": 2, "depends": [4, 5]}
BUDGET = {"id": "budget", "do": "apply", "act": "budget", "budget": "92"}


class TickNeedsTest(unittest.TestCase):
    def setUp(self):
        self.tick = load_tick()
        tmp = tempfile.TemporaryDirectory(prefix="flowy-tick-needs-unit-")
        self.addCleanup(tmp.cleanup)
        self.feature = Path(tmp.name)

    def apply(self, item, *results, planned=(), close=None):
        """`apply_item`; (its result, the `flowy-state` argument tuples called). `planned`: what `needs-plan` still
        holds; `close`: the answer of `close_dependent`."""
        state = FakeCommandAdapter(*results)
        with (mock.patch.object(self.tick, "state", autospec=True, side_effect=state),
              mock.patch.object(self.tick, "still_planned", autospec=True, side_effect=lambda f, i: i in planned),
              mock.patch.object(self.tick, "close_dependent", autospec=True, return_value=close) as close_dependent):
            out = self.tick.apply_item(self.feature, item)
        self.assertEqual(close_dependent.call_count, int(item.get("act") == "close" and item in planned))
        return out, [args[1:] for args, _ in state.calls]

    def test_a_raised_need_is_polled_for_the_board_with_its_usable_options(self):
        out, calls = self.apply(RAISE, done())
        self.assertEqual(out, (None, False))
        self.assertEqual(calls, [("need", "dep-2", "Task 2 depends on task 1.", "--task", "2", "--option", "drop",
                                  "--option", "close", "--reply", "board", "--poll")])
        with self.subTest("asking again closes the old need first and notes why"):
            again = {**RAISE, "do": "again", "note": "dep-2:\nthe answer 'x' is not an option"}
            out, calls = self.apply(again, done(), done(), done())
            self.assertEqual(out, (None, False))
            self.assertEqual([c[0] for c in calls], ["done", "task", "need"])
            self.assertEqual(calls[1], ("task", "2", "note=dep-2: the answer 'x' is not an option"))
        with self.subTest("a need that cannot be closed is not raised again"):
            out, calls = self.apply({**RAISE, "do": "again"}, failed("locked\n"))
            self.assertEqual((out, [c[0] for c in calls]), (("locked", False), ["done"]))
        with self.subTest("a failed raise is its problem"):
            self.assertEqual(self.apply(RAISE, failed("", 2))[0], ("exit 2", False))
        with self.subTest("the tick has no asker session"):
            with mock.patch.dict("os.environ", {"AGTERM_SESSION_ID": "s1", "AGTERM_PANE_ID": "p1", "KEEP": "1"}):
                env = self.tick.tick_env()
            self.assertEqual((env.get("KEEP"), "AGTERM_SESSION_ID" in env, "AGTERM_PANE_ID" in env), ("1", False, False))

    def test_an_item_that_is_no_longer_planned_is_left_for_the_next_pass(self):
        for item in (DROP, BUDGET):  # a close is guarded by the hash of its dry run instead
            with self.subTest(item["act"]):
                out, calls = self.apply(item)
                self.assertEqual((out[0].split(";")[0], out[1], calls),
                                 ("the state changed since the plan was read", False, []))

    def test_drop_keeps_the_other_dependencies_and_notes_a_failure(self):
        out, calls = self.apply(DROP, done(), done(), planned=[DROP])
        self.assertEqual((out, calls), ((None, True), [("task", "2", "depends=4,5"), ("done", "dep-2")]))
        with self.subTest("the last dependency leaves an empty list"):
            last = {**DROP, "depends": []}
            self.assertEqual(self.apply(last, done(), done(), planned=[last])[1][0], ("task", "2", "depends="))
        with self.subTest("a failed write notes the task and keeps the need open"):
            out, calls = self.apply(DROP, failed("locked\n"), done(), planned=[DROP])
            self.assertEqual(out, ("locked", False))
            self.assertEqual(calls, [("task", "2", "depends=4,5"),
                                     ("task", "2", "note=drop dependency failed: locked")])
        with self.subTest("a need that stays open after the write notes the task"):
            out, calls = self.apply(DROP, done(), failed("gone\n"), done(), planned=[DROP])
            self.assertEqual((out, calls[-1]), (("gone", False), ("task", "2", "note=drop dependency failed: gone")))

    def test_close_closes_the_dependent_then_the_need(self):
        item = {"id": "dep-2", "do": "apply", "act": "close", "task": 2}
        out, calls = self.apply(item, done(), planned=[item], close=None)
        self.assertEqual((out, calls), ((None, True), [("done", "dep-2")]))
        with self.subTest("a failed close keeps the answer and notes the task"):
            out, calls = self.apply(item, done(), planned=[item], close="gh failed")
            self.assertEqual((out, calls), (("gh failed", False), [("task", "2", "note=close failed: gh failed")]))

    def test_a_budget_answer_sets_the_budget_then_closes_the_need(self):
        out, calls = self.apply(BUDGET, done(), done(), planned=[BUDGET])
        self.assertEqual((out, calls), ((None, True), [("init", "--budget", "92"), ("done", "budget")]))
        with self.subTest("a budget that is not set keeps the need"):
            out, calls = self.apply(BUDGET, failed("bad\n"), planned=[BUDGET])
            self.assertEqual((out, calls), (("bad", False), [("init", "--budget", "92")]))

    def test_close_and_unknown_work(self):
        self.assertEqual(self.apply({"id": "budget", "do": "close"}, done()),
                         ((None, False), [("done", "budget")]))
        self.assertEqual(self.apply({"id": "budget", "do": "close"}, failed("x\n"))[0], ("x", False))
        item = {"id": "x", "do": "apply", "act": "wipe"}
        self.assertEqual(self.apply(item)[0], (f"unknown work {item!r}", False))

    def close(self, *results, **kw):
        runs = FakeCommandAdapter(*results)
        with mock.patch.object(self.tick.subprocess, "run", autospec=True, side_effect=runs):
            return self.tick.close_dependent(self.feature, 2, **kw), [a[0][2:] for a, _ in runs.calls]

    def test_a_dependent_is_closed_with_the_hash_of_its_dry_run(self):
        dry = done("would close PR 4\nexpect abc123\n")
        out, calls = self.close(dry, done())
        self.assertEqual((out, calls), (None, [["close", "--task", "2", "--dry-run"],
                                               ["close", "--task", "2", "--expect", "abc123"]]))
        cases = (
            ("dry run fails", [failed("no PR\n")], "no PR", 1),
            ("dry run has no hash", [done("nothing\n")], "nothing", 1),
            ("dry run is silent", [subprocess.CompletedProcess([], 3, "", "")], "dry run: exit 3", 1),
            ("close fails", [dry, failed("gh down\n")], "gh down", 2),
            ("close fails silently", [dry, subprocess.CompletedProcess([], 4, "", "")], "exit 4", 2),
            ("timeout", [subprocess.TimeoutExpired("x", 60)], f"timed out after {self.tick.CLOSE_TIMEOUT} s", 1),
            ("cannot run", [OSError("no such file")], "no such file", 1),
        )
        for name, results, problem, runs in cases:
            with self.subTest(name):
                out, calls = self.close(*results)
                self.assertEqual((out, len(calls)), (problem, runs))

    def test_a_failed_item_is_logged_and_never_stops_the_pass(self):
        tick, log = self.tick, []
        items = [{"id": "a", "do": "close"}, {"do": "close"}, ["bad"], {"id": "b", "do": "close"}]

        def apply_item(fdir, item):
            if item == ["bad"]:
                raise TypeError("not a dict")
            return ("locked", False) if item["id"] == "a" else (None, True)

        with (mock.patch.object(tick, "state", autospec=True, return_value=done(json.dumps(items))),
              mock.patch.object(tick, "apply_item", autospec=True, side_effect=apply_item),
              mock.patch.object(tick, "feature_log", autospec=True, side_effect=lambda f, t: log.append(t))):
            self.assertTrue(tick.apply_needs(self.feature))
        self.assertEqual(log, ["need a: close: locked",
                               "needs-plan: unreadable item {'do': 'close'}: 'id'",
                               "needs-plan: unreadable item ['bad']: not a dict"])

    def test_an_unreadable_plan_is_logged_and_applies_nothing(self):
        tick = self.tick
        cases = (
            ("config refusal", failed("bad engine\n", 1), "needs-plan: bad engine", True),
            ("lock busy", failed("lock busy\n", 2), "needs-plan: lock busy", False),
            ("silent failure", failed("", 3), "needs-plan: exit 3", False),
            ("not json", done("{"), "needs-plan: ", False),
            ("not a list", done("{}"), "needs-plan: not a list", False),
        )
        for name, result, line, config_failure in cases:
            with self.subTest(name):
                log, before = [], len(tick.CONFIG_FAILURES)
                with (mock.patch.object(tick, "state", autospec=True, return_value=result),
                      mock.patch.object(tick, "feature_log", autospec=True, side_effect=lambda f, t: log.append(t)),
                      mock.patch.object(tick, "apply_item", autospec=True) as apply_item):
                    self.assertFalse(tick.apply_needs(self.feature))
                apply_item.assert_not_called()
                self.assertTrue(log and log[0].startswith(line), log)
                self.assertEqual(len(tick.CONFIG_FAILURES) - before, int(config_failure))
                del tick.CONFIG_FAILURES[before:]


class TickQuestionTest(unittest.TestCase):
    """`ask`: the need `tq-<n>-<k>` of a flow that waits for the developer, and the answer that continues it."""
    ACTION = "t3-a1-ask"

    def setUp(self):
        self.tick = load_tick()
        tmp = tempfile.TemporaryDirectory(prefix="flowy-tick-ask-unit-")
        self.addCleanup(tmp.cleanup)
        self.feature = Path(tmp.name) / "demo"
        self.feature.mkdir()

    def waiting(self, stage="implementation", step="waiting", attempt=1, **extra):
        task = task_state(3, stage=stage, attempt=attempt, runner="tick", step=step)
        task["flow"]["attempt"] = attempt
        task["flow"]["continuation"] = {"id": self.ACTION}
        return {**task, **extra}

    def need(self, k=1, **fields):
        return {"id": f"tq-3-{k}", "text": "task 3: question: which one?", "task": "3", **fields}

    def ask(self, task, needs=(), events=(), results=()):
        """`ask` for task 3; (its result, the `flowy-state` argument tuples, the printed lines)."""
        (self.feature / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
        current = feature_state({"3": task}, needs=list(needs))
        state, out = FakeCommandAdapter(*results), io.StringIO()
        with (mock.patch.object(self.tick, "read_state", autospec=True, return_value=current),
              mock.patch.object(self.tick, "state", autospec=True, side_effect=state),
              contextlib.redirect_stdout(out)):
            result = self.tick.ask(self.feature, "3")
        return result, [args[1:] for args, _ in state.calls], out.getvalue().splitlines()

    def question(self, k=1, **data):
        return {"id": f"q{k}", "task": "3", "attempt": 1, "action": self.ACTION, "type": "question",
                "data": {"text": "which one?", **data}}

    def test_a_waiting_flow_raises_one_polled_need_with_the_question(self):
        result, calls, out = self.ask(self.waiting(), events=[self.question(options=["A", "B", 7])],
                                      results=[done()])
        self.assertEqual((result, out), (False, ["flowy-tick: need tq-3-1: task 3: question: which one?"]))
        self.assertEqual(calls, [("need", "tq-3-1", "task 3: question: which one?", "--task", "3", "--reply",
                                  "board", "--poll", "--kind", "question", "--option", "A", "--option", "B")])
        options = ["Approve", "Request changes", "Accept as is"]
        for asked, kind in (("visual-ok", "visual-ok"), ("step-failed", "question")):
            with self.subTest(f"the flow's question {asked} gives the need kind {kind}"):
                task = self.waiting()
                task["flow"]["question"] = asked
                event = self.question(kind="visual-ok", text="sign off", options=options)
                _, calls, _ = self.ask(task, events=[event], results=[done()])
                flags = calls[0][calls[0].index("--poll"):]
                want = ["--poll", "--kind", kind] + [x for o in options for x in ("--option", o)]
                self.assertEqual(list(flags), want)
                self.assertEqual(calls[0][calls[0].index("--kind") + 1], kind)
        with self.subTest("the next question gets the next number, after each recorded answer"):
            answered = {"id": "a1", "task": "3", "type": "answered", "action": "x", "data": {"answer": "A"}}
            _, calls, _ = self.ask(self.waiting(), events=[answered, self.question(2, text="and then?")],
                                   results=[done()])
            self.assertEqual(calls[0][:3], ("need", "tq-3-2", "task 3: question: and then?"))
        with self.subTest("a need that cannot be raised is an error"):
            with self.assertRaisesRegex(self.tick.TickError, "task 3: boom"):
                self.ask(self.waiting(), events=[self.question()], results=[failed()])

    def test_an_unanswered_need_is_shown_and_launches_nothing(self):
        result, calls, out = self.ask(self.waiting(), needs=[self.need()], events=[self.question()])
        self.assertEqual((result, calls, out), (False, [], ["flowy-tick: need tq-3-1: task 3: question: which one?"]))

    def test_an_answer_is_recorded_once_as_one_line_event(self):
        need = self.need(answer="use\x00 A\n and  B")
        result, calls, out = self.ask(self.waiting(), needs=[need], events=[self.question()], results=[done()])
        (call,) = calls
        self.assertEqual((result, call[:3]), (True, ("event", "--done", "tq-3-1")))
        sent = json.loads(call[3])
        self.assertEqual((sent["type"], sent["task"], sent["attempt"], sent["action"], sent["data"]),
                         ("answered", "3", 1, self.ACTION, {"answer": "use A and B"}))
        self.assertEqual(sent["id"], self.tick.flowy_events.action_event_id("3", 1, self.ACTION, "answered"))
        with self.subTest("an answer over the limit is not recorded and says why"):
            long = "x" * (self.tick.flowy_events.MAX_TEXT + 1)
            result, calls, out = self.ask(self.waiting(), needs=[self.need(answer=long)], events=[self.question()])
            self.assertEqual((result, calls), (False, []))
            self.assertIn(f"over {self.tick.flowy_events.MAX_TEXT} characters", out[0])
        with self.subTest("an answer that flowy-state refuses stops the pass for the task"):
            with self.assertRaisesRegex(self.tick.TickError, "credential"):
                self.ask(self.waiting(), needs=[need], events=[self.question()], results=[failed("credential\n")])

    def test_needs_nobody_waits_for_are_closed(self):
        old, new = self.need(1), self.need(2)
        answered = {"id": "a1", "task": "3", "type": "answered", "action": "x", "data": {"answer": "A"}}
        cases = (
            ("merged", self.waiting("merged"), [old], []),
            ("released", self.waiting("released"), [old], []),
            ("closed", self.waiting("closed"), [old], []),
            ("an old attempt", {**self.waiting(), "attempt": 9}, [old], []),
            ("the flow stopped", self.waiting(step="blocked"), [old], []),
            ("no flow", {"stage": "todo", "attempt": 0}, [old], []),
            ("the answer is recorded, as after a tick killed before `done`", self.waiting(), [old, new],
             [answered]),
        )
        for name, task, needs, events in cases:
            with self.subTest(name):
                result, calls, _ = self.ask(task, needs=needs, events=events, results=[done()] * 2)
                closed = [c[1] for c in calls if c[0] == "done"]
                self.assertEqual((result, closed), (False, ["tq-3-1"]), calls)
        with self.subTest("another task's need is left alone"):
            other = {"id": "tq-4-1", "text": "x"}
            self.assertEqual(self.ask(self.waiting("closed"), needs=[other])[1], [])


if __name__ == "__main__":
    unittest.main()
