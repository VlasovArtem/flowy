"""Tests for automation failure detection and bug drafts (AC-5, AC-6, AC-14):
`run_failure`, `save_drafts` (in-process, module loaded from the copied bin) and
`bug list|approve` (CLI, with a stateful fake `gh` on PATH; no network).

Conventions the implementation must follow (from the plan and the stages doc):
- cfg for `run_failure`/`save_drafts` is a dict with `ws_dir` (pathlib.Path), `auto_dir` (pathlib.Path)
  and `start_timeout` ("30m"); `run_failure` returns (source, detail) or None.
- the feature of run <n> is named in `<auto_dir>/runs/<n>/feature`; its state is
  `<ws_dir>/features/<name>/state.json`; the coordinator log is `<auto_dir>/runs/<n>/.run/coordinator.log`.
- draft file: `<auto_dir>/bugs/<issue>-<key>.json`, id = `<issue>-<key>`, with `state`
  (draft | filing | filed) and `number` (once filed)."""
import hashlib
import importlib.util
import json
import os
import pathlib
import subprocess
import sys
import time
import unittest
from importlib.machinery import SourceFileLoader
from unittest import mock

from tests import test_flowy_automation_poll as P
from tests.state_helper import read_state, write_state

FAKE_GH_STATE = r"""#!/usr/bin/env python3
# Stateful fake gh. State: $FAKE_GH_STATE = {labels, issues[{number,title,body}], events, fail_create}.
# Handles `issue create|list`, `label create|list` and `api` forms (GET/POST on .../issues and .../labels).
import glob, json, os, sys
sp = os.environ["FAKE_GH_STATE"]
st = json.load(open(sp))
argv = sys.argv[1:]
def save():
    json.dump(st, open(sp, "w"))
def opt(*names):
    for i, a in enumerate(argv):
        if a in names and i + 1 < len(argv):
            return argv[i + 1]
        for n in names:
            if a.startswith(n + "="):
                return a.split("=", 1)[1]
    return None
def fields():
    out = {}
    for i, a in enumerate(argv):
        if a in ("-f", "-F", "--field", "--raw-field") and i + 1 < len(argv) and "=" in argv[i + 1]:
            k, v = argv[i + 1].split("=", 1)
            out[k] = v
    return out
def raw_fields():
    out = []
    for i, a in enumerate(argv):
        if a in ("-f", "-F", "--field", "--raw-field") and i + 1 < len(argv) and "=" in argv[i + 1]:
            out.append(tuple(argv[i + 1].split("=", 1)))
    return out
def draft_states():
    d = os.environ.get("FAKE_DRAFT_DIR", "")
    return sorted(json.load(open(f)).get("state", "?") for f in glob.glob(d + "/*.json"))
def list_issues(paged):
    want_state = fields().get("state", "open")
    want_label = fields().get("labels")
    items = [{"number": i["number"], "title": i["title"], "body": i["body"], "state": i.get("state", "open")}
             for i in st["issues"]
             if want_state in ("all", i.get("state", "open")) and (not want_label or want_label in i.get("labels", []))]
    st["events"].append("issue-list")
    save()
    if paged:
        for k in range(0, max(len(items), 1), 2):
            print(json.dumps(items[k:k + 2]))
    else:
        print(json.dumps(items))
def create_issue(title, body, url, labels=()):
    if st.get("fail_create"):
        st["events"].append("issue-create-failed")
        save()
        sys.stderr.write("gh: boom\n")
        sys.exit(1)
    n = 100 + len(st["issues"])
    st["events"].append("issue-create states=" + ",".join(draft_states()))
    st["issues"].append({"number": n, "title": title, "body": body, "labels": list(labels), "state": "open"})
    save()
    if url:
        print(f"https://github.com/o/r/issues/{n}")
    else:
        print(json.dumps({"number": n, "title": title, "html_url": f"https://github.com/o/r/issues/{n}"}))
def label_create(name):
    st["events"].append("label-create")
    if name not in st["labels"]:
        st["labels"].append(name)
    save()
    print(json.dumps({"name": name}))
def label_list():
    print(json.dumps([{"name": n} for n in st["labels"]]))

if argv[:1] == ["issue"] and argv[1:2] == ["create"]:
    body = opt("--body", "-b")
    bf = opt("--body-file", "-F")
    if body is None and bf:
        body = sys.stdin.read() if bf == "-" else open(bf).read()
    create_issue(opt("--title", "-t"), body or "", True)
elif argv[:1] == ["issue"] and argv[1:2] == ["list"]:
    list_issues(False)
elif argv[:1] == ["label"] and argv[1:2] == ["create"]:
    label_create(argv[2])
elif argv[:1] == ["label"] and argv[1:2] == ["list"]:
    label_list()
elif argv[:1] == ["api"]:
    path = next((a for a in argv[1:] if "repos/" in a), "")
    post = (opt("-X", "--method") or "GET").upper() == "POST"
    f = fields()
    if path.endswith("/labels"):
        label_create(f.get("name", "")) if post else label_list()
    elif path.endswith("/issues"):
        if post:
            create_issue(f.get("title"), f.get("body", ""), False, [v for k, v in raw_fields() if k == "labels[]"])
        else:
            list_issues("--paginate" in argv)
    else:
        sys.stderr.write("fake gh: unsupported api path " + path + "\n")
        sys.exit(1)
else:
    sys.stderr.write("fake gh: unsupported " + " ".join(argv) + "\n")
    sys.exit(1)
"""


