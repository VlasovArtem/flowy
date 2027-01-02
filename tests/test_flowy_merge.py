"""bin/flowy_merge.py: the merge helper of a task PR, with a fake gh runner and a fake notifier (ADR 0084)."""
import contextlib
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN
from tests.state_helper import write_state

sys.path.insert(0, str(BIN))
import flowy_merge  # noqa: E402
import flowy_review_ship  # noqa: E402

HEAD = "abc1234"


def view(**over):
    base = {"state": "OPEN", "mergedAt": None, "headRefOid": HEAD, "updatedAt": "2026-12-27T10:00:00Z",
            "url": "https://github.com/o/r/pull/7", "baseRefName": "epic/x", "isDraft": True, "reviewDecision": "",
            "statusCheckRollup": [{"__typename": "CheckRun", "name": "unit", "status": "COMPLETED",
                                   "conclusion": "SUCCESS", "startedAt": "2026-12-27T09:00:00Z",
                                   "detailsUrl": "https://github.com/o/r/actions/runs/1/job/5"}]}
    return {k: v for k, v in dict(base, **over).items() if v is not ...}


def threads(*resolved):
    return {"data": {"repository": {"pullRequest": {"reviewThreads": {
        "pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [{"isResolved": r} for r in resolved]}}}}}


class FakeGh:
    """A gh runner that records every call. `pr ready` and `pr merge` answer `ready` and `merge` (a code, or an
    exception to raise); a merge that works turns the PR into a merged one for the next `pr view`."""

    def __init__(self, view_=None, graph=None, ready=0, merge=0):
        self.view, self.graph, self.ready, self.merge = view_ or view(), graph or threads(), ready, merge
        self.calls = []

    def __call__(self, args, cwd, timeout):
        args = list(args)
        self.calls.append(args)
        if args[:2] == ["pr", "view"]:
            return 0, json.dumps(self.view), ""
        if args[0] == "api":
            return 0, json.dumps(self.graph), ""
        answer = self.ready if args[:2] == ["pr", "ready"] else self.merge
        if isinstance(answer, BaseException):
            raise answer
        if answer == 0 and args[:2] == ["pr", "merge"]:
            self.view = dict(self.view, state="MERGED", mergedAt="2026-12-27T11:00:00Z")
        return answer, "", "boom: not allowed" if answer else ""

    def names(self):
        return [" ".join(a[:3]) if a[:2] == ["pr", "view"] else "graphql" if a[0] == "api" else " ".join(a)
                for a in self.calls]


class MergeCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        home = pathlib.Path(self._tmp.name) / "home"
        home.mkdir()
        patcher = mock.patch.dict(os.environ, {"HOME": str(home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.fdir = pathlib.Path(self._tmp.name) / "f"
        self.repo = self.fdir / "repo"
        self.repo.mkdir(parents=True)
        (self.fdir / "inbox").mkdir()
        self.rdir = self.fdir / "tasks" / "1" / ".run"
        self.rdir.mkdir(parents=True)
        self.set_up_feature()
        self.notes = []

    def set_up_feature(self, branch="epic/x", head=HEAD, level="heavy"):
        write_state(self.fdir, {"feature": "f", "repo": str(self.repo), "branch": branch,
                                "tasks": {"1": {
                                    "attempt": 1, "pr": 7, "stage": "pr-review", "finished": {"attempt": 1, "open": []},
                                    "flow": {"feature": "f", "task": "1", "attempt": 1, "step": "done", "open": [],
                                             "count": 9, "pr": 7},
                                    "pr_state": {"head": head or HEAD, "state": "open", "ci": "passed", "unresolved": 0,
                                                 "base": branch, "draft": True, "review": ""},
                                    "merge": {"head": head or HEAD, "ts": "2026-12-27T10:00:00"}}}})
        (self.fdir / "tasks" / "1" / "0_plan.md").write_text(f"---\ntask: 1\nreview: {level}\n---\n\n# Task 1\n")
        if head is None:
            (self.rdir / "final-a1.head").unlink(missing_ok=True)
        else:
            (self.rdir / "final-a1.head").write_text(head + "\n")

    def notify(self, fdir, items):
        self.notes.append((str(fdir), list(items)))

    setting = True

    def run_helper(self, gh, git_base="main", head=HEAD, base="epic/x"):
        def read_base(*args, **kwargs):
            if isinstance(git_base, BaseException):
                raise git_base
            return git_base
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = flowy_merge.run(self.fdir, "1", 7, head, base, gh, git_base=read_base, notify=self.notify,
                                 setting=lambda fdir: self.setting)
        return code, out.getvalue()

    def degraded_round(self):
        path = self.rdir / "revmux-r1.json"
        path.write_text(json.dumps({"outcome": "degraded", "level": "heavy", "missing": []}))
        return path


class MergeTest(MergeCase):
    def test_a_qualifying_pr_is_marked_ready_and_squash_merged(self):
        gh = FakeGh()
        code, _ = self.run_helper(gh)
        self.assertEqual(code, 0)
        self.assertEqual(gh.names(), ["pr view 7", "graphql", "pr ready 7", "pr view 7", "graphql",
                                      f"pr merge 7 --squash --match-head-commit {HEAD}", "pr view 7"])
        self.assertEqual(self.notes, [])
        self.assertEqual(len(os.listdir(self.fdir / "inbox")), 1)  # the fresh merged pr-state
        gh = FakeGh(view(isDraft=False))
        self.assertEqual(self.run_helper(gh)[0], 0)
        self.assertNotIn("pr ready 7", gh.names())
        self.assertIn(f"pr merge 7 --squash --match-head-commit {HEAD}", gh.names())
        with self.subTest("an accepted single-provider review"):
            path = self.degraded_round()
            gh = FakeGh()
            self.run_helper(gh)
            self.assertNotIn(f"pr merge 7 --squash --match-head-commit {HEAD}", gh.names())
            (self.rdir / "review-accepted.json").write_text(json.dumps({"digest": flowy_review_ship.digest([path])}))
            gh = FakeGh()
            self.run_helper(gh)
            self.assertIn(f"pr merge 7 --squash --match-head-commit {HEAD}", gh.names())

    def test_a_live_refusal_calls_no_ready_or_merge(self):
        paused = {"outcome": "paused"}

        def degrade(test):
            test.degraded_round()

        def pause(test):
            (test.rdir / "revmux-r1.json").write_text(json.dumps(paused))

        cases = [("live head moved", {"view_": view(headRefOid="def5678")}, {}, None),
                 ("head file missing", {}, {"head": None}, None),
                 ("head file of an older head", {}, {"head": "abc0000"}, None),
                 ("live base moved", {"view_": view(baseRefName="other")}, {}, None),
                 ("base is git.base", {"view_": view(baseRefName="main")}, {"branch": "main", "base": "main"}, None),
                 ("git.base unreadable", {}, {}, OSError("no flowy")),
                 ("checks pending", {"view_": view(statusCheckRollup=[{"__typename": "CheckRun", "name": "u",
                                                                        "status": "IN_PROGRESS"}])}, {}, None),
                 ("no checks", {"view_": view(statusCheckRollup=[])}, {}, None),
                 ("unresolved thread", {"graph": threads(False)}, {}, None),
                 ("changes requested", {"view_": view(reviewDecision="CHANGES_REQUESTED")}, {}, None),
                 ("review decision missing", {"view_": view(reviewDecision=...)}, {}, None),
                 ("degraded heavy review", {}, {}, degrade), ("paused review round", {}, {}, pause)]
        for name, gh_args, feature, extra in cases:
            with self.subTest(name):
                self.set_up_feature(**{k: v for k, v in feature.items() if k in ("branch", "head")})
                for old in self.rdir.glob("revmux-*.json"):
                    old.unlink()
                git_base = extra if isinstance(extra, BaseException) else "main"
                if callable(extra):
                    extra(self)
                gh = FakeGh(**gh_args)
                before = self.notes[:]
                code, out = self.run_helper(gh, git_base=git_base, base=feature.get("base", "epic/x"))
                self.assertEqual(code, 0)
                self.assertFalse([c for c in gh.calls if c[:2] in (["pr", "ready"], ["pr", "merge"]) ], gh.calls)
                self.assertEqual(self.notes, before)
                self.assertEqual(len(out.strip().splitlines()), 1, out)
        with self.subTest("already merged"):
            self.set_up_feature()
            gh = FakeGh(view(state="MERGED", mergedAt="2026-12-27T11:00:00Z"))
            code, out = self.run_helper(gh)
            self.assertEqual(code, 0)
            self.assertIn("already merged", out)
            self.assertFalse([c for c in gh.calls if c[:2] in (["pr", "ready"], ["pr", "merge"])])
            self.assertEqual(self.notes, [])

    def test_a_failed_ready_or_merge_is_notified(self):
        state_path = self.fdir / "state.json"
        before = state_path.read_bytes()
        cases = [("ready fails", {"ready": 1}, "boom", False),
                 ("merge fails", {"merge": 1}, "boom", True),
                 ("merge times out", {"merge": subprocess.TimeoutExpired("gh", 20)}, "timed out", True)]
        for name, kwargs, reason, merge_called in cases:
            with self.subTest(name):
                self.notes.clear()
                gh = FakeGh(**kwargs)
                code, _ = self.run_helper(gh)
                self.assertEqual(code, 1)
                self.assertEqual(len(self.notes), 1)
                text = json.dumps(self.notes[0][1])
                for part in ("task 1", "7", reason):
                    self.assertIn(part, text)
                self.assertEqual(any(c[:2] == ["pr", "merge"] for c in gh.calls), merge_called)
                self.assertEqual(state_path.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()


class UnreadableEvidenceTest(MergeCase):
    def assert_not_merged(self, gh):
        code, out = self.run_helper(gh)
        self.assertEqual(code, 0)
        self.assertNotIn("pr ready 7", gh.names())
        self.assertFalse([n for n in gh.names() if n.startswith("pr merge")], out)

    def test_a_truncated_review_summary_is_no_permission_to_merge(self):
        (self.rdir / "revmux-r1.json").write_text('{"outcome": "paus')
        self.assert_not_merged(FakeGh())
        (self.rdir / "revmux-r1.json").write_text("[]")
        self.assert_not_merged(FakeGh())

    def test_a_missing_plan_or_review_level_is_no_permission_to_merge(self):
        (self.fdir / "tasks" / "1" / "0_plan.md").write_text("---\ntask: 1\n---\n")
        self.assert_not_merged(FakeGh())
        (self.fdir / "tasks" / "1" / "0_plan.md").unlink()
        self.assert_not_merged(FakeGh())


class StrictEvidenceTest(MergeCase):
    def assert_not_merged(self, gh):
        code, out = self.run_helper(gh)
        self.assertEqual(code, 0)
        self.assertFalse([n for n in gh.names() if n.startswith("pr ready") or n.startswith("pr merge")], out)

    def test_a_truncated_newer_retry_beside_a_clean_summary_is_no_permission(self):
        (self.rdir / "revmux-r1.json").write_text(json.dumps({"outcome": "ok"}))
        (self.rdir / "revmux-r1-retry1.json").write_text('{"outcome": "pau')
        self.assert_not_merged(FakeGh())

    def test_an_empty_summary_or_an_unknown_level_is_no_permission(self):
        (self.rdir / "revmux-r1.json").write_text("{}")
        self.assert_not_merged(FakeGh())
        (self.rdir / "revmux-r1.json").unlink()
        self.set_up_feature(level="bogus")
        self.assert_not_merged(FakeGh())

    def test_the_newest_readable_retry_is_judged(self):
        old = self.rdir / "revmux-r1.json"
        old.write_text(json.dumps({"outcome": "ok"}))
        os.utime(old, (1, 1))
        (self.rdir / "revmux-r1-retry1.json").write_text(json.dumps({"outcome": "paused"}))
        self.assert_not_merged(FakeGh())


class LastMomentTest(MergeCase):
    """Changes made while the last network read runs: each write is checked again under the close lock."""

    def during_graphql(self, fn):
        test = self

        class Late(FakeGh):
            def __call__(self, args, cwd, timeout):
                if args[0] == "api":
                    fn(test)
                return super().__call__(args, cwd, timeout)
        return Late(view(isDraft=False))

    def test_the_setting_turned_off_during_the_last_query_merges_nothing(self):
        def off(test):
            test.setting = False
        gh = self.during_graphql(off)
        self.assertEqual(self.run_helper(gh)[0], 0)
        self.assertFalse([n for n in gh.names() if n.startswith("pr merge")])

    def test_a_need_or_a_close_hold_during_the_last_query_merges_nothing(self):
        import flowy_statefile
        edits = {"need": lambda s: s.update(needs=[{"id": "n1", "task": "1"}]),
                 "close hold": lambda s: s.setdefault("coordinator", {}).update(closing={"1": {"since": "t"}})}
        for name, fn in edits.items():
            with self.subTest(name):
                self.set_up_feature()

                def edit(test, fn=fn):
                    state = flowy_statefile.load(test.fdir)
                    fn(state)
                    write_state(test.fdir, state)
                gh = self.during_graphql(edit)
                self.assertEqual(self.run_helper(gh)[0], 0)
                self.assertFalse([n for n in gh.names() if n.startswith("pr merge")])

    def test_a_running_close_holds_off_the_write(self):
        import fcntl
        gh = FakeGh(view(isDraft=False))
        with open(self.fdir / ".close.lock", "w") as lock, mock.patch.object(flowy_merge, "LOCK_WAIT", 0):
            fcntl.flock(lock, fcntl.LOCK_EX)
            code, out = self.run_helper(gh)
        self.assertEqual(code, 0)
        self.assertIn("close lock", out)
        self.assertFalse([n for n in gh.names() if n.startswith("pr merge")])

    def test_a_refusal_after_ready_is_notified(self):
        class Pending(FakeGh):
            def __call__(self, args, cwd, timeout):
                result = super().__call__(args, cwd, timeout)
                if list(args[:2]) == ["pr", "ready"]:
                    self.view = dict(self.view, statusCheckRollup=[{"__typename": "CheckRun", "name": "u",
                                                                    "status": "IN_PROGRESS"}])
                return result
        gh = Pending()
        self.assertEqual(self.run_helper(gh)[0], 0)
        self.assertIn("pr ready 7", gh.names())
        self.assertEqual(len(self.notes), 1)
        self.assertIn("not merged", json.dumps(self.notes[0][1]))


class HeadClaimTest(MergeCase):
    def run_claimed(self, gh):
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            return flowy_merge.run(self.fdir, "1", 7, HEAD, "epic/x", gh, git_base=lambda f: "main",
                                   notify=self.notify, setting=lambda f: True,
                                   claim=flowy_merge.claim_head(self.fdir, "1", "7", HEAD))

    def test_a_failed_merge_is_not_tried_again_for_the_same_head(self):
        self.assertEqual(self.run_claimed(FakeGh(view(isDraft=False), merge=1)), 1)
        gh = FakeGh(view(isDraft=False))
        self.assertEqual(self.run_claimed(gh), 0)
        self.assertFalse([n for n in gh.names() if n.startswith("pr merge")])
        self.assertEqual(len(self.notes), 1)

    def test_a_refusal_before_any_write_takes_no_claim(self):
        self.assertEqual(self.run_claimed(FakeGh(view(isDraft=False, reviewDecision="CHANGES_REQUESTED"))), 0)
        gh = FakeGh(view(isDraft=False))
        self.assertEqual(self.run_claimed(gh), 0)
        self.assertIn(f"pr merge 7 --squash --match-head-commit {HEAD}", gh.names())

    def test_a_zero_padded_pr_number_shares_the_claim(self):
        self.assertEqual(self.run_claimed(FakeGh(view(isDraft=False), merge=1)), 1)
        gh = FakeGh(view(isDraft=False))
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            code = flowy_merge.run(self.fdir, "1", "07", HEAD, "epic/x", gh, git_base=lambda f: "main",
                                   notify=self.notify, setting=lambda f: True,
                                   claim=flowy_merge.claim_head(self.fdir, "1", "07", HEAD))
        self.assertEqual(code, 0)
        self.assertFalse([n for n in gh.names() if n.startswith("pr merge")])
        self.assertEqual(flowy_merge.claim_path(self.fdir, "1", "07", HEAD),
                         flowy_merge.claim_path(self.fdir, "1", 7, HEAD))


class RetargetTest(MergeCase):
    def test_a_retarget_seen_by_the_last_read_merges_nothing(self):
        graph = threads()
        graph["data"]["repository"]["pullRequest"]["baseRefName"] = "main"
        gh = FakeGh(view(isDraft=False), graph=graph)
        code, out = self.run_helper(gh)
        self.assertEqual(code, 0)
        self.assertIn("base changed", out)
        self.assertFalse([n for n in gh.names() if n.startswith("pr merge")])
        graph["data"]["repository"]["pullRequest"]["baseRefName"] = "epic/x"
        gh = FakeGh(view(isDraft=False), graph=graph)
        self.assertEqual(self.run_helper(gh)[0], 0)
        self.assertIn(f"pr merge 7 --squash --match-head-commit {HEAD}", gh.names())


class RevalidationTest(MergeCase):
    def edit_state(self, fn):
        import flowy_statefile
        state = flowy_statefile.load(self.fdir)
        fn(state)
        write_state(self.fdir, state)

    def assert_no_write(self, gh):
        self.assertEqual(self.run_helper(gh)[0], 0)
        self.assertFalse([c for c in gh.calls if c[:2] in (["pr", "ready"], ["pr", "merge"])], gh.calls)

    def test_a_replayed_command_after_the_setting_went_off_merges_nothing(self):
        self.setting = False
        self.assert_no_write(FakeGh())

    def test_the_saved_state_can_veto_the_write(self):
        cases = {"another pr": lambda s: s["tasks"]["1"].update(pr=8),
                 "no merge record": lambda s: s["tasks"]["1"].pop("merge"),
                 "merge of another head": lambda s: s["tasks"]["1"].update(merge={"head": "abc0000", "ts": "t"}),
                 "open request": lambda s: s.update(requests=[{"id": "r1", "status": "open", "kind": "retry",
                                                               "payload": {"task": "1"}}]),
                 "open need": lambda s: s.update(needs=[{"id": "n1", "task": "1"}]),
                 "close hold": lambda s: s.setdefault("coordinator", {}).update(closing={"1": {"since": "t"}}),
                 "open finding": lambda s: s["tasks"]["1"].update(finished={"attempt": 1, "open": ["F1"]})}
        for name, fn in cases.items():
            with self.subTest(name):
                self.set_up_feature()
                self.edit_state(fn)
                self.assert_no_write(FakeGh())

    def test_a_base_changed_while_ready_runs_is_not_merged(self):
        class Retarget(FakeGh):
            def __call__(self, args, cwd, timeout):
                result = super().__call__(args, cwd, timeout)
                if list(args[:2]) == ["pr", "ready"]:
                    self.view = dict(self.view, baseRefName="main")
                return result

        gh = Retarget()
        self.assertEqual(self.run_helper(gh)[0], 0)
        self.assertIn("pr ready 7", gh.names())
        self.assertFalse([n for n in gh.names() if n.startswith("pr merge")], gh.names())
