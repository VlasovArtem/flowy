"""flowy lead: the merge gate and the merge into git.base under the merge grant (task 6 of 873, ADR 0086)."""
import contextlib
import hashlib
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

from tests.helpers import BIN
from tests.state_helper import write_state

if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))
import flowy_away  # noqa: E402
import flowy_lead_loop  # noqa: E402
import flowy_lead_merge as lm  # noqa: E402
import flowy_lead_step as ls  # noqa: E402
import flowy_merge  # noqa: E402
import flowy_scope  # noqa: E402
import flowy_statefile  # noqa: E402

SCOPE_WHY = "approved scope answer"  # the literal of bin/flowy-coordinator
OK = (True, "ok")
DEFAULT_FILES = {1: ["bin/a.py"], 2: ["bin/b.py"], 3: ["tests/test_a.py"]}
HEADS = {1: "h1", 2: "h2", 3: "h3"}
MERGES = {1: "m1", 2: "m2", 3: "m3"}
PRS = {1: 41, 2: 42, 3: 43}
FEATURE_HEAD = "a1"


def sha(data):
    return hashlib.sha256(data).hexdigest()


def plan_text(n, files):
    rows = "".join(f"| {p} | {'changed' if p != 'x' else 'new'} | {why} |\n" for p, why in files)
    return (f"---\ntask: {n}\nreview: standard\n---\n\n# Task {n}\n\n## Files\n| File | New / changed | What |\n"
            f"|---|---|---|\n{rows}\n## Steps\n1. go\n")


