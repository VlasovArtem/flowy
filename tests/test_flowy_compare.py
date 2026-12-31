"""bin/flowy_compare.py and `flowy-stats --compare`: the #657 Part 7 metrics of two task sets, no model call."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest

from tests.helpers import BIN, ROOT, write
from tests.state_helper import write_state

sys.path.insert(0, str(BIN))
import flowy_compare  # noqa: E402

MODEL = "claude-sonnet-5-5"
FIELDS = dict(input=10, output=20, cache_read=30, cache_write_5m=40, cache_write_1h=50)  # 150 tokens
NO_PRS = lambda pr: None  # noqa: E731
NO_BUGS = lambda: None  # noqa: E731


class CompareCase(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = pathlib.Path(tmp.name).resolve()
        self.ws = self.root / "ws"
        self.home = self.root / "home"
        self.home.mkdir()
        write(self.ws, "flowy.yaml", f"repo: {self.root}\n")

    def feature(self, name, tasks, events=(), findings=()):
        """state.json with `tasks` ({n: fields}); events and findings are written as jsonl."""
        fdir = self.ws / "features" / name
        write_state(fdir, {"feature": name, "stage": "todo", "needs": [], "github_repo": "o/r",
                                               "tasks": {n: {"stage": "merged", **t} for n, t in tasks.items()}})
        if events:
            write(fdir, "events.jsonl", "".join(json.dumps(e) + "\n" for e in events))
        if findings:
            write(fdir, "findings.jsonl", "".join(json.dumps(f) + "\n" for f in findings))
        return fdir

    def plan(self, fdir, n, review):
        write(fdir, f"tasks/{n}/0_plan.md", f"---\ntask: {n}\nreview: {review}\n---\n\n# Task {n}\n")

    def snap(self, fdir, n, name, step, usd, updated, models=None, **extra):
        """One cost snapshot of task `n` (None: feature level)."""
        if models is None:
            models = {MODEL: {**FIELDS, "messages": 1, "usd": usd}}
        rel = f"tasks/{n}/cost/{name}.json" if n else f"cost/{name}.json"
        write(fdir, rel, json.dumps({"session_id": name, "spawn": name, "step": step, "updated": updated,
                                     "models": models, "usd": usd, **extra}))

    def collect(self, spec, **kw):
        kw.setdefault("pr_size", NO_PRS)
        kw.setdefault("bug_issues", NO_BUGS)
        kw.setdefault("home", self.home)
        return flowy_compare.collect(self.ws, flowy_compare.select(self.ws, spec), **kw)

    def rows(self, report):
        return {r["key"]: r for r in report["tasks"]}


def ev(type_, task, ts="2026-12-20T11:00:00", n=[0], **data):
    n[0] += 1
    return {"v": "1.1", "id": f"e{n[0]}", "feature": "feat", "task": str(task), "attempt": 1, "type": type_,
            "ts": ts, "data": data}


class CompareTest(CompareCase):
    def test_metrics_from_fixture(self):
        events = [ev("decision", 1, ts="2026-12-20T10:00:00"),
                  ev("red-invalid", 1), ev("red-invalid", 3), ev("red-ok", 2), ev("red-unjudged", 3),
                  ev("ci-failed", 2),
                  ev("checks-failed", 1, failed=["unit"]), ev("checks-failed", 2, failed=["lint", "unit"]),
                  ev("checks-failed", 3, failed=["lint"]),
                  ev("question", 1), ev("question", 3), ev("red-invalid", 9),
                  ev("question", 2, kind="visual-ok", k=1)]
        findings = [{"task": "1", "severity": "major", "status": "accepted"},
                    {"task": "2", "severity": "critical", "status": "accepted"},
                    {"task": "3", "severity": "major", "status": "rejected"},
                    {"task": "3", "severity": "minor", "status": "accepted"}]
        fdir = self.feature("feat", {"1": {}, "2": {}, "3": {}}, events, findings)
        self.snap(fdir, 1, "a1", "tests", 0.5, "2026-12-20T10:10:00")
        self.snap(fdir, 1, "a2", "implement", 0.5, "2026-12-20T10:20:00")
        self.snap(fdir, 2, "b1", "tests", 0.5, "2026-12-20T10:10:00")
        self.snap(fdir, 2, "b2", "tests", 0.5, "2026-12-20T10:30:00")
        self.snap(fdir, 2, "b3", "decider", 0.25, "2026-12-20T10:40:00")
        self.snap(fdir, 2, "b4", "implement", 0.75, "2026-12-20T10:50:00")
        for i, at in enumerate(("10:10", "10:30", "10:50")):
            self.snap(fdir, 3, f"c{i}", "tests", 1.0, f"2026-12-20T{at}:00")
        self.snap(fdir, 3, "c3", "decider", 0.5, "2026-12-20T11:10:00")
        self.snap(fdir, 3, "c4", "implement", 2.5, "2026-12-20T11:20:00")
        self.snap(fdir, None, "plan", "orchestrator", 1.0, "2026-12-19T09:00:00")
        self.snap(fdir, None, "run", "orchestrator", 3.0, "2026-12-21T09:00:00")

        report = self.collect("feat")
        m = report["metrics"]
        self.assertEqual(sorted(self.rows(report)), ["feat#1", "feat#2", "feat#3"])
        self.assertEqual((m["cost_usd"]["median"], m["cost_usd"]["mean"]), (2, 3))
        self.assertEqual((m["tokens"]["median"], m["tokens"]["mean"]), (600, 550))  # 300, 600, 750
        self.assertAlmostEqual(m["orchestrator_share"]["planning"], 1 / 13)
        self.assertAlmostEqual(m["orchestrator_share"]["run"], 3 / 13)
        self.assertEqual(m["red_invalid"], {"invalid": 2, "runs": 4})
        rows = self.rows(report)
        self.assertEqual([rows[f"feat#{i}"]["retry_usd"] for i in (1, 2, 3)], [0, 0.5, 2.0])
        self.assertAlmostEqual(m["retry_usd"]["total"], 2.5)
        self.assertEqual([rows[f"feat#{i}"]["decider_usd"] for i in (1, 2, 3)], [0, 0.25, 0.5])
        self.assertAlmostEqual(m["decider_usd"]["mean"], 0.25)
        self.assertEqual(m["ci_failures"], 1)
        self.assertEqual(m["failed_unit_checks"], 2)
        self.assertEqual(m["accepted_critical_major"], 2)
        self.assertAlmostEqual(m["questions_per_task"], 2 / 3)
        self.assertEqual(report["unpriced"], [])

    def test_na_and_unpriced(self):
        fdir = self.feature("feat", {"1": {}})
        self.snap(fdir, 1, "a1", "implement", 1.0, "2026-12-20T10:00:00")
        self.snap(fdir, 1, "a2", "implement", 0, "2026-12-20T10:10:00",
                  models={"mystery-model": {**FIELDS, "messages": 1, "usd": None}})
        report = self.collect("feat")
        self.assertIsNone(report["metrics"]["bugs_after_merge"])
        self.assertIsNone(report["metrics"]["overruled_answers"])
        self.assertEqual(report["unpriced"], ["mystery-model"])
        text = flowy_compare.render(flowy_compare.compare(report, report))
        self.assertIn("unpriced: mystery-model", text)
        self.assertIn("left out of dollar totals", text)
        for name in ("bugs_after_merge", "overruled_answers"):
            lines = [line for line in text.splitlines() if name in line]
            self.assertTrue(lines, text)
            self.assertTrue(all("n/a" in line for line in lines), lines)

    def test_set_selectors(self):
        self.feature("606_x", {"1": {"created": "2026-12-01T10:00:00"}, "2": {"created": "2026-12-25T23:00:00"},
                               "3": {"created": "2026-12-02T10:00:00", "stage": "closed"}})
        self.feature("607_y", {"1": {"created": "2026-12-26T00:00:00"}, "2": {"created": "2026-11-30T23:59:59"}})
        keys = lambda spec: sorted(t.key for t in flowy_compare.select(self.ws, spec))  # noqa: E731
        with self.subTest("feature name skips closed tasks"):
            self.assertEqual(keys("606_x"), ["606_x#1", "606_x#2"])
        with self.subTest("task list"):
            self.assertEqual(keys("606_x#1,607_y#2"), ["606_x#1", "607_y#2"])
        with self.subTest("date range, inclusive"):
            self.assertEqual(keys("2026-12-01..2026-12-25"), ["606_x#1", "606_x#2"])
        with self.subTest("unknown feature"):
            with self.assertRaisesRegex(ValueError, "nope"):
                flowy_compare.select(self.ws, "nope")

    def test_bugs_after_merge(self):
        fdir = self.feature("feat", {"1": {"pr": 41}, "2": {"pr": 4}, "3": {"pr": 7}, "4": {"pr": 8}})
        for n in (1, 2, 3, 4):
            self.snap(fdir, n, f"s{n}", "implement", 1.0, "2026-12-20T10:00:00")
        issues = [{"number": 1, "title": "crash", "body": "regression from #41"},
                  {"number": 2, "title": "other", "body": "see #99"},
                  {"number": 3, "title": "bug after #4 merged", "body": ""},
                  {"number": 4, "title": "x", "body": "https://github.com/o/r/pull/7"}]
        report = self.collect("feat", bug_issues=lambda: issues)
        rows = self.rows(report)
        self.assertEqual([rows[f"feat#{i}"]["bugs"] for i in (1, 2, 3, 4)], [1, 1, 1, 0])
        self.assertEqual(report["metrics"]["bugs_after_merge"], 3)

    def test_groups_by_review_and_band(self):
        tasks = {str(i): {"pr": i, "flowy_version": "1.0.0"} for i in range(1, 6)}
        tasks.update({"6": {"pr": 6}, "7": {"pr": 7}, "8": {"pr": 8}})
        fdir = self.feature("feat", tasks)
        sizes = {**{i: 50 for i in range(1, 6)}, 6: 150, 7: 450, 8: None}
        for n in range(1, 9):
            self.plan(fdir, n, "fast" if n >= 7 else "standard")
            self.snap(fdir, n, f"s{n}", "implement", float(n), "2026-12-20T10:00:00")
        report = self.collect("feat", pr_size=lambda pr: sizes[pr])
        groups = {(g["review"], g["band"]): g for g in flowy_compare.compare(report, report)["groups"]}
        self.assertEqual(sorted(groups), [("fast", ">400"), ("fast", "unknown"), ("standard", "100-400"),
                                          ("standard", "<100")])
        big = groups[("standard", "<100")]
        self.assertEqual((big["a"]["count"], big["b"]["count"], big["small"]), (5, 5, False))
        self.assertEqual((big["a"]["median"], big["a"]["mean"]), (3, 3))
        for key in (("standard", "100-400"), ("fast", ">400"), ("fast", "unknown")):
            self.assertTrue(groups[key]["small"], key)
        text = flowy_compare.render(flowy_compare.compare(report, report))
        self.assertIn("(too small)", text)
        line = [x for x in text.splitlines() if "standard/<100" in x]
        self.assertEqual(len(line), 1, text)
        self.assertNotIn("too small", line[0])
        self.assertTrue([x for x in text.splitlines() if "fast/>400" in x and "too small" in x], text)
        by_version = {g["flowy_version"]: g
                      for g in flowy_compare.compare(report, report, group_by=("flowy_version",))["groups"]}
        self.assertEqual(sorted(by_version), ["1.0.0", "unknown"])
        self.assertEqual(by_version["1.0.0"]["a"]["count"], 5)
        self.assertEqual(by_version["unknown"]["a"]["count"], 3)

    def test_startup_from_old_transcripts(self):
        fdir = self.feature("feat", {"1": {}})
        self.snap(fdir, 1, "a", "implement", 1.0, "2026-12-20T10:00:00", startup={"tokens": 9000})
        self.snap(fdir, 1, "sess-b", "implement", 1.0, "2026-12-20T10:10:00")
        self.snap(fdir, 1, "sess-c", "implement", 1.0, "2026-12-20T10:20:00")
        usage = {"input_tokens": 100, "cache_creation_input_tokens": 900, "output_tokens": 5}
        line = {"type": "assistant", "timestamp": "2026-12-20T10:10:01Z", "message": {"model": MODEL, "usage": usage}}
        write(self.home, ".claude/projects/p/sess-b.jsonl", json.dumps(line) + "\n")
        report = self.collect("feat")
        self.assertEqual(report["metrics"]["startup_tokens"]["median"], 5000)
        self.assertEqual(report["metrics"]["startup_sessions"], "2 of 3")

    def test_cli_save_and_baseline(self):
        for name, usds in (("fa", (1.0, 3.0)), ("fb", (2.0,))):
            fdir = self.feature(name, {str(i + 1): {"pr": i + 1} for i in range(len(usds))})
            for i, usd in enumerate(usds):
                self.plan(fdir, i + 1, "standard")
                self.snap(fdir, i + 1, f"s{i}", "implement", usd, "2026-12-20T10:00:00")
        env = dict(os.environ, FLOWY_COMPARE_OFFLINE="1", HOME=str(self.home))
        saved = self.root / "b.json"

        def run(*args):
            r = subprocess.run([str(BIN / "flowy-stats"), "--ws-dir", str(self.ws), *args], env=env,
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout

        first = json.loads(run("--compare", "fa", "fb", "--save", str(saved), "--json"))
        data = json.loads(saved.read_text())
        self.assertEqual(data["version"], (ROOT / "VERSION").read_text().strip())
        for key in ("created", "sets", "tasks", "metrics", "groups", "pr_sizes"):
            self.assertIn(key, data)
        self.assertEqual(len(data["tasks"]), 2)
        second = json.loads(run("--compare", "-", "fb", "--baseline", str(saved), "--json"))
        self.assertEqual(second["metrics"]["cost_usd"]["a"], first["metrics"]["cost_usd"]["a"])
        self.assertEqual(first["metrics"]["cost_usd"]["a"]["median"], 2)
        side = lambda rep: {(g["review"], g["band"]): g["a"] for g in rep["groups"]}  # noqa: E731
        self.assertEqual(side(second), side(first))
        self.assertIn("n/a", run("--compare", "fa", "fb"))

    def test_missing_sources_orchestrator_scope_and_findings(self):
        findings = [{"task": "1", "stage": "review", "severity": "major", "status": "accepted"},
                    {"task": "1", "stage": "analyze", "severity": "major", "status": "accepted"},
                    {"stage": "plan-r1", "severity": "critical", "status": "accepted"}]
        fdir = self.feature("feat", {"1": {}, "2": {}}, [ev("decision", 1, ts="2026-12-20T10:00:00")], findings)
        self.snap(fdir, 1, "a1", "implement", 10.0, "2026-12-20T10:10:00")
        self.snap(fdir, None, "lint", "spec-lint", 2.0, "2026-12-19T09:00:00")
        self.snap(fdir, None, "orch", "orchestrator", 4.0, "2026-12-21T09:00:00")
        whole = self.collect("feat")
        self.assertEqual(whole["metrics"]["cost_usd"]["mean"], 10)  # the untracked task 2 is n/a, not 0
        self.assertEqual(whole["metrics"]["accepted_critical_major"], 2)  # review + taskless, not analyze
        self.assertAlmostEqual(whole["metrics"]["orchestrator_share"]["run"], 4 / 16)
        self.assertEqual(whole["metrics"]["orchestrator_share"]["planning"], 0)
        subset = self.collect("feat#1")
        self.assertEqual(subset["metrics"]["orchestrator_share"], whole["metrics"]["orchestrator_share"])
        self.assertEqual(subset["metrics"]["accepted_critical_major"], 1)

    def test_no_ledgers_are_na_and_repo_bound_pr_url(self):
        self.feature("feat", {"1": {"pr": 41}})
        m = self.collect("feat")["metrics"]
        for name in ("red_invalid", "accepted_critical_major", "questions_per_task", "cost_usd"):
            self.assertIsNone(m[name] if name != "cost_usd" else m[name]["mean"], name)
        issues = [{"title": "x", "body": "see https://github.com/other/project/pull/41"}]
        self.assertEqual(self.rows(self.collect("feat", bug_issues=lambda: issues))["feat#1"]["bugs"], 0)
        issues = [{"title": "x", "body": "see https://github.com/o/r/pull/41"}]
        self.assertEqual(self.rows(self.collect("feat", bug_issues=lambda: issues))["feat#1"]["bugs"], 1)

    def test_bug_issues_called_once(self):
        self.feature("feat", {"1": {"pr": 1}, "2": {"pr": 2}})
        calls = []
        self.collect("feat", bug_issues=lambda: calls.append(1) or [])
        self.assertEqual(len(calls), 1)

    def gh_result(self, payload):
        return subprocess.CompletedProcess([], 0, stdout=json.dumps(payload), stderr="")

    def test_gh_loads_pr_size_via_feature_dir(self):
        import flowy_github
        from unittest import mock
        fdir = self.feature("feat", {"1": {"pr": 5}})  # no tasks/1 folder
        calls = []

        def run_gh(args, **kw):
            calls.append(kw)
            return self.gh_result({"additions": 30, "deletions": 12})
        env = {k: v for k, v in os.environ.items() if k != "FLOWY_COMPARE_OFFLINE"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(flowy_github, "run_gh", run_gh):
            row = self.rows(self.collect("feat", pr_size=None))["feat#1"]
        self.assertTrue(calls)
        for kw in calls:
            self.assertEqual(kw.get("feature_dir"), str(fdir))
            self.assertNotIn("task_dir", kw)
        self.assertEqual(row["pr_size"], 42)
        self.assertEqual(row["band"], "<100")

    def test_gh_error_still_unknown(self):
        import flowy_github
        from unittest import mock
        fdir = self.feature("feat", {"1": {"pr": 5}})
        calls = []

        def run_gh(args, **kw):
            calls.append(kw)
            raise flowy_github.GitHubError("no workspace")
        env = {k: v for k, v in os.environ.items() if k != "FLOWY_COMPARE_OFFLINE"}
        with mock.patch.dict(os.environ, env, clear=True), mock.patch.object(flowy_github, "run_gh", run_gh):
            row = self.rows(self.collect("feat", pr_size=None, bug_issues=None))["feat#1"]
        self.assertTrue(calls)
        for kw in calls:
            self.assertEqual(kw.get("feature_dir"), str(fdir))
            self.assertNotIn("task_dir", kw)
        self.assertIsNone(row["pr_size"])
        self.assertEqual(row["band"], "unknown")
        self.assertIsNone(row["bugs"])

    def orchestrator_transcript(self, sid, stamps):
        """A transcript of `sid` with one equal output-only request per UTC stamp."""
        lines = [json.dumps({"timestamp": ts, "requestId": f"r{i}",
                             "message": {"id": f"m{i}", "model": MODEL, "usage": {"output_tokens": 1000}}})
                 for i, ts in enumerate(stamps)]
        write(self.home / ".claude" / "projects" / "p", f"{sid}.jsonl", "\n".join(lines) + "\n")

    def use_timezone(self, tz):
        import time
        old = os.environ.get("TZ")

        def restore():
            if old is None:
                os.environ.pop("TZ", None)
            else:
                os.environ["TZ"] = old
            time.tzset()
        self.addCleanup(restore)
        os.environ["TZ"] = tz
        time.tzset()

    def test_compare_startup_once_per_split_session(self):
        fdir = self.feature("feat", {"1": {}})
        # one task session split in two files: the startup counts once, from the file that has it
        self.snap(fdir, 1, "s.implement", "implement", 1.0, "2026-12-20T10:00:00", session_id="s", startup={"tokens": 9000})
        self.snap(fdir, 1, "s.review", "review", 1.0, "2026-12-20T10:01:00", session_id="s", subagent=True)
        # a split session whose files carry no startup: read once from its transcript
        self.snap(fdir, 1, "t.implement", "implement", 1.0, "2026-12-20T10:10:00", session_id="t")
        self.snap(fdir, 1, "t.review", "review", 1.0, "2026-12-20T10:11:00", session_id="t", subagent=True)
        usage = {"input_tokens": 100, "cache_creation_input_tokens": 900, "output_tokens": 5}
        line = {"type": "assistant", "timestamp": "2026-12-20T10:10:01Z", "message": {"model": MODEL, "usage": usage}}
        write(self.home, ".claude/projects/p/t.jsonl", json.dumps(line) + "\n")
        # feature-level sessions: their subagent files are run cost, not planning
        self.snap(fdir, None, "o", "orchestrator", 1.0, "2026-12-20T10:30:00Z", session_id="o")
        self.snap(fdir, None, "o.implement", "implement", 3.0, "2026-12-20T10:30:00Z", session_id="o", subagent=True)
        self.snap(fdir, None, "p.plan", "plan", 1.0, "2026-12-20T10:30:00Z", session_id="p")
        self.snap(fdir, None, "p.orchestrator", "orchestrator", 1.0, "2026-12-20T10:30:00Z", session_id="p")
        self.snap(fdir, None, "p.review", "review", 2.0, "2026-12-20T10:30:00Z", session_id="p", subagent=True)
        metrics = self.collect("feat")["metrics"]
        self.assertEqual(metrics["startup_sessions"], "2 of 2")
        self.assertEqual(metrics["startup_tokens"]["median"], 5000)
        share = metrics["orchestrator_share"]
        self.assertAlmostEqual(share["planning"], 1.0 / 12.0)
        self.assertAlmostEqual(share["run"], 7.0 / 12.0)

    def test_planning_split_at_first_event(self):
        self.use_timezone("Etc/GMT-3")  # local = UTC+3: the event at 13:00 local is 10:00Z
        fdir = self.feature("feat", {"1": {}}, [ev("decision", 1, ts="2026-12-20T13:00:00")])
        self.snap(fdir, 1, "a1", "implement", 1.0, "2026-12-20T13:10:00")
        self.orchestrator_transcript("orch", ["2026-12-20T09:50:00.000Z", "2026-12-20T10:01:00.000Z",
                                              "2026-12-20T10:02:00.000Z", "2026-12-20T10:03:00.000Z"])
        # one session that plans and then runs: its snapshot is updated after the first event
        self.snap(fdir, None, "orch", "orchestrator", 4.0, "2026-12-20T10:30:00Z")
        share = self.collect("feat")["metrics"]["orchestrator_share"]
        self.assertGreater(share["planning"], 0)
        self.assertAlmostEqual(share["run"], 3 * share["planning"])

    def test_planning_fraction_ignores_mapped_subagent_requests(self):
        self.use_timezone("Etc/GMT-3")
        fdir = self.feature("feat", {"1": {}}, [ev("decision", 1, ts="2026-12-20T13:00:00")])
        self.orchestrator_transcript("orch", ["2026-12-20T09:50:00.000Z"])
        sub = self.home / ".claude" / "projects" / "p" / "orch" / "subagents"
        later = [json.dumps({"timestamp": "2026-12-20T10:05:00.000Z", "requestId": f"s{i}",
                             "message": {"id": f"sm{i}", "model": MODEL, "usage": {"output_tokens": 1000}}})
                 for i in range(9)]
        write(sub, "agent-1.jsonl", "\n".join(later) + "\n")
        write(sub, "agent-1.meta.json", json.dumps({"agentType": "implementer"}))
        self.snap(fdir, None, "orch.orchestrator", "orchestrator", 1.0, "2026-12-20T10:30:00Z", session_id="orch")
        self.snap(fdir, None, "orch.implement", "implement", 9.0, "2026-12-20T10:30:00Z", session_id="orch",
                  subagent=True)
        share = self.collect("feat")["metrics"]["orchestrator_share"]
        self.assertAlmostEqual(share["planning"], 0.1)
        self.assertAlmostEqual(share["run"], 0.9)

    def test_planning_from_phase_steps(self):
        self.use_timezone("Etc/GMT-3")
        fdir = self.feature("feat", {"1": {}}, [ev("decision", 1, ts="2026-12-20T13:00:00")])
        upd = "2026-12-20T10:30:00Z"
        for name, step, usd in (("orch.specs", "specs", 1.0), ("orch.plan", "plan", 2.0),
                                ("orch.decompose", "decompose", 1.0), ("orch.orchestrator", "orchestrator", 4.0)):
            self.snap(fdir, None, name, step, usd, upd, session_id="orch")
        # a backfilled session: planning plus orchestrator
        self.snap(fdir, None, "old.planning", "planning", 0.5, upd, session_id="old")
        self.snap(fdir, None, "old.orchestrator", "orchestrator", 1.5, upd, session_id="old")
        share = self.collect("feat")["metrics"]["orchestrator_share"]
        self.assertAlmostEqual(share["planning"], 4.5 / 10.0)
        self.assertAlmostEqual(share["run"], 5.5 / 10.0)

    def test_planning_handover_mixed_sessions(self):
        self.use_timezone("Etc/GMT-3")
        fdir = self.feature("feat", {"1": {}}, [ev("decision", 1, ts="2026-12-20T13:00:00")])
        upd = "2026-12-20T10:30:00Z"
        for name, step in (("p.specs", "specs"), ("p.plan", "plan"), ("p.decompose", "decompose")):
            self.snap(fdir, None, name, step, 1.0, "2026-12-20T09:55:00Z", session_id="p")
        self.orchestrator_transcript("x", ["2026-12-20T09:50:00.000Z", "2026-12-20T10:01:00.000Z",
                                           "2026-12-20T10:02:00.000Z", "2026-12-20T10:03:00.000Z"])
        self.snap(fdir, None, "x", "orchestrator", 4.0, upd)
        share = self.collect("feat")["metrics"]["orchestrator_share"]
        self.assertAlmostEqual(share["planning"], 4.0 / 7.0)
        self.assertAlmostEqual(share["run"], 3.0 / 7.0)

    def test_planning_snapshots_only(self):
        fdir = self.feature("feat", {"1": {}}, [])
        upd = "2026-12-20T10:30:00Z"
        self.snap(fdir, None, "s.specs", "specs", 1.0, upd, session_id="s")
        self.snap(fdir, None, "s.plan", "plan", 1.0, upd, session_id="s")
        share = self.collect("feat")["metrics"]["orchestrator_share"]
        self.assertAlmostEqual(share["planning"], 1.0)
        self.assertAlmostEqual(share["run"], 0.0)

    def test_unhashable_step_does_not_raise(self):
        fdir = self.feature("feat", {"1": {}}, [])
        self.snap(fdir, None, "s", {}, 1.0, "2026-12-20T10:30:00Z")
        self.collect("feat")

    def subagent_transcript(self, sid, stamps):
        lines = [json.dumps({"timestamp": ts, "requestId": f"s{i}",
                             "message": {"id": f"sm{i}", "model": MODEL, "usage": {"output_tokens": 1000}}})
                 for i, ts in enumerate(stamps)]
        write(self.home / ".claude" / "projects" / "p" / sid / "subagents", "agent-1.jsonl", "\n".join(lines) + "\n")

    def test_planning_split_counts_subagent_requests(self):
        self.use_timezone("Etc/GMT-3")
        fdir = self.feature("feat", {"1": {}}, [ev("decision", 1, ts="2026-12-20T13:00:00")])
        self.orchestrator_transcript("orch", ["2026-12-20T09:50:00.000Z"])  # parent only plans
        self.subagent_transcript("orch", ["2026-12-20T10:10:00.000Z", "2026-12-20T10:11:00.000Z",
                                          "2026-12-20T10:12:00.000Z"])
        self.snap(fdir, None, "orch", "orchestrator", 4.0, "2026-12-20T10:30:00Z")
        share = self.collect("feat")["metrics"]["orchestrator_share"]
        self.assertAlmostEqual(share["run"], 3 * share["planning"])

    def test_planning_split_limited_to_recorded_interval(self):
        self.use_timezone("Etc/GMT-3")
        fdir = self.feature("feat", {"1": {}}, [ev("decision", 1, ts="2026-12-20T13:00:00")])
        # nine requests before the bind (left out of the snapshot), one before and one after the first event
        self.orchestrator_transcript("orch", [f"2026-12-20T08:0{i}:00.000Z" for i in range(9)]
                                     + ["2026-12-20T09:50:00.000Z", "2026-12-20T10:01:00.000Z"])
        self.snap(fdir, None, "orch", "orchestrator", 2.0, "2026-12-20T10:30:00Z",
                  before_bind={"requests": 9, "usd": 9.0})
        share = self.collect("feat")["metrics"]["orchestrator_share"]
        self.assertAlmostEqual(share["run"], share["planning"])

    def test_planning_split_event_with_offset(self):
        self.use_timezone("UTC")
        # 13:00+03:00 is 10:00Z: the 10:30Z request is run, the 09:50Z one planning
        fdir = self.feature("feat", {"1": {}}, [ev("decision", 1, ts="2026-12-20T13:00:00+03:00")])
        self.orchestrator_transcript("orch", ["2026-12-20T09:50:00.000Z", "2026-12-20T10:30:00.000Z"])
        self.snap(fdir, None, "orch", "orchestrator", 2.0, "2026-12-20T11:00:00Z")
        share = self.collect("feat")["metrics"]["orchestrator_share"]
        self.assertAlmostEqual(share["run"], share["planning"])

    def test_planning_no_events(self):
        self.use_timezone("Etc/GMT-3")
        fdir = self.feature("feat", {"1": {}})
        self.snap(fdir, 1, "a1", "implement", 1.0, "2026-12-20T13:10:00")
        self.orchestrator_transcript("orch", ["2026-12-20T09:50:00.000Z", "2026-12-20T10:01:00.000Z"])
        self.snap(fdir, None, "orch", "orchestrator", 4.0, "2026-12-20T10:30:00Z")
        share = self.collect("feat")["metrics"]["orchestrator_share"]
        self.assertEqual(share["planning"], 0)
        self.assertAlmostEqual(share["run"], 4 / 5)


    def test_reviewer_roles_baseline_loads(self):
        path = ROOT / "docs" / "measurements" / "baseline-2026-12-30-reviewer-roles.json"
        self.assertTrue(path.is_file(), "missing the committed baseline")
        report = flowy_compare.from_rows(json.loads(path.read_text(encoding="utf-8")))
        rows = report["tasks"]
        self.assertGreaterEqual(len({r["feature"] for r in rows}), 3)
        self.assertTrue(any(r.get("cost_usd") is not None for r in rows))
        self.assertTrue(any(r.get("accepted_critical_major") is not None for r in rows))
        metrics = flowy_compare.aggregate(rows)
        self.assertIsNotNone(metrics["cost_usd"])
        self.assertIsNotNone(metrics["accepted_critical_major"])


if __name__ == "__main__":
    unittest.main()
