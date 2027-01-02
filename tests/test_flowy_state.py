"""bin/flowy-state: stages, phase command, state.md regeneration, lock timeout (run as a subprocess)."""
import datetime
import fcntl
import hashlib
import importlib.util
import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from importlib.machinery import SourceFileLoader

from unittest import mock

from tests import test_flowy_feature_pr as feature_pr
from tests.fakes import FakeClock
from tests.helpers import BIN, copy_tree
from tests.state_inproc import run_state
from tests.test_flowy_route import ELIGIBLE_PLAN, with_fact
from tests.test_flowy_state_close import FAKE_GH
from tests.state_helper import read_local, read_shared, read_state, write_state

SCRIPT = str(BIN / "flowy-state")
sys.path.insert(0, str(BIN))
import flowy_names  # noqa: E402
import flowy_approval  # noqa: E402
import flowy_away  # noqa: E402
import flowy_labels  # noqa: E402
import flowy_route  # noqa: E402
import flowy_statefile  # noqa: E402
import flowy_store  # noqa: E402
import flowy_schedule_inputs  # noqa: E402

MD = """# State: demo

Updated: 2026-01-01 00:00 by test
Phase: running

| Task | Phase | Branch | PR | Validation | Review | Cost |
|---|---|---|---|---|---|---|
| 1 | planned | - | - | green | clean | $1.20 |
| 2 | planned | - | - | - | - | - |

## AC → task
| AC | Task | Test named in result.md |
|---|---|---|
| AC-1 | 1 | tests.x.Test |

## Verify checklist (per task, from step 5)
- [ ] `result.md` read
- [x] `gh pr checks <pr>` green

## Next
Run   task 2 and
keep  odd   spacing here.
"""

LEGACY_MD = """# State: old

Phase: merged

| Task | Status | PR | Notes |
|---|---|---|---|
| 1 | merged | https://github.com/o/r/pull/9 | done |

## Next
nothing
"""


class StateBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)
        self._home = tempfile.TemporaryDirectory()  # flowy-state sweeps the away grant under HOME
        self.addCleanup(self._home.cleanup)
        home_env = mock.patch.dict(os.environ, {"HOME": self._home.name})  # subclasses may patch their own over it
        home_env.start()
        self.addCleanup(home_env.stop)

    def st(self, *args, env=None, fdir=None):
        """flowy-state in this process (tests.state_inproc); `st_real` is the child process."""
        e = dict(os.environ)
        e.pop("FLOWY_RESULT", None)
        e.update(env or {})
        e = {k: v for k, v in e.items() if v is not None}  # a None value unsets the variable
        return run_state(fdir or self.dir, *args, env=e, clock=FakeClock())

    def st_real(self, *args, env=None, fdir=None):
        e = dict(os.environ)
        e.pop("FLOWY_RESULT", None)
        e.update(env or {})
        e = {k: v for k, v in e.items() if v is not None}  # a None value unsets the variable
        try:
            return subprocess.run([SCRIPT, str(fdir or self.dir), *args], capture_output=True, text=True, env=e, timeout=20)
        except subprocess.TimeoutExpired:
            self.fail("flowy-state blocked on the lock")

    def state(self):
        return read_state(self.dir)

    def init(self, md=None):
        if md is not None:
            (self.dir / "state.md").write_text(md)
        r = self.st("init", "--title", "Demo")
        self.assertEqual(r.returncode, 0, r.stderr)

    def approve(self):
        """Record the plan approval the way a developer's answer does."""
        self.assertEqual(self.st("need", "approve-plan", "approve the plan").returncode, 0)
        self.assertEqual(self.st("answer", "approve-plan", "reviewed r.json").returncode, 0)
        self.assertEqual(self.st("done", "approve-plan").returncode, 0)

    def reg(self, *ns):
        for n in ns:
            r = self.st("task", str(n), "stage=todo")
            self.assertEqual(r.returncode, 0, r.stderr)

    def md_rows(self):
        md = (self.dir / "state.md").read_text()
        return md, [l for l in md.splitlines() if l.startswith("| ") and l.split("|")[1].strip().isdigit()]

    def _setup_workspace(self, ws="myws", feat="feat", log_calls=False):
        fake_bin = self.dir / "fake_bin"
        fake_bin.mkdir(exist_ok=True)
        ws_root = self.dir / "workspaces" / ws
        features_dir = ws_root / "features"
        fdir = features_dir / feat
        fdir.mkdir(parents=True, exist_ok=True)
        (ws_root / "flowy.yaml").write_text("name: " + ws + "\nengine: model\n")
        call_log = self.dir / "flowy_calls.txt"
        body = (
            "#!/usr/bin/env python3\n"
            "import os, sys\n"
            f"if {log_calls!r}:\n"
            f"    with open({str(call_log)!r}, 'a') as f:\n"
            "        f.write(f'{os.environ.get(\"FLOWY_WS\", \"\")}:{\" \".join(sys.argv[1:])}\\n')\n"
            f"if sys.argv[1:] == ['ws', 'features'] and os.environ.get('FLOWY_WS') == {ws!r}:\n"
            f"    print({str(features_dir)!r})\n"
            "    sys.exit(0)\n"
            "if sys.argv[1:] == ['ws', 'github.token_cmd']:\n"
            "    print('github.token_cmd not set in flowy.yaml', file=sys.stderr)\n"
            "    sys.exit(2)\n"
            "print('unknown workspace', file=sys.stderr)\n"
            "sys.exit(2)\n"
        )
        fake_flowy = fake_bin / "flowy"
        fake_flowy.write_text(body)
        fake_flowy.chmod(fake_flowy.stat().st_mode | stat.S_IEXEC)
        if not (self.dir / "bin").exists():  # a copy of bin/ whose workspaces/ is this one: the workspace is registered
            copy_tree(BIN, self.dir / "bin")
        self.script = str(self.dir / "bin" / "flowy-state")
        env = dict(os.environ)
        env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
        return fdir, env, call_log

    def _run_raw(self, *args, env=None, cwd=None):
        e = dict(os.environ)
        if env is not None:
            e = dict(env)
        else:
            e.pop("FLOWY_RESULT", None)
        script = getattr(self, "script", SCRIPT)
        return subprocess.run([script, *args], capture_output=True, text=True, env=e, cwd=cwd, timeout=20)

    def put_state(self, stages, stage):
        """Write task stages straight into state.json: released/closed can't be set with `task`."""
        st = self.state()
        st["stage"] = stage
        st["tasks"] = {str(n): {"stage": s, "updated": "2026-01-01T00:00:00"} for n, s in enumerate(stages, 1)}
        write_state(self.dir, st)

    def release_with_feature_pr(self, pr, state=None, branch=None):
        """`release` of a releasable feature with the recorded feature PR `pr`, against a fake gh; returns
        (result, gh calls)."""
        self.init(MD)
        self.put_state(["merged", "closed"], "release-ready")
        st = self.state()
        st["github_repo"] = "o/r"
        if pr is not None:
            st["pr"] = pr
        if branch:
            st["branch"] = branch
        write_state(self.dir, st)
        fake = self.dir / "fake"
        fake.mkdir()
        gh = fake / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
        (fake / "gh.json").write_text(json.dumps({"pr": {str(pr): state} if state else {}}))
        self.before = (self.dir / "state.json").read_bytes()  # raw-state-ok
        r = self.st_real("release", env={"PATH": f"{fake}{os.pathsep}{os.environ['PATH']}", "FAKE_DIR": str(fake)})
        log = fake / "gh.log"
        return r, [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []

    NO_AGTERM = {"AGTERM_SESSION_ID": None, "AGTERM_PANE_ID": None}

    def ok(self, *args, env=None):
        r = self.st(*args, env=env)
        self.assertEqual(r.returncode, 0, f"{args}: {r.stderr}")
        return r

    def raw_state(self):
        return (self.dir / "state.json").read_bytes()  # raw-state-ok

    def refused(self, code, *args, env=None):
        """Run a command that must exit with `code` and leave state.json untouched."""
        before = self.raw_state()
        r = self.st(*args, env=env)
        self.assertEqual(r.returncode, code, f"{args}: {r.stdout}{r.stderr}")
        self.assertEqual(self.raw_state(), before, args)
        return r

    def need(self, nid):
        return next(n for n in self.state()["needs"] if n["id"] == nid)

    def assert_iso(self, value):
        self.assertRegex(str(value), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$")


class StateTest(StateBase):
    def test_records_store_portable_paths(self):
        home = os.environ["HOME"]
        wt = f"{home}/wt/f-1"
        self.init(MD)
        self.assertEqual(self.st("task", "1", "stage=todo", f"worktree={wt}").returncode, 0)
        st = read_state(self.dir)
        st["tasks"]["1"]["attempt"] = 1
        write_state(self.dir, st)
        r = self.st("task", "1", "stage=blocked", f"note=cannot open {wt}/a.py")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.st("need", "n1", f"read {self.dir}/0_plan.md", "--task", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.st("request", "revise-plan", json.dumps({"text": f"see {home}/notes/x and /opt/y"}))
        self.assertEqual(r.returncode, 0, r.stderr)
        e = {"v": "1.0", "id": "e-1", "feature": self.dir.name, "task": "1", "attempt": 1, "type": "blocked",
             "producer": {"role": "coordinator", "session": "headless"}, "ts": "2026-12-18T10:00:00",
             "data": {"text": f"fails in {wt}/b.py"}}
        r = self.st("event", json.dumps(e))
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "ok e-1"), r.stderr)
        r = self.st("event", json.dumps(e))
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "duplicate e-1"), r.stderr)

        state = read_state(self.dir)
        self.assertEqual(state["tasks"]["1"]["note"], "cannot open $WORKTREE/a.py")
        self.assertEqual(state["tasks"]["1"]["worktree"], wt)
        self.assertEqual([n["text"] for n in state["needs"]], [f"read $FEATURES/{self.dir.name}/0_plan.md"])
        self.assertEqual([q["payload"]["text"] for q in state["requests"]], ["see ~/notes/x and /opt/y"])
        _, rows = self.md_rows()
        self.assertIn("cannot open $WORKTREE/a.py", rows[0])
        event = json.loads((self.dir / "events.jsonl").read_text().splitlines()[0])
        self.assertEqual(event["data"]["text"], "fails in $WORKTREE/b.py")
        self.assertEqual(len((self.dir / "events.jsonl").read_text().splitlines()), 1)
        for name in ("state.json", "state.md", "events.jsonl"):
            self.assertNotIn(home, (self.dir / name).read_text(), name)

    def test_expired_grant_swept_at_entry(self):
        self.init()
        home = self.dir / "home"
        (home / ".config" / "flowy").mkdir(parents=True)
        (home / ".claude").mkdir()
        rule = "Bash(~/git/flowy/bin/flowy away approve:*)"
        grant = home / ".config" / "flowy" / "away.json"
        settings = home / ".claude" / "settings.json"
        g = {"id": "old", "created": "2020-01-01T00:00:00Z", "expires": "2020-01-02T00:00:00Z", "workspace": "/w",
             "scopes": ["approve-plans"], "budget_usd": 5, "cost_baseline": 0, "leader": None, "rules_added": [rule],
             "approvals": []}
        grant.write_text(json.dumps(g))
        settings.write_text(json.dumps({"permissions": {"allow": ["Bash(ls:*)", rule]}}))
        r = self.st("show", env={"HOME": str(home)})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(grant.exists())
        self.assertEqual(json.loads(settings.read_text())["permissions"]["allow"], ["Bash(ls:*)"])
        # settings that are not JSON: the command still works, one warning, the grant stays for a later sweep
        grant.write_text(json.dumps(g))
        settings.write_text("{not json")
        r = self.st("show", env={"HOME": str(home)})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stderr.strip())
        self.assertEqual(len(r.stderr.strip().splitlines()), 1, r.stderr)
        self.assertTrue(grant.exists())
        self.assertEqual(settings.read_text(), "{not json")

    def test_task_sets_fields_and_md(self):
        self.init(MD)
        r = self.st("task", "1", "stage=pr-review", "pr=5", "note=x", "branch=b")
        self.assertEqual(r.returncode, 0, r.stderr)
        t = self.state()["tasks"]["1"]
        self.assertEqual((t["stage"], t["pr"], t["note"], t["branch"]), ("pr-review", 5, "x", "b"))
        md = (self.dir / "state.md").read_text()
        row = next(l for l in md.splitlines() if l.startswith("| 1 |"))
        cells = [c.strip() for c in row.strip("|").split("|")]
        self.assertEqual(cells[1:4], ["pr-review", "b", "5"])
        self.assertEqual(cells[-1], "x")
        self.assertIn("| Task | Phase | Branch | PR | Validation | Review | Cost | Note |", md)

    def test_task_depends_set(self):
        self.init(MD)
        self.reg(1, 2, 3)
        r = self.st("task", "3", "depends=1,2")
        self.assertEqual(r.returncode, 0, r.stderr)
        tasks = self.state()["tasks"]
        self.assertEqual(tasks["3"]["depends"], [1, 2])
        self.assertNotIn("depends", tasks["1"])
        r = self.st("task", "3", "depends=2")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["tasks"]["3"]["depends"], [2])
        md = (self.dir / "state.md").read_text()
        self.assertIn("| Task | Phase | Branch | PR | Validation | Review | Cost | Note |", md)

    def test_task_depends_rejects_invalid(self):
        self.init(MD)
        self.reg(1, 2, 3)
        self.assertEqual(self.st("task", "3", "depends=1").returncode, 0)
        path = self.dir / "state.json"
        for value in ("9", "3", "1,1", "-1", "a", "1,", "1,,2", "1.5", "2b"):
            with self.subTest(depends=value):
                before = path.read_bytes()
                r = self.st("task", "3", f"depends={value}")
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertTrue(r.stderr.startswith("flowy-state:"), r.stderr)
                self.assertEqual(path.read_bytes(), before)
        before = path.read_bytes()
        r = self.st("task", "3", "note=x", "depends=9")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(path.read_bytes(), before)
        self.assertNotIn("note", self.state()["tasks"]["3"])

    def test_task_depends_cycle(self):
        self.init(MD)
        self.reg(1, 2, 3)
        self.assertEqual(self.st("task", "2", "depends=1").returncode, 0)
        self.assertEqual(self.st("task", "3", "depends=2").returncode, 0)
        path = self.dir / "state.json"
        for value in ("3", "2"):
            with self.subTest(depends=value):
                before = path.read_bytes()
                r = self.st("task", "1", f"depends={value}")
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("cycle", r.stderr)
                self.assertEqual(path.read_bytes(), before)
        r = self.st("task", "1", "depends=")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_task_depends_clear(self):
        self.init(MD)
        self.reg(1, 2)
        self.assertEqual(self.st("task", "2", "depends=1").returncode, 0)
        r = self.st("task", "2", "depends=")
        self.assertEqual(r.returncode, 0, r.stderr)
        t = self.state()["tasks"]["2"]
        self.assertIn("depends", t)
        self.assertEqual(t["depends"], [])

    def test_new_stages(self):
        self.init()
        for stage in ("failed", "blocked", "stalled"):
            r = self.st("task", "1", f"stage={stage}")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.state()["tasks"]["1"]["stage"], stage)
        r = self.st("task", "1", "stage=bogus")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.state()["tasks"]["1"]["stage"], "stalled")

    def test_stall_branch_skips_finished_feature(self):
        self.init()
        self.st("task", "1", "stage=implementation", "branch=b")
        for stage in ("released", "closed"):
            with self.subTest(stage=stage):
                st = self.state()
                st["stage"] = stage
                write_state(self.dir, st)
                before = (self.dir / "state.json").read_text()  # raw-state-ok
                r = self.st("stall-branch", "b")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual((self.dir / "state.json").read_text(), before)  # raw-state-ok

    def test_phase_command(self):
        self.init(MD)
        r = self.st("phase", "waiting-review")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["phase"], "waiting-review")
        self.assertIn("\nPhase: waiting-review\n", (self.dir / "state.md").read_text())
        r = self.st("phase", "nonsense")
        self.assertEqual(r.returncode, 2)
        self.assertIn("flowy-state:", r.stderr)
        self.assertEqual(self.state()["phase"], "waiting-review")

    def test_md_regeneration_keeps_free_text(self):
        self.init(MD)
        r = self.st("task", "1", "stage=ai-review")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.st("task", "3", "stage=todo", "branch=b3")
        self.assertEqual(r.returncode, 0, r.stderr)
        md = (self.dir / "state.md").read_text()
        # free text sections byte-identical
        self.assertEqual(md[md.index("## AC"):], MD[MD.index("## AC"):])
        self.assertEqual(md[:md.index("| Task")].replace("Phase: running", ""), MD[:MD.index("| Task")].replace("Phase: running", ""))
        rows = {l.split("|")[1].strip(): [c.strip() for c in l.strip("|").split("|")]
                for l in md.splitlines() if l.startswith("| ") and l.split("|")[1].strip().isdigit()}
        self.assertEqual(sorted(rows), ["1", "2", "3"])
        self.assertEqual(rows["1"][1], "ai-review")
        self.assertEqual(rows["1"][4:7], ["green", "clean", "$1.20"])
        self.assertEqual(rows["3"][1:3], ["todo", "b3"])
        self.assertEqual(rows["3"][4:7], ["-", "-", "-"])

    def test_unknown_header_left_alone(self):
        self.init(LEGACY_MD)
        r = self.st("task", "1", "stage=merged")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.dir / "state.md").read_text(), LEGACY_MD)
        self.assertTrue(r.stderr.strip(), "expected a warning on stderr")
        self.assertEqual(self.state()["tasks"]["1"]["stage"], "merged")

    def test_no_state_md_is_fine(self):
        self.init()
        r = self.st("task", "1", "stage=todo")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.dir / "state.md").exists())

    def test_concurrent_writers(self):
        self.init()
        procs = [subprocess.Popen([SCRIPT, str(self.dir), "task", str(n), "stage=todo"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for n in range(1, 9)]
        for p in procs:
            p.communicate(timeout=60)
            self.assertEqual(p.returncode, 0)
        self.assertEqual(sorted(self.state()["tasks"], key=int), [str(n) for n in range(1, 9)])

    def test_invalid_inputs_exit_2(self):
        self.init()
        before = (self.dir / "state.json").read_text()  # raw-state-ok
        for args in (("task", "1", "stage=bad"), ("task", "1", "colour=red"), ("phase", "bad"), ("bogus",)):
            r = self.st(*args)
            self.assertEqual(r.returncode, 2, args)
            self.assertIn("flowy-state:", r.stderr)
            self.assertEqual((self.dir / "state.json").read_text(), before, args)  # raw-state-ok
        r = self.st("task", "1", "stage=todo", fdir=self.dir / "missing")
        self.assertEqual(r.returncode, 2)
        self.assertIn("flowy-state:", r.stderr)
        empty = self.dir / "empty"
        empty.mkdir()
        r = self.st("task", "1", "stage=todo", fdir=empty)
        self.assertEqual(r.returncode, 2)
        self.assertIn("flowy-state:", r.stderr)
        self.assertFalse((empty / "state.json").exists())

    def test_lock_timeout(self):
        self.init()
        with open(self.dir / ".state.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            r = self.st("task", "1", "stage=todo", env={"FLOWY_STATE_LOCK_TIMEOUT": "1"})
        self.assertEqual(r.returncode, 2)
        self.assertIn("flowy-state: lock busy", r.stderr)
        self.assertNotIn("1", self.state()["tasks"])

    def test_multiline_note_across_writes(self):
        self.init(MD)
        for _ in range(3):
            r = self.st("task", "1", "note=line1\nline2\r\nline3|x", "branch=a\nb")
            self.assertEqual(r.returncode, 0, r.stderr)
        md, rows = self.md_rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual(md.count("line1"), 1)
        self.assertEqual(md.count("line2"), 1)
        self.assertEqual(md[md.index("## AC"):], MD[MD.index("## AC"):])
        cells = [c.strip() for c in rows[0].strip("|").split("|")]
        self.assertEqual(len(cells), 8)
        self.assertEqual(cells[-1], "line1 line2 line3/x")

    def test_pr_special_chars(self):
        self.init(MD)
        # legacy non-numeric pr values: regex metachars must not break render_md
        loader = SourceFileLoader("flowy_state_special", SCRIPT)
        spec = importlib.util.spec_from_loader("flowy_state_special", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        for v in ("(", "[x", "a.b*"):
            st = {"phase": "running", "tasks": {"1": {"stage": "todo", "pr": v}}}
            out = mod.render_md(st, MD)
            row = next(l for l in out.splitlines() if l.startswith("| 1 |"))
            self.assertEqual([c.strip() for c in row.strip("|").split("|")][3], v)
        r = self.st("task", "1", "pr=")
        self.assertEqual(r.returncode, 0, r.stderr)
        _, rows = self.md_rows()
        self.assertEqual([c.strip() for c in rows[0].strip("|").split("|")][3], "-")

    def test_pr_cell_keeps_url(self):
        self.init(LEGACY_MD.replace("| Task | Status | PR | Notes |", "| Task | Phase | Branch | PR | Validation | Review | Cost |")
                  .replace("|---|---|---|---|", "|---|---|---|---|---|---|---|")
                  .replace("| 1 | merged | https://github.com/o/r/pull/9 | done |",
                           "| 1 | merged | b | https://github.com/o/r/pull/9 | - | - | - |"))
        r = self.st("task", "1", "pr=9")
        self.assertEqual(r.returncode, 0, r.stderr)
        _, rows = self.md_rows()
        self.assertEqual([c.strip() for c in rows[0].strip("|").split("|")][3], "https://github.com/o/r/pull/9")
        r = self.st("task", "1", "pr=5")
        _, rows = self.md_rows()
        self.assertEqual([c.strip() for c in rows[0].strip("|").split("|")][3], "5")

    def test_eight_column_header_kept(self):
        md8 = MD.replace("| Cost |\n|---|---|---|---|---|---|---|", "| Cost | Note |\n|---|---|---|---|---|---|---|---|") \
            .replace("| $1.20 |", "| $1.20 | hi |").replace("| 2 | planned | - | - | - | - | - |", "| 2 | planned | - | - | - | - | - | - |")
        self.init(md8)
        r = self.st("task", "1", "note=n")
        self.assertEqual(r.returncode, 0, r.stderr)
        md, rows = self.md_rows()
        self.assertEqual(md.count("| Task | Phase | Branch | PR | Validation | Review | Cost | Note |"), 1)
        self.assertEqual([c.strip() for c in rows[0].strip("|").split("|")][4:], ["green", "clean", "$1.20", "n"])

    def test_bad_utf8_md_still_writes_json(self):
        (self.dir / "state.md").write_bytes(b"Phase: running\n\xff\xfe\n")
        r = self.st("init", "--title", "Demo")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.st("phase", "done")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("flowy-state: state.md not regenerated:", r.stderr)
        self.assertEqual(self.state()["phase"], "done")
        self.assertEqual((self.dir / "state.md").read_bytes(), b"Phase: running\n\xff\xfe\n")

    def test_md_write_error_still_writes_json(self):
        self.init(MD)
        (self.dir / "state.md.tmp").mkdir()
        r = self.st("phase", "done")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("flowy-state: state.md not regenerated:", r.stderr)
        self.assertEqual(self.state()["phase"], "done")

    def test_phase_updated_without_table(self):
        self.init("# State\n\nPhase: running\n\n## Next\nfree text\n")
        r = self.st("phase", "done")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.dir / "state.md").read_text(), "# State\n\nPhase: done\n\n## Next\nfree text\n")

    def test_table_without_separator_keeps_first_row(self):
        md = MD.replace("|---|---|---|---|---|---|---|\n", "", 1)
        self.init(md)
        r = self.st("task", "3", "stage=todo")
        self.assertEqual(r.returncode, 0, r.stderr)
        _, rows = self.md_rows()
        self.assertEqual([r_.split("|")[1].strip() for r_ in rows], ["1", "2", "3"])
        self.assertEqual([c.strip() for c in rows[0].strip("|").split("|")][4:7], ["green", "clean", "$1.20"])

    def test_lock_timeout_nan_and_negative_use_default(self):
        self.init()
        e = {**os.environ, "FLOWY_STATE_LOCK_TIMEOUT": ""}
        e.pop("FLOWY_RESULT", None)
        with open(self.dir / ".state.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            t0 = time.monotonic()
            procs = {v: subprocess.Popen([SCRIPT, str(self.dir), "task", "1", "stage=todo"], stdout=subprocess.PIPE,
                                         stderr=subprocess.PIPE, text=True, env={**e, "FLOWY_STATE_LOCK_TIMEOUT": v})
                     for v in ("nan", "-3")}  # both wait on the same held lock at once
            outs, took = {}, {}
            try:
                def wait(v, p):
                    outs[v] = p.communicate(timeout=20) + (p.returncode,)
                    took[v] = time.monotonic() - t0
                ths = [threading.Thread(target=wait, args=(v, p)) for v, p in procs.items()]
                for t in ths:
                    t.start()
                for t in ths:
                    t.join()
            finally:
                for p in procs.values():
                    if p.poll() is None:
                        p.kill()
        for v, (_out, err, code) in outs.items():
            self.assertEqual(code, 2, v)
            self.assertIn("flowy-state: lock busy", err)
            self.assertGreater(took[v], 3, v)

    def test_crlf_preserved(self):
        crlf = MD.replace("\n", "\r\n")
        (self.dir / "state.md").write_bytes(crlf.encode())
        self.assertEqual(self.st("init", "--title", "Demo").returncode, 0)
        r = self.st("task", "1", "stage=ai-review", "note=a\nb")
        self.assertEqual(r.returncode, 0, r.stderr)
        raw = (self.dir / "state.md").read_bytes()
        self.assertNotIn(b"\r\r", raw)
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))
        self.assertIn(b"ai-review", raw)
        self.assertEqual(raw[raw.index(b"## AC"):], crlf.encode()[crlf.encode().index(b"## AC"):])

    def test_stage_need_done(self):
        self.init()
        self.approve()
        self.assertEqual((self.state().get("plan_approval") or {}).get("need"), "approve-plan")
        r = self.st("stage", "in-progress")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["stage"], "in-progress")
        r = self.st("stage", "nope")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.state()["stage"], "in-progress")
        self.assertEqual(self.st("need", "n1", "review PR", "--task", "2").returncode, 0)
        self.assertEqual(self.st("need", "n2", "other").returncode, 0)
        needs = {n["id"]: n for n in self.state()["needs"]}
        self.assertEqual((needs["n1"]["text"], needs["n1"]["task"], needs["n2"]["task"]), ("review PR", "2", None))
        self.assertEqual(self.st("need", "n1", "again").returncode, 0)
        self.assertEqual([n["text"] for n in self.state()["needs"] if n["id"] == "n1"], ["again"])
        self.assertEqual(self.st("done", "n1").returncode, 0)
        self.assertEqual([n["id"] for n in self.state()["needs"]], ["n2"])
        self.assertEqual(self.st("need", "only-id").returncode, 2)
        self.assertEqual(self.st("done").returncode, 2)

    def test_orchestrator_aliases(self):
        self.init()
        for cmd in ("orchestrator", "coordinator", "session"):
            r = self.st(cmd, f"s-{cmd}", f"p-{cmd}")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.state()["orchestrator"], {"session": f"s-{cmd}", "pane": f"p-{cmd}"})
        r = self.st("orchestrator", "only")
        self.assertEqual(self.state()["orchestrator"], {"session": "only", "pane": None})
        env = {"AGTERM_SESSION_ID": "envS", "AGTERM_PANE_ID": "envP"}
        r = self.st("orchestrator", env=env)
        self.assertEqual(self.state()["orchestrator"], {"session": "envS", "pane": "envP"})

    def test_show_writes_nothing(self):
        self.init(MD)
        self.st("task", "1", "stage=todo")
        for f in ("state.json", "state.md"):  # old mtimes: a write would show
            os.utime(self.dir / f, ns=(1_000_000_000, 1_000_000_000))
        before = [(self.dir / f).stat().st_mtime_ns for f in ("state.json", "state.md")]
        r = self.st("show")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["tasks"]["1"]["stage"], "todo")
        self.assertEqual([(self.dir / f).stat().st_mtime_ns for f in ("state.json", "state.md")], before)

    def test_workspace_feature_target_resolution(self):
        fdir, env, _ = self._setup_workspace("myws", "feat")
        (fdir / "state.md").write_text(MD)
        r = self._run_raw("myws", "feat", "init", "--title", "Demo", env=env, cwd=str(self.dir))
        self.assertEqual(r.returncode, 0, r.stderr)

        # Also initialize a reference <feature-dir> to confirm identical updates
        ref = self.dir / "ref_feat"
        ref.mkdir()
        (ref / "state.md").write_text(MD)
        r_ref = self._run_raw(str(ref), "init", "--title", "Demo", env=env, cwd=str(self.dir))
        self.assertEqual(r_ref.returncode, 0, r_ref.stderr)
        for fd in (("myws", "feat"), (str(ref),)):  # the plan is approved before a run starts
            for sub in (("need", "approve-plan", "p"), ("answer", "approve-plan", "reviewed r.json"),
                        ("done", "approve-plan")):
                r = self._run_raw(*fd, *sub, env=env, cwd=str(self.dir))
                self.assertEqual(r.returncode, 0, r.stderr)

        for cmd_args in (
            ("stage", "in-progress"),
            ("phase", "waiting-review"),
            ("task", "1", "stage=ai-review", "branch=b1", "note=hi"),
            ("sync",),
        ):
            r1 = self._run_raw("myws", "feat", *cmd_args, env=env, cwd=str(self.dir))
            r2 = self._run_raw(str(ref), *cmd_args, env=env, cwd=str(self.dir))
            self.assertEqual(r1.returncode, 0, f"{cmd_args}: {r1.stderr}")
            self.assertEqual(r2.returncode, 0, f"{cmd_args}: {r2.stderr}")

        r_show = self._run_raw("myws", "feat", "show", env=env, cwd=str(self.dir))
        self.assertEqual(r_show.returncode, 0, r_show.stderr)
        st_ws = json.loads(r_show.stdout)
        st_ref = read_state(ref)
        self.assertEqual(st_ws["stage"], st_ref["stage"])
        self.assertEqual(st_ws["phase"], st_ref["phase"])
        self.assertEqual(st_ws["tasks"]["1"]["stage"], st_ref["tasks"]["1"]["stage"])
        self.assertEqual(st_ws["tasks"]["1"]["branch"], st_ref["tasks"]["1"]["branch"])
        self.assertEqual(st_ws["tasks"]["1"]["note"], st_ref["tasks"]["1"]["note"])
        self.assertEqual((fdir / "state.md").read_text(), (ref / "state.md").read_text())

    def test_existing_dir_takes_precedence_over_workspace(self):
        _, env, call_log = self._setup_workspace("myws", "feat", log_calls=True)
        local_dir = self.dir / "myws"
        local_dir.mkdir()
        r_init = self._run_raw(str(local_dir), "init", "--title", "LocalDir", env=env, cwd=str(self.dir))
        self.assertEqual(r_init.returncode, 0, r_init.stderr)
        if call_log.exists():
            call_log.unlink()

        r = self._run_raw("myws", "show", env=env, cwd=str(self.dir))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["title"], "LocalDir")
        self.assertFalse(call_log.exists(), "fake flowy should not be called when argv[1] is an existing directory")

    def test_invalid_workspace_and_missing_feature_errors(self):
        fdir, env, _ = self._setup_workspace("myws", "feat")
        # Create a sibling directory outside features/ to verify traversal cannot escape
        sibling = fdir.parent.parent / "x"
        sibling.mkdir()

        cases = [
            ("unknown workspace", ("nope", "feat", "show"), "nope"),
            ("missing feature", ("myws", "missing", "show"), "missing"),
            ("absolute traversal", ("myws", "/tmp", "show"), None),
            ("parent traversal", ("myws", "../x", "show"), None),
        ]
        for label, args, needle in cases:
            with self.subTest(label):
                r = self._run_raw(*args, env=env, cwd=str(self.dir))
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertEqual(r.stdout, "")
                self.assertIn("flowy-state: no feature folder", r.stderr)
                if needle:
                    self.assertIn(needle, r.stderr)


    # -- state.local.json (task 4 of 869)

    MACHINE = ("repo", "orchestrator", "orchestrator_since")

    def assert_no_machine_keys(self, raw):
        for key in self.MACHINE:
            self.assertNotIn(key, raw)
        for t in (raw.get("tasks") or {}).values():
            self.assertNotIn("session", t)
            self.assertNotIn("worktree", t)
        for n in raw.get("needs") or []:
            self.assertNotIn("to", n)

    def test_no_machine_keys_in_shared_state(self):
        self.init()
        self.approve()
        for args in (("orchestrator", "S1", "P1"), ("task", "1", "stage=todo", "session=T1", "worktree=/w/1"),
                     ("need", "q1", "ask", "--reply", "board", "--to", "S2:P2"), ("sync",)):
            r = self.st(*args)
            self.assertEqual(r.returncode, 0, f"{args}: {r.stderr}")
        st = self.state()
        st["plan_authors"] = ["A"]
        st["away_review"] = {"open": False, "rounds": []}
        write_state(self.dir, st)
        r = self.st("stage", "in-progress")
        self.assertEqual(r.returncode, 0, r.stderr)
        raw = read_shared(self.dir)
        self.assert_no_machine_keys(raw)
        self.assertEqual(raw["plan_authors"], ["A"])
        self.assertIn("away_review", raw)
        local = read_local(self.dir)
        device = pathlib.Path(os.environ["HOME"], ".config", "flowy", "device-id").read_text().strip()
        self.assertRegex(device, r"^[0-9a-f]{32}$")
        self.assertEqual((local["dir"], local["device"]), (os.path.realpath(self.dir), device))
        self.assertEqual(local["orchestrator"]["session"], "S1")
        self.assertTrue(local["orchestrator_since"])
        self.assertEqual(local["tasks"]["1"], {"session": "T1", "worktree": "/w/1"})
        self.assertEqual(local["needs"]["q1"]["to"], "S2:P2")
        shown = self.st("show")
        self.assertEqual(shown.returncode, 0, shown.stderr)
        self.assertIn("T1", shown.stdout)
        self.assertIn("S2:P2", shown.stdout)

    def foreign_state(self, local=None):
        """A feature committed on another device: machine keys in state.json, no (or another device's) local file."""
        raw = {"feature": "demo", "stage": "in-progress", "github_repo": "o/r", "repo": "/other/home/x",
               "orchestrator": {"session": "OS", "pane": "OP"}, "orchestrator_since": "2026-01-01T00:00:00",
               "tasks": {"1": {"stage": "todo", "session": "TS", "worktree": "/other/w/1"}},
               "needs": [{"id": "q1", "text": "t", "to": "A:B", "reply": "board", "options": [], "task": None,
                          "created": "2026-01-01T00:00:00"}]}
        (self.dir / "state.json").write_text(json.dumps(raw, indent=1) + "\n")  # raw-state-ok
        if local is not None:
            (self.dir / "state.local.json").write_text(local)
        return raw

    def test_still_foreign_after_ordinary_writes(self):
        for label, local in (("no local file", None),
                             ("another device", json.dumps({"dir": "/elsewhere", "device": "other"}))):
            with self.subTest(label):
                self.foreign_state(local)
                path = self.dir / "state.local.json"
                before = path.read_bytes() if local else None
                shown = self.st("show")
                self.assertEqual(shown.returncode, 0, shown.stderr)
                for text in ("TS", "/other/w/1", "OS", "A:B"):
                    self.assertNotIn(text, shown.stdout)
                for args in (("answer", "q1", "yes"), ("need", "q2", "x"), ("sync",), ("init", "--title", "X")):
                    r = self.st(*args)
                    self.assertEqual(r.returncode, 0, f"{args}: {r.stderr}")
                    self.assertEqual(path.read_bytes() if path.exists() else None, before, args)
                raw = read_shared(self.dir)
                self.assert_no_machine_keys(raw)
                answered = next(n for n in raw["needs"] if n["id"] == "q1")
                self.assertIn("yes", json.dumps(answered))
                path.unlink(missing_ok=True)

    def test_corrupt_local_file_refuses_writes(self):
        self.init()
        local = self.dir / "state.local.json"
        local.write_text("{bad")
        errors = []
        for _ in range(2):
            r = self.st("show")
            self.assertEqual(r.returncode, 0, r.stderr)
            errors.append(r.stderr)
        warned = [l for e in errors for l in e.splitlines() if "state.local.json" in l]
        self.assertEqual(len(warned), 1, errors)
        self.assertIsNone(json.loads(self.st("show").stdout).get("orchestrator"))
        for args in (("stage", "in-progress"), ("need", "q1", "t")):
            r = self.refused(1, *args)
            self.assertIn("state.local.json", r.stderr)
        self.assertEqual(local.read_text(), "{bad")

    def test_foreign_coordinator_feature_refuses_writes(self):
        raw = {"feature": "demo", "stage": "planning", "engine": "coordinator", "tasks": {}, "needs": [],
               "coordinator": {"seen": [], "outbox": [], "timers": [], "seq": 0}}
        (self.dir / "state.json").write_text(json.dumps(raw, indent=1) + "\n")  # raw-state-ok
        before = self.raw_state()
        line = flowy_statefile.adopt_line(self.dir)
        self.assertIn("flowy-state", line)
        self.assertIn("adopt", line)
        r = self.st("stage", "in-progress")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn(line, r.stderr)
        self.assertFalse((self.dir / "inbox").exists() and list((self.dir / "inbox").iterdir()))
        self.assertEqual(self.st("show").returncode, 0)
        with self.assertRaises(flowy_store.StoreError) as ctx:
            flowy_store.save(self.dir, dict(raw, stage="in-progress"))
        self.assertIn(line, str(ctx.exception))
        self.assertEqual(self.raw_state(), before)
        self.assertFalse((self.dir / "state.local.json").exists())


