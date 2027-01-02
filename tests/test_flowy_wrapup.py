"""bin/flowy_wrapup.py: the model-free wrap-up of a feature whose tasks are all merged (docs/coordinator.md)."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest

from tests.helpers import BIN
from tests.state_helper import write_state

sys.path.insert(0, str(BIN))
import flowy_commands  # noqa: E402
import flowy_inbox  # noqa: E402
import flowy_step  # noqa: E402
import flowy_wrapup  # noqa: E402

SIG = "0123456789abcdef"
NOW = "2027-01-02T10:00:00"
TASKS = {"1": {"stage": "merged", "attempt": 1, "pr": 41, "title": "First"},
         "2": {"stage": "merged", "attempt": 1, "pr": 44, "title": "Second"}}


def make_state(**extra):
    return dict({"feature": "f", "stage": "in-progress", "needs": [], "tasks": json.loads(json.dumps(TASKS))}, **extra)


class Deps:
    """Fake effects of the wrap-up. `calls` holds one label per effect in the order they happened."""

    def __init__(self, feature_pr=None, auto=True, cleanup=None, offer="SAVE 2\n", commit_code=0):
        self.calls, self.argvs = [], []
        self._feature_pr, self._auto, self._cleanup = feature_pr, auto, cleanup
        self.offer, self.commit_code = offer, commit_code
        self.now_value = NOW

    def auto(self, fdir):
        return self._auto

    def cleanup(self, fdir):
        self.calls.append("cleanup")
        if isinstance(self._cleanup, Exception):
            raise self._cleanup

    def feature_pr(self, fdir):
        self.calls.append("feature-pr")
        if isinstance(self._feature_pr, Exception):
            raise self._feature_pr
        return self._feature_pr or "FEATURE-PR-OK #100 ready"

    def now(self):
        return self.now_value

    def run(self, argv, timeout, env=None, cwd=None):
        argv = [str(a) for a in argv]
        self.argvs.append(argv)
        joined = " ".join(argv)
        if "flowy-cost.py" in joined:
            self.calls.append("cost")
            return 0, "", ""
        if "flowy-templates" in joined:
            self.calls.append("offer")
            return 0, self.offer, ""
        if argv[0] == "git":
            for word in ("add", "diff", "commit"):
                if word in argv:
                    self.calls.append(word)
                    if word == "diff":
                        return 1, "", ""
                    if word == "commit":
                        return self.commit_code, "", "boom" if self.commit_code else ""
                    return 0, "", ""
        raise AssertionError(f"unexpected command {argv}")


def inputs(fdir):
    return [flowy_inbox.read(p) for p in flowy_inbox.list_inputs(pathlib.Path(fdir) / "inbox")]


class WrapupCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        home = pathlib.Path(self._tmp.name) / "home"
        home.mkdir()
        self.home = home
        self.fdir = pathlib.Path(self._tmp.name) / "features" / "f"
        self.fdir.mkdir(parents=True)

    def state(self, **extra):
        write_state(self.fdir, make_state(**extra), home=self.home)

    def wrap(self, deps, sig=SIG, attempt=1):
        return flowy_wrapup.run(self.fdir, sig, attempt, deps)


class WrapupTest(WrapupCase):
    def test_the_steps_run_in_order_and_write_one_result(self):
        self.state(branch="feature/x", github_repo="o/r", pr=100)
        deps = Deps()
        self.wrap(deps)
        self.assertEqual(deps.calls, ["cleanup", "feature-pr", "cost", "offer", "add", "diff", "commit"])
        joined = [" ".join(a) for a in deps.argvs]
        self.assertTrue(any("flowy-cost.py render" in j and str(self.fdir) in j for j in joined))
        self.assertTrue(any("flowy-templates offer" in j and str(self.fdir) in j for j in joined))
        self.assertTrue(any(a[0] == "git" and "add" in a and a[-1] == "f" for a in deps.argvs), deps.argvs)
        self.assertTrue(any(a[0] == "git" and "commit" in a and a[-1] == "f" for a in deps.argvs), deps.argvs)
        report = (self.fdir / "report.md").read_text()
        self.assertIn("templates: SAVE 2 (not saved: developer decides)", report.splitlines())
        for needle in ("First", "Second", "41", "44", "100", "cost.md"):
            self.assertIn(needle, report)
        [event] = inputs(self.fdir)
        self.assertEqual(event["id"], f"wrapup-{SIG}-1")
        self.assertEqual(event["type"], "state-change")
        self.assertEqual(event["data"], {"op": "wrapup", "signature": SIG, "attempt": 1, "ok": True,
                                         "report": "report.md"})
        with self.subTest("no feature branch"):
            self.state()
            other = Deps(auto=False)
            self.wrap(other, sig="f" * 16)
            self.assertEqual(other.calls, ["cost", "offer", "add", "diff", "commit"])
        with self.subTest("a failed cleanup is a report line, not a failed wrap-up"):
            self.state()
            failing = Deps(cleanup=flowy_commands.PollError("worktree busy"))
            self.wrap(failing, sig="e" * 16)
            self.assertEqual(failing.calls[0], "cleanup")
            self.assertIn("commit", failing.calls)
            self.assertTrue(any(line.startswith("cleanup:") and "worktree busy" in line
                                for line in (self.fdir / "report.md").read_text().splitlines()))
            self.assertTrue(inputs(self.fdir)[-1]["data"]["ok"])

    def test_a_failed_step_is_reported_and_a_rerun_skips_the_done_steps(self):
        self.state(branch="feature/x", github_repo="o/r", pr=100)
        for name, answer, word in (("draft", "FEATURE-PR-OK #100 draft", "draft"),
                                   ("error", flowy_commands.PollError("x"), "x")):
            with self.subTest(name):
                deps = Deps(feature_pr=answer, auto=False)
                self.wrap(deps, sig=("a" if name == "draft" else "b") * 16)
                self.assertEqual(deps.calls, ["feature-pr"])
                data = inputs(self.fdir)[-1]["data"]
                self.assertIs(data["ok"], False)
                self.assertIn("feature-pr", data["reason"])
                self.assertIn(word, data["reason"])
        first = Deps(auto=False, commit_code=1)
        self.wrap(first, sig="c" * 16, attempt=1)
        self.assertEqual(first.calls, ["feature-pr", "cost", "offer", "add", "diff", "commit"])
        self.assertIn("commit", inputs(self.fdir)[-1]["data"]["reason"])
        marker = json.loads((self.fdir / ".run" / "wrapup.json").read_text())
        self.assertEqual(marker["signature"], "c" * 16)
        self.assertEqual(marker["done"], ["feature-pr", "cost", "report"])
        second = Deps(auto=False)
        self.wrap(second, sig="c" * 16, attempt=2)
        self.assertEqual(second.calls, ["add", "diff", "commit"])
        self.assertEqual(inputs(self.fdir)[-1]["id"], f"wrapup-{'c' * 16}-2")
        self.assertIs(inputs(self.fdir)[-1]["data"]["ok"], True)
        third = Deps(auto=False)
        self.wrap(third, sig="d" * 16)
        self.assertEqual(third.calls, ["feature-pr", "cost", "offer", "add", "diff", "commit"])


class WrapupGuardTest(WrapupCase):
    def record(self, **over):
        sig = flowy_step._wrapup_signature(make_state())
        return sig, {"wrapup": dict({"signature": sig, "attempts": 2, "status": "running"}, **over)}

    def test_an_attempt_the_state_no_longer_wants_has_no_effect(self):
        for name, over, tasks in (("dropped", {"status": "dropped"}, None), ("a newer attempt", {"attempts": 3}, None),
                                  ("a task was added", {}, dict(TASKS, **{"3": {"stage": "todo"}}))):
            with self.subTest(name):
                sig, coord = self.record(**over)
                extra = {"coordinator": coord}
                if tasks:
                    extra["tasks"] = tasks
                self.state(branch="feature/x", github_repo="o/r", pr=100, **extra)
                deps = Deps()
                self.assertEqual(self.wrap(deps, sig=sig, attempt=2), (False, "obsolete"))
                self.assertEqual(deps.calls, [])
                data = inputs(self.fdir)[-1]["data"]
                self.assertEqual((data["ok"], data["attempt"]), (False, 2))
                self.assertIn("obsolete", data["reason"])

    def test_a_state_change_during_a_step_stops_before_the_next_one(self):
        sig, coord = self.record()
        self.state(branch="feature/x", github_repo="o/r", pr=100, coordinator=coord)
        case = self

        class Moving(Deps):
            def feature_pr(self, fdir):
                out = super().feature_pr(fdir)
                case.state(branch="feature/x", github_repo="o/r", pr=100, tasks=dict(TASKS, **{"3": {"stage": "todo"}}),
                           coordinator=case.record(status="dropped")[1])
                return out
        deps = Moving(auto=False)
        ok, reason = self.wrap(deps, sig=sig, attempt=2)
        self.assertEqual((ok, deps.calls), (False, ["feature-pr"]))
        self.assertTrue(reason.startswith("cost: obsolete"), reason)

    def test_a_step_that_times_out_fails_with_the_time(self):
        self.state()

        class Slow(Deps):
            def run(self, argv, timeout, env=None, cwd=None):
                raise subprocess.TimeoutExpired(argv, timeout)
        ok, reason = self.wrap(Slow(auto=False))
        self.assertEqual((ok, reason), (False, "cost: timed out after 120s"))
        self.assertIn("timed out", inputs(self.fdir)[-1]["data"]["reason"])


class WrapupGitTest(WrapupCase):
    def git(self, *args):
        done = subprocess.run(["git", "-C", str(self.repo), *args], capture_output=True, text=True, check=True)
        return done.stdout

    def test_only_the_feature_path_is_committed_once(self):
        self.repo = self.fdir.parent.parent
        self.git("init", "-q")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "user.name", "t")
        self.git("config", "commit.gpgsign", "false")
        self.state()
        (self.repo / ".gitignore").write_text(".run/\ninbox/\n")
        (self.fdir / "notes.md").write_text("one\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "start")
        (self.fdir / "notes.md").write_text("two\n")
        (self.fdir / "new.md").write_text("new\n")
        (self.repo / "other.txt").write_text("x\n")
        self.git("add", "other.txt")

        class Real(Deps):
            def run(self, argv, timeout, env=None, cwd=None):
                if str(argv[0]) == "git":
                    return flowy_commands.run_group([str(a) for a in argv], timeout, env=env, cwd=cwd)
                return super().run(argv, timeout, env=env, cwd=cwd)

        before = len(self.git("rev-list", "HEAD").split())
        deps = Real(auto=False)
        self.wrap(deps)
        self.assertEqual(len(self.git("rev-list", "HEAD").split()), before + 1)
        changed = self.git("show", "--name-only", "--format=", "HEAD").split()
        self.assertTrue(changed)
        self.assertTrue(all(p.startswith("features/f/") for p in changed), changed)
        self.assertIn("features/f/new.md", changed)
        self.assertIn("features/f/notes.md", changed)
        self.assertEqual(self.git("diff", "--cached", "--name-only").split(), ["other.txt"])
        for sig in (SIG, "9" * 16):  # the same signature again, and a new one with nothing left to commit
            self.wrap(Real(auto=False), sig=sig, attempt=2)
            self.assertEqual(len(self.git("rev-list", "HEAD").split()), before + 1)
        self.assertEqual(self.git("diff", "--cached", "--name-only").split(), ["other.txt"])


if __name__ == "__main__":
    unittest.main()
