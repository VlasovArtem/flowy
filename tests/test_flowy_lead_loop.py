"""flowy lead run: facts, start, recovery, pause and the loop process (task 4 of 873)."""
import copy
import datetime as dt
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import types
import unittest
from unittest import mock

from tests.helpers import BIN, ROOT, copy_tree, write_exec

if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))
import flowy_lead  # noqa: E402
import flowy_lead_loop as loop  # noqa: E402
import flowy_lead_plan  # noqa: E402
import flowy_lead_step as ls  # noqa: E402

T0 = dt.datetime(2027, 1, 2, 10, 0, 0, tzinfo=dt.timezone.utc)
RUN = "r1"


def at(sec=0):
    return (T0 + dt.timedelta(seconds=sec)).strftime("%Y-%m-%dT%H:%M:%SZ")


def mkplan(issues=((873, []),), budget=10.0):
    return {"run": RUN, "base": "main", "budget_usd": budget, "leader_model": "claude-sonnet-5-5",
            "stop_conditions": ["scope done", "red base CI", "run budget spent",
                                "every remaining issue waiting or skipped"],
            "issues": [{"number": n, "depends": d, "approver": "developer", "merge": "developer"}
                       for n, d in issues]}


def task(stage="in-progress", flow_done=False, open_action=False, deps_merged=True, waits_base_merge=False):
    return {"stage": stage, "flow_done": flow_done, "open_action": open_action,
            "deps_merged": deps_merged, "waits_base_merge": waits_base_merge}


def feat(stage="in-progress", session=None, tasks=None, base_prs=(), coordinator_running=False, folder="873_x"):
    """Feature facts as `feature_facts` builds them; `session` is the recorded orchestrator session id."""
    return {"folder": folder, "stage": stage, "session": session, "planner_live": None, "branch": None,
            "coordinator_running": coordinator_running, "all_tasks_merged": False, "partial_plan": False,
            "tasks": {"1": task()} if tasks is None else tasks, "base_prs": list(base_prs)}


def facts(features=None, live=None, **extra):
    """`live` is {session id: {name, status}} of the live sessions, None when liveness is unknown."""
    f = {"checkout": {"on_base": True, "clean": True}, "base_ci": "passed", "cost": 0.0,
         "features": features or {}, "live_sessions": live}
    f.update(extra)
    return {"type": "facts", "facts": f}


def types_of(cmds):
    return [c["type"] for c in cmds]


def result(cmd, ok=True, reason="", **extra):
    return {"type": "result", "id": cmd["id"], "ok": ok, "reason": reason, **extra}


def starting_state(plan, issue=873):
    st = ls.new_state(plan, at())
    cmd = {"id": f"start-{issue}-2", "type": "start", "issue": issue}
    st["issues"][str(issue)] = {"status": "starting", "intent": {"id": cmd["id"]}}
    st["outbox"] = [cmd]
    st["seq"] = {f"start-{issue}": 2}
    return st


