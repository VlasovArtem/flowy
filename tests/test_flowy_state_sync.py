"""bin/flowy-state sync: reconcile state.json with GitHub PR facts and agterm liveness (subprocess, fake gh/agtermctl)."""
import fcntl
import json
import os
import pathlib
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from tests.helpers import BIN
from tests.test_flowy_docs import load_state_module

sys.path.insert(0, str(BIN))
from flowy_notify import new_items  # noqa: E402

SCRIPT = str(BIN / "flowy-state")
OLD = "2026-01-01T00:00:00"

FAKE_GH = """#!/usr/bin/env python3
import json, os, subprocess, sys, time
d = os.environ["FAKE_DIR"]
open(os.path.join(d, "gh_called"), "a").close()
cfg = json.load(open(os.path.join(d, "gh.json")))
pr = sys.argv[3] if sys.argv[1:3] == ["pr", "view"] else "?"
with open(os.path.join(d, "gh_calls.jsonl"), "a") as log:
    log.write(json.dumps({"pr": pr, "gh_token": os.environ.get("GH_TOKEN")}) + "\\n")
with open(os.path.join(d, "gh_meta.jsonl"), "a") as log:
    lock_free = None
    if os.environ.get("FAKE_LOCKFILE"):
        import fcntl
        with open(os.environ["FAKE_LOCKFILE"], "a") as lf:
            try:
                fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
                lock_free = True
            except OSError:
                lock_free = False
    log.write(json.dumps({"pr": pr, "args": sys.argv[1:], "cwd": os.path.realpath(os.getcwd()),
                          "gh_token": os.environ.get("GH_TOKEN"), "lock_free": lock_free}) + "\\n")
c = cfg.get(pr, {})
if c.get("run"):
    subprocess.run(c["run"], check=True)
if c.get("sleep"):
    time.sleep(c["sleep"])
if c.get("rc"):
    print(c.get("stderr", "boom"), file=sys.stderr)
    sys.exit(c["rc"])
print(json.dumps(c.get("out", {})))
"""

FAKE_AGTERMCTL = """#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE_DIR"]
with open(os.path.join(d, "agterm_calls.jsonl"), "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
if os.path.exists(os.path.join(d, "agterm_fail")):
    sys.exit(1)
if sys.argv[1:3] == ["window", "list"]:
    print(json.dumps({"result": {"windows": []}}))
elif sys.argv[1] == "tree":
    ids = json.load(open(os.path.join(d, "sessions.json")))
    print(json.dumps({"result": {"tree": {"workspaces": [{"sessions": [{"id": i} if isinstance(i, str) else i for i in ids]}]}}}))
else:
    sys.exit(1)
"""


def md_for(rows, extra=""):
    table = "".join(f"| {n} | {stage} | - | {pr} | - | - | - | - |\n" for n, stage, pr in rows)
    return ("# State: demo\n\nPhase: running\n\n"
            "| Task | Phase | Branch | PR | Validation | Review | Cost | Note |\n|---|---|---|---|---|---|---|---|\n"
            + table + "\n## AC → task\n| AC | Task |\n|---|---|\n| AC-2 | 1 |\n\n"
            "## Verify checklist\n- [ ] `result.md` read\n\n## Next\nRun   task 2 and\nkeep  odd   spacing.\n" + extra)


