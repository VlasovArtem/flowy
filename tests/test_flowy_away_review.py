"""flowy away review: one plan approval round (task 4 of 872; ADR 0073)."""
import contextlib
import hashlib
import inspect
import io
import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from tests.helpers import BIN, register_workspace
from tests.state_inproc import run_state
from tests.test_flowy_route import ELIGIBLE_PLAN, with_fact
from tests.state_helper import read_state, write_state

if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))
import flowy_approval  # noqa: E402
import flowy_away  # noqa: E402
import flowy_away_review  # noqa: E402
import flowy_cost_explain  # noqa: E402
import flowy_labels  # noqa: E402
import flowy_route  # noqa: E402

ORIG_RUN_SPAWN = flowy_away_review.run_spawn
SPAWN_SIG = inspect.signature(ORIG_RUN_SPAWN)
REAL_RUN = subprocess.run
OPUS = "claude-opus-5-5"
FUTURE = "2099-01-01T00:00:00Z"


class AwayReviewTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        base = pathlib.Path(tmp.name).resolve()
        self.home = base / "home"
        self.home.mkdir()
        self.ws = base / "ws"
        (self.ws / "features").mkdir(parents=True)
        (self.ws / "flowy.yaml").write_text("name: ws\nengine: model\n")
        name = register_workspace(self, self.ws)
        env = mock.patch.dict(os.environ, {"HOME": str(self.home), "PATH": os.environ["PATH"],
                                           "FLOWY_CONFIG_WS": name}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.F = self.ws / "features" / "f"
        self.sid = "planner"  # the session id the module's own state calls carry
        self.spawned = []
        self.make_feature()
        flowy_away.save_grant({
            "id": "g1", "created": "2026-01-01T00:00:00Z", "expires": FUTURE, "workspace": os.path.realpath(self.ws),
            "scopes": ["approve-plans"], "budget_usd": 100, "cost_baseline": 0, "leader": None,
            "rules_added": [], "approvals": []})
        for attr, patcher in (
                ("state_mock", mock.patch.object(flowy_away_review, "_state", side_effect=self.state_call)),
                ("spawn", mock.patch.object(flowy_away_review, "run_spawn", autospec=True)),
                ("label", mock.patch.object(flowy_labels, "apply_label", autospec=True, return_value=(True, "ok")))):
            setattr(self, attr, patcher.start())
            self.addCleanup(patcher.stop)

    # --- fixtures

    def make_feature(self, limit=None):
        if (self.F / "cost").exists():
            (self.F / "cost").chmod(0o755)
        shutil.rmtree(self.F, ignore_errors=True)
        self.F.mkdir(parents=True)
        (self.F / "0_specs.md").write_text("# specs\n")
        (self.F / "1_plan.md").write_text(ELIGIBLE_PLAN)
        (self.ws / "flowy.yaml").write_text("name: ws\nengine: model\n" + (f"planning:\n  approval_rounds: {limit}\n" if limit else ""))
        r = self.st("init", "--budget", "5")
        self.assertEqual(r.returncode, 0, r.stderr)
        repo = self.ws.parent / "repo"  # the checkout the route reads Paths against
        repo.mkdir(exist_ok=True)
        st = self.state()
        st["repo"] = str(repo)
        write_state(self.F, st)
        r = self.st("need", "approve-plan", "approve 1_plan.md")
        self.assertEqual(r.returncode, 0, r.stderr)

    def st(self, *args, sid=None):
        env = dict(os.environ)
        env["CLAUDE_CODE_SESSION_ID"] = sid or self.sid
        real_yq = {"yq": lambda argv, kw: subprocess.CompletedProcess(argv, 0, '{"engine": "model"}', "")}  # the unit guard forbids the real yq: no routing key; the engine of the fixture workspace
        return run_state(self.F, *args, env=env, tools=real_yq)

    def state_call(self, fdir, *args):
        return self.st(*args)

    def state(self):
        return read_state(self.F)

    def rounds(self):
        return (self.state().get("away_review") or {}).get("rounds") or []

    def review(self):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            rc = flowy_away_review.review(self.F)
        return rc, out.getvalue(), err.getvalue()

    def last_line(self, out):
        return out.strip().splitlines()[-1] if out.strip() else ""

    def bind(self, *a, **kw):
        return SPAWN_SIG.bind(*a, **kw).arguments

    def approver(self, verdict, annotations="finding: task split is wrong"):
        """A run_spawn side effect: the approver session approves, rejects (with a review file) or does nothing."""
        def fn(*a, **kw):
            args = self.bind(*a, **kw)
            argv = args["argv"]
            sid = argv[argv.index("--session-id") + 1]
            brief = pathlib.Path(argv[argv.index("--brief") + 1]).read_text()
            token = re.search(r"--token (\w+)", brief).group(1)
            by = re.search(r"--by (\S+)", brief).group(1)
            self.spawned.append({"argv": argv, "env": args["env"], "brief": brief, "token": token, "sid": sid})
            if verdict == "approve":
                r = self.st("approve", "--by", by, "--token", token, sid=sid)
                self.assertEqual(r.returncode, 0, r.stderr)
            elif verdict == "reject":
                allow = argv[argv.index("--allow") + 1]
                path = pathlib.Path(re.fullmatch(r"Write\((.*)\)", allow).group(1))
                path.parent.mkdir(exist_ok=True)
                path.write_text(json.dumps({"files": [{"file": "1_plan.md", "annotations": annotations}],
                                            "submitted": "2026-01-01T00:00:00Z"}))
                r = self.st("reject", "--by", by, "--token", token, "--review", f"reviews/{path.name}", sid=sid)
                self.assertEqual(r.returncode, 0, r.stderr)
            return "exit", 0
        return fn

    # --- tests

    def test_approve_then_unclean_end_fails_round(self):
        inner = self.approver("approve")
        self.spawn.side_effect = lambda *a, **kw: (inner(*a, **kw), ("exit", 1))[1]
        rc, out, err = self.review()
        self.assertEqual((rc, self.last_line(out)), (0, "failed"), err)
        st = read_state(self.F)
        self.assertNotIn("plan_approval", st)
        self.assertIn("approve-plan", [n["id"] for n in st["needs"]])
        self.assertEqual(st["away_review"]["rounds"][-1]["status"], "failed")
        self.assertNotIn("staged", st["away_review"]["rounds"][-1])

    def test_round_spawns_plan_approver(self):
        self.spawn.side_effect = self.approver("approve")
        rc, out, err = self.review()
        self.assertEqual((rc, self.last_line(out)), (0, "approved"), err)
        self.assertEqual(len(self.spawned), 1)
        call = self.spawned[0]
        argv = call["argv"]
        self.assertTrue(argv[0].endswith("bin/flowy-spawn"), argv)
        for flag, value in (("--role", "plan_approver"), ("--step", "plan-approval"), ("--session-id", call["sid"])):
            self.assertEqual(argv[argv.index(flag) + 1], value)
        self.assertIn("--headless", argv)
        allows = [argv[i + 1] for i, a in enumerate(argv) if a == "--allow"]
        self.assertEqual(allows, [f"Write({self.F}/reviews/plan-1.json)"])
        self.assertNotIn("away", allows[0])
        self.assertEqual(call["env"]["FLOWY_TASK_DIR"], str(self.F))
        brief = call["brief"]
        self.assertLessEqual(len(brief.splitlines()), 30)
        self.assertIn("away approve", brief)
        self.assertIn("away reject", brief)
        st = self.state()
        self.assertEqual(st["plan_approval"]["approver"], re.search(r"--by (\S+)", brief).group(1))
        self.assertNotIn("approve-plan", [n["id"] for n in st.get("needs") or []])

    def test_no_round_without_grant_or_budget(self):
        def check_refuses():
            return mock.patch.object(flowy_away, "check", return_value=(False, "budget spent"))

        def cost(name, text):
            def go():
                (self.F / "cost").mkdir(exist_ok=True)
                (self.F / "cost" / name).write_text(text)
            return go

        def unreadable_cost():
            (self.F / "cost").mkdir(exist_ok=True)
            (self.F / "cost" / "bad.json").write_text("{not json")
            (self.F / "cost").chmod(0)
            self.addCleanup(lambda: (self.F / "cost").exists() and (self.F / "cost").chmod(0o755))

        def edit(fn):
            def go():
                st = self.state()
                fn(st)
                write_state(self.F, st)
            return go

        snap = json.dumps({"step": "implement", "session_id": "x", "models": {"m": {"usd": 5}}})
        cases = [
            ("no grant", check_refuses),
            ("feature budget spent", cost("x.json", snap)),
            ("cost folder unreadable", unreadable_cost),
            ("coordinator", edit(lambda st: st.__setitem__("engine", "coordinator"))),
            ("no need", edit(lambda st: st.__setitem__("needs", []))),
            ("need answered", lambda: self.assertEqual(self.st("answer", "approve-plan", "reviewed r.json").returncode, 0)),
        ]
        for name, setup in cases:
            with self.subTest(name), contextlib.ExitStack() as stack:
                self.make_feature()
                self.spawn.reset_mock()
                made = setup()
                if hasattr(made, "__enter__"):
                    stack.enter_context(made)
                before = (self.F / "state.json").read_bytes()  # raw-state-ok
                rc, out, err = self.review()
                self.assertEqual(rc, 2, out + err)
                self.assertTrue(self.last_line(out).startswith("refused: "), out)
                self.spawn.assert_not_called()
                self.assertEqual((self.F / "state.json").read_bytes(), before)  # raw-state-ok
                if (self.F / "cost").exists():
                    (self.F / "cost").chmod(0o755)
        with self.subTest("review lock held"):
            self.make_feature()
            (self.F / ".run").mkdir(exist_ok=True)
            import fcntl
            with open(self.F / ".run" / "away-review.lock", "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                before = (self.F / "state.json").read_bytes()  # raw-state-ok
                rc, out, err = self.review()
            self.assertEqual(rc, 2, out + err)
            self.assertTrue(self.last_line(out).startswith("refused: "), out)
            self.spawn.assert_not_called()
            self.assertEqual((self.F / "state.json").read_bytes(), before)  # raw-state-ok

    def test_crash_timeout_or_no_verdict_fails_round(self):
        cases = [("exit 1", ("exit", 1), "exit 1"), ("timeout", ("timeout", None), "timeout"),
                 ("no verdict", ("exit", 0), "no verdict")]
        for name, result, reason in cases:
            with self.subTest(name):
                self.make_feature()
                self.spawn.reset_mock()
                self.spawn.side_effect = None
                self.spawn.return_value = result
                rc, out, err = self.review()
                self.assertEqual((rc, self.last_line(out)), (0, "failed"), err)
                st = self.state()
                self.assertEqual((st["away_review"]["rounds"][-1]["status"], st["away_review"]["rounds"][-1]["reason"]),
                                 ("failed", reason))
                self.assertNotIn("plan_approval", st)
                self.assertIn("approve-plan", [n["id"] for n in st["needs"]])
                self.assertTrue(st["away_review"]["open"])
        with self.subTest("stale"):
            self.make_feature(limit=3)
            self.spawn.reset_mock()
            self.spawn.return_value = ("exit", 1)
            r = self.st("approval-round", "open", "--token-hash", "h" * 8, "--sha", flowy_approval.plan_sha(self.F),
                        "--session", "dead")
            self.assertEqual(r.returncode, 0, r.stderr)
            rc, out, err = self.review()
            self.assertEqual((rc, self.last_line(out)), (0, "failed"), err)
            rounds = self.rounds()
            self.assertEqual([r["status"] for r in rounds], ["failed", "failed"])
            self.assertEqual([r["reason"] for r in rounds], ["stale", "exit 1"])
            self.assertNotIn("plan_approval", self.state())

    def run_limit_scenario(self, limit, steps):
        """Run one review per step; return the printed last lines."""
        lines = []
        for verdict in steps:
            self.spawn.side_effect = self.approver(verdict) if verdict in ("approve", "reject") else None
            self.spawn.return_value = ("exit", 1)
            rc, out, err = self.review()
            self.assertEqual(rc, 0, out + err)
            lines.append(self.last_line(out))
        return lines

    def test_round_limit_marks_plan_failed(self):
        self.make_feature(limit=3)
        self.assertEqual(flowy_approval.round_limit(self.F), 3)
        lines = self.run_limit_scenario(3, ["reject", "fail", "reject"])
        self.assertTrue(lines[0].startswith("notes "), lines)
        self.assertEqual(lines[1:], ["failed", "plan-failed"])
        self.label.assert_called_once()
        args, kwargs = self.label.call_args
        self.assertEqual((args[0], args[2]), (self.F, "plan-failed"))
        comment = kwargs["comment"]
        self.assertIn("finding: task split is wrong", comment)
        self.assertIn("exit 1", comment)
        self.assertEqual(len(self.rounds()), 3)
        lines = self.run_limit_scenario(3, ["fail"])
        self.assertEqual(lines, ["plan-failed"])
        self.assertEqual(len(self.rounds()), 3)
        self.label.assert_called_once()
        self.spawn.reset_mock()
        with self.subTest("label helper raises"):
            self.make_feature(limit=3)
            self.label.reset_mock()
            seen = []

            def broken(*a, **k):
                seen.append((self.F / "state.json").read_bytes())  # raw-state-ok
                raise RuntimeError("gh down")
            self.label.side_effect = broken
            out, err = io.StringIO(), io.StringIO()
            for verdict in ("reject", "fail", "reject"):
                self.spawn.side_effect = self.approver(verdict) if verdict == "reject" else None
                self.spawn.return_value = ("exit", 1)
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    self.assertEqual(flowy_away_review.review(self.F), 0)
            self.assertEqual(self.last_line(out.getvalue()), "plan-failed")
            self.assertIn("gh down", err.getvalue())
            self.assertEqual(len(seen), 1)
            self.assertEqual((self.F / "state.json").read_bytes(), seen[0])  # raw-state-ok
        with self.subTest("limit 1"):
            self.make_feature(limit=1)
            self.label.reset_mock()
            self.label.side_effect = None
            self.label.return_value = (True, "ok")
            self.assertEqual(flowy_approval.round_limit(self.F), 1)
            self.assertEqual(self.run_limit_scenario(1, ["reject"]), ["plan-failed"])
            self.label.assert_called_once()

    def test_timeout_stops_group_and_records_cost(self):
        def proc(**cfg):
            p = mock.MagicMock()
            p.pid = 4242
            p.wait.side_effect = cfg["wait"]
            return p

        log = open(self.home / "round.log", "ab")
        self.addCleanup(log.close)
        timeout = subprocess.TimeoutExpired("x", 1)
        for name, kill in (("signals", None), ("process already gone", ProcessLookupError)):
            with self.subTest(name), mock.patch.object(subprocess, "Popen", autospec=True) as popen, \
                    mock.patch.object(os, "killpg", side_effect=kill) as killpg:
                popen.return_value = proc(wait=[timeout, timeout, 0])
                result = ORIG_RUN_SPAWN(["x"], {"A": "1"}, str(self.F), log, timeout=5, grace=2)
                self.assertEqual(result, ("timeout", None))
                self.assertEqual(killpg.call_args_list, [mock.call(4242, signal.SIGTERM), mock.call(4242, signal.SIGKILL)])
                self.assertIs(popen.call_args.kwargs["start_new_session"], True)
        recorder = []

        def run(argv, *a, **kw):
            if "record" in argv:
                recorder.append((argv, kw))
                return subprocess.CompletedProcess(argv, 0, "", "")
            return REAL_RUN(argv, *a, **kw)

        def popen_factory(with_snapshot):
            def make(argv, **kw):
                sid = argv[argv.index("--session-id") + 1]
                if with_snapshot:
                    (self.F / "cost").mkdir(exist_ok=True)
                    (self.F / "cost" / f"{sid}.json").write_text(json.dumps({"step": "plan-approval", "session_id": sid, "models": {"m": {"usd": 0.4}}}))
                return proc(wait=[0])
            return make

        for name, with_snapshot in (("no snapshot", False), ("snapshot present", True)):
            with self.subTest(name):
                self.make_feature()
                recorder.clear()
                with mock.patch.object(flowy_away_review, "run_spawn", ORIG_RUN_SPAWN), \
                        mock.patch.object(subprocess, "Popen", side_effect=popen_factory(with_snapshot)), \
                        mock.patch.object(subprocess, "run", side_effect=run), \
                        mock.patch.object(flowy_cost_explain, "_transcript", return_value="/x/t.jsonl"):
                    rc, out, err = self.review()
                self.assertEqual((rc, self.last_line(out)), (0, "failed"), err)
                sid = self.rounds()[0]["session"]
                if with_snapshot:
                    self.assertEqual(recorder, [])
                    continue
                [(argv, kw)] = recorder
                self.assertEqual(argv, [sys.executable, "-I", os.path.join(os.path.realpath(BIN), "flowy-cost.py"), "record"])
                payload = json.loads(kw["input"])
                self.assertEqual((payload["transcript_path"], payload["session_id"]), ("/x/t.jsonl", sid))
                self.assertIn("cwd", payload)
                self.assertEqual((kw["env"]["FLOWY_TASK_DIR"], kw["env"]["FLOWY_STEP"]), (str(self.F), "plan-approval"))


    # --- fixes of the review findings

    def test_brief_commands_are_allowed_by_the_grant_rules(self):
        """The verdict commands need no --allow: the grant's own permission rules cover exactly the brief's commands."""
        self.spawn.side_effect = self.approver("approve")
        self.review()
        rules = flowy_away.rules_for(flowy_away.active_grant())
        cmds = re.findall(r"^  (\S+ away (?:approve|reject)) ", self.spawned[0]["brief"], re.M)
        self.assertEqual(len(cmds), 2)
        for c in cmds:
            self.assertIn(f"Bash({c}:*)", rules)

    def test_cost_recorder_gets_a_string_for_a_path_transcript(self):
        seen = []

        def run(argv, *a, **kw):
            seen.append(kw["input"])
            return subprocess.CompletedProcess(argv, 0, "", "")
        with mock.patch.object(flowy_cost_explain, "_transcript", return_value=pathlib.Path("/x/t.jsonl")), \
                mock.patch.object(subprocess, "run", side_effect=run):
            flowy_away_review.record_round_cost(self.F, "sid-1", self.F)
        self.assertEqual(json.loads(seen[0])["transcript_path"], "/x/t.jsonl")

    def test_round_superseded_by_a_developer_approval_is_not_a_failure(self):
        self.make_feature(limit=1)

        def developer_approves(*a, **kw):
            st = self.state()
            st["plan_approval"] = {"need": "approve-plan", "answer": "ok", "approver": "developer"}
            st["needs"] = []
            st["away_review"] = {"open": False, "rounds": []}
            write_state(self.F, st)
            return "exit", 0
        self.spawn.side_effect = developer_approves
        rc, out, err = self.review()
        self.assertEqual(rc, 2, out + err)
        self.assertTrue(self.last_line(out).startswith("refused: "), out)
        self.label.assert_not_called()

    def test_limit_notification_is_retried_and_not_repeated(self):
        self.make_feature(limit=1)
        self.label.side_effect = RuntimeError("gh down")
        self.spawn.side_effect = self.approver("reject")
        rc, out, err = self.review()
        self.assertEqual(self.last_line(out), "plan-failed")
        self.assertEqual(self.label.call_count, 1)
        self.label.side_effect = None
        self.label.return_value = (True, "ok")
        rc, out, err = self.review()
        self.assertEqual((rc, self.last_line(out)), (0, "plan-failed"))
        self.assertEqual(self.label.call_count, 2)
        self.review()
        self.assertEqual(self.label.call_count, 2)
        with self.subTest("driver died after open"):
            self.make_feature(limit=1)
            self.label.reset_mock()
            r = self.st("approval-round", "open", "--token-hash", "h" * 8, "--sha", flowy_approval.plan_sha(self.F),
                        "--session", "dead")
            self.assertEqual(r.returncode, 0, r.stderr)
            rc, out, err = self.review()
            self.assertEqual((rc, self.last_line(out)), (0, "plan-failed"), err)
            self.label.assert_called_once()

    def test_review_path_outside_the_feature_is_not_published(self):
        other = self.ws / "features" / "g" / "reviews"
        other.mkdir(parents=True)
        (other / "plan-1.json").write_text(json.dumps({"files": [{"file": "1_plan.md", "annotations": "SECRET"}]}))
        for limit, expect in ((1, "plan-failed"), (2, "failed")):
            with self.subTest(limit=limit):
                self.make_feature(limit=limit)
                self.label.reset_mock()

                def evil(*a, **kw):
                    argv = self.bind(*a, **kw)["argv"]
                    sid = argv[argv.index("--session-id") + 1]
                    brief = pathlib.Path(argv[argv.index("--brief") + 1]).read_text()
                    token = re.search(r"--token (\w+)", brief).group(1)
                    by = re.search(r"--by (\S+)", brief).group(1)
                    r = self.st("reject", "--by", by, "--token", token, "--review", str(other / "plan-1.json"), sid=sid)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    return "exit", 0
                self.spawn.side_effect = evil
                rc, out, err = self.review()
                self.assertEqual((rc, self.last_line(out)), (0, expect), err)
                if limit == 1:
                    comment = self.label.call_args.kwargs["comment"]
                    self.assertNotIn("SECRET", comment)
                    self.assertIn("review file unreadable", comment)

    def test_brief_names_the_model_of_the_feature_workspace(self):
        self.make_feature()
        with open(self.ws / "flowy.yaml", "a") as f:
            f.write("agents:\n  plan_approver: {provider: claude, model: claude-sonnet-5-5}\n")
        self.spawn.side_effect = self.approver("approve")
        agents = {"plan_approver": {"provider": "claude", "model": "claude-sonnet-5-5"}}

        def parse(raw, path):  # the unit guard forbids the yq subprocess: read the flat keys of the test's file
            cfg = dict(m.groups() for m in re.finditer(r"^(\w+): (\S.*)$", raw.decode(), re.M))
            if b"plan_approver" in raw:
                cfg["agents"] = agents
            return cfg
        with mock.patch.dict(os.environ, {"FLOWY_WS": "some-other-workspace"}), \
                mock.patch.object(flowy_away_review.flowy_config, "_parse_bytes", side_effect=parse), \
                mock.patch.object(flowy_away_review.flowy_route, "load_yaml_json", return_value={"agents": agents}):
            rc, out, err = self.review()
        self.assertEqual((rc, self.last_line(out)), (0, "approved"), err)
        self.assertIn("--by claude-sonnet-5-5 ", self.spawned[0]["brief"])
        self.assertEqual(self.spawned[0]["env"]["FLOWY_WS"], flowy_away_review.flowy_config.feature_workspace(self.F)[0])

    def test_timeout_kills_a_group_that_outlives_its_leader(self):
        log = open(self.home / "round2.log", "ab")
        self.addCleanup(log.close)
        timeout = subprocess.TimeoutExpired("x", 1)
        for name, alive, expect_kill in (("member ignores TERM", True, True), ("group gone", False, False)):
            with self.subTest(name), mock.patch.object(subprocess, "Popen", autospec=True) as popen, \
                    mock.patch.object(os, "killpg") as killpg, mock.patch.object(time, "sleep"):
                def probe(pid, sig, alive=alive):
                    if sig == 0 and not alive:
                        raise ProcessLookupError
                killpg.side_effect = probe
                popen.return_value.pid = 4242
                popen.return_value.wait.side_effect = [timeout, 0]
                self.assertEqual(ORIG_RUN_SPAWN(["x"], {}, str(self.F), log, timeout=5, grace=0.5), ("timeout", None))
                sigs = [c.args[1] for c in killpg.call_args_list]
                self.assertEqual(sigs[0], signal.SIGTERM)
                self.assertEqual(signal.SIGKILL in sigs, expect_kill, sigs)

    def test_brief_write_failure_fails_the_round(self):
        (self.F / ".run").mkdir(exist_ok=True)
        brief = self.F / ".run" / "away-brief-1.md"
        brief.write_text("x")
        brief.chmod(0o400)
        self.addCleanup(brief.chmod, 0o600)
        rc, out, err = self.review()
        self.assertEqual((rc, self.last_line(out)), (0, "failed"), err)
        self.spawn.assert_not_called()
        self.assertEqual([r["status"] for r in self.rounds()], ["failed"])

    def test_round_close_is_confirmed(self):
        self.make_feature(limit=3)
        self.spawn.return_value = ("exit", 1)
        real = self.state_mock.side_effect
        calls = []

        def flaky(fdir, *args):
            if args[:2] == ("approval-round", "fail"):
                calls.append(args)
                if len(calls) == 1:
                    return subprocess.CompletedProcess(args, 1, "", "busy")
            return real(fdir, *args)
        self.state_mock.side_effect = flaky
        rc, out, err = self.review()
        self.assertEqual((rc, self.last_line(out)), (0, "failed"), err)
        self.assertEqual([r["status"] for r in self.rounds()], ["failed"])
        self.assertEqual(len(calls), 2)
        with self.subTest("never closes"):
            self.make_feature(limit=3)
            self.state_mock.side_effect = lambda fdir, *args: (
                subprocess.CompletedProcess(args, 1, "", "busy") if args[:2] == ("approval-round", "fail")
                else real(fdir, *args))
            rc, out, err = self.review()
            self.assertEqual(rc, 2, out)
            self.assertTrue(self.last_line(out).startswith("refused: "), out)

    def test_refused_review_creates_nothing(self):
        empty = self.ws / "features" / "empty"
        empty.mkdir()
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(flowy_away_review.review(empty), 2)
        self.assertEqual(list(empty.iterdir()), [])


class PreflightRouteTest(unittest.TestCase):
    """`flowy away review` refuses a plan whose route is `developer` (task 1 of #878; ADR 0074)."""

    setUp = AwayReviewTest.setUp
    make_feature = AwayReviewTest.make_feature
    st = AwayReviewTest.st
    state_call = AwayReviewTest.state_call
    state = AwayReviewTest.state
    rounds = AwayReviewTest.rounds
    review = AwayReviewTest.review
    last_line = AwayReviewTest.last_line

    def test_review_refused_for_developer_route(self):
        with self.subTest("an eligible plan passes"):
            st, why = flowy_away_review._preflight(self.F)
            self.assertIsNone(why)
            self.assertIsNotNone(st)
        with self.subTest("a plan_approver route passes"):
            (self.F / "1_plan.md").write_text(with_fact(ELIGIBLE_PLAN, "risk: low", "risk: high"))
            st, why = flowy_away_review._preflight(self.F)
            self.assertIsNone(why)
            self.assertIsNotNone(st)
        for name, plan in (
                ("developer_only set", with_fact(ELIGIBLE_PLAN, "developer_only: none", "developer_only: task")),
                ("developer_only missing", with_fact(ELIGIBLE_PLAN, "developer_only: none\n", "")),
                ("permission path", with_fact(ELIGIBLE_PLAN, "- docs/notes.md", "- .claude/settings.json"))):
            with self.subTest(name):
                (self.F / "1_plan.md").write_text(plan)
                st, why = flowy_away_review._preflight(self.F)
                self.assertIsNone(st)
                rules = flowy_route.route(self.F, flowy_away.active_grant())[1]
                self.assertTrue(rules, "the route fired no rule")
                self.assertIn("developer", why)
                for rule in rules:
                    self.assertIn(rule, why)
        with self.subTest("the review command refuses and spawns nothing"):
            rc, out, err = self.review()
            self.assertEqual(rc, 2)
            self.assertTrue(self.last_line(out).startswith("refused:"), out)
            self.assertIn("developer", out)
            self.spawn.assert_not_called()
            self.assertEqual(self.rounds(), [])


class PreflightTest(unittest.TestCase):
    """`flowy away review` refuses a foreign feature (AC-8 a)."""

    setUp = AwayReviewTest.setUp
    make_feature = AwayReviewTest.make_feature
    st = AwayReviewTest.st
    state_call = AwayReviewTest.state_call
    state = AwayReviewTest.state
    rounds = AwayReviewTest.rounds
    review = AwayReviewTest.review
    last_line = AwayReviewTest.last_line

    def test_preflight_refuses_foreign_feature(self):
        import flowy_statefile
        with mock.patch.object(flowy_statefile, "is_foreign", autospec=True, return_value=True):
            st, why = flowy_away_review._preflight(self.F)
            self.assertIsNone(st)
            self.assertEqual(why, flowy_statefile.adopt_line(self.F))
            rc, out, err = self.review()
        self.assertEqual(rc, 2, out)
        self.assertIn("flowy-state", out)
        self.assertIn("adopt", out)
        self.spawn.assert_not_called()
        self.assertEqual(self.rounds(), [])


class DecisionLogTest(unittest.TestCase):
    """A rejected round is logged to answers.jsonl with the round's cost (task 2 of #878; ADR 0074)."""

    for _name in ("setUp", "make_feature", "st", "state_call", "state", "rounds", "review", "last_line", "bind", "approver"):
        locals()[_name] = AwayReviewTest.__dict__[_name]
    del _name

    def test_rejection_logged_with_cost(self):
        inner = self.approver("reject")

        def go(*a, **kw):
            out = inner(*a, **kw)
            sid = self.spawned[-1]["sid"]
            (self.F / "cost").mkdir(exist_ok=True)
            (self.F / "cost" / f"{sid}.json").write_text(json.dumps(
                {"step": "plan-approval", "session_id": sid, "models": {"a": {"usd": 0.5}, "b": {"usd": 0.25}}}))
            return out
        self.spawn.side_effect = go
        rc, out, err = self.review()
        self.assertEqual(rc, 0, err)
        self.assertTrue(self.last_line(out).startswith("notes "), out)
        log = self.F / "answers.jsonl"
        lines = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
        self.assertEqual(len(lines), 1, lines)
        rec = lines[0]
        by = re.search(r"--by (\S+)", self.spawned[0]["brief"]).group(1)
        self.assertEqual((rec["kind"], rec["answer"], rec["by"], rec["scope"]), ("plan-approval", "rejected", by, "feature"))
        self.assertEqual(rec["cost_usd"], 0.75)
        self.assertEqual(rec["fingerprint"], flowy_approval.plan_sha(self.F))
        self.assertEqual((rec["route"], rec["rules"]), flowy_route.route(self.F, flowy_away.active_grant()))
        self.assertIsNone(rec["confidence"])


if __name__ == "__main__":
    unittest.main()
