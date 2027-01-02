"""flowy lead after a merge: base CI, issues, sessions and cleanup (task 7 of 873)."""
import json
import os
import pathlib
import sys
import tempfile
import types
import unittest
from unittest import mock

from tests import test_flowy_lead_step as T
from tests.helpers import BIN, write_exec
from tests.test_flowy_action_session import AGTERMCTL_STUB

if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))
import flowy_cleanup  # noqa: E402
import flowy_commands  # noqa: E402
import flowy_lead_after as la  # noqa: E402
import flowy_lead_loop as loop  # noqa: E402
import flowy_lead_step as ls  # noqa: E402
import flowy_statefile  # noqa: E402

NOW = T.NOW


class FakeGh:
    """gh (args, cwd, timeout) -> (code, out, err): check runs, issue states, sub-issues; records its calls."""

    def __init__(self, runs=None, exit_code=0, states=None, subs=None, fail_close=()):
        self.runs, self.exit_code, self.calls = runs, exit_code, []
        self.states = dict(states or {})
        self.subs = subs
        self.fail_close = set(fail_close)

    def __call__(self, args, cwd=None, timeout=60):
        args = [str(a) for a in args]
        self.calls.append(args)
        if self.exit_code:
            return self.exit_code, "", "gh failed"
        if args[0] == "api" and "check-runs" in args[1]:
            return 0, "".join(json.dumps(r) + "\n" for r in self.runs or []), ""
        if args[0] == "api" and args[1].endswith("/sub_issues"):
            rows = [{"number": n, "state": self.states.get(n, "open")} for n in self.subs or []]
            return 0, ("".join(json.dumps(r) + "\n" for r in rows) if "--jq" in args else json.dumps(rows)), ""
        if args[:2] == ["issue", "view"]:
            return 0, json.dumps({"state": self.states.get(int(args[2]), "open").upper()}), ""
        if args[:2] == ["issue", "close"]:
            n = int(args[2])
            if n in self.fail_close:
                return 1, "", f"cannot close {n}"
            self.states[n] = "closed"
            return 0, "", ""
        return 1, "", "unexpected " + " ".join(args)

    def closed(self):
        return [int(c[2]) for c in self.calls if c[:2] == ["issue", "close"]]


def run_of(name, status="completed", conclusion="success"):
    return {"name": name, "status": status, "conclusion": conclusion}


