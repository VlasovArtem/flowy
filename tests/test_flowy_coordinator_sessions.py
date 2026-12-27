"""The coordinator engine in agterm (task 8): `flowy-exec run` shows each action as a companion of the task's session.

`agtermctl` is the stub of tests/test_flowy_action_session.py on PATH: it logs its argv and keeps a session tree in
a file. The wrapper keeps the process group, the exit code, result.json and the input; the session only shows the
output (ADR 0044, docs/runtime.md)."""
import contextlib
import io
import json
import os
import pathlib
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

from tests.helpers import BIN, write_exec
from tests.test_flowy_action_session import AGTERMCTL_STUB
from tests.test_flowy_exec import ACTION, EXEC, WAIT, X, ExecCase, launch, wait_for

sys.path.insert(0, str(BIN))
import flowy_actions  # noqa: E402
import flowy_commands  # noqa: E402
import flowy_events  # noqa: E402
import flowy_inbox  # noqa: E402

ACTION2 = "t1-a2-9a0c1d2e3f405162.0"
HELLO = "hello-from-the-agent"


def input_of(event):
    return {k: v for k, v in event.items() if k != "ts"}


class FakeRunner:
    def __init__(self):
        self.started = []

    def start(self, argv, cwd=None, log=None):
        self.started.append([str(a) for a in argv])
        return 1


class SessionCase(ExecCase):
    def setUp(self):
        super().setUp()
        self.stub = self.root / "stub"
        self.stub.mkdir()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        write_exec(self.bin / "agtermctl", AGTERMCTL_STUB)
        self.addCleanup(self.kill_stub_sessions)

    def kill_stub_sessions(self):
        pids = self.stub / "pids"
        for pid in pids.read_text().split() if pids.exists() else []:
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(int(pid), signal.SIGKILL)

    def spawn(self, command, *extra, env=None, **kw):
        """The wrapper with exactly `env` (the real environment may be inside agterm), outside agterm by default."""
        path = self.root / f"launch{len(self.procs)}.json"
        path.write_text(json.dumps(command))
        p = subprocess.Popen([sys.executable, EXEC, "run", str(self.fdir), str(path), *extra],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             env=env if env is not None else self.outside(), **kw)
        self.procs.append(p)
        return p

    def write_state(self, open_=True, ids=(ACTION,)):
        entries = [{"kind": "check", "id": a, "status": "pending", "timeout": 10, "name": "lint"} for a in ids]
        state = {"feature": "feat", "tasks": {"1": {"attempt": 1, "stage": "implementation", "flow": {
            "attempt": 1, "step": "check", "open": entries if open_ else []}}}}
        self.fdir.mkdir(parents=True, exist_ok=True)
        (self.fdir / "state.json").write_text(json.dumps(state))

    def agterm(self, **extra):
        """The environment of a wrapper inside agterm, with the stub first on PATH."""
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AGTERM", "FLOWY_RUNTIME", "STUB_"))}
        env.update(AGTERM_ENABLED="1", AGTERM_WINDOW_ID="W1", STUB_DIR=str(self.stub),
                   PATH=f"{self.bin}{os.pathsep}{env['PATH']}", FLOWY_AGTERMCTL_TIMEOUT="3")
        env.update(extra)
        return env

    def outside(self):
        env = self.agterm()
        for key in ("AGTERM_ENABLED", "AGTERM_WINDOW_ID"):
            del env[key]
        return env

    def calls(self, *verb):
        log = self.stub / "calls.jsonl"
        rows = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return [r["argv"] for r in rows if r["argv"][:len(verb)] == list(verb)]

    def tree(self):
        path = self.stub / "tree.json"
        return json.loads(path.read_text()) if path.exists() else []

    def tick_lines(self):
        path = self.fdir / "tasks" / "1" / ".run" / "tick.log"
        return path.read_text().splitlines() if path.exists() else []

    def exec_lines(self):
        return [line for line in self.tick_lines() if "flowy-exec" in line]

    def flag(self, argv, name):
        return argv[argv.index(name) + 1]

    def folder_of(self, action):
        return flowy_actions.action_dir(self.fdir, "1", action)

    def session_of(self, action=ACTION):
        return flowy_actions.read_session(self.folder_of(action))

    def say_agent(self, tail="pass"):
        return self.agent(f"print({HELLO!r}, flush=True)\n{tail}")