@unittest.skipUnless(shutil.which("yq"), "yq is required")
class SessionRoleNameTest(StateBase):
    ENV = {"AGTERM_SESSION_ID": "envS", "AGTERM_PANE_ID": "envP"}

    def agtermctl(self, rc, calls):
        def tool(argv, kw):
            calls.append(argv)
            return subprocess.CompletedProcess(argv, rc, "", "")
        return {"agtermctl": tool}

    def run_st(self, tools, *args, env=None):
        e = dict(os.environ, **(env or self.ENV))
        for k in ("FLOWY_RESULT", "FLOWY_AUTOMATION_RUN", "AGTERM_SOCKET", "AGTERM_WINDOW_ID"):
            e.pop(k, None)
        return run_state(self.dir, *args, env=e, clock=FakeClock(), tools=tools)

    def test_orchestrator_role_renames_session(self):
        self.init()
        name = self.dir.name
        calls = []
        r = self.run_st(self.agtermctl(0, calls), "orchestrator", "--role", "planner")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(calls, [["agtermctl", "session", "rename", f"{name}#planner", "--target", "envS"]])
        self.assertEqual(self.state()["orchestrator"], {"session": "envS", "pane": "envP"})

        calls.clear()  # a failed rename does not fail the command
        r = self.run_st(self.agtermctl(1, calls), "orchestrator", "--role", "orchestrator")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(calls), 1)
        self.assertIn(f"{name}#orchestrator", calls[0])
        self.assertEqual(self.state()["orchestrator"]["session"], "envS")

        calls.clear()  # an explicit session id: no rename, the id is stored
        r = self.run_st(self.agtermctl(0, calls), "orchestrator", "ID", "--role", "orchestrator")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(calls, [])
        self.assertEqual(self.state()["orchestrator"]["session"], "ID")

        r = self.run_st(self.agtermctl(0, calls), "coordinator", "--role", "planner")  # alias parses --role
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(calls), 1)
        calls.clear()

        r = self.run_st(self.agtermctl(0, calls), "orchestrator")  # no role: no rename
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(calls, [])
        self.assertEqual(self.state()["orchestrator"]["session"], "envS")

        before = self.state()
        for bad in (("--role", "boss"), ("--role",), ("--role", "planner", "--role", "boss")):
            r = self.run_st(self.agtermctl(0, calls), "orchestrator", *bad)
            self.assertNotEqual(r.returncode, 0)
            self.assertEqual(calls, [])
            self.assertEqual(self.state(), before)

        # a coordinator feature: one rename, the queued input has the env session and no `--role`
        from tests import test_flowy_state_inputs as inputs
        rig = inputs.Rig("setUp")
        rig.setUp()
        self.addCleanup(rig._tmp.cleanup)
        rig.save()
        home = str(rig.tmp / "home")  # the engine runs under this HOME: its device id must match the fixture's
        write_state(rig.fdir, inputs.make_state(), home=home)
        calls.clear()
        with mock.patch.object(flowy_names, "rename_current") as rename:
            code, out, err, _ = rig.call(rig.fdir, "orchestrator", "--role", "orchestrator", env=dict(self.ENV, HOME=home),
                                         play=rig.answer(rig.fdir))
        self.assertEqual(code, 0, err)
        self.assertEqual([c.args[0] for c in rename.call_args_list], [f"{inputs.FEATURE}#orchestrator"])
        self.assertEqual([e["data"] for e in rig.seen],
                         [{"op": "orchestrator", "session": "envS", "pane": "envP"}])