def load_module(script):
    loader = SourceFileLoader("flowy_automation_bugs_under_test", str(script))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


def dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def failure_key(source, detail):
    return hashlib.sha1((source + detail).encode()).hexdigest()[:12]


class BugBase(P.Base):
    def setUp(self):
        super().setUp()
        self.m = load_module(self.script)
        self.auto_dir.mkdir(parents=True, exist_ok=True)
        self.bugs_dir = self.auto_dir / "bugs"
        self.cfg = {"ws_dir": self.ws_dir, "auto_dir": self.auto_dir, "start_timeout": "30m"}
        self.write_yaml()

    # --- run / feature fixtures
    def make_run(self, n=7, feature="f1", started=None, pid=None, tasks=None, phase="running", log=None):
        run_dir = self.runs_dir / str(n)
        (run_dir / ".run").mkdir(parents=True, exist_ok=True)
        entry = {"issue": n, "pid": os.getpid() if pid is None else pid, "session": "s",
                 "started": int(time.time()) if started is None else started, "dir": str(run_dir)}
        if feature:
            (run_dir / "feature").write_text(feature + "\n")
            fdir = self.ws_dir / "features" / feature
            fdir.mkdir(parents=True, exist_ok=True)
            self.write_state(feature, tasks if tasks is not None else {"1": {"stage": "implementation"}}, phase)
        if log is not None:
            (run_dir / ".run" / "coordinator.log").write_text(log)
        runs_path = self.auto_dir / "runs.json"
        runs = json.loads(runs_path.read_text()) if runs_path.exists() else {}
        runs[str(n)] = entry
        runs_path.write_text(json.dumps(runs))
        return entry

    def write_state(self, feature, tasks, phase="running"):
        write_state(self.ws_dir / "features" / feature, {"stage": "implementation", "phase": phase, "tasks": tasks})

    # --- CLI
    def bug(self, *args, **env):
        e = dict(self.env)
        e.update(env)
        return subprocess.run(
            [str(self.script), "--workspace", "demo", "bug", *args],
            cwd=self.outside, env=e, capture_output=True, text=True, timeout=120,
        )

    def drafts(self):
        return sorted(self.bugs_dir.glob("*.json")) if self.bugs_dir.is_dir() else []

    def draft(self, path):
        return json.loads(pathlib.Path(path).read_text())


