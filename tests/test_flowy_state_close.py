"""bin/flowy-state close: dry-run, expect hash, GitHub actions, stages, sessions (subprocess, fake gh/agtermctl)."""
import hashlib
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests.fakes import FakeClock
from tests.helpers import BIN, register_workspace, write_exec
from tests.state_inproc import run_state as run_inproc
from tests.state_helper import play_coordinator, read_state, write_state

sys.path.insert(0, str(BIN))
import flowy_wake  # noqa: E402
from flowy_github import TokenError, token_env  # noqa: E402

SCRIPT = str(BIN / "flowy-state")
OLD = "2026-01-01T00:00:00"

# data-driven from gh.json: {"pr": {n: state}, "issue": {n: state}, "fail": {"<3 args>": stderr},
# "run": {"<3 args>": argv run after the close, its stdout kept in run.out}}
FAKE_GH = """#!/usr/bin/env python3
import json, os, subprocess, sys
d = os.environ["FAKE_DIR"]
args = sys.argv[1:]
with open(os.path.join(d, "gh.log"), "a") as f:
    f.write(json.dumps(args) + "\\n")
with open(os.path.join(d, "tokens.log"), "a") as f:
    f.write(os.environ.get("GH_TOKEN", "") + "\\n")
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
    print(json.dumps({"state": state, "mergedAt": "2026-02-01T00:00:00Z" if state == "MERGED" else None,
                      "headRefOid": cfg.get("head", "")}))
elif args[:2] in (["pr", "close"], ["issue", "close"]):
    cfg.setdefault(args[0], {})[args[2]] = "CLOSED"
    with open(path + ".tmp", "w") as f:
        json.dump(cfg, f)
    os.replace(path + ".tmp", path)
    if key in cfg.get("run", {}):
        with open(os.path.join(d, "run.out"), "w") as f:
            subprocess.run(cfg["run"][key], stdout=f, check=True, timeout=8)
elif args[:2] != ["issue", "comment"] and args[:3] != ["api", "-X", "DELETE"]:
    sys.exit(1)
"""

# logs every `session close` with the feature stage found in state.json at that moment; windows.json
# ({window: sessions}) splits the sessions by window, fail-close.json lists targets whose close fails
FAKE_AGTERMCTL = """#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE_DIR"]

def load(name, default):
    p = os.path.join(d, name)
    return json.load(open(p)) if os.path.exists(p) else default

def arg(name):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else None

windows = load("windows.json", {})
if sys.argv[1:3] == ["window", "list"]:
    print(json.dumps({"result": {"windows": [{"id": w, "open": True} for w in windows]}}))
elif sys.argv[1] == "tree":
    items = windows[arg("--window")] if windows else load("sessions.json", [])
    items = [i if isinstance(i, dict) else {"id": i} for i in items]
    print(json.dumps({"result": {"tree": {"workspaces": [{"sessions": items}]}}}))
elif sys.argv[1:3] == ["session", "close"]:
    target = arg("--target")
    if target in load("fail-close.json", []):
        print("no such session", file=sys.stderr)
        sys.exit(1)
    st = json.load(open(os.environ["FAKE_STATE"]))
    entry = {"target": target, "stage": st["stage"]}
    if arg("--window"):
        entry["window"] = arg("--window")
    with open(os.path.join(d, "ctl.log"), "a") as f:
        f.write(json.dumps(entry) + "\\n")
else:
    sys.exit(1)
"""

# `flowy ws <key>` of the workspace FLOWY_WS names, answered from ws.json ({workspace: {key: value}});
# a missing key fails like bin/flowy does
FAKE_FLOWY = """#!/usr/bin/env python3
import json, os, sys, time
d, name = os.environ["FAKE_DIR"], os.environ.get("FLOWY_WS", "")
if os.path.exists(os.path.join(d, "flowy-hang")):
    time.sleep(20)
p = os.path.join(d, "ws.json")
val = (json.load(open(p)) if os.path.exists(p) else {}).get(name, {}).get(sys.argv[-1])
if not val:
    print(f"flowy: {sys.argv[-1]} not set in {name}/flowy.yaml", file=sys.stderr)
    sys.exit(2)
print(val)
"""


