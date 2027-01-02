"""flowy lead: draft, confirm and verify the away plan (task 2 of 873)."""
import contextlib
import copy
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

from tests.helpers import BIN, copy_tree, stub_bin, write_exec

if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))
import flowy_agents  # noqa: E402
import flowy_lead  # noqa: E402
import flowy_lead_plan as lp  # noqa: E402

OUT_OF_BOUNDS = ["merge outside the merge grant", "plan approval outside plan_approver", "scope change",
                 "destructive data change", "deletes", "security", "permissions", "budget"]
STOP = ["scope done", "red base CI", "run budget spent", "every remaining issue waiting or skipped"]
ISSUES = {5: ("Five", "OPEN"), 6: ("Six", "CLOSED"), 7: ("Seven", "OPEN")}
PROT = "repos/o/r/branches/main/protection/required_status_checks"
RULES = "repos/o/r/rules/branches/main"


def issue(n):
    t, s = ISSUES[n]
    return {"number": n, "title": t, "state": s, "body": f"body {n}"}


def fake_gh(protection=None, rules=None):
    """gh_json fake: milestone M3 holds 5, 6, 7; issue view knows 5, 6, 7; api calls return the given values."""
    def gh(args):
        args = list(args)
        if args[:2] == ["issue", "list"]:
            m = args[args.index("--milestone") + 1]
            if m != "M3":
                raise flowy_lead.GhError(1, f"could not find milestone '{m}'")
            return [issue(n) for n in (5, 6, 7)]
        if args[:2] == ["issue", "view"]:
            n = int(args[2])
            if n not in ISSUES:
                raise flowy_lead.GhError(1, f"Could not resolve to an issue with the number of {n}.")
            return issue(n)
        if args[0] == "api":
            value = {PROT: protection, RULES: rules}.get(args[1], "missing")
            if isinstance(value, Exception):
                raise value
            return {"contexts": ["ci"], "checks": []} if value is None and args[1] == PROT else (value or [])
        raise AssertionError(args)
    return gh


def deps(gh=None, configured=(), draft=None):
    return types.SimpleNamespace(gh=gh or fake_gh(), base="main", repo="o/r", configured_checks=list(configured),
                                 draft=draft, required_checks=lambda: ["ci"])


def opts(**kw):
    return {"budget": 20.0, "max_added": 3, "merge": "developer", "approver": "developer",
            "leader_model": None, **kw}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        self.home = self.tmp / "home"
        self.home.mkdir()
        self.ws = self.tmp / "ws"
        self.ws.mkdir()
        (self.ws / "flowy.yaml").write_text("name: ws\n")


def clean_env(home, **extra):
    return mock.patch.dict(os.environ, {"HOME": str(home), "PATH": os.environ.get("PATH", ""), **extra}, clear=True)


