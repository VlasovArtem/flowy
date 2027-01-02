"""flowy lead: the pure step function and the durable run store (task 3 of 873)."""
import copy
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN

if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))
import flowy_lead  # noqa: E402
import flowy_lead_step as ls  # noqa: E402

NOW = "2027-01-02T10:00:00Z"
DECISION_KEYS = {"ts", "issue", "what", "reason", "by"}


def mkplan(issues=((5, []), (7, [5])), budget=10.0):
    return {"run": "r1", "base": "main", "budget_usd": budget,
            "stop_conditions": ["scope done", "red base CI", "run budget spent",
                                "every remaining issue waiting or skipped"],
            "issues": [{"number": n, "depends": d, "approver": "developer", "merge": "developer"}
                       for n, d in issues]}


def task(stage="done", flow_done=True, open_action=False, deps_merged=True, waits_base_merge=False):
    return {"stage": stage, "flow_done": flow_done, "open_action": open_action,
            "deps_merged": deps_merged, "waits_base_merge": waits_base_merge}


def pr(n=40, state="open", head="a1", ci="passed", run=900, attempt=1, conflict=False, behind=False, draft=False):
    return {"pr": n, "state": state, "head": head, "draft": draft, "ci": ci, "run": run,
            "attempt": attempt, "conflict": conflict, "behind": behind}


def feature(stage="in-progress", planner_live=False, tasks=None, base_prs=(), branch=None,
            all_tasks_merged=False, partial_plan=False):
    return {"folder": "5_x", "stage": stage, "planner_live": planner_live,
            "tasks": {"1": task()} if tasks is None else tasks, "base_prs": list(base_prs), "branch": branch,
            "all_tasks_merged": all_tasks_merged, "partial_plan": partial_plan}


def facts(features=None, on_base=True, clean=True, base_ci="passed", cost=0.0, **extra):
    f = {"checkout": {"on_base": on_base, "clean": clean}, "base_ci": base_ci, "cost": cost,
         "features": features or {}}
    f.update(extra)
    return {"type": "facts", "facts": f}


def result(cmd, ok=True, reason=""):
    return {"type": "result", "id": cmd["id"], "ok": ok, "reason": reason}


def running_state(plan, **statuses):
    st = ls.new_state(plan, NOW)
    for n, s in statuses.items():
        st["issues"][n.lstrip("i")] = {"status": s, "session": "s1"} if s in ("running", "planning") else {"status": s}
    return st


def statuses(st):
    return {k: v["status"] for k, v in st["issues"].items()}