class AgtermOffTest(SessionCase):
    def test_without_agterm_no_agtermctl_call_is_made_and_nothing_is_logged(self):
        code, out, err = self.run_exec(launch(self.say_agent()), env=self.outside())
        self.assertEqual(code, 0, err)
        self.assertEqual(len(self.inputs()), 1)
        self.assertFalse((self.stub / "calls.jsonl").exists(), (self.stub / "calls.jsonl").read_text() if (self.stub / "calls.jsonl").exists() else "")
        self.assertEqual(self.tick_lines(), [])
        self.assertIsNone(self.session_of())

    def test_the_harness_runtime_makes_no_session_inside_agterm(self):
        code, out, err = self.run_exec(launch(self.say_agent()), env=self.agterm(FLOWY_RUNTIME="harness"))
        self.assertEqual(code, 0, err)
        self.assertFalse((self.stub / "calls.jsonl").exists(), (self.stub / "calls.jsonl").read_text() if (self.stub / "calls.jsonl").exists() else "")


class CompanionTest(SessionCase):
    def test_the_action_is_a_companion_of_the_task_session_and_shows_its_output(self):
        release = self.root / "release"
        agent = self.say_agent(f"import time\nwhile not __import__('os').path.exists({str(release)!r}): time.sleep(0.02)")
        p = self.spawn(launch(agent), env=self.agterm())
        sess = wait_for(lambda: (self.session_of() or {}).get("id") and self.session_of())
        news = self.calls("session", "new")
        self.assertEqual(len(news), 2)
        parent, companion = news
        self.assertNotIn("--parent", parent)
        self.assertEqual(self.flag(parent, "--name"), "feat#1")
        self.assertEqual(self.flag(companion, "--parent"), "S-1")
        self.assertEqual(self.flag(companion, "--name"), flowy_actions.session_name("feat", "1", 1, "check"))
        self.assertEqual(sess["id"], "S-2")
        self.assertIn("flowy-exec", self.flag(companion, "--command"))
        self.assertIn("view", self.flag(companion, "--command"))
        wait_for(lambda: HELLO in ((self.stub / "S-2.log").read_text() if (self.stub / "S-2.log").exists() else ""))
        self.assertEqual({s["name"] for s in self.tree()}, {"feat#1", flowy_actions.session_name("feat", "1", 1, "check")})
        release.write_text("")
        p.communicate(timeout=WAIT)
        (event,) = self.inputs()
        self.assertEqual(event["data"]["type"], "agent-exited")
        self.assertEqual(event["data"]["data"]["code"], 0)

    def test_the_wrapper_keeps_the_group_and_the_exit_code(self):
        p = self.spawn(launch(self.agent("import time; time.sleep(60)")), env=self.agterm())
        pid = self.pid_of_agent()
        record = flowy_actions.process_record(self.folder)
        self.assertEqual(os.getpgid(pid), pid)
        self.assertEqual(record["wrapper"], p.pid)
        os.killpg(pid, signal.SIGTERM)
        p.communicate(timeout=WAIT)
        (event,) = self.inputs()
        self.assertEqual(event["data"]["data"]["signal"], "SIGTERM")

    def test_the_input_is_the_same_inside_and_outside_a_session(self):
        cases = {
            "result": (launch(self.agent("import os, json; open(os.environ['FLOWY_RESULT'], 'w').write("
                                         "json.dumps({'type': 'checks-failed', 'data': {'failed': ['lint']}}))")), None),
            "exit": (launch(self.agent("import sys; sys.exit(3)")), None),
            "timeout": (launch(self.agent("import time; time.sleep(60)"), timeout=1, grace=0.2), None),
        }
        for name, (command, _) in cases.items():
            with self.subTest(case=name):
                inside = self.root / f"in-{name}" / "feat"
                outside = self.root / f"out-{name}" / "feat"
                seen = {}
                for where, env in ((inside, self.agterm()), (outside, self.outside())):
                    self.fdir, self.inbox = where, where / "inbox"
                    self.write_state()
                    self.folder = flowy_actions.action_dir(where, "1", ACTION)
                    code, out, err = self.run_exec(command, env=env)
                    self.assertEqual(code, 0, err)
                    self.assertTrue(out.startswith("REPORTED "), out)
                    (event,) = self.inputs()
                    seen[where] = (input_of(event), out)
                self.assertEqual(seen[inside], seen[outside])
        self.assertTrue(self.calls("session", "new"))