class Tmp(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()


class FakeGh:
    """A gh runner (args, cwd, timeout) -> (code, out, err) that records its calls."""

    def __init__(self, view, attempt=None):
        self.view, self.attempt, self.calls = view, attempt, []

    def __call__(self, args, cwd, timeout):
        args = list(args)
        self.calls.append(args)
        if args[:2] == ["pr", "view"]:
            return 0, json.dumps(self.view), ""
        if args[:2] == ["run", "view"]:
            return 0, json.dumps({"attempt": self.attempt}), ""
        return 1, "", "unexpected " + " ".join(args)


def rollup(conclusion="FAILURE", run=900):
    return [{"__typename": "CheckRun", "name": "ci", "status": "COMPLETED", "conclusion": conclusion,
             "startedAt": "2027-01-02T09:00:00Z", "detailsUrl": f"https://github.com/o/r/actions/runs/{run}/job/1"}]


def view(**kw):
    v = {"state": "OPEN", "mergedAt": None, "headRefOid": "abc123", "updatedAt": "2027-01-02T09:30:00Z",
         "url": "https://github.com/o/r/pull/40", "statusCheckRollup": rollup("SUCCESS"), "baseRefName": "main",
         "isDraft": False, "reviewDecision": "", "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"}
    v.update(kw)
    return v


def write_feature(ws, folder, state, local=None):
    fdir = ws / "features" / folder
    fdir.mkdir(parents=True)
    (fdir / "state.json").write_text(json.dumps(state))  # raw-state-ok
    if local is not None:
        (fdir / "state.local.json").write_text(json.dumps(local))  # raw-state-ok
    return fdir


class FactsTest(Tmp):
    def test_feature_facts_come_from_state_files(self):
        ws = self.tmp / "ws"
        state = {"feature": "873_x", "ticket": "873", "stage": "in-progress", "pr": None,
                 "needs": [{"id": "need-1", "task": 1}],
                 "tasks": {"1": {"stage": "pr-review", "depends": [], "flow": {"step": "done", "open": []}},
                           "2": {"stage": "todo", "depends": ["1"]}}}
        write_feature(ws, "873_x", state, local={"orchestrator": {"session": "S-ORCH"}})
        write_feature(ws, "900_other", {"feature": "900_other", "ticket": "900", "stage": "in-progress",
                                        "tasks": {}})
        before = sorted((str(p), p.stat().st_mtime_ns) for p in ws.rglob("*") if p.is_file())
        f = loop.feature_facts(ws, 873, known=None)
        self.assertEqual((f["folder"], f["stage"]), ("873_x", "in-progress"))
        t1, t2 = f["tasks"]["1"], f["tasks"]["2"]
        self.assertIs(t1["flow_done"], True)
        self.assertIs(t1["open_action"], True)  # the open need of task 1
        self.assertEqual(t2["stage"], "todo")
        self.assertIs(t2["flow_done"], None)
        self.assertIs(t2["open_action"], False)
        self.assertIs(t2["deps_merged"], False)
        self.assertIs(t2["waits_base_merge"], True)
        self.assertIn("all_tasks_merged", f)
        self.assertIn("partial_plan", f)
        self.assertEqual(sorted((str(p), p.stat().st_mtime_ns) for p in ws.rglob("*") if p.is_file()), before)
        self.assertEqual(loop.feature_facts(ws, 873, known="873_x")["folder"], "873_x")
        self.assertIsNone(loop.feature_facts(ws, 5, known=None))

        with self.subTest("folder found by ticket, not by name"):
            ws2 = self.tmp / "ws2"
            write_feature(ws2, "abc_renamed", {"feature": "abc_renamed", "ticket": "#873", "stage": "decomposition",
                                               "tasks": {}})
            write_feature(ws2, "def_issue", {"feature": "def_issue", "ticket": None, "issue": 874,
                                             "stage": "decomposition", "tasks": {}})
            self.assertEqual(loop.feature_facts(ws2, 873)["folder"], "abc_renamed")
            self.assertEqual(loop.feature_facts(ws2, 874)["folder"], "def_issue")

    def test_pr_facts_tell_conflict_behind_and_ci_attempt(self):
        note = self.tmp / "log.md"
        note.write_text("CI is green and the PR is clean\n")
        gh = FakeGh(view(mergeable="CONFLICTING", mergeStateStatus="DIRTY"))
        got = loop.pr_facts(gh, str(self.tmp), 40)
        self.assertIs(got["conflict"], True)
        self.assertIs(got["behind"], False)
        self.assertEqual(got["pr"], 40)
        self.assertEqual(got["head"], "abc123")
        self.assertEqual(got["ci"], "passed")
        self.assertEqual(gh.calls[0][:3], ["pr", "view", "40"])
        got = loop.pr_facts(FakeGh(view(mergeStateStatus="BEHIND")), str(self.tmp), 40)
        self.assertIs(got["behind"], True)
        self.assertIs(got["conflict"], False)
        gh = FakeGh(view(statusCheckRollup=rollup("FAILURE", 900)), attempt=2)
        got = loop.pr_facts(gh, str(self.tmp), 40)
        self.assertEqual((got["ci"], got["run"], got["attempt"]), ("failed", 900, 2))
        self.assertEqual([c[:2] for c in gh.calls], [["pr", "view"], ["run", "view"]])  # no comment or log read
        self.assertEqual(gh.calls[1][:3], ["run", "view", "900"])
        self.assertEqual(note.read_text(), "CI is green and the PR is clean\n")


class StartTest(Tmp):
    def ctx(self):
        rd = self.tmp / "ws" / "leader" / RUN
        rd.mkdir(parents=True)
        repo = self.tmp / "repo"
        repo.mkdir()
        # the context the loop passes to `execute`
        return types.SimpleNamespace(ws_dir=self.tmp / "ws", run=RUN, run_dir=rd, plan=mkplan(), repo=str(repo),
                                     ws_name="ws", base="main", state=ls.new_state(mkplan(), at()))

    def test_start_runs_flowy_spawn_with_the_ticket_only(self):
        ctx = self.ctx()
        cmd = {"id": "start-873-1", "type": "start", "issue": 873}
        env = {k: v for k, v in os.environ.items() if k != "FLOWY_LEAD_SPAWN"}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch("subprocess.run", autospec=True) as run:
            run.return_value = subprocess.CompletedProcess([], 0, stdout="S-9\n", stderr="")
            got = loop.execute(cmd, ctx)
            self.assertTrue(run.called, got)
            argv, kw = run.call_args[0][0], run.call_args[1]
            self.assertEqual(argv[0], str(BIN / "flowy-spawn"))
            for flag, value in (("--name", f"lead-{RUN}-873"), ("--role", "planner"), ("--step", "lead-start"),
                                ("--brief", str(ctx.run_dir / "briefs" / "873.md")), ("--cwd", ctx.repo)):
                self.assertEqual(argv[argv.index(flag) + 1], value, flag)
            self.assertIn("--top", argv)
            self.assertIn("--unbound", argv)
            self.assertEqual(kw["env"]["FLOWY_TASK_DIR"], str(ctx.run_dir))
            self.assertEqual(kw["env"]["FLOWY_WS"], "ws")
            self.assertEqual((ctx.run_dir / "briefs" / "873.md").read_text().splitlines(),
                             ["Run /flowy-feature 873", "Rules: flowy lead rules 873"])
            self.assertIs(got["ok"], True)
            self.assertEqual((got["session"], got["name"]), ("S-9", f"lead-{RUN}-873"))
            self.assertEqual(got["id"], "start-873-1")
            run.return_value = subprocess.CompletedProcess([], 1, stdout="", stderr="display is asleep\n")
            got = loop.execute(cmd, ctx)
            self.assertIs(got["ok"], False)
            self.assertIn("display is asleep", got["reason"])
            self.assertNotIn("\n", got["reason"])
            run.side_effect = OSError("no such file")
            got = loop.execute(cmd, ctx)
            self.assertIs(got["ok"], False)
            self.assertIn("no such file", got["reason"])

    def test_a_failed_start_is_retried_then_waits(self):
        plan = mkplan()
        st = ls.new_state(plan, at())
        st, cmds, _ = ls.step(st, facts(), at(), plan)
        self.assertEqual(types_of(cmds), ["ff"])
        st, cmds, _ = ls.step(st, result(cmds[0]), at(), plan)
        self.assertEqual(types_of(cmds), ["start"])
        st, cmds, _ = ls.step(st, result(cmds[0], ok=False, reason="display asleep"), at(), plan)
        iss = st["issues"]["873"]
        self.assertEqual((iss["status"], iss.get("start_attempts"), iss.get("next_try")), ("starting", 1, at(60)))
        self.assertNotIn("session", iss)
        self.assertEqual(cmds, [])
        st, cmds, _ = ls.step(st, facts(), at(30), plan)
        self.assertNotIn("start", types_of(cmds))
        self.assertNotIn("ff", types_of(cmds))
        st, cmds, _ = ls.step(st, facts(), at(61), plan)
        self.assertEqual(types_of(cmds), ["start"])
        st, cmds, _ = ls.step(st, result(cmds[0], ok=False, reason="display asleep"), at(61), plan)
        iss = st["issues"]["873"]
        self.assertEqual((iss["status"], iss.get("start_attempts"), iss.get("next_try")), ("starting", 2, at(361)))
        st, cmds, _ = ls.step(st, facts(), at(300), plan)
        self.assertNotIn("start", types_of(cmds))
        st, cmds, _ = ls.step(st, facts(), at(361), plan)
        self.assertEqual(types_of(cmds), ["start"])
        st, cmds, _ = ls.step(st, result(cmds[0], ok=False, reason="agterm error"), at(361), plan)
        iss = st["issues"]["873"]
        self.assertEqual(iss["status"], "waiting")
        self.assertEqual(iss["reason"], "session could not be started: agterm error")
        self.assertEqual(types_of(cmds), ["notify"])
        self.assertNotIn("session", iss)

    def test_the_planning_session_is_closed_once_the_coordinator_runs(self):
        plan = mkplan()

        def planning(started_by):
            st = ls.new_state(plan, at())
            st["issues"]["873"] = {"status": "planning", "session": {"id": "S1", "name": "lead-r1-873",
                                                                      "started_by": started_by}}
            return st
        live = {"S1": {"name": "lead-r1-873", "status": "working"}}
        f = feat(stage="in-progress", session="S1", coordinator_running=True)
        st, cmds, _ = ls.step(planning("lead"), facts({"873": f}, live=live), at(), plan)
        closes = [c for c in cmds if c["type"] == "close-session"]
        self.assertEqual([c["session"] for c in closes], ["S1"])
        self.assertEqual(st["issues"]["873"]["status"], "running")
        st, cmds, _ = ls.step(planning("feature"), facts({"873": f}, live=live), at(), plan)
        self.assertNotIn("close-session", types_of(cmds))
        f = feat(stage="decomposition", session="S1", coordinator_running=True)
        st, cmds, _ = ls.step(planning("lead"), facts({"873": f}, live=live), at(), plan)
        self.assertNotIn("close-session", types_of(cmds))
        self.assertEqual(st["issues"]["873"]["status"], "planning")


class RecoverTest(unittest.TestCase):
    def check(self, st, live, features):
        return ls.recover(st, facts(features, live=live)["facts"], at())

    def starts(self, st):
        return [c for c in st["outbox"] if c["type"] == "start" and c["issue"] == 873]

    def test_a_restart_finds_the_session_before_starting_again(self):
        plan = mkplan()
        stored = starting_state(plan)
        stored["issues"]["873"]["start_result"] = {"id": "S9"}  # the id of an earlier start result
        cases = {
            "a feature folder with a recorded session": (
                starting_state(plan), {"S5": {"name": "other", "status": "working"}},
                {"873": feat(stage="decomposition", session="S5")}, "S5"),
            "the stored id is live": (stored, {"S9": {"name": "renamed", "status": "working"}}, {}, "S9"),
            "a live session of the start name": (
                starting_state(plan), {"S7": {"name": f"lead-{RUN}-873", "status": "working"}}, {}, "S7"),
        }
        for name, (st, live, features, sid) in cases.items():
            with self.subTest(name):
                before = copy.deepcopy(st)
                new, cmds, _ = self.check(st, live, features)
                self.assertEqual(st, before)
                iss = new["issues"]["873"]
                self.assertEqual(iss["status"], "planning")
                self.assertEqual(iss["session"]["id"], sid)
                self.assertEqual(cmds, [])
                self.assertEqual(self.starts(new), [])
                self.assertNotIn("intent", iss)
        with self.subTest("liveness unknown"):
            new, cmds, _ = self.check(starting_state(plan), None, {})
            self.assertNotIn("start", types_of(cmds))
            self.assertEqual(self.starts(new), [])
            self.assertIn("session liveness unknown", new["issues"]["873"].get("reason", ""))
            self.assertNotIn("session", new["issues"]["873"])
        with self.subTest("nothing found"):
            new, cmds, _ = self.check(starting_state(plan), {}, {})
            self.assertEqual(types_of(cmds), ["start"])
            self.assertEqual(len(self.starts(new)), 1)
            self.assertEqual(cmds[0]["issue"], 873)

    def test_a_session_gone_before_the_feature_folder_is_reported(self):
        plan = mkplan()
        st = ls.new_state(plan, at())
        st["issues"]["873"] = {"status": "planning", "session": {"id": "S1", "name": "lead-r1-873",
                                                                  "started_by": "lead"}}
        st, cmds, _ = ls.step(st, facts({}, live={"S2": {"name": "x", "status": "working"}}), at(), plan)
        iss = st["issues"]["873"]
        self.assertEqual(iss["status"], "waiting")
        self.assertEqual(iss["reason"], "feature session ended before the feature folder existed")
        self.assertEqual(types_of(cmds).count("notify"), 1)
        self.assertNotIn("start", types_of(cmds))


class PauseTest(unittest.TestCase):
    def test_a_permission_block_of_ten_minutes_pauses_the_run(self):
        plan = mkplan(((873, []), (874, [])))
        st = ls.new_state(plan, at())
        st["issues"]["873"] = {"status": "running", "session": {"id": "S1", "name": "f", "started_by": "lead"}}
        f = {"873": feat(session="S1", tasks={"1": task(flow_done=False, open_action=True)})}

        def blocked(status):
            return {"S1": {"name": "feature-873", "status": status}}
        for sec in (0, 300, 599):
            st, cmds, _ = ls.step(st, facts(f, live=blocked("blocked")), at(sec), plan)
            self.assertEqual(st["status"], "running", sec)
            self.assertNotIn("notify", types_of(cmds), sec)
        st, cmds, _ = ls.step(st, facts(f, live=blocked("blocked")), at(600), plan)
        self.assertEqual(st["status"], "paused: permission block feature-873")
        self.assertEqual(types_of(cmds).count("notify"), 1)
        self.assertFalse({"ff", "start"} & set(types_of(cmds)))
        st, cmds, _ = ls.step(st, facts(f, live=blocked("blocked")), at(650), plan)
        self.assertNotIn("notify", types_of(cmds))
        self.assertFalse({"ff", "start"} & set(types_of(cmds)))
        st, cmds, _ = ls.step(st, facts(f, live=blocked("working")), at(700), plan)
        self.assertEqual(st["status"], "running")
        self.assertNotIn("blocked_since", st["issues"]["873"])


class RunCliTest(Tmp):
    def setUp(self):
        super().setUp()
        self.ws = self.tmp / "ws"
        self.rd = self.ws / "leader" / RUN
        self.rd.mkdir(parents=True)
        self.plan = mkplan()
        self.calls = 0

    def bump(self, *a, **k):
        self.calls += 1

    def go(self, *args, inside=True, verify=None, lock=None):
        patches = [mock.patch.object(flowy_lead, "ws_dir", return_value=self.ws),
                   mock.patch.object(flowy_lead_plan, "verify",
                                     **({"side_effect": verify} if verify else {"return_value": (self.plan, {})})),
                   mock.patch.object(loop.Loop, "run", side_effect=self.bump, autospec=True)]
        if lock:
            patches.append(mock.patch.object(flowy_lead, "RunLock", side_effect=lock))
        env = {k: v for k, v in os.environ.items() if k not in ("AGTERM_ENABLED", "FLOWY_RUNTIME")}
        if inside:
            env["AGTERM_ENABLED"] = "1"
        out = tempfile.TemporaryFile("w+")
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(sys, "stdout", out), \
                mock.patch.object(sys, "stderr", out):
            for p in patches:
                p.start()
            try:
                code = flowy_lead.main(["run", RUN, *args])
            finally:
                for p in reversed(patches):
                    p.stop()
        out.seek(0)
        return code, out.read()

    def test_run_refusals(self):
        code, text = self.go(inside=False)
        self.assertEqual(code, 2)
        self.assertIn("flowy lead run needs agterm", text)
        code, text = self.go(verify=flowy_lead_plan.PlanError("plan.json changed since confirm"))
        self.assertEqual(code, 1)
        self.assertIn("plan.json changed since confirm", text)
        held = flowy_lead.LockHeld("run r1 is held by pid 4242 on host1 since 2027-01-02T10:00:00Z")
        code, text = self.go(lock=held)
        self.assertEqual(code, 1)
        self.assertIn("pid 4242", text)
        self.assertEqual(self.calls, 0)
        code, _ = self.go("--leader-model", "m1")
        self.assertEqual(code, 0)
        self.assertEqual(flowy_lead.load_state(self.rd)["leader_model"], "m1")
        code, _ = self.go("--leader-model", "m2")
        self.assertEqual(code, 0)
        self.assertEqual(flowy_lead.load_state(self.rd)["leader_model"], "m1")
        self.assertEqual(self.calls, 2)

        with self.subTest("a stopped run is reopened after the plan is confirmed again"):
            st = ls.new_state(self.plan, at())
            st.update(status="stopped: run budget spent", stopped="stopped: run budget spent")
            st["issues"]["873"] = {"status": "waiting", "wait": "start", "reason": "start failed: x",
                                   "start_attempts": 3, "next_try": at(5)}
            flowy_lead.save_state(self.rd, st, [])
            code, _ = self.go()
            self.assertEqual(code, 0)
            new = flowy_lead.load_state(self.rd)
            self.assertEqual(new["status"], "running")
            self.assertEqual(new["issues"]["873"]["status"], "todo")
            self.assertNotIn("start_attempts", new["issues"]["873"])
            self.assertNotIn("next_try", new["issues"]["873"])
            done = ls.new_state(self.plan, at())
            done["status"] = "done"
            flowy_lead.save_state(self.rd, done, [])
            self.go()
            self.assertEqual(flowy_lead.load_state(self.rd)["status"], "done")


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True).stdout.strip()