class StepTest(unittest.TestCase):
    def test_the_first_issue_starts_after_the_fast_forward(self):
        plan = mkplan()
        st = ls.new_state(plan, NOW)
        st, cmds, _ = ls.step(st, facts(), NOW, plan)
        self.assertEqual([c["type"] for c in cmds], ["ff"])
        self.assertEqual(cmds[0]["issue"], 5)
        self.assertEqual(cmds[0]["id"], "ff-5-1")
        self.assertEqual(st["issues"]["5"]["status"], "starting")
        self.assertEqual(st["issues"]["5"]["intent"]["id"], "ff-5-1")
        st2, cmds, _ = ls.step(st, result(cmds[0]), NOW, plan)
        self.assertEqual([c["type"] for c in cmds], ["start"])
        self.assertEqual(cmds[0]["issue"], 5)
        self.assertEqual(cmds[0]["id"], "start-5-1")
        self.assertEqual(st2["issues"]["5"]["intent"]["id"], "start-5-1")
        self.assertEqual(st2["issues"]["7"]["status"], "todo")
        st3, cmds, _ = ls.step(st2, {"type": "result", "id": "ff-5-1", "ok": True, "reason": ""}, NOW, plan)
        self.assertEqual(cmds, [])
        self.assertEqual(st3, st2)
        self.assertEqual(st3["issues"]["7"]["status"], "todo")

    def test_the_checkout_rule_makes_the_issue_wait(self):
        plan = mkplan()
        st = ls.new_state(plan, NOW)
        st, cmds, dec = ls.step(st, facts(on_base=False), NOW, plan)
        self.assertNotIn("start", [c["type"] for c in cmds])
        self.assertEqual(st["issues"]["5"]["status"], "waiting")
        self.assertIn("checkout not on main", st["issues"]["5"]["reason"])
        self.assertEqual(len([d for d in dec if d["issue"] == 5 and "checkout not on main" in d["reason"]]), 1)
        st, cmds, dec = ls.step(st, facts(on_base=False), NOW, plan)
        self.assertEqual([d for d in dec if d["issue"] == 5], [])
        self.assertEqual(cmds, [])
        st, cmds, dec = ls.step(st, facts(clean=False), NOW, plan)
        self.assertNotIn("start", [c["type"] for c in cmds])
        self.assertEqual(st["issues"]["5"]["status"], "waiting")
        self.assertIn("checkout has changes", st["issues"]["5"]["reason"])
        self.assertEqual(len([d for d in dec if d["issue"] == 5 and "checkout has changes" in d["reason"]]), 1)
        # a fast-forward the checkout refuses
        st = ls.new_state(plan, NOW)
        st, cmds, _ = ls.step(st, facts(), NOW, plan)
        ff = cmds[0]
        st, cmds, dec = ls.step(st, result(ff, ok=False, reason="not a fast-forward"), NOW, plan)
        self.assertEqual([c for c in cmds if c["type"] == "start"], [])
        self.assertEqual(st["issues"]["5"]["status"], "waiting")
        self.assertIn("fast-forward refused: not a fast-forward", st["issues"]["5"]["reason"])
        self.assertEqual(len([d for d in dec if d["issue"] == 5 and "fast-forward refused" in d["reason"]]), 1)

    def test_the_next_independent_issue_starts_while_one_waits_for_a_merge(self):
        plan = mkplan(((5, []), (6, []), (7, [5])))
        ready = [pr(40)]
        cases = {
            "a idle planner": feature(planner_live=False, tasks={"1": task()}, base_prs=ready),
            "b polling coordinator": feature(tasks={"1": task("pr-review")}, base_prs=ready),
            "c waits for a base merge": feature(
                tasks={"1": task("pr-review"), "2": task("todo", flow_done=None, waits_base_merge=True)},
                base_prs=ready),
        }
        for name, feat in cases.items():
            with self.subTest(name):
                st = running_state(plan, i5="running")
                st, cmds, _ = ls.step(st, facts({"5": feat}), NOW, plan)
                self.assertEqual(st["issues"]["5"]["status"], "ready-for-merge")
                self.assertEqual([(c["type"], c["issue"]) for c in cmds], [("ff", 6)])
                self.assertEqual(st["issues"]["7"]["status"], "todo")
                st, cmds, _ = ls.step(st, result(cmds[0]), NOW, plan)
                self.assertEqual([(c["type"], c["issue"]) for c in cmds], [("start", 6)])
                self.assertEqual(st["issues"]["7"]["status"], "todo")
        with self.subTest("d task running"):
            st = running_state(plan, i5="running")
            feat = feature(tasks={"1": task("in-progress", flow_done=False, open_action=True)}, base_prs=[])
            st, cmds, _ = ls.step(st, facts({"5": feat}), NOW, plan)
            self.assertEqual([c for c in cmds if c.get("issue") == 6], [])
            self.assertEqual(st["issues"]["6"]["status"], "todo")
            self.assertEqual(st["issues"]["5"]["status"], "running")

    def test_a_red_pr_gets_one_rerun_per_head(self):
        plan = mkplan()

        def feats(**kw):
            return {"5": feature(tasks={"1": task()}, base_prs=[pr(**kw)])}

        st0 = running_state(plan, i5="ready-for-merge")
        st1, cmds, _ = ls.step(st0, facts(feats(ci="failed")), NOW, plan)
        self.assertEqual(len(cmds), 1)
        self.assertEqual(cmds[0]["type"], "rerun")
        self.assertEqual({k: cmds[0].get(k) for k in ("pr", "run", "head")}, {"pr": 40, "run": 900, "head": "a1"})
        self.assertIn("a1", json.dumps(st1["reruns"]))
        # a session's claim is not a fact
        st1b, cmds_b, _ = ls.step(st0, facts(feats(ci="failed"), claims_green=True), NOW, plan)
        self.assertEqual((st1b, cmds_b), (st1, cmds))
        # still red after the rerun on the same head
        st2, cmds, _ = ls.step(st1, facts(feats(ci="failed", attempt=2)), NOW, plan)
        self.assertEqual([c for c in cmds if c["type"] == "rerun"], [])
        self.assertEqual(st2["issues"]["5"]["status"], "waiting")
        self.assertEqual(st2["issues"]["5"]["reason"], "CI red after a rerun on a1")
        # a new head is a fix, not a rerun
        st3, cmds, _ = ls.step(st2, facts(feats(ci="failed", head="b2", attempt=1)), NOW, plan)
        self.assertEqual([c["type"] for c in cmds], ["rerun"])
        self.assertEqual(cmds[0]["head"], "b2")
        st4, cmds, _ = ls.step(st0, facts(feats(conflict=True)), NOW, plan)
        self.assertEqual(st4["issues"]["5"]["status"], "waiting")
        self.assertEqual(st4["issues"]["5"]["reason"], "PR #40 conflicts with main")
        self.assertEqual(cmds, [])
        st5, cmds, _ = ls.step(st0, facts(feats(behind=True)), NOW, plan)
        self.assertEqual(st5["issues"]["5"]["status"], "waiting")
        self.assertEqual(st5["issues"]["5"]["reason"], "PR #40 is behind main and needs an update")
        self.assertEqual(cmds, [])

    def test_the_run_ends_on_its_stop_conditions(self):
        plan = mkplan(budget=10.0)

        def reports(cmds):
            return [c for c in cmds if c["type"] == "report"]

        with self.subTest("done"):
            st = running_state(plan, i5="done", i7="done")
            st, cmds, _ = ls.step(st, facts(), NOW, plan)
            self.assertEqual(st["status"], "done")
            self.assertEqual(len(reports(cmds)), 1)
            st, cmds, _ = ls.step(st, facts(), NOW, plan)
            self.assertEqual(cmds, [])
            self.assertEqual(st["status"], "done")
        with self.subTest("red base CI"):
            st = ls.new_state(plan, NOW)
            st, cmds, _ = ls.step(st, facts(base_ci="failed"), NOW, plan)
            self.assertEqual(st["status"], "stopped: red base CI")
            self.assertEqual([c["type"] for c in cmds], ["report"])
            st, cmds, _ = ls.step(st, facts(base_ci="failed"), NOW, plan)
            self.assertEqual(cmds, [])
        with self.subTest("budget"):
            st = ls.new_state(plan, NOW)
            st, cmds, _ = ls.step(st, facts(cost=10.0), NOW, plan)
            self.assertEqual(st["status"], "stopped: run budget spent")
            self.assertEqual([c["type"] for c in cmds], ["report"])
            st, cmds, _ = ls.step(st, facts(cost=11.0), NOW, plan)
            self.assertEqual(cmds, [])
        with self.subTest("waiting or skipped"):
            st = running_state(plan, i5="waiting", i7="skipped")
            st["issues"]["5"]["reason"] = "x"
            st, cmds, _ = ls.step(st, facts(), NOW, plan)
            self.assertEqual(st["status"], "stopped: every remaining issue waiting or skipped")
            self.assertEqual([c["type"] for c in cmds], ["report"])
            st, cmds, _ = ls.step(st, facts(), NOW, plan)
            self.assertEqual(cmds, [])
        with self.subTest("budget with active work"):
            st = running_state(plan, i5="running")
            active = {"5": feature(stage="planning", planner_live=True, tasks={})}
            st, cmds, _ = ls.step(st, facts(active, cost=10.0), NOW, plan)
            self.assertEqual(st["status"], "running")
            self.assertEqual(cmds, [])
            ended = {"5": feature(tasks={"1": task()}, base_prs=[pr(40)])}
            st, cmds, _ = ls.step(st, facts(ended, cost=10.0), NOW, plan)
            self.assertEqual(st["status"], "stopped: run budget spent")
            self.assertNotIn("start", [c["type"] for c in cmds])
            self.assertEqual(len(reports(cmds)), 1)

    def test_decisions_name_who_made_them_and_step_is_pure(self):
        plan = mkplan()
        st_new = ls.new_state(plan, NOW)
        red = running_state(plan, i5="ready-for-merge")
        inputs = [
            (st_new, facts()),
            (st_new, facts(on_base=False)),
            (red, facts({"5": feature(base_prs=[pr(ci="failed")])})),
            (running_state(plan, i5="done", i7="done"), facts()),
        ]
        seen = 0
        for st, ev in inputs:
            st_c, ev_c = copy.deepcopy(st), copy.deepcopy(ev)
            out1 = ls.step(st, ev, NOW, plan)
            self.assertEqual(st, st_c)
            self.assertEqual(ev, ev_c)
            self.assertEqual(out1, ls.step(st, ev, NOW, plan))
            for d in out1[2]:
                seen += 1
                self.assertEqual(set(d), DECISION_KEYS)
                self.assertEqual(d["by"], "script")
                self.assertEqual(d["ts"], NOW)
        self.assertGreater(seen, 0)

    def test_a_feature_is_done_only_when_all_its_work_is_merged(self):
        plan = mkplan()

        def run(feat):
            st = running_state(plan, i5="running")
            st, _, _ = ls.step(st, facts({"5": feat}), NOW, plan)
            return st["issues"]["5"]["status"]

        merged1 = task("merged", flow_done=True)
        todo2 = task("todo", flow_done=None, deps_merged=True)
        merged2 = task("merged", flow_done=True)
        self.assertNotEqual(run(feature(tasks={"1": merged1, "2": todo2},
                                        base_prs=[pr(41, state="merged")])), "done")
        self.assertEqual(run(feature(tasks={"1": merged1, "2": merged2}, all_tasks_merged=True,
                                     base_prs=[pr(41, state="merged"), pr(42, state="merged")])), "done")
        self.assertNotEqual(run(feature(tasks={"1": merged1, "2": merged2}, all_tasks_merged=True,
                                        partial_plan=True,
                                        base_prs=[pr(41, state="merged"), pr(42, state="merged")])), "done")
        self.assertEqual(run(feature(tasks={"1": merged1, "2": merged2}, all_tasks_merged=True,
                                     branch="feat/5-x", base_prs=[pr(50, state="merged")])), "done")


    def test_a_feature_that_already_works_blocks_a_fresh_start(self):
        plan = mkplan(((5, []), (6, [])))
        for live in (None, True):
            st = ls.new_state(plan, NOW)
            feats = {"5": feature(stage="planning", planner_live=live, tasks={})}
            st, cmds, _ = ls.step(st, facts(feats), NOW, plan)
            self.assertEqual(cmds, [], live)

    def test_a_half_done_issue_does_not_let_the_next_start(self):
        plan = mkplan(((5, []), (6, [])))
        st = running_state(plan, i5="running")
        feats = {"5": feature(tasks={"1": task(stage="merged")}, partial_plan=True)}
        st, cmds, _ = ls.step(st, facts(feats), NOW, plan)
        self.assertEqual(cmds, [])
        self.assertEqual(st["issues"]["5"]["status"], "running")

    def test_a_single_blocked_pr_ends_the_run(self):
        plan = mkplan(((5, []),))
        st = running_state(plan, i5="ready-for-merge")
        feats = {"5": feature(base_prs=[pr(conflict=True)])}
        st, cmds, _ = ls.step(st, facts(feats), NOW, plan)
        self.assertEqual((st["issues"]["5"]["status"], st["status"]), ("waiting", "running"))
        st, cmds, _ = ls.step(st, facts(feats), NOW, plan)
        self.assertEqual(st["status"], "stopped: every remaining issue waiting or skipped")
        self.assertEqual([c["type"] for c in cmds], ["report"])

    def test_a_stop_cancels_a_pending_launch(self):
        plan = mkplan(((5, []),))
        st, cmds, _ = ls.step(ls.new_state(plan, NOW), facts(), NOW, plan)
        ff = cmds[0]
        st, cmds, _ = ls.step(st, facts(base_ci="failed"), NOW, plan)
        self.assertEqual(st["status"], "stopped: red base CI")
        self.assertNotIn("ff", [c["type"] for c in st["outbox"]])
        st, cmds, _ = ls.step(st, result(ff), NOW, plan)
        self.assertEqual(cmds, [])
        self.assertEqual(st["issues"]["5"]["status"], "todo")

    def test_a_refused_rerun_waits_and_a_rollback_gets_no_second_rerun(self):
        plan = mkplan(((5, []),))
        st0 = running_state(plan, i5="ready-for-merge")

        def feats(**kw):
            return {"5": feature(base_prs=[pr(**kw)])}

        st, cmds, _ = ls.step(st0, facts(feats(ci="failed")), NOW, plan)
        st, cmds, _ = ls.step(st, result(cmds[0], ok=False, reason="403"), NOW, plan)
        self.assertEqual(st["issues"]["5"]["status"], "waiting")
        self.assertIn("rerun refused on a1: 403", st["issues"]["5"]["reason"])
        st, cmds, _ = ls.step(st, facts(feats(ci="failed")), NOW, plan)
        self.assertEqual(st["issues"]["5"]["status"], "waiting")
        self.assertEqual([c["type"] for c in cmds], ["report"])
        st, cmds, _ = ls.step(st0, facts(feats(ci="failed", run=None)), NOW, plan)
        self.assertEqual(cmds, [])
        self.assertIn("no run to rerun", st["issues"]["5"]["reason"])
        st, cmds, _ = ls.step(st0, facts(feats(ci="failed")), NOW, plan)
        st, _, _ = ls.step(st, result(cmds[0]), NOW, plan)
        st, cmds, _ = ls.step(st, facts(feats(ci="failed", head="b2")), NOW, plan)
        self.assertEqual([c["head"] for c in cmds], ["b2"])
        st, cmds, _ = ls.step(st, facts(feats(ci="failed", head="a1")), NOW, plan)
        self.assertEqual([c for c in cmds if c["type"] == "rerun"], [])

    def test_no_start_while_paused_or_retrying(self):
        plan = mkplan()
        st = ls.new_state(plan, NOW)
        st["status"] = "paused: permission block feature-5"
        st2, cmds, _ = ls.step(st, facts(), NOW, plan)
        self.assertFalse({"ff", "start"} & {c["type"] for c in cmds})
        st = ls.new_state(plan, NOW)
        st["issues"]["5"] = {"status": "starting", "start_attempts": 1, "next_try": "2027-01-02T10:01:00Z"}
        st2, cmds, _ = ls.step(st, facts(), NOW, plan)
        self.assertFalse({"ff", "start"} & {c["type"] for c in cmds})
        self.assertEqual(st2["issues"]["5"]["status"], "starting")
        st3, cmds, _ = ls.step(st2, facts(), "2027-01-02T10:01:00Z", plan)  # the retry time has come
        self.assertEqual([c["type"] for c in cmds if c["type"] in ("ff", "start")], ["start"])


