"""bin/flowy-state-hook.py (PostToolUse sync, SessionEnd stall) and its registration in flowy-setup.py."""
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import time
import unittest
from unittest import mock
from importlib.machinery import SourceFileLoader

from tests.helpers import BIN, write_exec
from tests.state_helper import read_state, write_state

HOOK = BIN / "flowy-state-hook.py"
OLD = "2026-01-01T00:00:00"

FAKE_FLOWY = """#!/bin/sh
[ -f "$FAKE_DIR/flowy_fail" ] && exit 1
[ "$1 $2" = "ws features" ] && echo "$FAKE_DIR/features" && exit 0
exit 1
"""

FAKE_STATE = """#!/bin/sh
echo "$@" >> "$FAKE_DIR/state.log"
[ -f "$FAKE_DIR/state_fail" ] && exit 3
[ -f "$FAKE_DIR/state_sleep" ] && sleep 5
exit 0
"""


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class HooksTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = pathlib.Path(self._tmp.name)
        self.device_home = self.root / "device"  # one device for the fixture and the hook
        self.device_home.mkdir()
        home = mock.patch.dict(os.environ, {"HOME": str(self.device_home)})
        home.start()
        self.addCleanup(home.stop)
        self.fake = self.root / "fake"
        self.features = self.fake / "features"
        self.features.mkdir(parents=True)
        self.repo = self.root / "repo"
        self.repo.mkdir()
        git(self.repo, "init", "-q")
        git(self.repo, "symbolic-ref", "HEAD", "refs/heads/feature/x/1-a")
        for name, body in (("flowy", FAKE_FLOWY), ("state", FAKE_STATE)):
            p = self.fake / name
            write_exec(p, body)

    def env(self, real_state=False, **extra):
        e = {**os.environ, "FAKE_DIR": str(self.fake), "FLOWY_HOOK_FLOWY": str(self.fake / "flowy"),
             "FLOWY_HOOK_TIMEOUT": "10"}
        e.pop("AGTERM_SESSION_ID", None)
        if real_state:
            e["FLOWY_HOOK_STATE"] = str(BIN / "flowy-state")
        else:
            e["FLOWY_HOOK_STATE"] = str(self.fake / "state")
        e.update(extra)
        return e

    def hook(self, payload, raw=None, **kw):
        stdin = raw if raw is not None else json.dumps(payload)
        return subprocess.run(["python3", "-I", str(HOOK)], input=stdin, capture_output=True, text=True,
                              env=self.env(**kw), timeout=30)

    def feature(self, name, tasks):
        d = self.features / name
        d.mkdir(parents=True, exist_ok=True)
        write_state(d, {"feature": name, "stage": "in-progress", "tasks": tasks, "needs": [], "updated": OLD})
        return d

    def post(self, command, cwd=None, tool="Bash"):
        return {"hook_event_name": "PostToolUse", "tool_name": tool, "tool_input": {"command": command},
                "cwd": str(cwd or self.repo)}

    def state_log(self):
        p = self.fake / "state.log"
        return p.read_text().splitlines() if p.exists() else []

    def assertSilentOk(self, r):
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "")
        self.assertEqual(r.stderr, "")

    # 1
    def test_setup_installs_hooks_idempotently(self):
        loader = SourceFileLoader("flowy_setup_h", str(BIN / "flowy-setup.py"))
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader("flowy_setup_h", loader))
        loader.exec_module(m)
        settings = self.root / "settings.json"
        other_post = {"matcher": "Bash", "hooks": [{"type": "command", "command": "python3 /x/other-post.py"}]}
        other_end = {"hooks": [{"type": "command", "command": "python3 /x/other-end.py"}]}
        settings.write_text(json.dumps({"hooks": {"PostToolUse": [other_post], "SessionEnd": [other_end]}}))
        for _ in range(2):
            _, new, _ = m.claude_settings_plan(settings)
            settings.write_text(json.dumps(new))
        hooks = json.loads(settings.read_text())["hooks"]
        post = [(g, h) for g in hooks["PostToolUse"] for h in g["hooks"] if "flowy-state-hook.py" in h["command"]]
        end = [h for g in hooks["SessionEnd"] for h in g["hooks"] if "flowy-state-hook.py" in h["command"]]
        self.assertEqual(len(post), 1)
        self.assertEqual(post[0][0].get("matcher"), "Bash")
        self.assertIs(post[0][1].get("async"), True)
        self.assertEqual(len(end), 1)
        self.assertNotIn("async", end[0])
        self.assertIn(other_post, hooks["PostToolUse"])
        self.assertIn(other_end, hooks["SessionEnd"])
        self.assertEqual(sum("flowy-cost.py" in h["command"] for g in hooks["SessionEnd"] for h in g["hooks"]), 1)

    def test_setup_dedup_with_spaces_in_path(self):
        loader = SourceFileLoader("flowy_setup_sp", str(BIN / "flowy-setup.py"))
        m = importlib.util.module_from_spec(importlib.util.spec_from_loader("flowy_setup_sp", loader))
        loader.exec_module(m)
        m.FL = pathlib.Path("/tmp/a b/flowy")
        settings = self.root / "settings.json"
        other = {"hooks": [{"type": "command", "command": "python3 /x/other-end.py"}]}
        settings.write_text(json.dumps({"hooks": {"SessionEnd": [other]}}))
        for _ in range(2):
            _, new, _ = m.claude_settings_plan(settings)
            settings.write_text(json.dumps(new))
        hooks = json.loads(settings.read_text())["hooks"]
        cmds = lambda ev, name: [h["command"] for g in hooks[ev] for h in g["hooks"] if name in h["command"]]
        self.assertEqual(len(cmds("PostToolUse", "flowy-state-hook.py")), 1)
        self.assertEqual(len(cmds("SessionEnd", "flowy-state-hook.py")), 1)
        self.assertEqual(len(cmds("SessionEnd", "flowy-cost.py")), 1)
        self.assertEqual(len(cmds("PreToolUse", "flowy-read-guard.py")), 1)
        self.assertIn(other, hooks["SessionEnd"])

    def test_malformed_feature_state_does_not_hide_later_features(self):
        (self.features / "a-bad-list").mkdir()
        write_state(self.features / "a-bad-list", {"tasks": ["x"]})
        (self.features / "a-bad-str").mkdir()
        write_state(self.features / "a-bad-str", {"tasks": "oops"})
        (self.features / "a-unreadable").mkdir()
        (self.features / "a-unreadable" / "state.json").mkdir()
        self.feature("x", {"1": {"stage": "implementation", "branch": "feature/x/1-a"}})
        self.assertSilentOk(self.hook(self.post("git push")))
        self.assertEqual(self.state_log(), [f"{self.features / 'x'} sync"])

    # 2
    def test_post_tool_use_syncs_matching_branch(self):
        self.feature("x", {"1": {"stage": "implementation", "branch": "feature/x/1-a"}})
        self.feature("other", {"1": {"stage": "implementation", "branch": "feature/other/1-a"}})
        sub = self.repo / "sub"
        sub.mkdir()
        for cmd in ("git push", "git push -u origin HEAD", "rtk git push origin feature/x/1-a",
                    "git -C %s push" % self.repo, "gh pr create --draft --title t", "rtk gh pr create",
                    "git add . && git push", "FOO=1 git push", "git add -A\ngit push",
                    "git commit -m 'a\nb' && git push", "git -C '%s' push" % self.repo):
            with self.subTest(cmd=cmd):
                (self.fake / "state.log").unlink(missing_ok=True)
                self.assertSilentOk(self.hook(self.post(cmd, cwd=sub)))
                self.assertEqual(self.state_log(), [f"{self.features / 'x'} sync"])
        for cmd in ("git status", "git pushd", "echo git push", "git commit -m 'git push'", "gh pr view",
                    "gh pr list --search create", "git log push", "ls", "echo ';' git push",
                    "git commit -m \"a\ngit push\""):
            with self.subTest(cmd=cmd):
                (self.fake / "state.log").unlink(missing_ok=True)
                self.assertSilentOk(self.hook(self.post(cmd)))
                self.assertEqual(self.state_log(), [])
        # `git -C ~/...`: the target is expanded, not joined to cwd
        home = self.root / "home"
        home.mkdir()
        (home / ".config" / "flowy").mkdir(parents=True)
        shutil.copy(self.device_home / ".config" / "flowy" / "device-id", home / ".config" / "flowy" / "device-id")  # same device
        (home / "r").symlink_to(self.repo)
        (self.fake / "state.log").unlink(missing_ok=True)
        r = subprocess.run(["python3", "-I", str(HOOK)], input=json.dumps(self.post("git -C ~/r push", cwd=self.root)),
                           capture_output=True, text=True, env=self.env(HOME=str(home)), timeout=30)
        self.assertSilentOk(r)
        self.assertEqual(self.state_log(), [f"{self.features / 'x'} sync"])
        # -C points at the matching repo while cwd has no matching branch
        other = self.root / "other"
        other.mkdir()
        git(other, "init", "-q")
        git(other, "symbolic-ref", "HEAD", "refs/heads/unrelated")
        (self.fake / "state.log").unlink(missing_ok=True)
        self.assertSilentOk(self.hook(self.post("git -C %s push" % self.repo, cwd=other)))
        self.assertEqual(self.state_log(), [f"{self.features / 'x'} sync"])
        # other tool, other event, other branch, detached HEAD
        (self.fake / "state.log").unlink(missing_ok=True)
        self.assertSilentOk(self.hook(self.post("git push", tool="Edit")))
        self.assertSilentOk(self.hook({**self.post("git push"), "hook_event_name": "PreToolUse"}))
        git(self.repo, "symbolic-ref", "HEAD", "refs/heads/unrelated")
        self.assertSilentOk(self.hook(self.post("git push")))
        self.assertEqual(self.state_log(), [])
        git(self.repo, "symbolic-ref", "HEAD", "refs/heads/feature/x/1-a")
        git(self.repo, "-c", "user.email=a@b", "-c", "user.name=n", "commit", "-q", "--allow-empty", "-m", "c")
        git(self.repo, "checkout", "-q", "--detach")
        self.assertSilentOk(self.hook(self.post("git push")))
        self.assertEqual(self.state_log(), [])

    def test_hook_sync_skips_feature_pr(self):
        self.feature("x", {"1": {"stage": "implementation", "branch": "feature/x/1-a"}})
        write_exec(self.fake / "state", '#!/bin/sh\necho "$2 $FLOWY_SYNC_NO_FEATURE_PR" >> "$FAKE_DIR/state.log"\n')
        self.assertSilentOk(self.hook(self.post("git push")))
        self.assertEqual(self.state_log(), ["sync 1"])

    # 2b
    def test_hook_accepts_new_and_legacy_pr_create_only(self):
        self.feature("x", {"1": {"stage": "implementation", "branch": "feature/x/1-a"}})
        flowy = "~/git/flowy/bin/flowy"
        task = "/ws/features/f/tasks/1"
        creates = ("gh pr create --draft", "flowy gh pr create --draft --title t", f"{flowy} gh pr create",
                   "/opt/flowy/bin/flowy gh pr create", "rtk flowy gh pr create", f"rtk {flowy} gh pr create",
                   f"{flowy} gh --task-dir {task} pr create --draft", f"flowy gh --task-dir {task} pr create",
                   f"command {flowy} gh pr create", "FOO=1 flowy gh pr create", "git add . && flowy gh pr create",
                   f"'{flowy}' gh pr create")
        reads = ("flowy gh pr view 1", f"{flowy} gh pr list", f"{flowy} gh --task-dir {task} pr view 5",
                 "flowy gh issue create --title t", "flowy gh pr checks 3", "flowy gh api repos/o/r/pulls",
                 "flowy gh repo view", "flowy gh auth login", "flowy gh", "flowy gh --task-dir",
                 "flowy pr create", "flowy ws pr create", "flowy-state pr create", "echo flowy gh pr create",
                 "flowy gh pr view create", "flowy gh pr createx", "git commit -m 'flowy gh pr create'",
                 "rtk flowy gh pr view 2")
        for cmd in creates:
            with self.subTest(cmd=cmd):
                (self.fake / "state.log").unlink(missing_ok=True)
                self.assertSilentOk(self.hook(self.post(cmd)))
                self.assertEqual(self.state_log(), [f"{self.features / 'x'} sync"])
        for cmd in reads:
            with self.subTest(cmd=cmd):
                (self.fake / "state.log").unlink(missing_ok=True)
                self.assertSilentOk(self.hook(self.post(cmd)))
                self.assertEqual(self.state_log(), [])
        # existing Git push behavior is unchanged
        (self.fake / "state.log").unlink(missing_ok=True)
        self.assertSilentOk(self.hook(self.post("git push")))
        self.assertEqual(self.state_log(), [f"{self.features / 'x'} sync"])

    # 3
    def test_session_end_stalls_only_active_branch_task(self):
        br = "feature/x/1-a"
        d = self.feature("x", {
            "1": {"stage": "implementation", "branch": br, "updated": OLD},
            "2": {"stage": "ai-review", "branch": br, "updated": OLD},
            "3": {"stage": "todo", "branch": br, "updated": OLD},
            "4": {"stage": "pr-review", "branch": br, "updated": OLD},
            "5": {"stage": "implementation", "branch": "feature/x/9-z", "updated": OLD},
        })
        end = {"hook_event_name": "SessionEnd", "cwd": str(self.repo), "reason": "other"}
        self.assertSilentOk(self.hook(end, real_state=True))
        tasks = read_state(d)["tasks"]
        self.assertEqual({n: t["stage"] for n, t in tasks.items()},
                         {"1": "stalled", "2": "stalled", "3": "todo", "4": "pr-review", "5": "implementation"})
        self.assertNotEqual(tasks["1"]["updated"], OLD)
        self.assertEqual(tasks["5"]["updated"], OLD)
        self.assertEqual(tasks["3"]["updated"], OLD)
        # idempotent: nothing active is left, the state file is untouched
        before = (d / "state.json").read_text()  # raw-state-ok
        self.assertSilentOk(self.hook(end, real_state=True))
        self.assertEqual((d / "state.json").read_text(), before)  # raw-state-ok

    def test_stall_branch_writer_guards(self):
        state = str(BIN / "flowy-state")
        d = self.feature("x", {"1": {"stage": "implementation", "branch": "b", "session": "AAA", "updated": OLD},
                               "2": {"stage": "implementation", "branch": "b", "updated": OLD}})
        (d / "state.md").write_text("# S\n\nPhase: running\n\n| Task | Phase | Branch | PR | Validation | Review | Cost | Note |\n"
                                    "|---|---|---|---|---|---|---|---|\n| 1 | implementation | b | - | - | - | - | - |\n"
                                    "| 2 | implementation | b | - | - | - | - | - |\n")
        r = subprocess.run([state, str(d), "stall-branch", "b", "--session", "bbb"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        stages = {n: t["stage"] for n, t in read_state(d)["tasks"].items()}
        self.assertEqual(stages, {"1": "implementation", "2": "stalled"})  # other session's task kept
        self.assertIn("| 2 | stalled |", (d / "state.md").read_text())
        r = subprocess.run([state, str(d), "stall-branch", "b", "--session", "aaa"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        stages = {n: t["stage"] for n, t in read_state(d)["tasks"].items()}
        self.assertEqual(stages["1"], "stalled")  # same session (case-insensitive)

    def test_env_off_and_clear_resume_are_noops(self):
        d = self.feature("x", {"1": {"stage": "implementation", "branch": "feature/x/1-a", "updated": OLD}})
        end = {"hook_event_name": "SessionEnd", "cwd": str(self.repo), "reason": "other"}
        self.assertSilentOk(self.hook(end, real_state=True, FLOWY_STATE_HOOK="off"))
        self.assertSilentOk(self.hook(self.post("git push"), FLOWY_STATE_HOOK="off"))
        self.assertEqual(self.state_log(), [])
        for reason in ("clear", "resume"):
            self.assertSilentOk(self.hook({**end, "reason": reason}, real_state=True))
        stage = read_state(d)["tasks"]["1"]["stage"]
        self.assertEqual(stage, "implementation")
        self.assertSilentOk(self.hook(end, real_state=True))
        self.assertEqual(read_state(d)["tasks"]["1"]["stage"], "stalled")

    def test_session_end_is_quick_when_state_lock_is_held(self):
        import fcntl
        d = self.feature("x", {"1": {"stage": "implementation", "branch": "feature/x/1-a", "updated": OLD}})
        end = {"hook_event_name": "SessionEnd", "cwd": str(self.repo), "reason": "other"}
        before = (d / "state.json").read_text()  # raw-state-ok
        with open(d / ".state.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            t0 = time.monotonic()
            r = self.hook(end, real_state=True, FLOWY_HOOK_TIMEOUT="10")
            elapsed = time.monotonic() - t0
        self.assertSilentOk(r)
        self.assertLess(elapsed, 5)
        self.assertEqual((d / "state.json").read_text(), before)  # raw-state-ok

    def test_session_end_forwards_session_id(self):
        d = self.feature("x", {"1": {"stage": "implementation", "branch": "feature/x/1-a", "session": "AAA",
                                     "updated": OLD}})
        end = {"hook_event_name": "SessionEnd", "cwd": str(self.repo), "reason": "other"}
        self.assertSilentOk(self.hook(end, real_state=True, AGTERM_SESSION_ID="bbb"))
        self.assertEqual(read_state(d)["tasks"]["1"]["stage"], "implementation")
        self.assertSilentOk(self.hook(end, real_state=True, AGTERM_SESSION_ID="aaa"))
        self.assertEqual(read_state(d)["tasks"]["1"]["stage"], "stalled")

    def test_session_end_skips_stall_on_headless_question_or_status(self):
        end = {"hook_event_name": "SessionEnd", "cwd": str(self.repo), "reason": "other"}
        abs_task = self.root / "abs-task"
        rel_task = self.repo / "rel-task"
        for label, task_dir, env_task_dir in (
            ("abs", abs_task, str(abs_task)),
            ("rel", rel_task, "rel-task"),
        ):
            run_dir = task_dir / ".run"
            run_dir.mkdir(parents=True, exist_ok=True)
            cases = [
                ("questions", {"questions.md": "Which option?\n"}, "implementation"),
                ("status", {"status": "DONE pr=https://example/pr/1\n"}, "implementation"),
                ("whitespace-questions", {"questions.md": "   \n\t \n"}, "stalled"),
                ("neither", {}, "stalled"),
            ]
            for case_name, files, expected_stage in cases:
                with self.subTest(path=label, case=case_name):
                    for fname in ("questions.md", "status"):
                        (run_dir / fname).unlink(missing_ok=True)
                    for fname, content in files.items():
                        (run_dir / fname).write_text(content)
                    d = self.feature("x", {"1": {"stage": "implementation", "branch": "feature/x/1-a", "updated": OLD}})
                    self.assertSilentOk(self.hook(end, real_state=True, FLOWY_TASK_DIR=env_task_dir))
                    stage = read_state(d)["tasks"]["1"]["stage"]
                    self.assertEqual(stage, expected_stage)

    # 4
    def test_bad_input_and_command_errors_exit_zero(self):
        self.feature("x", {"1": {"stage": "implementation", "branch": "feature/x/1-a"}})
        for raw in ("not json", "", "[]", "null", '{"hook_event_name": "PostToolUse"}',
                    json.dumps({"hook_event_name": "PostToolUse", "tool_name": "Bash", "tool_input": "x", "cwd": 5}),
                    json.dumps(self.post("git push", cwd=self.root / "missing")),
                    json.dumps(self.post("git push 'unterminated"))):
            with self.subTest(raw=raw):
                self.assertSilentOk(self.hook(None, raw=raw))
        self.assertEqual(self.state_log(), [])
        # missing workspace
        (self.fake / "flowy_fail").write_text("")
        self.assertSilentOk(self.hook(self.post("git push")))
        self.assertSilentOk(self.hook({"hook_event_name": "SessionEnd", "cwd": str(self.repo)}))
        (self.fake / "flowy_fail").unlink()
        # not a git directory
        self.assertSilentOk(self.hook(self.post("git push", cwd=self.root)))
        # failing child
        (self.fake / "state_fail").write_text("")
        self.assertSilentOk(self.hook(self.post("git push")))
        self.assertEqual(len(self.state_log()), 1)
        (self.fake / "state_fail").unlink()
        # timed-out child
        (self.fake / "state_sleep").write_text("")
        t0 = time.monotonic()
        self.assertSilentOk(self.hook(self.post("git push"), FLOWY_HOOK_TIMEOUT="0.5"))
        self.assertLess(time.monotonic() - t0, 4)  # the child sleeps 5s
        # missing executables
        self.assertSilentOk(self.hook(self.post("git push"), FLOWY_HOOK_FLOWY=str(self.fake / "nope")))
        self.assertSilentOk(self.hook(self.post("git push"), FLOWY_HOOK_STATE=str(self.fake / "nope")))


if __name__ == "__main__":
    unittest.main()