class NoSessionTest(SessionCase):
    def outside_input(self):
        other = self.root / "plain" / "feat"
        other.mkdir(parents=True)
        (other / "state.json").write_text((self.fdir / "state.json").read_text())
        path = self.root / "launch-plain.json"
        path.write_text(json.dumps(launch(self.say_agent())))
        r = subprocess.run([sys.executable, EXEC, "run", str(other), str(path)], env=self.outside(), text=True,
                           capture_output=True, timeout=WAIT, stdin=subprocess.DEVNULL)
        self.assertEqual(r.returncode, 0, r.stderr)
        return input_of(flowy_inbox.read(flowy_inbox.list_inputs(other / "inbox")[0]))

    def assert_runs_without_a_session(self, env):
        code, out, err = self.run_exec(launch(self.say_agent()), env=env)
        self.assertEqual(code, 0, err)
        (event,) = self.inputs()
        self.assertEqual(input_of(event), self.outside_input())
        self.assertIn(HELLO, (self.folder / "output.log").read_text())
        lines = self.exec_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("no agterm session", lines[0])
        self.assertEqual(self.tree(), [])

    def test_a_refused_session_runs_the_action_without_one(self):
        self.assert_runs_without_a_session(self.agterm(STUB_NEW="fail"))

    def test_a_missing_agtermctl_runs_the_action_without_a_session(self):
        env = self.agterm(PATH="/usr/bin:/bin:/usr/sbin:/sbin")
        self.assert_runs_without_a_session(env)

    def test_a_hanging_agtermctl_is_bounded_by_the_timeout(self):
        hang = self.root / "hang"
        hang.mkdir()
        write_exec(hang / "agtermctl", "#!/bin/sh\nexec sleep 30\n")
        started = time.monotonic()
        self.assert_runs_without_a_session(self.agterm(PATH=f"{hang}{os.pathsep}/usr/bin:/bin:/usr/sbin:/sbin",
                                                       FLOWY_AGTERMCTL_TIMEOUT="1"))
        self.assertLess(time.monotonic() - started, 20)

    def test_a_refused_companion_falls_back_to_a_top_level_session(self):
        code, out, err = self.run_exec(launch(self.say_agent()), env=self.agterm(STUB_NEW="fail-parent"))
        self.assertEqual(code, 0, err)
        news = self.calls("session", "new")
        self.assertEqual(["--parent" in n for n in news], [False, True, False])
        self.assertEqual(len(self.inputs()), 1)