class PlanTest(Base):
    def test_a_milestone_scope_writes_every_open_issue(self):
        plan = lp.build(self.ws, ["M3"], opts(), deps())
        self.assertEqual([i["number"] for i in plan["issues"]], [5, 7])
        for i in plan["issues"]:
            self.assertEqual(i["title"], ISSUES[i["number"]][0])
            self.assertEqual((i["depends"], i["approver"], i["merge"]), ([], "developer", "developer"))
        for key in ("run", "workspace", "scope", "base", "questions", "out_of_bounds", "stop_conditions",
                    "max_added_issues", "budget_usd", "leader_model", "required_checks"):
            self.assertIn(key, plan)
        self.assertEqual(plan["questions"], [])
        self.assertEqual(plan["out_of_bounds"], OUT_OF_BOUNDS)
        self.assertEqual(plan["stop_conditions"], STOP)
        self.assertEqual((plan["max_added_issues"], plan["budget_usd"], plan["base"]), (3, 20.0, "main"))
        self.assertEqual(plan["required_checks"], ["ci"])
        stored = json.loads((self.ws / "leader" / plan["run"] / "plan.json").read_text())
        self.assertEqual(stored, plan)

    def test_a_bad_scope_writes_no_plan(self):
        for scope, text in ((["M9"], "milestone M9"), (["5", "99"], "#99 not found"), (["5", "6"], "#6 is closed")):
            with self.subTest(scope=scope):
                with self.assertRaises(lp.PlanError) as cm:
                    lp.build(self.ws, scope, opts(), deps())
                self.assertIn(text, str(cm.exception))
                self.assertFalse((self.ws / "leader").exists())

        only_closed = fake_gh()

        def gh(args):
            if list(args)[:2] == ["issue", "list"]:
                return [issue(6)]
            return only_closed(args)
        with self.assertRaises(lp.PlanError) as cm:
            lp.build(self.ws, ["M3"], opts(), deps(gh))
        self.assertIn("empty scope", str(cm.exception))
        self.assertFalse((self.ws / "leader").exists())

    def test_checks_and_warnings_are_reported(self):
        def gh(prot, rules):
            def call(args):
                v = {PROT: prot, RULES: rules}[args[1]]
                if isinstance(v, Exception):
                    raise v
                return v
            return call
        got = lp.required_checks(gh({"contexts": ["ci"], "checks": [{"context": "ci"}]},
                                    [{"type": "required_status_checks",
                                      "parameters": {"required_status_checks": [{"context": "lint"}]}},
                                     {"type": "deletion"}]), "o/r", "main", ["ci", "e2e"])
        self.assertEqual(got, ["ci", "lint", "e2e"])
        none = lp.required_checks(gh(flowy_lead.GhError(1, "HTTP 404: Branch not protected"),
                                     flowy_lead.GhError(1, "HTTP 404: Not Found")), "o/r", "main", [])
        self.assertEqual(none, [])
        self.assertTrue(any("no required checks: every merge will be refused" in w
                            for w in lp.warnings({"required_checks": none, "coordinator.merge_task_prs": True,
                                                  "cleanup.auto": True})))
        with self.assertRaises(lp.PlanError) as cm:
            lp.required_checks(gh(flowy_lead.GhError(1, "HTTP 500: Server Error"), []), "o/r", "main", [])
        self.assertIn("cannot read required checks", str(cm.exception))
        warns = lp.warnings({"required_checks": ["ci"], "coordinator.merge_task_prs": False, "cleanup.auto": False})
        self.assertEqual(len(warns), 2)
        self.assertIn("coordinator.merge_task_prs", warns[0] + warns[1])
        self.assertIn("cleanup.auto", warns[0] + warns[1])
        self.assertEqual(lp.warnings({"required_checks": ["ci"], "coordinator.merge_task_prs": True,
                                      "cleanup.auto": True}), [])

    def test_leader_model_flag_is_stored_and_wins(self):
        flagged = lp.build(self.ws, ["M3"], opts(leader_model="claude-opus-5-5"), deps())
        self.assertEqual(flagged["leader_model"], "claude-opus-5-5")
        plain = lp.build(self.ws, ["M3"], opts(), deps())
        self.assertEqual(plain["leader_model"], flowy_agents.leader_role({}, {})["model"])
        self.assertEqual(lp.leader_model(plain, stored="m1", flag="m2"), "m1")
        self.assertEqual(lp.leader_model(plain, None, "m2"), "m2")
        self.assertEqual(lp.leader_model(plain, None, None), plain["leader_model"])


def fresh_plan():
    return {"issues": [{"number": n, "title": "t", "depends": [], "approver": "developer", "merge": "developer"}
                       for n in (5, 7)], "questions": [], "merge": "developer", "budget_usd": 20.0}


def marker(obj):
    return "thinking...\nFLOWY-LEAD-PLAN " + json.dumps(obj)