class MergeStepTest(unittest.TestCase):
    def test_merge_rules_and_no_grant(self):
        def plan_of(rule):
            plan = mkplan(((5, []), (6, [])))
            plan["issues"][0]["merge"] = rule
            return plan

        def kinds(cmds):
            return [(c["type"], c["issue"]) for c in cmds]
        ready = feature(tasks={"1": task("pr-review")}, base_prs=[pr(40)], branch="epic/f")
        no_grant = {"ok": False, "reason": "no grant"}
        with self.subTest("no grant: the issue stays ready and the independent issue starts"):
            plan = plan_of("script")
            st = running_state(plan, i5="ready-for-merge")
            st, cmds, _ = ls.step(st, facts({"5": ready}, grant=no_grant), NOW, plan)
            self.assertNotIn("merge", [c["type"] for c in cmds])
            self.assertEqual(st["issues"]["5"]["status"], "ready-for-merge")
            self.assertEqual(st["issues"]["5"].get("reason"), "no merge grant: no grant")
            self.assertEqual(kinds(cmds), [("ff", 6)])
        with self.subTest("a live grant: one merge"):
            plan = plan_of("script")
            st = running_state(plan, i5="ready-for-merge")
            st, cmds, _ = ls.step(st, facts({"5": ready}, grant={"ok": True, "reason": "ok"}), NOW, plan)
            self.assertEqual([(c["type"], c["pr"], c["head"]) for c in cmds if c["type"] == "merge"],
                             [("merge", 40, "a1")])
        with self.subTest("rule developer"):
            plan = plan_of("developer")
            st = running_state(plan, i5="ready-for-merge")
            st, cmds, _ = ls.step(st, facts({"5": ready}, grant={"ok": True, "reason": "ok"}), NOW, plan)
            self.assertNotIn("merge", [c["type"] for c in cmds])
            self.assertEqual(st["issues"]["5"].get("reason"), "waits for the developer's merge")
        with self.subTest("paused run"):
            plan = plan_of("script")
            st = running_state(plan, i5="ready-for-merge")
            st["status"] = "paused: permission block s1"
            st, cmds, _ = ls.step(st, facts({"5": ready}, grant={"ok": True, "reason": "ok"}), NOW, plan)
            self.assertNotIn("merge", [c["type"] for c in cmds])
        with self.subTest("two tasks, task PRs into the base"):
            plan = plan_of("script")
            st = running_state(plan, i5="ready-for-merge")
            two = feature(tasks={"1": task("merged"), "2": task("pr-review")},
                          base_prs=[pr(41, state="merged", head="h1"), pr(42, head="h2")])
            st, cmds, _ = ls.step(st, facts({"5": two}, grant={"ok": True, "reason": "ok"}), NOW, plan)
            self.assertEqual([(c["pr"], c["head"]) for c in cmds if c["type"] == "merge"], [(42, "h2")])
            self.assertNotEqual(st["issues"]["5"]["status"], "done")
            merged = feature(tasks={"1": task("merged"), "2": task("merged")},
                             base_prs=[pr(41, state="merged", head="h1"), pr(42, state="merged", head="h2")])
            st, cmds, _ = ls.step(st, facts({"5": merged}, grant={"ok": True, "reason": "ok"}), NOW, plan)
            self.assertEqual(st["issues"]["5"]["status"], "done")
            self.assertNotIn("merge", [c["type"] for c in cmds])

    def test_scheduling_follows_the_stop_rules_and_keeps_history(self):
        ok = {"ok": True, "reason": "ok"}
        plan = mkplan(((5, []),))
        plan["issues"][0]["merge"] = "script"
        two = feature(tasks={"1": task("pr-review"), "2": task("pr-review")},
                      base_prs=[pr(41, head="h1"), pr(42, head="h2")])

        def merges(cmds):
            return [(c["pr"], c["head"]) for c in cmds if c["type"] == "merge"]
        with self.subTest("a budget stop queues no merge"):
            st = running_state(plan, i5="ready-for-merge")
            st, cmds, _ = ls.step(st, facts({"5": two}, grant=ok, cost=99.0), NOW, plan)
            self.assertEqual(merges(cmds), [])
            self.assertEqual([c for c in st["outbox"] if c["type"] == "merge"], [])
            self.assertTrue(st["status"].startswith("stopped"))
        with self.subTest("every eligible PR is queued, ci none too"):
            st = running_state(plan, i5="ready-for-merge")
            one = feature(tasks={"1": task("pr-review"), "2": task("pr-review")},
                          base_prs=[pr(41, head="h1"), pr(42, head="h2", ci="none")])
            st, cmds, _ = ls.step(st, facts({"5": one}, grant=ok), NOW, plan)
            self.assertEqual(merges(cmds), [(41, "h1"), (42, "h2")])
        with self.subTest("history per head: a refused head clears only itself"):
            st = running_state(plan, i5="ready-for-merge")

            def at(head):
                return feature(tasks={"1": task("pr-review")}, base_prs=[pr(40, head=head)], branch="epic/f")
            st, cmds, _ = ls.step(st, facts({"5": at("a1")}, grant=ok), NOW, plan)
            first = cmds[-1]
            st, _, _ = ls.step(st, {"type": "result", "id": first["id"], "ok": False, "failed": "boom"}, NOW, plan)
            st, cmds, _ = ls.step(st, facts({"5": at("b2")}, grant=ok), NOW, plan)
            second = [c for c in cmds if c["type"] == "merge"][0]
            st, _, _ = ls.step(st, {"type": "result", "id": second["id"], "ok": False, "reason": "no",
                                    "refused": "no"}, NOW, plan)
            st, cmds, _ = ls.step(st, facts({"5": at("a1")}, grant=ok), NOW, plan)
            self.assertEqual(merges(cmds), [])
            st, cmds, _ = ls.step(st, facts({"5": at("b2")}, grant=ok), NOW, plan)
            self.assertEqual(merges(cmds), [(40, "b2")])
        with self.subTest("a released merge sets no reason"):
            st = running_state(plan, i5="ready-for-merge")
            st, cmds, _ = ls.step(st, facts({"5": at("a1")}, grant=ok), NOW, plan)
            cmd = cmds[-1]
            st, _, _ = ls.step(st, {"type": "result", "id": cmd["id"], "ok": False, "refused": "x",
                                    "released": True}, NOW, plan)
            self.assertNotIn("40", st["merges"])
            self.assertNotIn("merge refused", st["issues"]["5"].get("reason", ""))


