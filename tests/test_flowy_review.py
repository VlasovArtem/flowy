"""Tests for bin/flowy-review context preparation and revmux invocation flags."""
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tests.helpers import BIN, write, write_exec
from tests.state_helper import read_state


REVMUX_STUB = """#!/usr/bin/env python3
import json, os, pathlib, signal, sys
env = os.environ
args = sys.argv[1:]
def flag(name):
    i = args.index(name)
    return args[i + 1]
if "--dump-defaults" in args:
    d = pathlib.Path(flag("--dump-defaults")) / "prompts" / "profiles"
    d.mkdir(parents=True, exist_ok=True)
    for name in ("focused", "comprehensive", "expert", "final"):
        (d / (name + ".md")).write_text("---\\nname: " + name + "\\nroster:\\n"
            "  - {name: opus-bugs, lenses: [bugs], model: claude/opus:high}\\n"
            "  - {name: adversarial, lenses: [adversarial], model: codex/gpt-6.2-sol}\\n---\\nBody\\n")
    sys.exit(0)
if "new" in args:
    new_rc = int(env.get("STUB_NEW_RC", "0"))
    if new_rc:
        print("stub: new failed", file=sys.stderr)
        sys.exit(new_rc)
    tasks_dir = pathlib.Path(flag("--tasks-dir"))
    task = flag("--task")
    run = flag("--run")
    round_dir = tasks_dir / task / run
    round_dir.mkdir(parents=True, exist_ok=True)
    ctx = round_dir / "context"
    ctx.mkdir(exist_ok=True)
    print(json.dumps({
        "round_dir": str(round_dir),
        "task_file": str(round_dir / "task.md"),
        "scope": str(round_dir / "scope.md"),
        "goal": str(round_dir / "goal.md"),
        "profile": str(round_dir / "profile.md"),
        "context": str(ctx),
    }))
    sys.exit(0)
round_dir = pathlib.Path(flag("--tasks-dir")) / flag("--task") / flag("--run")
prof = flag("--profile")
if env.get("STUB_PROFILE_LOG"):
    with open(env["STUB_PROFILE_LOG"], "a") as log:
        log.write(prof + "\\n")
if prof in [p for p in env.get("STUB_BAD_PROFILES", "").split(",") if p]:
    print("unknown profile: " + prof, file=sys.stderr)
    sys.exit(2)
sfx = "_FALLBACK" if flag("--task").endswith("-fallback") else ""
def senv(name):
    return env.get(name + sfx)
report = round_dir / "report.md"
if "STUB_REPORT_BYTES" in env and not sfx:
    report.write_bytes(b"\\xff\\xfe\\x80 not utf-8")
elif senv("STUB_REPORT") is not None:
    report.write_text(senv("STUB_REPORT"))
if "STUB_REPORT_MODE" in env and not sfx:
    report.chmod(int(env["STUB_REPORT_MODE"], 8))
if senv("STUB_FINDINGS") is not None:
    (round_dir / "findings.json").write_text(senv("STUB_FINDINGS"))
if senv("STUB_MANIFEST") is not None:
    (round_dir / "manifest.json").write_text(senv("STUB_MANIFEST"))
if senv("STUB_EVENTS") is not None:
    (round_dir / "events.jsonl").write_text(senv("STUB_EVENTS"))
if env.get("STUB_RUN_LOG"):
    with open(env["STUB_RUN_LOG"], "a") as log:
        log.write(json.dumps(args) + "\\n")
sys.stdout.flush()
if env.get("STUB_SIGNAL") == "TERM":
    os.kill(os.getpid(), signal.SIGTERM)
sys.exit(int(senv("STUB_RC") or "0"))
"""

AGTERMCTL_STUB = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["STUB_AGTERM_LOG"], "a") as log:
    log.write(json.dumps(sys.argv[1:]) + "\\n")