class FfGitTest(Tmp):
    def setUp(self):
        super().setUp()
        origin = self.tmp / "origin.git"
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(origin)], check=True)
        self.repo, self.other = self.tmp / "repo", self.tmp / "other"
        for d in (self.repo, self.other):
            subprocess.run(["git", "clone", "-q", str(origin), str(d)], check=True, capture_output=True)
            for k, v in (("user.email", "t@example.com"), ("user.name", "T"), ("init.defaultBranch", "main")):
                git(d, "config", k, v)
        git(self.repo, "checkout", "-q", "-B", "main")
        (self.repo / "a.txt").write_text("1\n")
        git(self.repo, "add", "a.txt")
        git(self.repo, "commit", "-qm", "one")
        git(self.repo, "push", "-q", "origin", "main")
        git(self.other, "pull", "-q", "origin", "main")
        self.ctx = types.SimpleNamespace(repo=str(self.repo), base="main", run_dir=self.tmp / "run",
                                         ws_dir=self.tmp / "ws", run=RUN, plan=mkplan(), ws_name="ws")
        self.n = 0

    def push_ahead(self):
        self.n += 1
        (self.other / "a.txt").write_text(f"{self.n + 1}\n")
        git(self.other, "commit", "-qam", f"more {self.n}")
        git(self.other, "push", "-q", "origin", "main")

    def ff(self):
        return loop.execute({"id": "ff-873-1", "type": "ff", "issue": 873, "base": "main"}, self.ctx)

    def test_fast_forward_only_a_clean_base_checkout(self):
        self.push_ahead()
        got = self.ff()
        self.assertIs(got["ok"], True, got)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), git(self.repo, "rev-parse", "origin/main"))
        self.push_ahead()
        (self.repo / "a.txt").write_text("dirty\n")
        head = git(self.repo, "rev-parse", "HEAD")
        got = self.ff()
        self.assertIs(got["ok"], False)
        self.assertTrue(got["reason"])
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), head)
        git(self.repo, "checkout", "-q", "--", "a.txt")
        git(self.repo, "checkout", "-qb", "side")
        got = self.ff()
        self.assertIs(got["ok"], False)
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), head)
        git(self.repo, "checkout", "-q", "main")
        (self.repo / "b.txt").write_text("local\n")
        git(self.repo, "add", "b.txt")
        git(self.repo, "commit", "-qm", "local only")
        head = git(self.repo, "rev-parse", "HEAD")
        got = self.ff()  # diverged: origin/main has a commit the checkout lacks
        self.assertIs(got["ok"], False)
        self.assertTrue(got["reason"])
        self.assertEqual(git(self.repo, "rev-parse", "HEAD"), head)