@unittest.skipUnless(shutil.which("yq"), "yq is required")
class FeaturePrStateTest(feature_pr.FeaturePrFixture, unittest.TestCase):
    """sync runs flowy-feature-pr; release checks that the merged feature PR covers the branch."""

    def run_state(self, *args, **env):
        return subprocess.run([str(pathlib.Path(self.script).parent / "flowy-state"), str(self.fdir), *args],
                              cwd=self.root, env=self.env(**env), capture_output=True, text=True, timeout=60)

    def partly_merged(self):
        return {"1": {"stage": "merged", "issue": 11}, "2": {"stage": "todo", "issue": 12},
                "3": {"stage": "todo", "issue": 13}}

    def test_sync_feature_pr_failure_keeps_sync_ok(self):
        self.push_branch()
        self.gh(fail_create=1)
        self.write_state(self.partly_merged(), stage="in-progress")
        r = self.run_state("sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "ok\n")
        self.assertIn("FEATURE-PR-FAILED", r.stderr)
        self.assertIn("boom", r.stderr)
        self.assertNotIn("pr", self.state())
        r = self.run_state("sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "ok\n")
        self.assertNotIn("FEATURE-PR-FAILED", r.stderr)
        self.assertEqual(self.state().get("pr"), 42)

    def test_sync_skips_feature_pr_when_env_set(self):
        self.push_branch()
        self.write_state(self.partly_merged(), stage="in-progress")
        r = self.run_state("sync", FLOWY_SYNC_NO_FEATURE_PR="1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.calls(), [])
        r = self.run_state("sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.calls("create")), 1)

    def test_sync_makes_no_gh_call_when_current(self):
        self.push_branch()
        self.write_state(pr=7, pr_issues="10,11,12")
        r = self.run_state("sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.calls(), [])
        # a reused merged PR records pr_issues, so the next sync has nothing to do
        self.gh(view={"7": "MERGED"}, head=self.head_sha())
        self.write_state(pr=7)
        r = self.run_state("sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.state().get("pr_issues"), "10,11,12")
        (self.fake / "gh.log").unlink()
        r = self.run_state("sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.calls(), [])

    def test_sync_turns_ready_pr_back_into_draft(self):
        self.push_branch()
        self.gh(view={"7": "OPEN"}, draft=False)
        self.write_state(self.partly_merged(), stage="in-progress", pr=7, pr_issues="10,11,12,13")
        r = self.run_state("sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        [ready] = self.calls("ready")
        self.assertIn("--undo", ready)
        self.assertNotIn("pr_issues", self.state())

    def test_sync_readies_recorded_draft_when_all_merged(self):
        self.push_branch()
        self.gh(view={"7": "OPEN"})
        self.write_state(pr=7)
        r = self.run_state("sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.calls("edit")), 1)
        [ready] = self.calls("ready")
        self.assertNotIn("--undo", ready)
        self.assertEqual(self.state().get("pr_issues"), "10,11,12")

    def assert_release_refused(self, message):
        before = (self.fdir / "state.json").read_bytes()  # raw-state-ok
        r = self.run_state("release")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(message, r.stdout + r.stderr)
        self.assertEqual((self.fdir / "state.json").read_bytes(), before)  # raw-state-ok

    def assert_released(self):
        r = self.run_state("release")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.state()["stage"], "released")

    def test_release_refused_with_unmerged_task_and_open_pr(self):
        self.push_branch()
        self.gh(view={"7": "OPEN"})
        self.write_state(self.partly_merged(), stage="in-progress", pr=7)
        self.assert_release_refused("feature PR #7 is OPEN")

    def test_release_refused_when_branch_ahead_of_merged_pr(self):
        old = self.head_sha()
        self.git(self.repo, "-c", "user.name=t", "-c", "user.email=t@e.x", "commit", "-q", "--allow-empty", "-m", "l")
        self.push_branch()
        self.gh(view={"7": "MERGED"}, head=old)
        self.write_state(pr=7)
        self.assert_release_refused("epic/f")

    def test_release_refused_when_ls_remote_fails(self):
        self.gh(view={"7": "MERGED"}, head=self.head_sha())
        self.write_state(pr=7)
        self.git(self.repo, "remote", "set-url", "origin", str(self.root / "gone.git"))
        self.assert_release_refused("ls-remote")

    def test_release_with_branch_at_merged_head(self):
        self.push_branch()
        self.gh(view={"7": "MERGED"}, head=self.head_sha())
        self.write_state(pr=7)
        self.assert_released()

    def test_release_with_branch_deleted(self):
        self.gh(view={"7": "MERGED"}, head=self.head_sha())
        self.write_state(pr=7)
        self.assert_released()


class ApprovalGuardTest(StateBase):
    def record(self, nid, answer):
        self.assertEqual(self.st("need", nid, "approve").returncode, 0)
        if answer is not None:
            self.assertEqual(self.st("answer", nid, answer).returncode, 0)
        self.assertEqual(self.st("done", nid).returncode, 0)
        return self.state().get("plan_approval")

    def test_done_records_approval(self):
        self.init()
        self.assertIs(self.state().get("approval_required"), True)
        self.assertNotIn("plan_approval", self.state())
        self.assertIsNone(self.record("approve-plan", None))
        self.assertIsNone(self.record("other", "reviewed r.json"))
        self.assertIsNone(self.record("approve-plan", "nope"))
        self.assertIsNone(self.record("plan-ok", "Request changes"))
        rec = self.record("plan-ok", "Approve")
        self.assertEqual((rec["need"], rec["answer"]), ("plan-ok", "Approve"))
        self.assert_iso(rec["ts"])
        st = self.state()
        del st["plan_approval"]
        write_state(self.dir, st)
        rec = self.record("approve-plan", "reviewed r.json")
        self.assertEqual((rec["need"], rec["answer"]), ("approve-plan", "reviewed r.json"))
        self.assert_iso(rec["ts"])

    def test_ai_approval_waits_for_round_cost(self):
        self.init()
        cost = self.dir / "cost"
        cost.mkdir()
        (cost / "s1.json").write_text(json.dumps({"step": "plan-approval", "session_id": "s1", "models": {"m": {"usd": 0.5}}}))
        rec = {"need": "approve-plan", "answer": "approved by claude-opus-5-5", "ts": "2026-01-01T00:00:00Z",
               "approver": "claude-opus-5-5", "review_sessions": ["s1", "s2"]}
        self.edit(lambda st: st.__setitem__("plan_approval", rec))
        r = self.st("stage", "in-progress")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("s2", r.stderr)
        self.assertNotEqual(self.state().get("stage"), "in-progress")
        (cost / "s2.plan-approval.json").write_text(json.dumps({"step": "plan-approval", "session_id": "s2", "models": {"m": {"usd": 0.7}}}))
        r = self.st("stage", "in-progress")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["stage"], "in-progress")
        self.edit(lambda st: st.__setitem__("stage", "decomposition"))
        (cost / "s2.plan-approval.json").unlink()
        (cost / "s2.json").write_text("{not json")
        r = self.st("stage", "in-progress")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("s2", r.stderr)
        self.assertEqual(self.state()["stage"], "decomposition")
        self.edit(lambda st: st.__setitem__("plan_approval", {"need": "approve-plan", "answer": "reviewed r.json",
                                                              "ts": "2026-01-01T00:00:00Z", "approver": "developer"}))
        r = self.st("stage", "in-progress")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_stage_in_progress_refused(self):
        self.init()
        r = self.refused(1, "stage", "in-progress")
        self.assertIn("approval", r.stderr)
        self.assertNotEqual(self.state()["stage"], "in-progress")
        self.record("approve-plan", "reviewed r.json")
        self.ok("stage", "in-progress")
        self.assertEqual(self.state()["stage"], "in-progress")

    def test_stage_in_progress_ok_for_automation(self):
        self.init()  # an automation-origin state built directly: init --origin needs a poll run directory
        st = self.state()
        st.pop("approval_required")
        st["origin"] = "automation"
        write_state(self.dir, st)
        self.ok("stage", "in-progress")
        self.assertEqual(self.state()["stage"], "in-progress")

    def test_old_state_not_guarded(self):
        self.init()
        st = self.state()
        self.assertIs(st.get("approval_required"), True)  # new features are guarded; old ones are not
        st.pop("approval_required")
        write_state(self.dir, st)
        self.ok("stage", "in-progress")
        self.assertEqual(self.state()["stage"], "in-progress")

    # --- AI approval (ADR 0073, task 2 of #872): `approve`, `reject`, `approval-round`, the open-review gate

    def eligible_fixture(self):
        """A plan the route rules send to `leader` (the workspace has no flowy.yaml: default lists) and a checkout for the state's repo."""
        (self.dir / "1_plan.md").write_text(ELIGIBLE_PLAN)
        (self.dir / "0_specs.md").write_text("# Specs\n\n## Open questions\n\n- q (answer: yes)\n")
        (self.ws.parent / "repo").mkdir(exist_ok=True)

    def init(self, md=None):
        StateBase.init(self, md)
        self.edit(lambda st: st.__setitem__("repo", str(self.ws.parent / "repo")))

    PLANNER = {"CLAUDE_CODE_SESSION_ID": "planner"}
    APPR = {"CLAUDE_CODE_SESSION_ID": "appr"}
    CFG = json.dumps({"timeout": 30, "max_actions": 60, "checks": ["unit"], "reviewers": ["a"]})

    def setUp(self):
        super().setUp()
        self.ws = self.dir / "ws"
        self.dir = self.ws / "features" / "f1"
        self.dir.mkdir(parents=True)
        self.eligible_fixture()
        home = self.ws.parent / "home"
        home.mkdir()
        env = mock.patch.dict(os.environ, {"HOME": str(home)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        self.spent = mock.patch.object(flowy_away, "budget_spent", autospec=True, return_value=0.0)
        self.spent.start()
        self.addCleanup(self.spent.stop)
        self.spent = flowy_away.budget_spent

    def grant(self, **over):
        now = datetime.datetime.now(datetime.timezone.utc)
        iso = lambda t: t.strftime("%Y-%m-%dT%H:%M:%SZ")
        g = {"id": "g1", "created": iso(now), "expires": iso(now + datetime.timedelta(hours=1)),
             "workspace": os.path.realpath(self.ws), "scopes": ["approve-plans"], "budget_usd": 5, "cost_baseline": 0,
             "leader": None, "rules_added": [], "approvals": []}
        g.update(over)
        flowy_away.save_grant(g)
        return g

    def grant_bytes(self):
        p = flowy_away.grant_path()
        return p.read_bytes() if p.exists() else None

    def read_grant(self):
        return json.loads(flowy_away.grant_path().read_text())

    def psha(self):
        return flowy_approval.plan_sha(self.dir)

    def edit(self, fn):
        st = self.state()
        fn(st)
        write_state(self.dir, st)

    def open_round(self, token="t1", session="appr", expect=0):
        r = self.st("approval-round", "open", "--token-hash", hashlib.sha256(token.encode()).hexdigest(),
                    "--sha", self.psha(), "--session", session, env=self.PLANNER)
        self.assertEqual(r.returncode, expect, r.stderr)
        return r

    def ready(self):
        """Grant, a plan written by session `planner` that waits for approval, round 1 open for token t1."""
        self.init()
        self.grant()
        self.ok("need", "approve-plan", "approve the plan", env=self.PLANNER)
        self.assertEqual(self.state().get("plan_authors"), ["planner"])
        self.open_round()

    def reset(self):
        shutil.rmtree(self.dir)
        self.dir.mkdir(parents=True)
        self.eligible_fixture()
        if flowy_away.grant_path().exists():
            flowy_away.grant_path().unlink()
        self.spent.return_value = 0.0

    def model_approve(self, *extra, env=None):
        return self.st("approve", "--by", "opus", "--token", "t1", *extra, env=self.APPR if env is None else env)

    def test_ai_approve_refusals(self):
        def no_grant(t):
            flowy_away.grant_path().unlink()

        def expired(t):
            t.grant(expires="2020-01-01T00:00:00Z")

        def budget(t):
            t.spent.return_value = 99.0

        def authors(value):
            return lambda t: t.edit(lambda st: st.__setitem__("plan_authors", value))

        def no_need(t):
            t.edit(lambda st: st.__setitem__("needs", []))

        def answered(t):
            t.ok("answer", "approve-plan", "reviewed r.json")

        def plan_edited(t):
            (t.dir / "1_plan.md").write_text("plan v2\n")

        def no_round(t):
            t.ok("approval-round", "fail", "1", "timeout")

        def round_two(t):
            t.ok("approval-round", "fail", "1", "timeout")
            t.open_round(token="t2")

        def coordinator(t):
            t.edit(lambda st: st.__setitem__("engine", "coordinator"))

        planner = {"CLAUDE_CODE_SESSION_ID": "planner"}
        no_session = {"CLAUDE_CODE_SESSION_ID": None}
        base = ("approve", "--by", "opus", "--token", "t1")
        cases = (  # name, setup, args, env, reason in stderr
            ("no --by", None, ("approve", "--token", "t1"), None, "approver"),
            ("developer", None, ("approve", "--by", "developer", "--token", "t1"), None, "developer"),
            ("no grant", no_grant, base, None, "grant"),
            ("expired", expired, base, None, "grant"),
            ("scope merge only", lambda t: t.grant(scopes=["merge"]), base, None, "approve-plans"),
            ("budget spent", budget, base, None, "budget"),
            ("another workspace", lambda t: t.grant(workspace="/elsewhere"), base, None, "workspace"),
            ("an author", None, base, planner, "author"),
            ("no session id", None, base, no_session, "session"),
            ("no authors", authors([]), base, None, "author"),
            ("author without id", authors([None]), base, None, "author|session"),
            ("no need", no_need, base, None, "approve-plan|need"),
            ("need answered", answered, base, None, "developer|answer"),
            ("plan edited", plan_edited, base, None, "plan|changed"),
            ("no open round", no_round, base, None, "round"),
            ("token of round 1", round_two, base, None, "token|round"),
            ("coordinator", coordinator, base, None, "developer approves"),
        )
        for name, setup, args, env, reason in cases:
            with self.subTest(name):
                self.reset()
                self.ready()
                if setup:
                    setup(self)
                before, grant_before = self.raw_state(), self.grant_bytes()
                r = self.st(*args, env=env if env is not None else self.APPR)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertRegex(r.stderr, reason)
                self.assertEqual(self.raw_state(), before)
                # flowy-state sweeps an expired grant at entry: the file is gone, the approval still refused
                self.assertEqual(self.grant_bytes(), None if name == "expired" else grant_before)
        with self.subTest("the grant ends at the write"):
            self.reset()
            self.ready()
            before, grant_before = self.raw_state(), self.grant_bytes()
            self.ok("approve", "--by", "opus", "--token", "t1", env=self.APPR)
            before = self.raw_state()
            with mock.patch.object(flowy_away, "update_grant", autospec=True, return_value=None):
                r = self.st("approval-round", "commit", "1", env=self.PLANNER)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn("grant", r.stderr)
            self.assertEqual(self.raw_state(), before)
            self.assertEqual(self.grant_bytes(), grant_before)

    def test_ai_approve_records_and_closes_need(self):
        self.ready()
        sha = self.psha()
        argv = ["approve", str(self.dir), "--by", "opus", "--token", "t1"]
        real_run = subprocess.run

        def fake_run(cmd, *a, **kw):
            cmd = list(cmd)
            i = next((k for k, c in enumerate(cmd) if os.path.basename(str(c)) == "flowy-state"), None)
            if i is None:
                return real_run(cmd, *a, **kw)
            return run_state(cmd[i + 1], *cmd[i + 2:], env=dict(os.environ), clock=FakeClock())

        with mock.patch.dict(os.environ, self.APPR), mock.patch.object(subprocess, "run", side_effect=fake_run):
            code = flowy_away.main(argv)
        self.assertEqual(code, 0)
        self.assertNotIn("plan_approval", self.state())  # staged only: nothing is authorized yet
        self.assertEqual(self.read_grant()["approvals"], [])
        self.ok("approval-round", "commit", "1", env=self.PLANNER)
        st = self.state()
        rec = st["plan_approval"]
        self.assertEqual((rec["approver"], rec["plan_sha"], rec["review_sessions"], rec["need"]),
                         ("opus", sha, ["appr"], "approve-plan"))
        self.assert_iso(rec["ts"])
        self.assertNotIn("approve-plan", [n["id"] for n in st["needs"]])
        self.assertEqual(st["away_review"], {"open": False, "rounds": []})
        approvals = self.read_grant()["approvals"]
        self.assertEqual(len(approvals), 1)
        self.assertEqual({k: approvals[0].get(k) for k in ("feature", "approver", "plan_sha")},
                         {"feature": "f1", "approver": "opus", "plan_sha": sha})
        self.assertTrue(approvals[0].get("ts"))
        self.ok("done", "approve-plan")
        self.assertEqual(self.state()["plan_approval"], rec)

    def test_leader_approve(self):
        leader = {"CLAUDE_CODE_SESSION_ID": "L"}

        def lead(env=leader, sha=None):
            return self.st("approve", "--by", "leader", "--sha", sha or self.psha(), env=env)

        def refuse(name, r):
            self.assertEqual(r.returncode, 1, f"{name}: {r.stdout}{r.stderr}")

        def failed_rounds(n, how):
            for k in range(1, n + 1):
                self.open_round(token=f"t{k}")
                if how == "fail":
                    self.ok("approval-round", "fail", str(k), "timeout")
                else:
                    self.ok("reject", "--by", "opus", "--token", f"t{k}", "--review", f"reviews/plan-{k}.json",
                            env=self.APPR)

        with mock.patch.object(flowy_approval, "round_limit", autospec=True, return_value=2):
            for name, over, env, sha, how in (
                    ("no leader named", {"leader": None}, leader, None, None),
                    ("another session", {"leader": "L"}, {"CLAUDE_CODE_SESSION_ID": "X"}, None, None),
                    ("wrong sha", {"leader": "L"}, leader, "0" * 64, None),
                    ("round limit failed", {"leader": "L"}, leader, None, "fail"),
                    ("round limit rejected", {"leader": "L"}, leader, None, "reject")):
                with self.subTest(name):
                    self.reset()
                    self.init()
                    self.grant(**over)
                    self.ok("need", "approve-plan", "approve the plan", env=self.PLANNER)
                    if how:
                        failed_rounds(2, how)
                    before, grant_before = self.raw_state(), self.grant_bytes()
                    refuse(name, lead(env, sha))
                    self.assertEqual(self.raw_state(), before)
                    self.assertEqual(self.grant_bytes(), grant_before)
            with self.subTest("the leader approves"):
                self.reset()
                self.init()
                self.grant(leader="L")
                self.ok("need", "approve-plan", "approve the plan", env=self.PLANNER)
                self.assertEqual(lead().returncode, 0)
                st = self.state()
                self.assertEqual(st["plan_approval"]["approver"], "leader")
                self.assertEqual(st["plan_approval"]["review_sessions"], [])
                self.assertNotIn("approve-plan", [n["id"] for n in st["needs"]])
                self.assertEqual(self.read_grant()["approvals"][0]["approver"], "leader")

    def test_open_review_blocks_todo_starts(self):
        self.init()
        self.grant()
        self.approve()
        self.reg(1, 2)
        v1 = self.state()["plan_approval"]
        self.ok("need", "approve-plan", "approve the plan again", env=self.PLANNER)
        self.open_round()
        for args in (("done", "approve-plan"), ("stage", "in-progress"), ("flow-start", "1", "--config", self.CFG)):
            with self.subTest(args[0]):
                r = self.refused(1, *args)
                self.assertIn("review", r.stderr)
        self.ok("reject", "--by", "opus", "--token", "t1", "--review", "reviews/plan-2.json", env=self.APPR)
        st = self.state()
        self.assertEqual((st["away_review"]["rounds"][0]["status"], st["away_review"]["rounds"][0]["review"]),
                         ("rejected", "reviews/plan-2.json"))
        self.assertIs(st["away_review"]["open"], True)
        need = self.need("approve-plan")
        self.assertNotIn("answer", need)
        self.assertEqual(st["plan_approval"], v1)

    def test_rounds_survive_until_approval(self):
        self.init()
        self.grant()
        self.ok("need", "approve-plan", "approve the plan", env=self.PLANNER)
        self.assertEqual(self.open_round().stdout.strip(), "1")
        self.ok("approval-round", "fail", "1", "timeout")
        self.st("need", "approve-plan", "approve the plan again", env=self.PLANNER)
        (self.dir / "1_plan.md").write_text("plan v2\n")
        flowy_away.grant_path().unlink()
        self.grant()
        self.assertEqual(self.open_round(token="t2").stdout.strip(), "2")
        rounds = self.state()["away_review"]["rounds"]
        self.assertEqual([r["n"] for r in rounds], [1, 2])
        self.assertEqual(rounds[0]["status"], "failed")
        self.assertIn("timeout", rounds[0]["reason"])
        self.ok("answer", "approve-plan", "reviewed r.json")
        self.ok("done", "approve-plan")
        st = self.state()
        self.assertEqual(st["plan_approval"]["approver"], "developer")
        self.assertNotIn("review_sessions", st["plan_approval"])
        self.assertEqual(st["away_review"], {"open": False, "rounds": []})
        self.ok("stage", "in-progress")

    def test_round_limit_and_blank_values(self):
        self.init()
        self.grant()
        self.ok("need", "approve-plan", "approve the plan", env=self.PLANNER)
        for blank in ("", "  "):
            with self.subTest(session=blank):
                r = self.st("approval-round", "open", "--token-hash", "h", "--sha", self.psha(), "--session", blank,
                            env=self.PLANNER)
                self.assertEqual(r.returncode, 1, r.stderr)
        for _ in range(2):
            self.open_round()
            self.ok("approval-round", "fail", str(len(self.state()["away_review"]["rounds"])), "timeout")
        with self.subTest("a third round"):
            self.refused(1, "approval-round", "open", "--token-hash", "h", "--sha", self.psha(), "--session", "appr",
                         env=self.PLANNER)
        with self.subTest("a blank approver"):
            self.refused(1, "approve", "--by", "  ", "--token", "t1", env=self.APPR)

    def test_approval_round_commands(self):
        self.init()
        self.grant()
        h, sha = hashlib.sha256(b"t1").hexdigest(), self.psha()
        opn = ("approval-round", "open", "--token-hash", h, "--sha", sha, "--session", "appr")
        with self.subTest("show of a fresh state"):
            r = self.refused(0, "approval-round", "show")
            self.assertEqual(json.loads(r.stdout), {"open": False, "rounds": []})
        with self.subTest("no need"):
            self.refused(1, *opn, env=self.PLANNER)
        self.ok("need", "approve-plan", "approve the plan", env=self.PLANNER)
        with self.subTest("no grant"):
            keep = self.grant_bytes()
            flowy_away.grant_path().unlink()
            self.refused(1, *opn, env=self.PLANNER)
            flowy_away.grant_path().write_bytes(keep)
        with self.subTest("a valid open prints the number"):
            r = self.ok(*opn, env=self.PLANNER)
            self.assertEqual(r.stdout.strip(), "1")
        with self.subTest("a round is open"):
            self.refused(1, *opn, env=self.PLANNER)
        with self.subTest("fail of a missing round"):
            self.refused(1, "approval-round", "fail", "9", "x")
        with self.subTest("show"):
            r = self.refused(0, "approval-round", "show")
            shown = json.loads(r.stdout)
            self.assertEqual(shown, self.state()["away_review"])
            self.assertEqual((shown["open"], shown["rounds"][0]["n"], shown["rounds"][0]["status"]), (True, 1, "open"))

    def test_staged_verdict_is_recorded_only_by_commit(self):
        self.ready()
        self.ok("approve", "--by", "opus", "--token", "t1", env=self.APPR)
        st = self.state()
        self.assertNotIn("plan_approval", st)
        self.assertEqual(st["away_review"]["rounds"][0]["status"], "open")
        self.assertIn("approve-plan", [n["id"] for n in st["needs"]])
        with self.subTest("a failed round drops the staged verdict"):
            self.ok("approval-round", "fail", "1", "timeout")
            self.assertNotIn("staged", self.state()["away_review"]["rounds"][0])
            self.refused(1, "approval-round", "commit", "1", env=self.PLANNER)
            self.assertNotIn("plan_approval", self.state())
        with self.subTest("the plan changed after staging"):
            self.open_round(token="t2")
            self.ok("approve", "--by", "opus", "--token", "t2", env=self.APPR)
            (self.dir / "1_plan.md").write_text("plan v2\n")
            r = self.refused(1, "approval-round", "commit", "2", env=self.PLANNER)
            self.assertRegex(r.stderr, "changed")
            self.assertNotIn("plan_approval", self.state())

    def test_missing_round_cost_blocks_start(self):
        self.ready()
        self.reg(1)
        self.ok("approve", "--by", "opus", "--token", "t1", env=self.APPR)
        self.ok("approval-round", "commit", "1", env=self.PLANNER)
        self.assertEqual(self.state()["plan_approval"]["review_sessions"], ["appr"])
        with mock.patch.object(flowy_approval, "round_cost_recorded", autospec=True, return_value=False):
            for args in (("stage", "in-progress"), ("flow-start", "1", "--config", self.CFG)):
                with self.subTest("uncosted", cmd=args[0]):
                    r = self.refused(1, *args)
                    self.assertIn("appr", r.stderr)
            with self.subTest("claim-next"):
                with mock.patch.object(flowy_schedule_inputs, "runner", return_value="tick"), \
                        mock.patch.object(flowy_schedule_inputs, "cap", return_value=2), \
                        mock.patch.object(flowy_schedule_inputs, "live_models", return_value=[]):
                    r = self.st("claim-next", env={"FLOWY_NOTIFY": "off"})
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(json.loads(r.stdout), [])
                st = self.state()
                self.assertNotIn("run", st["tasks"]["1"])
                self.assertNotIn("refused", json.dumps(st["tasks"]["1"]))
        with mock.patch.object(flowy_approval, "round_cost_recorded", autospec=True, return_value=True):
            for args in (("stage", "in-progress"), ("flow-start", "1", "--config", self.CFG)):
                with self.subTest("costed", cmd=args[0]):
                    self.ok(*args)
        with self.subTest("developer approval"):
            self.reset()
            self.init()
            self.approve()
            with mock.patch.object(flowy_approval, "round_cost_recorded", autospec=True, return_value=False):
                self.ok("stage", "in-progress")


class OriginTest(unittest.TestCase):
    # the poll-marker test of `init --origin automation`; helpers reused as in InitOriginTests
    def setUp(self):
        StateTest.setUp(self)
        self.ws = self.dir
        self.dir = self.ws / "features" / "F"  # <ws>/features/<F>: the marker is checked against <ws>
        self.dir.mkdir(parents=True)

    st = StateTest.st
    state = StateTest.state
    init = StateTest.init

    def marker_env(self):
        run = self.ws / "automation" / "runs" / "7"
        run.mkdir(parents=True, exist_ok=True)
        return {"FLOWY_AUTOMATION_RUN": str(run)}

    def test_origin_needs_poll_marker(self):
        elsewhere = self.dir / "elsewhere"
        elsewhere.mkdir()
        missing = self.ws / "automation" / "runs" / "9"
        other = self.ws / "wsB"  # a foreign workspace with a valid run dir
        (other / "automation" / "runs" / "1").mkdir(parents=True)
        (self.ws / "automation" / "runs").mkdir(parents=True, exist_ok=True)
        for env in ({"FLOWY_AUTOMATION_RUN": None},
                    {"FLOWY_AUTOMATION_RUN": str(elsewhere)},
                    {"FLOWY_AUTOMATION_RUN": str(missing)},
                    {"FLOWY_AUTOMATION_RUN": str(other / "automation" / "runs" / "1")},
                    {"FLOWY_AUTOMATION_RUN": str(self.ws / "automation" / "runs" / "..")}):
            r = self.st("init", "--title", "Demo", "--origin", "automation", env=env)
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertIn("FLOWY_AUTOMATION_RUN", r.stderr)
            self.assertFalse((self.dir / "state.json").exists())


class InitOriginTests(unittest.TestCase):
    # reuse StateTest's helpers without inheriting (and rerunning) its tests
    def setUp(self):
        StateTest.setUp(self)
        self.ws = self.dir
        self.dir = self.ws / "features" / "F"  # <ws>/features/<F>: the marker is checked against <ws>
        self.dir.mkdir(parents=True)

    st = StateTest.st
    state = StateTest.state
    init = StateTest.init

    def marker_env(self):
        run = self.ws / "automation" / "runs" / "7"
        run.mkdir(parents=True, exist_ok=True)
        return {"FLOWY_AUTOMATION_RUN": str(run)}

    def test_origin_persisted(self):
        r = self.st("init", "--title", "Demo", "--origin", "automation", env=self.marker_env())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["origin"], "automation")

    def test_unknown_origin_rejected(self):
        r = self.st("init", "--title", "Demo", "--origin", "Automation")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.dir / "state.json").exists())
        self.init()
        before = self.state()
        r = self.st("init", "--origin", "bogus")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.state(), before)
        self.assertNotIn("origin", self.state())

    def test_origin_rejected_on_existing_manual_state(self):
        self.init()
        before = self.state()
        r = self.st("init", "--origin", "automation", env=self.marker_env())
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("without origin automation", r.stderr)
        self.assertEqual(self.state(), before)
        self.assertNotIn("origin", self.state())

    def test_origin_malformed_args_rejected(self):
        r = self.st("init", "--title", "Demo", "--origin")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.dir / "state.json").exists())
        r = self.st("init", "--origin", "bogus", "--origin", "automation")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.dir / "state.json").exists())
        r = self.st("init", "--origin", "automation", "--origin", "automation")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.dir / "state.json").exists())

    def test_origin_without_marker_refused_on_existing_feature(self):
        self.init()
        r = self.st("init", "--origin", "automation", env={"FLOWY_AUTOMATION_RUN": None})
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("FLOWY_AUTOMATION_RUN", r.stderr)

    def test_origin_kept_on_resume_init(self):
        r = self.st("init", "--title", "Demo", "--origin", "automation", env=self.marker_env())
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.st("init", "--budget", "5")
        self.assertEqual(r.returncode, 0, r.stderr)
        st = self.state()
        self.assertEqual(st["origin"], "automation")
        self.assertEqual(st["budget_usd"], 5.0)