class ProposalTest(unittest.TestCase):
    def test_only_order_dependencies_and_questions_are_taken(self):
        plan = fresh_plan()
        warns = lp.apply_proposal(plan, marker({
            "order": [7, 5], "depends": {"7": [5]}, "merge": "script", "budget_usd": 999,
            "questions": [{"issue": 5, "text": "q", "default": "d"}]}))
        self.assertEqual([i["number"] for i in plan["issues"]], [5, 7])
        self.assertEqual(plan["issues"][1]["depends"], [5])
        self.assertEqual(len(warns), 1)
        self.assertEqual(plan["questions"], [{"id": "q1", "issue": 5, "text": "q", "default": "d"}])
        self.assertEqual((plan["merge"], plan["budget_usd"]), ("developer", 20.0))
        self.assertEqual([i["merge"] for i in plan["issues"]], ["developer", "developer"])

        ok = fresh_plan()
        self.assertEqual(lp.apply_proposal(ok, marker({"order": [5, 7], "depends": {"7": [5]}})), [])
        self.assertEqual(ok["issues"][1]["depends"], [5])
        flipped = fresh_plan()
        self.assertEqual(lp.apply_proposal(flipped, marker({"order": [7, 5]})), [])
        self.assertEqual([i["number"] for i in flipped["issues"]], [7, 5])

        for name, text in (("cycle", marker({"depends": {"5": [7], "7": [5]}})),
                           ("unknown issue", marker({"order": [5, 9]})),
                           ("unknown dependency", marker({"depends": {"5": [9]}})),
                           ("no marker", "just prose, no marker"),
                           ("question without default",
                            marker({"depends": {"7": [5]}, "questions": [{"issue": 5, "text": "q"}]}))):
            with self.subTest(name):
                p = fresh_plan()
                before = copy.deepcopy(p)
                warns = lp.apply_proposal(p, text)
                self.assertEqual(p, before)
                self.assertEqual(len(warns), 1)
                self.assertNotIn("\n", warns[0])


def record_text(ws, run):
    return lp.record_path(ws.name, run)


class ConfirmTest(Base):
    def confirm(self, run, answer="yes", env=None, tty=True, extra=None):
        out = io.StringIO()
        stdin = types.SimpleNamespace(isatty=lambda: tty, read=lambda: "", readline=lambda: "")
        with clean_env(self.home, **(env or {})), mock.patch.object(sys, "stdin", stdin):
            lp.confirm(self.ws, run, out, ask=lambda: answer, deps=extra or deps())
        return out.getvalue()

    def test_confirm_records_hash_checks_and_base_outside_the_workspace(self):
        import hashlib
        plan = lp.build(self.ws, ["M3"], opts(leader_model="claude-opus-5-5"), deps())
        run = plan["run"]
        before = sorted(str(p.relative_to(self.ws)) for p in self.ws.rglob("*"))
        printed = self.confirm(run, "no")
        self.assertIn(json.dumps(plan, indent=2), printed)
        self.assertFalse((self.home / ".config" / "flowy" / "leader").exists())
        printed = self.confirm(run, "yes")
        self.assertIn(json.dumps(plan, indent=2), printed)
        self.assertIn("ci", printed)
        with clean_env(self.home):
            path = lp.record_path(self.ws.name, run)
        self.assertEqual(path, self.home / ".config" / "flowy" / "leader" / f"ws-{run}.json")
        rec = json.loads(path.read_text())
        plan_bytes = (self.ws / "leader" / run / "plan.json").read_bytes()
        self.assertEqual(rec["plan_sha256"], hashlib.sha256(plan_bytes).hexdigest())
        self.assertEqual((rec["required_checks"], rec["base"], rec["leader_model"]),
                         (["ci"], "main", "claude-opus-5-5"))
        self.assertIn("confirmed", rec)
        self.assertEqual(sorted(str(p.relative_to(self.ws)) for p in self.ws.rglob("*")), before)

    def test_an_agent_session_is_refused(self):
        plan = lp.build(self.ws, ["M3"], opts(), deps())
        run = plan["run"]
        cases = (("CLAUDECODE", {"CLAUDECODE": "1"}, True),
                 ("FLOWY_TASK_DIR", {"FLOWY_TASK_DIR": "/x"}, True),
                 ("not a tty", {}, False),
                 ("bypass does not lift CLAUDECODE",
                  {"CLAUDECODE": "1", "FLOWY_TEST": "1", "FLOWY_LEAD_CONFIRM": "yes"}, False))
        import flowy_away
        for name, env, tty in cases:
            with self.subTest(name):
                with self.assertRaises(lp.ConfirmError) as cm:
                    self.confirm(run, "yes", env=env, tty=tty)
                self.assertTrue(str(cm.exception))
                self.assertFalse((self.home / ".config" / "flowy" / "leader").exists())
        with clean_env(self.home), mock.patch.object(sys, "stdin", types.SimpleNamespace(isatty=lambda: False)):
            expected = flowy_away.operator_refusal()
        with self.assertRaises(lp.ConfirmError) as cm:
            self.confirm(run, "yes", tty=False)
        self.assertIn(expected, str(cm.exception))

    def test_verify_refuses_unconfirmed_and_changed_plans(self):
        plan = lp.build(self.ws, ["M3"], opts(), deps())
        run = plan["run"]
        with clean_env(self.home):
            with self.assertRaises(lp.PlanError) as cm:
                lp.verify(self.ws, run)
        self.assertIn(f"run {run} is not confirmed", str(cm.exception))

        def unreadable():
            raise lp.PlanError("cannot read required checks: boom")
        bad = deps()
        bad.required_checks = unreadable
        with self.assertRaises(lp.PlanError):
            self.confirm(run, extra=bad)
        self.assertFalse((self.home / ".config" / "flowy" / "leader").exists())

        self.confirm(run)
        with clean_env(self.home):
            got_plan, rec = lp.verify(self.ws, run)
            self.assertEqual(got_plan, plan)
            self.assertEqual(rec["required_checks"], ["ci"])
            path = lp.record_path(self.ws.name, run)
            good = path.read_text()
            data = json.loads(good)
            data["workspace"] = "other"
            path.write_text(json.dumps(data))
            with self.assertRaises(lp.PlanError):
                lp.verify(self.ws, run)
            path.write_text(good)
            plan_file = self.ws / "leader" / run / "plan.json"
            plan_file.write_text(plan_file.read_text().replace('"budget_usd": 20.0', '"budget_usd": 2000.0'))
            with self.assertRaises(lp.PlanError) as cm:
                lp.verify(self.ws, run)
        self.assertIn("plan.json changed since confirm", str(cm.exception))


