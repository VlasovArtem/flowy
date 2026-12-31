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
import unittest
from unittest import mock

from tests.helpers import BIN, register_workspace
from tests.state_inproc import run_state

if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))
import flowy_approval  # noqa: E402
import flowy_away  # noqa: E402
import flowy_away_review  # noqa: E402
import flowy_cost_explain  # noqa: E402
import flowy_labels  # noqa: E402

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
        (self.ws / "flowy.yaml").write_text("name: ws\n")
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
        (self.F / "1_plan.md").write_text("# plan v1\n")
        (self.ws / "flowy.yaml").write_text("name: ws\n" + (f"planning:\n  approval_rounds: {limit}\n" if limit else ""))
        r = self.st("init", "--budget", "5")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.st("need", "approve-plan", "approve 1_plan.md")
        self.assertEqual(r.returncode, 0, r.stderr)

    def st(self, *args, sid=None):
        env = dict(os.environ)
        env["CLAUDE_CODE_SESSION_ID"] = sid or self.sid
        return run_state(self.F, *args, env=env)

    def state_call(self, fdir, *args):
        return self.st(*args)

    def state(self):
        return json.loads((self.F / "state.json").read_text())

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
        [rnd] = st["away_review"]["rounds"]
        self.assertEqual(rnd["token_hash"], hashlib.sha256(call["token"].encode()).hexdigest())
        self.assertEqual(rnd["sha"], flowy_approval.plan_sha(self.F))
        self.assertEqual((rnd["session"], rnd["status"]), (call["sid"], "approved"))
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
                (self.F / "state.json").write_text(json.dumps(st, indent=1) + "\n")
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
                before = (self.F / "state.json").read_bytes()
                rc, out, err = self.review()
                self.assertEqual(rc, 2, out + err)
                self.assertTrue(self.last_line(out).startswith("refused: "), out)
                self.spawn.assert_not_called()
                self.assertEqual((self.F / "state.json").read_bytes(), before)
                if (self.F / "cost").exists():
                    (self.F / "cost").chmod(0o755)
        with self.subTest("review lock held"):
            self.make_feature()
            (self.F / ".run").mkdir(exist_ok=True)
            import fcntl
            with open(self.F / ".run" / "away-review.lock", "a") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                before = (self.F / "state.json").read_bytes()
                rc, out, err = self.review()
            self.assertEqual(rc, 2, out + err)
            self.assertTrue(self.last_line(out).startswith("refused: "), out)
            self.spawn.assert_not_called()
            self.assertEqual((self.F / "state.json").read_bytes(), before)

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
                self.assertFalse(st["away_review"]["open"])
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
                seen.append((self.F / "state.json").read_bytes())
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
            self.assertEqual((self.F / "state.json").read_bytes(), seen[0])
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
                    (self.F / "cost" / f"{sid}.json").write_text('{"total": 0.4}')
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


if __name__ == "__main__":
    unittest.main()
