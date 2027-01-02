"""PR round eligibility against structured state, with process and lock boundaries mocked."""
import contextlib
import copy
import hashlib
import io
import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.fakes import FakeSessionAdapter, feature_state, task as fake_task
from tests.helpers import BIN

sys.path.insert(0, str(BIN))
import flowy_pr_round  # noqa: E402


def comments(path, items=None, **over):
    (path / "pr").mkdir(parents=True, exist_ok=True)
    data = {"complete": True, "reason": None, "pr": 7,
            "items": items if items is not None else [{"id": "thread-1"}, {"id": "review-2"}], "withheld": []}
    data.update(over)
    (path / "pr" / "comments.json").write_text(json.dumps(data))
    return path / "pr" / "comments.json"


def touch(path, when):
    os.utime(path, (when, when))


class PrRoundEligibilityTest(unittest.TestCase):
    def setUp(self):
        self.tick = flowy_pr_round
        self.tmp = tempfile.TemporaryDirectory(prefix="flowy-pr-round-unit-")
        self.addCleanup(self.tmp.cleanup)
        self.feature = Path(self.tmp.name)

    @staticmethod
    def task(stage="pr-review", runner="tick", step="done", pr=17, note=None):
        task = {"stage": stage, "runner": runner, "attempt": 1,
                "flow": {"attempt": 1, "step": step, "pr": pr}}
        if note is not None:
            task["note"] = note
        return task

    def check(self, task):
        state = {"tasks": {"1": task}}
        before = copy.deepcopy(state)
        lock = mock.patch.object(flowy_pr_round, "state_lock", autospec=True,
                                 return_value=contextlib.nullcontext())
        with (mock.patch.dict(os.environ, {"FLOWY_RESULT": ""}),
              mock.patch.object(flowy_pr_round, "read_state", autospec=True, return_value=state),
              lock as state_lock,
              mock.patch.object(flowy_pr_round, "alive", autospec=True, return_value=None) as alive):
            try:
                result = flowy_pr_round.check_round(self.feature, "1")
            except flowy_pr_round.RoundError as exc:
                result = exc
        self.assertEqual(state, before)
        return result, state_lock, alive

    def test_refusal_reasons_leave_task_state_unchanged(self):
        closed_pr = "PR #17 closed unmerged"
        cases = (
            (None, "task 1 is not registered"),
            (self.task(stage="merged"), "task 1 is merged"),
            (self.task(stage="released"), "task 1 is released"),
            (self.task(stage="closed"), "task 1 is closed"),
            (self.task(stage="failed", note=closed_pr), "task 1 is closed: its pull request was closed unmerged"),
            (self.task(runner="model"), "task 1 is not a tick task"),
            ({"stage": "pr-review", "runner": "tick", "attempt": 1}, "task 1 has no active flow"),
            (self.task(step="red"), "the flow of task 1 is red, not done"),
            (self.task(pr=None), "the flow of task 1 has no pull request"),
        )
        for task, reason in cases:
            with self.subTest(task=task):
                result, state_lock, alive = self.check(task)
                self.assertIsInstance(result, self.tick.RoundError)
                self.assertIn(reason, str(result))
                state_lock.assert_not_called()
                alive.assert_not_called()

    def test_done_tick_task_returns_replies_when_no_action_is_live(self):
        task = self.task()
        replies = [{"id": "thread-1", "approved": True}]
        path = self.feature / "tasks" / "1" / "pr" / "replies.json"
        path.parent.mkdir(parents=True)
        path.write_text(json.dumps(replies))
        result, state_lock, alive = self.check(task)
        self.assertEqual(result, (task, replies))
        state_lock.assert_called_once_with(self.feature)
        alive.assert_called_once_with(self.feature / "tasks" / "1")

    def test_live_action_refuses_before_changing_task_or_replies(self):
        task = self.task()
        state = {"tasks": {"1": task}}
        before = copy.deepcopy(state)
        path = self.feature / "tasks" / "1" / "pr" / "replies.json"
        path.parent.mkdir(parents=True)
        path.write_text("[]")
        sessions = FakeSessionAdapter("branch")
        with (mock.patch.dict(os.environ, {"FLOWY_RESULT": ""}),
              mock.patch.object(flowy_pr_round, "read_state", autospec=True, return_value=state),
              mock.patch.object(flowy_pr_round, "state_lock", autospec=True,
                                return_value=contextlib.nullcontext()),
              mock.patch.object(flowy_pr_round, "alive", autospec=True, side_effect=sessions)):
            with self.assertRaisesRegex(flowy_pr_round.RoundError, "live launcher or process"):
                flowy_pr_round.check_round(self.feature, "1")
        self.assertEqual(state, before)
        self.assertEqual(path.read_text(), "[]")
        self.assertEqual(sessions.calls[0][0], (self.feature / "tasks" / "1",))

