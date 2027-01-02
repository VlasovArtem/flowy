"""bin/flowy_need.py: the read-only need session of ADR 0083 (brief, decision, run, ledger, cost)."""
import contextlib
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN, fake_calls, fake_cli
from tests.state_helper import read_shared, write_state

sys.path.insert(0, str(BIN))
import flowy_commands  # noqa: E402
import flowy_inbox  # noqa: E402
import flowy_lead  # noqa: E402
import flowy_need  # noqa: E402

SINCE = "2027-01-02T10:00:00"
NEED = "stop-1-a1"
SENTINEL = "PLANNING-SENTINEL"
REAL_BUDGET = flowy_need.budget_usd
REAL_RECORD = flowy_need.record_cost
# one model entry as `flowy-cost.py record` writes it
MODELS = {"claude-opus-4-1": {"input": 1200, "output": 340, "cache_read": 5000, "cache_write_5m": 800,
                              "cache_write_1h": 0, "messages": 3, "usd": 0.1}}
UUID_RE = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")


def make_state(need_text="the task stopped", reason="lint failed", need_id=NEED, since=SINCE, worktree=None):
    task = {"attempt": 1, "stage": "implementation", "note": "a note", "pr": 7, "branch": "feat/x-1",
            "flow": {"task": "1", "attempt": 1, "step": "check", "reason": reason, "open": []}}
    if worktree:
        task["worktree"] = str(worktree)
    return {"feature": "f", "tasks": {"1": task},
            "needs": [{"id": need_id, "text": need_text, "task": "1", "since": since}]}


class NeedCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        patcher = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.fdir = self.root / "f"
        (self.fdir / "tasks" / "1").mkdir(parents=True)
        (self.fdir / "0_specs.md").write_text(f"specs {SENTINEL}\n")
        (self.fdir / "1_plan.md").write_text(f"plan {SENTINEL}\n")
        (self.fdir / "tasks" / "1" / "0_plan.md").write_text("task plan\n")
        self.state = make_state()
        write_state(self.fdir, self.state)

    def inputs(self):
        return [flowy_inbox.read(p) for p in flowy_inbox.list_inputs(self.fdir / "inbox")]

    def need_dir(self):
        return self.fdir / "tasks" / "1" / ".run" / "need"

    def ledger_rows(self):
        p = self.fdir / "tasks" / "1" / ".run" / "sessions.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []


class NeedBriefTest(NeedCase):
    def test_brief_holds_the_need_the_task_and_paths_within_8000_chars(self):
        state = make_state("N" * 50000, "R" * 20000)
        need = state["needs"][0]
        text = flowy_need.brief(self.fdir, state, "1", need)
        self.assertLessEqual(len(text), 8000)
        self.assertNotIn(SENTINEL, text)
        for part in (NEED, SINCE, "implementation", "check", "feat/x-1", "FLOWY-NEED-DECISION"):
            self.assertIn(part, text)
        self.assertRegex(text, r"attempt\W+1")
        self.assertRegex(text, r"\b7\b")
        for path in (self.fdir / "tasks" / "1" / "0_plan.md", self.fdir / "tasks" / "1" / ".run" / "tick.log",
                     self.fdir / "coordinator.log"):
            self.assertIn(str(path), text)
        self.assertIn("no authority", text)
        self.assertLess(text.index("FLOWY-NEED-DECISION"), text.index("N" * 100))  # instructions first, data after
        short = flowy_need.brief(self.fdir, make_state(), "1", make_state()["needs"][0])
        self.assertLessEqual(len(short), 8000)
        self.assertIn("the task stopped", short)
        self.assertIn("lint failed", short)
        self.assertNotIn(SENTINEL, short)

    def test_the_brief_names_the_run_rules(self):
        need = self.state["needs"][0]
        path = self.root / "leader" / "r1" / "rules.md"
        with mock.patch.object(flowy_lead, "rules_for_feature", autospec=True, return_value=path):
            text = flowy_need.brief(self.fdir, self.state, "1", need)
        self.assertIn(f"rules: {path}", text.splitlines())
        self.assertLess(text.index("DATA"), text.index(f"rules: {path}"))
        for effect in ({"return_value": None}, {"side_effect": OSError("gone")}):
            with mock.patch.object(flowy_lead, "rules_for_feature", autospec=True, **effect):
                text = flowy_need.brief(self.fdir, self.state, "1", need)
            self.assertNotIn("rules:", text)
            self.assertIn("FLOWY-NEED-DECISION", text)