class FailureTests(BugBase):
    def failure(self, entry):
        f = self.m.run_failure(entry, self.cfg)
        self.assertIsNotNone(f, "expected a failure")
        return tuple(f)

    def test_task_failed(self):
        entry = self.make_run(tasks={"1": {"stage": "merged"}, "2": {"stage": "failed", "note": "x"}})
        self.assertEqual(self.failure(entry), ("task-2", "x"))

    def test_dead_pid_before_waiting_review(self):
        entry = self.make_run(pid=dead_pid(), phase="running", log="start\nlast line boom\n")
        self.assertEqual(self.failure(entry), ("process", "last line boom"))
        for phase in ("specs", "plan", "approved"):
            self.write_state("f1", {"1": {"stage": "todo"}}, phase)
            self.assertEqual(self.failure(entry)[0], "process", phase)
        # past waiting-review or in it: a dead coordinator is not a failure
        for phase in ("waiting-review", "done"):
            self.write_state("f1", {"1": {"stage": "pr-review"}}, phase)
            self.assertIsNone(self.m.run_failure(entry, self.cfg), phase)
        # a live pid with an unfinished feature is not a failure either
        live = self.make_run(n=8, feature="f2", phase="running")
        self.assertIsNone(self.m.run_failure(live, self.cfg))

    def test_start_timeout(self):
        old = self.make_run(feature=None, started=int(time.time()) - 3 * 3600)
        f = self.m.run_failure(old, self.cfg)
        self.assertIsNotNone(f)
        self.assertEqual(f[0], "timeout")
        self.assertTrue(f[1])
        fresh = self.make_run(n=8, feature=None, started=int(time.time()) - 60)
        self.assertIsNone(self.m.run_failure(fresh, self.cfg))

    def test_blocked_not_failure(self):
        entry = self.make_run(pid=dead_pid(), tasks={"1": {"stage": "todo"}}, phase="running")
        path = self.ws_dir / "features" / "f1" / "state.json"
        state = read_state(self.ws_dir / "features" / "f1")
        self.assertEqual(self.failure(entry)[0], "process")
        state["needs"] = [{"id": "q1", "text": "which db?"}]
        write_state(self.ws_dir / "features" / "f1", state)
        self.assertIsNone(self.m.run_failure(entry, self.cfg))
        state["needs"] = []
        state["tasks"] = {"1": {"stage": "blocked", "note": "needs input"}, "2": {"stage": "todo"}}
        write_state(self.ws_dir / "features" / "f1", state)
        self.assertIsNone(self.m.run_failure(entry, self.cfg))

    def test_closed_feature_not_failure(self):
        entry = self.make_run(pid=dead_pid(), phase="running")
        for stage in ("closed", "released"):
            path = self.ws_dir / "features" / "f1" / "state.json"
            state = read_state(self.ws_dir / "features" / "f1")
            state["stage"] = stage
            write_state(self.ws_dir / "features" / "f1", state)
            self.assertIsNone(self.m.run_failure(entry, self.cfg), stage)

    def test_undecodable_log(self):
        entry = self.make_run(pid=dead_pid(), phase="running")
        (self.runs_dir / "7" / ".run" / "coordinator.log").write_bytes(b"ok\nbad \xe2\x82\n")
        self.assertEqual(self.failure(entry)[0], "process")

    def test_all_failures_listed(self):
        entry = self.make_run(tasks={"1": {"stage": "failed", "note": "x"}, "3": {"stage": "failed", "note": "z"}})
        self.assertEqual(list(self.m.run_failures(entry, self.cfg)), [("task-1", "x"), ("task-3", "z")])
        self.assertEqual(tuple(self.m.run_failure(entry, self.cfg)), ("task-1", "x"))


class DraftTests(BugBase):
    def poll_drafts(self):
        with mock.patch.dict(os.environ, {"PATH": self.env["PATH"], "FAKE_GH_LOG": str(self.gh_log),
                                          "FAKE_GH_FIXTURE": str(self.fixture)}):
            self.m.save_drafts(self.cfg)

    def test_one_draft_per_failure(self):
        self.make_run(tasks={"1": {"stage": "failed", "note": "x"}})
        self.poll_drafts()
        key1 = failure_key("task-1", "x")
        files = self.drafts()
        self.assertEqual([f.name for f in files], [f"7-{key1}.json"])
        d = self.draft(files[0])
        self.assertEqual(d["state"], "draft")
        self.assertIn(f"automation-failure-key: {key1}", d["body"])
        self.assertTrue(d["title"])
        self.poll_drafts()
        self.assertEqual([f.name for f in self.drafts()], [f"7-{key1}.json"])
        # a second distinct failure of the same feature gets its own draft; the first is kept
        self.write_state("f1", {"1": {"stage": "failed", "note": "x"}, "2": {"stage": "failed", "note": "y"}})
        self.poll_drafts()
        key2 = failure_key("task-2", "y")
        self.assertEqual(sorted(f.name for f in self.drafts()), sorted([f"7-{key1}.json", f"7-{key2}.json"]))
        self.assertEqual(self.draft(self.bugs_dir / f"7-{key1}.json")["state"], "draft")
        self.assertFalse(self.gh_log.exists(), "save_drafts must not call gh")

    def test_existing_draft_is_not_overwritten(self):
        self.make_run(tasks={"1": {"stage": "failed", "note": "x"}})
        self.poll_drafts()
        path = self.bugs_dir / f"7-{failure_key('task-1', 'x')}.json"
        self.assertTrue(path.is_file())
        d = self.draft(path)
        d["state"] = "filed"
        d["number"] = 5
        path.write_text(json.dumps(d))
        self.poll_drafts()
        self.assertEqual(self.draft(path)["state"], "filed")
        self.assertEqual(self.draft(path)["number"], 5)


