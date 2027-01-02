"""bin/flowy_commands.py: the commands of step() on plain data, with a fake process runner (docs/coordinator.md
section 4). Nothing here starts a process or sleeps."""
import contextlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN
from tests.state_helper import write_state

sys.path.insert(0, str(BIN))
import flowy_commands  # noqa: E402
import flowy_actions  # noqa: E402
import flowy_cleanup  # noqa: E402
import flowy_config  # noqa: E402
import flowy_events  # noqa: E402
import flowy_feature_pr_state  # noqa: E402
import flowy_inbox  # noqa: E402
import flowy_notify  # noqa: E402
import flowy_pr_round  # noqa: E402
import flowy_step  # noqa: E402
import flowy_statefile  # noqa: E402
import flowy_tick_spec  # noqa: E402

ACTION = "t1-a1-9a0c1d2e3f405162.0"
NOW = "2026-12-27T14:02:11"


class FakeRunner:
    """Records starts. It has no wait: a command that waited could not call one."""

    def __init__(self, fail=None):
        self.started, self.fail = [], fail

    def start(self, argv, cwd=None, log=None):
        if self.fail:
            raise self.fail
        self.started.append({"argv": [str(a) for a in argv], "cwd": cwd, "log": log})
        return 4242

    def reap(self):
        pass


def state(kind="check", **extra):
    entry = dict({"id": ACTION, "kind": kind, "status": "pending", "timeout": 1800, "name": "lint"}, **extra)
    return {"feature": "f", "tasks": {"1": {"attempt": 1, "stage": "implementation",
                                            "flow": {"task": "1", "attempt": 1, "step": "check", "open": [entry]}}}}


def launch_cmd(kind="check"):
    return {"id": ACTION, "type": "launch", "task": "1", "attempt": 1, "action": ACTION, "kind": kind,
            "name": "lint", "timeout": 1800}


def fake_build(fdir, n, action, flow):
    return {"argv": ["tool", action["kind"]], "cwd": "/work/tree"}


class CommandsCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        home = pathlib.Path(self._tmp.name) / "home"
        home.mkdir()
        patcher = mock.patch.dict(os.environ, {"HOME": str(home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.fdir = pathlib.Path(self._tmp.name) / "f"
        self.fdir.mkdir()
        self.runner, self.lines = FakeRunner(), []
        self.ctx = flowy_commands.Context(self.fdir, self.runner, fake_build, lambda: NOW, self.lines.append)

    def inputs(self):
        return [flowy_inbox.read(p) for p in flowy_inbox.list_inputs(self.fdir / "inbox")]


class LaunchTest(CommandsCase):
    def test_launch_writes_the_launch_json_and_starts_the_wrapper_without_waiting(self):
        flowy_commands.run(launch_cmd(), self.ctx, state())
        path = self.fdir / "tasks" / "1" / ".run" / "specs" / f"{ACTION}.launch.json"
        body = json.loads(path.read_text())
        self.assertEqual((body["argv"], body["cwd"]), (["tool", "check"], "/work/tree"))
        self.assertEqual((body["task"], body["attempt"], body["action"], body["kind"], body["timeout"], body["type"]),
                         ("1", 1, ACTION, "check", 1800, "launch"))
        [start] = self.runner.started
        self.assertEqual(start["argv"][1:], ["-I", str(flowy_commands.EXEC), "run", str(self.fdir), str(path)])
        self.assertEqual(start["cwd"], str(self.fdir))
        self.assertEqual(self.inputs(), [])  # nothing is reported for a launch that started

    def test_a_second_launch_of_the_same_command_is_safe(self):
        for _ in range(2):
            flowy_commands.run(launch_cmd(), self.ctx, state())
        first, second = self.runner.started
        self.assertEqual(first, second)  # the wrapper's claim makes the second one a no-op
        path = pathlib.Path(first["argv"][-1])
        self.assertEqual(json.loads(path.read_text())["action"], ACTION)

    def test_a_launch_of_an_action_that_is_not_open_starts_nothing(self):
        stale = state()
        stale["tasks"]["1"]["flow"]["open"] = []
        flowy_commands.run(launch_cmd(), self.ctx, stale)
        self.assertEqual((self.runner.started, self.inputs()), ([], []))
        self.assertIn("not open", self.lines[0])

    def test_a_spec_that_cannot_be_built_writes_a_step_failed_input(self):
        def broken(fdir, n, action, flow):
            raise ValueError("no worktree recorded for the task")
        ctx = flowy_commands.Context(self.fdir, self.runner, broken, lambda: NOW, self.lines.append)
        flowy_commands.run(launch_cmd("implement"), ctx, state("implement"))
        [event] = self.inputs()
        self.assertEqual(event["id"], flowy_events.action_event_id("1", 1, ACTION, "result"))
        self.assertEqual((event["type"], event["task"], event["attempt"], event["feature"]), ("result", "1", 1, "f"))
        self.assertEqual(event["data"], {"action": ACTION, "type": "step-failed",
                                         "data": {"text": "no worktree recorded for the task"}})
        self.assertEqual(self.runner.started, [])

    def test_a_decider_that_cannot_be_built_reports_agent_exited(self):
        def broken(fdir, n, action, flow):
            raise ValueError("role decider is disabled")
        ctx = flowy_commands.Context(self.fdir, self.runner, broken, lambda: NOW, self.lines.append)
        flowy_commands.run(launch_cmd("decider"), ctx, state("decider"))
        [event] = self.inputs()
        self.assertEqual(event["data"]["type"], "agent-exited")  # step-failed is not allowed for a decider
        self.assertEqual(event["data"]["data"], {"code": -1, "rejected": "role decider is disabled"})

    def test_a_wrapper_that_cannot_be_started_is_reported_and_a_repeat_adds_no_second_file(self):
        ctx = flowy_commands.Context(self.fdir, FakeRunner(OSError("no such file")), fake_build, lambda: NOW,
                                     self.lines.append)
        for _ in range(2):
            flowy_commands.run(launch_cmd(), ctx, state())
        [event] = self.inputs()
        self.assertEqual(event["data"]["type"], "step-failed")
        self.assertIn("no such file", event["data"]["data"]["text"])
        flowy_inbox.check(event, "f")

    def test_an_argv_that_is_not_a_list_of_strings_is_a_failure_not_a_crash(self):
        ctx = flowy_commands.Context(self.fdir, self.runner, lambda *a: {"argv": "tool"}, lambda: NOW,
                                     self.lines.append)
        flowy_commands.run(launch_cmd(), ctx, state())
        self.assertEqual([e["data"]["type"] for e in self.inputs()], ["step-failed"])


class BuildLaunchTest(CommandsCase):
    def no_process(self):
        boom = AssertionError("the loop ran a process while building a launch")
        return (mock.patch("subprocess.run", side_effect=boom), mock.patch("subprocess.Popen", side_effect=boom),
                mock.patch("subprocess.check_output", side_effect=boom),
                mock.patch.object(flowy_tick_spec, "build_spec", side_effect=boom))

    def test_a_launch_is_always_the_shim_and_builds_nothing_in_the_loop(self):
        for kind in ("check", "implement"):
            with self.subTest(kind), mock.patch.dict(os.environ, {"FLOWY_TEST": "0"}):
                patches = self.no_process()
                for p in patches:
                    p.start()
                    self.addCleanup(p.stop)
                got = flowy_commands.build_launch(self.fdir, "1", {"id": ACTION, "kind": kind}, {"attempt": 1})
                self.assertEqual(got["cwd"], str(self.fdir))
                self.assertEqual(got["argv"][1:2] + got["argv"][3:], ["-I", "agent", str(self.fdir), "1", ACTION])
                self.assertTrue(got["argv"][2].endswith("flowy-coordinator"))

    def test_the_default_builder_of_a_context_starts_no_process(self):
        ctx = flowy_commands.Context(self.fdir, self.runner, None, lambda: NOW, self.lines.append)
        with mock.patch.dict(os.environ, {"FLOWY_TEST": "0"}), mock.patch("subprocess.run", side_effect=AssertionError), \
                mock.patch.object(flowy_tick_spec, "build_spec", side_effect=AssertionError):
            flowy_commands.run(launch_cmd(), ctx, state())
        [start] = self.runner.started
        body = json.loads(pathlib.Path(start["argv"][-1]).read_text())
        self.assertEqual(body["argv"][3], "agent")  # the wrapper runs the shim, which builds the spec there

    def test_the_test_hook_is_accepted_only_for_a_script_under_the_feature_folder(self):
        inside = self.fdir / "agent.py"
        inside.write_text("")
        outside = pathlib.Path(self._tmp.name) / "evil.py"
        outside.write_text("")
        action = {"id": "a.0", "kind": "tests"}
        with mock.patch.dict(os.environ, {"FLOWY_TEST": "1", "FLOWY_COORDINATOR_AGENT": str(inside)}):
            got = flowy_commands.build_launch(self.fdir, "2", action, {}, log=self.lines.append)
        self.assertEqual((got["argv"][1:], got["cwd"]), ([str(inside), "tests", "2", "a.0"], str(self.fdir)))
        self.assertEqual(self.lines, [])
        link = self.fdir / "link.py"
        link.symlink_to(outside)  # a link out of the folder does not count
        for bad in (outside, link):
            with self.subTest(bad=bad.name), mock.patch.dict(os.environ, {"FLOWY_TEST": "1", "FLOWY_COORDINATOR_AGENT": str(bad)}):
                got = flowy_commands.build_launch(self.fdir, "2", action, {}, log=self.lines.append)
                self.assertEqual(got["argv"][3], "agent")  # ignored: the shim
        self.assertEqual(len(self.lines), 2)
        self.assertIn("ignored", self.lines[0])
        with mock.patch.dict(os.environ, {"FLOWY_TEST": "0", "FLOWY_COORDINATOR_AGENT": str(inside)}):
            self.assertEqual(flowy_commands.build_launch(self.fdir, "2", action, {})["argv"][3], "agent")


class ExecAgentTest(CommandsCase):
    def write_state(self, kind="check"):
        flow = state(kind)["tasks"]["1"]["flow"]
        write_state(self.fdir, {"feature": "f", "tasks": {"1": {"attempt": 1, "flow": flow}}})
        return flow

    def test_a_script_kind_gets_its_own_argv_and_cwd_built_inside_the_wrapper(self):
        self.write_state()
        spec = {"argv": ["step", "check"], "cwd": str(self.fdir)}
        with mock.patch.object(flowy_tick_spec, "build_spec", return_value=spec) as build:
            argv, env, cwd = flowy_commands.prepare_agent(self.fdir, "1", ACTION)
        self.assertEqual((argv, cwd), (["step", "check"], str(self.fdir)))
        self.assertEqual(build.call_args.args[1:3], ("1", {"id": ACTION, "kind": "check", "status": "pending",
                                                          "timeout": 1800, "name": "lint"}))

    def test_the_final_action_records_the_head(self):
        self.write_state("final")
        spec = {"argv": ["step", "final"], "cwd": str(self.fdir)}
        head = self.fdir / "tasks" / "1" / ".run" / "final-a1.head"
        with mock.patch.object(flowy_tick_spec, "build_spec", return_value=spec):
            with mock.patch.object(flowy_commands, "worktree_head", return_value="h1"):
                argv, _, _ = flowy_commands.prepare_agent(self.fdir, "1", ACTION)
            self.assertEqual(argv, ["step", "final"])
            self.assertTrue(head.is_file())
            self.assertEqual(head.read_text().strip(), "h1")
            with mock.patch.object(flowy_commands, "worktree_head", return_value=None):
                argv, _, _ = flowy_commands.prepare_agent(self.fdir, "1", ACTION)
            self.assertEqual(argv, ["step", "final"])
            self.assertFalse(head.exists())
            self.write_state("check")
            with mock.patch.object(flowy_commands, "worktree_head", return_value="h1"):
                flowy_commands.prepare_agent(self.fdir, "1", ACTION)
            self.assertFalse(head.exists())

    def test_a_spec_that_cannot_be_built_exits_non_zero_with_a_message(self):
        self.write_state("implement")
        with mock.patch.object(flowy_tick_spec, "build_spec", side_effect=ValueError("no worktree recorded for the task")), \
                mock.patch("sys.stderr") as err, self.assertRaises(SystemExit) as stop:
            flowy_commands.exec_agent(self.fdir, "1", ACTION)
        self.assertNotEqual(stop.exception.code, 0)
        self.assertIn("no worktree recorded", "".join(c.args[0] for c in err.write.call_args_list))

    def test_prepare_agent_makes_missing_worktree(self):
        spec = {"argv": ["step", "x"], "cwd": str(self.fdir)}
        order = mock.Mock()
        for kind, adopted in (("implement", "2027-01-01T00:00:00Z"), ("branch", "2027-01-01T00:00:00Z"),
                              ("implement", None)):
            with self.subTest(kind=kind, adopted=adopted):
                order.reset_mock()
                self.write_state(kind)
                with mock.patch.object(flowy_statefile, "adopted", return_value=adopted), \
                        mock.patch.object(flowy_tick_spec, "ensure_worktree", order.ensure), \
                        mock.patch.object(flowy_tick_spec, "build_spec", order.build):
                    order.build.return_value = spec
                    order.ensure.return_value = ("/w", None)
                    flowy_commands.prepare_agent(self.fdir, "1", ACTION)
                if kind == "implement" and adopted:
                    self.assertEqual([c[0] for c in order.mock_calls], ["ensure", "build"])
                    self.assertEqual(order.ensure.call_args.args, (self.fdir, "1"))
                else:
                    self.assertEqual([c[0] for c in order.mock_calls], ["build"])
        self.write_state("implement")
        with mock.patch.object(flowy_statefile, "adopted", return_value="2027-01-01T00:00:00Z"), \
                mock.patch.object(flowy_tick_spec, "ensure_worktree", side_effect=ValueError("task 1: not shipped")), \
                mock.patch.object(flowy_tick_spec, "build_spec", return_value=spec) as build, \
                mock.patch.object(flowy_commands.os, "chdir") as chdir, \
                mock.patch.object(flowy_commands.os, "execvpe") as execvpe, \
                mock.patch("sys.stderr") as err, self.assertRaises(SystemExit) as stop:
            flowy_commands.exec_agent(self.fdir, "1", ACTION)
        self.assertNotEqual(stop.exception.code, 0)
        self.assertIn("task 1: not shipped", "".join(c.args[0] for c in err.write.call_args_list))
        build.assert_not_called()
        chdir.assert_not_called()
        execvpe.assert_not_called()
        with self.subTest("a retried shipped task brings its worktree to the branch head once per attempt"):
            self.write_flow("implement", attempt=2, pr=7)
            order.reset_mock()
            with mock.patch.object(flowy_statefile, "adopted", return_value=None), \
                    mock.patch.object(flowy_tick_spec, "ensure_worktree", order.ensure), \
                    mock.patch.object(flowy_tick_spec, "build_spec", order.build):
                order.build.return_value = spec
                order.ensure.return_value = ("/w", None)
                flowy_commands.prepare_agent(self.fdir, "1", ACTION)
                flowy_commands.prepare_agent(self.fdir, "1", ACTION)
            self.assertEqual([c[0] for c in order.mock_calls], ["ensure", "build", "build"])
            self.assertEqual(order.ensure.call_args.args, (self.fdir, "1"))
        for name, kwargs in (("attempt 1 with a PR", {"attempt": 1, "pr": 7}),
                             ("attempt 2 with a round", {"attempt": 2, "pr": 7, "pr_round": {"round": 1, "only": []}}),
                             ("attempt 2 without a PR", {"attempt": 2})):
            with self.subTest(name):
                self.write_flow("implement" if "pr_round" not in kwargs else "pr-fix", **kwargs)
                order.reset_mock()
                with mock.patch.object(flowy_statefile, "adopted", return_value=None), \
                        mock.patch.object(flowy_tick_spec, "ensure_worktree", order.ensure), \
                        mock.patch.object(flowy_tick_spec, "build_spec", order.build), \
                        mock.patch.object(flowy_pr_round, "prepare_round"):
                    order.build.return_value = spec
                    flowy_commands.prepare_agent(self.fdir, "1", ACTION)
                order.ensure.assert_not_called()

    def write_flow(self, kind, attempt=1, **flow_extra):
        flow = state(kind)["tasks"]["1"]["flow"]
        flow.update(attempt=attempt, **flow_extra)
        write_state(self.fdir, {"feature": "f", "tasks": {"1": {"attempt": attempt, "flow": flow,
                                                              "worktree": str(self.fdir / "wt"), "branch": "flowy/1"}}})

    def test_a_pr_fix_that_cannot_be_prepared_blocks_with_its_reason(self):
        self.write_flow("pr-fix", attempt=2, pr=7, pr_round={"round": 1, "only": [], "id": "round-1"})
        folder = self.fdir / "action"
        folder.mkdir()
        result = folder / "result.json"
        spec = {"argv": ["step", "x"], "cwd": str(self.fdir)}
        cases = {"the preparation fails": (flowy_pr_round.RoundError("worktree dirty"), None, "worktree dirty"),
                 "the agent cannot run inside agterm": (None, ValueError("Antigravity cannot fix a PR in agterm"),
                                                        "Antigravity cannot fix a PR in agterm")}
        for name, (prepare_error, build_error, reason) in cases.items():
            with self.subTest(name):
                result.unlink(missing_ok=True)
                with mock.patch.dict(os.environ, {"FLOWY_RESULT": str(result)}), \
                        mock.patch.object(flowy_actions, "agterm_inside", return_value=True), \
                        mock.patch.object(flowy_pr_round, "prepare_round", side_effect=prepare_error), \
                        mock.patch.object(flowy_tick_spec, "build_spec", side_effect=build_error) as build, \
                        mock.patch.object(flowy_commands.os, "chdir"), \
                        mock.patch.object(flowy_commands.os, "execvpe") as execvpe, \
                        mock.patch("sys.stderr"), self.assertRaises(SystemExit) as stop:
                    flowy_commands.exec_agent(self.fdir, "1", ACTION)
                self.assertNotEqual(stop.exception.code, 0)
                execvpe.assert_not_called()
                self.assertTrue(result.exists())
                self.assertEqual(json.loads(result.read_text()),
                                 {"type": "blocked", "data": {"text": reason, "cause": "prepare"}})
                if prepare_error:
                    build.assert_not_called()
        with self.subTest("a good round is prepared before the spec is built, with agterm"):
            result.unlink(missing_ok=True)
            order = mock.Mock()
            order.build.return_value = spec
            with mock.patch.dict(os.environ, {"FLOWY_RESULT": str(result)}), \
                    mock.patch.object(flowy_actions, "agterm_inside", return_value=True), \
                    mock.patch.object(flowy_pr_round, "prepare_round", order.prepare), \
                    mock.patch.object(flowy_tick_spec, "build_spec", order.build):
                flowy_commands.prepare_agent(self.fdir, "1", ACTION)
            self.assertEqual([c[0] for c in order.mock_calls], ["prepare", "build"])
            self.assertEqual(order.build.call_args.kwargs.get("agterm"), True)
            self.assertEqual(order.prepare.call_args.args[:2], (self.fdir, "1"))
            self.assertFalse(result.exists())

    def test_an_action_that_is_not_open_exits_non_zero(self):
        with self.assertRaises(SystemExit) as stop:
            flowy_commands.exec_agent(self.fdir, "1", ACTION)  # no state.json at all
        self.assertNotEqual(stop.exception.code, 0)


class StopTest(CommandsCase):
    def test_stop_starts_flowy_exec_stop_without_waiting(self):
        flowy_commands.run({"id": "x.c0", "type": "stop", "task": "1", "action": ACTION}, self.ctx, state())
        [start] = self.runner.started
        self.assertEqual(start["argv"][1:], ["-I", str(flowy_commands.EXEC), "stop", str(self.fdir), "1", ACTION])

    def test_a_stop_with_a_bad_name_is_skipped(self):
        flowy_commands.run({"id": "x.c0", "type": "stop", "task": "1", "action": "../x"}, self.ctx, state())
        self.assertEqual(self.runner.started, [])


class OutcomeTest(CommandsCase):
    def outcome(self, **extra):
        flowy_commands.run(dict({"id": "sc-1.c0", "type": "outcome", "task": "1", "input": "sc-1", "ok": True},
                                **extra), self.ctx, state())
        return self.fdir / "outcome" / "sc-1.json"

    def test_the_outcome_is_written_and_the_same_content_twice_is_fine(self):
        path = self.outcome()
        self.assertEqual(json.loads(path.read_text()), {"ok": True})
        before = path.read_text()
        self.outcome()
        self.assertEqual(path.read_text(), before)
        self.assertEqual(sorted(os.listdir(self.fdir / "outcome")), ["sc-1.json"])  # no .tmp left

    def test_a_refusal_carries_its_reason(self):
        path = self.outcome(ok=False, reason="no such task\n")
        self.assertEqual(json.loads(path.read_text()), {"ok": False, "reason": "no such task"})

    def test_an_input_id_that_is_not_a_name_writes_nothing(self):
        flowy_commands.run({"id": "x", "type": "outcome", "task": "1", "input": "../evil", "ok": True},
                           self.ctx, state())
        self.assertFalse((self.fdir / "outcome").exists())


class FailureTest(CommandsCase):
    def test_a_command_that_fails_is_logged_and_counted_as_run(self):
        odd = state()
        odd["tasks"]["a b"] = {"flow": {"open": [{"id": "x y", "kind": "check"}]}}
        commands = [{"id": "l.c0", "type": "launch", "task": "a b", "action": "x y", "attempt": 1, "kind": "check"},
                    {"id": "l.c1", "type": "launch"},  # no task, no action
                    {"id": "n.c0", "type": "notify", "need": "oops"},
                    {"id": "n.c1", "type": "notify"},
                    {"id": "o.c0", "type": "outcome", "input": 5},
                    launch_cmd()]
        done = flowy_commands.run_all(commands, self.ctx, odd)
        self.assertEqual(done, ["l.c0", "l.c1", "n.c0", "n.c1", "o.c0", ACTION])
        self.assertEqual(len(self.runner.started), 1)  # the good launch still started

    def test_a_failure_report_that_cannot_be_written_is_logged_not_raised(self):
        bad = dict(launch_cmd(), task="../x")  # its result id is not a valid input id
        flowy_commands.report_failure(bad, self.ctx, "boom")
        self.assertEqual(self.inputs(), [])
        self.assertTrue(any("boom" in line for line in self.lines))

    def test_a_handler_that_raises_does_not_stop_the_commands_after_it(self):
        with mock.patch.dict(flowy_commands.HANDLERS, {"notify": mock.Mock(side_effect=RuntimeError("bug"))}):
            done = flowy_commands.run_all([{"id": "n", "type": "notify"}, {"id": "o", "type": "outcome", "input": "sc-1",
                                                                          "ok": True}], self.ctx, state())
        self.assertEqual(done, ["n", "o"])
        self.assertTrue((self.fdir / "outcome" / "sc-1.json").exists())
        self.assertIn("bug", self.lines[0])


class NotYetTest(CommandsCase):
    def test_cleanup_and_unknown_commands_are_logged_and_done_never_raised(self):
        commands = [{"id": "p.c1", "type": "cleanup", "task": "1", "what": "worktree"},
                    {"id": "p.c2", "type": "teleport", "task": "1"}]
        done = flowy_commands.run_all(commands, self.ctx, state())
        self.assertEqual(done, ["p.c1", "p.c2"])
        self.assertEqual(len(self.lines), 2)
        self.assertIn("flowy-state", self.lines[0])
        self.assertIn("cleanup", self.lines[0])
        self.assertNotIn("not implemented", self.lines[0])
        self.assertIn("unknown type", self.lines[1])
        self.assertEqual(self.runner.started, [])


class NoWaitTest(CommandsCase):
    def test_no_command_waits_for_a_process(self):
        commands = [launch_cmd(), {"id": "s", "type": "stop", "task": "1", "action": ACTION},
                    {"id": "o", "type": "outcome", "task": "1", "input": "sc-1", "ok": True},
                    {"id": "n", "type": "notify", "task": "1", "need": {"id": "q"}},
                    {"id": "p", "type": "poll-pr", "task": "1", "pr": 1},
                    {"id": "fp", "type": "feature-pr", "task": "1"},
                    {"id": "c", "type": "cleanup", "task": "1", "what": "session"}]
        boom = AssertionError("a command ran or waited for a process")
        with mock.patch("subprocess.run", side_effect=boom), mock.patch("subprocess.Popen", side_effect=boom), \
                mock.patch("subprocess.check_output", side_effect=boom), mock.patch("time.sleep", side_effect=boom), \
                mock.patch.dict(os.environ, {"AGTERM_ENABLED": "1", "FLOWY_RUNTIME": "agterm"}):
            self.assertEqual(flowy_commands.run_all(commands, self.ctx, state()), ["t1-a1-9a0c1d2e3f405162.0", "s", "o", "n", "p", "fp", "c"])
        self.assertEqual(len(self.runner.started), 5)  # launch, stop, poll-pr, feature-pr, close-session (inside agterm): each started and forgotten


HELPER = [sys.executable, "-I", str(BIN / "flowy_commands.py")]


class BackgroundCommandTest(CommandsCase):
    def test_poll_pr_starts_the_detached_helper_and_waits_for_nothing(self):
        flowy_commands.run({"id": "i.c0", "type": "poll-pr", "task": "1", "pr": 7}, self.ctx, state())
        self.assertEqual([s["argv"] for s in self.runner.started], [HELPER + ["poll-pr", str(self.fdir), "1", "7"]])
        self.assertEqual(self.runner.started[0]["cwd"], str(self.fdir))
        self.assertTrue(self.runner.started[0]["log"].startswith(str(self.fdir / "tasks" / "1" / ".run")))
        self.assertEqual(self.lines, [])

    def test_a_poll_pr_with_a_bad_task_or_pr_starts_nothing(self):
        for cmd in ({"task": "../x", "pr": 7}, {"task": "1", "pr": "x"}, {"task": "1", "pr": 0}, {"task": "1"}):
            with self.subTest(cmd):
                flowy_commands.run(dict(cmd, id="i.c0", type="poll-pr"), self.ctx, state())
        self.assertEqual(self.runner.started, [])
        self.assertEqual(len(self.lines), 4)

    def test_merge_pr_starts_one_counted_helper(self):
        cmd = {"id": "i.c3", "type": "merge-pr", "task": "1", "pr": 7, "head": "h1", "base": "epic/x"}
        cmd["head"] = "abc1234"
        flowy_commands.run(cmd, self.ctx, state())
        self.assertEqual([s["argv"] for s in self.runner.started],
                         [HELPER + ["merge-pr", str(self.fdir), "1", "7", "abc1234", "epic/x"]])
        self.assertEqual(self.runner.started[0]["log"], str(self.fdir / "tasks" / "1" / ".run" / "merge.log"))
        self.assertEqual(flowy_commands.helper_of(self.runner.started[0]["argv"]), "merge-pr")
        self.assertEqual(self.lines, [])
        self.runner.started.clear()
        for bad in ({"head": ""}, {"head": "xyz"}, {"pr": 0}, {"task": "../x"}, {"base": "a b"}, {"base": ""}):
            with self.subTest(bad):
                flowy_commands.run(dict(cmd, **bad), self.ctx, state())
        self.assertEqual(self.runner.started, [])
        self.assertEqual(len(self.lines), 6)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(flowy_commands.main(["merge-pr"]), 2)
            self.assertEqual(flowy_commands.main(["merge-pr", str(self.fdir), "1", "7"]), 2)

    def test_a_replayed_merge_pr_starts_no_second_helper_for_the_same_head(self):
        cmd = {"id": "i.c3", "type": "merge-pr", "task": "1", "pr": 7, "head": "abc1234", "base": "epic/x"}
        flowy_commands.run(cmd, self.ctx, state())
        flowy_commands.run(dict(cmd, id="i.c4"), self.ctx, state())
        self.assertEqual(len(self.runner.started), 1)
        flowy_commands.run(dict(cmd, id="i.c5", head="abc1235"), self.ctx, state())
        self.assertEqual(len(self.runner.started), 2)

    def test_a_merge_pr_that_cannot_start_leaves_no_marker(self):
        cmd = {"id": "i.c3", "type": "merge-pr", "task": "1", "pr": 7, "head": "abc1234", "base": "epic/x"}
        self.runner.fail = OSError("no fork")
        flowy_commands.run(cmd, self.ctx, state())
        self.assertEqual(len(self.lines), 1)
        self.assertFalse((self.fdir / "tasks" / "1" / ".run" / "merge-7-abc1234.launch").exists())
        self.runner.fail = None
        flowy_commands.run(dict(cmd, id="i.c4"), self.ctx, state())
        self.assertEqual(len(self.runner.started), 1)

    def test_the_merge_pr_cli_claims_the_head(self):
        import flowy_merge
        seen = []

        def fake_run(*args, claim=None, **kwargs):
            seen.append(claim)
            return 0
        with mock.patch.object(flowy_merge, "run", fake_run), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(flowy_commands.main(["merge-pr", str(self.fdir), "1", "7", "abc1234", "epic/x"]), 0)
        self.assertTrue(callable(seen[0]))

    def test_feature_pr_starts_the_detached_helper(self):
        flowy_commands.run({"id": "i.c1", "type": "feature-pr", "task": "1"}, self.ctx, state())
        self.assertEqual([s["argv"] for s in self.runner.started], [HELPER + ["feature-pr", str(self.fdir)]])
        self.assertTrue(self.ctx.pr_signature)  # the start records the task state it ran for
        flowy_commands.run({"id": "i.c2", "type": "feature-pr", "task": "1"}, self.ctx, state())  # no helper runs
        self.assertEqual([s["argv"] for s in self.runner.started], [HELPER + ["feature-pr", str(self.fdir)]] * 2)

    def test_a_duplicate_feature_pr_request_is_dropped_without_a_log(self):
        flowy_commands.run({"id": "i.c1", "type": "feature-pr", "task": "1"}, self.ctx, state())
        self.runner.in_flight = lambda name=None: 1 if name == "feature-pr" else 0
        flowy_commands.run({"id": "i.c2", "type": "feature-pr", "task": "1"}, self.ctx, state())
        flowy_commands.run({"id": "i.c0", "type": "poll-pr", "task": "1", "pr": 7}, self.ctx, state())
        self.assertEqual([s["argv"][3] for s in self.runner.started], ["feature-pr", "poll-pr"])
        self.assertEqual(self.lines, [])
        self.assertIsNone(self.ctx.pr_pending)

    def test_a_changed_task_state_starts_one_more_feature_pr_after_the_running_one(self):
        running = [False]
        self.runner.in_flight = lambda name=None: 1 if running[0] and name in (None, "feature-pr") else 0
        cmd = {"id": "i.c1", "type": "feature-pr", "task": "1"}
        first = dict(state(), issue=5)
        first["tasks"]["1"].update(stage="implementation", issue=6)
        moved = json.loads(json.dumps(first))
        moved["tasks"]["1"]["stage"] = "merged"
        flowy_commands.run(cmd, self.ctx, first)
        self.assertEqual(len(self.runner.started), 1)
        running[0] = True
        flowy_commands.run(dict(cmd, id="i.c2"), self.ctx, moved)
        flowy_commands.run(dict(cmd, id="i.c3"), self.ctx, moved)
        flowy_commands.start_pending_feature_pr(self.ctx)
        self.assertEqual(len(self.runner.started), 1)  # the helper still runs
        running[0] = False
        flowy_commands.start_pending_feature_pr(self.ctx)
        flowy_commands.start_pending_feature_pr(self.ctx)
        self.assertEqual([s["argv"][3] for s in self.runner.started], ["feature-pr", "feature-pr"])
        self.assertIsNone(self.ctx.pr_pending)
        running[0] = True  # the new helper runs: the same state asks for nothing more
        flowy_commands.run(dict(cmd, id="i.c4"), self.ctx, moved)
        self.assertIsNone(self.ctx.pr_pending)
        running[0] = False
        flowy_commands.start_pending_feature_pr(self.ctx)
        self.assertEqual(len(self.runner.started), 2)
        self.assertEqual(self.lines, [])

    def test_a_restored_state_does_not_cancel_an_owed_feature_pr_and_the_launch_state_is_recorded(self):
        running = [True]
        self.runner.in_flight = lambda name=None: 1 if running[0] and name in (None, "feature-pr") else 0
        cmd = {"id": "i.c1", "type": "feature-pr", "task": "1"}
        a = dict(state(), issue=5)
        a["tasks"]["1"].update(stage="implementation", issue=10)
        b = json.loads(json.dumps(a))
        b["tasks"]["1"]["issue"] = 11
        c = json.loads(json.dumps(a))
        c["tasks"]["1"]["issue"] = 12
        self.ctx.pr_signature = flowy_feature_pr_state.signature(a)
        flowy_commands.run(dict(cmd, id="i.c2"), self.ctx, b)
        flowy_commands.run(dict(cmd, id="i.c3"), self.ctx, a)  # restored before the helper exits
        self.assertIsNotNone(self.ctx.pr_pending)
        running[0] = False
        flowy_commands.start_pending_feature_pr(self.ctx, c)  # the task moved on again before the launch
        self.assertEqual(len(self.runner.started), 1)
        self.assertEqual(self.ctx.pr_signature, flowy_feature_pr_state.signature(c))
        self.assertIsNone(self.ctx.pr_pending)
        running[0] = True
        flowy_commands.run(dict(cmd, id="i.c4"), self.ctx, c)
        self.assertIsNone(self.ctx.pr_pending)
        self.assertEqual(self.lines, [])

    def test_need_session_starts_the_detached_helper(self):
        since = "2027-01-02T10:00:00"
        cmd = {"id": "i.c5", "type": "need-session", "task": "1", "need": "stop-1-a1", "since": since, "timeout": 900}
        flowy_commands.run(cmd, self.ctx, state())
        self.assertEqual([s["argv"] for s in self.runner.started],
                         [HELPER + ["need-session", str(self.fdir), "1", "stop-1-a1", since, "900"]])
        self.assertEqual(self.runner.started[0]["log"], str(self.fdir / "tasks" / "1" / ".run" / "need.log"))
        self.assertEqual(self.lines, [])
        self.runner.started.clear()
        for bad in ({"task": "../x"}, {"need": "stop-2-a1"}, {"need": "stop-1-b1"}, {"since": "x y"}, {"timeout": 0}):
            with self.subTest(bad):
                flowy_commands.run(dict(cmd, **bad), self.ctx, state())
        self.assertEqual(self.runner.started, [])
        self.assertEqual(len(self.lines), 5)
        later = "2027-01-02T11:00:00"  # another raise of the same need: its own launch marker
        flowy_commands.run(dict(cmd, id="i.c6", since=later), self.ctx, state())
        self.assertEqual([s["argv"] for s in self.runner.started],
                         [HELPER + ["need-session", str(self.fdir), "1", "stop-1-a1", later, "900"]])
        self.runner.started.clear()
        del self.lines[:]
        flowy_commands.run(dict(cmd, id="i.c7"), self.ctx, state())  # the first raise again: a crash replay
        self.assertEqual(self.runner.started, [])
        self.assertEqual(len(self.lines), 1)
        self.assertIn("already started", self.lines[0])
        markers = sorted((self.fdir / "tasks" / "1" / ".run").glob("need-*.launch"))
        self.assertEqual(len(markers), 2)
        self.assertEqual(flowy_commands.helper_of(HELPER + ["need-session", "/f", "1", "stop-1-a1", since, "900"]),
                         "need-session")
        runner = flowy_commands.Runner()
        alive = mock.Mock(poll=mock.Mock(return_value=None), pid=1)
        with mock.patch("subprocess.Popen", return_value=alive):
            runner.start(HELPER + ["need-session", "/f", "1", "stop-1-a1", since, "900"])
        self.assertEqual((runner.in_flight(), runner.in_flight("need-session")), (1, 1))

    def test_the_real_runner_counts_the_helpers_that_run(self):
        runner = flowy_commands.Runner()
        done = mock.Mock(poll=mock.Mock(return_value=0))
        alive = mock.Mock(poll=mock.Mock(return_value=None), pid=1)
        with mock.patch("subprocess.Popen", side_effect=[alive, done, alive]):
            runner.start(HELPER + ["feature-pr", "/f"])
            runner.start(HELPER + ["poll-pr", "/f", "1", "7"])
            runner.start([sys.executable, "-I", str(BIN / "flowy-exec"), "run", "/f", "x"])
        self.assertEqual((runner.in_flight(), runner.in_flight("feature-pr"), runner.in_flight("poll-pr")), (1, 1, 0))
        alive.poll.return_value = 0
        self.assertEqual(runner.in_flight(), 0)

    def test_a_helper_that_cannot_be_started_is_logged_not_raised(self):
        self.runner.fail = OSError("no fork")
        flowy_commands.run({"id": "i.c0", "type": "poll-pr", "task": "1", "pr": 7}, self.ctx, state())
        self.assertEqual(len(self.lines), 1)
        self.assertIn("no fork", self.lines[0])

    def test_notify_starts_the_detached_helper(self):
        cmd = {"id": "x.c1", "type": "notify", "task": "1", "need": {"id": "q1", "text": "which?"}}
        env = {k: v for k, v in os.environ.items() if k != "FLOWY_NOTIFY"}
        with mock.patch.dict(os.environ, env, clear=True):
            flowy_commands.run(cmd, self.ctx, state())
        self.assertEqual([s["argv"] for s in self.runner.started],
                         [HELPER + ["notify", str(self.fdir), "f needs you", "which?"]])
        self.assertEqual((self.runner.started[0]["cwd"], self.runner.started[0]["log"]),
                         (str(self.fdir), str(self.fdir / "notify.log")))
        self.assertEqual(len(self.lines), 1)
        self.assertIn("q1", self.lines[0])
        for name, extra, env, bodies in (
                ("off", {}, {"FLOWY_NOTIFY": "off"}, None),
                ("bad need", {"need": "oops"}, {}, None),
                ("no need", {"need": None}, {}, None),
                ("long text", {"need": {"id": "q2", "text": "x" * 300}}, {}, ["x" * 200])):
            with self.subTest(name):
                self.runner.started.clear()
                self.lines.clear()
                with mock.patch.dict(os.environ, env, clear=False):
                    if not env:
                        os.environ.pop("FLOWY_NOTIFY", None)
                    cmd2 = {k: v for k, v in dict(cmd, **extra).items() if v is not None}
                    flowy_commands.run(cmd2, self.ctx, state())
                self.assertEqual(len(self.lines), 1)
                self.assertEqual([s["argv"][6] for s in self.runner.started], bodies or [])

    def test_the_notify_helper_sends_once_and_never_fails(self):
        argv = ["notify", str(self.fdir), "f needs you", "which?"]
        out = io.StringIO()
        with mock.patch.object(flowy_notify, "send", autospec=True) as send, contextlib.redirect_stdout(out):
            self.assertEqual(flowy_commands.main(argv), 0)
        send.assert_called_once_with(pathlib.Path(self.fdir), [("f needs you", "which?")])
        for exc in (SystemExit(1), RuntimeError("boom")):
            with self.subTest(type(exc).__name__):
                out = io.StringIO()
                with mock.patch.object(flowy_notify, "send", autospec=True, side_effect=exc), \
                        contextlib.redirect_stdout(out):
                    self.assertEqual(flowy_commands.main(argv), 0)
                self.assertEqual(len(out.getvalue().splitlines()), 1)
                self.assertIn("notify: not sent: ", out.getvalue())
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(flowy_commands.main(["notify", str(self.fdir)]), 2)

    def test_a_need_raised_through_flowy_state_is_notified_once(self):
        env = {k: v for k, v in os.environ.items() if k != "FLOWY_NOTIFY"}
        config = {"timeout": 30, "max_actions": 50, "checks": ["lint", "unit"], "reviewers": ["a", "b"]}
        flow = {"feature": "f", "task": "1", "attempt": 1, "step": "check", "count": 2, "config": config,
                "open": [{"id": "c.0", "kind": "check", "name": "lint", "status": "started", "timeout": 30},
                         {"id": "c.1", "kind": "check", "name": "unit", "status": "started", "timeout": 30}]}
        base = {"feature": "f", "needs": [], "tasks": {"1": {"stage": "implementation", "attempt": 1, "flow": flow}},
                "coordinator": {"seen": [], "outbox": [], "timers": [], "seq": 0}}
        need_in = {"v": "coord-1", "id": "sc-1", "type": "state-change", "feature": "f", "ts": NOW,
                   "data": {"op": "need", "need": {"id": "q9", "text": "pick", "reply": "board"}}}
        block_in = {"v": "coord-1", "id": "r1", "type": "result", "feature": "f", "task": "1", "attempt": 1,
                    "ts": NOW, "data": {"action": "c.0", "type": "checks-failed", "data": {"failed": ["unit"]}}}
        for name, event, body in (("need", need_in, "pick"), ("block", block_in, None)):
            with self.subTest(name):
                self.runner.started.clear()
                new, commands = flowy_step.step(base, event, NOW)
                with mock.patch.dict(os.environ, env, clear=True):
                    flowy_commands.run_all(commands, self.ctx, new)
                helpers = [s["argv"] for s in self.runner.started if len(s["argv"]) > 3 and s["argv"][3] == "notify"]
                self.assertEqual(len(helpers), 1, self.runner.started)
                if body:
                    self.assertEqual(helpers[0][6], body)
                else:
                    self.assertEqual(helpers[0][6], new["needs"][0]["text"])
                    self.assertEqual(new["needs"][0]["id"], "stop-1-a1")
                    self.assertTrue(helpers[0][6].startswith("task 1 blocked: "))

    def test_a_merged_cleanup_starts_the_helper_only_with_cleanup_auto(self):
        cmd = {"id": "i.c7", "type": "cleanup", "task": "1", "what": "merged"}
        load = "load_settings"
        with self.subTest("auto false"), mock.patch.object(flowy_cleanup, load, autospec=True,
                                                           return_value=flowy_cleanup.Settings(auto=False)):
            flowy_commands.run(cmd, self.ctx, state())
            flowy_commands.start_pending_helpers(self.ctx)
            self.assertEqual((self.runner.started, self.ctx.deferred, self.lines), ([], {}, []))
        with self.subTest("config error"), mock.patch.object(flowy_cleanup, load, autospec=True,
                                                             side_effect=flowy_config.ConfigError("bad")):
            flowy_commands.run(cmd, self.ctx, state())
            flowy_commands.start_pending_helpers(self.ctx)
            self.assertEqual((self.runner.started, self.ctx.deferred, len(self.lines)), ([], {}, 1))
        self.lines.clear()
        settings = flowy_cleanup.Settings(auto=True)
        for blocker in ("close-session", "cleanup"):
            with self.subTest(blocker), mock.patch.object(flowy_cleanup, load, autospec=True, return_value=settings):
                busy = [blocker]
                self.runner.in_flight = lambda name=None: sum(1 for b in busy if name in (None, b))
                flowy_commands.run(cmd, self.ctx, state())
                self.assertEqual(self.runner.started, [])  # the handler itself starts nothing
                self.assertEqual(list(self.ctx.deferred), ["cleanup"])
                flowy_commands.start_pending_helpers(self.ctx)
                self.assertEqual(self.runner.started, [])  # a blocker is in flight
                busy.clear()
                flowy_commands.start_pending_helpers(self.ctx)
                flowy_commands.start_pending_helpers(self.ctx)
                self.assertEqual([(s["argv"], s["cwd"]) for s in self.runner.started],
                                 [(HELPER + ["cleanup", str(self.fdir)], str(self.fdir))])
                self.assertEqual(self.ctx.deferred, {})
                self.runner.started.clear()
        self.assertEqual(self.lines, [])

    def test_the_cleanup_helper_runs_cleanup_auto_without_agent_variables(self):
        agent = dict.fromkeys(flowy_cleanup.AGENT_VARS, "1")
        env = dict(os.environ, GH_TOKEN="tok", **agent)
        before = dict(env)
        argv = [sys.executable, str(BIN / "flowy-state"), str(self.fdir), "cleanup", "--auto", "--budget", "300"]
        with mock.patch.dict(os.environ, env, clear=True):
            with mock.patch.object(flowy_commands, "run_group", autospec=True, return_value=(0, "done\n", "")) as rg, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(flowy_commands.main(["cleanup", str(self.fdir)]), 0)
            [call] = rg.call_args_list
            self.assertEqual([str(a) for a in call.args[0]], argv)
            passed = call.kwargs["env"]
            self.assertTrue(set(flowy_cleanup.AGENT_VARS).isdisjoint(passed))
            self.assertEqual(passed.get("GH_TOKEN"), "tok")
            self.assertEqual(dict(os.environ), before)
            err = io.StringIO()
            with mock.patch.object(flowy_commands, "run_group", autospec=True, return_value=(1, "", "a\nboom\n")), \
                    contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                self.assertEqual(flowy_commands.main(["cleanup", str(self.fdir)]), 1)
            self.assertEqual(len(err.getvalue().splitlines()), 1)
            self.assertIn("boom", err.getvalue())

    def test_a_wrapup_waits_for_the_feature_pr_helper(self):
        sig = "0123456789abcdef"
        cmd = {"id": "i.c8", "type": "wrapup", "task": "1", "signature": sig, "attempt": 1}
        busy = ["feature-pr"]
        self.runner.in_flight = lambda name=None: sum(1 for b in busy if name in (None, b))
        flowy_commands.run(cmd, self.ctx, state())
        self.assertEqual((self.runner.started, list(self.ctx.deferred)), ([], ["wrapup"]))
        flowy_commands.start_pending_helpers(self.ctx)
        self.assertEqual(self.runner.started, [])
        busy.clear()
        flowy_commands.start_pending_helpers(self.ctx)
        flowy_commands.start_pending_helpers(self.ctx)
        self.assertEqual([s["argv"] for s in self.runner.started], [HELPER + ["wrapup", str(self.fdir), sig, "1"]])
        self.assertEqual(self.ctx.deferred, {})
        self.runner.started.clear()
        self.lines.clear()
        for bad in ({"signature": "xyz"}, {"signature": sig.upper()}, {"attempt": 0}, {"attempt": "1"}, {"attempt": True}):
            with self.subTest(bad):
                flowy_commands.run(dict(cmd, **bad), self.ctx, state())
                flowy_commands.start_pending_helpers(self.ctx)
        self.assertEqual((self.runner.started, self.ctx.deferred, len(self.lines)), ([], {}, 5))

    def busy(self, *names):
        running = list(names)
        self.runner.in_flight = lambda name=None: sum(1 for b in running if name in (None, b))
        return running

    def test_a_running_or_deferred_wrapup_holds_the_feature_pr_and_the_cleanup(self):
        sig = "0123456789abcdef"
        flowy_commands.run({"id": "i.w", "type": "wrapup", "task": "1", "signature": sig, "attempt": 1},
                           self.ctx, state())
        flowy_commands.run({"id": "i.p", "type": "feature-pr", "task": "1"}, self.ctx, state())
        self.assertEqual((self.runner.started, self.ctx.pr_pending is not None), ([], True))
        running = self.busy("wrapup")
        self.ctx.deferred.clear()
        flowy_commands.start_pending_feature_pr(self.ctx)
        with mock.patch.object(flowy_cleanup, "load_settings", autospec=True,
                               return_value=flowy_cleanup.Settings(auto=True)):
            flowy_commands.run({"id": "i.c", "type": "cleanup", "task": "1", "what": "merged"}, self.ctx, state())
        flowy_commands.start_pending_helpers(self.ctx)
        self.assertEqual((self.runner.started, list(self.ctx.deferred)), ([], ["cleanup"]))
        running.clear()
        flowy_commands.start_pending_feature_pr(self.ctx)
        flowy_commands.start_pending_helpers(self.ctx)
        self.assertEqual([s["argv"][3] for s in self.runner.started], ["feature-pr", "cleanup"])

    def test_a_deferred_wrapup_the_state_no_longer_wants_is_dropped(self):
        sig = flowy_step._wrapup_signature({"tasks": {"1": {"stage": "merged", "pr": 41}}})
        record = {"signature": sig, "attempts": 2, "status": "running"}

        def wanted(**over):
            base = {"feature": "f", "tasks": {"1": {"stage": "merged", "pr": 41}}, "coordinator": {"wrapup": record}}
            return dict(base, **over)
        cases = (("held", wanted(approval_required=True), False),
                 ("a task was added", wanted(tasks={"1": {"stage": "merged", "pr": 41}, "2": {"stage": "todo"}}), False),
                 ("another attempt", wanted(coordinator={"wrapup": dict(record, attempts=3)}), False),
                 ("dropped", wanted(coordinator={"wrapup": dict(record, status="dropped")}), False),
                 ("still wanted", wanted(), True))
        for name, st, starts in cases:
            with self.subTest(name):
                self.runner.started.clear()
                self.ctx.deferred.clear()
                flowy_commands.run({"id": "i.w", "type": "wrapup", "task": "1", "signature": sig, "attempt": 2},
                                   self.ctx, st)
                flowy_commands.start_pending_helpers(self.ctx, st)
                self.assertEqual(([s["argv"][3:] for s in self.runner.started], self.ctx.deferred),
                                 ([["wrapup", str(self.fdir), sig, "2"]] if starts else [], {}))

    def test_a_wrapup_notice_carries_a_stable_delivery_key_and_the_sender_sends_it_once(self):
        cmd = {"id": "x.c9", "type": "notify", "task": "1", "title": "f: wrap-up done",
               "need": {"id": "wrapup-0123456789abcdef", "text": "done"}}
        env = {k: v for k, v in os.environ.items() if k != "FLOWY_NOTIFY"}
        with mock.patch.dict(os.environ, env, clear=True):
            flowy_commands.run(cmd, self.ctx, state())
            flowy_commands.run(cmd, self.ctx, state())  # a replay after a crash before the helper ran
        key = flowy_commands.delivery_key(cmd)
        self.assertEqual([s["argv"][4:] for s in self.runner.started],
                         [[str(self.fdir), "f: wrap-up done", "done", key]] * 2)
        argv = ["notify", str(self.fdir), "f: wrap-up done", "done", key]
        out = io.StringIO()
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(flowy_notify, "runtime", autospec=True, return_value="harness"), \
                mock.patch.object(flowy_notify, "_desktop", autospec=True, return_value="osascript exit 1") as send, \
                contextlib.redirect_stdout(out):
            self.assertEqual(flowy_commands.main(argv), 0)  # the notifier reports a failure: no marker
        self.assertIn("not sent: osascript exit 1", out.getvalue())
        self.assertFalse((self.fdir / ".run" / f"notified-{key}").exists())
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(flowy_notify, "runtime", autospec=True, return_value="harness"), \
                mock.patch.object(flowy_notify, "_desktop", autospec=True, return_value=None) as send, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(flowy_commands.main(argv), 0)
            self.assertEqual(flowy_commands.main(argv), 0)
        send.assert_called_once_with("f: wrap-up done", "done")
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(flowy_commands.main(argv[:4] + ["../x"]), 2)

    def test_two_senders_of_one_key_send_once(self):
        import threading
        key = "0123456789abcdef"
        calls = []

        def slow(title, body):
            calls.append(title)
            threading.Event().wait(0.2)  # the second sender starts while the first still sends
            return None
        env = {k: v for k, v in os.environ.items() if k != "FLOWY_NOTIFY"}
        results = []
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(flowy_notify, "runtime", autospec=True, return_value="harness"), \
                mock.patch.object(flowy_notify, "_desktop", side_effect=slow):
            threads = [threading.Thread(target=lambda: results.append(
                flowy_commands.send_once(str(self.fdir), "t", "b", key))) for _ in range(2)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
        self.assertEqual((len(calls), sorted(results)), (1, ["already sent", "sent"]))


def view(**over):
    base = {"state": "OPEN", "mergedAt": None, "headRefOid": "h1", "updatedAt": "2026-12-27T10:00:00Z",
            "url": "https://github.com/o/r/pull/7", "statusCheckRollup": [],
            "baseRefName": "epic/x", "isDraft": True, "reviewDecision": ""}
    return dict(base, **over)


def run_(name="unit", conclusion="SUCCESS", status="COMPLETED", run_id=111, started="2026-12-27T09:00:00Z"):
    return {"__typename": "CheckRun", "name": name, "status": status, "conclusion": conclusion,
            "detailsUrl": f"https://github.com/o/r/actions/runs/{run_id}/job/5", "startedAt": started}


def threads(*resolved, more=False, cursor="c1"):
    return {"data": {"repository": {"pullRequest": {"reviewThreads": {
        "pageInfo": {"hasNextPage": more, "endCursor": cursor if more else None},
        "nodes": [{"isResolved": r} for r in resolved]}}}}}


class ObservationTest(unittest.TestCase):
    def test_ci_is_pending_passed_failed_or_none(self):
        status = {"__typename": "StatusContext", "context": "ext", "state": "SUCCESS"}
        cases = [("no checks", [], "none"),
                 ("all passed", [run_(), run_("lint", "SKIPPED"), run_("x", "NEUTRAL")], "passed"),
                 ("one failed", [run_(), run_("lint", "FAILURE")], "failed"),
                 ("cancelled counts as failed", [run_("lint", "CANCELLED")], "failed"),
                 ("one running", [run_(), run_("lint", None, "IN_PROGRESS")], "pending"),
                 ("queued", [run_("lint", None, "QUEUED")], "pending"),
                 ("pending wins over a failure", [run_("a", "FAILURE"), run_("b", None, "IN_PROGRESS")], "pending"),
                 ("status context ok", [status], "passed"),
                 ("status context pending", [dict(status, state="PENDING")], "pending"),
                 ("status context error", [dict(status, state="ERROR")], "failed")]
        for name, rollup, want in cases:
            with self.subTest(name):
                self.assertEqual(flowy_commands.ci_of(rollup)[0], want)

    def test_the_state_of_the_pull_request(self):
        for name, over, want in (("open", {}, "open"), ("merged", {"state": "MERGED"}, "merged"),
                                 ("merged by its date", {"state": "CLOSED", "mergedAt": "2026-12-27T11:00:00Z"}, "merged"),
                                 ("closed", {"state": "CLOSED"}, "closed")):
            with self.subTest(name):
                obs = flowy_commands.observe(view(**over), 2)
                self.assertEqual((obs["state"], obs["head"], obs["unresolved"]), (want, "h1", 2))

    def test_a_view_that_is_not_understood_raises(self):
        for name, bad in (("state", view(state="WAT")), ("no head", view(headRefOid="")), ("list", [view()]),
                          ("rollup", view(statusCheckRollup="x"))):
            with self.subTest(name), self.assertRaises(flowy_commands.PollError):
                flowy_commands.observe(bad, 0)

    def test_unresolved_threads_are_counted_over_pages(self):
        def pages(*answers):
            seen = []

            def fetch(cursor):
                seen.append(cursor)
                return answers[len(seen) - 1]
            return fetch, seen
        fetch, seen = pages(threads(True, False, False))
        self.assertEqual((flowy_commands.count_unresolved(fetch), seen), (2, [None]))
        fetch, seen = pages(threads(True, more=True, cursor="c1"), threads(True, more=True, cursor="c2"),
                            threads(False, True))
        self.assertEqual((flowy_commands.count_unresolved(fetch), seen), (1, [None, "c1", "c2"]))
        fetch, _ = pages(threads())
        self.assertEqual(flowy_commands.count_unresolved(fetch), 0)

    def test_pagination_is_bounded_and_a_bad_page_raises(self):
        endless = lambda cursor: threads(True, more=True)  # noqa: E731
        with self.assertRaises(flowy_commands.PollError):
            flowy_commands.count_unresolved(endless)
        no_cursor = threads(True, more=True)
        no_cursor["data"]["repository"]["pullRequest"]["reviewThreads"]["pageInfo"]["endCursor"] = None
        for bad in (no_cursor, {"data": None}, [], {"errors": [{"message": "x"}]}):
            with self.subTest(bad), self.assertRaises(flowy_commands.PollError):
                flowy_commands.count_unresolved(lambda cursor, bad=bad: bad)

    def obs_id(self, **over):
        return flowy_commands.obs_id("3", 7, flowy_commands.observe(view(**over), over.pop("u", 0)))

    def test_the_id_follows_the_observation_not_the_clock(self):
        a = self.obs_id()
        self.assertRegex(a, r"pr-3-7-[0-9a-f]{16}")
        self.assertEqual(a, self.obs_id())  # an identical observation is the same id
        closed1 = self.obs_id(state="CLOSED", updatedAt="2026-12-27T10:01:00Z")
        reopened = self.obs_id(updatedAt="2026-12-27T10:02:00Z")
        closed2 = self.obs_id(state="CLOSED", updatedAt="2026-12-27T10:03:00Z")
        self.assertEqual(len({a, closed1, reopened, closed2}), 4)  # closed, reopened, closed again
        green = self.obs_id(statusCheckRollup=[run_(run_id=1)])
        rerun = self.obs_id(statusCheckRollup=[run_(run_id=1, started="2026-12-27T09:30:00Z")])
        other = self.obs_id(statusCheckRollup=[run_(run_id=2)])
        self.assertEqual(len({green, rerun, other}), 3)  # a CI rerun on the same head
        self.assertNotEqual(self.obs_id(headRefOid="h2"), a)
        self.assertNotEqual(flowy_commands.obs_id("3", 7, flowy_commands.observe(view(), 1)), a)

    def test_the_view_reads_base_draft_and_review_decision(self):
        obs = flowy_commands.observe(view(baseRefName="epic/x", isDraft=True, reviewDecision="CHANGES_REQUESTED"), 0)
        self.assertEqual((obs.get("base"), obs.get("draft"), obs.get("review")), ("epic/x", True, "CHANGES_REQUESTED"))
        self.assertIn("baseRefName,isDraft,reviewDecision", flowy_commands.VIEW_FIELDS)
        ids = {flowy_commands.obs_id("3", 7, flowy_commands.observe(view(**over), 0))
               for over in ({}, {"baseRefName": "main"}, {"isDraft": False}, {"reviewDecision": "APPROVED"})}
        self.assertEqual(len(ids), 4)
        for name, over in (("no base", {"baseRefName": None}), ("empty base", {"baseRefName": ""}),
                           ("draft not a bool", {"isDraft": "yes"}), ("review not a str", {"reviewDecision": 3})):
            with self.subTest(name):
                obs = flowy_commands.observe(view(**over), 0)
                key = {"no base": "base", "empty base": "base", "draft not a bool": "draft",
                       "review not a str": "review"}[name]
                self.assertNotIn(key, obs)
        bare = view()
        del bare["baseRefName"]
        self.assertNotIn("base", flowy_commands.observe(bare, 0))
        self.assertEqual(flowy_commands.observe(view(reviewDecision=""), 0).get("review"), "")

    def test_the_input_is_a_valid_pr_state_envelope(self):
        obs = flowy_commands.observe(view(statusCheckRollup=[run_("lint", "FAILURE")]), 1)
        event = flowy_commands.pr_input("f", "3", 2, 7, obs, NOW)
        self.assertEqual(event["id"], flowy_commands.obs_id("3", 7, obs))
        self.assertEqual({k: event[k] for k in ("v", "type", "feature", "task", "attempt", "ts")},
                         {"v": "coord-1", "type": "pr-state", "feature": "f", "task": "3", "attempt": 2, "ts": NOW})
        self.assertEqual(event["data"], {"pr": 7, "state": "open", "head": "h1", "ci": "failed", "unresolved": 1,
                                         "base": "epic/x", "draft": True, "review": ""})
        flowy_inbox.check(event, "f")


class FakeGh:
    """A gh runner: `pr view` answers `view`, `api graphql` answers `graph`; a callable or an exception is raised."""

    def __init__(self, view_=None, graph=None, fail=None):
        self.view, self.graph, self.fail, self.calls = view_ if view_ is not None else view(), graph or threads(), fail, []
        self.pages = 0

    def __call__(self, args, cwd, timeout):
        self.calls.append({"args": list(args), "cwd": cwd, "timeout": timeout})
        if self.fail:
            raise self.fail
        body = self.view
        if args[0] != "pr":
            body = self.graph[self.pages] if isinstance(self.graph, list) else self.graph
            self.pages += 1
        return (0, body if isinstance(body, str) else json.dumps(body), "")


class PollTest(CommandsCase):
    def setUp(self):
        super().setUp()
        self.repo = self.fdir / "repo"
        self.repo.mkdir()
        (self.fdir / "inbox").mkdir()
        self.state_path = self.fdir / "state.json"
        write_state(self.fdir, {"feature": "f", "repo": str(self.repo),
                                "tasks": {"3": {"attempt": 2, "pr": 7, "stage": "pr-review"}}})

    def inbox(self):
        return sorted(os.listdir(self.fdir / "inbox"))

    def test_a_poll_writes_one_pr_state_input_with_the_attempt_of_the_task(self):
        gh = FakeGh(view(statusCheckRollup=[run_("lint", "FAILURE")]), threads(False, True))
        written = flowy_commands.poll(self.fdir, "3", 7, gh, now=NOW)
        files = self.inbox()
        self.assertEqual(len(files), 1)
        event = json.loads((self.fdir / "inbox" / files[0]).read_text())
        self.assertEqual((event["type"], event["task"], event["attempt"], event["feature"]), ("pr-state", "3", 2, "f"))
        self.assertEqual(event["data"], {"pr": 7, "state": "open", "head": "h1", "ci": "failed", "unresolved": 1,
                                         "base": "epic/x", "draft": True, "review": ""})
        self.assertEqual(written, event["id"])
        view_call = gh.calls[0]
        self.assertEqual(view_call["args"][:3], ["pr", "view", "7"])
        self.assertEqual(view_call["args"][3:], ["--json", flowy_commands.VIEW_FIELDS])
        self.assertIn("baseRefName,isDraft,reviewDecision", flowy_commands.VIEW_FIELDS)
        self.assertEqual(view_call["cwd"], str(self.repo))
        self.assertGreater(view_call["timeout"], 0)

    def test_the_threads_follow_the_pages(self):
        gh = FakeGh(graph=[threads(True, more=True, cursor="c9"), threads(False, False)])
        flowy_commands.poll(self.fdir, "3", 7, gh, now=NOW)
        calls = [c["args"] for c in gh.calls if c["args"][0] == "api"]
        self.assertEqual(len(calls), 2)
        self.assertNotIn("c=c9", calls[0])
        self.assertIn("c=c9", calls[1])
        event = json.loads((self.fdir / "inbox" / self.inbox()[0]).read_text())
        self.assertEqual(event["data"]["unresolved"], 2)

    def test_a_merged_pull_request_asks_for_no_threads(self):
        gh = FakeGh(view(state="MERGED"))
        flowy_commands.poll(self.fdir, "3", 7, gh, now=NOW)
        self.assertEqual([c["args"][0] for c in gh.calls], ["pr"])
        event = json.loads((self.fdir / "inbox" / self.inbox()[0]).read_text())
        self.assertEqual((event["data"]["state"], event["data"]["unresolved"]), ("merged", 0))

    def test_the_same_observation_twice_is_one_input(self):
        for _ in range(2):
            flowy_commands.poll(self.fdir, "3", 7, FakeGh(), now=NOW)
        self.assertEqual(len(self.inbox()), 1)

    def test_a_gh_failure_writes_nothing_and_changes_no_state(self):
        before = self.state_path.read_text()
        bad = [("timeout", FakeGh(fail=subprocess.TimeoutExpired("gh", 5))),
               ("no gh", FakeGh(fail=FileNotFoundError("gh"))),
               ("not json", FakeGh(view_="<html>rate limited</html>")),
               ("json that is not an object", FakeGh(view_="[1]")),
               ("missing pr", lambda args, cwd, timeout: (1, "", "Could not resolve to a PullRequest")),
               ("threads not json", FakeGh(graph="oops")),
               ("threads with errors", FakeGh(graph={"errors": [{"message": "x"}]}))]
        for name, gh in bad:
            with self.subTest(name), self.assertRaises(flowy_commands.PollError):
                flowy_commands.poll(self.fdir, "3", 7, gh, now=NOW)
        self.assertEqual(self.inbox(), [])
        self.assertEqual(self.state_path.read_text(), before)

    def test_a_task_or_repo_that_is_not_there_writes_nothing(self):
        with self.assertRaises(flowy_commands.PollError):
            flowy_commands.poll(self.fdir, "9", 7, FakeGh(), now=NOW)
        write_state(self.fdir, {"feature": "f", "repo": str(self.fdir / "gone"), "tasks": {"3": {"attempt": 2}}})
        with self.assertRaises(flowy_commands.PollError):
            flowy_commands.poll(self.fdir, "3", 7, FakeGh(), now=NOW)
        self.assertEqual(self.inbox(), [])

    def test_the_helper_exits_non_zero_with_one_log_line_and_retries_later(self):
        boom = FakeGh(fail=subprocess.TimeoutExpired("gh", 5))
        argv = ["poll-pr", str(self.fdir), "3", "7"]
        err = io.StringIO()
        with mock.patch.object(flowy_commands, "make_gh", return_value=boom), contextlib.redirect_stderr(err):
            self.assertEqual(flowy_commands.main(argv), 1)
        self.assertEqual(len(err.getvalue().strip().splitlines()), 1, err.getvalue())
        self.assertIn("timed out", err.getvalue())
        self.assertEqual(self.inbox(), [])
        with mock.patch.object(flowy_commands, "make_gh", return_value=FakeGh()):  # the next poll retries
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                self.assertEqual(flowy_commands.main(argv), 0)
        self.assertEqual(len(self.inbox()), 1)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(flowy_commands.main(["poll-pr", str(self.fdir), "bad/task", "7"]), 2)


class FeaturePrTest(CommandsCase):
    def setUp(self):
        super().setUp()
        write_state(self.fdir, {
            "feature": "f", "branch": "feature/x", "github_repo": "o/r", "stage": "in-progress",
            "tasks": {"1": {"stage": "merged", "issue": 5}, "2": {"stage": "todo"}}})

    def test_the_script_runs_with_the_feature_folder_and_its_last_line_is_kept(self):
        calls = []

        def fake(argv, timeout):
            calls.append((argv, timeout))
            return 0, "FEATURE-PR-OK #9 draft\n", ""
        self.assertEqual(flowy_commands.feature_pr(self.fdir, run=fake), "FEATURE-PR-OK #9 draft")
        self.assertEqual(calls[0][0][-2:], [str(BIN / "flowy-feature-pr"), str(self.fdir)])
        self.assertGreater(calls[0][1], 0)

    def test_nothing_to_do_runs_nothing(self):
        write_state(self.fdir, {"feature": "f", "branch": "b", "github_repo": "o/r",
                                                          "tasks": {"1": {"stage": "todo"}}})
        called = []
        self.assertIn("skip", flowy_commands.feature_pr(self.fdir, run=lambda a, t: called.append(a)))
        self.assertEqual(called, [])

    def test_feature_pr_runs_of_one_feature_never_overlap(self):
        import fcntl
        write_state(self.fdir, {"feature": "f", "branch": "b", "github_repo": "o/r", "tasks": {"1": {"stage": "todo"}}})
        called = []
        fd = os.open(flowy_commands.feature_pr_lock(self.fdir), os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)  # another helper (maybe of an earlier coordinator) runs
            with self.assertRaises(flowy_commands.PollError) as caught:
                flowy_commands.feature_pr(self.fdir, run=lambda a, t: called.append(a), wait=0.3)
            self.assertIn("lock", str(caught.exception))
        finally:
            os.close(fd)
        self.assertEqual(called, [])
        self.assertIn("skip", flowy_commands.feature_pr(self.fdir, run=lambda a, t: called.append(a), wait=0.3))

    def test_a_failure_or_a_timeout_raises_and_changes_no_state(self):
        before = (self.fdir / "state.json").read_text()  # raw-state-ok

        def timed_out(argv, timeout):
            raise subprocess.TimeoutExpired("x", timeout)
        for name, run in (("exit 1", lambda a, t: (1, "FEATURE-PR-FAILED gh down\n", "")),
                          ("timeout", timed_out), ("no python", lambda a, t: (_ for _ in ()).throw(OSError("x")))):
            with self.subTest(name), self.assertRaises(flowy_commands.PollError):
                flowy_commands.feature_pr(self.fdir, run=run)
        self.assertEqual((self.fdir / "state.json").read_text(), before)  # raw-state-ok
        self.assertEqual(sorted(os.listdir(self.fdir)), ["state.json", "state.local.json"])


if __name__ == "__main__":
    unittest.main()