FAKE_GH = r'''#!/usr/bin/env python3
import json, sys
a = sys.argv[1:]
if a[:2] == ["issue", "view"]:
    print(json.dumps({"number": int(a[2]), "title": "Five", "state": "OPEN", "body": "b"}))
elif a[:1] == ["api"] and "protection" in a[1]:
    print(json.dumps({"contexts": ["ci"], "checks": []}))
elif a[:1] == ["api"]:
    print("[]")
else:
    sys.stderr.write("unexpected " + " ".join(a)); sys.exit(1)
'''


class LeadCliTest(Base):
    def test_plan_confirm_status_through_flowy(self):
        home = self.tmp / "flowyhome"
        copy_tree(BIN, home / "bin")
        (home / "workspaces").mkdir()
        (home / "workspaces" / "ws").symlink_to(self.ws)
        fakes = self.tmp / "fakes"
        stub_bin(fakes, [])
        write_exec(fakes / "gh", FAKE_GH)
        env = {"HOME": str(self.home), "PATH": f"{fakes}:{os.environ['PATH']}", "FLOWY_WS": "ws",
               "FLOWY_TEST": "1", "FLOWY_LEAD_CONFIRM": "yes", "FLOWY_LEAD_DRAFT": "off"}
        flowy = str(home / "bin" / "flowy")

        def run(*args, stdin="yes\n"):
            return subprocess.run([flowy, "lead", *args], cwd=self.tmp, env=env, input=stdin, capture_output=True,
                                  text=True, timeout=120)
        r = run("plan", "5", "--budget", "20")
        self.assertEqual(r.returncode, 0, r.stderr)
        runs = [p.name for p in (self.ws / "leader").iterdir()]
        self.assertEqual(len(runs), 1)
        rid = runs[0]
        self.assertIn(rid, r.stdout)
        self.assertIn("ci", r.stdout)
        self.assertEqual(run("confirm", rid).returncode, 0)

        def snap():
            d = self.ws / "leader" / rid
            return {str(p.relative_to(d)): p.read_bytes() for p in sorted(d.rglob("*")) if p.is_file()}
        before = snap()
        r = run("status", rid)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("confirmed", r.stdout)
        self.assertIn("#5", r.stdout)
        self.assertEqual(snap(), before)
        r = run("rules", rid)
        self.assertEqual(r.returncode, 2)
        self.assertIn("not available yet", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