class AfterTest(unittest.TestCase):
    def test_base_ci_of_the_merge_commit(self):
        ok = [run_of("unit"), run_of("lint", conclusion="skipped")]
        gh = FakeGh(runs=ok)
        self.assertEqual(la.base_ci(gh, "o/r", "m1")[0], "passed")
        api = [c for c in gh.calls if c[0] == "api"][0]
        self.assertIn("repos/o/r/commits/m1/check-runs", api[1])
        self.assertIn("--paginate", api)
        status, name = la.base_ci(FakeGh(runs=ok + [run_of("integration", conclusion="failure")]), "o/r", "m1")
        self.assertEqual(status, "failed")
        self.assertIn("integration", name)
        self.assertEqual(la.base_ci(FakeGh(runs=ok + [run_of("slow", "in_progress", None)]), "o/r", "m1")[0],
                         "pending")
        self.assertEqual(la.base_ci(FakeGh(runs=[]), "o/r", "m1")[0], "none")
        self.assertEqual(la.base_ci(FakeGh(exit_code=1), "o/r", "m1")[0], "unknown")

    def test_sub_issues_then_the_parent_are_closed(self):
        state = {"issue": 873, "pr": 40,
                 "tasks": {"1": {"issue": 901}, "2": {"issue": 902}, "3": {"issue": 903}}}
        gh = FakeGh(states={901: "closed", 902: "open", 903: "open", 873: "open"}, subs=[901, 902, 903])
        got = la.close_issues(gh, "o/r", state)
        self.assertTrue(got["ok"], got)
        self.assertEqual(gh.closed(), [902, 903, 873])
        calls = [" ".join(c[:3]) for c in gh.calls]
        self.assertIn("issue view 873", calls)
        self.assertLess(calls.index("issue view 873"), calls.index("issue close 873"))
        with self.subTest("a failing sub-issue keeps the parent open"):
            gh = FakeGh(states={901: "closed", 902: "open", 903: "open", 873: "open"}, subs=[901, 902, 903],
                        fail_close=[903])
            got = la.close_issues(gh, "o/r", state)
            self.assertFalse(got["ok"])
            self.assertIn("903", got["reason"])
            self.assertNotIn(873, gh.closed())
        with self.subTest("a closed parent is not closed again"):
            gh = FakeGh(states={901: "closed", 902: "closed", 903: "closed", 873: "closed"}, subs=[901, 902, 903])
            got = la.close_issues(gh, "o/r", state)
            self.assertTrue(got["ok"], got)
            self.assertEqual(gh.closed(), [])
        with self.subTest("a linked sub-issue that state.json does not know keeps the parent open"):
            gh = FakeGh(states={901: "closed", 902: "closed", 903: "closed", 950: "open", 873: "open"},
                        subs=[901, 902, 903, 950], fail_close=[950])
            la.close_issues(gh, "o/r", state)
            self.assertNotIn(873, gh.closed())

    def test_sub_issue_listing_is_a_get_and_untracked_children_stay_open(self):
        state = {"issue": 873, "pr": 40, "tasks": {"1": {"issue": 901}}}
        gh = FakeGh(states={901: "open", 950: "open", 873: "open"}, subs=[901, 950])
        got = la.close_issues(gh, "o/r", state)
        listing = [c for c in gh.calls if c[0] == "api"][0]
        self.assertEqual(listing[listing.index("--method") + 1], "GET")
        self.assertTrue(got["ok"], got)
        self.assertEqual(gh.closed(), [901])
        with self.subTest("a child of another repository is refused before any write"):
            class Other(FakeGh):
                def __call__(self, args, cwd=None, timeout=60):
                    code, out, err = super().__call__(args, cwd, timeout)
                    if args[0] == "api" and out:
                        out = out.replace("}", ', "repository_url": "https://api.github.com/repos/x/y"}')
                    return code, out, err
            gh = Other(states={901: "open", 873: "open"}, subs=[901])
            self.assertFalse(la.close_issues(gh, "o/r", state)["ok"])
            self.assertEqual(gh.closed(), [])

    def test_only_recorded_sessions_are_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            fdir = write_feature(pathlib.Path(tmp))
            issue = {"status": "running", "session": {"id": "S3", "name": "lead-r1-5", "started_by": "lead"}}
            with mock.patch.dict(os.environ, {"AGTERM_SESSION_ID": "S0"}), \
                    mock.patch.object(flowy_statefile, "device_id", return_value="dev-1"):
                ids = la.recorded_sessions(fdir, issue)
                self.assertEqual(sorted(ids), ["S1", "S2", "S3"])
                other = {"status": "running", "session": {"id": "S4", "started_by": "name"}}
                self.assertNotIn("S4", la.recorded_sessions(fdir, other))
                calls = []

                def close(sid, window):
                    calls.append(sid)
                    return "refused" if sid == "S2" else None

                got = la.close_sessions(ids + ["S3"], close)
            self.assertEqual(sorted(calls), ["S1", "S2", "S3"])
            self.assertFalse(got["ok"])
            self.assertIn("S2", got["reason"])
            self.assertNotIn("S0", calls + ids)
            self.assertNotIn("S4", calls + ids)
            calls.clear()
            self.assertTrue(la.close_sessions(["S1", "S3"], lambda sid, window: calls.append(sid))["ok"])
            self.assertEqual(calls, ["S1", "S3"])

    def test_cleanup_runs_only_when_allowed(self):
        fdir = "/tmp/feature"
        with mock.patch("flowy_cleanup.load_settings", autospec=True) as settings, \
                mock.patch("flowy_commands.cleanup_helper", autospec=True) as helper:
            settings.return_value = types.SimpleNamespace(auto=False)
            self.assertEqual({k: v for k, v in la.cleanup(fdir).items() if k in ("ok", "skipped")},
                             {"ok": True, "skipped": "cleanup.auto is off"})
            helper.assert_not_called()
            settings.return_value = types.SimpleNamespace(auto=True)
            helper.return_value = "cleaned"
            self.assertTrue(la.cleanup(fdir)["ok"])
            helper.assert_called_once_with(fdir)
            helper.side_effect = flowy_commands.PollError("x")
            got = la.cleanup(fdir)
            self.assertIs(got["ok"], False)
            self.assertEqual(got["reason"], "x")
        with self.subTest("a task PR: no cleanup before the coordinator records the merge"):
            plan = T.mkplan(((5, []),))
            feat = lambda stage: T.feature(  # noqa: E731
                tasks={"1": T.task(stage), "2": T.task("todo", flow_done=None, waits_base_merge=True)},
                base_prs=[merged(41, head="b1")])
            st = by_run(T.running_state(plan, i5="ready-for-merge"), 41, "b1")
            st, cmds, _ = drive(st, plan, T.facts({"5": feat("pr-review")}), passes=6)
            self.assertNotIn("cleanup", types_of(cmds))
            st, cmds, _ = drive(st, plan, T.facts({"5": feat("merged")}), passes=6)
            self.assertIn("cleanup", types_of(cmds))


