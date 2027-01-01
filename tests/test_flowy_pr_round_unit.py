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


def load_tick():
    loader = importlib.machinery.SourceFileLoader("flowy_pr_round_unit_script", str(BIN / "flowy-tick"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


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
        self.tick = load_tick()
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
                self.assertIsInstance(result, self.tick.TickError)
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

    def test_worktree_refusal_keeps_plan_and_replies_unchanged(self):
        task = self.task()
        task["worktree"] = str(self.feature / "tasks" / "1" / "worktree")
        task["branch"] = "flowy/1"
        state = {"tasks": {"1": task}}
        before = copy.deepcopy(state)
        folder = self.feature / "tasks" / "1"
        folder.mkdir(parents=True)
        plan = folder / "0_plan.md"
        plan.write_text("# Plan\n")
        path = comments(folder, pr=task["flow"]["pr"])
        replies = folder / "pr" / "replies.json"
        replies.write_text(json.dumps([{"id": "thread-1", "approved": True}]))
        files_before = (plan.read_bytes(), path.read_bytes(), replies.read_bytes())
        tick = self.tick
        refusal = tick.TickError("worktree has a local change: stray.txt")
        with (mock.patch.dict(os.environ, {"FLOWY_RESULT": ""}),
              mock.patch.object(tick, "sync_feature", autospec=True),
              mock.patch.object(tick, "read_state", autospec=True, return_value=state),
              mock.patch.object(flowy_pr_round, "read_state", autospec=True, return_value=state),
              mock.patch.object(flowy_pr_round, "state_lock", autospec=True,
                                return_value=contextlib.nullcontext()),
              mock.patch.object(flowy_pr_round, "alive", autospec=True, return_value=None),
              mock.patch.object(tick, "update_worktree", autospec=True, side_effect=refusal) as update_worktree,
              mock.patch.object(tick, "must_state", autospec=True) as must_state):
            with self.assertRaisesRegex(tick.TickError, "stray.txt"):
                tick.take_round(self.feature, "1", None, False)
        update_worktree.assert_called_once_with(task["worktree"], task["branch"])
        must_state.assert_not_called()
        self.assertEqual(state, before)
        self.assertEqual((plan.read_bytes(), path.read_bytes(), replies.read_bytes()), files_before)


def done_task(**over):
    """A tick task whose flow ended with PR 17 (tests/fakes.py `task`), with the worktree fields of a round."""
    out = fake_task(stage="pr-review", attempt=1, runner="tick", step="done")
    out["flow"]["pr"] = out["pr"] = 17
    out.update(over)
    return out


class TakeRoundTest(unittest.TestCase):
    """take_round and start_round with state, locks, git and the state CLI replaced by recorders."""

    def setUp(self):
        self.tick = load_tick()
        tmp = tempfile.TemporaryDirectory(prefix="flowy-take-round-")
        self.addCleanup(tmp.cleanup)
        self.feature = Path(tmp.name)
        (self.feature / ".run").mkdir()
        self.folder = self.feature / "tasks" / "1"
        self.folder.mkdir(parents=True)
        self.plan = self.folder / "0_plan.md"
        self.plan.write_bytes(b"# Plan\n")
        self.comments = comments(self.folder, pr=17)
        self.replies = self.folder / "pr" / "replies.json"
        self.replies.write_text(json.dumps([{"id": "thread-1", "reply_to": 5, "body": "done", "approved": True}]))
        self.state = feature_state({1: done_task(worktree=str(self.folder / "wt"), branch="flowy/1")})
        self.calls = []

    def files(self):
        return (self.plan.read_bytes(), self.comments.read_bytes(), self.replies.read_bytes())

    def run_round(self, only=None, escalate=False, sync=None, **patches):
        tick = self.tick
        order = self.calls
        sync_feature = mock.Mock(side_effect=lambda fdir: (order.append("sync"), sync() if sync else None)[0])
        update = mock.Mock(side_effect=lambda *a: order.append("update"))
        must = mock.Mock(side_effect=lambda *a, **k: order.append(("state",) + a[2:]))
        base = {"sync_feature": sync_feature, "update_worktree": update, "must_state": must,
                "lock_tick": mock.Mock(side_effect=lambda lock: order.append("lock")),
                "state_lock": mock.Mock(return_value=contextlib.nullcontext()),
                "alive": mock.Mock(return_value=None),
                "read_state": mock.Mock(side_effect=lambda fdir: self.state)}
        base.update(patches)
        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.dict(os.environ, {"FLOWY_RESULT": ""}))
            for key, value in base.items():
                stack.enter_context(mock.patch.object(tick, key, value))
                if key in ("read_state", "state_lock", "alive"):
                    stack.enter_context(mock.patch.object(flowy_pr_round, key, value))
            try:
                tick.take_round(self.feature, "1", only, escalate)
            except tick.TickError as exc:
                return exc, base
        return None, base

    def test_success_resets_approval_stores_plan_hash_and_starts_the_round(self):
        error, base = self.run_round()
        self.assertIsNone(error)
        self.assertEqual(json.loads(self.replies.read_text()),
                         [{"id": "thread-1", "reply_to": 5, "body": "done", "approved": False}])
        digest = hashlib.sha256(b"# Plan\n").hexdigest()
        self.assertEqual(self.calls, ["sync", "update", "lock",
                                      ("state", "task", "1", f"plan_hash={digest}"),
                                      ("state", "flow-pr-round", "1", "--round", "1")])
        base["update_worktree"].assert_called_once_with(str(self.folder / "wt"), "flowy/1")

    def test_missing_worktree_in_adopted_feature_is_made_first(self):
        import flowy_statefile
        import flowy_tick_spec
        line = "task 1: its work was not shipped from the other device: ship the task on the other device"
        with self.subTest("adopted"):
            ensure = mock.create_autospec(flowy_tick_spec.ensure_worktree,
                                          side_effect=lambda *a: (self.calls.append("ensure"), (str(self.folder / "wt"), None))[1])
            with mock.patch.object(flowy_statefile, "adopted", return_value="2027-01-01T00:00:00Z"), \
                    mock.patch.object(flowy_tick_spec, "ensure_worktree", ensure):
                error, _ = self.run_round()
            self.assertIsNone(error)
            self.assertEqual(self.calls[:4], ["sync", "ensure", "update", "lock"])
            ensure.assert_called_once_with(self.feature, "1")
        with self.subTest("not adopted"):
            self.calls.clear()
            ensure = mock.create_autospec(flowy_tick_spec.ensure_worktree, return_value=("x", None))
            with mock.patch.object(flowy_statefile, "adopted", return_value=None), \
                    mock.patch.object(flowy_tick_spec, "ensure_worktree", ensure):
                self.run_round()
            ensure.assert_not_called()
            self.assertEqual(self.calls[:3], ["sync", "update", "lock"])
        with self.subTest("refused"):
            self.calls.clear()
            before = self.files()
            ensure = mock.create_autospec(flowy_tick_spec.ensure_worktree, side_effect=ValueError(line))
            with mock.patch.object(flowy_statefile, "adopted", return_value="2027-01-01T00:00:00Z"), \
                    mock.patch.object(flowy_tick_spec, "ensure_worktree", ensure):
                error, _ = self.run_round()
            self.assertIsInstance(error, self.tick.TickError)
            self.assertIn(line, str(error))
            self.assertNotIn("lock", self.calls)
            self.assertEqual(self.files(), before)

    def test_only_and_escalate_are_passed_and_rounds_count_from_round_files(self):
        (self.folder / "pr" / "round-1.md").write_text("1")
        os.utime(self.folder / "pr" / "round-1.md", (1, 1))
        error, _ = self.run_round(only="C2", escalate=True)
        self.assertIsNone(error)
        self.assertEqual(self.calls[-1], ("state", "flow-pr-round", "1", "--round", "2", "--only", "C2", "--escalate"))

    def test_a_pr_merged_by_the_sync_is_refused_before_any_write(self):
        before = self.files()

        def merge():
            self.state["tasks"]["1"]["stage"] = "merged"

        error, base = self.run_round(sync=merge)
        self.assertIn("task 1 is merged", str(error))
        self.assertIn("/flowy-pr-fixer 17", str(error))
        self.assertEqual(self.files(), before)
        self.assertEqual(self.calls, ["sync"])
        base["update_worktree"].assert_not_called()
        base["must_state"].assert_not_called()

    def test_a_pr_closed_by_the_sync_is_refused_before_any_write(self):
        before = self.files()

        def close():
            self.state["tasks"]["1"].update(stage="failed", note="PR #17 closed unmerged")

        error, base = self.run_round(sync=close)
        self.assertIn("closed unmerged", str(error))
        self.assertEqual(self.files(), before)
        base["must_state"].assert_not_called()

    def test_refusals_by_the_check_write_nothing(self):
        before = self.files()
        for name, change, reason in (
                ("not done", lambda t: t["flow"].update(step="red"), "red, not done"),
                ("no pr", lambda t: t["flow"].pop("pr"), "no pull request"),
                ("model task", lambda t: t.update(runner="model"), "not a tick task")):
            with self.subTest(name):
                self.state = feature_state({1: done_task(worktree="w", branch="b")})
                change(self.state["tasks"]["1"])
                self.calls.clear()
                error, base = self.run_round()
                self.assertIn(reason, str(error))
                self.assertEqual(self.files(), before)
                base["update_worktree"].assert_not_called()
                base["must_state"].assert_not_called()

    def test_flowy_result_refuses_before_the_sync(self):
        with mock.patch.dict(os.environ, {"FLOWY_RESULT": "/tmp/result.json"}):
            with self.assertRaisesRegex(self.tick.TickError, "FLOWY_RESULT"):
                self.tick.take_round(self.feature, "1", None, False)
        self.assertEqual(self.calls, [])
        self.assertEqual(self.replies.read_bytes(), self.files()[2])

    def test_unreadable_round_input_refuses_before_the_worktree_update(self):
        before = self.files()
        for name, only, reason in (("unknown item", "C9", "C9"), ("bad shape", "x", "--only")):
            with self.subTest(name):
                self.calls.clear()
                error, base = self.run_round(only=only)
                self.assertIn(reason, str(error))
                base["update_worktree"].assert_not_called()
                self.assertEqual(self.files(), before)
        with self.subTest("comments of another pull request"):
            comments(self.folder, pr=99)
            before = self.files()
            error, base = self.run_round()
            self.assertIn("PR 17", str(error))
            base["update_worktree"].assert_not_called()
            self.assertEqual(self.files(), before)

    def test_replies_that_are_not_readable_refuse_before_any_write(self):
        self.replies.write_text("{broken")
        before = self.files()
        error, base = self.run_round()
        self.assertIn("replies.json", str(error))
        self.assertEqual(self.files(), before)
        base["must_state"].assert_not_called()

    def test_missing_plan_refuses_before_replies_and_state_change(self):
        self.plan.unlink()
        replies = self.replies.read_bytes()
        error, base = self.run_round()
        self.assertIn("no plan", str(error))
        self.assertEqual(self.replies.read_bytes(), replies)
        base["must_state"].assert_not_called()

    def test_missing_replies_file_is_not_created(self):
        self.replies.unlink()
        error, base = self.run_round()
        self.assertIsNone(error)
        self.assertFalse(self.replies.exists())
        self.assertEqual(base["must_state"].call_count, 2)

    def test_flow_changed_while_the_worktree_was_updated_refuses_under_the_lock(self):
        def move_on(*args):
            self.state["tasks"]["1"]["flow"]["step"] = "red"

        before = self.files()
        error, base = self.run_round(update_worktree=mock.Mock(side_effect=move_on))
        self.assertIn("red, not done", str(error))
        self.assertEqual(self.files(), before)
        base["must_state"].assert_not_called()

    def test_worktree_refusal_leaves_files_state_and_lock_alone(self):
        before = self.files()
        error, base = self.run_round(update_worktree=mock.Mock(side_effect=self.tick.TickError("dirty: a.txt")))
        self.assertIn("a.txt", str(error))
        self.assertEqual(self.files(), before)
        base["lock_tick"].assert_not_called()
        base["must_state"].assert_not_called()

    def start(self, refuse):
        tick = self.tick
        passes = []
        again = self.feature / ".run" / "tick.again"
        take = mock.Mock(side_effect=tick.TickError("late") if refuse else None)
        with mock.patch.object(tick, "take_round", take), \
                mock.patch.object(tick, "tick", side_effect=lambda fdir, *a, **k: passes.append(fdir) or 3):
            again.write_text("")
            try:
                return tick.start_round(self.feature, "1", None, False), passes
            except tick.TickError as exc:
                return exc, passes

    def test_start_round_runs_the_pass_after_a_started_round(self):
        status, passes = self.start(refuse=False)
        self.assertEqual((status, passes), (3, [self.feature]))

    def test_refusal_runs_the_pass_a_caller_left(self):
        error, passes = self.start(refuse=True)
        self.assertIsInstance(error, self.tick.TickError)
        self.assertEqual(passes, [self.feature])

    def test_refusal_without_a_left_pass_runs_none(self):
        tick = self.tick
        passes = []
        with mock.patch.object(tick, "take_round", side_effect=tick.TickError("late")), \
                mock.patch.object(tick, "tick", side_effect=lambda *a, **k: passes.append(1)):
            with self.assertRaises(tick.TickError):
                tick.start_round(self.feature, "1", None, False)
        self.assertEqual(passes, [])


class UpdateWorktreeRefusalTest(unittest.TestCase):
    """update_worktree decisions on scripted git results; real repositories stay in test_flowy_pr_round."""

    def setUp(self):
        self.tick = load_tick()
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
            except self.tick.TickError as exc:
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
            with self.assertRaisesRegex(self.tick.TickError, "git rev-parse.*no git"):
                flowy_pr_round.update_worktree(self.worktree, "flowy/1")


class MainRoundTest(unittest.TestCase):
    """parse_round and main: exit codes and messages of `--pr-round`, with start_round replaced."""

    def setUp(self):
        self.tick = load_tick()

    def test_parse_round(self):
        parse = self.tick.parse_round
        for argv, expected in ((["f", "--pr-round", "3"], ("3", None, False)),
                               (["f", "--pr-round", "3", "--only", "C1,C3"], ("3", "C1,C3", False)),
                               (["f", "--pr-round", "3", "--escalate", "--only", "C1"], ("3", "C1", True)),
                               (["f", "--pr-round", "3", "--only", "C1", "--escalate"], ("3", "C1", True)),
                               (["f", "--pr-round"], None), (["f", "--pr-round", "x"], None),
                               (["f", "--pr-round", "3", "--only"], None),
                               (["f", "--pr-round", "3", "--only", "C1", "--only", "C2"], None),
                               (["f", "--pr-round", "3", "--escalate", "--escalate"], None),
                               (["f", "--pr-round", "3", "--bogus"], None),
                               (["f", "--only", "C1"], None)):
            with self.subTest(argv=argv):
                self.assertEqual(parse(argv), expected)

    def run_main(self, argv, **patches):
        err = io.StringIO()
        start = mock.Mock(**patches)
        with mock.patch.object(self.tick, "find_feature", return_value=Path("/feature")), \
                mock.patch.object(self.tick, "start_round", start), contextlib.redirect_stderr(err):
            return self.tick.main(argv), err.getvalue(), start

    def test_only_without_pr_round_is_a_usage_error(self):
        code, err, start = self.run_main(["demo", "--only", "C1"])
        self.assertEqual(code, 2)
        self.assertIn("usage", err)
        start.assert_not_called()

    def test_round_arguments_reach_start_round(self):
        code, err, start = self.run_main(["demo", "--pr-round", "4", "--only", "C2", "--escalate"],
                                         return_value=0)
        self.assertEqual((code, err), (0, ""))
        start.assert_called_once_with(Path("/feature"), "4", "C2", True)

    def test_refusal_prints_the_reason_and_exits_with_its_code(self):
        code, err, _ = self.run_main(["demo", "--pr-round", "4"], side_effect=self.tick.TickError("task 4 is merged"))
        self.assertEqual((code, err), (1, "flowy-tick: task 4 is merged\n"))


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
