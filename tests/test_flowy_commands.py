"""bin/flowy_commands.py: the commands of step() on plain data, with a fake process runner (docs/coordinator.md
section 4). Nothing here starts a process or sleeps."""
import json
import os
import pathlib
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN

sys.path.insert(0, str(BIN))
import flowy_commands  # noqa: E402
import flowy_events  # noqa: E402
import flowy_inbox  # noqa: E402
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
        (self.fdir / "state.json").write_text(json.dumps({"feature": "f", "tasks": {"1": {"attempt": 1, "flow": flow}}}))
        return flow

    def test_a_script_kind_gets_its_own_argv_and_cwd_built_inside_the_wrapper(self):
        self.write_state()
        spec = {"argv": ["step", "check"], "cwd": str(self.fdir)}
        with mock.patch.object(flowy_tick_spec, "build_spec", return_value=spec) as build:
            argv, env, cwd = flowy_commands.prepare_agent(self.fdir, "1", ACTION)
        self.assertEqual((argv, cwd), (["step", "check"], str(self.fdir)))
        self.assertEqual(build.call_args.args[1:3], ("1", {"id": ACTION, "kind": "check", "status": "pending",
                                                          "timeout": 1800, "name": "lint"}))

    def test_a_spec_that_cannot_be_built_exits_non_zero_with_a_message(self):
        self.write_state("implement")
        with mock.patch.object(flowy_tick_spec, "build_spec", side_effect=ValueError("no worktree recorded for the task")), \
                mock.patch("sys.stderr") as err, self.assertRaises(SystemExit) as stop:
            flowy_commands.exec_agent(self.fdir, "1", ACTION)
        self.assertNotEqual(stop.exception.code, 0)
        self.assertIn("no worktree recorded", "".join(c.args[0] for c in err.write.call_args_list))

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
    def test_notify_only_logs(self):
        flowy_commands.run({"id": "x.c1", "type": "notify", "task": "1", "need": {"id": "q1", "text": "which?"}},
                           self.ctx, state())
        self.assertEqual((len(self.lines), self.runner.started), (1, []))
        self.assertIn("q1", self.lines[0])

    def test_poll_pr_cleanup_and_unknown_commands_are_logged_and_done_never_raised(self):
        commands = [{"id": "p.c0", "type": "poll-pr", "task": "1", "pr": 7},
                    {"id": "p.c1", "type": "cleanup", "task": "1", "what": "worktree"},
                    {"id": "p.c2", "type": "teleport", "task": "1"}]
        done = flowy_commands.run_all(commands, self.ctx, state())
        self.assertEqual(done, ["p.c0", "p.c1", "p.c2"])
        self.assertEqual(len(self.lines), 3)
        self.assertIn("not implemented", self.lines[0])
        self.assertIn("unknown type", self.lines[2])
        self.assertEqual(self.runner.started, [])


class NoWaitTest(CommandsCase):
    def test_no_command_waits_for_a_process(self):
        commands = [launch_cmd(), {"id": "s", "type": "stop", "task": "1", "action": ACTION},
                    {"id": "o", "type": "outcome", "task": "1", "input": "sc-1", "ok": True},
                    {"id": "n", "type": "notify", "task": "1", "need": {"id": "q"}},
                    {"id": "p", "type": "poll-pr", "task": "1", "pr": 1},
                    {"id": "c", "type": "cleanup", "task": "1", "what": "session"}]
        boom = AssertionError("a command ran or waited for a process")
        with mock.patch("subprocess.run", side_effect=boom), mock.patch("subprocess.Popen", side_effect=boom), \
                mock.patch("subprocess.check_output", side_effect=boom), mock.patch("time.sleep", side_effect=boom):
            self.assertEqual(flowy_commands.run_all(commands, self.ctx, state()), ["t1-a1-9a0c1d2e3f405162.0", "s", "o", "n", "p", "c"])
        self.assertEqual(len(self.runner.started), 2)  # the launch and the stop, each started and forgotten


if __name__ == "__main__":
    unittest.main()