class LoopTest(SessionCase):
    def test_launch_makes_no_agtermctl_call_in_the_loop(self):
        runner = FakeRunner()
        ctx = flowy_commands.Context(self.fdir, runner=runner, log=lambda line: None,
                                     build=lambda *a: {"argv": ["true"], "cwd": str(self.fdir)})
        state = json.loads((self.fdir / "state.json").read_text())
        cmd = {"id": "c1", "type": "launch", "task": "1", "attempt": 1, "action": ACTION, "kind": "check",
               "timeout": 5}
        with mock.patch.dict(os.environ, self.agterm(STUB_NEW="fail"), clear=True):
            flowy_commands.run(cmd, ctx, state)
        self.assertEqual(len(runner.started), 1)
        self.assertEqual(runner.started[0][3:5], ["run", str(self.fdir)])
        self.assertFalse((self.stub / "calls.jsonl").exists(), (self.stub / "calls.jsonl").read_text() if (self.stub / "calls.jsonl").exists() else "")

    def test_a_slow_agtermctl_does_not_delay_the_loop(self):
        hang = self.root / "hang"
        hang.mkdir()
        write_exec(hang / "agtermctl", "#!/bin/sh\nexec sleep 30\n")
        runner = FakeRunner()
        ctx = flowy_commands.Context(self.fdir, runner=runner, log=lambda line: None,
                                     build=lambda *a: {"argv": ["true"], "cwd": str(self.fdir)})
        state = json.loads((self.fdir / "state.json").read_text())
        cmds = [{"id": "c1", "type": "launch", "task": "1", "attempt": 1, "action": ACTION, "kind": "check",
                 "timeout": 5},
                {"id": "c2", "type": "cleanup", "task": "1", "what": "session"}]
        started = time.monotonic()
        with mock.patch.dict(os.environ, self.agterm(PATH=f"{hang}{os.pathsep}{os.environ['PATH']}"), clear=True):
            flowy_commands.run_all(cmds, ctx, state)
        self.assertLess(time.monotonic() - started, 2)
        self.assertEqual(len(runner.started), 2)