@unittest.skipUnless(P.HAS_YQ, "yq is required")
class ApproveTests(BugBase):
    def setUp(self):
        super().setUp()
        self.gh_state = self.base / "gh_state.json"
        self.fake("gh", FAKE_GH_STATE)
        self.set_gh(labels=["automation-bug"])
        self.env["FAKE_GH_STATE"] = str(self.gh_state)
        self.env["FAKE_DRAFT_DIR"] = str(self.bugs_dir)

    def set_gh(self, labels=(), issues=(), fail_create=False):
        self.gh_state.write_text(json.dumps(
            {"labels": list(labels), "issues": list(issues), "events": [], "fail_create": fail_create}))

    def gh(self):
        return json.loads(self.gh_state.read_text())

    def add_draft(self, n=7, source="task-1", detail="x", state="draft"):
        key = failure_key(source, detail)
        self.bugs_dir.mkdir(parents=True, exist_ok=True)
        d = {"id": f"{n}-{key}", "issue": n, "key": key, "source": source, "detail": detail,
             "title": f"Automation failure: issue #{n} {source}",
             "body": f"Run for #{n} failed ({source}): {detail}\n\nautomation-issue: {n}\nautomation-failure-key: {key}\n",
             "state": state}
        (self.bugs_dir / f"{n}-{key}.json").write_text(json.dumps(d))
        return d

    def read_draft(self, d):
        return json.loads((self.bugs_dir / f"{d['id']}.json").read_text())

    def test_files_issue_once(self):
        d = self.add_draft()
        r = self.bug("approve", d["id"])
        self.assertEqual(r.returncode, 0, r.stderr)
        gh = self.gh()
        creates = [e for e in gh["events"] if e.startswith("issue-create")]
        self.assertEqual(len(creates), 1, gh["events"])
        self.assertIn("states=filing", creates[0])  # `filing` written before the create call
        self.assertEqual(len(gh["issues"]), 1)
        self.assertIn(f"automation-failure-key: {d['key']}", gh["issues"][0]["body"])
        self.assertIn("automation-issue: 7", gh["issues"][0]["body"])
        self.assertIn("automation-bug", gh["issues"][0]["labels"])
        after = self.read_draft(d)
        self.assertEqual(after["state"], "filed")
        self.assertEqual(int(after["number"]), gh["issues"][0]["number"])
        r2 = self.bug("approve", d["id"])
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertEqual(len(self.gh()["issues"]), 1)
        self.assertEqual(self.read_draft(d)["state"], "filed")
        r3 = self.bug("approve", "7-nonexistent")
        self.assertNotEqual(r3.returncode, 0)

    def test_failed_gh_leaves_approvable(self):
        d = self.add_draft()
        self.set_gh(labels=["automation-bug"], fail_create=True)
        r = self.bug("approve", d["id"])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn(self.read_draft(d)["state"], ("draft", "filing"))
        self.assertEqual(self.gh()["issues"], [])
        # retry without the failure files it
        self.set_gh(labels=["automation-bug"])
        r = self.bug("approve", d["id"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.read_draft(d)["state"], "filed")
        self.assertEqual(len(self.gh()["issues"]), 1)
        # a create that reached GitHub but was lost: retry finds the marker (page 2 of the listing) and files nothing
        d2 = self.add_draft(n=8, detail="lost", state="filing")
        others = [{"number": 1, "title": "a", "body": "no marker"}, {"number": 2, "title": "b", "body": "none"},
                  {"number": 3, "title": "c", "body": "nope"},
                  {"number": 41, "title": "dup", "state": "closed", "labels": ["automation-bug"],
                   "body": f"text\nautomation-issue: 8\nautomation-failure-key: {d2['key']}\n"},
                  {"number": 42, "title": "other issue", "state": "open", "labels": ["automation-bug"],
                   "body": f"automation-issue: 9\nautomation-failure-key: {d2['key']}\n"}]
        self.set_gh(labels=["automation-bug"], issues=others)
        r = self.bug("approve", d2["id"])
        self.assertEqual(r.returncode, 0, r.stderr)
        gh = self.gh()
        self.assertEqual([e for e in gh["events"] if e.startswith("issue-create")], [])
        after = self.read_draft(d2)
        self.assertEqual(after["state"], "filed")
        self.assertEqual(int(after["number"]), 41)

    def test_label_created_when_missing(self):
        d = self.add_draft()
        self.set_gh(labels=[])
        r = self.bug("approve", d["id"])
        self.assertEqual(r.returncode, 0, r.stderr)
        gh = self.gh()
        self.assertIn("automation-bug", gh["labels"])
        events = [e.split(" ")[0] for e in gh["events"]]
        self.assertIn("label-create", events)
        self.assertIn("issue-create", events)
        self.assertLess(events.index("label-create"), events.index("issue-create"))
        self.assertEqual(self.read_draft(d)["state"], "filed")


class ListTests(BugBase):
    def add(self, n, key, state, number=None, title="t"):
        self.bugs_dir.mkdir(parents=True, exist_ok=True)
        d = {"id": f"{n}-{key}", "issue": n, "key": key, "state": state, "title": title,
             "source": "task-1", "detail": "x", "body": f"automation-failure-key: {key}\n"}
        if number is not None:
            d["number"] = number
        (self.bugs_dir / f"{n}-{key}.json").write_text(json.dumps(d))

    def test_bug_list(self):
        r = self.bug("list")
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        self.add(7, "aaaaaaaaaaaa", "draft", title="First failure")
        self.add(8, "bbbbbbbbbbbb", "filed", number=55, title="Second failure")
        r = self.bug("list")
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        self.assertEqual(len(lines), 2, r.stdout)
        first = lines[0].split()
        self.assertEqual(first[:2], ["7-aaaaaaaaaaaa", "draft"])
        self.assertIn("First failure", lines[0])
        second = lines[1].split()
        self.assertEqual(second[:3], ["8-bbbbbbbbbbbb", "filed", "55"])
        self.assertIn("Second failure", lines[1])
        r = self.bug("list", "--state", "filed")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([l.split()[0] for l in r.stdout.splitlines()], ["8-bbbbbbbbbbbb"])
        r = self.bug("list", "--state", "filing")
        self.assertEqual((r.returncode, r.stdout), (0, ""), r.stderr)
        r = self.bug("list", "--state", "draft")
        self.assertEqual([l.split()[0] for l in r.stdout.splitlines()], ["7-aaaaaaaaaaaa"])


class UnreadableTests(BugBase):
    def test_bad_json_reported(self):
        self.bugs_dir.mkdir(parents=True)
        (self.bugs_dir / "7-bad.json").write_text("{nope")
        r = self.bug("list")
        self.assertEqual(r.returncode, 0)
        self.assertIn("ignoring unreadable", r.stderr)


@unittest.skipUnless(P.HAS_YQ, "yq is required")
class PollWiringTests(BugBase):
    def test_poll_saves_one_draft_and_frees_slot(self):
        self.write_yaml("  enabled: true\n  label: auto\n  max_concurrent: 1\n")
        alive = subprocess.Popen(["sleep", "60"])
        self.addCleanup(alive.wait)
        self.addCleanup(alive.kill)
        self.make_run(pid=alive.pid, tasks={"1": {"stage": "failed", "note": "x"}})
        self.set_pages([[P.issue(7), P.issue(8, created="2026-01-02T00:00:00Z")]])
        for _ in range(2):
            r = self.poll()
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([f.name for f in self.drafts()], [f"7-{failure_key('task-1', 'x')}.json"])
        self.assertEqual(len(self.spawn_calls()), 1)
        self.assertIn("8", sorted(self.runs_json()))


if __name__ == "__main__":
    unittest.main()