class CloseHelpers:
    """The fixture and the helpers of the close tests (a mixin: the test classes below add unittest.TestCase)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        home = mock.patch.dict(os.environ, {"HOME": tempfile.mkdtemp(prefix="flowy-home-")})  # one device for the fixture and the engine
        home.start()
        self.addCleanup(home.stop)
        root = pathlib.Path(self._tmp.name)
        self.dir = root / "feature"
        self.dir.mkdir()
        self.fake = root / "fake"
        self.fake.mkdir()
        for name, body in (("gh", FAKE_GH), ("agtermctl", FAKE_AGTERMCTL), ("flowy", FAKE_FLOWY)):
            p = self.fake / name
            write_exec(p, body)
        self.gh()
        self.sessions(["S0", "S2"])

    real = False  # a test that needs the child process and the fake scripts sets this

    # helpers
    def gh(self, pr=None, issue=None, fail=None, run=None):
        cfg = {"pr": {"5": "MERGED", "6": "OPEN", **(pr or {})},
               "issue": {"10": "OPEN", "11": "CLOSED", "12": "OPEN", "13": "OPEN", **(issue or {})},
               "fail": fail or {}, "run": run or {}}
        (self.fake / "gh.json").write_text(json.dumps(cfg))

    def sessions(self, ids):
        (self.fake / "sessions.json").write_text(json.dumps(ids))

    def workspace(self, **ws):
        """Move the feature folder into a workspace whose `flowy ws <key>` answers are `ws`; the caller's
        own workspace (`other`) answers differently."""
        wsdir = self.dir.parent / "ws"
        self.dir = wsdir / "features" / "demo"
        self.dir.mkdir(parents=True)
        (wsdir / "flowy.yaml").write_text("name: ws\nengine: model\n")
        self.wsroot = wsdir.parent / "wsroot"  # the registry: workspaces/ws -> wsdir (ADR 0071)
        self.wsroot.mkdir()
        register_workspace(self, wsdir, root=self.wsroot)
        own = {k.replace("_", ".", 1): v for k, v in ws.items()}
        other = {"github.repo": "other/repo", "github.token_cmd": "echo other-token"}
        (self.fake / "ws.json").write_text(json.dumps({"ws": own, "other": other}))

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
        write_state(self.dir, st)

    def state(self):
        return read_state(self.dir)

    def env(self, agterm=True, **extra):
        e = dict(os.environ)
        for k in ("AGTERM_ENABLED", "AGTERM_SOCKET", "AGTERM_SESSION_ID", "FLOWY_GH_TIMEOUT"):
            e.pop(k, None)
        e["PATH"] = f"{self.fake}{os.pathsep}{e['PATH']}"
        e["FAKE_DIR"] = str(self.fake)
        e["FAKE_STATE"] = str(self.dir / "state.json")
        e["FLOWY_STATE_LOCK_TIMEOUT"] = "5"
        e["FLOWY_WS"] = "other"  # close must use the feature's workspace, not the caller's
        if agterm:
            e["AGTERM_ENABLED"] = "1"
        e.update(extra)
        return e

    def tools(self, env):
        """gh, agtermctl, flowy and the token command as the fake scripts above answer them, in process."""
        fake = self.fake

        def done(argv, rc=0, out="", err=""):
            return subprocess.CompletedProcess(argv, rc, out, err)

        def load(name, default):
            p = fake / name
            return json.loads(p.read_text()) if p.exists() else default

        def gh(argv, kw):
            args = argv[1:]
            with open(fake / "gh.log", "a") as f:
                f.write(json.dumps(args) + "\n")
            with open(fake / "tokens.log", "a") as f:
                f.write((kw.get("env") or {}).get("GH_TOKEN", "") + "\n")
            path = fake / "gh.json"
            cfg = json.loads(path.read_text())
            key = " ".join(args[:3])
            if args[:2] == ["issue", "comment"]:
                with open(fake / ("comment-" + args[2]), "a") as f:
                    f.write(kw.get("input") or "")
            if key in cfg.get("fail", {}):
                return done(argv, 1, "", cfg["fail"][key] + "\n")
            if args[:2] in (["pr", "view"], ["issue", "view"]):
                state = cfg.get(args[0], {}).get(args[2])
                if state is None:
                    return done(argv, 1, "", "not found\n")
                return done(argv, 0, json.dumps({"state": state, "mergedAt": "2026-02-01T00:00:00Z" if state == "MERGED" else None,
                                                 "headRefOid": cfg.get("head", "")}) + "\n")
            if args[:2] in (["pr", "close"], ["issue", "close"]):
                assert key not in cfg.get("run", {}), "gh run hooks need the real fake gh (run_state_real)"
                cfg.setdefault(args[0], {})[args[2]] = "CLOSED"
                path.write_text(json.dumps(cfg))
                return done(argv)
            if args[:2] != ["issue", "comment"] and args[:3] != ["api", "-X", "DELETE"]:
                return done(argv, 1)
            return done(argv)

        def agtermctl(argv, kw):
            def arg(name):
                return argv[argv.index(name) + 1] if name in argv else None
            windows = load("windows.json", {})
            if argv[1:3] == ["window", "list"]:
                return done(argv, 0, json.dumps({"result": {"windows": [{"id": w, "open": True} for w in windows]}}) + "\n")
            if argv[1] == "tree":
                items = windows[arg("--window")] if windows else load("sessions.json", [])
                items = [i if isinstance(i, dict) else {"id": i} for i in items]
                return done(argv, 0, json.dumps({"result": {"tree": {"workspaces": [{"sessions": items}]}}}) + "\n")
            if argv[1:3] == ["session", "close"]:
                target = arg("--target")
                if target in load("fail-close.json", []):
                    return done(argv, 1, "", "no such session\n")
                entry = {"target": target, "stage": read_state(self.dir)["stage"]}
                if arg("--window"):
                    entry["window"] = arg("--window")
                with open(fake / "ctl.log", "a") as f:
                    f.write(json.dumps(entry) + "\n")
                return done(argv)
            return done(argv, 1)

        def flowy(argv, kw):
            assert not (fake / "flowy-hang").exists(), "the hang needs the real fake flowy (run_state_real)"
            name = (kw.get("env") or {}).get("FLOWY_WS", "")
            val = load("ws.json", {}).get(name, {}).get(argv[-1])
            if not val:
                return done(argv, 2, "", f"flowy: {argv[-1]} not set in {name}/flowy.yaml\n")
            return done(argv, 0, val + "\n")

        def shell(command, kw):
            assert command.startswith("echo "), f"unscripted token command: {command}"
            return done(command, 0, command[5:] + "\n")
        return {"gh": gh, "agtermctl": agtermctl, "flowy": flowy, "shell": shell}

    def run_state(self, *args, **env):
        """flowy-state in this process; `run_state_real` runs the script with the fake tools on PATH."""
        if self.real:
            return self.run_state_real(*args, **env)
        e = self.env(**env)
        return run_inproc(self.dir, *args, env=e, tools=self.tools(e), clock=FakeClock())

    def run_state_real(self, *args, **env):
        script = SCRIPT
        wsroot = getattr(self, "wsroot", None)
        if wsroot is not None:  # the script reads workspaces/ next to its bin/: a copy whose workspaces/ is the registry
            home = wsroot.parent / "engine"
            if not home.exists():
                shutil.copytree(BIN, home / "bin", ignore=shutil.ignore_patterns("__pycache__"))
                (home / "workspaces").symlink_to(wsroot)
            script = str(home / "bin" / "flowy-state")
        return subprocess.run([script, str(self.dir), *args], capture_output=True, text=True,
                              env=self.env(**env), timeout=30)

    def dry_run(self, *args, **env):
        """The action lines and the expect hash of `close ... --dry-run`."""
        r = self.run_state("close", *args, "--dry-run", **env)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        m = re.fullmatch(r"expect ([0-9a-f]{64})", lines[-1] if lines else "")
        self.assertIsNotNone(m, r.stdout)
        self.assertEqual(m.group(1), hashlib.sha256("\n".join(lines[:-1]).encode()).hexdigest())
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



class CloseTest(CloseHelpers, unittest.TestCase):
    # AC-4
    def test_close_dry_run_feature_lines(self):
        self.write_state()
        before = (self.dir / "state.json").read_text()  # raw-state-ok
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
        self.assertEqual((self.dir / "state.json").read_text(), before)  # raw-state-ok

    def test_feature_close_closes_open_feature_pr(self):
        self.write_state(pr=7)
        self.gh(pr={"7": "OPEN"})
        lines, _ = self.dry_run()
        self.assertIn("gh pr close 7 -R o/r", lines)
        r = self.close()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(["pr", "close", "7", "-R", "o/r"], self.gh_log())

        self.write_state(pr=7)
        self.gh(pr={"7": "MERGED"})
        lines, _ = self.dry_run()
        self.assertNotIn("gh pr close 7 -R o/r", lines)

    def test_feature_close_delete_branch_deletes_epic(self):
        self.write_state(pr=7, branch="epic/f")
        self.gh(pr={"7": "OPEN"})
        epic = "delete branch epic/f (remote o/r)"
        lines, _ = self.dry_run("--delete-branch")
        self.assertIn(epic, lines)
        self.assertLess(lines.index("gh pr close 7 -R o/r"), lines.index(epic))
        plain, _ = self.dry_run()
        self.assertNotIn(epic, plain)

    def test_task_close_ignores_feature_pr(self):
        self.write_state(pr=7, branch="epic/f")
        self.gh(pr={"7": "OPEN"})
        lines, _ = self.dry_run("--task", "1", "--delete-branch")
        self.assertFalse([l for l in lines if "epic/f" in l or "pr close 7" in l], lines)
        self.assertNotIn("7", [c[2] for c in self.gh_log() if c[:1] == ["pr"]])

    def test_close_dry_run_task_only(self):
        self.write_state()
        lines, _ = self.dry_run("--task", "2", "--delete-branch")
        self.assertEqual(lines, [
            "gh pr close 6 -R o/r",
            "delete branch feature/x/2 (remote o/r)",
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
        before = (self.dir / "state.json").read_text()  # raw-state-ok
        r = self.close()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"\AFAILED gh issue close 13 .*: boom 13\n\Z")
        self.assertEqual(self.verbs(), ["pr close 6", "issue close 12", "issue close 13"])
        self.assertEqual((self.dir / "state.json").read_text(), before)  # raw-state-ok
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
        before = (self.dir / "state.json").read_text()  # raw-state-ok
        r = self.run_state("close", "--expect", old)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("actions changed since dry-run", r.stderr)
        self.assertEqual(self.mutations(), [])
        self.assertEqual(self.closed_sessions(), [])
        self.assertEqual((self.dir / "state.json").read_text(), before)  # raw-state-ok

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
        self.real = True
        self.write_state()
        _, h = self.dry_run()
        # the fake gh runs sync itself while close is inside `pr close`, i.e. without the lock
        self.gh(run={"pr close 6": [SCRIPT, str(self.dir), "sync"]})
        r = self.run_state("close", "--expect", h)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("task 2: pr-review -> failed", (self.fake / "run.out").read_text())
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

    def test_close_without_github_repo_uses_workspace(self):
        self.workspace(github_repo="w/s")
        self.write_state(github_repo=None)
        before = (self.dir / "state.json").read_text()  # raw-state-ok
        lines, _ = self.dry_run()
        self.assertEqual(lines[0], "gh pr close 6 -R w/s")
        self.assertEqual((self.dir / "state.json").read_text(), before)  # raw-state-ok
        r = self.close()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(["pr", "close", "6", "-R", "w/s"], self.mutations())

    def test_close_without_repo_needs_one_only_for_actions(self):
        planned = {1: {"stage": "todo", "branch": "feature/x/1"}, 2: {"stage": "todo", "branch": "-x"}}
        self.write_state(planned, github_repo=None, issue=None)
        lines, _ = self.dry_run(agterm=False)
        self.assertEqual(lines, ["skip sessions: not in agterm", "state: tasks 1,2 -> closed, feature -> closed"])
        r = self.run_state("close", "--task", "1", "--delete-branch", "--dry-run")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("github_repo invalid", r.stderr)
        self.assertEqual(self.gh_log(), [])

    def test_close_uses_workspace_token(self):
        self.workspace(github_token_cmd="echo sekret-token")
        self.write_state()
        r = self.close()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        tokens = (self.fake / "tokens.log").read_text().splitlines()
        self.assertEqual(set(tokens), {"sekret-token"})
        self.assertEqual(len(tokens), len(self.gh_log()))
        self.assertNotIn("sekret-token", r.stdout + r.stderr)

    def test_release_uses_workspace_token(self):
        self.real = True
        self.workspace(github_token_cmd="echo sekret-token")
        self.write_state({1: {"stage": "merged"}}, stage="release-ready", branch="epic/demo", pr=7)
        self.gh(pr={"7": "MERGED"})
        self.origin_with_branch("epic/demo")
        r = self.run_state("release")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((self.fake / "tokens.log").read_text().splitlines(), ["sekret-token"])

    def origin_with_branch(self, branch):
        """self.dir as a checkout whose origin has `branch` at the merged PR's head."""
        origin = self.dir.parent / "origin.git"
        env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)

        def git(cwd, *args):
            return subprocess.run(["git", "-C", str(cwd), *args], env=env, check=True, capture_output=True,
                                  text=True, timeout=30).stdout.strip()

        git(self.dir.parent, "init", "-q", "--bare", str(origin))
        git(self.dir, "init", "-q", "-b", "main")
        git(self.dir, "-c", "user.name=t", "-c", "user.email=t@e.x", "commit", "-q", "--allow-empty", "-m", "i")
        git(self.dir, "remote", "add", "origin", str(origin))
        git(self.dir, "push", "-q", "origin", f"HEAD:refs/heads/{branch}")
        cfg = json.loads((self.fake / "gh.json").read_text())
        cfg["head"] = git(self.dir, "rev-parse", "HEAD")
        (self.fake / "gh.json").write_text(json.dumps(cfg))

    def test_close_token_cmd_failure(self):
        self.real = True
        self.workspace(github_token_cmd="exit 3")
        self.write_state()
        r = self.run_state("close", "--dry-run")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("github.token_cmd failed", r.stderr)
        self.assertEqual(self.gh_log(), [])

    def test_close_merged_task_keeps_pr(self):
        for stage in ("merged", "released"):
            with self.subTest(stage=stage):
                tasks = self.tasks()
                tasks[2]["stage"] = stage
                self.write_state(tasks)
                lines, _ = self.dry_run("--task", "2")
                self.assertNotIn("gh pr close 6 -R o/r", lines)
                self.assertIn('gh issue close 12 -R o/r --reason "not planned"', lines)

    def test_close_refuses_unsynced_merged_pr(self):
        self.write_state()
        self.gh(pr={"6": "MERGED"})
        before = (self.dir / "state.json").read_text()  # raw-state-ok
        for args in (["--dry-run"], ["--task", "2", "--dry-run"]):
            with self.subTest(args=args):
                r = self.run_state("close", *args)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("task 2: PR #6 is merged, run sync, or flowy-state "
                              f"{self.dir.resolve()} task 2 stage=merged", r.stderr)
                self.assertEqual(self.mutations(), [])
                self.assertEqual((self.dir / "state.json").read_text(), before)  # raw-state-ok

    def test_close_pr_merged_after_dry_run(self):
        self.write_state()
        _, h = self.dry_run()
        self.gh(pr={"6": "MERGED"})
        before = (self.dir / "state.json").read_text()  # raw-state-ok
        r = self.run_state("close", "--expect", h)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("actions changed since dry-run", r.stderr)
        self.assertEqual(self.mutations(), [])
        self.assertEqual(self.closed_sessions(), [])
        self.assertEqual((self.dir / "state.json").read_text(), before)  # raw-state-ok

    def test_close_repo_change_after_dry_run(self):
        self.workspace(github_repo="w/s")
        self.write_state({1: {"stage": "todo", "branch": "feature/x/1"}}, github_repo=None, issue=None)
        _, h = self.dry_run("--task", "1", "--delete-branch")
        (self.fake / "ws.json").write_text(json.dumps({"ws": {"github.repo": "w/other"}}))
        r = self.run_state("close", "--task", "1", "--delete-branch", "--expect", h)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(self.mutations(), [])

    def test_close_closed_task_again_with_merged_pr(self):
        self.write_state()
        for attempt in (1, 2):
            with self.subTest(attempt=attempt):
                r = self.close("--task", "1")
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual(self.state()["tasks"]["1"]["stage"], "closed")

    def test_close_skipped_pr_needs_no_repo(self):
        for stage in ("merged", "released"):
            with self.subTest(stage=stage):
                self.write_state({1: {"stage": stage, "pr": 5}}, github_repo=None, issue=None)
                lines, _ = self.dry_run("--task", "1", agterm=False)
                self.assertEqual(lines, ["skip sessions: not in agterm", "state: tasks 1 -> closed"])
                self.assertEqual(self.gh_log(), [])

    def test_close_workspace_lookup_failure(self):
        self.real = True
        self.workspace()
        self.write_state()
        # what bin/flowy does on an unreadable or invalid flowy.yaml: yq's error, exit 1
        write_exec(self.fake / "flowy", "#!/bin/sh\necho 'Error: bad file' >&2\nexit 1\n")
        r = self.run_state("close", "--dry-run")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("Error: bad file", r.stderr)
        self.assertEqual(self.gh_log(), [])

    def test_close_token_cmd_timeout(self):
        self.real = True
        self.workspace(github_token_cmd="sleep 20; echo late")
        self.write_state()
        r = self.run_state("close", "--dry-run", FLOWY_GH_TIMEOUT="1")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("github.token_cmd timed out", r.stderr)
        self.assertEqual(self.gh_log(), [])

    def test_close_workspace_lookup_timeout(self):
        self.real = True
        self.workspace()
        self.write_state()
        (self.fake / "flowy-hang").write_text("")
        r = self.run_state("close", "--dry-run", FLOWY_GH_TIMEOUT="1")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("timed out", r.stderr)
        self.assertEqual(self.gh_log(), [])

    def test_close_keeps_session_shared_while_running(self):
        self.real = True
        cases = (("orchestrator", ["--task", "2"], ["orchestrator", "S2"], []),
                 ("open task", ["--task", "2"], ["task", "3", "session=s2"], []),
                 ("task added during a feature close", [], ["task", "4", "session=S2"], ["S0"]))
        for label, args, write, stopped in cases:
            with self.subTest(label):
                (self.fake / "ctl.log").unlink(missing_ok=True)
                self.write_state()
                self.gh()
                _, h = self.dry_run(*args)
                self.gh(run={"issue close 12": [SCRIPT, str(self.dir), *write]})
                r = self.run_state("close", *args, "--expect", h)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertEqual([c["target"] for c in self.closed_sessions()], stopped)

    def test_close_task_keeps_shared_session(self):
        for label, other in (("orchestrator", {"orchestrator": {"session": "s2"}}), ("open task", {})):
            with self.subTest(label):
                tasks = self.tasks()
                if label == "open task":
                    tasks[3]["session"] = "S2"
                self.write_state(tasks, **other)
                lines, _ = self.dry_run("--task", "2")
                self.assertEqual([l for l in lines if l.startswith("stop session")], [])
        with self.subTest("shared with a finished task only"):
            tasks = self.tasks()
            tasks[1]["session"] = "S2"
            self.write_state(tasks)
            lines, _ = self.dry_run("--task", "2")
            self.assertIn("stop session S2", lines)

    def test_close_stops_by_agterm_id_and_window(self):
        (self.fake / "windows.json").write_text(json.dumps(
            {"W1": ["S0"], "W2": [{"id": "REAL2", "foreground": ["claude", "--resume", "conv-2"]}]}))
        tasks = self.tasks()
        tasks[2]["session"] = "conv-2"
        self.write_state(tasks)
        lines, _ = self.dry_run()
        self.assertEqual([l for l in lines if l.startswith("stop session")],
                         ["stop session REAL2", "stop session S0"])
        r = self.close()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.closed_sessions(), [{"target": "REAL2", "stage": "closed", "window": "W2"},
                                                  {"target": "S0", "stage": "closed", "window": "W1"}])

    def test_close_dead_session_not_listed(self):
        self.sessions(["S0"])
        self.write_state()
        lines, _ = self.dry_run()
        self.assertEqual([l for l in lines if l.startswith("stop session")], ["stop session S0"])

    def test_close_failed_session_close_warns(self):
        (self.fake / "fail-close.json").write_text(json.dumps(["S2"]))
        self.write_state()
        r = self.close()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("WARN stop session S2: no such session", r.stdout)
        self.assertNotIn("FAILED", r.stdout)
        self.assertEqual([c["target"] for c in self.closed_sessions()], ["S0"])

    def test_close_failed_comment(self):
        self.write_state()
        self.gh(fail={"issue comment 10": "boom"})
        before = (self.dir / "state.json").read_text()  # raw-state-ok
        r = self.close()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("FAILED gh issue comment 10 -R o/r: boom", r.stdout)
        self.assertEqual((self.dir / "state.json").read_text(), before)  # raw-state-ok
        self.assertEqual(self.closed_sessions(), [])

    def test_close_delete_branch_real_error(self):
        self.write_state()
        self.gh(fail={"api -X DELETE": "gh: Resource not accessible (HTTP 403)"})
        before = (self.dir / "state.json").read_text()  # raw-state-ok
        r = self.close("--task", "2", "--delete-branch")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("FAILED delete branch feature/x/2 (remote o/r): gh: Resource not accessible", r.stdout)
        self.assertEqual((self.dir / "state.json").read_text(), before)  # raw-state-ok