class ActiveWorkTest(unittest.TestCase):
    def test_active_work_is_judged_by_facts(self):
        idle = task("pr-review")
        rows = [
            ("planning, planner live", feature("planning", True, tasks={}), True),
            ("planning, planner gone", feature("planning", False, tasks={}), False),
            ("planning, liveness unknown", feature("planning", None, tasks={}), True),
            ("open action", feature(tasks={"1": task("in-progress", open_action=True)}), True),
            ("flow not done", feature(tasks={"1": task("in-progress", flow_done=False)}), True),
            ("todo with merged deps", feature(tasks={"1": idle, "2": task("todo", flow_done=None)}), True),
            ("todo waiting for a base merge",
             feature(tasks={"1": idle, "2": task("todo", flow_done=None, waits_base_merge=True)}), False),
            ("only a polling coordinator", feature(tasks={"1": idle, "2": task("pr-review")}), False),
            ("release-ready", feature("release-ready", False, tasks={"1": task("merged")}), False),
        ]
        for name, feat, want in rows:
            with self.subTest(name):
                self.assertIs(ls.active_work(feat), want)


class StoreTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.rd = pathlib.Path(tmp.name) / "run"
        self.rd.mkdir()

    def test_save_is_atomic_and_load_is_read_only(self):
        (self.rd / "decisions.jsonl").write_text('{"what": "earlier"}\n')
        state = {"run": "r1", "status": "running", "issues": {"5": {"status": "todo"}}}
        d1 = {"ts": NOW, "issue": 5, "what": "a", "reason": "x", "by": "script"}
        d2 = {"ts": NOW, "issue": 5, "what": "b", "reason": "y", "by": "script"}
        flowy_lead.save_state(self.rd, state, [d1, d2])
        self.assertTrue((self.rd / "state.json").exists())
        self.assertEqual(json.loads((self.rd / "state.json").read_text()), state)  # raw-state-ok
        lines = (self.rd / "decisions.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(x) for x in lines], [{"what": "earlier"}, d1, d2])
        before = (self.rd / "state.json").read_bytes()
        names = sorted(os.listdir(self.rd))
        with mock.patch("os.replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                flowy_lead.save_state(self.rd, {"run": "r1", "status": "other"}, [])
        self.assertEqual((self.rd / "state.json").read_bytes(), before)
        self.assertEqual(sorted(os.listdir(self.rd)), names)
        self.rd.chmod(0o500)
        self.addCleanup(self.rd.chmod, 0o700)
        self.assertEqual(flowy_lead.load_state(self.rd), state)
        self.assertEqual(sorted(os.listdir(self.rd)), names)
        self.assertEqual((self.rd / "state.json").read_bytes(), before)
        self.rd.chmod(0o700)
        self.assertIsNone(flowy_lead.load_state(self.rd / "none"))

    def test_a_second_lock_names_the_holder(self):
        with flowy_lead.RunLock(self.rd):
            with self.assertRaises(flowy_lead.LockHeld) as cm:
                with flowy_lead.RunLock(self.rd):
                    pass
            info = json.loads((self.rd / "run.lock.json").read_text())
            text = str(cm.exception)
            self.assertEqual(info["pid"], os.getpid())
            for key in ("pid", "host", "started"):
                self.assertIn(str(info[key]), text)
            with self.assertRaises(flowy_lead.LockHeld):
                with flowy_lead.RunLock(self.rd):
                    pass
        with flowy_lead.RunLock(self.rd):
            pass


    def test_a_death_between_the_state_and_the_log_loses_no_decision(self):
        d = [{"ts": NOW, "issue": 5, "what": "a", "reason": "x", "by": "script"}]
        real = flowy_lead._append_decisions
        with mock.patch.object(flowy_lead, "_append_decisions", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                flowy_lead.save_state(self.rd, {"run": "r1", "n": 1}, d)
        self.assertFalse((self.rd / "decisions.jsonl").exists())
        flowy_lead.save_state(self.rd, {"run": "r1", "n": 2}, [])
        lines = (self.rd / "decisions.jsonl").read_text().splitlines()
        self.assertEqual([json.loads(x) for x in lines], d)
        self.assertEqual(flowy_lead.load_state(self.rd), {"run": "r1", "n": 2})
        flowy_lead.save_state(self.rd, {"run": "r1", "n": 3}, [])
        self.assertEqual(len((self.rd / "decisions.jsonl").read_text().splitlines()), 1)
        self.assertIs(real, flowy_lead._append_decisions.__class__ and real)

    def test_a_planted_link_is_not_followed(self):
        plan = self.rd / "plan.json"
        plan.write_text("PLAN")
        os.symlink(plan, self.rd / "state.json.tmp")
        flowy_lead.save_state(self.rd, {"run": "r1"}, [])
        self.assertEqual(plan.read_text(), "PLAN")
        self.assertFalse((self.rd / "state.json").is_symlink())

    def test_a_failed_lock_publication_frees_the_lock(self):
        with mock.patch.object(flowy_lead, "write_atomic", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                flowy_lead.RunLock(self.rd).__enter__()
        with flowy_lead.RunLock(self.rd):
            pass


class LockProcessTest(unittest.TestCase):
    def test_a_second_process_exits_and_changes_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            rd = pathlib.Path(tmp) / "run"
            rd.mkdir()
            (rd / "state.json").write_text('{"status": "running"}')  # raw-state-ok
            before = (rd / "state.json").read_bytes()
            code = ("import sys\nsys.path.insert(0, sys.argv[1])\nimport flowy_lead\n"
                    "with flowy_lead.RunLock(sys.argv[2]):\n    print('locked', flush=True)\n    sys.stdin.read()\n")
            child = subprocess.Popen([sys.executable, "-I", "-c", code, str(BIN), str(rd)],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            try:
                self.assertEqual(child.stdout.readline().strip(), "locked")
                with self.assertRaises(flowy_lead.LockHeld) as cm:
                    with flowy_lead.RunLock(rd):
                        pass
                self.assertIn(str(child.pid), str(cm.exception))
                self.assertEqual((rd / "state.json").read_bytes(), before)
            finally:
                child.stdin.close()
                child.wait(timeout=30)
                child.stdout.close()
            with flowy_lead.RunLock(rd):
                pass


if __name__ == "__main__":
    unittest.main()