FAKE_SPAWN = """#!/bin/sh
# test only: a flowy-spawn that records its call, prints an id and makes the feature folder of the ticket
echo "$@" >> "$STUB_DIR/spawn.calls"
mkdir -p "$STUB_WS/features/873_x"
cat > "$STUB_WS/features/873_x/state.json" <<'JSON'
{"feature": "873_x", "ticket": "873", "stage": "in-progress", "branch": "epic/873_x", "pr": 40,
 "tasks": {"1": {"stage": "merged", "depends": [], "flow": {"step": "done", "open": []}}}}
JSON
echo S-1
"""

FAKE_GH = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
if a[:2] == ["pr", "view"]:
    merged = os.path.exists(os.path.join(os.environ["STUB_DIR"], "merged"))
    print(json.dumps({"state": "MERGED" if merged else "OPEN", "mergedAt": "2027-01-02T10:00:00Z" if merged else None,
                      "headRefOid": "abc", "updatedAt": "2027-01-02T09:00:00Z", "url": "u",
                      "statusCheckRollup": [], "baseRefName": "main", "isDraft": False, "reviewDecision": "",
                      "mergeable": "MERGEABLE", "mergeStateStatus": "CLEAN"}))
else:
    print("[]")
'''

AGTERMCTL = r'''#!/usr/bin/env python3
import json, os, sys
a = sys.argv[1:]
if a[:2] == ["window", "list"]:
    print(json.dumps({"result": {"windows": [{"id": "W1", "open": True}]}}))