class ApprovalMarksTest(StateBase):
    """Marks of an AI-approved plan (ADR 0073, task 5 of #872): helpers, the label and the review file."""

    PLANNER = ApprovalGuardTest.PLANNER
    APPR = ApprovalGuardTest.APPR
    grant = ApprovalGuardTest.grant
    open_round = ApprovalGuardTest.open_round
    ready = ApprovalGuardTest.ready
    psha = ApprovalGuardTest.psha
    eligible_fixture = ApprovalGuardTest.eligible_fixture
    init = ApprovalGuardTest.init

    def ok(self, *args, env=None):
        r = self.st(*args, env=env)
        self.assertEqual(r.returncode, 0, f"{args}: {r.stderr}")
        return r

    def setUp(self):
        super().setUp()
        self.ws = self.dir / "ws"
        self.dir = self.ws / "features" / "f1"
        self.dir.mkdir(parents=True)
        self.eligible_fixture()
        home = self.ws.parent / "home"
        home.mkdir()
        env = mock.patch.dict(os.environ, {"HOME": str(home)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        spent = mock.patch.object(flowy_away, "budget_spent", autospec=True, return_value=0.0)
        spent.start()
        self.addCleanup(spent.stop)

    def edit(self, fn):
        st = self.state()
        fn(st)
        write_state(self.dir, st)

    def test_mark_helpers(self):
        line = "Plan approved by opus, not by a human"
        for name, st, who in (("no plan_approval", {}, None),
                              ("no approver", {"plan_approval": {"need": "approve-plan"}}, None),
                              ("developer", {"plan_approval": {"approver": "developer"}}, None),
                              ("leader", {"plan_approval": {"approver": "leader"}}, "leader"),
                              ("model", {"plan_approval": {"approver": "opus"}}, "opus")):
            with self.subTest(name):
                self.assertEqual(flowy_approval.ai_approver(st), who)
        ai = {"plan_approval": {"approver": "opus"}}
        with self.subTest("body"):
            once = flowy_approval.marked_body("Closes #1", ai)
            self.assertEqual(once, "Closes #1\n\n" + line)
            self.assertEqual(flowy_approval.marked_body(once, ai), once)
            self.assertEqual(once.count(line), 1)
            for st in ({}, {"plan_approval": {"approver": "developer"}}):
                self.assertEqual(flowy_approval.marked_body("Closes #1", st), "Closes #1")
        (self.dir / "1_plan.md").write_text("plan v1\n")
        sha = flowy_approval.plan_sha(self.dir)
        for name, stored, changed in (("equal", sha, False), ("different", "0" * 64, True), ("none", None, False)):
            with self.subTest("plan_changed " + name):
                pa = {"approver": "opus"}
                if stored:
                    pa["plan_sha"] = stored
                self.assertIs(flowy_approval.plan_changed(self.dir, {"plan_approval": pa}), changed)

    def test_ai_approve_labels_and_writes_review_file(self):
        self.ready()
        reviews = self.dir / "reviews"
        reviews.mkdir()
        old = '{"files": [], "submitted": "2026-01-01T00:00:00Z"}\n'
        (reviews / "plan-1.json").write_text(old)
        with mock.patch.object(flowy_labels, "apply_label", autospec=True, return_value=(True, "ok")) as label:
            r = self.st("approve", "--by", "opus", "--token", "wrong", env=self.APPR)
            self.assertNotEqual(r.returncode, 0)
            label.assert_not_called()
            self.assertEqual(sorted(p.name for p in reviews.iterdir()), ["plan-1.json"])
            r = self.st("approve", "--by", "opus", "--token", "t1", env=self.APPR)
            self.assertEqual(r.returncode, 0, r.stderr)
            label.assert_not_called()
            self.ok("approval-round", "commit", "1", env=self.PLANNER)
            self.assertEqual(label.call_count, 1)
            self.assertEqual(label.call_args.args[2], "plan-ai-approved")
        self.assertEqual((reviews / "plan-1.json").read_text(), old)
        rec = json.loads((reviews / "plan-2.json").read_text())
        self.assertEqual(rec["approver"], "opus")
        self.assertEqual(rec["files"], [])
        self.assertIn("submitted", rec)
        self.assertEqual(self.state()["plan_approval"]["approver"], "opus")


class ApprovalRouteTest(StateBase):
    """Routing of AI plan approvals (task 1 of #878; ADR 0074): refusals by route, the round's session."""

    PLANNER = ApprovalGuardTest.PLANNER
    APPR = ApprovalGuardTest.APPR
    LEADER = {"CLAUDE_CODE_SESSION_ID": "L"}
    grant = ApprovalGuardTest.grant
    read_grant = ApprovalGuardTest.read_grant
    grant_bytes = ApprovalGuardTest.grant_bytes
    open_round = ApprovalGuardTest.open_round
    ready = ApprovalGuardTest.ready
    psha = ApprovalGuardTest.psha
    edit = ApprovalGuardTest.edit
    init = ApprovalGuardTest.init
    eligible_fixture = ApprovalGuardTest.eligible_fixture
    reset = ApprovalGuardTest.reset

    def ok(self, *args, env=None):
        r = self.st(*args, env=env)
        self.assertEqual(r.returncode, 0, f"{args}: {r.stderr}")
        return r

    def setUp(self):
        super().setUp()
        self.ws = self.dir / "ws"
        self.dir = self.ws / "features" / "f1"
        self.dir.mkdir(parents=True)
        self.eligible_fixture()
        home = self.ws.parent / "home"
        home.mkdir()
        env = mock.patch.dict(os.environ, {"HOME": str(home)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        self.spent = mock.patch.object(flowy_away, "budget_spent", autospec=True, return_value=0.0)
        self.spent.start()
        self.addCleanup(self.spent.stop)
        self.spent = flowy_away.budget_spent

    def plan(self, plan):
        (self.dir / "1_plan.md").write_text(plan)

    def refusal(self, r, route):
        """Exit 1, the route and every fired rule named in the message; returns the rules."""
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(route, r.stderr)
        rules = flowy_route.route(self.dir, self.read_grant())[1]
        self.assertTrue(rules, "the route fired no rule")
        for rule in rules:
            self.assertIn(rule, r.stderr)
        return rules

    def test_approve_refused_by_route(self):
        medium = with_fact(ELIGIBLE_PLAN, "risk: low", "risk: medium")
        developer = with_fact(ELIGIBLE_PLAN, "developer_only: none", "developer_only: task")
        with self.subTest("leader approve on the plan_approver route"):
            self.init()
            self.grant(leader="L")
            self.ok("need", "approve-plan", "approve the plan", env=self.PLANNER)
            self.plan(medium)
            before, grant_before = self.raw_state(), self.grant_bytes()
            r = self.st("approve", "--by", "leader", "--sha", self.psha(), env=self.LEADER)
            self.refusal(r, "plan_approver")
            self.assertEqual(self.raw_state(), before)
            self.assertEqual(self.grant_bytes(), grant_before)
        with self.subTest("leader approve on the leader route"):
            self.reset()
            self.init()
            self.grant(leader="L")
            self.ok("need", "approve-plan", "approve the plan", env=self.PLANNER)
            r = self.st("approve", "--by", "leader", "--sha", self.psha(), env=self.LEADER)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.state()["plan_approval"]["approver"], "leader")
        with self.subTest("leader approve on the developer route"):
            self.reset()
            self.init()
            self.grant(leader="L")
            self.ok("need", "approve-plan", "approve the plan", env=self.PLANNER)
            self.plan(developer)
            self.refusal(self.st("approve", "--by", "leader", "--sha", self.psha(), env=self.LEADER), "developer")
            self.assertNotIn("plan_approval", self.state())
        with self.subTest("model approve on the plan_approver route"):
            self.reset()
            self.ready()
            self.plan(medium)
            self.edit(lambda st: st["away_review"]["rounds"][0].__setitem__("sha", self.psha()))
            r = self.st("approve", "--by", "opus", "--token", "t1", env=self.APPR)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.state()["away_review"]["rounds"][0]["staged"]["by"], "opus")
        with self.subTest("model approve on the developer route"):
            self.reset()
            self.ready()
            self.plan(developer)
            self.edit(lambda st: st["away_review"]["rounds"][0].__setitem__("sha", self.psha()))
            before = self.raw_state()
            self.refusal(self.st("approve", "--by", "opus", "--token", "t1", env=self.APPR), "developer")
            self.assertEqual(self.raw_state(), before)
        with self.subTest("model reject on the developer route"):
            r = self.st("reject", "--by", "opus", "--token", "t1", "--review", "reviews/plan-1.json", env=self.APPR)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.state()["away_review"]["rounds"][0]["status"], "rejected")
        with self.subTest("a route that changed after staging refuses the commit"):
            self.reset()
            self.ready()
            self.ok("approve", "--by", "opus", "--token", "t1", env=self.APPR)
            self.spent.return_value = 4.5  # the grant has 0.5 USD left, the plan budget is 2: the budget rule fires
            r = self.st("approval-round", "commit", "1", env=self.PLANNER)
            self.refusal(r, "developer")
            self.assertNotIn("plan_approval", self.state())
        with self.subTest("a developer approval is never refused by routing"):
            self.reset()
            self.init()
            self.grant()
            self.plan(developer)
            self.approve()
            self.assertEqual(self.state()["plan_approval"]["approver"], "developer")

    def test_token_needs_round_session(self):
        self.ready()
        st = self.state()
        for reject in (False, True):
            with self.subTest(reject=reject, session="other"):
                msg = flowy_approval.ai_approve_refusal(self.dir, st, "opus", token="t1", session="other", reject=reject)
                self.assertIsNotNone(msg)
                self.assertRegex(msg, "session")
            with self.subTest(reject=reject, session="the round's"):
                self.assertIsNone(flowy_approval.ai_approve_refusal(
                    self.dir, st, "opus", token="t1", session="appr", reject=reject))
        other = {"CLAUDE_CODE_SESSION_ID": "other"}
        before = self.raw_state()
        with self.subTest("approve from another session"):
            r = self.st("approve", "--by", "opus", "--token", "t1", env=other)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertRegex(r.stderr, "session")
            self.assertEqual(self.raw_state(), before)
        with self.subTest("reject from another session"):
            r = self.st("reject", "--by", "opus", "--token", "t1", "--review", "reviews/plan-1.json", env=other)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertEqual(self.raw_state(), before)
        with self.subTest("the round's session approves"):
            self.ok("approve", "--by", "opus", "--token", "t1", env=self.APPR)


class DecisionLogTest(StateBase):
    """Every recorded plan approval appends one line to answers.jsonl (task 2 of #878; ADR 0074)."""

    FIELDS = {"kind", "question", "fingerprint", "answer", "by", "confidence", "scope", "ts", "held", "route", "rules",
              "cost_usd"}
    PLANNER = ApprovalGuardTest.PLANNER
    APPR = ApprovalGuardTest.APPR
    LEADER = {"CLAUDE_CODE_SESSION_ID": "L"}
    grant = ApprovalGuardTest.grant
    open_round = ApprovalGuardTest.open_round
    psha = ApprovalGuardTest.psha
    edit = ApprovalGuardTest.edit
    init = ApprovalGuardTest.init
    eligible_fixture = ApprovalGuardTest.eligible_fixture
    reset = ApprovalGuardTest.reset
    ok = ApprovalRouteTest.ok

    def setUp(self):
        super().setUp()
        self.ws = self.dir / "ws"
        self.dir = self.ws / "features" / "f1"
        self.dir.mkdir(parents=True)
        self.eligible_fixture()
        home = self.ws.parent / "home"
        home.mkdir()
        env = mock.patch.dict(os.environ, {"HOME": str(home)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CLAUDE_CODE_SESSION_ID", None)
        spent = mock.patch.object(flowy_away, "budget_spent", autospec=True, return_value=0.0)
        spent.start()
        self.addCleanup(spent.stop)
        self.spent = flowy_away.budget_spent

    def lines(self):
        p = self.dir / "answers.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def one(self):
        recs = self.lines()
        self.assertEqual(len(recs), 1, recs)
        return recs[0]

    def developer_done(self):
        self.ok("need", "approve-plan", "approve 1_plan.md", env=self.PLANNER)
        self.ok("answer", "approve-plan", "reviewed r.json")
        return self.st("done", "approve-plan")

    def test_decision_logged_per_approver(self):
        with self.subTest("developer done"):
            self.init()
            self.assertEqual(self.developer_done().returncode, 0)
            rec = self.one()
            self.assertEqual(set(rec), self.FIELDS)
            self.assertEqual((rec["kind"], rec["question"], rec["answer"], rec["by"], rec["scope"]),
                             ("plan-approval", "approve 1_plan.md", "approved", "developer", "feature"))
            self.assertEqual(rec["fingerprint"], self.psha())
            self.assertEqual((rec["confidence"], rec["held"], rec["cost_usd"]), (None, None, None))
            self.assertEqual((rec["route"], rec["rules"]), flowy_route.route(self.dir, None))
            self.assertTrue(rec["ts"])
            self.assertEqual(self.st("done", "approve-plan").returncode, 0)  # a second done adds no line
            self.assertEqual(len(self.lines()), 1)
        with self.subTest("leader approve"):
            self.reset()
            self.init()
            self.grant(leader="L")
            self.ok("need", "approve-plan", "approve 1_plan.md", env=self.PLANNER)
            self.ok("approve", "--by", "leader", "--sha", self.psha(), env=self.LEADER)
            rec = self.one()
            self.assertEqual(set(rec), self.FIELDS)
            self.assertEqual((rec["answer"], rec["by"], rec["route"], rec["rules"]), ("approved", "leader", "leader", []))
            self.assertEqual(rec["fingerprint"], self.psha())
            self.assertIsNone(rec["cost_usd"])
        with self.subTest("model commit"):
            self.reset()
            self.init()
            self.grant()
            self.ok("need", "approve-plan", "approve 1_plan.md", env=self.PLANNER)
            self.open_round()
            (self.dir / "cost").mkdir()
            (self.dir / "cost" / "appr.json").write_text(
                json.dumps({"step": "plan-approval", "session_id": "appr", "models": {"m": {"usd": 0.5}, "n": {"usd": 0.25}}}))
            self.ok("approve", "--by", "opus", "--token", "t1", env=self.APPR)
            self.assertEqual(self.lines(), [])  # staged only: nothing is decided yet
            self.ok("approval-round", "commit", "1", env=self.PLANNER)
            rec = self.one()
            self.assertEqual(set(rec), self.FIELDS)
            self.assertEqual((rec["answer"], rec["by"], rec["route"], rec["rules"]), ("approved", "opus", "leader", []))
            self.assertEqual(rec["cost_usd"], 0.75)
            self.assertEqual(rec["fingerprint"], self.psha())

    def test_approval_recorded_when_log_fails(self):
        self.init()
        (self.dir / "answers.jsonl").mkdir()
        r = self.developer_done()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["plan_approval"]["approver"], "developer")
        self.assertIn("answers.jsonl", r.stderr)
        self.assertTrue((self.dir / "answers.jsonl").is_dir())


class WorkspaceRepoTest(StateBase):
    """A reader of a feature in a registered workspace gets the repo of the workspace, not the one in state.json."""

    def test_show_uses_workspace_repo(self):
        fdir, env, _ = self._setup_workspace("myws", "feat")
        ws = fdir.parent.parent
        a, b = self.dir / "a", self.dir / "b"
        a.mkdir()
        b.mkdir()
        (ws / "flowy.yaml").write_text(f"name: myws\nengine: model\nrepo: {a}\n")
        (ws / "flowy.local.yaml").write_text(f"repo: {b}\n")
        (fdir / "state.md").write_text(MD)
        r = self._run_raw("myws", "feat", "init", "--title", "Demo", env=env, cwd=str(self.dir))
        self.assertEqual(r.returncode, 0, r.stderr)
        st = read_state(fdir)
        st["repo"] = "/old/x"
        write_state(fdir, st)
        r = self._run_raw("myws", "feat", "show", env=env, cwd=str(self.dir))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["repo"], str(b.resolve()))
        (ws / "flowy.local.yaml").unlink()
        r = self._run_raw("myws", "feat", "show", env=env, cwd=str(self.dir))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["repo"], str(a.resolve()))


