"""bin/flowy-exec: the action wrapper that reports to the inbox (docs/coordinator.md sections 2 and 4).

Pure parts (launch parsing, result classification, the envelope, the ownership check) are plain unit tests; the few
tests that start real processes use tiny python agents, short limits and bounded polls on files (ADR 0025)."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests.helpers import BIN
from tests.state_helper import write_state

sys.path.insert(0, str(BIN))
import flowy_actions  # noqa: E402
import flowy_events  # noqa: E402
import flowy_flow  # noqa: E402
import flowy_inbox  # noqa: E402
import flowy_wake  # noqa: E402

EXEC = str(BIN / "flowy-exec")
WAIT = 20
ACTION = "t1-a1-9a0c1d2e3f405162.0"
NOW = "2026-12-27T14:02:11"


def load_exec():
    loader = importlib.machinery.SourceFileLoader("flowy_exec_under_test", EXEC)
    spec = importlib.util.spec_from_loader("flowy_exec_under_test", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


X = load_exec()


def wait_for(condition, timeout=WAIT):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        value = condition()
        if value:
            return value
        time.sleep(0.02)
    raise AssertionError("condition not met in time")


def launch(argv, timeout=10, kind="check", **extra):
    return dict({"id": ACTION, "type": "launch", "task": "1", "attempt": 1, "action": ACTION, "kind": kind,
                 "name": "lint", "timeout": timeout, "argv": argv}, **extra)


class ParseLaunchTest(unittest.TestCase):
    def test_a_valid_launch_command(self):
        cmd = X.parse_launch(json.dumps(launch(["true"], timeout=1.5, grace=0.2, cwd="/")))
        self.assertEqual((cmd["action"], cmd["kind"], cmd["task"], cmd["timeout"], cmd["argv"]),
                         (ACTION, "check", "1", 1.5, ["true"]))
        self.assertEqual((cmd["grace"], cmd["cwd"]), (0.2, "/"))

    def test_a_bad_launch_command_is_refused(self):
        bad = [
            "not json", "[]", json.dumps(launch([])), json.dumps(launch("true")), json.dumps(launch([1])),
            json.dumps(launch(["true"], timeout=0)), json.dumps(launch(["true"], timeout=-1)),
            json.dumps(launch(["true"], timeout=True)), json.dumps(launch(["true"], timeout="5")),
            '{"action": "a", "task": "1", "kind": "check", "timeout": NaN, "argv": ["true"]}',
            json.dumps(launch(["true"], kind="nope")), json.dumps(launch(["true"], action="../x")),
            json.dumps(launch(["true"], task="../1")), json.dumps(dict(launch(["true"]), type="stop")),
            json.dumps(launch(["true"], grace=-1)),
        ]
        for text in bad:
            with self.subTest(text=text[:60]), self.assertRaises(flowy_actions.ActionError):
                X.parse_launch(text)


def status(code=0, sig=None, timeout=False, stopped=False):
    return {"code": code, "signal": sig, "timeout": timeout, "stopped": stopped}


def result(type_, data):
    return json.dumps({"type": type_, "data": data}).encode()


MINIMAL = {"question": {"k": 1, "text": "t"}, "blocked": {"text": "t"}, "step-failed": {"text": "t"},
           "red-invalid": {"reason": "r"}, "red-unjudged": {"text": "t"}, "visual-done": {"screens": [], "round": 1},
           "visual-failed": {"screens": [], "round": 1}, "checks-passed": {"result": "OK"},
           "checks-failed": {"failed": ["lint"]}, "fixed": {"unresolved": []}, "review-done": {"findings": []},
           "verified": {"verdicts": []}, "shipped": {"pr": 1}, "ci-failed": {"text": "t"},
           "signed-off": {"answer": "approve", "note": "n"}, "changes-requested": {"note": "n"},
           "final-checked": {"ok": True}, "decided": {"decision": "ask"}, "pr-fixed": {"changed": False}}


class AgentReportTest(unittest.TestCase):
    def test_a_valid_result_is_reported_as_it_is(self):
        self.assertEqual(X.agent_report("check", result("checks-failed", {"failed": ["lint"]}), status()),
                         ("checks-failed", {"failed": ["lint"]}))

    def test_a_valid_result_counts_whatever_the_exit_code(self):
        self.assertEqual(X.agent_report("check", result("checks-passed", {"result": "OK"}), status(code=3)),
                         ("checks-passed", {"result": "OK"}))

    def test_every_kind_accepts_its_own_types_only(self):
        for kind, types in flowy_flow.RESULTS.items():
            for type_ in types:
                with self.subTest(kind=kind, type=type_):
                    self.assertEqual(X.agent_report(kind, result(type_, MINIMAL.get(type_, {})), status())[0], type_)
            with self.subTest(kind=kind, type="agent-exited"):
                got = X.agent_report(kind, result("agent-exited", {}), status(code=4))
                self.assertEqual(got[0], "agent-exited")
                self.assertEqual(got[1]["code"], 4)
                self.assertIn("rejected", got[1])

    def test_data_that_breaks_its_schema_rule_is_agent_exited(self):
        for kind, type_, data, rejected in (
                ("decider", "decided", {"decision": "plan", "plan": {"answer": "x"}}, "data.answer: missing"),
                ("verify", "verified", {}, "data.verdicts: missing"),
                ("decider", "decided", {"decision": "SECRET"}, "data.decision: not an allowed value")):
            with self.subTest(rejected=rejected):
                type_got, got = X.agent_report(kind, result(type_, data), status(code=5))
                self.assertEqual(type_got, "agent-exited")
                self.assertEqual(got, {"code": 5, "rejected": rejected})
                self.assertNotIn("SECRET", json.dumps(got))

    def test_a_type_of_another_kind_is_agent_exited(self):
        type_, data = X.agent_report("check", result("shipped", {"pr": 1}), status(code=0))
        self.assertEqual(type_, "agent-exited")
        self.assertEqual(data["code"], 0)
        self.assertIn("not allowed", data["rejected"])

    def test_no_valid_result_is_agent_exited_with_the_code(self):
        wrong = [False, b"", b"not json", b"[]", b'{"type": "checks-passed"}',
                 b'{"type": "checks-passed", "data": [], }', b'{"type": 1, "data": {}}',
                 b'{"type": "checks-passed", "data": 5}',
                 b'{"type": "checks-passed", "data": {}, "extra": 1}',
                 b'{"type": "checks-passed", "data": {"text": "' + b"x" * 17000 + b'"}}']
        for raw in wrong:
            with self.subTest(raw=(raw or b"")[:40] if raw is not False else "unreadable"):
                type_, data = X.agent_report("check", raw, status(code=7))
                self.assertEqual((type_, data["code"]), ("agent-exited", 7))
        self.assertNotIn("rejected", X.agent_report("check", None, status(code=7))[1])  # no file: nothing refused
        self.assertIn("rejected", X.agent_report("check", False, status(code=7))[1])  # a file that cannot be read
        self.assertIn("rejected", X.agent_report("check", b"not json", status(code=7))[1])

    def test_a_result_over_the_input_limits_is_agent_exited(self):
        long_text = {"result": "ok", "text": "x" * (flowy_events.MAX_TEXT + 1)}
        multi_line = {"result": "ok", "text": "a\nb"}
        deep = {"result": "ok", "a": {"b": ["c"] * 5000}}
        for payload in (long_text, multi_line, deep):
            with self.subTest(payload=str(payload)[:30]):
                raw = result("checks-passed", payload)
                self.assertEqual(X.agent_report("check", raw, status())[0], "agent-exited")

    def test_a_result_that_only_the_real_envelope_pushes_over_the_limit_is_agent_exited(self):
        data = {f"s{i}": "x" * 1900 for i in range(8)}
        data["result"] = "ok"
        data["last"] = "y" * 840
        raw = result("checks-passed", data)
        ident = {"feature": "f" * 100, "task": "1", "attempt": 1, "action": "a" * 100, "now": NOW}
        self.assertLessEqual(len(raw), flowy_events.MAX_BYTES)
        self.assertEqual(X.agent_report("check", raw, status())[0], "checks-passed")  # fits with short names
        probe = X.envelope("f", "0", 0, "a", "checks-passed", data, "t")
        flowy_inbox.check(probe, "f")
        type_, got = X.agent_report("check", raw, status(code=2), ident)
        self.assertEqual((type_, got["code"]), ("agent-exited", 2))
        self.assertIn("rejected", got)

    def test_a_wrapper_failure_is_reported_as_rejected(self):
        type_, data = X.agent_report("check", None, dict(status(), failed="wrapper failed: OSError"))
        self.assertEqual((type_, data), ("agent-exited", {"code": 0, "rejected": "wrapper failed: OSError"}))

    def test_the_rejection_reason_does_not_repeat_the_agents_text(self):
        secret = "ghp_" + "a1B2c3D4e5" * 4
        type_, data = X.agent_report("check", result("checks-passed", {"text": secret}), status())
        self.assertEqual(type_, "agent-exited")
        self.assertNotIn(secret, json.dumps(data))

    def test_the_signal_and_the_exit_code(self):
        type_, data = X.agent_report("check", None, status(code=-1, sig="SIGSEGV"))
        self.assertEqual((type_, data), ("agent-exited", {"code": -1, "signal": "SIGSEGV"}))

    def test_a_timeout_is_reported_even_with_a_result_file(self):
        type_, data = X.agent_report("check", result("checks-passed", {"result": "OK"}), status(code=-1, sig="SIGTERM", timeout=True))
        self.assertEqual(type_, "agent-exited")
        self.assertIs(data["timeout"], True)
        self.assertEqual(data["signal"], "SIGTERM")
        self.assertNotIn("stopped", data)

    def test_a_stop_is_reported_even_with_a_result_file(self):
        type_, data = X.agent_report("check", result("checks-passed", {"result": "OK"}), status(code=-1, sig="SIGTERM", stopped=True))
        self.assertEqual(type_, "agent-exited")
        self.assertIs(data["stopped"], True)
        self.assertNotIn("timeout", data)


class EnvelopeTest(unittest.TestCase):
    def test_the_input_is_a_valid_result_input_with_the_action_id(self):
        event = X.envelope("feat", "1", 1, ACTION, "checks-passed", {"x": 1}, NOW)
        flowy_inbox.check(event, "feat")
        self.assertEqual(event["id"], flowy_events.action_event_id("1", 1, ACTION, "result"))
        self.assertEqual((event["type"], event["task"], event["attempt"], event["ts"]), ("result", "1", 1, NOW))
        self.assertEqual(event["data"], {"action": ACTION, "type": "checks-passed", "data": {"x": 1}})


class OwnershipTest(unittest.TestCase):
    RECORD = {"pid": 4242, "started": "Sat Dec 27 14:00:00 2026"}

    def test_the_same_start_time_is_ours(self):
        self.assertEqual(flowy_actions.ownership(self.RECORD, "Sat Dec 27 14:00:00 2026"), "ours")

    def test_another_start_time_is_a_reused_pid(self):
        self.assertEqual(flowy_actions.ownership(self.RECORD, "Sat Dec 27 15:30:00 2026"), "gone")

    def test_an_unreadable_start_time_is_unproven(self):
        self.assertEqual(flowy_actions.ownership(self.RECORD, ""), "unproven")


class ExecCase(unittest.TestCase):
    def setUp(self):
        runtime = mock.patch.dict(os.environ, {"FLOWY_RUNTIME": "harness"})  # never open a session in the developer's agterm
        runtime.start()
        self.addCleanup(runtime.stop)
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name).resolve()
        home = mock.patch.dict(os.environ, {"HOME": str(self.root / "home")})  # one device for the fixture and the wrapper
        home.start()
        self.addCleanup(home.stop)
        self.fdir = self.root / "feat"
        self.inbox = self.fdir / "inbox"
        self.folder = flowy_actions.action_dir(self.fdir, "1", ACTION)
        self.procs = []
        self.addCleanup(self.reap)
        self.write_state()

    def write_state(self, open_=True):
        open_list = [{"kind": "check", "id": ACTION, "status": "pending", "timeout": 10, "name": "lint"}]
        state = {"feature": "feat", "tasks": {"1": {"attempt": 1, "stage": "implementation", "flow": {
            "attempt": 1, "step": "check", "open": open_list if open_ else []}}}}
        self.fdir.mkdir(parents=True, exist_ok=True)
        write_state(self.fdir, state)

    def reap(self):
        """Stop what a failed test left: the groups of proc.json and the wrappers we started."""
        record = flowy_actions.process_record(self.folder)
        if record:
            flowy_actions.signal_group(record["pid"], signal.SIGKILL)
        for p in self.procs:
            if p.poll() is None:
                p.kill()
            p.wait()

    def spawn(self, command, *extra, env=None, **kw):
        path = self.root / f"launch{len(self.procs)}.json"
        path.write_text(json.dumps(command))
        p = subprocess.Popen([sys.executable, EXEC, "run", str(self.fdir), str(path), *extra],
                             stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                             env=dict(os.environ, **(env or {})), **kw)
        self.procs.append(p)
        return p

    def run_exec(self, command, *extra, env=None):
        p = self.spawn(command, *extra, env=env)
        out, err = p.communicate(timeout=WAIT)
        return p.returncode, out, err

    def inputs(self):
        return [flowy_inbox.read(p) for p in flowy_inbox.list_inputs(self.inbox)]

    def agent(self, body):
        return [sys.executable, "-c", body]

    def bystander(self):
        """An unrelated process in its own group: it must never be signalled."""
        p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], start_new_session=True)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        return p

    def pid_of_agent(self):
        wait_for(lambda: (self.folder / "proc.json").exists())
        return flowy_actions.process_record(self.folder)["pid"]


class RunTest(ExecCase):
    def test_a_valid_result_becomes_one_result_input(self):
        agent = self.agent("import os, json; open(os.environ['FLOWY_RESULT'], 'w').write("
                           "json.dumps({'type': 'checks-failed', 'data': {'failed': ['lint']}}))")
        code, out, err = self.run_exec(launch(agent))
        self.assertEqual(code, 0, err)
        (event,) = self.inputs()
        self.assertEqual(event["id"], flowy_events.action_event_id("1", 1, ACTION, "result"))
        self.assertEqual((event["type"], event["task"], event["attempt"], event["feature"]), ("result", "1", 1, "feat"))
        self.assertEqual(event["data"], {"action": ACTION, "type": "checks-failed", "data": {"failed": ["lint"]}})

    def test_a_second_launch_starts_nothing_and_writes_nothing(self):
        mark = self.root / "started"
        agent = self.agent(f"open({str(mark)!r}, 'a').write('x')")
        self.assertEqual(self.run_exec(launch(agent))[0], 0)
        self.assertEqual(self.run_exec(launch(agent))[0], 0)
        self.assertEqual(mark.read_text(), "x")  # started once
        self.assertEqual(len(self.inputs()), 1)

    def test_a_second_launch_while_the_first_runs_does_nothing(self):
        release = self.root / "release"
        agent = self.agent(f"import os, time\nwhile not os.path.exists({str(release)!r}): time.sleep(0.02)")
        first = self.spawn(launch(agent))
        self.pid_of_agent()
        code, out, err = self.run_exec(launch(agent))
        self.assertEqual(code, 0, err)
        self.assertEqual(self.inputs(), [])
        release.write_text("")
        first.communicate(timeout=WAIT)
        self.assertEqual(len(self.inputs()), 1)

    def test_an_action_that_is_not_open_starts_nothing(self):
        self.write_state(open_=False)
        mark = self.root / "started"
        code, out, err = self.run_exec(launch(self.agent(f"open({str(mark)!r}, 'a')")))
        self.assertEqual(code, 0, err)
        self.assertFalse(mark.exists())
        self.assertEqual(self.inputs(), [])

    def test_writing_the_same_input_twice_is_a_no_op(self):
        event = X.envelope("feat", "1", 1, ACTION, "checks-passed", {"result": "OK"}, NOW)
        first = X.deliver(self.fdir, event)
        second = X.deliver(self.fdir, event)
        self.assertEqual(first, second)
        self.assertEqual(len(self.inputs()), 1)

    def test_the_input_time_is_utc_with_z(self):
        agent = self.agent("pass")
        self.assertEqual(self.run_exec(launch(agent))[0], 0)
        self.assertRegex(self.inputs()[0]["ts"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

    def test_a_rerun_with_another_ts_is_delivered_once(self):
        first = X.envelope("feat", "1", 1, ACTION, "checks-passed", {"result": "OK"}, "2026-12-27T14:00:00Z")
        again = X.envelope("feat", "1", 1, ACTION, "checks-passed", {"result": "OK"}, "2026-12-27T14:00:09Z")
        path = X.deliver(self.fdir, first)
        self.assertEqual(X.deliver(self.fdir, again), path)
        self.assertEqual(len(self.inputs()), 1)
        other = X.envelope("feat", "1", 1, ACTION, "checks-failed", {}, "2026-12-27T14:00:09Z")
        with self.assertRaises(flowy_inbox.InboxError):
            X.deliver(self.fdir, other)

    def run_in_process(self, command, grace=0.2):
        import contextlib, io
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return X.run(self.fdir, command, grace)

    def test_a_delivered_result_wakes_the_coordinator_without_a_limit(self):
        import contextlib, io
        self.folder.mkdir(parents=True, exist_ok=True)
        (self.folder / "result.json").write_text(json.dumps({"type": "checks-passed", "data": {"result": "OK"}}))
        cmd = launch(["true"])
        held = {"folder": self.folder, "action": {"kind": "check", "id": ACTION}, "attempt": 1, "fd": None}

        def report():
            out, err = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                code = X.report_action(self.fdir, cmd, 0.2, held)
            return code, out.getvalue(), err.getvalue()

        with mock.patch.object(X, "supervise", return_value={"code": 0}), \
                mock.patch.object(flowy_wake, "wake", autospec=True) as wake:
            with self.subTest("delivered twice"):
                for _ in range(2):
                    code, out, _err = report()
                    self.assertEqual(code, 0)
                    self.assertIn("REPORTED", out)
                self.assertEqual(wake.call_args_list, [mock.call(self.fdir)] * 2)  # no `every`: no limit
            wake.reset_mock()
            with self.subTest("a wake that raises changes nothing"):
                wake.side_effect = RuntimeError("no start")
                code, out, err = report()
                self.assertEqual(code, 0)
                self.assertIn("REPORTED", out)
                self.assertIn("coordinator not woken", err)
                wake.assert_called_once_with(self.fdir)
            wake.reset_mock()
            wake.side_effect = None
            with self.subTest("a failed delivery wakes nothing"):
                shutil.rmtree(self.inbox)  # the earlier deliveries would make this one a no-op
                with mock.patch.object(flowy_inbox, "write", side_effect=flowy_inbox.InboxError("no room")):
                    code, out, _err = report()
                self.assertEqual(code, 1)
                self.assertNotIn("REPORTED", out)
                wake.assert_not_called()

    def test_a_result_that_cannot_be_delivered_falls_back_to_agent_exited(self):
        agent = self.agent("import os, json; open(os.environ['FLOWY_RESULT'], 'w').write("
                           "json.dumps({'type': 'checks-passed', 'data': {'result': 'OK'}}))")
        real = flowy_inbox.write

        def refuse_results(inbox, event, *a, **k):
            if event["data"]["type"] != "agent-exited":
                raise flowy_inbox.InboxError("no room")
            return real(inbox, event, *a, **k)

        with mock.patch.object(flowy_inbox, "write", refuse_results):
            self.assertEqual(self.run_in_process(launch(agent)), 0)
        (event,) = self.inputs()
        self.assertEqual(event["data"]["type"], "agent-exited")
        self.assertIn("rejected", event["data"]["data"])

    def test_only_a_failure_to_deliver_agent_exited_is_exit_1(self):
        with mock.patch.object(flowy_inbox, "write", side_effect=flowy_inbox.InboxError("no room")):
            self.assertEqual(self.run_in_process(launch(self.agent("pass"))), 1)

    def test_a_launch_kind_that_differs_from_the_state_starts_nothing(self):
        mark = self.root / "started"
        self.assertEqual(self.run_in_process(launch(self.agent(f"open({str(mark)!r}, 'a')"), kind="review")), 0)
        self.assertFalse(mark.exists())
        (event,) = self.inputs()
        self.assertEqual(event["data"]["type"], "agent-exited")
        self.assertIn("kind", event["data"]["data"]["rejected"])

    def test_a_failure_after_the_start_stops_the_group_and_reports_it(self):
        started = []
        real_popen = subprocess.Popen

        def popen(*a, **k):
            p = real_popen(*a, **k)
            started.append(p)
            return p

        agent = self.agent("import time; time.sleep(60)")
        with mock.patch.object(X, "write_atomic", side_effect=OSError("disk full")), \
                mock.patch.object(X.subprocess, "Popen", popen):
            self.assertEqual(self.run_in_process(launch(agent)), 0)
        self.assertIsNotNone(started[0].poll())  # the agent is gone
        self.assertFalse(flowy_actions.signal_group(started[0].pid, 0))
        (event,) = self.inputs()
        self.assertEqual(event["data"]["type"], "agent-exited")
        self.assertEqual(event["data"]["data"]["rejected"], "wrapper failed: OSError")
        self.assertIn("disk full", (self.folder / "output.log").read_text())

    def test_no_result_file_is_agent_exited_with_the_exit_code(self):
        code, out, err = self.run_exec(launch(self.agent("import sys; sys.exit(3)")))
        self.assertEqual(code, 0, err)
        (event,) = self.inputs()
        self.assertEqual(event["data"], {"action": ACTION, "type": "agent-exited", "data": {"code": 3}})

    def test_an_invalid_result_file_is_agent_exited(self):
        agent = self.agent("import os; open(os.environ['FLOWY_RESULT'], 'w').write('{nope')")
        self.assertEqual(self.run_exec(launch(agent))[0], 0)
        (event,) = self.inputs()
        self.assertEqual(event["data"]["type"], "agent-exited")
        self.assertEqual(event["data"]["data"]["code"], 0)
        self.assertIn("rejected", event["data"]["data"])

    def test_a_signal_is_reported_with_its_name(self):
        # a core-dumping signal would make macOS write a crash report (#864)
        agent = self.agent("import os, signal; os.kill(os.getpid(), signal.SIGTERM)")
        self.assertEqual(self.run_exec(launch(agent))[0], 0)
        (event,) = self.inputs()
        self.assertEqual(event["data"]["data"], {"code": -1, "signal": "SIGTERM"})

    def test_the_time_limit_stops_the_group_with_term_then_kill(self):
        pids, ready = self.root / "pids", self.root / "ready"
        # the agent ignores TERM and has a child in its group; both must be gone after the KILL. The limit counts
        # from the ready file (written after the handlers are installed), not from the start of the interpreter.
        agent = self.agent(
            "import os, signal, subprocess, sys, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "child = subprocess.Popen([sys.executable, '-c', 'import signal, time; "
            "signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)'])\n"
            f"open({str(pids)!r}, 'w').write(f'{{os.getpid()}} {{child.pid}}')\n"
            f"open({str(ready)!r}, 'w').write('')\n"
            "time.sleep(60)")
        code, out, err = self.run_exec(launch(agent, timeout=0.4, grace=0.2),
                                       env={"FLOWY_EXEC_LIMIT_AFTER": str(ready)})
        self.assertEqual(code, 0, err)
        (event,) = self.inputs()
        data = event["data"]["data"]
        self.assertEqual(event["data"]["type"], "agent-exited")
        self.assertIs(data["timeout"], True)
        self.assertEqual(data["signal"], "SIGKILL")
        for pid in map(int, pids.read_text().split()):
            self.assertFalse(self.alive(pid), f"{pid} is still running")

    def alive(self, pid):
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return flowy_actions.start_time(pid) != "" and "Z" not in subprocess.run(
            ["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True).stdout

    def test_the_wrapper_signals_only_the_group_of_the_agent(self):
        bystander = self.bystander()
        agent = self.agent("import time; time.sleep(60)")
        self.assertEqual(self.run_exec(launch(agent, timeout=0.3, grace=0.1))[0], 0)
        self.assertIsNone(bystander.poll())
        self.assertFalse(self.alive(flowy_actions.process_record(self.folder)["pid"]))

    def test_proc_json_records_the_group_and_a_start_time_token(self):
        release = self.root / "release"
        agent = self.agent(f"import os, time\nwhile not os.path.exists({str(release)!r}): time.sleep(0.02)")
        p = self.spawn(launch(agent))
        pid = self.pid_of_agent()
        record = flowy_actions.process_record(self.folder)
        self.assertEqual(record["pgid"], pid)
        self.assertEqual(record["boot"], flowy_actions.boot_id())
        self.assertEqual(record["started"], flowy_actions.start_time(pid))
        self.assertEqual(os.getpgid(pid), pid)  # its own group
        self.assertNotEqual(os.getpgid(p.pid), pid)  # the wrapper is outside it
        self.assertEqual(flowy_actions.group_state(self.folder), "ours")
        release.write_text("")
        p.communicate(timeout=WAIT)

    def test_the_agent_finishes_and_is_reported_when_the_parent_is_killed(self):
        release = self.root / "release"
        agent = self.agent("import os, json, time\n"
                           f"while not os.path.exists({str(release)!r}): time.sleep(0.02)\n"
                           "open(os.environ['FLOWY_RESULT'], 'w').write(json.dumps({'type': 'checks-passed', 'data': {'result': 'OK'}}))")
        command = self.root / "launch-orphan.json"
        command.write_text(json.dumps(launch(agent)))
        parent = subprocess.Popen(
            [sys.executable, "-c",
             "import subprocess, sys, time\n"
             "subprocess.Popen([sys.executable, sys.argv[1], 'run', sys.argv[2], sys.argv[3]], stdout=subprocess.DEVNULL)\n"
             "time.sleep(60)", EXEC, str(self.fdir), str(command)],
            start_new_session=True)
        self.procs.append(parent)
        self.pid_of_agent()
        os.killpg(parent.pid, signal.SIGKILL)  # the coordinator and everything it started in its group
        parent.wait()
        self.assertEqual(self.inputs(), [])
        release.write_text("")
        (event,) = wait_for(self.inputs)
        self.assertEqual(event["data"]["type"], "checks-passed")


class StopTest(ExecCase):
    def test_stop_ends_the_group_and_the_wrapper_reports_once(self):
        agent = self.agent("import signal, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\ntime.sleep(60)")
        wrapper = self.spawn(launch(agent))
        pid = self.pid_of_agent()
        self.assertEqual(X.stop(self.folder, 0.2), "stopped")
        wrapper.communicate(timeout=WAIT)
        (event,) = self.inputs()
        data = event["data"]["data"]
        self.assertEqual(event["data"]["type"], "agent-exited")
        self.assertIs(data["stopped"], True)
        self.assertNotIn("timeout", data)
        self.assertEqual(X.stop(self.folder, 0.2), "gone")  # a second stop is a no-op
        self.assertEqual(len(self.inputs()), 1)
        self.assertFalse(flowy_actions.signal_group(pid, 0))

    def test_the_stop_command_takes_an_action_folder_or_an_id(self):
        agent = self.agent("import time; time.sleep(60)")
        wrapper = self.spawn(launch(agent))
        self.pid_of_agent()
        r = subprocess.run([sys.executable, EXEC, "stop", str(self.folder), "--grace", "0.2"],
                           capture_output=True, text=True, timeout=WAIT)
        self.assertEqual(r.returncode, 0, r.stderr)
        wrapper.communicate(timeout=WAIT)
        self.assertEqual(len(self.inputs()), 1)
        r = subprocess.run([sys.executable, EXEC, "stop", str(self.fdir), "1", ACTION],
                           capture_output=True, text=True, timeout=WAIT)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "gone")

    def test_stop_of_an_action_that_never_ran_is_a_no_op(self):
        self.assertEqual(X.stop(self.folder, 0.1), "gone")
        self.assertFalse(self.folder.exists())  # no folder made for an action that is not there
        self.folder.mkdir(parents=True)
        self.assertEqual(X.stop(self.folder, 0.1), "gone")
        self.assertTrue((self.folder / "stop").exists())  # not started yet: it will not be

    def test_stop_after_the_natural_exit_leaves_the_result_alone(self):
        agent = self.agent("import os, json; open(os.environ['FLOWY_RESULT'], 'w').write("
                           "json.dumps({'type': 'checks-passed', 'data': {'result': 'OK'}}))")
        self.assertEqual(self.run_exec(launch(agent))[0], 0)
        self.assertEqual(X.stop(self.folder, 0.1), "gone")
        self.assertFalse((self.folder / "stop").exists())
        (event,) = self.inputs()
        self.assertEqual(event["data"]["type"], "checks-passed")

    def test_a_reused_pid_is_not_signalled(self):
        bystander = self.bystander()
        self.folder.mkdir(parents=True)
        (self.folder / "proc.json").write_text(json.dumps({
            "pid": bystander.pid, "pgid": bystander.pid, "boot": flowy_actions.boot_id(), "started": "long ago"}))
        self.assertEqual(X.stop(self.folder, 0.1), "gone")
        time.sleep(0.2)
        self.assertIsNone(bystander.poll())

    def test_a_group_with_an_unreadable_start_time_is_not_signalled(self):
        bystander = self.bystander()
        self.folder.mkdir(parents=True)
        (self.folder / "proc.json").write_text(json.dumps({
            "pid": bystander.pid, "pgid": bystander.pid, "boot": flowy_actions.boot_id(), "started": "x"}))
        with mock.patch.object(flowy_actions, "start_time", return_value=""):
            self.assertEqual(X.stop(self.folder, 0.1), "unproven")
        self.assertIsNone(bystander.poll())

    def test_a_stop_before_the_agent_starts_keeps_it_from_starting(self):
        mark = self.root / "started"
        self.folder.mkdir(parents=True)
        (self.folder / "stop").write_text("")
        code, out, err = self.run_exec(launch(self.agent(f"open({str(mark)!r}, 'a')")))
        self.assertEqual(code, 0, err)
        self.assertFalse(mark.exists())
        (event,) = self.inputs()
        self.assertEqual(event["data"]["type"], "agent-exited")
        self.assertIs(event["data"]["data"]["stopped"], True)


if __name__ == "__main__":
    unittest.main()