elif "tree" in a:
    sessions = json.loads(open(os.path.join(os.environ["STUB_DIR"], "tree.json")).read())
    print(json.dumps({"result": {"tree": {"workspaces": [{"id": "WS", "sessions": sessions}]}}}))
else:
    print(json.dumps({"result": {}}))
'''


class RunProcessTest(Tmp):
    def test_one_issue_runs_to_done_and_a_second_process_exits(self):
        fh = self.tmp / "fh"
        copy_tree(ROOT / "bin", fh / "bin")
        home, stub, repo = self.tmp / "home", self.tmp / "stub", self.tmp / "repo"
        for d in (home, stub, repo):
            d.mkdir()
        subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
        ws = fh / "workspaces" / "ws"
        ws.mkdir(parents=True)
        (ws / "flowy.yaml").write_text(f"version: 1\nname: ws\nrepo: {repo}\ngithub:\n  repo: o/r\ngit:\n  base: main\n")
        plan = dict(mkplan(), workspace="ws", max_added_issues=3)
        rd = ws / "leader" / RUN
        rd.mkdir(parents=True)
        (rd / "plan.json").write_text(json.dumps(plan))
        rec = {"workspace": "ws", "run": RUN, "plan_sha256": hashlib.sha256((rd / "plan.json").read_bytes()).hexdigest(),
               "required_checks": ["ci"], "base": "main", "leader_model": plan["leader_model"]}
        conf = home / ".config" / "flowy" / "leader"
        conf.mkdir(parents=True)
        (conf / f"ws-{RUN}.json").write_text(json.dumps(rec))
        (stub / "tree.json").write_text("[]")
        bindir = self.tmp / "bin"
        bindir.mkdir()
        write_exec(bindir / "agtermctl", AGTERMCTL)
        write_exec(bindir / "gh", FAKE_GH)
        write_exec(self.tmp / "spawn", FAKE_SPAWN)
        env = {"PATH": f"{bindir}:/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin", "HOME": str(home),
               "FLOWY_TEST": "1", "AGTERM_ENABLED": "1", "FLOWY_CONFIG_WS": "ws", "FLOWY_NOTIFY": "off",
               "FLOWY_LEAD_SPAWN": str(self.tmp / "spawn"), "STUB_DIR": str(stub), "STUB_WS": str(ws),
               "XDG_CONFIG_HOME": str(home / ".config"), "AGTERM_SESSION_ID": "S-LEADER"}
        cmd = [sys.executable, "-I", str(fh / "bin" / "flowy_lead.py"), "run", RUN, "--poll", "0.05"]
        first = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        calls = stub / "spawn.calls"
        try:
            deadline = time.time() + 60
            while not calls.exists() and time.time() < deadline and first.poll() is None:
                time.sleep(0.05)
            self.assertTrue(calls.exists(), "the issue was never started")
            second = subprocess.run(cmd, env=env, capture_output=True, text=True, timeout=60)
            self.assertEqual(second.returncode, 1, second.stdout + second.stderr)
            self.assertIn(str(first.pid), second.stdout + second.stderr)
            (stub / "merged").write_text("")
            out, _ = first.communicate(timeout=60)
            self.assertEqual(first.returncode, 0, out)
        finally:
            if first.poll() is None:
                first.kill()
                first.wait()
        self.assertEqual(flowy_lead.load_state(rd)["status"], "done")
        self.assertTrue((rd / "report.md").is_file())
        self.assertEqual(len(calls.read_text().splitlines()), 1)


if __name__ == "__main__":
    unittest.main()
