"""bin/flowy-state sync: reconcile state.json with GitHub PR facts and agterm liveness (subprocess, fake gh/agtermctl)."""
import json
import os
import pathlib
import stat
import subprocess
import tempfile
import unittest

from tests.helpers import BIN

SCRIPT = str(BIN / "flowy-state")
OLD = "2026-01-01T00:00:00"

FAKE_GH = """#!/usr/bin/env python3
import json, os, subprocess, sys, time
open(os.path.join(os.environ["FAKE_DIR"], "gh_called"), "a").close()
cfg = json.load(open(os.path.join(os.environ["FAKE_DIR"], "gh.json")))
pr = sys.argv[3] if sys.argv[1:3] == ["pr", "view"] else "?"
c = cfg.get(pr, {})
if c.get("run"):
    subprocess.run(c["run"], check=True)
if c.get("sleep"):
    time.sleep(c["sleep"])
if c.get("rc"):
    print("boom", file=sys.stderr)
    sys.exit(c["rc"])
print(json.dumps(c.get("out", {})))
"""

FAKE_AGTERMCTL = """#!/usr/bin/env python3
import json, os, sys
d = os.environ["FAKE_DIR"]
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
        self.assertEqual([tasks[n]["stage"] for n in "123"], ["pr-review", "merged", "pr-review"])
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


if __name__ == "__main__":
    unittest.main()