def write_feature(root):
    fdir = root / "features" / "5_x"
    fdir.mkdir(parents=True)
    (fdir / "state.json").write_text(json.dumps({"feature": "5_x", "ticket": "5", "stage": "in-progress",  # raw-state-ok
                                                 "tasks": {"1": {"stage": "merged"}}}))  # raw-state-ok
    (fdir / "state.local.json").write_text(json.dumps({  # raw-state-ok
        "dir": os.path.realpath(fdir), "device": "dev-1", "orchestrator": {"session": "S1"},
        "tasks": {"1": {"session": "S2"}}}))
    return fdir


# ---- step --------------------------------------------------------------------------------------------------------

def merged(n=40, sha="m1", **kw):
    return dict(T.pr(n, state="merged", **kw), merged_sha=sha)


def done_feature(prs=None, **kw):
    return T.feature(tasks={"1": T.task("merged")}, all_tasks_merged=True, branch="feat/5-x",
                     base_prs=prs if prs is not None else [merged()], **kw)


def by_run(st, pr=40, head="a1"):
    st = json.loads(json.dumps(st))
    st.setdefault("merges", {})[str(pr)] = {"head": head, "tried": True}
    st.setdefault("merge_heads", {})[str(pr)] = [head]
    return st


def answer(cmd, ci="passed", fail=(), pending=0, seen=None):
    seen = seen if seen is not None else {}
    ok = cmd["type"] not in fail
    ev = {"type": "result", "id": cmd["id"], "ok": ok, "reason": "" if ok else "gh down"}
    if cmd["type"] == "base-ci":
        seen["base-ci"] = seen.get("base-ci", 0) + 1
        ev["ci"] = "pending" if seen["base-ci"] <= pending else ci
    return ev


def drive(st, plan, feats, passes=14, **kw):
    """Passes of facts; every command is answered at once. Returns (state, command list, decision list)."""
    seen, allc, alld = {}, [], []
    for _ in range(passes):
        if st["status"] != "running":
            break
        facts = feats() if callable(feats) else feats
        st, cmds, decs = ls.step(st, facts, NOW, plan)
        allc += cmds
        alld += decs
        queue = list(cmds)
        while queue:
            cmd = queue.pop(0)
            st, more, d = ls.step(st, answer(cmd, seen=seen, **kw), NOW, plan)
            allc += more
            alld += d
            queue += more
    return st, allc, alld


def types_of(cmds, names=("base-ci", "close-issues", "close-sessions", "cleanup")):
    return [c["type"] for c in cmds if c["type"] in names]


