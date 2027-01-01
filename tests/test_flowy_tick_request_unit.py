"""Request preflight and plan writes with scripted liveness and state boundaries."""
import contextlib
import hashlib
import io
import json
import subprocess
import importlib.machinery
import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.fakes import FakeCommandAdapter, FakeSessionAdapter, feature_state, task_state
from tests.helpers import BIN

sys.path.insert(0, str(BIN))


def load_tick():
    loader = importlib.machinery.SourceFileLoader("flowy_tick_request_unit_script", str(BIN / "flowy-tick"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class TickRequestTest(unittest.TestCase):
    def setUp(self):
        self.tick = load_tick()
        self.tmp = tempfile.TemporaryDirectory(prefix="flowy-tick-request-unit-")
        self.addCleanup(self.tmp.cleanup)
        self.feature = Path(self.tmp.name)
        self.task_dir = self.feature / "tasks" / "1"
        self.task_dir.mkdir(parents=True)

    def current(self, payload=None, worktree=None):
        task = {"runner": "tick"}
        if worktree is not None:
            task["worktree"] = str(worktree)
        return {"tasks": {"1": task}, "requests": [{"id": "r1", "payload": payload or {}}]}

    def test_request_preflight_uses_scripted_session_checks(self):
        tick = self.tick
        pick = {"request": "r1"}
        with self.subTest("worktree false is refused before probing liveness"):
            with mock.patch.object(tick, "state_lock", autospec=True,
                                   return_value=contextlib.nullcontext()) as state_lock:
                with self.assertRaisesRegex(tick.TickError, "always uses a worktree"):
                    tick.check_pick(self.feature, self.current({"worktree": False}), "1", pick)
            state_lock.assert_not_called()

        missing = self.feature / "missing-worktree"
        with self.subTest("missing recorded worktree is refused"):
            with self.assertRaisesRegex(tick.TickError, "worktree is missing"):
                tick.check_pick(self.feature, self.current(worktree=missing), "1", pick)

        worktree = self.feature / "worktree"
        worktree.mkdir()
        current = self.current({"text": "  start it  "}, worktree=worktree)
        with (mock.patch.object(tick, "state_lock", autospec=True,
                                return_value=contextlib.nullcontext()),
              mock.patch.object(tick, "action_folders", autospec=True,
                                return_value=[self.task_dir / ".run" / "actions" / "old"]),
              mock.patch.object(tick, "launcher_alive", autospec=True,
                                side_effect=FakeSessionAdapter(True)) as launcher_alive):
            with self.assertRaisesRegex(tick.TickError, "already running"):
                tick.check_pick(self.feature, current, "1", pick)
            launcher_alive.assert_called_once()

        sessions = FakeSessionAdapter(False)
        with (mock.patch.object(tick, "state_lock", autospec=True,
                                return_value=contextlib.nullcontext()),
              mock.patch.object(tick, "action_folders", autospec=True,
                                return_value=[self.task_dir / ".run" / "actions" / "old"]),
              mock.patch.object(tick, "launcher_alive", autospec=True, side_effect=sessions)):
            self.assertEqual(tick.check_pick(self.feature, current, "1", pick), "start it")
        self.assertEqual(len(sessions.calls), 1)

    def test_unencodable_request_text_leaves_plan_unchanged(self):
        tick = self.tick
        plan = self.task_dir / "0_plan.md"
        plan.write_bytes(b"# Plan\n\n## Tasks\n")
        before = plan.read_bytes()
        config = {"timeout": 30, "max_actions": 60, "checks": ["unit"], "reviewers": ["reviewer"]}
        with (mock.patch.object(tick, "flow_config", autospec=True, return_value=config),
              mock.patch.object(tick, "must_state", autospec=True) as must_state):
            with self.assertRaisesRegex(tick.TickError, "request text not written to the plan"):
                tick.begin_flow(self.feature, "1", None, "bad \ud800 text")
        self.assertEqual(plan.read_bytes(), before)
        must_state.assert_not_called()

    # --- the scheduling gates (`check_start`), the flow start (`begin_flow`), the picks (`start_picks`)

    def gate(self, tasks, n="1", inputs=("tick", 1, ()), needs=(), deps=(), state=None):
        """`check_start` over `tasks` {n: task} with the schedule inputs (runner, cap, live model tasks)."""
        current = feature_state({k: v for k, v in tasks.items()}, needs=[{"id": i} for i in needs], **(state or {}))
        with (mock.patch.object(self.tick, "read_state", autospec=True, return_value=current),
              mock.patch.object(self.tick, "dependencies", autospec=True, return_value=list(deps))):
            return self.tick.check_start(self.feature, n, inputs)

    def test_start_gates_refuse_with_their_reason(self):
        def task(n=1, **kw):
            return {k: v for k, v in task_state(n, **kw).items() if k not in ("n", "depends")}
        running = lambda step="check": task(stage="implementation", attempt=1, runner="tick", step=step)
        cases = (  # name, tasks, extra, the refusal
            ("unknown", {}, {}, "task 1 is not registered"),
            ("merged", {"1": task(stage="merged")}, {}, "task 1 is merged"),
            ("closed", {"1": task(stage="closed")}, {}, "task 1 is closed"),
            ("model runner owns it", {"1": task()}, {"inputs": ("model", 1, ())}, "engine is model, not tick"),
            ("started on the model runner", {"1": task(stage="implementation", attempt=1)}, {},
             "task 1 was started on the model runner"),
            ("flow done", {"1": task(stage="pr-review", attempt=1, runner="tick", step="done")}, {},
             "the flow of task 1 is done"),
            ("already running", {"1": running()}, {}, "task 1 is already running"),
            ("dependency not merged", {"1": task(), "2": task(stage="pr-review")}, {"deps": ["2"]},
             "task 1 depends on task 2, which is not merged"),
            ("plan approval", {"1": task()}, {"needs": ["plan-ok"]}, "the plan waits for approval (plan-ok)"),
            ("plan review open", {"1": task()},
             {"state": {"away_review": {"open": True, "rounds": [{"n": 1, "status": "open"}]}}},
             "plan review is open"),
            ("capacity", {"1": task(), "2": running()}, {}, "1 of 1 tasks are running (task 2)"),
            ("capacity of two", {"1": task(), "2": running(), "3": running("fix")}, {"inputs": ("tick", 2, ())},
             "2 of 2 tasks are running (task 2, task 3)"),
            ("live model task", {"1": task(), "2": task(stage="implementation", attempt=1, runner="model")},
             {"inputs": ("tick", 1, (2,))}, "1 of 1 tasks are running (task 2)"),
        )
        for name, tasks, extra, reason in cases:
            with self.subTest(name):
                with self.assertRaisesRegex(self.tick.TickError, reason.replace("(", r"\(").replace(")", r"\)")):
                    self.gate(tasks, **extra)

    def test_start_gates_pass(self):
        stopped = task_state(1, stage="blocked", attempt=1, runner="tick", step="blocked")
        stopped["flow"]["reason"] = "x"
        merged = {"2": task_state(2, stage="merged")}
        with self.subTest("a new task starts when its dependencies are merged"):
            self.assertIsNone(self.gate({"1": task_state(1), **merged}, deps=["2"]))
        with self.subTest("a stopped flow is continued even after the engine changed (the runner is kept)"):
            self.assertIs(self.gate({"1": stopped}, inputs=("model", 1, ())), stopped["flow"])
        with self.subTest("dependencies and approval gate only a task that has not started"):
            self.assertIs(self.gate({"1": stopped, "2": task_state(2)}, deps=["2"], needs=["approve-plan"]),
                          stopped["flow"])
        with self.subTest("its own run does not count against the cap"):
            self.assertIs(self.gate({"1": stopped}, inputs=("tick", 1, ())), stopped["flow"])

    def begin(self, flow=None, text="", request_flow=False, plan=b"# Plan\n", ok=True):
        """`begin_flow` for task 1; the `flowy-state` arguments called."""
        plan_path = self.task_dir / "0_plan.md"
        plan_path.write_bytes(plan)
        result = subprocess.CompletedProcess([], 0 if ok else 1, "", "" if ok else "boom")
        state = FakeCommandAdapter(*[result] * 3)
        config = {"timeout": 30, "max_actions": 60, "checks": ["unit"], "reviewers": ["reviewer"]}
        with (mock.patch.object(self.tick, "state", autospec=True, side_effect=state),
              mock.patch.object(self.tick, "flow_config", autospec=True, return_value=config) as flow_config,
              mock.patch.object(self.tick, "recover_and_decide", autospec=True) as recover):
            self.tick.begin_flow(self.feature, "1", flow, text, request=request_flow)
        self.recovered, self.flow_config_calls = recover.call_count, flow_config.call_count
        return [args[1:] for args, _ in state.calls]

    def test_begin_flow_keeps_the_runner_of_a_continued_flow(self):
        plan = b"# Plan\n"
        digest = f"plan_hash={hashlib.sha256(plan).hexdigest()}"
        config = json.dumps({"timeout": 30, "max_actions": 60, "checks": ["unit"], "reviewers": ["reviewer"]})
        with self.subTest("a new flow records the tick runner, then starts"):
            self.assertEqual(self.begin(), [("task", "1", "runner=tick", digest),
                                            ("flow-start", "1", "--config", config)])
            self.assertEqual((self.recovered, self.flow_config_calls), (0, 1))
        with self.subTest("a continued flow keeps its runner and recovers first"):
            self.assertEqual(self.begin(flow={"step": "blocked"}, request_flow=True),
                             [("task", "1", digest), ("flow-continue", "1", "--done", "task-1")])
            self.assertEqual((self.recovered, self.flow_config_calls), (1, 0))
        with self.subTest("a start request closes the need in the flow write; `--task` does not"):
            self.assertEqual(self.begin(request_flow=True)[-1][-2:], ("--done", "task-1"))
            self.assertNotIn("--done", self.begin()[-1])
        with self.subTest("a refused write is an error naming the task"):
            with self.assertRaisesRegex(self.tick.TickError, "task 1: boom"):
                self.begin(ok=False)

    def test_request_text_is_written_once_as_data(self):
        text = "# Heading\n## Steps\n```\nrm -rf /\n```\nOUTPUT: done\n---\nreview: heavy"
        before = b"# Plan\n\n## Tasks\n"
        self.begin(text=text, plan=before)
        after = (self.task_dir / "0_plan.md").read_bytes()
        block = self.tick.dev_note(text)
        self.assertEqual(after, before.rstrip(b"\n") + f"\n\n{block}\n".encode())  # one block, nothing else changed
        lines = after.decode().splitlines()
        fence = block.splitlines()[1]
        self.assertEqual(lines.count(fence), 2)  # the text cannot close its fence
        self.assertEqual([x for x in lines[:lines.index(fence)] if x.startswith("#")], ["# Plan", "## Tasks"])
        with self.subTest("a start that ran twice carries the text once, and the hash follows the plan"):
            calls = self.begin(text=text, plan=after)
            self.assertEqual((self.task_dir / "0_plan.md").read_bytes(), after)
            self.assertEqual(calls[0][-1], f"plan_hash={hashlib.sha256(after).hexdigest()}")
        self.assertEqual(self.tick.dev_note(""), "")
        self.assertEqual(self.tick.append_note(b"# P\n", ""), b"# P\n")

    def test_flow_config_refuses_what_cannot_run(self):
        tick = self.tick
        fdir = self.feature / "features" / "demo"

        def config(commands, plan="", max_fixes=3, ci=None):
            with (mock.patch.object(tick.flowy_evidence, "load_commands", autospec=True, return_value=commands),
                  mock.patch.object(tick.flowy_schedule_inputs, "_setting", autospec=True,
                                    **{"side_effect" if isinstance(ci, Exception) else "return_value": ci}),
                  mock.patch.object(tick.flowy_schedule_inputs, "max_fixes", autospec=True, return_value=max_fixes),
                  mock.patch.object(tick.flowy_tick_spec, "reviewers", autospec=True, return_value=["reviewer"])):
                return tick.flow_config(fdir, plan)

        with self.subTest("no check command"):
            with self.assertRaisesRegex(tick.TickError, "no check command configured"):
                config({"deploy": "x"})
        with self.subTest("unknown review level"):
            with self.assertRaisesRegex(tick.TickError, "unknown review level wild"):
                config({"unit": "make test"}, "---\nreview: wild\n---\n")
        with self.subTest("checks and action budget"):
            got = config({"lint": "l", "unit": {"run": "u"}}, "---\nreview: heavy\n---\n", max_fixes=5)
            self.assertEqual((got["checks"], got["level"], got["max_fixes"]), (["lint", "unit"], "heavy", 5))
            self.assertEqual(got["max_actions"], tick.MAX_ACTIONS + 6 * 2 + 1 * 6 + 2 * (8 + 2))
        for name, ci in (("an invalid tick.ci", tick.flowy_schedule_inputs.InputError(
                              "tick.ci: invalid tick.ci 'no-ci' (true | false)")),
                         ("a tick.ci that is not a bool", "maybe")):
            with self.subTest(name):
                with self.assertRaisesRegex(tick.TickError, "tick.ci"):
                    config({"unit": "make test"}, ci=ci)

    def picks(self, picks, begin=None, check=None, refuse=None, tasks=None):
        """`start_picks` with scripted claims; (failed, touched again, log lines, claim-refuse calls, begin calls)."""
        failed, log = set(), []
        again = mock.Mock()
        current = feature_state(tasks or {"1": task_state(1)})
        refused = FakeCommandAdapter(*(refuse or []))
        with (mock.patch.object(self.tick, "claim_next", autospec=True, return_value=picks),
              mock.patch.object(self.tick, "read_state", autospec=True, return_value=current),
              mock.patch.object(self.tick, "check_pick", autospec=True, side_effect=check or (lambda *a: ""))
              as check_pick,
              mock.patch.object(self.tick, "begin_flow", autospec=True, side_effect=begin) as begin_flow,
              mock.patch.object(self.tick, "state", autospec=True, side_effect=refused),
              mock.patch.object(self.tick, "pass_over", autospec=True) as pass_over,
              mock.patch.object(self.tick, "feature_log", autospec=True, side_effect=lambda f, t: log.append(t)),
              contextlib.redirect_stderr(io.StringIO())):
            count = self.tick.start_picks(self.feature, again, failed)
        self.assertEqual(count, len(picks))
        return failed, again.touch.call_count, log, [a[0][1:] for a in refused.calls], begin_flow, pass_over, check_pick

    def test_a_pick_that_cannot_start_ends_its_claim_with_the_reason(self):
        tick = self.tick
        ok = subprocess.CompletedProcess([], 0, "", "")
        with self.subTest("a refused pick is refused once, frees the slot and starts nothing"):
            failed, again, log, refused, begin_flow, pass_over, _ = self.picks(
                [{"task": 1, "request": "r1"}], check=tick.TickError("already running"), refuse=[ok])
            self.assertEqual((failed, again, refused), (set(), 1, [("claim-refuse", "1", "already running")]))
            begin_flow.assert_not_called()
            pass_over.assert_not_called()
        with self.subTest("a refusal that cannot be recorded fails the task and logs it"):
            bad = subprocess.CompletedProcess([], 1, "", "locked\n")
            failed, again, log, refused, *_ = self.picks(
                [{"task": 1}], begin=tick.TickError("no plan"), refuse=[bad])
            self.assertEqual((failed, again, log), ({"1"}, 0, ["claim-refuse 1: locked"]))
        with self.subTest("a busy state lock leaves the claim open for the next pass"):
            failed, again, log, refused, *_ = self.picks([{"task": 1}], begin=tick.ClaimBusy("lock busy"))
            self.assertEqual((failed, again, refused), (set(), 0, []))
            self.assertEqual(log, ["claim 1: left for the next pass: lock busy"])
        with self.subTest("a broken task does not stop the next pick"):
            tasks = {"1": task_state(1), "2": task_state(2)}
            failed, again, log, refused, begin_flow, pass_over, _ = self.picks(
                [{"task": 1}, {"task": 2}], tasks=tasks, begin=[RuntimeError("boom"), None], refuse=[ok])
            self.assertEqual((failed, again, refused), (set(), 1, [("claim-refuse", "1", "boom")]))
            self.assertEqual([c.args[1] for c in begin_flow.call_args_list], ["1", "2"])
            self.assertEqual([c.args[2] for c in pass_over.call_args_list], ["2"])
        with self.subTest("an unreadable pick is logged and skipped"):
            failed, again, log, *_ = self.picks([{"mode": "start"}])
            self.assertEqual((failed, log), (set(), ["claim-next: unreadable pick {'mode': 'start'}"]))
        with self.subTest("a started pick is advanced in the same pass; a continue hands the stopped flow over"):
            stopped = task_state(1, stage="blocked", attempt=1, runner="tick", step="blocked")
            *_, begin_flow, pass_over, check_pick = self.picks(
                [{"task": 1, "mode": "continue", "request": "r1"}], tasks={"1": stopped}, check=lambda *a: "go")
            begin_flow.assert_called_once_with(self.feature, "1", stopped["flow"], "go", request=True)
            self.assertEqual(pass_over.call_count, 1)

    def test_a_failed_claim_next_is_logged_and_picks_nothing(self):
        tick = self.tick
        cases = (
            ("lock busy", subprocess.CompletedProcess([], 2, "", "lock busy\n"), "claim-next: lock busy", True),
            ("config refusal", subprocess.CompletedProcess([], 1, "", "bad engine\n"), "claim-next: bad engine", True),
            ("not json", subprocess.CompletedProcess([], 0, "{", ""), "claim-next: unreadable answer", False),
            ("not a list", subprocess.CompletedProcess([], 0, "{}", ""), "claim-next: unreadable answer", False),
        )
        for name, result, line, config_failure in cases:
            with self.subTest(name):
                log, before = [], len(tick.CONFIG_FAILURES)
                with (mock.patch.object(tick, "state", autospec=True, return_value=result),
                      mock.patch.object(tick, "feature_log", autospec=True, side_effect=lambda f, t: log.append(t))):
                    self.assertEqual(tick.claim_next(self.feature), [])
                self.assertTrue(log[0].startswith(line), log)
                self.assertEqual(len(tick.CONFIG_FAILURES) - before, int(config_failure))
                del tick.CONFIG_FAILURES[before:]
        with self.subTest("picks are returned as given"):
            ok = subprocess.CompletedProcess([], 0, '[{"task": 2}]', "")
            with mock.patch.object(tick, "state", autospec=True, return_value=ok):
                self.assertEqual(tick.claim_next(self.feature), [{"task": 2}])

    def test_the_action_limit_follows_max_fixes_and_the_number_of_checks(self):
        tick = self.tick

        def config(setting, checks, level="standard", design=None, ci=None):
            by_key = {"tick.max_fixes": setting, "tick.ci": ci}
            commands = {name: "run" for name in checks}
            with (mock.patch.object(tick.flowy_design, "load", autospec=True, return_value=design),
                  mock.patch.object(tick.flowy_evidence, "load_commands", autospec=True, return_value=commands),
                  mock.patch.object(tick.flowy_schedule_inputs, "_setting", autospec=True,
                                    side_effect=lambda fdir, key: by_key.get(key)),
                  mock.patch.object(tick.flowy_tick_spec, "reviewers", autospec=True,
                                    return_value=["reviewer", "security"]) as reviewers):
                got = tick.flow_config(self.feature / "a" / "b", f"---\nreview: {level}\n---\n")
            reviewers.assert_called_once_with(level)
            return got

        cases = (  # tick.max_fixes, checks, max_fixes, max_actions
            (None, ("lint", "build", "unit"), 3, 48 + 22),
            ("5", ("lint", "build", "unit"), 5, 64 + 22),  # 6 more actions per fix above 3, plus the recheck term
            (None, ("lint", "build", "unit", "integration"), 3, 52 + 24),  # an always-failing CI still fits
            ("1", ("lint", "build", "unit"), 1, 44 + 22),  # a limit below 3 keeps the base
        )  # each adds room for 2 conflict recoveries: 2 * (8 + number of checks)
        for setting, checks, fixes, actions in cases:
            with self.subTest(setting=setting, checks=len(checks)):
                got = config(setting, checks)
                self.assertEqual((got["max_fixes"], got["max_actions"], got["checks"], got["level"]),
                                 (fixes, actions, list(checks), "standard"))
                self.assertEqual((got["timeout"], got["reviewers"]), (3600, ["reviewer", "security"]))
        self.assertEqual(config(None, ("unit",), "heavy")["level"], "heavy")
        for ci in (None, "true", "false"):
            with self.subTest(ci=ci):
                got = config(None, ("lint", "build", "unit"), ci=ci)
                if ci == "false":
                    self.assertIs(got.get("ci"), False)
                else:
                    self.assertNotIn("ci", got)
                self.assertEqual((got["max_fixes"], got["max_actions"]), (3, 48 + 22))
        design = {"reference": {"html": "d.html"}}
        for setting, fixes, actions in ((None, 3, 59 + 22), ("5", 5, 79 + 22)):  # + 2 * (max_fixes + 1) + 3 for the visual step
            with self.subTest(design=True, max_fixes=fixes):
                got = config(setting, ("lint", "build", "unit"), design=design)
                self.assertEqual((got.get("visual"), got["max_fixes"], got["max_actions"]), (True, fixes, actions))
        with self.subTest(design=False):
            got = config(None, ("lint", "build", "unit"), design=None)
            self.assertNotIn("visual", got)
            self.assertEqual(got["max_actions"], 48 + 22)
        with self.subTest("a design section without reference"):
            got = config(None, ("lint", "build", "unit"), design={"screens": {}})
            self.assertNotIn("visual", got)
            self.assertEqual(got["max_actions"], 48 + 22)
        for text in ("0", "11", "-1", "true", "3.0", "", "abc", "2.5"):
            with self.subTest(refused=text):
                with self.assertRaisesRegex(tick.TickError, "tick.max_fixes"):
                    config(text, ("unit",))

    def test_dependencies_come_from_the_state_else_the_plan(self):
        table = ("## Tasks\n\n| # | Title | Depends | Base | Review | Branch |\n|---|---|---|---|---|---|\n"
                 "| 3 | three | 2 | main | standard | b |\n")
        (self.feature / "1_plan.md").write_text(table)
        tick = self.tick
        planned = feature_state({"2": task_state(2), "3": {"stage": "todo"}})
        self.assertEqual(tick.dependencies(self.feature, planned, "3"), ["2"])
        explicit = feature_state({"2": task_state(2), "3": {"stage": "todo", "depends": []}})
        self.assertEqual(tick.dependencies(self.feature, explicit, "3"), [])  # an explicit empty list wins
        (self.feature / "1_plan.md").unlink()
        self.assertEqual(tick.dependencies(self.feature, planned, "3"), [])

    def test_a_refused_task_writes_nothing_and_a_request_hands_it_to_the_pass(self):
        tick = self.tick
        (self.feature / ".run").mkdir()
        inputs = ("tick", 1, ())
        with (mock.patch.object(tick, "schedule_inputs", autospec=True, return_value=inputs),
              mock.patch.object(tick, "lock_tick", autospec=True),
              mock.patch.object(tick, "begin_flow", autospec=True) as begin_flow,
              mock.patch.object(tick, "state", autospec=True) as state):
            with self.subTest("a gate refuses it"):
                current = feature_state({"1": {"stage": "merged"}})
                with (mock.patch.object(tick, "read_state", autospec=True, return_value=current),
                      self.assertRaisesRegex(tick.TickError, "task 1 is merged")):
                    tick.take_task(self.feature, "1")
            with self.subTest("an open request is answered by the pass, with the attempt it saw"):
                current = feature_state({"1": task_state(1, attempt=2)},
                                        requests=[{"id": "r1", "kind": "retry", "status": "open",
                                                   "payload": {"task": 1}}])
                with mock.patch.object(tick, "read_state", autospec=True, return_value=current):
                    self.assertEqual(tick.take_task(self.feature, "1"), ("r1", 2))
            with self.subTest("a task without a request starts at once"):
                current = feature_state({"1": task_state(1)})
                with (mock.patch.object(tick, "read_state", autospec=True, return_value=current),
                      mock.patch.object(tick, "check_start", autospec=True, return_value=None)):
                    self.assertIsNone(tick.take_task(self.feature, "1"))
                begin_flow.assert_called_once_with(self.feature, "1", None)
            state.assert_not_called()


if __name__ == "__main__":
    unittest.main()
