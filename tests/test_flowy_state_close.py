"""bin/flowy-state close: dry-run, expect hash, GitHub actions, stages, sessions (subprocess, fake gh/agtermctl)."""
import json
import os
import pathlib
import re
import stat
import subprocess
import tempfile
import time
import unittest

from tests.helpers import BIN

SCRIPT = str(BIN / "flowy-state")
OLD = "2026-01-01T00:00:00"

# data-driven from gh.json: {"pr": {n: state}, "issue": {n: state}, "fail": {"<3 args>": stderr},
# "sleep": {"<3 args>": seconds}}
FAKE_GH = """#!/usr/bin/env python3
import json, os, sys, time
d = os.environ["FAKE_DIR"]
args = sys.argv[1:]
with open(os.path.join(d, "gh.log"), "a") as f:
    f.write(json.dumps(args) + "\\n")
path = os.path.join(d, "gh.json")
cfg = json.load(open(path))
key = " ".join(args[:3])
if args[:2] == ["issue", "comment"]:
    with open(os.path.join(d, "comment-" + args[2]), "a") as f:
        f.write(sys.stdin.read())
if key in cfg.get("fail", {}):
    print(cfg["fail"][key], file=sys.stderr)
    sys.exit(1)
if args[:2] in (["pr", "view"], ["issue", "view"]):
    state = cfg.get(args[0], {}).get(args[2])
    if state is None:
        print("not found", file=sys.stderr)
        sys.exit(1)
    print(json.dumps({"state": state, "mergedAt": "2026-02-01T00:00:00Z" if state == "MERGED" else None}))
elif args[:2] in (["pr", "close"], ["issue", "close"]):
    cfg.setdefault(args[0], {})[args[2]] = "CLOSED"
    with open(path + ".tmp", "w") as f:
        json.dump(cfg, f)
    os.replace(path + ".tmp", path)
    time.sleep(cfg.get("sleep", {}).get(key, 0))
elif args[:2] != ["issue", "comment"] and args[:3] != ["api", "-X", "DELETE"]:
    sys.exit(1)
"""

# logs every `session close` with the feature stage found in state.json at that moment
FAKE_AGTERMCTL = """#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE_DIR"]
if sys.argv[1:3] == ["window", "list"]:
    print(json.dumps({"result": {"windows": []}}))
elif sys.argv[1] == "tree":
    ids = json.load(open(os.path.join(d, "sessions.json")))
    print(json.dumps({"result": {"tree": {"workspaces": [{"sessions": [{"id": i} for i in ids]}]}}}))
elif sys.argv[1:3] == ["session", "close"]:
    st = json.load(open(os.environ["FAKE_STATE"]))
    with open(os.path.join(d, "ctl.log"), "a") as f:
        f.write(json.dumps({"target": sys.argv[sys.argv.index("--target") + 1], "stage": st["stage"]}) + "\\n")
else:
    sys.exit(1)
"""


class CloseTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        root = pathlib.Path(self._tmp.name)
        self.dir = root / "feature"
        self.dir.mkdir()
        self.fake = root / "fake"
        self.fake.mkdir()
        for name, body in (("gh", FAKE_GH), ("agtermctl", FAKE_AGTERMCTL)):
            p = self.fake / name
            p.write_text(body)
            p.chmod(p.stat().st_mode | stat.S_IEXEC)
        self.gh()
        self.sessions(["S0", "S2"])

    # helpers
    def gh(self, pr=None, issue=None, fail=None, sleep=None):
        cfg = {"pr": {"5": "MERGED", "6": "OPEN", **(pr or {})},
               "issue": {"10": "OPEN", "11": "CLOSED", "12": "OPEN", "13": "OPEN", **(issue or {})},
               "fail": fail or {}, "sleep": sleep or {}}
        (self.fake / "gh.json").write_text(json.dumps(cfg))

    def sessions(self, ids):
        (self.fake / "sessions.json").write_text(json.dumps(ids))

    def tasks(self):
        return {1: {"stage": "merged", "pr": 5, "issue": 11, "branch": "feature/x/1"},
                2: {"stage": "pr-review", "pr": 6, "issue": 12, "branch": "feature/x/2", "session": "S2"},
                3: {"stage": "todo", "issue": 13}}

    def write_state(self, tasks=None, **fields):
        st = {"feature": "demo", "title": "demo", "stage": "in-progress", "repo": str(self.dir),
              "github_repo": "o/r", "issue": 10, "orchestrator": {"session": "S0", "pane": None},
              "needs": [], "phase": "running", "updated": OLD,
              "tasks": {str(n): dict({"updated": OLD}, **t) for n, t in (tasks or self.tasks()).items()}}
        st.update(fields)
        (self.dir / "state.json").write_text(json.dumps(st, indent=1) + "\n")

    def state(self):
        return json.loads((self.dir / "state.json").read_text())

    def env(self, agterm=True, **extra):
        e = dict(os.environ)
        for k in ("AGTERM_ENABLED", "AGTERM_SOCKET", "AGTERM_SESSION_ID", "FLOWY_GH_TIMEOUT"):
            e.pop(k, None)
        e["PATH"] = f"{self.fake}{os.pathsep}{e['PATH']}"
        e["FAKE_DIR"] = str(self.fake)
        e["FAKE_STATE"] = str(self.dir / "state.json")
        e["FLOWY_STATE_LOCK_TIMEOUT"] = "5"
        if agterm:
            e["AGTERM_ENABLED"] = "1"
        e.update(extra)
        return e

    def run_state(self, *args, **env):
        return subprocess.run([SCRIPT, str(self.dir), *args], capture_output=True, text=True,
                              env=self.env(**env), timeout=30)

    def dry_run(self, *args, **env):
        """The action lines and the expect hash of `close ... --dry-run`."""
        r = self.run_state("close", *args, "--dry-run", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        m = re.fullmatch(r"expect ([0-9a-f]{64})", lines[-1] if lines else "")
        self.assertIsNotNone(m, r.stdout)
        return lines[:-1], m.group(1)

    def close(self, *args, reason=None, **env):
        """Dry-run, then the real run with its hash."""
        _, h = self.dry_run(*args, **env)
        extra = ["--reason", reason] if reason else []
        return self.run_state("close", *args, "--expect", h, *extra, **env)

    def gh_log(self):
        p = self.fake / "gh.log"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    def mutations(self):
        return [a for a in self.gh_log() if a[:2] in (["pr", "close"], ["issue", "close"], ["issue", "comment"])
                or a[:1] == ["api"]]

    def verbs(self):
        return [" ".join(a[:3]) for a in self.mutations()]

    def clear_log(self):
        (self.fake / "gh.log").unlink(missing_ok=True)

    def comment(self, issue):
        p = self.fake / f"comment-{issue}"
        return p.read_text() if p.exists() else None

    def closed_sessions(self):
        p = self.fake / "ctl.log"
        return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []

    # AC-4
    def test_close_dry_run_feature_lines(self):
        self.write_state()
        before = (self.dir / "state.json").read_text()
        lines, _ = self.dry_run()
        self.assertEqual(lines, [
            "gh pr close 6 -R o/r",
            'gh issue close 12 -R o/r --reason "not planned"',
            'gh issue close 13 -R o/r --reason "not planned"',
            'gh issue close 10 -R o/r --reason "not planned"',
            "gh issue comment 10 -R o/r",
            "stop session S2",
            "stop session S0",
            "state: tasks 2,3 -> closed, feature -> closed",
        ])
        self.assertEqual(self.mutations(), [])
        self.assertEqual(self.closed_sessions(), [])
        self.assertEqual((self.dir / "state.json").read_text(), before)

    def test_close_dry_run_task_only(self):
        self.write_state()
        lines, _ = self.dry_run("--task", "2", "--delete-branch")
        self.assertEqual(lines, [
            "gh pr close 6 -R o/r",
            "delete branch feature/x/2 (remote)",
            'gh issue close 12 -R o/r --reason "not planned"',
            "gh issue comment 12 -R o/r",
            "stop session S2",
            "state: tasks 2 -> closed",
        ])
        self.assertEqual(self.mutations(), [])

    def test_close_dry_run_outside_agterm(self):
        self.write_state()
        lines, _ = self.dry_run(agterm=False)
        self.assertIn("skip sessions: not in agterm", lines)
        self.assertEqual([l for l in lines if l.startswith("stop session")], [])

    def test_close_rejects_bad_fields(self):
        cases = [("pr", "1 -R x"), ("issue", -3), ("branch", "-x"), ("github_repo", "--foo"), ("session", "-S")]
        for field, value in cases:
            with self.subTest(field=field):
                self.clear_log()
                tasks = self.tasks()
                if field == "github_repo":
                    self.write_state(tasks, github_repo=value)
                else:
                    tasks[3][field] = value  # the last task: nothing may run before it is checked
                    self.write_state(tasks)
                r = self.run_state("close", "--delete-branch", "--dry-run")
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertIn(f"{field} invalid", r.stderr)
                self.assertEqual(self.gh_log(), [])

    # AC-5
    def test_close_runs_actions_in_order(self):
        self.write_state()
        r = self.close(reason="no longer needed")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout.splitlines()[-1], "ok")
        self.assertEqual(self.verbs(), ["pr close 6", "issue close 12", "issue close 13", "issue close 10",
                                        "issue comment 10"])
        muts = self.mutations()
        self.assertEqual(muts[0], ["pr", "close", "6", "-R", "o/r"])
        self.assertEqual(muts[1], ["issue", "close", "12", "-R", "o/r", "--reason", "not planned"])
        self.assertEqual(muts[4][muts[4].index("--body-file") + 1], "-")
        self.assertNotIn("no longer needed", muts[4])
        self.assertEqual(self.comment(10), "no longer needed")
        st = self.state()
        self.assertEqual([st["tasks"][n]["stage"] for n in "123"], ["merged", "closed", "closed"])
        self.assertNotEqual(st["tasks"]["2"]["updated"], OLD)
        self.assertEqual(st["stage"], "closed")
        self.assertEqual(st["close_reason"], "no longer needed")
        # sessions come last: state.json already says closed when each one is stopped
        self.assertEqual(self.closed_sessions(), [{"target": "S2", "stage": "closed"},
                                                  {"target": "S0", "stage": "closed"}])

    def test_close_default_reason(self):
        self.write_state()
        r = self.close()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.comment(10), "closed from the flowy board")
        self.assertEqual(self.state()["close_reason"], "closed from the flowy board")

    def test_close_gh_failure_keeps_stages(self):
        self.write_state()
        self.gh(fail={"issue close 13": "boom 13\nmore detail"})
        before = (self.dir / "state.json").read_text()
        r = self.close()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"\AFAILED gh issue close 13 .*: boom 13\n\Z")
        self.assertEqual(self.verbs(), ["pr close 6", "issue close 12", "issue close 13"])
        self.assertEqual((self.dir / "state.json").read_text(), before)
        self.assertEqual(self.closed_sessions(), [])

    def test_close_rerun_idempotent(self):
        self.write_state()
        self.gh(fail={"issue close 13": "boom 13"})
        self.assertEqual(self.close().returncode, 1)
        self.gh(pr={"6": "CLOSED"}, issue={"12": "CLOSED"})
        self.clear_log()
        r = self.close(reason="again")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.verbs(), ["issue close 13", "issue close 10", "issue comment 10"])
        self.assertIsNone(self.comment(12))
        st = self.state()
        self.assertEqual([st["tasks"][n]["stage"] for n in "23"], ["closed", "closed"])
        self.assertEqual(st["stage"], "closed")

    def test_close_expect_mismatch(self):
        self.write_state()
        _, old = self.dry_run()
        tasks = self.tasks()
        tasks[3]["pr"] = 7
        self.write_state(tasks)
        self.gh(pr={"7": "OPEN"})
        before = (self.dir / "state.json").read_text()
        r = self.run_state("close", "--expect", old)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("actions changed since dry-run", r.stderr)
        self.assertEqual(self.mutations(), [])
        self.assertEqual(self.closed_sessions(), [])
        self.assertEqual((self.dir / "state.json").read_text(), before)

    def test_close_skips_own_session(self):
        self.write_state()
        r = self.close(AGTERM_SESSION_ID="S0")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual([c["target"] for c in self.closed_sessions()], ["S2"])

    def test_close_comment_after_issue_close_once(self):
        with self.subTest("feature issue already closed: no comment"):
            self.write_state()
            self.gh(issue={"10": "CLOSED"})
            r = self.close(reason="why")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertNotIn("issue close 10", self.verbs())
            self.assertNotIn("issue comment 10", self.verbs())
            self.assertIsNone(self.comment(10))
        with self.subTest("task close: comment after the close"):
            self.clear_log()
            self.write_state()
            self.gh()
            r = self.close("--task", "2", reason="why")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(self.verbs(), ["pr close 6", "issue close 12", "issue comment 12"])
            self.assertEqual(self.comment(12), "why")

    def test_close_concurrent_sync(self):
        self.write_state()
        _, h = self.dry_run()
        self.clear_log()
        self.gh(sleep={"pr close 6": 2})
        p = subprocess.Popen([SCRIPT, str(self.dir), "close", "--expect", h], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True, env=self.env())
        self.addCleanup(p.kill)
        deadline = time.monotonic() + 15
        while json.loads((self.fake / "gh.json").read_text())["pr"]["6"] != "CLOSED":
            self.assertIsNone(p.poll(), "close exited before closing PR 6")
            self.assertLess(time.monotonic(), deadline, "close never closed PR 6")
            time.sleep(0.05)
        s = self.run_state("sync")  # gh runs lock-free, so sync gets in while pr close sleeps
        self.assertEqual(s.returncode, 0, s.stderr)
        self.assertIn("task 2: pr-review -> failed", s.stdout)
        out, err = p.communicate(timeout=30)
        self.assertEqual(p.returncode, 0, out + err)
        self.assertEqual(self.state()["tasks"]["2"]["stage"], "closed")

    def test_close_delete_branch_missing_ok(self):
        self.write_state()
        self.gh(fail={"api -X DELETE": "gh: Reference does not exist (HTTP 422)"})
        r = self.close("--task", "2", "--delete-branch")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("FAILED", r.stdout)
        self.assertIn(["api", "-X", "DELETE", "repos/o/r/git/refs/heads/feature/x/2"], self.mutations())
        self.assertIn("issue close 12", self.verbs())
        self.assertEqual(self.state()["tasks"]["2"]["stage"], "closed")

    def test_close_task_derives_release_ready(self):
        self.write_state({1: {"stage": "merged"}, 2: {"stage": "merged"}, 3: {"stage": "pr-review"}})
        r = self.close("--task", "3", reason="dropped")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        st = self.state()
        self.assertEqual(st["tasks"]["3"]["stage"], "closed")
        self.assertEqual(st["tasks"]["3"]["close_reason"], "dropped")
        self.assertEqual(st["stage"], "release-ready")


if __name__ == "__main__":
    unittest.main()