class CloseTest(SessionCase):
    def closed_ids(self):
        return [self.flag(c, "--target") for c in self.calls("session", "close")]

    def test_the_companion_is_closed_when_the_action_ends(self):
        code, out, err = self.run_exec(launch(self.say_agent()), env=self.agterm())
        self.assertEqual(code, 0, err)
        self.assertEqual(self.closed_ids(), ["S-2"])
        self.assertEqual([s["id"] for s in self.tree()], ["S-1"])  # the task session stays until the task ends
        self.assertTrue(self.session_of()["closed"])

    def test_the_companion_is_closed_after_a_timeout(self):
        code, out, err = self.run_exec(launch(self.agent("import time; time.sleep(60)"), timeout=1, grace=0.2),
                                       env=self.agterm())
        self.assertEqual(code, 0, err)
        self.assertEqual(self.closed_ids(), ["S-2"])
        self.assertTrue(self.inputs()[0]["data"]["data"]["timeout"])

    def test_the_companion_is_closed_after_a_stop(self):
        p = self.spawn(launch(self.agent("import time; time.sleep(60)")), env=self.agterm())
        wait_for(lambda: (self.session_of() or {}).get("id"))
        self.pid_of_agent()
        r = subprocess.run([sys.executable, EXEC, "stop", str(self.folder), "--grace", "0.2"], capture_output=True,
                           text=True, timeout=WAIT, env=self.agterm())
        self.assertEqual(r.stdout.strip(), "stopped", r.stderr)
        p.communicate(timeout=WAIT)
        self.assertEqual(self.closed_ids(), ["S-2"])
        self.assertTrue(self.inputs()[0]["data"]["data"]["stopped"])

    def test_a_failing_close_is_logged_and_does_not_change_the_report(self):
        (self.stub / "close-fails").write_text("99")
        code, out, err = self.run_exec(launch(self.say_agent()), env=self.agterm())
        self.assertEqual(code, 0, err)
        (event,) = self.inputs()
        self.assertEqual(event["data"]["data"], {"code": 0})
        lines = self.exec_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("not closed", lines[0])
        self.assertFalse(self.session_of().get("closed"))

    def test_closing_a_session_that_is_gone_is_a_no_op(self):
        folder = self.folder_of(ACTION)
        folder.mkdir(parents=True, exist_ok=True)
        record = {"name": "feat#1.1 check", "id": "S-9", "closed": False, "window": "W1"}
        logged = []
        with mock.patch.dict(os.environ, self.agterm(), clear=True):
            flowy_actions.TREES.clear()
            flowy_actions.close_session(folder, record, logged.append)
        self.assertEqual(logged, [])

    def test_the_task_session_is_closed_by_the_cleanup_helper(self):
        task_dir = self.fdir / "tasks" / "1"
        (self.stub / "tree.json").write_text(json.dumps([{"id": "S-1", "name": "feat#1", "pid": 0}]))
        (task_dir / ".run").mkdir(parents=True)
        (task_dir / ".run" / "task-session.json").write_text(json.dumps(
            {"id": "S-1", "name": "feat#1", "window": "W1", "closed": False}))
        with mock.patch.dict(os.environ, self.agterm(), clear=True), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(flowy_commands.main(["close-session", str(self.fdir), "1"]), 0)
            flowy_actions.TREES.clear()
            self.assertEqual(flowy_commands.main(["close-session", str(self.fdir), "1"]), 0)  # again: a no-op
        self.assertEqual(self.tree(), [])
        self.assertEqual(self.closed_ids(), ["S-1"])
        self.assertTrue(flowy_actions.read_task_session(task_dir)[0]["closed"])

    def test_a_failing_task_close_is_logged_and_exits_zero(self):
        task_dir = self.fdir / "tasks" / "1"
        (self.stub / "tree.json").write_text(json.dumps([{"id": "S-1", "name": "feat#1", "pid": 0}]))
        (self.stub / "close-fails").write_text("99")
        (task_dir / ".run").mkdir(parents=True)
        (task_dir / ".run" / "task-session.json").write_text(json.dumps(
            {"id": "S-1", "name": "feat#1", "window": "W1", "closed": False}))
        with mock.patch.dict(os.environ, self.agterm(), clear=True), contextlib.redirect_stdout(io.StringIO()):
            flowy_actions.TREES.clear()
            self.assertEqual(flowy_commands.main(["close-session", str(self.fdir), "1"]), 0)
        self.assertIn("not closed", "\n".join(self.tick_lines()))

    def test_a_malformed_record_never_fails_the_helper(self):
        task_dir = self.fdir / "tasks" / "1"
        for text in ("not json", "[]", json.dumps({"name": 3, "id": ["x"]}), json.dumps({"name": "n", "window": 5})):
            with self.subTest(text):
                folder = self.folder_of(ACTION)
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "session.json").write_text(text)
                (task_dir / ".run" / "task-session.json").write_text(text)
                with mock.patch.dict(os.environ, self.agterm(), clear=True), contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(flowy_commands.main(["close-session", str(self.fdir), "1"]), 0)

    def test_an_unexpected_error_in_the_helper_is_a_log_line_and_exit_zero(self):
        (self.fdir / "tasks" / "1" / ".run").mkdir(parents=True)
        with mock.patch.dict(os.environ, self.agterm(), clear=True), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch.object(flowy_actions, "close_task_session", side_effect=RuntimeError("boom")):
            self.assertEqual(flowy_commands.main(["close-session", str(self.fdir), "1"]), 0)
        self.assertIn("boom", "\n".join(self.tick_lines()))

    def test_a_wrapper_killed_with_sigkill_has_its_companion_closed_by_the_helper(self):
        p = self.spawn(launch(self.agent("import time; time.sleep(60)")), env=self.agterm())
        wait_for(lambda: (self.session_of() or {}).get("id"))
        pid = self.pid_of_agent()
        p.kill()
        p.communicate(timeout=WAIT)
        os.killpg(pid, signal.SIGKILL)
        wait_for(lambda: flowy_actions.group_state(self.folder) == "gone")
        self.assertEqual(self.closed_ids(), [])  # the wrapper never got to close it
        with mock.patch.dict(os.environ, self.agterm(), clear=True), contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(flowy_commands.main(["close-session", str(self.fdir), "1"]), 0)
        self.assertEqual(sorted(self.closed_ids()), ["S-1", "S-2"])
        self.assertEqual(self.tree(), [])

    def test_the_helper_waits_for_a_live_wrapper_before_it_closes_the_task_session(self):
        release = self.root / "release"
        agent = self.agent(f"import os, time\nwhile not os.path.exists({str(release)!r}): time.sleep(0.02)")
        p = self.spawn(launch(agent), env=self.agterm())
        wait_for(lambda: (self.session_of() or {}).get("id"))
        done = []

        def helper():
            with mock.patch.dict(os.environ, self.agterm(), clear=True):
                flowy_actions.task_close_wait(self.fdir, "1", self.fdir / "tasks" / "1", lambda t: None, tries=30)
            done.append(True)
        thread = threading.Thread(target=helper, daemon=True)
        thread.start()
        time.sleep(2.5)
        self.assertEqual(done, [])
        self.assertNotIn("S-1", self.closed_ids())
        release.write_text("")
        p.communicate(timeout=WAIT)
        thread.join(WAIT)
        self.assertEqual(done, [True])
        self.assertIn("S-1", self.closed_ids())
        self.assertTrue(flowy_actions.read_task_session(self.fdir / "tasks" / "1")[0]["closed"])

    def test_the_cleanup_command_starts_a_helper_and_does_not_wait(self):
        runner = FakeRunner()
        ctx = flowy_commands.Context(self.fdir, runner=runner, log=lambda line: None)
        cmd = {"id": "k1", "type": "cleanup", "task": "1", "what": "session"}
        with mock.patch.dict(os.environ, self.outside(), clear=True):  # not inside agterm: nothing to close
            flowy_commands.run(cmd, ctx, {})
        self.assertEqual(runner.started, [])
        with mock.patch.dict(os.environ, self.agterm(), clear=True):
            flowy_commands.run(cmd, ctx, {})
        (argv,) = runner.started
        self.assertEqual(argv[1:3], ["-I", str(BIN / "flowy_commands.py")])
        self.assertEqual(argv[3:], ["close-session", str(self.fdir), "1"])

    def test_the_cleanup_of_a_worktree_is_still_not_started_here(self):
        runner, logged = FakeRunner(), []
        ctx = flowy_commands.Context(self.fdir, runner=runner, log=logged.append)
        flowy_commands.run({"id": "k2", "type": "cleanup", "task": "1", "what": "worktree"}, ctx, {})
        self.assertEqual(runner.started, [])