def git(cwd, *args):
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True,
                       env=dict(os.environ, GIT_AUTHOR_NAME="t", GIT_AUTHOR_EMAIL="t@t", GIT_COMMITTER_NAME="t",
                                GIT_COMMITTER_EMAIL="t@t"))
    assert r.returncode == 0, r.stderr
    return r.stdout


class LocalFileTest(StateBase):
    """The real flowy-state process on an old state.json of this device (AC-4)."""

    def test_old_state_of_this_device_migrates_on_write(self):
        fdir, env, _ = self._setup_workspace("myws", "feat")
        ws = fdir.parent.parent
        repo = self.dir / "repo"
        repo.mkdir()
        git(repo, "init", "-q")
        git(repo, "commit", "-q", "--allow-empty", "-m", "x")
        wt = self.dir / "wt"
        git(repo, "worktree", "add", "-q", "-b", "side", str(wt))
        (ws / "flowy.yaml").write_text(f"name: myws\nengine: model\nrepo: {repo}\n")
        old = {"feature": "feat", "stage": "in-progress", "repo": str(wt),
               "orchestrator": {"session": "OS", "pane": "OP"}, "orchestrator_since": "2026-01-01T00:00:00",
               "tasks": {"1": {"stage": "todo", "session": "TS", "worktree": "/some/wt"}},
               "needs": [{"id": "q1", "text": "t", "to": "A:B", "reply": "board", "options": [], "task": None,
                          "created": "2026-01-01T00:00:00"}]}
        (fdir / "state.json").write_text(json.dumps(old, indent=1) + "\n")  # raw-state-ok
        (fdir / ".run").mkdir()
        (fdir / ".run" / "sessions.jsonl").write_text("{}\n")
        (fdir / "state.md").write_text(MD)

        def show():
            r = self._run_raw("myws", "feat", "show", env=env, cwd=str(self.dir))
            self.assertEqual(r.returncode, 0, r.stderr)
            st = json.loads(r.stdout)
            return st["tasks"]["1"].get("session"), st["tasks"]["1"].get("worktree"), st["needs"][0].get("to")

        first = show()
        self.assertEqual(first, ("TS", "/some/wt", "A:B"))
        r = self._run_raw("myws", "feat", "task", "1", "stage=todo", env=env, cwd=str(self.dir))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(show(), first)
        raw = read_shared(fdir)
        for key in ("repo", "orchestrator", "orchestrator_since"):
            self.assertNotIn(key, raw)
        self.assertNotIn("session", raw["tasks"]["1"])
        self.assertNotIn("worktree", raw["tasks"]["1"])
        self.assertNotIn("to", raw["needs"][0])
        local = read_local(fdir)
        self.assertEqual(local["tasks"]["1"], {"session": "TS", "worktree": "/some/wt"})
        self.assertEqual(local["needs"]["q1"]["to"], "A:B")
        self.assertEqual(local["orchestrator"]["session"], "OS")
        self.assertEqual(local["dir"], os.path.realpath(fdir))
        self.assertRegex(local["device"], r"^[0-9a-f]{32}$")


if __name__ == "__main__":
    unittest.main()