class NeedDecisionTest(unittest.TestCase):
    def test_only_retry_with_a_short_note_or_escalate_is_read(self):
        def line(obj):
            return "some prose\n" + flowy_need.MARK + " " + (obj if isinstance(obj, str) else json.dumps(obj)) + "\n"
        cases = [
            ("retry", line({"decision": "retry"}), {"decision": "retry"}),
            ("note", line({"decision": "retry", "note": "x" * 2000}), {"decision": "retry", "note": "x" * 2000}),
            ("long note", line({"decision": "retry", "note": "x" * 2001}), None),
            ("escalate", line({"decision": "escalate", "reason": "need a person"}),
             {"decision": "escalate", "reason": "need a person"}),
            ("escalate no reason", line({"decision": "escalate"}),
             {"decision": "escalate", "reason": "no reason given"}),
            ("escalate long", line({"decision": "escalate", "reason": "r" * 2500}),
             {"decision": "escalate", "reason": "r" * 2000}),
            ("skip", line({"decision": "skip"}), None),
            ("none", "only prose\n", None),
            ("bad json", line("{not json"), None),
            ("two", line({"decision": "escalate", "reason": "a"}) + line({"decision": "retry", "note": "b"}),
             {"decision": "retry", "note": "b"}),
            ("non-string note", line({"decision": "retry", "note": 5}), None),
            ("not an object", line("[1]"), None),
        ]
        for name, text, want in cases:
            with self.subTest(name):
                self.assertEqual(flowy_need.parse_decision(text), want)

    def test_unsafe_or_misplaced_decisions_are_unreadable_or_cleaned(self):
        mark = flowy_need.MARK
        cases = [
            ("null note", mark + ' {"decision":"retry","note":null}', None),
            ("secret note", mark + ' {"decision":"retry","note":"ghp_' + "a" * 30 + '"}', None),
            ("secret reason", mark + ' {"decision":"escalate","reason":"ghp_' + "a" * 30 + '"}', None),
            ("newline note", mark + ' {"decision":"retry","note":"a\\nb"}', {"decision": "retry", "note": "a b"}),
            ("newline reason", mark + ' {"decision":"escalate","reason":"l1\\nl2"}',
             {"decision": "escalate", "reason": "l1 l2"}),
            ("quoted marker first", mark + ' {"decision":"retry"}\nprose after\n', None),
        ]
        for name, text, want in cases:
            with self.subTest(name):
                got = flowy_need.parse_decision(text)
                self.assertEqual(got, want)


def fake_run(code=0, out="", err="", raises=None):
    calls = []

    def run(argv, timeout, env=None, cwd=None):
        calls.append({"argv": argv, "timeout": timeout, "env": env, "cwd": cwd})
        if raises:
            raise raises
        return code, out, err
    run.calls = calls
    return run


RETRY = 'prose\nFLOWY-NEED-DECISION {"decision":"retry","note":"rerun the lint"}\n'