class RestartTest(SessionCase):
    def test_a_later_action_reuses_the_recorded_task_session(self):
        self.write_state(ids=(ACTION, ACTION2))
        for action in (ACTION, ACTION2):
            code, out, err = self.run_exec(launch(self.say_agent(), action=action, id=action), env=self.agterm())
            self.assertEqual(code, 0, err)
        news = self.calls("session", "new")
        self.assertEqual(len(news), 3)  # the task session once, one companion for each action
        self.assertEqual([self.flag(n, "--parent") for n in news[1:]], ["S-1", "S-1"])
        self.assertEqual(json.loads((self.fdir / "tasks" / "1" / ".run" / "task-session.json").read_text())["id"], "S-1")
        self.assertEqual(len(self.inputs()), 2)


class CompanionRobustnessTest(SessionCase):
    def held(self):
        self.folder.mkdir(parents=True, exist_ok=True)
        return {"folder": self.folder, "attempt": 1, "action": {"kind": "check", "id": ACTION}}

    def test_a_thread_that_cannot_start_leaves_the_action_running_without_a_session(self):
        with mock.patch.dict(os.environ, self.agterm(), clear=True), \
                mock.patch("threading.Thread.start", side_effect=RuntimeError("can't start new thread")):
            companion = X.Companion(self.fdir, "1", self.held(), {})
            companion.close()
        self.assertIsNone(companion.thread)
        lines = self.exec_lines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("no agterm session", lines[0])
        self.assertIn("RuntimeError", lines[0])

    def test_the_whole_run_reports_when_the_thread_cannot_start(self):
        with mock.patch.dict(os.environ, self.agterm(), clear=True), \
                mock.patch("threading.Thread.start", side_effect=RuntimeError("no thread")), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = X.run(self.fdir, launch(self.say_agent()), 0.2)
        self.assertEqual(code, 0)
        self.assertEqual(len(self.inputs()), 1)
        self.assertFalse((self.stub / "calls.jsonl").exists())

    def test_a_thread_that_is_still_running_after_the_wait_is_logged(self):
        with mock.patch.dict(os.environ, self.outside(), clear=True):
            companion = X.Companion(self.fdir, "1", self.held(), {})
        release = threading.Event()
        companion.thread = threading.Thread(target=release.wait, daemon=True)
        companion.thread.start()
        self.addCleanup(release.set)
        companion.JOIN = 0.05
        with mock.patch.object(X, "close_session"):
            companion.close()
        self.assertIn("companion thread still running", "\n".join(self.exec_lines()))

    def test_an_agent_that_ends_before_the_session_exists_still_gets_it_closed(self):
        slow = self.root / "slow"
        slow.mkdir()
        write_exec(slow / "agtermctl", f"#!/bin/sh\nsleep 1\nexec {self.bin / 'agtermctl'} \"$@\"\n")
        code, out, err = self.run_exec(launch(self.say_agent()),
                                       env=self.agterm(PATH=f"{slow}{os.pathsep}{os.environ['PATH']}"))
        self.assertEqual(code, 0, err)
        self.assertEqual([self.flag(c, "--target") for c in self.calls("session", "close")], ["S-2"])
        self.assertEqual([s["id"] for s in self.tree()], ["S-1"])
        self.assertTrue(self.session_of()["closed"])