class UpdateWorktreeRefusalTest(unittest.TestCase):
    """update_worktree decisions on scripted git results; real repositories stay in test_flowy_pr_round."""

    def setUp(self):
        self.tick = flowy_pr_round
        tmp = tempfile.TemporaryDirectory(prefix="flowy-update-worktree-")
        self.addCleanup(tmp.cleanup)
        self.worktree = tmp.name

    @staticmethod
    def result(out="", err="", code=0):
        return mock.Mock(stdout=out, stderr=err, returncode=code)

    def update(self, *results, worktree=None, branch="flowy/1"):
        git = mock.Mock(side_effect=list(results))
        error = None
        with mock.patch.object(flowy_pr_round, "git_in", git):
            try:
                flowy_pr_round.update_worktree(self.worktree if worktree is None else worktree, branch)
            except self.tick.RoundError as exc:
                error = exc
        return error, [call.args[1:] for call in git.call_args_list]

    def test_clean_worktree_fetches_then_fast_forwards_without_overwriting_ignored_files(self):
        error, calls = self.update(self.result("flowy/1\n"), self.result(), self.result(), self.result())
        self.assertIsNone(error)
        self.assertEqual(calls, [("rev-parse", "--abbrev-ref", "HEAD"), ("status", "--porcelain", "-uall"),
                                 ("fetch", "origin"),
                                 ("merge", "--ff-only", "--no-overwrite-ignore", "refs/remotes/origin/flowy/1")])

    def test_unusable_inputs_run_no_git(self):
        for name, worktree, branch, reason in (
                ("no worktree", "", "flowy/1", "missing"), ("not a folder", self.worktree + "/x", "flowy/1", "missing"),
                ("option as branch", None, "--force", "not usable"), ("no branch", None, "", "not usable")):
            with self.subTest(name):
                error, calls = self.update(worktree=worktree, branch=branch)
                self.assertIn(reason, str(error))
                self.assertEqual(calls, [])

    def test_wrong_branch_and_failed_rev_parse_stop_before_status(self):
        for name, head in (("other branch", self.result("main\n")), ("rev-parse failed", self.result("", "x", 128))):
            with self.subTest(name):
                error, calls = self.update(head)
                self.assertIn("is not on branch flowy/1", str(error))
                self.assertEqual(len(calls), 1)

    def test_failed_status_stops_before_fetch(self):
        error, calls = self.update(self.result("flowy/1\n"), self.result("", "bad index\n", 1))
        self.assertIn("git status", str(error))
        self.assertIn("bad index", str(error))
        self.assertEqual(len(calls), 2)

    def test_dirty_worktree_lists_at_most_five_files_and_does_not_fetch(self):
        porcelain = "".join(f" M f{i}.txt\n" for i in range(7))
        error, calls = self.update(self.result("flowy/1\n"), self.result(porcelain))
        self.assertIn("f0.txt, f1.txt, f2.txt, f3.txt, f4.txt", str(error))
        self.assertNotIn("f5.txt", str(error))
        self.assertEqual(len(calls), 2)

    def test_failed_fetch_never_merges(self):
        error, calls = self.update(self.result("flowy/1\n"), self.result(), self.result("", "no route\n", 128))
        self.assertIn("git fetch origin failed: no route", str(error))
        self.assertEqual([c[0] for c in calls], ["rev-parse", "status", "fetch"])

    def test_failed_fast_forward_names_the_remote_branch(self):
        error, calls = self.update(self.result("flowy/1\n"), self.result(), self.result(),
                                   self.result("", "not possible\n", 128))
        self.assertIn("cannot fast-forward to origin/flowy/1: not possible", str(error))
        self.assertEqual(len(calls), 4)

    def test_git_that_cannot_run_is_a_refusal(self):
        with mock.patch.object(flowy_pr_round.subprocess, "run", side_effect=OSError("no git")):
            with self.assertRaisesRegex(self.tick.RoundError, "git rev-parse.*no git"):
                flowy_pr_round.update_worktree(self.worktree, "flowy/1")