class AfterStepTest(unittest.TestCase):
    def one(self):
        plan = T.mkplan(((5, []),))
        return plan, by_run(T.running_state(plan, i5="ready-for-merge"))

    def test_a_red_base_ci_stops_the_run(self):
        plan = T.mkplan()
        feats = {"5": done_feature()}
        base = by_run(T.running_state(plan, i5="ready-for-merge"))
        with self.subTest("pending: one base-ci per pass, no stop"):
            st, seen = base, []
            for _ in range(3):
                st, cmds, _ = ls.step(st, T.facts(feats, base_ci="pending"), NOW, plan)
                seen += [c for c in cmds if c["type"] == "base-ci"]
                self.assertEqual(len([c for c in cmds if c["type"] == "base-ci"]), 1)
                self.assertEqual(st["status"], "running")
                for c in cmds:
                    st, _, _ = ls.step(st, answer(c, ci="pending", pending=9), NOW, plan)
            self.assertEqual({c["sha"] for c in seen}, {"m1"})
            self.assertEqual(st["issues"]["5"].get("after", {}).get("ci"), "pending")
        with self.subTest("failed: the run stops once and reports"):
            st, cmds, _ = ls.step(base, T.facts(feats, base_ci="pending"), NOW, plan)
            for c in cmds:
                st, _, _ = ls.step(st, answer(c, ci="failed"), NOW, plan)
            st, cmds, _ = ls.step(st, T.facts(feats, base_ci="failed"), NOW, plan)
            self.assertEqual(st["status"], "stopped: red base CI")
            self.assertIn("report", [c["type"] for c in cmds])
            self.assertEqual(st["issues"]["7"]["status"], "todo")
        with self.subTest("passed: the next issue may start"):
            st, cmds, _ = drive(base, plan, T.facts(feats))
            self.assertEqual(st["issues"]["5"].get("after", {}).get("ci"), "passed")
            self.assertIn(("ff", 7), [(c["type"], c["issue"]) for c in cmds])
        with self.subTest("unknown three passes in a row: keeps checking, one decision, no stop"):
            st, checks, unknown = base, 0, []
            for _ in range(3):
                st, cmds, decs = ls.step(st, T.facts(feats, base_ci="unknown"), NOW, plan)
                unknown += [d for d in decs if "unknown" in f"{d['what']} {d['reason']}".lower()]
                checks += len([c for c in cmds if c["type"] == "base-ci"])
                self.assertEqual(st["status"], "running")
                for c in cmds:
                    st, _, more = ls.step(st, answer(c, ci="unknown"), NOW, plan)
                    unknown += [d for d in more if "unknown" in f"{d['what']} {d['reason']}".lower()]
            self.assertEqual(checks, 3)
            self.assertEqual(len(unknown), 1)
        with self.subTest("a merged task PR with CI pending holds the next task PR"):
            plan2 = T.mkplan(((5, []),))
            plan2["issues"][0]["merge"] = "script"
            feat = T.feature(tasks={"1": T.task("merged"), "2": T.task("pr-review")},
                             base_prs=[merged(41, head="b1"), T.pr(42, head="c1")])
            st = by_run(T.running_state(plan2, i5="ready-for-merge"), 41, "b1")
            for ci in ("pending", "pending"):
                st, cmds, _ = ls.step(st, T.facts({"5": feat}, base_ci=ci, grant={"ok": True}), NOW, plan2)
                self.assertNotIn("merge", [c["type"] for c in cmds])
                for c in cmds:
                    st, more, _ = ls.step(st, answer(c, ci="pending", pending=9), NOW, plan2)
                    self.assertNotIn("merge", [m["type"] for m in more])
            st, cmds, _ = drive(st, plan2, T.facts({"5": feat}, grant={"ok": True}), passes=4)
            self.assertIn(("merge", 42), [(c["type"], c["pr"]) for c in cmds])
        with self.subTest("a one-issue run stops on a red base CI, not done"):
            plan1, st = self.one()
            st, cmds, _ = ls.step(st, T.facts({"5": done_feature()}, base_ci="failed"), NOW, plan1)
            self.assertEqual(st["status"], "stopped: red base CI")
        with self.subTest("a one-issue run is done only after its after steps"):
            plan1, st = self.one()
            st, cmds, _ = ls.step(st, T.facts({"5": done_feature()}, base_ci="pending"), NOW, plan1)
            self.assertEqual(st["status"], "running")
            self.assertIn("base-ci", [c["type"] for c in cmds])
            st, _, _ = drive(st, plan1, T.facts({"5": done_feature()}))
            self.assertEqual(st["status"], "done")

    def test_a_merge_outside_the_run_is_reported(self):
        plan = T.mkplan(((5, []),))
        st = T.running_state(plan, i5="ready-for-merge")
        feats = {"5": done_feature()}
        st, cmds, decs = ls.step(st, T.facts(feats), NOW, plan)
        outside = [d for d in decs if d["what"] == "merged outside the run"]
        self.assertEqual(len(outside), 1)
        self.assertEqual(outside[0]["by"], "outside the run")
        self.assertEqual(len([c for c in cmds if c["type"] == "notify"]), 1)
        for c in cmds:
            st, more, _ = ls.step(st, answer(c), NOW, plan)
            cmds += more
        self.assertIn("base-ci", types_of(cmds))
        st, cmds2, decs2 = ls.step(st, T.facts(feats), NOW, plan)
        self.assertEqual([d for d in decs2 if d["what"] == "merged outside the run"], [])
        self.assertEqual([c for c in cmds2 if c["type"] == "notify"], [])
        with self.subTest("a merge of the run is not reported"):
            plan1, st = self.one()
            st, cmds, decs = ls.step(st, T.facts(feats), NOW, plan1)
            self.assertEqual([d for d in decs if d["what"] == "merged outside the run"], [])

    def test_after_steps_run_once_in_order(self):
        plan, st = self.one()
        feats = {"5": done_feature()}
        st, cmds, _ = drive(st, plan, T.facts(feats), pending=1)
        self.assertEqual(types_of(cmds), ["base-ci", "base-ci", "close-issues", "close-sessions", "cleanup"])
        self.assertEqual(st["status"], "done")
        self.assertEqual({c["sha"] for c in cmds if c["type"] == "base-ci"}, {"m1"})
        with self.subTest("a failing close-issues is tried 3 times, then the run goes on"):
            plan, st = self.one()
            st, cmds, decs = drive(st, plan, T.facts(feats), fail=("close-issues",))
            self.assertEqual(types_of(cmds), ["base-ci"] + ["close-issues"] * 3 + ["close-sessions", "cleanup"])
            self.assertTrue([d for d in decs if "gave up" in f"{d['what']} {d['reason']}"])
            self.assertTrue([c for c in cmds if c["type"] == "notify"])
            self.assertEqual(st["status"], "done")