class AgtermctlTimeoutTest(unittest.TestCase):
    def seen(self, value):
        got = []

        def run(argv, **kw):
            got.append(kw["timeout"])
            return subprocess.CompletedProcess(argv, 0, "", "")
        with mock.patch.dict(os.environ, {"FLOWY_AGTERMCTL_TIMEOUT": value}), mock.patch("subprocess.run", run):
            flowy_actions.agtermctl(["tree"], "")
        return got[0]

    def test_only_a_positive_number_shortens_the_limit(self):
        for value in ("0", "-3", "abc", "nan", "", "9999"):
            with self.subTest(value):
                self.assertEqual(self.seen(value), 5)
        self.assertEqual(self.seen("2"), 2)
        self.assertEqual(self.seen("0.5"), 0.5)


class ViewTest(SessionCase):
    def start_view(self, pid, started):
        p = subprocess.Popen([sys.executable, "-I", EXEC, "view", str(self.folder), str(pid), started],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
        self.procs.append(p)
        return p

    def sleeper(self):
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p, flowy_actions.start_time(p.pid)

    def test_it_follows_a_growing_file_until_the_wrapper_is_gone(self):
        self.folder.mkdir(parents=True)
        log = self.folder / "output.log"
        log.write_text("one\n")
        wrapper, started = self.sleeper()
        view = self.start_view(wrapper.pid, started)
        time.sleep(0.6)
        self.assertIsNone(view.poll())
        with open(log, "a") as f:
            f.write("two\n")
        time.sleep(0.6)
        wrapper.kill()
        wrapper.wait()
        out, err = view.communicate(timeout=WAIT)
        self.assertEqual((view.returncode, out), (0, b"one\ntwo\n"), err)

    def test_a_missing_output_log_is_waited_for_and_a_link_is_not_followed(self):
        self.folder.mkdir(parents=True)
        wrapper, started = self.sleeper()
        view = self.start_view(wrapper.pid, started)
        time.sleep(0.6)
        self.assertIsNone(view.poll())  # nothing to show yet, still waiting
        secret = self.root / "secret"
        secret.write_text("not for the page\n")
        (self.folder / "output.log").symlink_to(secret)
        time.sleep(0.6)
        wrapper.kill()
        wrapper.wait()
        out, err = view.communicate(timeout=WAIT)
        self.assertEqual((view.returncode, out), (0, b""), err)

    def test_an_empty_start_time_counts_as_gone_only_on_the_second_pass(self):
        self.folder.mkdir(parents=True)
        (self.folder / "output.log").write_text("x\n")
        sink = io.TextIOWrapper(io.BytesIO())
        with mock.patch.object(X, "start_time", side_effect=["", "S", "", ""]) as calls, \
                mock.patch.object(sys, "stdout", sink):
            self.assertEqual(X.view(self.folder, 4242, "S", poll=0.001), 0)
        self.assertEqual(calls.call_count, 4)  # "", S (alive again), "", "" (gone)
        sink.flush()
        self.assertEqual(sink.buffer.getvalue(), b"x\n")


if __name__ == "__main__":
    unittest.main()