class SyncTest(unittest.TestCase):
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
        self.gh({})
        self.sessions([])

    # helpers
    def gh(self, cfg):
        (self.fake / "gh.json").write_text(json.dumps(cfg))

    def sessions(self, ids):
        (self.fake / "sessions.json").write_text(json.dumps(ids))

    def write_state(self, tasks, stage="in-progress", md=None, repo="default"):
        repo = str(self.dir) if repo == "default" else repo
        st = {"feature": "demo", "title": "demo", "stage": stage, "repo": repo, "needs": [], "phase": "running",
              "tasks": {str(n): dict({"updated": OLD}, **t) for n, t in tasks.items()}, "updated": OLD}
        (self.dir / "state.json").write_text(json.dumps(st, indent=1) + "\n")
        if md is not None:
            (self.dir / "state.md").write_text(md)

    def state(self):
        return json.loads((self.dir / "state.json").read_text())

    def sync(self, env=None, agterm=False, args=()):
        e = dict(os.environ)
        for k in ("AGTERM_ENABLED", "AGTERM_SOCKET", "FLOWY_GH_TIMEOUT"):
            e.pop(k, None)
        e["PATH"] = f"{self.fake}{os.pathsep}{e['PATH']}"
        e["FAKE_DIR"] = str(self.fake)
        e["FLOWY_STATE_LOCK_TIMEOUT"] = "2"
        if agterm:
            e["AGTERM_ENABLED"] = "1"
        e.update(env or {})
        return subprocess.run([SCRIPT, str(self.dir), "sync", *args], capture_output=True, text=True, env=e, timeout=30)

    # AC-2
    def test_pr_facts_drive_task_stages(self):
        self.write_state({1: {"stage": "pr-review", "pr": 11}, 2: {"stage": "pr-review", "pr": 12},
                          3: {"stage": "implementation", "pr": 13}, 4: {"stage": "implementation", "pr": 14}})
        self.gh({"11": {"out": {"state": "MERGED", "mergedAt": "2026-02-01T00:00:00Z"}},
                 "12": {"out": {"state": "CLOSED", "mergedAt": None}},
                 "13": {"out": {"state": "OPEN", "mergedAt": None}},
                 "14": {"out": {"state": "CLOSED", "mergedAt": "2026-02-01T00:00:00Z"}}})
        r = self.sync()
        self.assertEqual(r.returncode, 0, r.stderr)
        tasks = self.state()["tasks"]
        self.assertEqual(tasks["1"]["stage"], "merged")
        self.assertEqual(tasks["2"]["stage"], "failed")
        self.assertEqual(tasks["3"]["stage"], "pr-review")
        self.assertEqual(tasks["4"]["stage"], "merged")  # mergedAt wins over state
        self.assertNotEqual(tasks["1"]["updated"], OLD)
        self.assertIn("task 1: pr-review -> merged", r.stdout)

    def test_open_pr_preserves_manual_stages(self):
        self.write_state({1: {"stage": "testing", "pr": 21}, 2: {"stage": "release-ready", "pr": 22}})
        self.gh({"21": {"out": {"state": "OPEN"}}, "22": {"out": {"state": "OPEN"}}})
        r = self.sync()
        self.assertEqual(r.returncode, 0, r.stderr)
        tasks = self.state()["tasks"]
        self.assertEqual(tasks["1"]["stage"], "testing")
        self.assertEqual(tasks["2"]["stage"], "release-ready")
        self.assertEqual(tasks["1"]["updated"], OLD)

    # AC-3
    def test_dead_session_marks_stalled(self):
        self.write_state({1: {"stage": "implementation", "session": "s1"},
                          2: {"stage": "ai-review", "session": "S2"},
                          3: {"stage": "pr-review", "session": "S2"}})
        self.sessions(["S1"])
        r = self.sync(agterm=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        tasks = self.state()["tasks"]
        self.assertEqual(tasks["1"]["stage"], "implementation")
        self.assertEqual(tasks["2"]["stage"], "stalled")
        self.assertIn("dead", tasks["2"]["note"])
        self.assertIn("S2", tasks["2"]["note"])
        self.assertEqual(tasks["3"]["stage"], "pr-review")  # only implementation/ai-review are liveness-checked

    def test_no_liveness_does_not_mark_stalled(self):
        self.write_state({1: {"stage": "implementation", "session": "S2"}})
        self.sessions(["S1"])  # would mark task 1 stalled if consulted
        r = self.sync(agterm=False)  # not in agterm: shim on PATH must be ignored
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["tasks"]["1"]["stage"], "implementation")
        (self.fake / "agterm_fail").write_text("")  # in agterm but agtermctl fails: liveness unknown
        r = self.sync(agterm=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["tasks"]["1"]["stage"], "implementation")

    def test_held_exited_session_is_not_live(self):
        self.write_state({1: {"stage": "implementation", "session": "S1"},
                          2: {"stage": "implementation", "session": "S2"}})
        self.sessions([{"id": "S1", "commandWait": True},  # --wait holds the session after its command exited
                       {"id": "S2", "commandWait": True, "foreground": ["claude"]}])
        r = self.sync(agterm=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        tasks = self.state()["tasks"]
        self.assertEqual(tasks["1"]["stage"], "stalled")
        self.assertEqual(tasks["2"]["stage"], "implementation")

    # AC-4
    def test_tasks_drive_feature_stage(self):
        cases = [("a", ["in-progress", "todo"], "decomposition", "in-progress"),
                 ("b", ["release-ready", "released"], "in-progress", "in-progress"),
                 ("c", ["released", "released"], "in-progress", "release-ready"),
                 ("e", ["merged", "closed"], "in-progress", "release-ready"),
                 ("d", ["todo", "todo"], "planning", "planning")]
        for name, stages, current, expected in cases:
            with self.subTest(name):
                self.write_state({i + 1: {"stage": s} for i, s in enumerate(stages)}, stage=current)
                r = self.sync()
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(self.state()["stage"], expected)

    # AC-5
    def test_gh_lock_free_and_cas_skips_concurrent_write(self):
        self.write_state({1: {"stage": "implementation", "pr": 31}})
        # the fake gh itself writes through flowy-state while sync waits for it: only possible if sync holds no lock
        writer = [SCRIPT, str(self.dir), "task", "1", "stage=testing"]
        self.gh({"31": {"out": {"state": "OPEN"}, "sleep": 0.3, "run": writer}})
        r = self.sync(env={"FLOWY_STATE_LOCK_TIMEOUT": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("lock busy", r.stderr)
        t = self.state()["tasks"]["1"]
        self.assertEqual(t["stage"], "testing")  # sync's pr-review proposal was dropped by the CAS
        self.assertNotEqual(t["updated"], OLD)

    def test_gh_timeout_or_error_is_non_fatal(self):
        self.write_state({1: {"stage": "implementation", "pr": 41}, 2: {"stage": "implementation", "pr": 42}})
        self.gh({"41": {"rc": 1}, "42": {"sleep": 5, "out": {"state": "MERGED"}}})
        r = self.sync(env={"FLOWY_GH_TIMEOUT": "0.2"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stderr.strip(), "expected a warning on stderr")
        tasks = self.state()["tasks"]
        self.assertEqual(tasks["1"]["stage"], "implementation")
        self.assertEqual(tasks["2"]["stage"], "implementation")

    def test_cas_compares_whole_record(self):
        self.write_state({1: {"stage": "implementation", "pr": 61}})
        # concurrent writer changes the stage but restores the snapshot's `updated`
        writer = ["python3", "-c", (
            "import json,sys;p=sys.argv[1];s=json.load(open(p));"
            "s['tasks']['1']['stage']='testing';json.dump(s,open(p,'w'))"), str(self.dir / "state.json")]
        self.gh({"61": {"out": {"state": "OPEN"}, "run": writer}})
        r = self.sync()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["tasks"]["1"]["stage"], "testing")

    def test_missing_repo_skips_gh_with_warning(self):
        for repo in (None, "/nonexistent/flowy-repo"):
            with self.subTest(repo=repo):
                self.write_state({1: {"stage": "implementation", "pr": 71}}, repo=repo)
                self.gh({"71": {"out": {"state": "MERGED"}}})
                r = self.sync()
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertTrue(r.stderr.strip(), "expected a warning on stderr")
                self.assertEqual(self.state()["tasks"]["1"]["stage"], "implementation")

    # AC-6
    def test_md_drift_reported_and_regenerated(self):
        self.write_state({1: {"stage": "pr-review", "pr": 51, "branch": "b1"}}, stage="in-progress",
                         md=md_for([(1, "implementation", "-")]))
        self.gh({"51": {"out": {"state": "OPEN"}}})
        r = self.sync()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("md drift", r.stdout)
        md = (self.dir / "state.md").read_text()
        row = next(l for l in md.splitlines() if l.startswith("| 1 |"))
        self.assertIn("pr-review", row)
        self.assertIn("51", row)
        self.assertIn("b1", row)
        self.assertIn("## AC → task\n| AC | Task |\n|---|---|\n| AC-2 | 1 |\n", md)
        self.assertIn("- [ ] `result.md` read", md)
        self.assertIn("## Next\nRun   task 2 and\nkeep  odd   spacing.\n", md)
        before = self.state()
        r = self.sync()  # nothing left to reconcile
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("md drift", r.stdout)
        self.assertEqual(r.stdout.strip(), "ok")
        self.assertEqual(self.state(), before)

    def test_no_md_drift_when_only_sync_changes_state(self):
        self.write_state({1: {"stage": "pr-review", "pr": 81}}, md=md_for([(1, "pr-review", "81")]))
        r = self.sync()  # normalise the md first
        self.assertEqual(r.returncode, 0, r.stderr)
        self.gh({"81": {"out": {"state": "MERGED"}}})
        r = self.sync()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("task 1: pr-review -> merged", r.stdout)
        self.assertNotIn("md drift", r.stdout)
        row = next(l for l in (self.dir / "state.md").read_text().splitlines() if l.startswith("| 1 |"))
        self.assertIn("merged", row)

    # merged stage / terminal tasks
    def gh_called(self):
        return (self.fake / "gh_called").exists()

    def test_sync_merged_pr_sets_merged(self):
        self.write_state({1: {"stage": "pr-review", "pr": 1}})
        self.gh({"1": {"out": {"state": "MERGED", "mergedAt": "2026-02-01T00:00:00Z"}}})
        r = self.sync()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["tasks"]["1"]["stage"], "merged")
        self.assertIn("task 1: pr-review -> merged", r.stdout)

    def test_sync_closed_pr_sets_failed(self):
        self.write_state({1: {"stage": "pr-review", "pr": 2}})
        self.gh({"2": {"out": {"state": "CLOSED", "mergedAt": None}}})
        r = self.sync()
        self.assertEqual(r.returncode, 0, r.stderr)
        task = self.state()["tasks"]["1"]
        self.assertEqual(task["stage"], "failed")
        self.assertEqual(task.get("note"), "PR #2 closed unmerged")

    def test_sync_keeps_released_task(self):
        self.write_state({1: {"stage": "released", "pr": 1}, 2: {"stage": "pr-review", "pr": 2}})
        self.gh({"1": {"out": {"state": "MERGED", "mergedAt": "2026-02-01T00:00:00Z"}},
                 "2": {"out": {"state": "OPEN"}}})
        r = self.sync()
        self.assertEqual(r.returncode, 0, r.stderr)
        tasks = self.state()["tasks"]
        self.assertEqual(tasks["1"]["stage"], "released")
        self.assertEqual(tasks["1"]["updated"], OLD)
        self.assertNotIn("task 1:", r.stdout)

    def test_sync_keeps_merged_task(self):
        self.write_state({1: {"stage": "merged", "pr": 1}})
        self.gh({"1": {"out": {"state": "CLOSED", "mergedAt": None}}})
        r = self.sync()
        self.assertEqual(r.returncode, 0, r.stderr)
        task = self.state()["tasks"]["1"]
        self.assertEqual(task["stage"], "merged")
        self.assertNotIn("note", task)
        self.assertEqual(task["updated"], OLD)

    def test_derive_release_ready_all_merged(self):
        self.write_state({1: {"stage": "merged"}, 2: {"stage": "released"}}, stage="in-progress")
        r = self.sync()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["stage"], "release-ready")

    def test_derive_ignores_manual_release_ready(self):
        self.write_state({1: {"stage": "release-ready"}, 2: {"stage": "merged"}}, stage="release-ready")
        r = self.sync()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["stage"], "in-progress")

    def test_sync_never_sets_released(self):
        self.write_state({1: {"stage": "merged", "pr": 1}, 2: {"stage": "merged", "pr": 2}})
        merged = {"out": {"state": "MERGED", "mergedAt": "2026-02-01T00:00:00Z"}}
        self.gh({"1": merged, "2": merged})
        for run in (1, 2):
            with self.subTest(run=run):
                r = self.sync()
                self.assertEqual(r.returncode, 0, r.stderr)
                st = self.state()
                self.assertEqual(st["stage"], "release-ready")
                self.assertEqual([t["stage"] for t in st["tasks"].values()], ["merged", "merged"])

    def test_sync_skips_closed_and_released(self):
        merged = {"out": {"state": "MERGED", "mergedAt": "2026-02-01T00:00:00Z"}}
        self.write_state({1: {"stage": "closed", "pr": 1}, 2: {"stage": "pr-review", "pr": 2}})
        self.gh({"1": merged, "2": {"out": {"state": "OPEN"}}})
        r = self.sync()
        self.assertEqual(r.returncode, 0, r.stderr)
        task = self.state()["tasks"]["1"]
        self.assertEqual((task["stage"], task["updated"]), ("closed", OLD))
        for stage in ("released", "closed"):
            with self.subTest(feature=stage):
                (self.fake / "gh_called").unlink(missing_ok=True)
                self.write_state({1: {"stage": "pr-review", "pr": 3}}, stage=stage,
                                 md=md_for([(1, "implementation", "-")]))
                self.gh({"3": merged})
                before = [(self.dir / f).read_bytes() for f in ("state.json", "state.md")]
                r = self.sync()
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(r.stdout.strip(), "ok")
                self.assertEqual([(self.dir / f).read_bytes() for f in ("state.json", "state.md")], before)
                self.assertFalse(self.gh_called())

    def test_sync_does_not_fetch_terminal_tasks(self):
        merged = {"out": {"state": "MERGED", "mergedAt": "2026-02-01T00:00:00Z"}}
        tasks = {n: {"stage": "merged" if n % 2 else "closed", "pr": n} for n in range(1, 9)}
        tasks[9] = {"stage": "pr-review", "pr": 99}
        self.write_state(tasks)
        self.gh({**{str(n): merged for n in range(1, 9)}, "99": merged})
        r = self.sync()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([c["pr"] for c in self._gh_calls()], ["99"], "gh only for the non-terminal task")
        self.assertEqual(self.state()["tasks"]["9"]["stage"], "merged")

    def test_all_closed_keeps_stage(self):
        for current in ("in-progress", "decomposition"):
            with self.subTest(current=current):
                self.write_state({1: {"stage": "closed"}, 2: {"stage": "closed"}}, stage=current)
                r = self.sync()
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(self.state()["stage"], current)

    # sync --pr-states
    def pr_states(self, content):
        f = self.fake / "prs.json"
        f.write_text(content)
        return ("--pr-states", str(f))

    def test_sync_pr_states_file_no_gh(self):
        self.write_state({1: {"stage": "pr-review", "pr": 1}, 2: {"stage": "pr-review", "pr": 2},
                          3: {"stage": "implementation", "pr": 3}})
        self.gh({"1": {"out": {"state": "OPEN"}}})
        r = self.sync(args=self.pr_states(json.dumps([
            {"number": 1, "state": "MERGED", "mergedAt": "x"},
            {"number": 2, "state": "CLOSED", "mergedAt": None},
            {"number": 3, "state": "CLOSED", "mergedAt": "x"},
            "junk", {"state": "MERGED"}])))
        self.assertEqual(r.returncode, 0, r.stderr)
        tasks = self.state()["tasks"]
        self.assertEqual([tasks[n]["stage"] for n in "123"], ["merged", "failed", "merged"])
        self.assertFalse(self.gh_called())

    def test_sync_pr_states_missing_pr_unknown(self):
        self.write_state({1: {"stage": "pr-review", "pr": 1}, 2: {"stage": "pr-review", "pr": 2}})
        self.gh({"2": {"out": {"state": "MERGED"}}})
        r = self.sync(args=self.pr_states(json.dumps([{"number": 1, "state": "MERGED", "mergedAt": "x"}])))
        self.assertEqual(r.returncode, 0, r.stderr)
        tasks = self.state()["tasks"]
        self.assertEqual(tasks["1"]["stage"], "merged")
        self.assertEqual((tasks["2"]["stage"], tasks["2"]["updated"]), ("pr-review", OLD))
        self.assertFalse(self.gh_called())

    def test_sync_pr_states_bad_file(self):
        self.write_state({1: {"stage": "pr-review", "pr": 1}})
        self.gh({"1": {"out": {"state": "MERGED"}}})
        before = (self.dir / "state.json").read_bytes()
        cases = (("missing", lambda: ("--pr-states", str(self.fake / "nope.json"))),
                 ("not json", lambda: self.pr_states("not json")),
                 ("not a list", lambda: self.pr_states('{"a":1}')))
        for name, make in cases:
            with self.subTest(name):
                r = self.sync(args=make())
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertTrue(r.stderr.startswith("bad --pr-states file:"), r.stderr)
                self.assertEqual((self.dir / "state.json").read_bytes(), before)
                self.assertFalse(self.gh_called())

    # helpers for single-task sync and github.token_cmd tests
    def _clear_logs(self):
        for name in ("gh_calls.jsonl", "agterm_calls.jsonl"):
            p = self.fake / name
            if p.exists():
                p.unlink()

    def _gh_calls(self):
        p = self.fake / "gh_calls.jsonl"
        if not p.exists():
            return []
        return [json.loads(line) for line in p.read_text().splitlines() if line.strip()]

    def _agterm_calls(self):
        p = self.fake / "agterm_calls.jsonl"
        if not p.exists():
            return []
        return [json.loads(line) for line in p.read_text().splitlines() if line.strip()]

    def _run_cli(self, *args, env=None, agterm=False, cwd=None):
        e = dict(os.environ)
        for k in ("AGTERM_ENABLED", "AGTERM_SOCKET", "FLOWY_GH_TIMEOUT", "GH_TOKEN", "FLOWY_WS", "GH_HOST", "GH_REPO"):
            e.pop(k, None)
        e["PATH"] = f"{self.fake}{os.pathsep}{e['PATH']}"
        e["FAKE_DIR"] = str(self.fake)
        e["FLOWY_STATE_LOCK_TIMEOUT"] = "2"
        if agterm:
            e["AGTERM_ENABLED"] = "1"
        e.update(env or {})
        home_script = pathlib.Path(self._tmp.name) / "flowyhome" / "bin" / "flowy-state"
        script = str(home_script) if home_script.exists() else SCRIPT
        return subprocess.run([script, *args], capture_output=True, text=True, env=e, cwd=cwd, timeout=30)

    def _setup_workspace(self, ws="myws", feat="feat", token_cmd=None, token_lookup_rc=0, malformed=False):
        """A workspace registered under a private copy of the flowy home (so the shared runner finds it), with a
        real checkout of github.com/o/<ws> as its repo. token_lookup_rc != 0 or malformed makes flowy.yaml unreadable."""
        root = pathlib.Path(self._tmp.name)
        home = root / "flowyhome"
        if not home.exists():
            shutil.copytree(BIN, home / "bin")
            (home / "workspaces").mkdir()
        ws_root = home / "workspaces" / ws
        fdir = ws_root / "features" / feat
        fdir.mkdir(parents=True, exist_ok=True)
        repo = root / "repos" / ws
        if not repo.exists():
            repo.mkdir(parents=True)
            subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], check=True)
            subprocess.run(["git", "-C", str(repo), "remote", "add", "origin", f"https://github.com/o/{ws}.git"],
                           check=True)
        lines = [f"repo: {repo}"]
        if token_cmd is not None:
            lines += ["github:", "  repo: o/" + ws, f"  token_cmd: {json.dumps(token_cmd)}"]
        text = "\n".join(lines) + "\n"
        if token_lookup_rc != 0 or malformed:
            text = "repo: [unclosed\n"
        (ws_root / "flowy.yaml").write_text(text)
        self.repos = getattr(self, "repos", {})
        self.repos[ws] = repo.resolve()
        # `flowy ws features` only maps <ws> <feature> to a folder; credentials go through the shared runner
        fake_flowy = self.fake / "flowy"
        known = {w.name: str(w / "features") for w in (home / "workspaces").iterdir()}
        fake_flowy.write_text(
            "#!/usr/bin/env python3\nimport os, sys\n"
            f"known = {known!r}\n"
            "if sys.argv[1:] == ['ws', 'features'] and os.environ.get('FLOWY_WS') in known:\n"
            "    print(known[os.environ['FLOWY_WS']])\n    sys.exit(0)\n"
            "sys.exit(2)\n")
        fake_flowy.chmod(fake_flowy.stat().st_mode | stat.S_IEXEC)
        return fdir

    def _write_state_at(self, fdir, tasks, stage="in-progress", md=None, repo="default"):
        repo = str(fdir) if repo == "default" else repo
        st = {"feature": fdir.name, "title": "demo", "stage": stage, "repo": repo, "needs": [], "phase": "running",
              "tasks": {str(n): dict({"updated": OLD}, **t) for n, t in tasks.items()}, "updated": OLD}
        (fdir / "state.json").write_text(json.dumps(st, indent=1) + "\n")
        if md is not None:
            (fdir / "state.md").write_text(md)

    def test_single_task_sync_scopes_gh_liveness_and_cas(self):
        # 1) <ws> <feat> 1 sync: task 1 has PR (no liveness needed), task 2 has PR + dead session
        fdir = self._setup_workspace("myws", "feat")
        self._write_state_at(
            fdir,
            {
                1: {"stage": "pr-review", "pr": 101},
                2: {"stage": "implementation", "pr": 102, "session": "DEAD2"},
            },
            stage="decomposition",
            md=md_for([(1, "pr-review", "101"), (2, "implementation", "102")]),
        )
        self.gh({
            "101": {"out": {"state": "MERGED", "mergedAt": "2026-02-01T00:00:00Z"}},
            "102": {"out": {"state": "MERGED", "mergedAt": "2026-02-01T00:00:00Z"}},
        })
        self.sessions(["ALIVE"])
        self._clear_logs()

        r = self._run_cli("myws", "feat", "1", "sync", agterm=True, cwd=self._tmp.name)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([c["pr"] for c in self._gh_calls()], ["101"])
        self.assertEqual(self._agterm_calls(), [])
        st = json.loads((fdir / "state.json").read_text())
        self.assertEqual(st["tasks"]["1"]["stage"], "merged")
        self.assertEqual(st["tasks"]["2"]["stage"], "implementation")
        self.assertEqual(st["tasks"]["2"]["updated"], OLD)
        self.assertEqual(st["stage"], "in-progress")
        md_lines = (fdir / "state.md").read_text().splitlines()
        row1 = next(l for l in md_lines if l.startswith("| 1 |"))
        row2 = next(l for l in md_lines if l.startswith("| 2 |"))
        self.assertIn("merged", row1)
        self.assertIn("implementation", row2)

        # 2) <dir> 1 sync: task 1 has dead session (no PR), task 2 has PR + dead session
        self.write_state(
            {
                1: {"stage": "implementation", "session": "DEAD1"},
                2: {"stage": "implementation", "pr": 102, "session": "DEAD2"},
            },
            stage="planning",
            md=md_for([(1, "implementation", "-"), (2, "implementation", "102")]),
        )
        self._clear_logs()
        r = self._run_cli(str(self.dir), "1", "sync", agterm=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self._gh_calls(), [])
        self.assertTrue(self._agterm_calls(), "expected agtermctl to be called for task 1")
        st2 = self.state()
        self.assertEqual(st2["tasks"]["1"]["stage"], "stalled")
        self.assertIn("DEAD1", st2["tasks"]["1"]["note"])
        self.assertEqual(st2["tasks"]["2"]["stage"], "implementation")
        self.assertEqual(st2["tasks"]["2"]["updated"], OLD)
        self.assertEqual(st2["stage"], "in-progress")
        md2 = (self.dir / "state.md").read_text().splitlines()
        self.assertIn("stalled", next(l for l in md2 if l.startswith("| 1 |")))
        self.assertIn("implementation", next(l for l in md2 if l.startswith("| 2 |")))

    def test_single_task_sync_unknown_task_and_bad_command(self):
        self.write_state(
            {1: {"stage": "pr-review", "pr": 101}},
            md=md_for([(1, "pr-review", "101")]),
        )
        before_json = (self.dir / "state.json").read_bytes()
        before_md = (self.dir / "state.md").read_bytes()

        cases = [
            (("99", "sync"), "flowy-state: unknown task 99"),
            (("1", "show"), "flowy-state: unknown command 1"),
            (("1", "sync", "extra"), "flowy-state: unknown command 1"),
        ]
        for args, expected_err in cases:
            with self.subTest(args=args):
                r = self._run_cli(str(self.dir), *args)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertEqual(r.stdout, "")
                self.assertIn(expected_err, r.stderr)
                self.assertEqual((self.dir / "state.json").read_bytes(), before_json)
                self.assertEqual((self.dir / "state.md").read_bytes(), before_md)

    def test_single_task_sync_lock_timeout_and_cas_conflict(self):
        # 1) Lock timeout
        self.write_state(
            {1: {"stage": "pr-review", "pr": 111}},
            md=md_for([(1, "pr-review", "111")]),
        )
        self.gh({"111": {"out": {"state": "MERGED", "mergedAt": "2026-02-01T00:00:00Z"}}})
        before_json = (self.dir / "state.json").read_bytes()
        before_md = (self.dir / "state.md").read_bytes()
        with open(self.dir / ".state.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            r = self._run_cli(str(self.dir), "1", "sync", env={"FLOWY_STATE_LOCK_TIMEOUT": "0.2"})
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stdout, "")
        self.assertIn("flowy-state: lock busy", r.stderr)
        self.assertEqual((self.dir / "state.json").read_bytes(), before_json)
        self.assertEqual((self.dir / "state.md").read_bytes(), before_md)

        # 2) CAS conflict
        self.write_state(
            {1: {"stage": "implementation", "pr": 112}, 2: {"stage": "released"}},
            stage="planning",
            md=md_for([(1, "implementation", "112"), (2, "released", "-")]),
        )
        writer = [SCRIPT, str(self.dir), "task", "1", "stage=testing"]
        self.gh({"112": {"out": {"state": "OPEN"}, "sleep": 0.2, "run": writer}})
        r = self._run_cli(str(self.dir), "1", "sync", env={"FLOWY_STATE_LOCK_TIMEOUT": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("lock busy", r.stderr)
        st = self.state()
        self.assertEqual(st["tasks"]["1"]["stage"], "testing")
        self.assertEqual(st["stage"], "in-progress")
        row1 = next(l for l in (self.dir / "state.md").read_text().splitlines() if l.startswith("| 1 |"))
        self.assertIn("testing", row1)

    def test_sync_runs_github_token_cmd_once_per_gh_call_and_passes_gh_token(self):
        counter = self.fake / "token_count"
        token_script = self.fake / "get_token.py"
        token_script.write_text(
            "#!/usr/bin/env python3\n"
            "import pathlib\n"
            f"p = pathlib.Path({str(counter)!r})\n"
            "n = int(p.read_text()) if p.exists() else 0\n"
            "p.write_text(str(n + 1))\n"
            "print('ghp_secret_123')\n"
        )
        token_script.chmod(token_script.stat().st_mode | stat.S_IEXEC)

        fdir = self._setup_workspace("myws", "feat", token_cmd=str(token_script))
        self._write_state_at(
            fdir,
            {
                1: {"stage": "pr-review", "pr": 201},
                2: {"stage": "implementation", "pr": 202},
            },
        )
        self.gh({
            "201": {"out": {"state": "MERGED", "mergedAt": "2026-02-01T00:00:00Z"}},
            "202": {"out": {"state": "OPEN"}},
        })
        self._clear_logs()

        r = self._run_cli("myws", "feat", "sync", cwd=self._tmp.name)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(counter.read_text().strip(), "2")  # once per gh call (two PRs)
        calls = self._gh_calls()
        self.assertEqual(sorted(c["pr"] for c in calls), ["201", "202"])
        self.assertTrue(all(c["gh_token"] == "ghp_secret_123" for c in calls), calls)
        st = json.loads((fdir / "state.json").read_text())
        self.assertEqual(st["tasks"]["1"]["stage"], "merged")
        self.assertEqual(st["tasks"]["2"]["stage"], "pr-review")

    def test_sync_without_token_cmd_inherits_env(self):
        # (a) Workspace with no github: key (no token command configured)
        fdir = self._setup_workspace("myws", "feat", token_cmd=None)
        self._write_state_at(fdir, {1: {"stage": "pr-review", "pr": 211}})
        self.gh({"211": {"out": {"state": "OPEN"}}})
        self._clear_logs()
        r = self._run_cli("myws", "feat", "sync", env={"GH_TOKEN": "inherited_ws_tok"}, cwd=self._tmp.name)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "")
        self.assertEqual(self._gh_calls(), [{"pr": "211", "gh_token": "inherited_ws_tok"}])

        # (b) Standalone feature dir outside any workspace
        self.write_state({1: {"stage": "pr-review", "pr": 212}})
        self.gh({"212": {"out": {"state": "OPEN"}}})
        self._clear_logs()
        r = self._run_cli(str(self.dir), "sync", env={"GH_TOKEN": "inherited_dir_tok"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "")
        self.assertEqual(self._gh_calls(), [{"pr": "212", "gh_token": "inherited_dir_tok"}])

        # (c) Feature with no PRs in a workspace that has token_cmd -> token_cmd never invoked
        counter = self.fake / "no_pr_token_count"
        token_script = self.fake / "no_pr_token.py"
        token_script.write_text(
            "#!/usr/bin/env python3\n"
            "import pathlib\n"
            f"pathlib.Path({str(counter)!r}).write_text('called')\n"
            "print('ghp_unused')\n"
        )
        token_script.chmod(token_script.stat().st_mode | stat.S_IEXEC)
        fdir2 = self._setup_workspace("myws", "feat_nopr", token_cmd=str(token_script))
        self._write_state_at(fdir2, {1: {"stage": "implementation"}})
        self._clear_logs()
        r = self._run_cli("myws", "feat_nopr", "sync", cwd=self._tmp.name)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(counter.exists(), "token_cmd must not be called when there are no PRs")
        self.assertEqual(self._gh_calls(), [])

    def test_sync_token_not_leaked(self):
        secret = "ghp_super_secret_token"
        token_ok = self.fake / "token_ok.py"
        token_ok.write_text(f"#!/usr/bin/env python3\nprint({secret!r})\n")
        token_ok.chmod(token_ok.stat().st_mode | stat.S_IEXEC)

        token_fail = self.fake / "token_fail.py"
        token_fail.write_text(f"#!/usr/bin/env python3\nimport sys\nprint({secret!r})\nsys.exit(1)\n")
        token_fail.chmod(token_fail.stat().st_mode | stat.S_IEXEC)

        cases = [
            ("gh-success", str(token_ok), {"221": {"out": {"state": "MERGED", "mergedAt": "2026-02-01T00:00:00Z"}}}),
            ("gh-failure", str(token_ok), {"221": {"rc": 1}}),
            ("token-cmd-failure", str(token_fail), {"221": {"out": {"state": "MERGED"}}}),
        ]
        for label, cmd, gh_cfg in cases:
            with self.subTest(label):
                fdir = self._setup_workspace("myws", f"feat_{label}", token_cmd=cmd)
                self._write_state_at(
                    fdir,
                    {1: {"stage": "pr-review", "pr": 221}},
                    md=md_for([(1, "pr-review", "221")]),
                )
                self.gh(gh_cfg)
                r = self._run_cli("myws", f"feat_{label}", "sync", cwd=self._tmp.name)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn(secret, r.stdout)
                self.assertNotIn(secret, r.stderr)
                self.assertNotIn(secret, (fdir / "state.json").read_text())
                self.assertNotIn(secret, (fdir / "state.md").read_text())

    def test_sync_token_cmd_failure_empty_timeout_and_lookup_error_are_non_fatal(self):
        secret = "ghp_never_leak_me"
        fail_script = self.fake / "tok_fail.py"
        fail_script.write_text(f"#!/usr/bin/env python3\nimport sys\nprint({secret!r})\nsys.exit(1)\n")
        fail_script.chmod(fail_script.stat().st_mode | stat.S_IEXEC)

        empty_script = self.fake / "tok_empty.py"
        empty_script.write_text("#!/usr/bin/env python3\nprint('   \\n')\n")
        empty_script.chmod(empty_script.stat().st_mode | stat.S_IEXEC)

        slow_script = self.fake / "tok_slow.py"
        slow_script.write_text("#!/usr/bin/env python3\nimport time\ntime.sleep(5)\nprint('late')\n")
        slow_script.chmod(slow_script.stat().st_mode | stat.S_IEXEC)

        cases = [
            ("exit-1", dict(token_cmd=str(fail_script)), {}),
            ("empty-output", dict(token_cmd=str(empty_script)), {}),
            ("timeout", dict(token_cmd=str(slow_script)), {"FLOWY_GH_TIMEOUT": "0.2"}),
            ("lookup-error", dict(token_lookup_rc=2), {}),
        ]
        for label, ws_kwargs, extra_env in cases:
            with self.subTest(label):
                fdir = self._setup_workspace("myws", f"feat_{label}", **ws_kwargs)
                self._write_state_at(
                    fdir,
                    {
                        1: {"stage": "pr-review", "pr": 301},
                        2: {"stage": "implementation", "session": "DEAD_S"},
                    },
                    stage="planning",
                    md=md_for([(1, "pr-review", "301"), (2, "implementation", "-")]),
                )
                self.gh({"301": {"out": {"state": "MERGED", "mergedAt": "2026-02-01T00:00:00Z"}}})
                self.sessions(["ALIVE_S"])
                self._clear_logs()

                r = self._run_cli("myws", f"feat_{label}", "sync", env=extra_env, agterm=True, cwd=self._tmp.name)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("flowy-state:", r.stderr)
                self.assertNotIn(secret, r.stderr)
                self.assertEqual(self._gh_calls(), [], "gh must not be invoked when token resolution fails")
                st = json.loads((fdir / "state.json").read_text())
                self.assertEqual(st["tasks"]["1"]["stage"], "pr-review")
                self.assertEqual(st["tasks"]["2"]["stage"], "stalled")
                self.assertEqual(st["stage"], "in-progress")
                md_lines = (fdir / "state.md").read_text().splitlines()
                self.assertIn("pr-review", next(l for l in md_lines if l.startswith("| 1 |")))
                self.assertIn("stalled", next(l for l in md_lines if l.startswith("| 2 |")))


    # AC-4: the feature's own workspace credential, original repo cwd, lock-free fetch, per-task compare-and-set
    def test_sync_uses_feature_workspace_and_preserves_timeout_and_cas(self):
        fdir_a = self._setup_workspace("wsa", "feat", token_cmd="echo tok-a")
        self._setup_workspace("wsb", "other", token_cmd="echo tok-b")
        repo_a = self.repos["wsa"]
        self._write_state_at(fdir_a, {1: {"stage": "pr-review", "pr": 401}, 2: {"stage": "pr-review", "pr": 402}},
                             stage="in-progress", repo=str(repo_a),
                             md=md_for([(1, "pr-review", "401"), (2, "pr-review", "402")]))
        bump = ("import json,sys;p=sys.argv[1];s=json.load(open(p));s['tasks']['1']['note']='moved';"
                "json.dump(s,open(p,'w'))")
        merged = {"state": "MERGED", "mergedAt": "2026-02-01T00:00:00Z"}
        self.gh({"401": {"out": merged, "run": [sys.executable, "-c", bump, str(fdir_a / "state.json")]},
                 "402": {"out": merged}})
        self._clear_logs()
        (self.fake / "gh_meta.jsonl").unlink(missing_ok=True)
        outside = pathlib.Path(self._tmp.name) / "elsewhere"
        outside.mkdir()
        r = self._run_cli("wsa", "feat", "sync", cwd=str(outside),
                          env={"FLOWY_WS": "wsb", "FAKE_LOCKFILE": str(fdir_a / ".state.lock"),
                               "GH_TOKEN": "ambient"})
        self.assertEqual(r.returncode, 0, r.stderr)
        meta = [json.loads(l) for l in (self.fake / "gh_meta.jsonl").read_text().splitlines()]
        self.assertEqual(sorted(m["pr"] for m in meta), ["401", "402"])
        for m in meta:
            self.assertEqual(m["gh_token"], "tok-a")
            self.assertEqual(m["cwd"], str(repo_a))
            self.assertTrue(m["lock_free"], "GitHub must not be called while the state lock is held")
        st = json.loads((fdir_a / "state.json").read_text())
        self.assertEqual(st["tasks"]["1"]["stage"], "pr-review", "changed snapshot is not reconciled")
        self.assertEqual(st["tasks"]["1"]["note"], "moved")
        self.assertEqual(st["tasks"]["2"]["stage"], "merged")

    def test_sync_timeout_terminates_token_command_descendants(self):
        marker = self.fake / "descendant-ran"
        fdir = self._setup_workspace("wsa", "feat", token_cmd=f"(sleep 1.5; touch {marker}) & sleep 30")
        self._write_state_at(fdir, {1: {"stage": "pr-review", "pr": 411}}, repo=str(self.repos["wsa"]),
                             md=md_for([(1, "pr-review", "411")]))
        self.gh({"411": {"out": {"state": "MERGED", "mergedAt": "2026-02-01T00:00:00Z"}}})
        self._clear_logs()
        before = (fdir / "state.json").read_text()
        start = time.monotonic()
        r = self._run_cli("wsa", "feat", "sync", env={"FLOWY_GH_TIMEOUT": "0.5"}, cwd=self._tmp.name)
        self.assertLess(time.monotonic() - start, 10)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("flowy-state:", r.stderr)
        time.sleep(2.5)
        self.assertFalse(marker.exists(), "the token command's descendants must be terminated")
        self.assertFalse((self.fake / "gh_called").exists(), "gh must not run after the credential timed out")
        st = json.loads((fdir / "state.json").read_text())
        self.assertEqual(st["tasks"]["1"]["stage"], "pr-review")
        self.assertEqual(json.loads(before)["tasks"], st["tasks"])

    def test_sync_workspace_failures_leave_pr_facts_unknown(self):
        secret = "ghp_unknown_facts_secret"
        cases = [
            ("unreadable-config", dict(malformed=True)),
            ("token-fails", dict(token_cmd=f"echo {secret}; exit 1")),
            ("gh-fails", dict(token_cmd=f"echo {secret}")),
        ]
        for label, kw in cases:
            with self.subTest(label):
                fdir = self._setup_workspace("wsa", f"feat_{label}", **kw)
                self._write_state_at(fdir, {1: {"stage": "pr-review", "pr": 421}}, repo=str(self.repos["wsa"]))
                self.gh({"421": {"rc": 1, "stderr": f"denied {secret}"}})
                r = self._run_cli("wsa", f"feat_{label}", "sync", cwd=self._tmp.name)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertNotIn(secret, r.stdout + r.stderr)
                self.assertNotIn(secret, (fdir / "state.json").read_text())
                self.assertEqual(json.loads((fdir / "state.json").read_text())["tasks"]["1"]["stage"], "pr-review")

    # review r1
    def test_sync_closed_pr_keeps_failed_task_note(self):
        self.write_state({1: {"stage": "failed", "pr": 1, "note": "tests broke"}}, stage="in-progress")
        self.gh({"1": {"out": {"state": "CLOSED", "mergedAt": None}}})
        r = self.sync()
        self.assertEqual(r.returncode, 0, r.stderr)
        task = self.state()["tasks"]["1"]
        self.assertEqual((task["note"], task["updated"]), ("tests broke", OLD))
        self.assertNotIn("task 1:", r.stdout)

    def test_sync_reopened_pr_clears_closed_note(self):
        self.write_state({1: {"stage": "failed", "pr": 1, "note": "PR #1 closed unmerged"},
                          2: {"stage": "failed", "pr": 2, "note": "PR #2 closed unmerged"},
                          3: {"stage": "failed", "pr": 3, "note": "tests broke"}})
        self.gh({"1": {"out": {"state": "OPEN"}}, "2": {"out": {"state": "MERGED"}}, "3": {"out": {"state": "OPEN"}}})
        r = self.sync()
        self.assertEqual(r.returncode, 0, r.stderr)
        tasks = self.state()["tasks"]
        self.assertEqual([tasks[n]["stage"] for n in "123"], ["pr-review", "merged", "failed"])
        self.assertEqual([tasks[n].get("note") or "" for n in "123"], ["", "", "tests broke"])

    def test_sync_pr_states_matches_url_pr_by_number(self):
        url = "https://github.com/o/r/pull/"
        self.write_state({1: {"stage": "pr-review", "pr": url + "1"}, 2: {"stage": "pr-review", "pr": url + "2/"}})
        r = self.sync(args=self.pr_states(json.dumps([{"number": 1, "state": "MERGED", "mergedAt": "x"},
                                                      {"number": 2, "state": "CLOSED", "mergedAt": None}])))
        self.assertEqual(r.returncode, 0, r.stderr)
        tasks = self.state()["tasks"]
        self.assertEqual([tasks[n]["stage"] for n in "12"], ["merged", "failed"])
        self.assertEqual(tasks["2"]["note"], "PR #2 closed unmerged")


    # 178: a local blocker, active review or manual stage outranks an open PR
    def test_open_pr_stage_precedence(self):
        closed = "PR #1 closed unmerged"
        # name, task, agterm, live sessions, agtermctl fails, expected stage (None: record untouched)
        rows = [
            ("blocked with note", {"stage": "blocked", "note": "fix failed"}, False, [], False, None),
            ("blocked", {"stage": "blocked"}, False, [], False, None),
            ("failed with note", {"stage": "failed", "note": "tests broke"}, False, [], False, None),
            ("failed", {"stage": "failed"}, False, [], False, None),
            ("failed, edited closed note", {"stage": "failed", "note": closed + ", see log"}, False, [], False, None),
            ("stalled", {"stage": "stalled", "note": "session s dead"}, False, [], False, None),
            ("ai-review, no agterm", {"stage": "ai-review", "session": "S1"}, False, [], False, None),
            ("ai-review, live", {"stage": "ai-review", "session": "S1"}, True, ["S1"], False, None),
            ("ai-review, agtermctl fails", {"stage": "ai-review", "session": "S1"}, True, [], True, None),
            ("todo", {"stage": "todo"}, False, [], False, "pr-review"),
            ("implementation", {"stage": "implementation"}, False, [], False, "pr-review"),
            ("implementation, dead session", {"stage": "implementation", "session": "S2"}, True, ["S1"], False,
             "pr-review"),
            ("testing", {"stage": "testing"}, False, [], False, None),
            ("release-ready", {"stage": "release-ready"}, False, [], False, None),
            ("pr-review", {"stage": "pr-review"}, False, [], False, None),
            ("failed by sync", {"stage": "failed", "note": closed}, False, [], False, "pr-review"),
        ]
        self.gh({"1": {"out": {"state": "OPEN"}}})
        for name, task, agterm, live, fails, expected in rows:
            with self.subTest(name):
                self.write_state({1: dict(task, pr=1)})
                self.sessions(live)
                flag = self.fake / "agterm_fail"
                if fails:
                    flag.write_text("")
                elif flag.exists():
                    flag.unlink()
                r = self.sync(agterm=agterm)
                self.assertEqual(r.returncode, 0, r.stderr)
                after = self.state()["tasks"]["1"]
                if expected is None:
                    self.assertEqual(after, dict(task, pr=1, updated=OLD))
                else:
                    self.assertEqual(after["stage"], expected)
                    self.assertNotEqual(after["updated"], OLD)
                if name == "failed by sync":
                    self.assertNotIn("note", after)

    def test_open_pr_ai_review_dead_session_stalls(self):
        self.write_state({1: {"stage": "ai-review", "session": "S2", "pr": 1}})
        self.gh({"1": {"out": {"state": "OPEN"}}})
        self.sessions(["S1"])
        r = self.sync(agterm=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        first = self.state()["tasks"]["1"]
        self.assertEqual(first["stage"], "stalled")
        self.assertIn("S2", first["note"])
        self.assertIn("dead", first["note"])
        r = self.sync(agterm=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        second = self.state()["tasks"]["1"]
        self.assertEqual(second, first)
        self.assertEqual(second["stage"], "stalled")

    def test_merged_and_closed_override_local_stages(self):
        locals_ = {1: {"stage": "blocked", "note": "fix failed"},
                   2: {"stage": "failed", "note": "tests broke"},
                   3: {"stage": "stalled", "note": "session s dead"},
                   4: {"stage": "ai-review", "session": "S2"}}
        cases = [("MERGED", {"state": "MERGED"}, "merged"),
                 ("mergedAt", {"state": "CLOSED", "mergedAt": "2026-02-01T00:00:00Z"}, "merged"),
                 ("CLOSED", {"state": "CLOSED", "mergedAt": None}, "failed")]
        self.sessions(["S1"])
        for name, out, expected in cases:
            with self.subTest(name):
                self.write_state({n: dict(t, pr=n) for n, t in locals_.items()})
                self.gh({str(n): {"out": out} for n in locals_})
                r = self.sync(agterm=True)
                self.assertEqual(r.returncode, 0, r.stderr)
                tasks = self.state()["tasks"]
                self.assertEqual([tasks[n]["stage"] for n in "1234"], [expected] * 4)
                if expected == "failed":
                    self.assertEqual(tasks["2"], dict(locals_[2], pr=2, updated=OLD))
                    for n in "134":
                        self.assertEqual(tasks[n]["note"], f"PR #{n} closed unmerged")
        with self.subTest("terminal with OPEN"):
            terminal = {1: {"stage": "merged", "pr": 1}, 2: {"stage": "released", "pr": 2},
                        3: {"stage": "closed", "pr": 3}}
            self.write_state(terminal)
            self.gh({str(n): {"out": {"state": "OPEN"}} for n in terminal})
            r = self.sync(agterm=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.state()["tasks"], {str(n): dict(t, updated=OLD) for n, t in terminal.items()})

    def test_explicit_recovery_after_failed_fix_round(self):
        def run(*args):
            r = self._run_cli(str(self.dir), *args)
            self.assertEqual(r.returncode, 0, r.stderr)

        self.write_state({1: {"stage": "pr-review", "pr": 1}})
        self.gh({"1": {"out": {"state": "OPEN"}}})
        run("task", "1", "stage=blocked", "note=fix round failed")
        run("sync")
        task = self.state()["tasks"]["1"]
        self.assertEqual((task["stage"], task.get("note")), ("blocked", "fix round failed"))
        run("task", "1", "stage=pr-review", "note=")
        run("sync")
        task = self.state()["tasks"]["1"]
        self.assertEqual((task["stage"], task.get("note") or ""), ("pr-review", ""))

        with self.subTest("stalled with a live session stays stalled"):
            self.write_state({1: {"stage": "stalled", "session": "S1", "pr": 1, "note": "session S1 dead"}})
            self.sessions(["S1"])
            r = self.sync(agterm=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.state()["tasks"]["1"]["stage"], "stalled")

    def test_preserved_stages_in_task_and_pr_states_sync(self):
        tasks = {1: {"stage": "blocked", "pr": 1, "note": "fix failed"},
                 2: {"stage": "failed", "pr": 2, "note": "tests broke"},
                 3: {"stage": "stalled", "pr": 3, "note": "session s dead"},
                 4: {"stage": "ai-review", "pr": 4, "session": "S2"}}
        original = {str(n): dict(t, updated=OLD) for n, t in tasks.items()}
        self.gh({str(n): {"out": {"state": "OPEN"}} for n in tasks})
        self.sessions(["S1"])
        fdir = self._setup_workspace("myws", "feat")
        for n in original:
            with self.subTest(task=n):
                self._write_state_at(fdir, tasks)
                r = self._run_cli("myws", "feat", n, "sync", agterm=True, cwd=self._tmp.name)
                self.assertEqual(r.returncode, 0, r.stderr)
                after = json.loads((fdir / "state.json").read_text())["tasks"]
                if n == "4":
                    self.assertEqual(after[n]["stage"], "stalled")
                else:
                    self.assertEqual(after[n], original[n])
                self.assertEqual({k: v for k, v in after.items() if k != n},
                                 {k: v for k, v in original.items() if k != n})
        with self.subTest("--pr-states"):
            self.write_state(tasks)
            self._clear_logs()
            r = self.sync(agterm=True, args=self.pr_states(json.dumps(
                [{"number": n, "state": "OPEN", "mergedAt": None} for n in tasks])))
            self.assertEqual(r.returncode, 0, r.stderr)
            after = self.state()["tasks"]
            self.assertEqual({n: after[n] for n in "123"}, {n: original[n] for n in "123"})
            self.assertEqual(after["4"]["stage"], "stalled")
            self.assertEqual(self._gh_calls(), [])

    def test_noop_sync_keeps_records_and_requests(self):
        self.write_state({1: {"stage": "blocked", "pr": 1, "note": "fix failed"},
                          2: {"stage": "failed", "pr": 2, "note": "tests broke"},
                          3: {"stage": "stalled", "pr": 3, "note": "session s dead"},
                          4: {"stage": "ai-review", "pr": 4, "session": "S1"}})
        before = self.state()
        before["requests"] = [{"id": "r1", "kind": "retry", "payload": {"task": 1}, "status": "open", "since": OLD}]
        (self.dir / "state.json").write_text(json.dumps(before, indent=1) + "\n")
        self.gh({str(n): {"out": {"state": "OPEN"}} for n in range(1, 5)})
        self.sessions(["S1"])
        for run in (1, 2):
            with self.subTest(run=run):
                r = self.sync(agterm=True)
                self.assertEqual(r.returncode, 0, r.stderr)
                after = self.state()
                self.assertEqual(after["tasks"], before["tasks"])
                self.assertEqual(after["requests"], before["requests"])
                self.assertEqual(new_items(before, after), [])

    def test_sync_state_md_matches_rendered_state(self):
        self.write_state({1: {"stage": "blocked", "pr": 1, "note": "fix failed"},
                          2: {"stage": "implementation", "pr": 2},
                          3: {"stage": "ai-review", "pr": 3, "session": "S2"}},
                         md=md_for([(1, "blocked", "1"), (2, "implementation", "2"), (3, "ai-review", "3")])
                         .replace("Phase: running", "Phase: planning"))
        self.gh({str(n): {"out": {"state": "OPEN"}} for n in (1, 2, 3)})
        self.sessions(["S1"])
        r = self.sync(agterm=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        md = (self.dir / "state.md").read_text()
        self.assertEqual(load_state_module().render_md(self.state(), md), md)
        self.assertEqual([l for l in md.splitlines() if l.startswith("Phase:")], [f"Phase: {self.state()['phase']}"])
        rows = {c[1].strip(): c[2].strip() for c in (l.split("|") for l in md.splitlines())
                if len(c) > 8 and c[1].strip() in ("1", "2", "3")}
        self.assertEqual(rows, {"1": "blocked", "2": "pr-review", "3": "stalled"})

    def test_unknown_pr_state_makes_no_pr_change(self):
        tasks = {1: {"stage": "blocked", "note": "fix failed"},
                 2: {"stage": "ai-review", "session": "S1"},
                 3: {"stage": "ai-review", "session": "S2"},
                 4: {"stage": "implementation", "session": "S2"},
                 5: {"stage": "implementation", "session": "S1"}}
        with_pr = {n: dict(t, pr=n) for n, t in tasks.items()}
        self.sessions(["S1"])
        cases = (("gh fails", with_pr, {str(n): {"rc": 1} for n in tasks}, None),
                 ("missing from --pr-states", with_pr, {}, "[]"),
                 ("no pr", tasks, {}, None))
        for name, recorded, gh, prs in cases:
            with self.subTest(name):
                self.write_state(recorded)
                self.gh(gh)
                r = self.sync(agterm=True, args=() if prs is None else self.pr_states(prs))
                self.assertEqual(r.returncode, 0, r.stderr)
                after = self.state()["tasks"]
                for n in (1, 2, 5):
                    self.assertEqual(after[str(n)], dict(recorded[n], updated=OLD))
                self.assertEqual([after[n]["stage"] for n in "34"], ["stalled", "stalled"])


if __name__ == "__main__":
    unittest.main()