# ---- integration -------------------------------------------------------------------------------------------------

class SessionProcessTest(unittest.TestCase):
    def test_recorded_sessions_are_closed_through_agtermctl(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = pathlib.Path(tmp).resolve()
            stub, bindir, ws = tmp / "stub", tmp / "bin", tmp / "ws"
            stub.mkdir()
            bindir.mkdir()
            write_exec(bindir / "agtermctl", AGTERMCTL_STUB)
            (stub / "tree.json").write_text(json.dumps(
                [{"id": f"S{i}", "name": f"s{i}", "pid": 0} for i in range(5)]))
            fdir = write_feature(ws)
            rd = ws / "leader" / "r1"
            rd.mkdir(parents=True)
            plan = T.mkplan(((5, []),))
            state = ls.new_state(plan, NOW)
            state["issues"]["5"] = {"status": "done", "session": {"id": "S3", "name": "lead-r1-5",
                                                                  "started_by": "lead"}}
            ctx = types.SimpleNamespace(ws_dir=ws, run=plan["run"], run_dir=rd, plan=plan, state=state,
                                        repo=str(tmp), ws_name="ws", base="main")
            env = {"PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}", "STUB_DIR": str(stub),
                   "AGTERM_SESSION_ID": "S0", "FLOWY_NOTIFY": "off"}
            with mock.patch.dict(os.environ, env), mock.patch.object(flowy_statefile, "device_id",
                                                                      return_value="dev-1"):
                got = loop.execute({"id": "close-sessions-5-1", "type": "close-sessions", "issue": 5}, ctx)
            self.assertTrue(got["ok"], got)
            left = sorted(s["id"] for s in json.loads((stub / "tree.json").read_text()))
            self.assertEqual(left, ["S0", "S4"])
            self.assertTrue(fdir.exists())


if __name__ == "__main__":
    unittest.main()