"""

REPORT = "# Report\nAll good.\n"
NO_FINDINGS = '{"findings": []}'
ONE_FINDING = '{"findings": [{"severity": "major", "issue": "x"}]}'
GOOD = {"STUB_REPORT": REPORT, "STUB_FINDINGS": NO_FINDINGS}


DEGRADED_CODEX_MANIFEST = {
    "degraded": ["adversarial"],
    "agents": {
        "opus-bugs": {"executor": "claude", "requested_model": "claude-opus", "lenses": ["bugs"]},
        "adversarial": {"executor": "codex", "requested_model": "gpt-6.2-sol", "lenses": ["adversarial"]},
    },
}
CODEX_EVENTS = json.dumps({"type": "agent_degraded", "agent": "adversarial",
                           "text": "codex failed: ERROR: You've hit your usage limit. try again at 8:20 PM."}) + "\n"


def load_review_module():
    from importlib.machinery import SourceFileLoader
    import importlib.util
    loader = SourceFileLoader("flowy_review_mod", str(BIN / "flowy-review"))
    spec = importlib.util.spec_from_loader("flowy_review_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    sys.path.insert(0, str(BIN))
    loader.exec_module(mod)
    return mod


class FlowyReviewRunTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = pathlib.Path(self.tmp.name)
        self.repo = self.base / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q"], cwd=self.repo, check=True)
        write(self.repo, "CLAUDE.md", "SECRET_CLAUDE_GUIDE_BODY\n")
        write(self.repo, "AGENTS.md", "SECRET_AGENTS_GUIDE_BODY\n")

        self.feature_dir = self.base / "features" / "feat-1"
        self.task_dir = self.feature_dir / "tasks" / "1"
        write(self.feature_dir, "0_specs.md", "LONG_FEATURE_SPEC_BODY\n")
        write(self.task_dir, "0_plan.md", "TASK_PLAN_BODY\n")

        self.stub = self.base / "revmux"
        write_exec(self.stub, REVMUX_STUB)

        # Fake agtermctl first on PATH: records notifications, never reaches a real session.
        self.fake_bin = self.base / "fakebin"
        write_exec(self.fake_bin / "agtermctl", AGTERMCTL_STUB)
        self.agterm_log = self.base / "agtermctl.log"
        self.summary_path = self.task_dir / ".run" / "revmux-r1.json"

    def stub_environ(self, **stub_env):
        # FLOWY_AGENT of the calling session would override the profile under test
        env = {k: v for k, v in os.environ.items() if not k.startswith("STUB_") and k not in ("FLOWY_AGENT", "FLOWY_RESULT")}
        env["FLOWY_REVMUX_BIN"] = str(self.stub)
        env["PATH"] = f"{self.fake_bin}{os.pathsep}{env['PATH']}"
        env["STUB_AGTERM_LOG"] = str(self.agterm_log)
        env.update(getattr(self, "ws_env", {}))
        env.update(stub_env)
        return env

    def use_workspace(self, review_yaml):
        """A copy of bin/ with its own registry holding workspace `w`, so load_review_config reads `review_yaml`."""
        engine = self.base / "engine"
        shutil.copytree(BIN, engine / "bin", ignore=shutil.ignore_patterns("__pycache__"))
        ws = engine / "workspaces" / "w"
        ws.mkdir(parents=True)
        (ws / "flowy.yaml").write_text(f"repo: {self.repo}\nengine: model\n{review_yaml}")
        self.review_bin = engine / "bin"
        self.ws_env = {"FLOWY_WS": "w"}

    def run_real(self, *args, **stub_env):
        """A non-dry run of round r1; returns (CompletedProcess, summary dict or None)."""
        cmd = [
            str(getattr(self, "review_bin", BIN) / "flowy-review"),
            "run",
            "--task-dir", str(self.task_dir),
            "--feature-dir", str(self.feature_dir),
            "--workdir", str(self.repo),
            "--base", "main",
            "--round", "r1",
            *args,
        ]
        r = subprocess.run(cmd, cwd=getattr(self, "run_cwd", self.repo), env=self.stub_environ(**stub_env),
                           capture_output=True, text=True, timeout=60)
        summary = json.loads(self.summary_path.read_text()) if self.summary_path.is_file() else None
        return r, summary

    def reset_run(self):
        shutil.rmtree(self.task_dir / ".run", ignore_errors=True)
        self.agterm_log.unlink(missing_ok=True)

    def notifications(self):
        if not self.agterm_log.is_file():
            return []
        return [json.loads(line) for line in self.agterm_log.read_text().splitlines()]

    def assert_failed(self, r, summary, code):
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIsNotNone(summary, r.stderr)
        self.assertEqual(summary.get("outcome"), "failed", summary)
        self.assertTrue(summary.get("reason", "").startswith(f"{code}:"), summary)

    def assert_ok(self, r, summary):
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsNotNone(summary, r.stderr)
        self.assertEqual(summary.get("outcome"), "ok", summary)

    def run_dry(self, *extra_args):
        env = dict(os.environ)
        env["FLOWY_REVMUX_BIN"] = str(self.stub)
        cmd = [
            str(BIN / "flowy-review"),
            "run",
            "--task-dir", str(self.task_dir),
            "--feature-dir", str(self.feature_dir),
            "--workdir", str(self.repo),
            "--base", "main",
            "--dry-run",
            *extra_args,
        ]
        r = subprocess.run(cmd, cwd=self.repo, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_context_avoids_duplicating_guides_and_specs(self):
        res = self.run_dry("--level", "standard", "--round", "r1")
        round_dir = pathlib.Path(res["round_dir"])

        goal = (round_dir / "goal.md").read_text()
        self.assertIn("TASK_PLAN_BODY", goal)
        self.assertNotIn("LONG_FEATURE_SPEC_BODY", goal)
        self.assertIn("context/0_specs.md", goal)
        self.assertEqual((round_dir / "context" / "0_specs.md").read_text(), "LONG_FEATURE_SPEC_BODY\n")

        profile = (round_dir / "profile.md").read_text()
        self.assertIn("CLAUDE.md", profile)
        self.assertIn("AGENTS.md", profile)
        self.assertNotIn("SECRET_CLAUDE_GUIDE_BODY", profile)
        self.assertNotIn("SECRET_AGENTS_GUIDE_BODY", profile)

    def test_fast_level_passes_no_verify(self):
        res = self.run_dry("--level", "fast", "--round", "r1")
        self.assertEqual(res["profile"], "focused")
        self.assertIn("--no-verify", res["command"])

    def test_standard_level_keeps_verify(self):
        res = self.run_dry("--level", "standard", "--round", "r1")
        self.assertEqual(res["profile"], "comprehensive")
        self.assertNotIn("--no-verify", res["command"])

    def test_followup_round_downgrades_to_final_profile(self):
        res = self.run_dry("--level", "heavy", "--round", "r2", "--range", "abc123..HEAD")
        self.assertEqual(res["profile"], "final")
        self.assertIn("final", res["command"])

    def test_explicit_profile_overrides_followup_downgrade(self):
        res = self.run_dry("--level", "heavy", "--profile", "expert", "--round", "r2", "--range", "abc123..HEAD")
        self.assertEqual(res["profile"], "expert")

    def test_followup_accepted_in_context(self):
        accepted = write(self.base, "accepted-r1.md", "F1 | major | ACCEPTED_FINDING_BODY\n")
        res = self.run_dry("--level", "heavy", "--round", "r2", "--range", "abc..HEAD", "--accepted", str(accepted))
        round_dir = pathlib.Path(res["round_dir"])
        self.assertEqual((round_dir / "context" / "accepted-findings.md").read_text(), accepted.read_text())
        self.assertIn("context/accepted-findings.md", (round_dir / "scope.md").read_text())

    def test_accepted_missing_or_empty_fails(self):
        missing = self.base / "nosuch-accepted.md"
        empty = write(self.base, "empty-accepted.md", "")
        env = dict(os.environ, FLOWY_REVMUX_BIN=str(self.stub))
        for path in (missing, empty):
            with self.subTest(path=path.name):
                r = subprocess.run(
                    [str(BIN / "flowy-review"), "run", "--task-dir", str(self.task_dir), "--workdir", str(self.repo),
                     "--base", "main", "--round", "r2", "--range", "abc..HEAD", "--dry-run", "--accepted", str(path)],
                    cwd=self.repo, env=env, capture_output=True, text=True,
                )
                self.assertNotEqual(r.returncode, 0)
                self.assertNotIn("unrecognized arguments", r.stderr)
                self.assertIn(path.name, r.stderr)

    def test_bad_report_fails(self):
        cases = {
            "no report": ({}, "missing_report"),
            "blank report": ({"STUB_REPORT": "  \n"}, "blank_report"),
            "non-utf8 report": ({"STUB_REPORT_BYTES": "bad"}, "unreadable_report"),
            "mode 000 report": ({"STUB_REPORT": REPORT, "STUB_REPORT_MODE": "000"}, "unreadable_report"),
        }
        for name, (stub_env, code) in cases.items():
            for rc in (0, 1):
                with self.subTest(case=name, rc=rc):
                    self.reset_run()
                    r, summary = self.run_real(STUB_RC=str(rc), STUB_FINDINGS=NO_FINDINGS, **stub_env)
                    self.assert_failed(r, summary, code)
                    self.assertEqual(summary["report_md"], "")
                    self.assertEqual(summary["rc"], rc)
                    self.assertIn(f"flowy-review: {code}:", r.stderr)

    def test_stale_output_fails(self):
        cases = {
            "nothing written": ({}, ("report_md",)),
            "only findings rewritten": ({"STUB_FINDINGS": NO_FINDINGS}, ("report_md",)),
            "only report rewritten": ({"STUB_REPORT": REPORT}, ("findings_json",)),
        }
        for name, (stub_env, empty_keys) in cases.items():
            with self.subTest(case=name):
                self.reset_run()
                self.assert_ok(*self.run_real(**GOOD))
                r, summary = self.run_real(**stub_env)
                self.assert_failed(r, summary, "stale_report")
                for key in empty_keys:
                    self.assertEqual(summary[key], "", key)
                stale_file = "findings.json" if empty_keys == ("findings_json",) else "report.md"
                self.assertIn(stale_file, summary["reason"])

    def test_bad_findings_fails(self):
        cases = {
            "absent": (None, "missing_findings"),
            "invalid json": ("{oops", "bad_findings"),
            "a list": ("[]", "bad_findings"),
            "no findings key": ("{}", "bad_findings"),
            "findings not a list": ('{"findings": 1}', "bad_findings"),
        }
        for name, (text, code) in cases.items():
            with self.subTest(case=name):
                self.reset_run()
                stub_env = {"STUB_REPORT": REPORT}
                if text is not None:
                    stub_env["STUB_FINDINGS"] = text
                r, summary = self.run_real(**stub_env)
                self.assert_failed(r, summary, code)
                self.assertEqual(summary["findings_json"], "")
                self.assertTrue(summary["report_md"].endswith("report.md"), summary)
                self.assertTrue(pathlib.Path(summary["report_md"]).is_file())

    def test_unexpected_exit_fails(self):
        cases = {
            "exit 2": ({"STUB_RC": "2"}, 2),
            "killed by SIGTERM": ({"STUB_SIGNAL": "TERM"}, -15),
        }
        for name, (stub_env, rc) in cases.items():
            with self.subTest(case=name):
                self.reset_run()
                r, summary = self.run_real(**GOOD, **stub_env)
                self.assert_failed(r, summary, "revmux_exit")
                self.assertEqual(summary["rc"], rc)
                # each file is judged on its own, whatever the exit code
                self.assertTrue(summary["report_md"].endswith("report.md"), summary)
                self.assertTrue(summary["findings_json"].endswith("findings.json"), summary)

    def test_fresh_report_succeeds(self):
        for rc, findings in ((0, NO_FINDINGS), (1, ONE_FINDING)):
            with self.subTest(rc=rc):
                self.reset_run()
                r, summary = self.run_real(STUB_RC=str(rc), STUB_REPORT=REPORT, STUB_FINDINGS=findings)
                self.assert_ok(r, summary)
                self.assertEqual(summary["reason"], "")
                self.assertEqual(summary["rc"], rc)
                self.assertTrue(pathlib.Path(summary["report_md"]).is_file(), summary)
                self.assertTrue(pathlib.Path(summary["findings_json"]).is_file(), summary)

    def test_degraded_codex_round_is_not_ok(self):
        self.use_workspace("review:\n  engine: revmux\n  revmux:\n    fallback_model: none\n")
        r, summary = self.run_real(
            "--notify", "sess:pane", STUB_RC="1", STUB_REPORT=REPORT, STUB_FINDINGS=ONE_FINDING,
            STUB_MANIFEST=json.dumps(DEGRADED_CODEX_MANIFEST), STUB_EVENTS=CODEX_EVENTS)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsNotNone(summary, r.stderr)
        self.assertEqual(summary.get("outcome"), "degraded", summary)
        self.assertEqual(summary["missing"][0]["name"], "adversarial")
        self.assertIsNone(summary["fallback"])
        sent = self.notifications()
        self.assertTrue(any("REVMUX-DONE" in n[-1] and "missing=adversarial" in n[-1] for n in sent), sent)

    def fallback_setup(self, fallback_model="claude/sonnet:high"):
        cfg_dir = self.base / "revcfg"
        (cfg_dir / "prompts" / "profiles").mkdir(parents=True)
        (cfg_dir / "prompts" / "profiles" / "comprehensive.md").write_text(
            "---\nname: comprehensive\nroster:\n"
            "  - {name: opus-bugs, lenses: [bugs], model: claude/opus:high}\n"
            "  - {name: adversarial, lenses: [adversarial], model: codex/gpt-6.2-sol}\n---\nBody\n")
        self.use_workspace(
            "review:\n  engine: revmux\n  revmux:\n    fallback_model: %s\n    args: ['--config-dir=%s', '--profile', 'comprehensive', '--foo']\n"
            % (fallback_model, cfg_dir))
        return cfg_dir

    def first_run_env(self, run_log):
        return dict(STUB_RC="1", STUB_REPORT=REPORT, STUB_FINDINGS='{"findings": [{"id": "f1", "severity": "major", "issue": "x"}]}',
                    STUB_MANIFEST=json.dumps(DEGRADED_CODEX_MANIFEST), STUB_EVENTS=CODEX_EVENTS, STUB_RUN_LOG=str(run_log),
                    STUB_REPORT_FALLBACK="# Second\nfallback report\n",
                    STUB_FINDINGS_FALLBACK='{"findings": [{"id": "x1", "severity": "minor", "issue": "y"}]}',
                    STUB_MANIFEST_FALLBACK=json.dumps({"degraded": [], "agents": {
                        "adversarial": {"executor": "claude", "requested_model": "claude-sonnet", "lenses": ["adversarial"]}}}))

    def test_codex_missing_runs_one_fallback(self):
        cfg_dir = self.fallback_setup()
        run_log = self.base / "run.log"
        r, summary = self.run_real(**self.first_run_env(run_log))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsNotNone(summary, r.stderr)
        runs = [json.loads(l) for l in run_log.read_text().splitlines()]
        self.assertEqual(len(runs), 2, runs)
        first, second = runs

        def value(argv, name):
            return argv[argv.index(name) + 1]
        self.assertTrue(value(first, "--task").endswith("-task-1"))
        self.assertEqual(value(second, "--task"), value(first, "--task") + "-fallback")
        self.assertEqual(value(second, "--profile"), "comprehensive-fallback")
        cdir = value(second, "--config-dir")
        self.assertTrue(cdir.startswith(str(self.task_dir / ".run")), cdir)
        self.assertNotEqual(cdir, str(cfg_dir))
        self.assertEqual(second.count("--config-dir"), 1, second)
        self.assertEqual(second.count("--profile"), 1, second)
        self.assertFalse([a for a in second if a.startswith("--config-dir=")], second)
        self.assertNotIn("x", second)
        self.assertIn("--foo", second)
        self.assertNotIn("--no-verify", second)
        self.assertIn("{name: adversarial, lenses: [adversarial], model: claude/sonnet:high}",
                      (pathlib.Path(cdir) / "prompts" / "profiles" / "comprehensive-fallback.md").read_text())
        self.assertEqual(summary["outcome"], "degraded", summary)
        self.assertEqual([m["name"] for m in summary["missing"]], ["adversarial"])
        self.assertEqual(summary["fallback"]["outcome"], "ok")
        self.assertEqual(summary["fallback"]["model"], "claude/sonnet:high")
        self.assertEqual(summary["fallback"]["lenses"], ["adversarial"])
        findings = json.loads(pathlib.Path(summary["findings_json"]).read_text())["findings"]
        self.assertEqual([f["id"] for f in findings], ["f1", "fallback-x1"])
        report = pathlib.Path(summary["report_md"]).read_text()
        self.assertIn("All good.", report)
        self.assertIn("fallback report", report)
        # the fallback run gets its own inputs, not the first run's findings
        fb_dir = pathlib.Path(summary["fallback"]["round_dir"])
        self.assertTrue((fb_dir / "scope.md").is_file())
        self.assertTrue((fb_dir / "goal.md").is_file())
        self.assertNotIn("f1", (fb_dir / "goal.md").read_text())

    def test_fallback_resolves_partial_relative_config_and_last_profile(self):
        (self.repo / "partial").mkdir()
        (self.repo / "partial" / "marker.txt").write_text("mine")
        self.use_workspace("review:\n  engine: revmux\n  revmux:\n    fallback_model: claude/sonnet:high\n"
                           "    args: ['--config-dir', './partial', '--profile', 'expert', '--lenses=bugs']\n")
        self.run_cwd = self.base
        run_log = self.base / "run.log"
        r, summary = self.run_real(**self.first_run_env(run_log))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(summary["outcome"], "degraded", summary)
        second = [json.loads(l) for l in run_log.read_text().splitlines()][1]
        cdir = pathlib.Path(second[second.index("--config-dir") + 1])
        self.assertEqual((cdir / "marker.txt").read_text(), "mine")
        self.assertEqual(second[second.index("--profile") + 1], "expert-fallback")
        self.assertEqual(second.count("--profile"), 1, second)
        self.assertFalse([a for a in second if a.startswith("--lenses")], second)
        self.assertTrue((cdir / "prompts" / "profiles" / "expert-fallback.md").is_file())

    def test_invalid_fallback_model_stops_before_revmux(self):
        self.use_workspace("review:\n  engine: revmux\n  revmux:\n    fallback_model: codex/gpt\n")
        run_log = self.base / "run.log"
        r, summary = self.run_real(STUB_RUN_LOG=str(run_log), **GOOD)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("fallback_model", r.stderr)
        self.assertFalse(run_log.exists())
        self.assertIsNone(summary)

    def test_fallback_keeps_no_verify_of_fast_level(self):
        self.fallback_setup()
        run_log = self.base / "run.log"
        r, summary = self.run_real("--level", "fast", **self.first_run_env(run_log))
        self.assertEqual(r.returncode, 0, r.stderr)
        first, second = [json.loads(l) for l in run_log.read_text().splitlines()]
        self.assertIn("--no-verify", first)
        self.assertIn("--no-verify", second)

    def test_failed_fallback_is_fallback_failed(self):
        self.fallback_setup()
        for name, extra in (
            ("degraded again", {"STUB_MANIFEST_FALLBACK": json.dumps({"degraded": ["adversarial"], "agents": {
                "adversarial": {"executor": "claude", "requested_model": "claude-sonnet", "lenses": ["adversarial"]}}})}),
            ("exit 2", {"STUB_RC_FALLBACK": "2"}),
        ):
            with self.subTest(name):
                self.reset_run()
                run_log = self.base / f"run-{name.replace(' ', '-')}.log"
                r, summary = self.run_real(**{**self.first_run_env(run_log), **extra})
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertEqual(summary["outcome"], "failed", summary)
                self.assertTrue(summary["reason"].startswith("fallback_failed"), summary)
                self.assertIn("not retried automatically", summary["reason"])
                self.assertEqual(len(run_log.read_text().splitlines()), 2)
                self.assertEqual([m["name"] for m in summary["missing"]], ["adversarial"])
                self.assertEqual(summary["fallback"]["outcome"], "failed")

    def test_claude_usage_limit_pauses(self):
        fs = str(BIN / "flowy-state")
        env = self.stub_environ()
        subprocess.run([sys.executable, fs, str(self.feature_dir), "init", "--title", "t"], check=True,
                       capture_output=True, env=env)
        subprocess.run([sys.executable, fs, str(self.feature_dir), "task", "1", "stage=ai-review"], check=True,
                       capture_output=True, env=env)
        run_log = self.base / "run.log"
        manifest = {"degraded": ["opus-bugs"], "agents": {"opus-bugs": {
            "executor": "claude", "requested_model": "claude-opus", "lenses": ["bugs"]}}}
        r, summary = self.run_real(
            "--notify", "sess:pane", STUB_RC="1", STUB_REPORT=REPORT, STUB_FINDINGS=NO_FINDINGS,
            STUB_MANIFEST=json.dumps(manifest), STUB_RUN_LOG=str(run_log),
            STUB_EVENTS=json.dumps({"type": "agent_degraded", "agent": "opus-bugs",
                                    "text": "agent opus-bugs rate limited: rejected"}) + "\n")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertEqual(summary.get("outcome"), "paused", summary)
        sent = self.notifications()
        self.assertTrue(any("REVMUX-PAUSED" in n[-1] for n in sent), sent)
        st = read_state(self.feature_dir)
        needs = [n for n in st["needs"] if n.get("id") == "task-1"]
        self.assertEqual(len(needs), 1, st["needs"])
        self.assertEqual(str(needs[0].get("task")), "1")
        self.assertEqual(len(run_log.read_text().splitlines()), 1)

    def test_new_failure_writes_summary(self):
        self.assert_ok(*self.run_real(**GOOD))
        r, summary = self.run_real("--notify", "sess:pane", STUB_NEW_RC="2", **GOOD)
        self.assert_failed(r, summary, "new_failed")
        self.assertEqual(summary["rc"], 2)
        self.assertEqual(summary["profile"], "comprehensive")
        for key in ("round_dir", "report_md", "findings_json"):
            self.assertEqual(summary[key], "", key)
        self.assertIn("flowy-review: new_failed:", r.stderr)
        sent = self.notifications()
        self.assertEqual(len(sent), 1, sent)
        self.assertIn("REVMUX-FAILED", sent[0][-1])
        self.assertIn("reason=new_failed", sent[0][-1])

    def test_notifications(self):
        with self.subTest("ok run"):
            self.assert_ok(*self.run_real("--notify", "sess:pane", **GOOD))
            sent = self.notifications()
            self.assertEqual(len(sent), 1, sent)
            self.assertEqual(sent[0][:4], ["msg", "send", "--to", "sess:pane"])
            message = sent[0][-1]
            self.assertTrue(message.startswith("REVMUX-DONE "), message)
            paths = dict(part.split("=", 1) for part in message.split() if "=" in part)
            self.assertTrue(pathlib.Path(paths["report"]).is_file(), message)
            self.assertTrue(pathlib.Path(paths["findings"]).is_file(), message)

        with self.subTest("missing report"):
            self.reset_run()
            r, summary = self.run_real("--notify", "sess:pane", STUB_FINDINGS=NO_FINDINGS)
            self.assert_failed(r, summary, "missing_report")
            sent = self.notifications()
            self.assertEqual(len(sent), 1, sent)
            message = sent[0][-1]
            self.assertTrue(message.startswith("REVMUX-FAILED "), message)
            for part in ("round=r1", "level=standard", "profile=comprehensive", "rc=0", "reason=missing_report"):
                self.assertIn(part, message.split())
            self.assertNotIn("REVMUX-DONE", message)
            self.assertNotIn(str(self.base.resolve()), message)
            for text in ("report.md", "findings.json"):
                self.assertNotIn(text, message)

        for name, stub_env, rc in (("ok without notify", GOOD, 0), ("failed without notify", {}, 1)):
            with self.subTest(name):
                self.reset_run()
                r, _ = self.run_real(**stub_env)
                self.assertEqual(r.returncode, rc, r.stderr)
                self.assertEqual(self.notifications(), [])

    def test_dry_run_writes_no_summary(self):
        before = '{"outcome": "ok", "sentinel": true}\n'
        write(self.task_dir / ".run", "revmux-r1.json", before)
        r, _ = self.run_real("--dry-run", "--notify", "sess:pane")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.summary_path.read_text(), before)
        self.assertEqual(self.notifications(), [])

    # --- FLOWY_AGENT override picks the revmux profile (AC-14)
    @property
    def home(self):
        home = self.base / "home"
        if not home.exists():
            write(home, ".config/flowy/accounts.json", json.dumps({"codex": ["default"], "claude": ["default"]}))
        return home

    @property
    def profile_log(self):
        return self.base / "profiles.log"

    def agent_env(self, **extra):
        env = {"HOME": str(self.home), "XDG_CONFIG_HOME": str(self.home / ".config"),
               "STUB_PROFILE_LOG": str(self.profile_log), **GOOD}
        env.update(extra)
        return env

    def profiles_used(self):
        return self.profile_log.read_text().split() if self.profile_log.exists() else []

    def agent_profile(self, level, cfg, env):
        mod = load_review_module()
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.home / ".config")}):
            return mod.agent_profile(level, cfg, {"HOME": str(self.home), **env})

    def test_review_profile_for_agent(self):
        r, summary = self.run_real("--level", "standard", **self.agent_env(FLOWY_AGENT="codex"))
        self.assert_ok(r, summary)
        self.assertEqual(summary["profile"], "codex-only")
        self.assertEqual(summary["agent"], "codex")
        self.assertEqual(self.profiles_used(), ["codex-only"])
        # claude: revmux rejects claude-only -> fall back to the level profile
        self.reset_run()
        self.profile_log.unlink(missing_ok=True)
        r, summary = self.run_real("--level", "standard",
                                   **self.agent_env(FLOWY_AGENT="claude", STUB_BAD_PROFILES="claude-only"))
        self.assertIn("revmux does not know profile 'claude-only'; using 'comprehensive'", r.stderr)
        self.assertEqual(self.profiles_used(), ["claude-only", "comprehensive"])
        self.assertEqual(summary["profile"], "comprehensive")
        self.assert_ok(r, summary)

    def test_review_profile_for_agent_unit(self):
        self.assertEqual(self.agent_profile("standard", {}, {"FLOWY_AGENT": "claude"}), ("claude-only", "claude"))
        self.assertEqual(self.agent_profile("standard", {}, {"FLOWY_AGENT": "claude_1"}), ("claude-only", "claude"))
        self.assertEqual(self.agent_profile("standard", {}, {"FLOWY_AGENT": "codex"}), ("codex-only", "codex"))
        # an account suffix selects the same provider; no prefix parsing of unknown selectors
        self.assertEqual(self.agent_profile("standard", {}, {"FLOWY_AGENT": "codex_1"}), ("codex-only", "codex"))
        self.assertEqual(self.agent_profile("standard", {}, {"FLOWY_AGENT": "nope"}), ("comprehensive", None))

    def test_review_profiles_by_agent_config(self):
        cfg = {"revmux": {"profiles_by_agent": {"codex": {"heavy": "x"}}}}
        self.assertEqual(self.agent_profile("heavy", cfg, {"FLOWY_AGENT": "codex"}), ("x", "codex"))
        # a level the agent map does not name keeps the agent default
        self.assertEqual(self.agent_profile("standard", cfg, {"FLOWY_AGENT": "codex"}), ("codex-only", "codex"))
        # claude: profiles_by_agent > claude-only default > review.revmux.profiles
        cfg = {"revmux": {"profiles": {"standard": "p"},
                          "profiles_by_agent": {"claude": {"heavy": "x"}}}}
        self.assertEqual(self.agent_profile("heavy", cfg, {"FLOWY_AGENT": "claude"}), ("x", "claude"))
        self.assertEqual(self.agent_profile("standard", cfg, {"FLOWY_AGENT": "claude"}), ("claude-only", "claude"))

    def test_missing_codex_profile_does_not_launch_mixed_review(self):
        r, summary = self.run_real("--level", "standard",
                                   **self.agent_env(FLOWY_AGENT="codex", STUB_BAD_PROFILES="codex-only"))
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.profiles_used(), ["codex-only"])
        self.assertEqual(summary["profile"], "codex-only")
        self.assertIn("codex-only", r.stderr)

    def test_review_no_override_unchanged(self):
        r, summary = self.run_real("--level", "standard", **self.agent_env())
        self.assert_ok(r, summary)
        self.assertEqual(summary["profile"], "comprehensive")
        self.assertIsNone(summary.get("agent"))
        self.assertEqual(self.profiles_used(), ["comprehensive"])
        self.assertEqual(self.agent_profile("standard", {}, {}), ("comprehensive", None))

    def test_followup_round_honours_agent_override(self):
        self.assertEqual(self.agent_profile("heavy", {}, {"FLOWY_AGENT": "codex"}), ("codex-only", "codex"))
        self.assertEqual(self.agent_profile("heavy", {}, {}), ("expert", None))
        mod = load_review_module()
        env = {"HOME": str(self.home), "FLOWY_AGENT": "codex"}
        with patch.dict(os.environ, {"XDG_CONFIG_HOME": str(self.home / ".config")}):
            self.assertEqual(mod.agent_profile("heavy", {}, env, followup=True), ("codex-only", "codex"))
            cfg = {"revmux": {"profiles_by_agent": {"codex": {"followup": "fx"}}}}
            self.assertEqual(mod.agent_profile("heavy", cfg, env, followup=True), ("fx", "codex"))
            self.assertEqual(mod.agent_profile("heavy", {}, {"HOME": env["HOME"]}, followup=True), ("final", None))
            cenv = {**env, "FLOWY_AGENT": "claude"}
            self.assertEqual(mod.agent_profile("heavy", {}, cenv, followup=True), ("claude-only", "claude"))
            ccfg = {"revmux": {"profiles_by_agent": {"claude": {"followup": "fx"}}}}
            self.assertEqual(mod.agent_profile("heavy", ccfg, cenv, followup=True), ("fx", "claude"))
        self.summary_path = self.task_dir / ".run" / "revmux-r2.json"
        r, summary = self.run_real("--level", "heavy", "--round", "r2", "--range", "abc123..HEAD",
                                   **self.agent_env(FLOWY_AGENT="codex"))
        self.assert_ok(r, summary)
        self.assertEqual((summary["profile"], summary["agent"]), ("codex-only", "codex"))
        self.assertEqual(self.profiles_used(), ["codex-only"])

    def test_followup_without_override_and_bad_level_with_profile(self):
        self.summary_path = self.task_dir / ".run" / "revmux-r2.json"
        r, summary = self.run_real("--level", "heavy", "--round", "r2", "--range", "abc123..HEAD", **self.agent_env())
        self.assert_ok(r, summary)
        self.assertEqual(self.profiles_used(), ["final"])
        self.assertIsNone(summary.get("agent"))
        # an explicit --profile does not validate the level
        self.reset_run()
        self.summary_path = self.task_dir / ".run" / "revmux-r1.json"
        r, summary = self.run_real("--level", "bogus", "--profile", "expert", **self.agent_env())
        self.assert_ok(r, summary)

    def test_explicit_profile_wins_over_agent(self):
        r, summary = self.run_real("--level", "standard", "--profile", "expert",
                                   **self.agent_env(FLOWY_AGENT="codex"))
        self.assert_ok(r, summary)
        self.assertEqual(self.profiles_used(), ["expert"])


if __name__ == "__main__":
    unittest.main()