class NeedRunTest(NeedCase):
    def setUp(self):
        super().setUp()
        self.patch("role_settings", return_value=("claude", "m", "high"))
        self.patch("budget_usd", return_value="")
        self.adapter = self.patch("adapter_line", return_value="exec true")
        self.patch("record_cost", return_value=None)
        p = mock.patch("flowy_wake.wake", return_value=False)
        self.wake = p.start()
        self.addCleanup(p.stop)

    def patch(self, name, **kw):
        p = mock.patch.object(flowy_need, name, **kw)
        m = p.start()
        self.addCleanup(p.stop)
        return m

    def only_input(self):
        got = self.inputs()
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0]["type"], "need-result")
        return got[0]

    def test_no_session_without_a_read_only_provider_or_an_open_stop_need(self):
        run = fake_run(out=RETRY)
        for provider in ("codex", "agy", "openai", "none"):
            with self.subTest(provider):
                self.patch("role_settings", return_value=(provider, "m", ""))
                flowy_need.run(self.fdir, "1", NEED, SINCE, 900, run=run)
                got = self.only_input()
                self.assertEqual(got["data"]["decision"], "escalate")
                self.assertIn(f"provider {provider} cannot limit the session to read-only tools", got["data"]["reason"])
                for p in self.fdir.joinpath("inbox").glob("*.json"):
                    p.unlink()
                for p in self.need_dir().glob("*/claim.json"):
                    p.unlink()
        self.patch("role_settings", return_value=("claude", "m", ""))
        for name, need_id, since in (("other since", NEED, "2027-01-02T11:00:00"), ("other id", "stop-1-a2", SINCE),
                                     ("not a stop", "budget", SINCE)):
            with self.subTest(name):
                flowy_need.run(self.fdir, "1", need_id, since, 900, run=run)
                got = self.only_input()
                self.assertIn("the need is not open", got["data"]["reason"])
                for p in self.fdir.joinpath("inbox").glob("*.json"):
                    p.unlink()
        self.assertEqual(run.calls, [])
        self.adapter.assert_not_called()
        self.assertEqual(self.ledger_rows(), [])

    def clear_inbox(self):
        for p in self.fdir.joinpath("inbox").glob("*.json"):
            p.unlink()

    def test_the_budget_of_the_orchestrator_role_caps_the_session(self):
        # the lookup itself asks for the orchestrator role
        with mock.patch("flowy_schedule_inputs._flowy",
                        return_value=subprocess.CompletedProcess([], 0, "0.7\n", "")) as ask:
            self.assertEqual(REAL_BUDGET(self.fdir), "0.7")
        self.assertEqual(ask.call_args[0][1:], ("config", "get", "sessions.budget_usd.orchestrator"))
        with mock.patch("flowy_schedule_inputs._flowy", return_value=subprocess.CompletedProcess([], 1, "", "boom")):
            with self.assertRaises(OSError):
                REAL_BUDGET(self.fdir)
        # the value reaches the adapter env; an empty value sets nothing
        budget = self.patch("budget_usd", return_value="0.5")
        run = fake_run(out=RETRY)
        flowy_need.run(self.fdir, "1", NEED, SINCE, 900, run=run)
        budget.assert_called_once()
        self.assertIsNotNone(self.adapter.call_args, "the launch line was never built")
        self.assertEqual(self.adapter.call_args[0][3].get("FLOWY_CLAUDE_BUDGET"), "0.5")
        self.assertEqual(len(run.calls), 1)
        self.clear_inbox()
        self.adapter.reset_mock()
        with mock.patch.dict(os.environ, {"FLOWY_CLAUDE_BUDGET": "9"}):
            self.patch("budget_usd", return_value="")
            write_state(self.fdir, make_state(since="2027-01-02T10:00:01"))
        flowy_need.run(self.fdir, "1", NEED, "2027-01-02T10:00:01", 900, run=run)
        self.assertIsNotNone(self.adapter.call_args, "the launch line was never built")
        self.assertNotIn("FLOWY_CLAUDE_BUDGET", self.adapter.call_args[0][3])
        self.clear_inbox()
        # a failed lookup escalates without a process
        self.patch("budget_usd", side_effect=OSError("no config"))
        before = len(run.calls)
        write_state(self.fdir, make_state(since="2027-01-02T10:00:02"))
        flowy_need.run(self.fdir, "1", NEED, "2027-01-02T10:00:02", 900, run=run)
        self.assertIn("cannot read sessions.budget_usd.orchestrator", self.only_input()["data"]["reason"])
        self.assertEqual(len(run.calls), before)
        self.clear_inbox()
        # a session ended by the cap escalates
        self.patch("budget_usd", return_value="0.5")
        capped = fake_run(code=1, out="Error: Exceeded USD budget (0.5)")
        write_state(self.fdir, make_state(since="2027-01-02T10:00:03"))
        flowy_need.run(self.fdir, "1", NEED, "2027-01-02T10:00:03", 900, run=capped)
        got = self.only_input()
        self.assertEqual(got["data"]["decision"], "escalate")
        self.assertIn("budget cap reached", got["data"]["reason"])

    def test_a_decision_is_one_need_result_input_once_per_raise(self):
        before = (self.fdir / "state.json").read_bytes()
        run = fake_run(out=RETRY)
        flowy_need.run(self.fdir, "1", NEED, SINCE, 900, run=run)
        got = self.only_input()
        flowy_inbox.check(got)
        self.assertEqual((got["task"], got["attempt"]), ("1", 1))
        data = got["data"]
        self.assertEqual((data["need"], data["since"], data["decision"], data["note"]),
                         (NEED, SINCE, "retry", "rerun the lint"))
        self.assertTrue(data["spawn"])
        self.assertTrue(data["session"])
        first = got["id"]
        out = flowy_need.run(self.fdir, "1", NEED, SINCE, 900, run=run)
        self.assertIn("already started", out)
        self.assertEqual(len(run.calls), 1)
        self.assertEqual([e["id"] for e in self.inputs()], [first])
        self.assertEqual(len(self.ledger_rows()), 1)
        self.assertEqual((self.fdir / "state.json").read_bytes(), before)
        self.assertEqual(self.wake.call_count, 1)

    def test_exit_timeout_and_unreadable_output_escalate_with_the_reason(self):
        cases = [
            ("exit", fake_run(code=2, out="boom"), "the session exited 2"),
            ("timeout", fake_run(raises=subprocess.TimeoutExpired("x", 900)), "timed out after 900s"),
            ("no line", fake_run(out="just prose"), "unreadable output"),
            ("skip", fake_run(out='FLOWY-NEED-DECISION {"decision":"skip"}'), "unreadable output"),
        ]
        for i, (name, run, reason) in enumerate(cases):
            with self.subTest(name):
                since = f"2027-01-02T10:00:0{i}"
                write_state(self.fdir, make_state(since=since))
                flowy_need.run(self.fdir, "1", NEED, since, 900, run=run)
                got = [e for e in self.inputs() if e["data"]["since"] == since]
                self.assertEqual(len(got), 1)
                self.assertEqual(got[0]["data"]["decision"], "escalate")
                self.assertIn(reason, got[0]["data"]["reason"])
                self.assertEqual(run.calls[0]["timeout"], 900)
        logs = list(self.need_dir().glob("*/output.log"))
        self.assertTrue(any("boom" in p.read_text() for p in logs))

    def test_the_session_gets_only_read_grep_glob(self):
        with mock.patch.dict(os.environ, {"FLOWY_CLAUDE_TOOLS": "Bash", "FLOWY_CLAUDE_MCP": "1",
                                          "FLOWY_CLAUDE_SLASH": "1", "FLOWY_CLAUDE_RESUME": "old",
                                          "FLOWY_CLAUDE_BUDGET": "99"}):
            flowy_need.run(self.fdir, "1", NEED, SINCE, 900, run=fake_run(out=RETRY))
        self.assertIsNotNone(self.adapter.call_args, "the launch line was never built")
        env = self.adapter.call_args[0][3]
        want = {"FLOWY_CLAUDE_HEADLESS": "1", "FLOWY_CLAUDE_LEAN": "1", "FLOWY_CLAUDE_TOOLS": "Read,Grep,Glob",
                "FLOWY_CLAUDE_MCP": "0", "FLOWY_CLAUDE_SLASH": "0", "FLOWY_AGENT_SESSION": "1",
                "FLOWY_TASK_DIR": str(self.fdir / "tasks" / "1"), "FLOWY_STEP": "need"}
        for k, v in want.items():
            self.assertEqual(env.get(k), v, k)
        self.assertRegex(env["FLOWY_CLAUDE_SESSION_ID"], UUID_RE)
        self.assertNotIn("FLOWY_CLAUDE_RESUME", env)
        self.assertNotIn("FLOWY_CLAUDE_BUDGET", env)
        allowed = ("tasks/1/.run/need/", "tasks/1/.run/sessions.jsonl", "tasks/1/cost/", "inbox/")
        for p in self.fdir.rglob("*"):
            rel = p.relative_to(self.fdir).as_posix()
            if p.is_file() and rel not in ("0_specs.md", "1_plan.md", "tasks/1/0_plan.md") \
                    and not rel.startswith("state"):
                self.assertTrue(rel.startswith(allowed), rel)

    def test_ledger_row_and_cost_snapshot_come_before_the_result(self):
        real_cost = REAL_RECORD
        self.patch("record_cost", side_effect=real_cost)
        claude = self.home / ".claude"
        session_of = {}
        order = []
        real_write = flowy_inbox.write

        def write(*a, **k):
            order.append("input")
            return real_write(*a, **k)

        def sub(argv, **kw):
            order.append(("cost", len(self.ledger_rows())))
            session_of["call"] = (argv, kw)
            return subprocess.CompletedProcess(argv, 0, "", "")

        def run(argv, timeout, env=None, cwd=None):
            order.append(("launch", len(self.ledger_rows())))
            sid = env["FLOWY_CLAUDE_SESSION_ID"]
            transcript = claude / "projects" / "x" / f"{sid}.jsonl"
            transcript.parent.mkdir(parents=True)
            transcript.write_text("{}\n")
            session_of["transcript"] = transcript
            return 0, RETRY, ""

        out = io.StringIO()
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(claude)}), \
                mock.patch("flowy_inbox.write", side_effect=write), \
                mock.patch("subprocess.run", side_effect=sub), contextlib.redirect_stdout(out):
            flowy_need.run(self.fdir, "1", NEED, SINCE, 900, run=run)
        self.assertEqual(order, [("launch", 1), ("cost", 1), "input"])
        argv, kw = session_of["call"]
        self.assertIn("flowy-cost.py", " ".join(map(str, argv)))
        self.assertIn("record", argv)
        self.assertEqual(json.loads(kw["input"])["transcript_path"], str(session_of["transcript"]))
        self.assertEqual(kw["env"]["FLOWY_TASK_DIR"], str(self.fdir / "tasks" / "1"))
        self.assertEqual(kw["env"]["FLOWY_STEP"], "need")
        self.assertTrue(kw["env"]["FLOWY_SPAWN"])
        row = self.ledger_rows()[0]
        for key in ("spawn", "name", "step", "role", "provider", "model", "started", "cwd", "brief_sha256",
                    "session_id", "need", "since"):
            self.assertIn(key, row)
        self.assertEqual((row["name"], row["step"], row["role"], row["provider"], row["need"], row["since"]),
                         ("need stop-1-a1", "need", "orchestrator", "claude", NEED, SINCE))
        self.assertEqual(kw["env"]["FLOWY_SPAWN"], row["spawn"])
        # no transcript: one line in the log, the input is still written
        self.clear_inbox()
        later = "2027-01-02T10:00:09"
        write_state(self.fdir, make_state(since=later))
        out = io.StringIO()
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(self.root / "empty")}), \
                mock.patch("subprocess.run", side_effect=AssertionError("no cost record without a transcript")), \
                contextlib.redirect_stdout(out):
            flowy_need.run(self.fdir, "1", NEED, later, 900, run=fake_run(out=RETRY))
        self.assertRegex(out.getvalue(), r"(?i)transcript")
        self.assertEqual(self.only_input()["data"]["decision"], "retry")


    def _cost_run(self, snapshot):
        """A retry run whose transcript exists and whose `flowy-cost.py record` exits 0; `snapshot(env)` gives
        the snapshot it writes (None: it writes nothing, as with a busy cost lock)."""
        self.patch("record_cost", side_effect=REAL_RECORD)
        claude = self.home / ".claude"

        def run(argv, timeout, env=None, cwd=None):
            sid = env["FLOWY_CLAUDE_SESSION_ID"]
            transcript = claude / "projects" / "x" / f"{sid}.jsonl"
            transcript.parent.mkdir(parents=True, exist_ok=True)
            transcript.write_text("{}\n")
            return 0, RETRY, ""

        def sub(argv, **kw):
            snap = snapshot(kw["env"], json.loads(kw["input"])["session_id"])
            if snap is not None:
                cost = pathlib.Path(kw["env"]["FLOWY_TASK_DIR"]) / "cost"
                cost.mkdir(parents=True, exist_ok=True)
                (cost / f"{snap['session_id']}.json").write_text(json.dumps(snap))
            return subprocess.CompletedProcess(argv, 0, "", "")

        out = io.StringIO()
        with mock.patch.dict(os.environ, {"CLAUDE_CONFIG_DIR": str(claude)}), \
                mock.patch("subprocess.run", side_effect=sub), contextlib.redirect_stdout(out):
            flowy_need.run(self.fdir, "1", NEED, SINCE, 900, run=run)
        return self.only_input()["data"], out.getvalue()

    def test_a_retry_without_a_cost_snapshot_of_the_session_escalates(self):
        for name, snapshot in (("nothing written", lambda env, sid: None),
                               ("another spawn", lambda env, sid: {"session_id": sid, "spawn": "other", "usd": 1,
                                                                   "models": MODELS}),
                               ("empty models", lambda env, sid: {"session_id": sid, "spawn": env["FLOWY_SPAWN"],
                                                                  "usd": 0, "models": {}}),
                               ("no requests", lambda env, sid: {"session_id": sid, "spawn": env["FLOWY_SPAWN"],
                                                                 "usd": 0, "models": {"claude-opus-4-1": {
                                                                     **MODELS["claude-opus-4-1"], "messages": 0}}}),
                               ("no models key", lambda env, sid: {"session_id": sid, "spawn": env["FLOWY_SPAWN"],
                                                                   "usd": 0})):
            with self.subTest(name):
                data, log = self._cost_run(snapshot)
                self.assertEqual(data["decision"], "escalate")
                self.assertIn("cost not recorded", data["reason"])
                self.assertIn("cost not recorded", log)
                self.clear_inbox()
                for p in self.need_dir().glob("*/claim.json"):
                    p.unlink()
                for p in (self.fdir / "tasks" / "1" / "cost").glob("*.json"):
                    p.unlink()

    def test_a_retry_with_the_cost_snapshot_of_the_session_stays_a_retry(self):
        data, log = self._cost_run(lambda env, sid: {"session_id": sid, "spawn": env["FLOWY_SPAWN"], "usd": 0.1,
                                                   "models": MODELS})
        self.assertEqual(data["decision"], "retry")
        self.assertNotIn("cost not recorded", log)

    def test_a_launch_line_timeout_escalates_without_a_process(self):
        self.adapter.side_effect = subprocess.TimeoutExpired("claude", 60)
        run = fake_run(out=RETRY)
        with mock.patch("sys.stdout"):
            flowy_need.run(self.fdir, "1", NEED, SINCE, 900, run=run)
        data = self.only_input()["data"]
        self.assertEqual(data["decision"], "escalate")
        self.assertIn("cannot start the session", data["reason"])
        self.assertEqual(run.calls, [])

    def test_undecodable_output_escalates(self):
        run = fake_run(raises=UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad"))
        with mock.patch("sys.stdout"):
            flowy_need.run(self.fdir, "1", NEED, SINCE, 900, run=run)
        data = self.only_input()["data"]
        self.assertEqual((data["decision"], data["reason"]), ("escalate", "unreadable output"))

    def test_a_refused_result_escalates_as_undeliverable(self):
        real_check = flowy_inbox.check
        calls = []

        def check(event):
            calls.append(event)
            if len(calls) == 1:
                raise flowy_inbox.InboxError("refused")
            return real_check(event)

        with mock.patch("flowy_inbox.check", side_effect=check), mock.patch("sys.stdout"):
            flowy_need.run(self.fdir, "1", NEED, SINCE, 900, run=fake_run(out=RETRY))
        data = self.only_input()["data"]
        self.assertEqual((data["decision"], data["reason"]),
                         ("escalate", "the session result could not be delivered"))


class NeedCliTest(NeedCase):
    def test_the_real_launch_line_is_read_only_and_capped(self):
        cli = fake_cli(self.root / "claude", f'retry done\n{flowy_need.MARK} {{"decision":"retry"}}\n')
        env = {"FLOWY_CLAUDE_BIN": str(cli)}
        with mock.patch.dict(os.environ, env), \
                mock.patch.object(flowy_need, "role_settings", return_value=("claude", "m", "")), \
                mock.patch.object(flowy_need, "budget_usd", return_value="0.5"), \
                mock.patch.object(flowy_need, "record_cost", return_value=None), \
                mock.patch("flowy_wake.wake", return_value=False) as wake, \
                mock.patch("sys.stdout"):
            code = flowy_commands.main(["need-session", str(self.fdir), "1", NEED, SINCE, "60"])
        self.assertEqual(code, 0)
        calls = fake_calls(cli)
        self.assertEqual(len(calls), 1)
        argv = calls[0]["argv"]
        self.assertIn("-p", argv)
        pair = lambda a, b: self.assertEqual(argv[argv.index(a) + 1], b, a)  # noqa: E731
        pair("--tools", "Read,Grep,Glob")
        pair("--mcp-config", '{"mcpServers":{}}')
        pair("--max-budget-usd", "0.5")
        pair("--session-id", argv[argv.index("--session-id") + 1])
        self.assertRegex(argv[argv.index("--session-id") + 1], UUID_RE)
        self.assertIn("--strict-mcp-config", argv)
        self.assertIn("--disable-slash-commands", argv)
        i = argv.index("--allowedTools")
        self.assertEqual(argv[i + 1:i + 4], ["Read", "Grep", "Glob"])
        for bad in ("Bash", "Write", "Edit", "Agent"):
            self.assertNotIn(bad, argv)
        got = self.inputs()
        self.assertEqual([(e["type"], e["data"]["decision"]) for e in got], [("need-result", "retry")])
        self.assertEqual(len(self.ledger_rows()), 1)
        wake.assert_called_once()
        self.assertEqual(str(wake.call_args[0][0]), str(self.fdir))


if __name__ == "__main__":
    unittest.main()