class RoundItemsTest(unittest.TestCase):
    def test_round_items(self):
        tick = flowy_pr_round
        with tempfile.TemporaryDirectory(prefix="flowy-round-items-") as tmp:
            task = Path(tmp)
            path = comments(task)
            for only, expected in ((None, (1, ["C1", "C2"])), ("C1", (1, ["C1"])),
                                   ("C2,C1", (1, ["C2", "C1"]))):
                with self.subTest(f"accepted: {only}, no round yet"):
                    self.assertEqual(tick.round_items(task, only), expected)
            (task / "pr" / "round-1.md").write_text("round 1")
            (task / "pr" / "round-2.md").write_text("round 2")
            (task / "pr" / "notes.md").write_text("not a round file")
            touch(task / "pr" / "round-1.md", 100)
            touch(task / "pr" / "round-2.md", 200)
            touch(path, 300)
            for only, expected in (("C1", (3, ["C1"])), (None, (3, ["C1", "C2"])),
                                   ("C1,C2", (3, ["C1", "C2"]))):
                with self.subTest(f"accepted: {only}, two round files"):
                    self.assertEqual(tick.round_items(task, only), expected)
            refused = (("an id that is not an item", "C1,C9", "C9"),
                       ("a command", "C1; rm", "--only"), ("an id of the wrong shape", "c1", "--only"),
                       ("empty", "", "--only"), ("a trailing comma", "C1,", "--only"))
            for name, only, reason in refused:
                with self.subTest(name):
                    with self.assertRaises(tick.RoundError) as caught:
                        tick.round_items(task, only)
                    self.assertIn(reason, str(caught.exception))
            with self.subTest("comments.json of another pull request"):
                self.assertEqual(tick.round_items(task, "C1", 7), (3, ["C1"]))
                with self.assertRaises(tick.RoundError) as caught:
                    tick.round_items(task, "C1", 8)
                self.assertIn("PR 7", str(caught.exception))
                self.assertIn("flowy-pr-comments", str(caught.exception))
            with self.subTest("comments.json older than the last round file"):
                touch(path, 50)
                with self.assertRaises(tick.RoundError) as caught:
                    tick.round_items(task, "C1")
                self.assertIn("flowy-pr-comments", str(caught.exception))
            with self.subTest("an incomplete read"):
                touch(path, 300)
                comments(task, items=[], complete=False, reason="request-failed")
                touch(path, 300)
                with self.assertRaises(tick.RoundError) as caught:
                    tick.round_items(task, None)
                self.assertIn("incomplete", str(caught.exception))
            with self.subTest("no items"):
                comments(task, items=[])
                touch(path, 300)
                with self.assertRaises(tick.RoundError):
                    tick.round_items(task, None)
            with self.subTest("a CI-only round accepts a complete fresh read with no items"):
                comments(task, items=[])
                touch(path, 300)
                for pr in (7, None):
                    try:
                        got = tick.round_items(task, None, pr, ci=True)
                    except tick.RoundError as exc:
                        self.fail(f"a CI-only round is refused: {exc}")
                    self.assertEqual(got, (3, []))
            with self.subTest("a CI-only round refuses what a round refuses"):
                comments(task, items=[], complete=False, reason="request-failed")
                touch(path, 300)
                with self.assertRaises(tick.RoundError) as caught:
                    tick.round_items(task, None, 7, ci=True)
                self.assertIn("incomplete", str(caught.exception))
                comments(task, items=[])
                touch(path, 50)
                with self.assertRaises(tick.RoundError) as caught:
                    tick.round_items(task, None, 7, ci=True)
                self.assertIn("older than the last round file", str(caught.exception))
                touch(path, 300)
                with self.assertRaises(tick.RoundError) as caught:
                    tick.round_items(task, None, 8, ci=True)
                self.assertIn("PR 7", str(caught.exception))
            with self.subTest("a CI-only round with items takes the ids as without ci"):
                comments(task)
                touch(path, 300)
                self.assertEqual(tick.round_items(task, None, 7, ci=True), (3, ["C1", "C2"]))
                self.assertEqual(tick.round_items(task, "C2", 7, ci=True), (3, ["C2"]))
            with self.subTest("no comments.json"):
                path.unlink()
                with self.assertRaises(tick.RoundError) as caught:
                    tick.round_items(task, "C1")
                self.assertIn("comments.json", str(caught.exception))
            with self.subTest("an unreadable comments.json"):
                path.write_text("{not json")
                with self.assertRaises(tick.RoundError):
                    tick.round_items(task, None)


def coordinator_task(root, **over):
    out = {"stage": "pr-review", "attempt": 1, "pr": 7, "worktree": str(root / "wt"), "branch": "flowy/1",
           "flow": {"attempt": 1, "step": "done", "pr": 7}}
    out.update(over)
    return out


def snapshot(root):
    return {str(p): (p.read_bytes(), p.stat().st_mtime_ns) for p in sorted(Path(root).rglob("*")) if p.is_file()}


class RoundRequestTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="flowy-round-request-")
        self.addCleanup(tmp.cleanup)
        self.feature = Path(tmp.name)
        self.folder = self.feature / "tasks" / "1"
        self.folder.mkdir(parents=True)
        self.comments = comments(self.folder, pr=7)

    def request(self, raw, task=None, engine="coordinator", env="", failed=None, state_extra=None):
        task = task or coordinator_task(self.feature)
        state = {"feature": "f", "engine": engine, "github_repo": "o/r", "tasks": {"1": task}, **(state_extra or {})}
        with (mock.patch.dict(os.environ, {"FLOWY_RESULT": env}),
              mock.patch.object(flowy_pr_round, "read_state", autospec=True, return_value=state),
              mock.patch.object(flowy_pr_round, "state_lock", autospec=True, return_value=contextlib.nullcontext()),
              mock.patch.object(flowy_pr_round, "alive", autospec=True, return_value=None),
              mock.patch.object(flowy_pr_round, "failed_checks", autospec=True,
                                return_value=failed if failed is not None else []) as checks):
            try:
                return flowy_pr_round.round_request(self.feature, state, "1", raw), checks
            except flowy_pr_round.RoundError as exc:
                return exc, checks

    def test_a_coordinator_round_request_is_checked_before_it_is_queued(self):
        with self.subTest("a good request"):
            got, checks = self.request({"only": ["C1"], "escalate": True})
            self.assertEqual({k: v for k, v in got.items() if k != "id"},
                             {"round": 1, "only": ["C1"], "escalate": True, "ci": False, "checks": []})
            self.assertRegex(got.get("id", ""), r"[0-9a-f]{32}")
            checks.assert_not_called()
        with self.subTest("a request without items chosen takes none in only"):
            got, _ = self.request({})
            self.assertEqual((got.get("round"), got.get("only"), got.get("ci")), (1, [], False))
        with self.subTest("a CI-only round names the failed checks"):
            comments(self.folder, items=[], pr=7)
            got, checks = self.request({"ci": True}, failed=["unit", "lint"])
            self.assertEqual((got.get("round"), got.get("only"), got.get("ci"), got.get("checks")),
                             (1, [], True, ["unit", "lint"]))
            self.assertRegex(got.get("id", ""), r"[0-9a-f]{32}")
            self.assertEqual(checks.call_count, 1)
            self.assertEqual(checks.call_args.args[0], 7)
            self.assertEqual(checks.call_args.args[1], "o/r")
            self.assertEqual(os.fspath(checks.call_args.args[2]), str(self.feature / "wt"))
        with self.subTest("a CI-only round without a failed check"):
            got, _ = self.request({"ci": True}, failed=[])
            self.assertIsInstance(got, flowy_pr_round.RoundError)
            self.assertIn("no failed check on PR 7", str(got))
        with self.subTest("no items and no ci flag"):
            got, _ = self.request({})
            self.assertIsInstance(got, flowy_pr_round.RoundError)
            self.assertIn("no open items", str(got))
        comments(self.folder, pr=7)
        refused = {
            "a key of no meaning": ({"only": ["C1"], "bogus": 1}, {}),
            "only not a list of ids": ({"only": "C1"}, {}),
            "escalate not a bool": ({"escalate": "yes"}, {}),
            "an item that does not exist": ({"only": ["C9"]}, {}),
            "a tick feature": ({}, {"engine": "tick"}),
            "the flow not done": ({}, {"task": coordinator_task(self.feature, flow={"attempt": 1, "step": "red", "pr": 7})}),
            "an agent asks": ({}, {"env": "/tmp/result.json"}),
            "the task merged": ({}, {"task": coordinator_task(self.feature, stage="merged")}),
        }
        for name, (raw, extra) in refused.items():
            with self.subTest(name):
                got, _ = self.request(raw, **extra)
                self.assertIsInstance(got, flowy_pr_round.RoundError)
        with self.subTest("another pull request"):
            comments(self.folder, pr=8)
            got, _ = self.request({})
            self.assertIsInstance(got, flowy_pr_round.RoundError)
            self.assertIn("PR 8", str(got))
            comments(self.folder, pr=7)
        with self.subTest("an incomplete read"):
            comments(self.folder, pr=7, complete=False, reason="request-failed")
            got, _ = self.request({})
            self.assertIsInstance(got, flowy_pr_round.RoundError)
            self.assertIn("incomplete", str(got))
            comments(self.folder, pr=7)
        with self.subTest("a stale read"):
            round_file = self.folder / "pr" / "round-1.md"
            round_file.write_text("1")
            touch(round_file, self.comments.stat().st_mtime + 100)
            got, _ = self.request({})
            self.assertIsInstance(got, flowy_pr_round.RoundError)
            self.assertIn("older than the last round file", str(got))
            round_file.unlink()
        with self.subTest("no comments.json"):
            self.comments.unlink()
            got, _ = self.request({})
            self.assertIsInstance(got, flowy_pr_round.RoundError)
            self.assertIn("comments.json", str(got))
        with self.subTest("nothing under the feature changed"):
            comments(self.folder, pr=7)
            before = snapshot(self.feature)
            self.assertNotIsInstance(self.request({"only": ["C1"]})[0], flowy_pr_round.RoundError)
            self.assertIsInstance(self.request({"only": ["C9"]})[0], flowy_pr_round.RoundError)
            self.assertEqual(snapshot(self.feature), before)


class PrepareRoundTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="flowy-prepare-round-")
        self.addCleanup(tmp.cleanup)
        self.feature = Path(tmp.name)
        self.folder = self.feature / "tasks" / "1"
        (self.folder / "pr").mkdir(parents=True)
        self.replies = self.folder / "pr" / "replies.json"
        self.task = coordinator_task(self.feature)
        self.flow = {"attempt": 2, "step": "running", "pr": 7, "pr_round": {"round": 1, "only": [], "id": "round-a"}}
        self.rows = [{"id": "thread-1", "body": "done", "approved": True}, {"id": "review-2", "approved": True}]

    def prepare(self, flow=None, side_effect=None):
        with mock.patch.object(flowy_pr_round, "update_worktree", autospec=True, side_effect=side_effect) as update:
            try:
                flowy_pr_round.prepare_round(self.feature, "1", self.task, flow or self.flow)
                error = None
            except flowy_pr_round.RoundError as exc:
                error = exc
        return error, update

    def marker(self, key="round-a"):
        return self.folder / ".run" / f"pr-round-{key}.prepared"

    def test_preparation_runs_once_per_round_and_resets_every_approval(self):
        self.replies.write_text(json.dumps(self.rows))
        with self.subTest("the first call"):
            error, update = self.prepare()
            self.assertIsNone(error)
            update.assert_called_once_with(self.task["worktree"], "flowy/1")
            self.assertEqual(json.loads(self.replies.read_text()), [{**r, "approved": False} for r in self.rows])
            self.assertTrue(self.marker().exists())
        with self.subTest("the same round id again: nothing runs"):
            self.replies.write_text(json.dumps(self.rows))
            error, update = self.prepare()
            self.assertIsNone(error)
            update.assert_not_called()
            self.assertEqual(json.loads(self.replies.read_text()), self.rows)
        with self.subTest("a new round id runs again"):
            flow = {**self.flow, "pr_round": {"round": 2, "only": [], "id": "round-b"}}
            error, update = self.prepare(flow)
            self.assertIsNone(error)
            update.assert_called_once()
            self.assertTrue(all(r["approved"] is False for r in json.loads(self.replies.read_text())))
            self.assertTrue(self.marker("round-b").exists())
        with self.subTest("a round without an id is keyed by round and attempt"):
            flow = {"attempt": 3, "pr_round": {"round": 4, "only": []}}
            error, _ = self.prepare(flow)
            self.assertIsNone(error)
            self.assertTrue(self.marker("4-a3").exists())
        self.marker().unlink(missing_ok=True)
        self.replies.unlink(missing_ok=True)
        with self.subTest("no replies file is no error and none is created"):
            error, update = self.prepare()
            self.assertIsNone(error)
            update.assert_called_once()
            self.assertFalse(self.replies.exists())
            self.assertTrue(self.marker().exists())
            self.marker().unlink()
        with self.subTest("replies that are not a list of objects"):
            self.replies.write_text('{"a": 1}')
            error, update = self.prepare()
            self.assertIsInstance(error, flowy_pr_round.RoundError)
            self.assertIn("pr/replies.json", str(error))
            update.assert_not_called()
            self.assertEqual(self.replies.read_text(), '{"a": 1}')
            self.assertFalse(self.marker().exists())
        with self.subTest("a failed update leaves the replies and the marker alone"):
            self.replies.write_text(json.dumps(self.rows))
            error, update = self.prepare(side_effect=flowy_pr_round.RoundError("worktree dirty"))
            self.assertIsInstance(error, flowy_pr_round.RoundError)
            self.assertIn("worktree dirty", str(error))
            self.assertEqual(json.loads(self.replies.read_text()), self.rows)
            self.assertFalse(self.marker().exists())


if __name__ == "__main__":
    unittest.main()