@unittest.skipUnless(shutil.which("yq"), "yq not installed")
class TokenEnvTest(unittest.TestCase):
    """token_env against the real bin/flowy, copied into a temp home with its own workspaces."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        home = pathlib.Path(tmp.name)
        (home / "bin").mkdir()
        shutil.rmtree(home / "bin")  # the whole engine bin/: flowy reads the registry through flowy_config.py
        shutil.copytree(BIN, home / "bin", ignore=shutil.ignore_patterns("__pycache__"))
        (home / "workspaces" / "ws").mkdir(parents=True)
        self.yaml = home / "workspaces" / "ws" / "flowy.yaml"
        patch = mock.patch.dict(os.environ, {"PATH": f"{home / 'bin'}{os.pathsep}{os.environ['PATH']}"})
        patch.start()
        self.addCleanup(patch.stop)
        os.environ.pop("GH_TOKEN", None)

    def test_token_cmd_absent_ok_missing_workspace_raises(self):
        self.yaml.write_text("repo: /nowhere\n")
        self.assertNotIn("GH_TOKEN", token_env("ws"))
        self.assertNotIn("GH_TOKEN", token_env(""))
        with self.assertRaisesRegex(TokenError, "no workspace missing"):
            token_env("missing")

    def test_token_cmd_set(self):
        self.yaml.write_text("repo: /nowhere\ngithub:\n  token_cmd: echo tok\n")
        self.assertEqual(token_env("ws")["GH_TOKEN"], "tok")

    def test_invalid_yaml_raises(self):
        self.yaml.write_text("repo: [unclosed\n")
        with self.assertRaises(TokenError):
            token_env("ws")


if __name__ == "__main__":
    unittest.main()


COORDINATOR = {"seen": [], "outbox": [], "timers": [], "seq": 0, "cap": 2,
               "config": {"timeout": 30, "max_actions": 60, "checks": ["unit"], "reviewers": ["a"]}}


class CoordinatorCloseTest(CloseHelpers, unittest.TestCase):
    """A coordinator feature: the caller does the outward actions, state.json changes only through inputs."""

    def setUp(self):
        super().setUp()
        self.inputs = []  # (op, number of gh mutations so far, data) of each input the fake coordinator took
        self.last = None  # the bytes of state.json after the last input: the caller must never change them
        patch = mock.patch.object(flowy_wake, "start", side_effect=self.coordinate)
        patch.start()
        self.addCleanup(patch.stop)

    def raw(self):
        return (self.dir / "state.json").read_bytes()  # raw-state-ok

    def coordinate(self, fdir):
        self.assertEqual(self.raw(), self.last, "the caller wrote state.json")
        for event in play_coordinator(fdir):
            self.inputs.append((event["data"]["op"], len(self.mutations()), event["data"]))
        self.last = self.raw()

    def feature(self, tasks=None, **fields):
        fields.setdefault("feature", self.dir.name)  # the coordinator rejects an input of another feature
        self.write_state(tasks, engine="coordinator", coordinator=dict(COORDINATOR), requests=[], **fields)
        self.gh()
        self.last = self.raw()
        self.inputs.clear()
        self.clear_log()

    def ops(self):
        return [op for op, _, _ in self.inputs]

    def test_feature_and_task_close_send_hold_then_record_and_write_no_state(self):
        with self.subTest("feature"):
            self.feature()
            r = self.close(reason="r")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(r.stdout.splitlines()[-1], "ok")
            self.assertEqual(self.verbs(), ["pr close 6", "issue close 12", "issue close 13", "issue close 10",
                                            "issue comment 10"])
            self.assertEqual(self.ops(), ["close-hold", "close"])
            self.assertEqual([n for _, n, _ in self.inputs], [0, 5])  # hold before the first call, record after the last
            hold, record = self.inputs[0][2], self.inputs[1][2]
            self.assertEqual((hold["tasks"], hold["feature"]), (["2", "3"], True))
            self.assertEqual((record["tasks"], record["feature"], record["reason"]), (["2", "3"], True, "r"))
            st = self.state()
            self.assertEqual([st["tasks"][n]["stage"] for n in "123"], ["merged", "closed", "closed"])
            self.assertEqual((st["stage"], st["close_reason"]), ("closed", "r"))
            self.assertNotIn("closing", st["coordinator"])
            self.assertEqual(self.closed_sessions(), [{"target": "S2", "stage": "closed"},
                                                      {"target": "S0", "stage": "closed"}])
            self.assertEqual(self.raw(), self.last)
        with self.subTest("task"):
            (self.fake / "ctl.log").unlink(missing_ok=True)
            self.feature()
            r = self.close("--task", "2", reason="r")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(r.stdout.splitlines()[-1], "ok")
            self.assertEqual(self.verbs(), ["pr close 6", "issue close 12", "issue comment 12"])
            self.assertEqual(self.ops(), ["close-hold", "close"])
            self.assertEqual([n for _, n, _ in self.inputs], [0, 3])
            self.assertEqual((self.inputs[0][2]["tasks"], self.inputs[0][2]["feature"]), (["2"], False))
            self.assertEqual((self.inputs[1][2]["task"], self.inputs[1][2]["reason"]), ("2", "r"))
            st = self.state()
            self.assertEqual([st["tasks"][n]["stage"] for n in "123"], ["merged", "closed", "implementation"])
            self.assertEqual(st["tasks"]["2"]["close_reason"], "r")
            self.assertEqual(st["stage"], "in-progress")
            self.assertEqual(self.closed_sessions(), [{"target": "S2", "stage": "in-progress"}])
            self.assertEqual(self.raw(), self.last)
        with self.subTest("every task merged"):
            self.feature({1: {"stage": "merged", "pr": 5, "issue": 11, "branch": "feature/x/1"}})
            r = self.close(reason="r")
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(self.ops(), ["close-hold", "close"])
            self.assertEqual([d["tasks"] for _, _, d in self.inputs], [[], []])
            st = self.state()
            self.assertEqual((st["stage"], st["tasks"]["1"]["stage"]), ("closed", "merged"))
        with self.subTest("a merged PR is refused"):
            tasks = self.tasks()
            tasks[1]["stage"] = "pr-review"  # PR 5 is MERGED on GitHub
            self.feature(tasks)
            self.gh()
            for args, code in ((["--dry-run"], 1), (["--expect", "0" * 64], 3)):
                r = self.run_state("close", "--task", "1", *args)
                self.assertEqual(r.returncode, code, r.stdout + r.stderr)
                if code == 1:
                    self.assertIn("PR #5 is merged, run sync", r.stderr)
                self.assertEqual((self.mutations(), self.inputs, self.raw()), ([], [], self.last))
                self.assertFalse((self.dir / "inbox").is_dir() and list((self.dir / "inbox").iterdir()))
        with self.subTest("a wrong hash"):
            self.feature()
            r = self.run_state("close", "--expect", "0" * 64)
            self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
            self.assertIn("actions changed since dry-run", r.stderr)
            self.assertEqual((self.mutations(), self.inputs, self.raw()), ([], [], self.last))
            self.assertFalse((self.dir / "inbox").is_dir() and list((self.dir / "inbox").iterdir()))

    def test_a_failed_gh_call_releases_the_hold_and_a_rerun_finishes(self):
        self.feature()
        self.gh(fail={"issue close 13": "boom 13"})
        r = self.close()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stdout, r"\AFAILED gh issue close 13 .*: boom 13\n\Z")
        self.assertEqual(self.verbs(), ["pr close 6", "issue close 12", "issue close 13"])
        self.assertEqual(self.ops(), ["close-hold", "close-release"])
        self.assertIn("issue close 13", self.inputs[1][2]["reason"])
        self.assertEqual(self.closed_sessions(), [])
        st = self.state()
        self.assertNotIn("closing", st["coordinator"])
        self.assertEqual([st["tasks"][n]["stage"] for n in "23"], ["pr-review", "implementation"])
        self.assertEqual(self.raw(), self.last)
        self.gh(pr={"6": "CLOSED"}, issue={"12": "CLOSED"})
        self.clear_log()
        self.inputs.clear()
        r = self.close(reason="again")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.verbs(), ["issue close 13", "issue close 10", "issue comment 10"])
        self.assertEqual(self.ops(), ["close-hold", "close"])
        st = self.state()
        self.assertEqual(([st["tasks"][n]["stage"] for n in "23"], st["stage"]), (["closed", "closed"], "closed"))
        self.assertNotIn("closing", st["coordinator"])

    def test_the_close_task_answer_of_a_stop_need_closes_through_close(self):
        need = {"id": "stop-3-a1", "text": "task 3 blocked: red repeats", "task": "3", "since": OLD, "reply": "board",
                "options": ["retry", "close task 3", "leave it"]}
        tasks = {3: {"stage": "blocked", "issue": 13, "attempt": 1}}
        self.feature(tasks, needs=[dict(need)])
        r = self.run_state("answer", "stop-3-a1", "--", "close task 3")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "ok"), r.stderr)
        self.assertEqual(self.verbs(), ["issue close 13", "issue comment 13"])
        self.assertEqual(self.ops(), ["close-hold", "close"])
        self.assertEqual(self.inputs[0][2].get("need"), "stop-3-a1")
        self.assertEqual([d["tasks"] for _, _, d in self.inputs], [["3"], ["3"]])
        st = self.state()
        self.assertEqual(st["tasks"]["3"]["stage"], "closed")
        self.assertEqual([n["id"] for n in st["needs"]], [])
        self.assertEqual(self.raw(), self.last)
        self.feature(tasks, needs=[dict(need)])
        r = self.run_state("answer", "stop-3-a1", "--", "leave it")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "leave it"), r.stderr)
        self.assertEqual((self.ops(), self.gh_log()), (["answer"], []))

    def test_the_close_task_answer_of_a_dep_need_closes_through_close(self):
        need = {"id": "dep-3", "text": "task 3 depends on closed task 1", "task": "3", "since": OLD, "reply": "board"}
        tasks = {1: {"stage": "closed"}, 3: {"stage": "todo", "issue": 13, "depends": [1]}}
        self.feature(tasks, needs=[dict(need)])
        r = self.run_state("answer", "dep-3", "--", "close task 3")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "ok"), r.stderr)
        self.assertEqual(self.verbs(), ["issue close 13", "issue comment 13"])
        self.assertEqual(self.comment(13), "closed from the flowy board")
        self.assertEqual(self.ops(), ["close-hold", "close"])
        self.assertEqual([d["tasks"] for _, _, d in self.inputs], [["3"], ["3"]])
        st = self.state()
        self.assertEqual(st["tasks"]["3"]["stage"], "closed")
        self.assertEqual([n["id"] for n in st["needs"]], [])
        self.assertEqual(self.raw(), self.last)
        self.feature(tasks, needs=[dict(need)])
        r = self.run_state("answer", "dep-3", "--", "drop dependency")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "drop dependency"), r.stderr)
        self.assertEqual((self.ops(), self.gh_log()), (["answer"], []))