def threads(*resolved):
    return {"data": {"repository": {"pullRequest": {"baseRefName": "main", "reviewThreads": {
        "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [{"isResolved": r} for r in resolved]}}}}}


def check_run(name="ci", conclusion="SUCCESS", status="COMPLETED"):
    return {"__typename": "CheckRun", "name": name, "status": status, "conclusion": conclusion,
            "startedAt": "2027-01-02T09:00:00Z", "detailsUrl": "https://github.com/o/r/actions/runs/900/job/1"}


class Gh:
    """A gh runner that records every call in `events` and answers from tables."""

    def __init__(self, events):
        self.events, self.views, self.files, self.commits = events, {}, {}, {}
        self.threads, self.after_ready, self.merge_code = threads(True), {}, 0
        self.readied = False
        self.viewed_after_ready = False
        self.calls = []

    def __call__(self, args, cwd, timeout):
        args = list(args)
        self.calls.append(args)
        if args[:2] == ["pr", "view"]:
            n = int(args[2])
            self.events.append(f"gh pr view {n}")
            if self.readied:
                self.viewed_after_ready = True
            view = dict(self.views[n])
            if n in self.files:
                view["changedFiles"] = len(self.files[n])
            wanted = args[args.index("--json") + 1].split(",")  # like gh: only the requested fields come back
            return 0, json.dumps({k: v for k, v in view.items() if k in wanted}), ""
        if args[0] == "api":
            self.events.append("gh api")
            joined = " ".join(args)
            for n, files in self.files.items():
                if f"pulls/{n}/files" in joined:
                    return 0, json.dumps([{"filename": f} for f in files]), ""
            for n, commits in self.commits.items():
                if f"pulls/{n}/commits" in joined:
                    return 0, json.dumps([{"sha": c} for c in commits]), ""
            return 0, json.dumps(self.threads), ""
        self.events.append("gh " + " ".join(args))
        if args[:2] == ["pr", "ready"]:
            self.readied = True
            n = int(args[2])
            self.views[n] = dict(self.views[n], isDraft=False, **self.after_ready)
            return 0, "", ""
        if args[:2] == ["pr", "merge"]:
            return self.merge_code, "", "boom: not allowed" if self.merge_code else ""
        return 1, "", "unexpected gh call"

    def merges(self):
        return [a for a in self.calls if a[:2] == ["pr", "merge"]]

    def readies(self):
        return [a for a in self.calls if a[:2] == ["pr", "ready"]]


class Fix:
    """A feature of issue 5 with three merged tasks and a feature PR 40 into main, built from its attributes."""

    def __init__(self, tmp):
        self.tmp = pathlib.Path(tmp)
        self.events = []
        self.required = ["ci"]
        self.issue_approver = "developer"
        self.approval = {"approver": "developer", "ts": "2027-01-02T08:00:00Z"}
        self.flow_step, self.flow_open = {}, {}
        self.finished = dict(HEADS)
        self.paths = ["bin/a.py", "bin/b.py", "tests/test_a.py"]
        self.files = {n: [(p, "edit") for p in ps] for n, ps in DEFAULT_FILES.items()}
        self.pr_files = ["bin/a.py", "bin/b.py", "tests/test_a.py"]
        self.view_over = {}
        self.rollup = [check_run()]
        self.commits = [MERGES[1], MERGES[2], MERGES[3]]
        self.task_view_over = {}
        self.draft = False

    def build(self):
        self.ws = self.tmp / "ws"
        self.fdir = self.ws / "features" / "5_x"
        self.run_dir = self.tmp / "run"
        (self.tmp / "repo").mkdir(parents=True, exist_ok=True)
        self.run_dir.mkdir(parents=True, exist_ok=True)
        (self.fdir / "adr").mkdir(parents=True, exist_ok=True)
        (self.fdir / "0_specs.md").write_text("# specs\n")
        (self.fdir / "1_plan.md").write_text("# plan\n\n## Paths\n" + "".join(f"- {p}\n" for p in self.paths))
        (self.fdir / "adr" / "0086-x.md").write_text("# adr\n")
        tasks = {}
        for n in (1, 2, 3):
            tdir = self.fdir / "tasks" / str(n)
            (tdir / ".run").mkdir(parents=True, exist_ok=True)
            text = plan_text(n, self.files[n])
            (tdir / "0_plan.md").write_text(text)
            (tdir / ".run" / "final-a1.head").write_text(self.finished[n] + "\n")
            tasks[str(n)] = {
                "attempt": 1, "pr": PRS[n], "stage": "merged", "branch": f"feat/5-{n}",
                "plan_hash": sha(text.encode()), "finished": {"attempt": 1, "open": []},
                "flow": {"feature": "f", "task": str(n), "attempt": 1, "step": self.flow_step.get(n, "done"),
                         "open": self.flow_open.get(n, []), "count": 9, "pr": PRS[n]}}
        write_state(self.fdir, {"feature": "f", "issue": 5, "repo": str(self.tmp / "repo"), "branch": "epic/f",
                                "stage": "in-progress", "pr": 40, "tasks": tasks,
                                **({"plan_approval": self.approval} if self.approval else {})})
        self.gh = Gh(self.events)
        view = {"state": "OPEN", "mergedAt": None, "headRefOid": FEATURE_HEAD, "headRefName": "epic/f",
                "baseRefName": "main", "isCrossRepository": False, "isDraft": self.draft, "reviewDecision": "",
                "url": "https://github.com/o/r/pull/40", "statusCheckRollup": self.rollup,
                "updatedAt": "2027-01-02T09:30:00Z"}
        self.gh.views[40] = dict(view, **self.view_over)
        self.gh.files[40] = self.pr_files
        self.gh.commits[40] = self.commits
        for n in (1, 2, 3):
            self.gh.views[PRS[n]] = {**dict(view, state="MERGED", mergedAt="2027-01-02T09:00:00Z", headRefOid=HEADS[n],
                                              headRefName=f"feat/5-{n}", baseRefName="epic/f",
                                              mergeCommit={"oid": MERGES[n]},
                                              url=f"https://github.com/o/r/pull/{PRS[n]}"),
                                         **self.task_view_over.get(n, {})}
        plan = {"run": "r1", "base": "main", "budget_usd": 10.0,
                "issues": [{"number": 5, "depends": [], "approver": self.issue_approver, "merge": "script"}]}
        state = {"issues": {"5": {"status": "ready-for-merge", "baseline": lm.baseline(self.fdir)}}}
        self.ctx = types.SimpleNamespace(
            ws_dir=self.ws, run_dir=self.run_dir, plan=plan, state=state, gh=self.gh, repo=str(self.tmp / "repo"),
            record={"required_checks": self.required, "base": "main"})
        return self


@contextlib.contextmanager
def fixture(**attrs):
    with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"HOME": tmp}):
        fix = Fix(tmp)
        for k, v in attrs.items():
            setattr(fix, k, v)
        yield fix.build()


@contextlib.contextmanager
def grant(result=OK, ship=None):
    with mock.patch.object(flowy_away, "check", autospec=True, return_value=result) as chk, \
         mock.patch.object(flowy_merge, "ship_gate", autospec=True, side_effect=ship) as sg:
        yield chk, sg


class GateTest(unittest.TestCase):
    def assertRefused(self, got, *words, pause=None):
        ok, reason, facts = got
        self.assertFalse(ok, reason)
        self.assertTrue(any(w.lower() in reason.lower() for w in words), f"{words} not in {reason!r}")
        if pause is not None:
            self.assertEqual(bool(facts.get("pause")), pause)

    def test_every_condition_is_required(self):
        with fixture() as fix, grant():
            ok, reason, _ = lm.gate(fix.ctx, 5, 40)
            self.assertTrue(ok, reason)
            self.assertEqual(fix.gh.merges() + fix.gh.readies(), [])
        refuse = flowy_merge.Refused("the ship gate says hold: open findings")
        cases = [
            ("no grant", {}, {"result": (False, "no active away grant")}, ("no active away grant",)),
            ("budget spent", {}, {"result": (False, "the budget is spent (5 of 5 USD)")}, ("budget",)),
            ("no plan approval", {"approval": None}, {}, ("approval", "approved")),
            ("flow not done", {"flow_step": {2: "waiting"}}, {}, ("flow", "done", "task 2")),
            ("open action", {"flow_open": {3: ["act-1"]}}, {}, ("open", "task 3")),
            ("ship gate refuses", {}, {"ship": refuse}, ("ship gate",)),
            ("head is not the finished head", {"finished": {1: "zzz", 2: "h2", 3: "h3"}}, {}, ("head", "finished")),
            ("head branch", {"view_over": {"headRefName": "other"}}, {}, ("branch",)),
            ("base branch", {"view_over": {"baseRefName": "develop"}}, {}, ("base",)),
            ("cross repository", {"view_over": {"isCrossRepository": True}}, {}, ("cross", "repository", "fork")),
            ("check pending", {"rollup": [check_run(conclusion=None, status="IN_PROGRESS")]}, {}, ("ci",)),
            ("check missing", {"required": ["ci", "lint"]}, {}, ("lint",)),
            ("no required checks", {"required": []}, {}, ("required checks",)),
            ("unresolved thread", {}, {"threads": threads(False)}, ("thread",)),
            ("changes requested", {"view_over": {"reviewDecision": "CHANGES_REQUESTED"}}, {}, ("change",)),
        ]
        for name, attrs, extra, words in cases:
            with self.subTest(name), fixture(**attrs) as fix:
                if "threads" in extra:
                    fix.gh.threads = extra["threads"]
                with grant(extra.get("result", OK), extra.get("ship")):
                    got = lm.gate(fix.ctx, 5, 40)
                self.assertRefused(got, *words)
                self.assertEqual(fix.gh.merges() + fix.gh.readies(), [])

    def test_the_baseline_passes_a_normal_feature_and_refuses_a_later_edit(self):
        with fixture() as fix, grant():
            base = lm.baseline(fix.fdir)
            self.assertEqual(sorted(base), ["0_specs.md", "1_plan.md", "adr/0086-x.md"])
            self.assertEqual(base["1_plan.md"], sha((fix.fdir / "1_plan.md").read_bytes()))
            self.assertEqual(base["0_specs.md"], sha(b"# specs\n"))
            self.assertTrue(lm.gate(fix.ctx, 5, 40)[0])
            with self.subTest("a scope row of the coordinator"):
                path = fix.fdir / "tasks" / "2" / "0_plan.md"
                new = flowy_scope.add_scope_row(path.read_text(), "docs/x.md", SCOPE_WHY)
                path.write_text(new)
                full = flowy_statefile.load(fix.fdir, repo=False)
                full["tasks"]["2"]["plan_hash"] = sha(new.encode())
                write_state(fix.fdir, full)
                ok, reason, _ = lm.gate(fix.ctx, 5, 40)
                self.assertTrue(ok, reason)
            with self.subTest("a task plan edited without plan_hash"):
                path = fix.fdir / "tasks" / "2" / "0_plan.md"
                path.write_text(path.read_text() + "\nsneaky\n")
                self.assertRefused(lm.gate(fix.ctx, 5, 40), "tasks/2/0_plan.md does not match plan_hash")
            with self.subTest("1_plan.md edited after the baseline"):
                with fixture() as other:
                    (other.fdir / "1_plan.md").write_text((other.fdir / "1_plan.md").read_text() + "- bin/c.py\n")
                    self.assertRefused(lm.gate(other.ctx, 5, 40), "1_plan.md changed since the baseline")

    def test_changed_paths_stay_inside_the_plan(self):
        scope_files = {1: [("bin/a.py", "edit")], 2: [("bin/b.py", "edit"), ("docs/x.md", SCOPE_WHY)],
                       3: [("tests/test_a.py", "edit")]}
        outside = ["bin/a.py", "bin/b.py", "tests/test_a.py"]
        cases = [
            ("all inside", {}, None),
            ("one outside both", {"pr_files": outside + ["bin/other.py"]}, ("bin/other.py",)),
            ("in a task but not in Paths", {"paths": ["bin/a.py", "bin/b.py"]}, ("tests/test_a.py",)),
            ("a scope row counts for both", {"files": scope_files, "pr_files": outside + ["docs/x.md"]}, None),
            ("a workflow", {"paths": outside + [".github/workflows/ci.yml"],
                            "files": {**DEFAULT_FILES_ROWS(), 1: [("bin/a.py", "edit"), (".github/workflows/ci.yml", "edit")]},
                            "pr_files": outside + [".github/workflows/ci.yml"]}, ("workflow",)),
            ("flowy.yaml", {"paths": outside + ["flowy.yaml"],
                            "files": {**DEFAULT_FILES_ROWS(), 1: [("bin/a.py", "edit"), ("flowy.yaml", "edit")]},
                            "pr_files": outside + ["flowy.yaml"]}, ("flowy.yaml",)),
        ]
        for name, attrs, words in cases:
            with self.subTest(name), fixture(**attrs) as fix, grant():
                got = lm.gate(fix.ctx, 5, 40)
                if words is None:
                    self.assertTrue(got[0], got[1])
                else:
                    self.assertRefused(got, *words)
        with self.subTest("the file list is shorter than changedFiles"), fixture() as fix, grant():
            fix.gh.views[40] = dict(fix.gh.views[40])
            real = fix.gh.__call__

            def lying(args, cwd, timeout):
                code, text, err = real(args, cwd, timeout)
                if list(args)[:2] == ["pr", "view"] and int(args[2]) == 40:
                    text = json.dumps(dict(json.loads(text), changedFiles=9))
                return code, text, err
            fix.ctx.gh = lying
            self.assertRefused(lm.gate(fix.ctx, 5, 40), "files", "changed")

    def test_a_feature_pr_holds_only_recorded_task_merges(self):
        with fixture(commits=["m1", "m2", "m3"]) as fix, grant():
            self.assertTrue(lm.gate(fix.ctx, 5, 40)[0])
        with fixture(commits=["m1", "m2", "m3", "zz9"]) as fix, grant():
            got = lm.gate(fix.ctx, 5, 40)
            self.assertRefused(got, "zz9")
            self.assertIn("not a recorded task merge", got[1])
        with fixture(task_view_over={2: {"headRefOid": "moved"}}) as fix, grant():
            self.assertRefused(lm.gate(fix.ctx, 5, 40), "task 42", "task 2", "42")

    def test_the_approver_must_fit_the_issue(self):
        ai = {"approver": "plan-approver:claude", "ts": "2027-01-02T08:00:00Z"}
        human = {"approver": "developer", "ts": "2027-01-02T08:00:00Z"}
        cases = [("developer by developer", "developer", human, True, None),
                 ("developer issue by a model", "developer", ai, False,
                  "plan of #5 approved by plan-approver:claude, issue needs the developer"),
                 ("plan_approver issue by a model", "plan_approver", ai, True, None)]
        for name, issue_approver, approval, ok, reason in cases:
            with self.subTest(name), fixture(issue_approver=issue_approver, approval=approval) as fix, grant():
                got = lm.gate(fix.ctx, 5, 40)
                self.assertEqual(got[0], ok, got[1])
                if not ok:
                    self.assertEqual(got[1], reason)
                    self.assertIs(got[2].get("pause"), True)

    def _task_pr_fixture(self, fix):
        """Turn the fixture into a task PR 41 into main (no feature branch) while task 3 has not started."""
        state = flowy_statefile.load(fix.fdir, repo=False)
        state.pop("branch")
        state.pop("pr")
        state["tasks"]["1"]["stage"] = "pr-review"
        state["tasks"]["3"].update(stage="todo")
        for key in ("plan_hash", "flow", "finished"):
            state["tasks"]["3"].pop(key)
        write_state(fix.fdir, state)
        fix.gh.views[41] = dict(fix.gh.views[40], headRefOid="h1", headRefName="feat/5-1")
        fix.gh.files[41] = ["bin/a.py"]
        return state

    def test_a_task_pr_does_not_wait_for_a_task_that_has_not_started(self):
        with fixture() as fix, grant():
            self._task_pr_fixture(fix)
            ok, reason, _ = lm.gate(fix.ctx, 5, 41)
            self.assertTrue(ok, reason)

    def test_the_finish_evidence_is_positive(self):
        for name, edit in (("missing finished", lambda t: t.pop("finished")),
                           ("stale attempt", lambda t: t["finished"].update(attempt=0)),
                           ("open list missing", lambda t: t["finished"].pop("open")),
                           ("review limit", lambda t: t.update(review_limit=True))):
            with self.subTest(name), fixture() as fix, grant():
                state = flowy_statefile.load(fix.fdir, repo=False)
                edit(state["tasks"]["2"])
                write_state(fix.fdir, state)
                self.assertRefused(lm.gate(fix.ctx, 5, 40), "task 2")

    def test_an_open_request_of_a_task_refuses(self):
        with fixture() as fix, grant():
            state = flowy_statefile.load(fix.fdir, repo=False)
            state["requests"] = [{"status": "open", "payload": {"task": 2, "kind": "pr-fix"}}]
            write_state(fix.fdir, state)
            self.assertRefused(lm.gate(fix.ctx, 5, 40), "open request")

    def test_the_baseline_needs_both_core_files(self):
        with fixture() as fix, grant():
            (fix.fdir / "0_specs.md").unlink()
            with self.assertRaises(OSError):
                lm.baseline(fix.fdir)
            self.assertFalse(lm.gate(fix.ctx, 5, 40)[0])
        with fixture() as fix, grant():
            fix.ctx.state["issues"]["5"]["baseline"].pop("0_specs.md")
            self.assertRefused(lm.gate(fix.ctx, 5, 40), "baseline")
        with fixture() as fix, grant():
            (fix.fdir / "adr" / "0086-x.md").chmod(0)
            try:
                with self.assertRaises(OSError):
                    lm.baseline(fix.fdir)
            finally:
                (fix.fdir / "adr" / "0086-x.md").chmod(0o644)

    def test_a_malformed_file_entry_refuses(self):
        with fixture(pr_files=[""]) as fix, grant():
            self.assertRefused(lm.gate(fix.ctx, 5, 40), "file name")
        with fixture() as fix, grant():
            real = fix.gh.__call__

            def gh(args, cwd, timeout):
                if args[0] == "api" and "/files" in " ".join(args):
                    return 0, json.dumps([{"filename": "bin/a.py", "status": "renamed"}] * 3), ""
                return real(args, cwd, timeout)
            fix.ctx.gh = gh
            self.assertRefused(lm.gate(fix.ctx, 5, 40), "previous_filename")


def DEFAULT_FILES_ROWS():
    return {n: [(p, "edit") for p in ps] for n, ps in DEFAULT_FILES.items()}


class MergeTest(unittest.TestCase):
    def test_ready_then_read_again_then_merge_that_head(self):
        with fixture(draft=True) as fix:
            events = fix.events

            def check(scope, *a, **k):
                events.append("check")
                return OK
            with mock.patch.object(flowy_away, "check", autospec=True, side_effect=check), \
                 mock.patch.object(flowy_merge, "ship_gate", autospec=True):
                got = lm.merge(fix.ctx, 5, 40)
            self.assertEqual(got.get("merged"), FEATURE_HEAD, got)
            self.assertTrue(got["ok"])
            self.assertEqual(fix.gh.readies(), [["pr", "ready", "40"]])
            self.assertEqual(fix.gh.merges(), [["pr", "merge", "40", "--squash", "--match-head-commit", FEATURE_HEAD]])
            tail = events[events.index("gh pr ready 40"):]
            self.assertEqual([e for e in tail if e in ("gh pr view 40", "check") or e.startswith("gh pr merge")],
                             ["gh pr view 40", "check", f"gh pr merge 40 --squash --match-head-commit {FEATURE_HEAD}"])
        with fixture(draft=True) as fix, grant():
            fix.gh.after_ready = {"headRefOid": "b2"}
            got = lm.merge(fix.ctx, 5, 40)
            self.assertFalse(got["ok"])
            self.assertIn("head moved after ready", got["refused"])
            self.assertEqual(fix.gh.merges(), [])

    def test_each_pr_head_is_tried_once(self):
        plan = {"run": "r1", "base": "main", "budget_usd": 10.0,
                "stop_conditions": ["scope done"],
                "issues": [{"number": 5, "depends": [], "approver": "developer", "merge": "script"}]}

        def feat(head):
            return {"folder": "5_x", "stage": "in-progress", "planner_live": False, "branch": "epic/f",
                    "all_tasks_merged": True, "partial_plan": False,
                    "tasks": {"1": {"stage": "merged", "flow_done": True, "open_action": False,
                                    "deps_merged": True, "waits_base_merge": False}},
                    "base_prs": [{"pr": 40, "state": "open", "head": head, "draft": False, "ci": "passed", "run": 900,
                                  "attempt": 1, "conflict": False, "behind": False}]}

        def facts(head):
            return {"type": "facts", "facts": {"checkout": {"on_base": True, "clean": True}, "base_ci": "passed",
                                               "cost": 0.0, "grant": {"ok": True, "reason": "ok"},
                                               "features": {"5": feat(head)}, "live_sessions": {}}}
        now = "2027-01-02T10:00:00Z"
        st = ls.new_state(plan, now)
        st["issues"]["5"] = {"status": "ready-for-merge", "session": "s1"}

        def merges(cmds):
            return [c for c in cmds if c["type"] == "merge"]
        st, cmds, _ = ls.step(st, facts("a1"), now, plan)
        first = merges(cmds)
        self.assertEqual([(c["pr"], c["head"]) for c in first], [(40, "a1")])
        self.assertEqual(st["merges"]["40"], {"head": "a1", "tried": True})  # intent first
        with self.subTest("the merge failed"):
            st2, cmds, _ = ls.step(st, {"type": "result", "id": first[0]["id"], "ok": False, "reason": "boom",
                                        "failed": "boom"}, now, plan)
            self.assertEqual(st2["issues"]["5"]["status"], "waiting")
            self.assertEqual(st2["issues"]["5"]["reason"], "merge of #40 at a1 failed: boom")
            st3, cmds, _ = ls.step(st2, facts("a1"), now, plan)
            self.assertEqual(merges(cmds), [])
            st4, cmds, _ = ls.step(st3, facts("b2"), now, plan)
            self.assertEqual([(c["pr"], c["head"]) for c in merges(cmds)], [(40, "b2")])
        with self.subTest("a refused merge is evaluated again"):
            st2, cmds, _ = ls.step(st, {"type": "result", "id": first[0]["id"], "ok": False, "reason": "no grant",
                                        "refused": "no grant"}, now, plan)
            self.assertNotIn("40", st2.get("merges", {}))
            st3, cmds, _ = ls.step(st2, facts("a1"), now, plan)
            self.assertEqual(len(merges(cmds)), 1)
        with self.subTest("a restart with the merge out"):
            for pr_state, want in (("open", "merge of #40 at a1 interrupted; the developer decides"), ("merged", None)):
                f = facts("a1")
                f["facts"]["features"]["5"]["base_prs"][0]["state"] = pr_state
                rec, cmds1, _ = ls.recover(st, f["facts"], now, plan)
                rec, cmds2, _ = ls.step(rec, f, now, plan)
                self.assertEqual(merges(cmds1 + cmds2), [], pr_state)
                self.assertEqual([c for c in rec["outbox"] if c["type"] == "merge"], [], pr_state)
                if want:
                    self.assertEqual(rec["issues"]["5"]["status"], "waiting")
                    self.assertEqual(rec["issues"]["5"]["reason"], want)
                else:
                    self.assertEqual(rec["issues"]["5"]["status"], "done")

    def test_an_expired_grant_between_check_and_merge_blocks(self):
        with fixture(draft=True) as fix:
            def check(scope, *a, **k):
                return (False, "grant expired") if fix.gh.viewed_after_ready else OK
            with mock.patch.object(flowy_away, "check", autospec=True, side_effect=check), \
                 mock.patch.object(flowy_merge, "ship_gate", autospec=True):
                got = lm.merge(fix.ctx, 5, 40)
            self.assertFalse(got["ok"])
            self.assertIn("grant expired", got["refused"])
            self.assertEqual(fix.gh.merges(), [])

    def test_the_state_is_read_under_the_close_lock(self):
        events_box = []

        class Lock:
            fail = None

            def __init__(self, fdir):
                self.fdir = fdir

            def __enter__(self):
                if Lock.fail:
                    raise flowy_merge.Refused(Lock.fail)
                events_box[0].append("lock-enter")
                return self

            def __exit__(self, *exc):
                events_box[0].append("lock-exit")
                return False
        real_facts = flowy_lead_loop.feature_facts
        with fixture() as fix:
            events_box.append(fix.events)

            def facts(*a, **k):
                fix.events.append("feature_facts")
                return real_facts(*a, **k)
            with grant(), mock.patch.object(flowy_merge, "close_lock", Lock), \
                 mock.patch.object(flowy_lead_loop, "feature_facts", side_effect=facts):
                got = lm.merge(fix.ctx, 5, 40)
            self.assertTrue(got["ok"], got)
            inside = fix.events[fix.events.index("lock-enter"):fix.events.index("lock-exit")]
            self.assertIn("feature_facts", inside)
            self.assertTrue(any(e.startswith("gh pr merge 40") for e in inside), inside)
        with fixture() as fix:
            events_box[:] = [fix.events]
            Lock.fail = "a close of the feature holds the close lock"
            self.addCleanup(setattr, Lock, "fail", None)
            with grant(), mock.patch.object(flowy_merge, "close_lock", Lock):
                got = lm.merge(fix.ctx, 5, 40)
            self.assertFalse(got["ok"])
            self.assertIn("holds the close lock", got["refused"])
            self.assertEqual(fix.gh.merges(), [])

    def test_a_review_or_base_change_after_ready_blocks(self):
        for name, over, word in (("change request", {"reviewDecision": "CHANGES_REQUESTED"}, "change request"),
                                 ("retarget", {"baseRefName": "other"}, "base branch")):
            with self.subTest(name), fixture(draft=True) as fix, grant():
                fix.gh.after_ready = over
                got = lm.merge(fix.ctx, 5, 40)
                self.assertFalse(got["ok"])
                self.assertIn(word, got["refused"])
                self.assertIn("already marked ready", got["refused"])
                self.assertEqual(fix.gh.merges(), [])

    def test_the_grant_is_checked_right_before_ready(self):
        with fixture(draft=True) as fix:
            answers = iter([OK, (False, "grant expired")])
            with mock.patch.object(flowy_away, "check", autospec=True, side_effect=lambda *a, **k: next(answers)), \
                 mock.patch.object(flowy_merge, "ship_gate", autospec=True):
                got = lm.merge(fix.ctx, 5, 40)
            self.assertIn("grant expired", got["refused"])
            self.assertEqual(fix.gh.readies(), [])
            self.assertEqual(fix.gh.merges(), [])


class LockProcessTest(unittest.TestCase):
    def test_a_held_close_lock_refuses(self):
        with fixture() as fix, grant():
            code = ("import fcntl, sys\nf = open(sys.argv[1], 'w')\nfcntl.flock(f, fcntl.LOCK_EX)\n"
                    "print('locked', flush=True)\nsys.stdin.read()\n")
            child = subprocess.Popen([sys.executable, "-I", "-c", code, str(fix.fdir / ".close.lock")],
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
            try:
                self.assertEqual(child.stdout.readline().strip(), "locked")
                with mock.patch.object(flowy_merge, "LOCK_WAIT", 0.2):
                    got = lm.merge(fix.ctx, 5, 40)
                self.assertFalse(got["ok"])
                self.assertIn("a close of the feature holds the close lock", got["refused"])
                self.assertEqual(fix.gh.merges(), [])
            finally:
                child.stdin.close()
                child.wait(timeout=30)
                child.stdout.close()


if __name__ == "__main__":
    unittest.main()
