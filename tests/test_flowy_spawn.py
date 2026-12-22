"""Unit tests for bin/flowy-spawn headless coordinator mode and adapters/agents/claude."""
import json
import os
import pathlib
import shutil
import subprocess
import tempfile
import unittest
import uuid

from tests.helpers import BIN, copy_tree, ROOT, write, write_exec

HAS_YQ = shutil.which("yq") is not None
SYSTEM_PATH = "/usr/bin:/bin"


def make_env(stub_dir, home, extra=None):
    """Isolated environment: symlinks to yq/python3/git + system essentials, no agtermctl, temp HOME."""
    stub_dir = pathlib.Path(stub_dir)
    stub_dir.mkdir(parents=True, exist_ok=True)
    for tool in ("yq", "python3", "git"):
        found = shutil.which(tool)
        if found and not (stub_dir / tool).exists():
            (stub_dir / tool).symlink_to(found)
    env = {
        "PATH": ":".join([str(stub_dir)] + SYSTEM_PATH.split(":")),
        "HOME": str(home),
    }
    env.update(extra or {})
    return env


@unittest.skipUnless(HAS_YQ, "yq is required")
class HeadlessSpawnTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = pathlib.Path(self._tmp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.stubs = self.base / "stubs"
        self.stubs.mkdir()

        # Isolated flowy home so workspace config, adapters, and pricing come from temp dir only
        self.fh = self.base / "flowy"
        copy_tree(BIN, self.fh / "bin")
        copy_tree(ROOT / "adapters", self.fh / "adapters")
        shutil.copy2(ROOT / "pricing.json", self.fh / "pricing.json")

        self.repo = self.base / "repo"
        self.repo.mkdir()
        subprocess.run(["git", "init", "-q", str(self.repo)], check=True)

        self.ws_dir = self.fh / "workspaces" / "ws"
        write(
            self.ws_dir,
            "flowy.yaml",
            "\n".join([
                f"repo: {self.repo}",
                "agents:",
                "  coordinator:",
                "    provider: claude",
                "    model: claude-sonnet-5-5",
                "    effort: high",
                "  codex_role:",
                "    provider: codex",
                "    model: gpt-6.2-sol",
                "permissions:",
                "  coordinator:",
                '    - "Bash(make test*)"',
                "",
            ]),
        )

        self.feature = self.ws_dir / "features" / "feat"
        self.task = self.feature / "tasks" / "1"
        self.task.mkdir(parents=True)
        self.brief = write(self.task, "brief.md", "Coordinate task 1 carefully.\n")

    def spawn(self, *args, task=None, extra_env=None):
        env = make_env(
            self.stubs,
            self.home,
            {
                "FLOWY_RUNTIME": "harness",
                "FLOWY_WS": "ws",
                "FLOWY_TASK_DIR": str(task or self.task),
                **(extra_env or {}),
            },
        )
        return subprocess.run(
            [str(self.fh / "bin" / "flowy-spawn"), *args],
            cwd=self.repo,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    def make_fake_claude(self, name, body):
        return write_exec(self.base / "fake_bins" / name, body)

    def test_spawn_launch_exports_agent_env(self):
        r = self.spawn(
            "--dry-run", "--name", "feat#1", "--step", "task-coordinator", "--role", "coordinator",
            "--brief", str(self.brief),
            extra_env={"FLOWY_AGENT": "claude", "FLOWY_ORCHESTRATOR_AGENT": "claude"},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("export FLOWY_AGENT=claude", r.stdout)
        self.assertIn("FLOWY_ORCHESTRATOR_AGENT=claude", r.stdout)
        self.assertRegex(r.stdout, r"export FLOWY_TASK_DIR=.* FLOWY_AGENT_SESSION=1")
        r = self.spawn("--dry-run", "--name", "feat#1", "--step", "task-coordinator", "--role", "coordinator",
                       "--brief", str(self.brief))
        self.assertNotIn("FLOWY_AGENT=", r.stdout)
        self.assertIn("FLOWY_AGENT_SESSION=1", r.stdout)

    def test_headless_launch_and_artifacts(self):
        capture_file = self.base / "capture.json"
        fake_claude = self.make_fake_claude(
            "claude-ok",
            f"""#!/usr/bin/env python3
import json, os, pathlib, sys
data = {{
    "argv": sys.argv[1:],
    "env": {{
        "FLOWY_TASK_DIR": os.environ.get("FLOWY_TASK_DIR"),
        "FLOWY_STEP": os.environ.get("FLOWY_STEP"),
        "FLOWY_SPAWN": os.environ.get("FLOWY_SPAWN"),
    }},
}}
pathlib.Path({str(capture_file)!r}).write_text(json.dumps(data))
run_dir = pathlib.Path(os.environ["FLOWY_TASK_DIR"]) / ".run"
(run_dir / "status").write_text("DONE pr=https://example/pr/1\\n")
print("fake-claude-stdout-line")
print("fake-claude-stderr-line", file=sys.stderr)
""",
        )

        r = self.spawn(
            "--headless",
            "--name", "feat#1",
            "--step", "task-coordinator",
            "--role", "coordinator",
            "--profile", "coordinator",
            "--brief", str(self.brief),
            extra_env={"FLOWY_CLAUDE_BIN": str(fake_claude)},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("agterm", r.stderr)

        run_dir = self.task / ".run"
        launch = run_dir / "launch-feat_1.sh"
        self.assertTrue(launch.exists(), "launch script missing")
        launch_lines = launch.read_text().splitlines()
        self.assertEqual(launch_lines[0], "#!/bin/zsh")
        launch_text = launch.read_text()
        for var in ("FLOWY_TASK_DIR", "FLOWY_STEP", "FLOWY_SPAWN"):
            self.assertIn(var, launch_text)

        self.assertTrue(capture_file.exists(), "fake claude was not invoked")
        captured = json.loads(capture_file.read_text())
        argv = captured["argv"]
        self.assertIn("-p", argv)
        p_idx = argv.index("-p")
        self.assertEqual(argv[p_idx + 1], "Coordinate task 1 carefully.")
        self.assertIn("--session-id", argv)
        sid = argv[argv.index("--session-id") + 1]
        uuid.UUID(sid)  # raises ValueError if not a valid UUID
        self.assertIn("--model", argv)
        self.assertEqual(argv[argv.index("--model") + 1], "claude-sonnet-5-5")
        self.assertIn("--effort", argv)
        self.assertEqual(argv[argv.index("--effort") + 1], "high")
        self.assertIn("--permission-mode", argv)
        self.assertEqual(argv[argv.index("--permission-mode") + 1], "auto")
        self.assertIn("--allowedTools", argv)
        tools = argv[argv.index("--allowedTools") + 1:]
        for required_tool in ("Agent", "Skill", "SendMessage", "Bash(make test*)"):
            self.assertIn(required_tool, tools)

        # Artifacts
        session_file = run_dir / "coordinator.session"
        spawn_file = run_dir / "coordinator.spawn"
        sessions_file = run_dir / "sessions.jsonl"
        log_file = run_dir / "coordinator.log"
        self.assertEqual(session_file.read_text().strip(), sid)
        spawn_id = spawn_file.read_text().strip()
        self.assertTrue(spawn_id)
        self.assertEqual(captured["env"]["FLOWY_SPAWN"], spawn_id)
        self.assertEqual(captured["env"]["FLOWY_STEP"], "task-coordinator")
        self.assertEqual(pathlib.Path(captured["env"]["FLOWY_TASK_DIR"]).resolve(), self.task.resolve())

        rows = [json.loads(line) for line in sessions_file.read_text().splitlines() if line.strip()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0].get("session_id"), sid)
        self.assertEqual(rows[0].get("spawn"), spawn_id)
        self.assertIn("fake-claude-stdout-line", log_file.read_text())
        self.assertIn("fake-claude-stderr-line", log_file.read_text())

        # Stdout contract
        out_lines = r.stdout.splitlines()
        self.assertIn(f"SESSION={sid}", out_lines)
        self.assertIn("DONE pr=https://example/pr/1", out_lines)

        # Non-zero fake claude exit still prints SESSION=<uuid> and propagates exit code
        task2 = self.feature / "tasks" / "2"
        task2.mkdir(parents=True)
        fake_fail = self.make_fake_claude(
            "claude-fail",
            """#!/bin/sh
echo "failing-run-output"
exit 7
""",
        )
        r_fail = self.spawn(
            "--headless",
            "--name", "feat#2",
            "--step", "task-coordinator",
            "--role", "coordinator",
            "--profile", "coordinator",
            "--brief", str(self.brief),
            task=task2,
            extra_env={"FLOWY_CLAUDE_BIN": str(fake_fail)},
        )
        self.assertEqual(r_fail.returncode, 7)
        sid2 = (task2 / ".run" / "coordinator.session").read_text().strip()
        uuid.UUID(sid2)
        self.assertIn(f"SESSION={sid2}", r_fail.stdout.splitlines())
        self.assertIn("failing-run-output", (task2 / ".run" / "coordinator.log").read_text())

    def test_fixer_profile_mkdir_under_features(self):
        real = self.fh / "bin" / "flowy"
        shutil.move(str(real), str(self.fh / "bin" / "flowy-real"))
        write_exec(real, '#!/bin/sh\nif [ "$1 $2" = "ws features" ]; then echo "$FAKE_FEATURES"; exit 0; fi\n'
                         'exec "$(dirname "$0")/flowy-real" "$@"\n')
        features = self.base / "features"
        allowed = {}
        for profile in ("fixer", "coordinator"):
            r = self.spawn("--headless", "--dry-run", "--name", "feat#1", "--step", "pr-fix", "--model", "claude-sonnet-5-5",
                           "--profile", profile,
                           "--brief", str(self.brief), extra_env={"FAKE_FEATURES": str(features)})
            self.assertEqual(r.returncode, 0, r.stderr)
            line = next(l for l in r.stdout.splitlines() if "--allowedTools" in l or "allowedTools" in l)
            allowed[profile] = line.replace("\\", "")  # the script escapes the pattern for the shell
        self.assertIn(f"Bash(mkdir {features}/*)", allowed["fixer"])
        self.assertNotIn("Bash(mkdir *)", allowed["fixer"])
        for kept in ("Read", "Grep", "Glob", "Edit", "Write", "Bash(git status*)", "Bash(git diff*)", "Bash(ls *)",
                     "Bash(wc *)"):
            self.assertIn(kept, allowed["fixer"])
        self.assertNotIn(f"Bash(mkdir {features}/*)", allowed["coordinator"])
        self.assertIn("Bash(mkdir *)", allowed["coordinator"])
        with self.subTest("ws features prints nothing"):
            r = self.spawn("--headless", "--dry-run", "--name", "feat#1", "--step", "pr-fix", "--model", "claude-sonnet-5-5",
                           "--profile", "fixer", "--brief", str(self.brief), extra_env={"FAKE_FEATURES": ""})
            self.assertEqual(r.returncode, 0, r.stderr)
            line = next(l for l in r.stdout.splitlines() if "allowedTools" in l)
            self.assertNotIn("Bash(mkdir", line.replace("\\", ""))

    def test_headless_dry_run(self):
        marker = self.base / "should-not-exist"
        fake_claude = self.make_fake_claude(
            "claude-dry",
            f"""#!/bin/sh
touch {str(marker)!r}
""",
        )
        run_dir = self.task / ".run"
        run_dir.mkdir(parents=True, exist_ok=True)
        existing_status = run_dir / "status"
        existing_status.write_text("EXISTING_STATUS\n")

        r = self.spawn(
            "--headless",
            "--dry-run",
            "--name", "feat#1",
            "--step", "task-coordinator",
            "--model", "claude-sonnet-5-5",
            "--profile", "coordinator",
            "--brief", str(self.brief),
            extra_env={"FLOWY_CLAUDE_BIN": str(fake_claude)},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.splitlines()
        self.assertTrue(lines, "expected launch script on stdout")
        self.assertEqual(lines[0], "#!/bin/zsh")
        self.assertIn(" -p ", r.stdout)
        self.assertIn("--session-id", r.stdout)
        self.assertIn("--model claude-sonnet-5-5", r.stdout)
        self.assertIn("--permission-mode auto", r.stdout)
        self.assertFalse(marker.exists(), "dry-run must not execute claude")
        self.assertFalse((run_dir / "sessions.jsonl").exists(), "dry-run must not write sessions.jsonl")
        self.assertFalse((run_dir / "coordinator.session").exists(), "dry-run must not write coordinator.session")
        self.assertFalse((run_dir / "coordinator.spawn").exists(), "dry-run must not write coordinator.spawn")
        self.assertEqual(existing_status.read_text(), "EXISTING_STATUS\n", "dry-run must not remove existing .run/status")

    def test_headless_resume_clears_questions_and_appends_log(self):
        calls_file = self.base / "resume_calls.jsonl"
        fake_claude = self.make_fake_claude(
            "claude-resume",
            f"""#!/usr/bin/env python3
import json, os, pathlib, sys
run_dir = pathlib.Path(os.environ["FLOWY_TASK_DIR"]) / ".run"
rec = {{
    "argv": sys.argv[1:],
    "spawn": os.environ.get("FLOWY_SPAWN"),
    "questions_existed": (run_dir / "questions.md").exists(),
    "status_existed": (run_dir / "status").exists(),
}}
with open({str(calls_file)!r}, "a") as fh:
    fh.write(json.dumps(rec) + "\\n")
call_num = sum(1 for _ in open({str(calls_file)!r}))
if call_num == 1:
    (run_dir / "questions.md").write_text("Which option?\\n")
    (run_dir / "status").write_text("PAUSED\\n")
    print("RUN1_OUTPUT")
elif call_num == 2:
    (run_dir / "questions.md").write_text("Follow-up?\\n")
    print("RUN2_OUTPUT")
else:
    (run_dir / "status").write_text("DONE pr=https://example/pr/9\\n")
    print("RUN3_OUTPUT")
""",
        )

        # 1. Initial launch
        r1 = self.spawn(
            "--headless",
            "--name", "feat#1",
            "--step", "task-coordinator",
            "--model", "claude-sonnet-5-5",
            "--profile", "coordinator",
            "--brief", str(self.brief),
            extra_env={"FLOWY_CLAUDE_BIN": str(fake_claude)},
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        run_dir = self.task / ".run"
        sid = (run_dir / "coordinator.session").read_text().strip()
        uuid.UUID(sid)
        orig_spawn = (run_dir / "coordinator.spawn").read_text().strip()
        self.assertTrue((run_dir / "questions.md").exists())
        self.assertTrue((run_dir / "status").exists())

        # 2. Resume with --prompt
        r2 = self.spawn(
            "--headless",
            "--resume", sid,
            "--name", "feat#1",
            "--step", "task-coordinator",
            "--model", "claude-sonnet-5-5",
            "--profile", "coordinator",
            "--prompt", "use option A",
            extra_env={"FLOWY_CLAUDE_BIN": str(fake_claude)},
        )
        self.assertEqual(r2.returncode, 0, r2.stderr)
        self.assertIn(f"SESSION={sid}", r2.stdout.splitlines())
        self.assertIn("STATUS=QUESTION", r2.stdout.splitlines())

        # 3. Resume with --brief
        answer_file = write(self.task, "answer.md", "use option B from brief\n")
        r3 = self.spawn(
            "--headless",
            "--resume", sid,
            "--name", "feat#1",
            "--step", "task-coordinator",
            "--model", "claude-sonnet-5-5",
            "--profile", "coordinator",
            "--brief", str(answer_file),
            extra_env={"FLOWY_CLAUDE_BIN": str(fake_claude)},
        )
        self.assertEqual(r3.returncode, 0, r3.stderr)
        self.assertIn(f"SESSION={sid}", r3.stdout.splitlines())
        self.assertIn("DONE pr=https://example/pr/9", r3.stdout.splitlines())

        calls = [json.loads(line) for line in calls_file.read_text().splitlines() if line.strip()]
        self.assertEqual(len(calls), 3)

        # Resume call #2 (--prompt)
        c2 = calls[1]
        self.assertFalse(c2["questions_existed"], "stale .run/questions.md must be removed before resume")
        self.assertFalse(c2["status_existed"], "stale .run/status must be removed before resume")
        self.assertIn("-p", c2["argv"])
        self.assertEqual(c2["argv"][c2["argv"].index("-p") + 1], "use option A")
        self.assertIn("--resume", c2["argv"])
        self.assertEqual(c2["argv"][c2["argv"].index("--resume") + 1], sid)
        self.assertNotIn("--session-id", c2["argv"])
        self.assertEqual(c2["spawn"], orig_spawn)

        # Resume call #3 (--brief)
        c3 = calls[2]
        self.assertFalse(c3["questions_existed"], "stale .run/questions.md must be removed before resume")
        self.assertIn("-p", c3["argv"])
        self.assertEqual(c3["argv"][c3["argv"].index("-p") + 1], "use option B from brief")
        self.assertIn("--resume", c3["argv"])
        self.assertEqual(c3["argv"][c3["argv"].index("--resume") + 1], sid)
        self.assertNotIn("--session-id", c3["argv"])
        self.assertEqual(c3["spawn"], orig_spawn)

        # Persistent artifacts
        self.assertEqual((run_dir / "coordinator.session").read_text().strip(), sid)
        self.assertEqual((run_dir / "coordinator.spawn").read_text().strip(), orig_spawn)
        log = (run_dir / "coordinator.log").read_text()
        self.assertLess(log.index("RUN1_OUTPUT"), log.index("RUN2_OUTPUT"))
        self.assertLess(log.index("RUN2_OUTPUT"), log.index("RUN3_OUTPUT"))
        rows = [json.loads(line) for line in (run_dir / "sessions.jsonl").read_text().splitlines() if line.strip()]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["spawn"], orig_spawn)

        # 4. Resume when coordinator.spawn is missing: persists recovered spawn and subsequent resume reuses it
        (run_dir / "coordinator.spawn").unlink()
        r4 = self.spawn(
            "--headless",
            "--resume", sid,
            "--name", "feat#1",
            "--step", "task-coordinator",
            "--model", "claude-sonnet-5-5",
            "--profile", "coordinator",
            "--prompt", "after missing spawn",
            extra_env={"FLOWY_CLAUDE_BIN": str(fake_claude)},
        )
        self.assertEqual(r4.returncode, 0, r4.stderr)
        recovered_spawn = (run_dir / "coordinator.spawn").read_text().strip()
        self.assertTrue(recovered_spawn)
        rows = [json.loads(line) for line in (run_dir / "sessions.jsonl").read_text().splitlines() if line.strip()]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[1]["spawn"], recovered_spawn)

        r5 = self.spawn(
            "--headless",
            "--resume", sid,
            "--name", "feat#1",
            "--step", "task-coordinator",
            "--model", "claude-sonnet-5-5",
            "--profile", "coordinator",
            "--prompt", "reuse recovered spawn",
            extra_env={"FLOWY_CLAUDE_BIN": str(fake_claude)},
        )
        self.assertEqual(r5.returncode, 0, r5.stderr)
        calls = [json.loads(line) for line in calls_file.read_text().splitlines() if line.strip()]
        self.assertEqual(calls[4]["spawn"], recovered_spawn)
        rows = [json.loads(line) for line in (run_dir / "sessions.jsonl").read_text().splitlines() if line.strip()]
        self.assertEqual(len(rows), 2)

    def test_headless_rejects_non_claude_and_exec_and_missing_brief(self):
        marker = self.base / "spawned-marker"
        fake_claude = self.make_fake_claude(
            "claude-never",
            f"#!/bin/sh\ntouch {str(marker)!r}\n",
        )
        cases = [
            (
                "non-claude-role",
                ["--headless", "--name", "feat#1", "--step", "task-coordinator", "--role", "codex_role",
                 "--brief", str(self.brief)],
                "claude",
            ),
            (
                "exec-flag",
                ["--headless", "--name", "feat#1", "--step", "task-coordinator", "--exec", f"touch {marker}"],
                "--exec",
            ),
            (
                "missing-brief-without-resume",
                ["--headless", "--name", "feat#1", "--step", "task-coordinator", "--model", "claude-sonnet-5-5"],
                "--brief",
            ),
            (
                "prompt-without-resume-and-without-brief",
                ["--headless", "--name", "feat#1", "--step", "task-coordinator", "--model", "claude-sonnet-5-5",
                 "--prompt", "hi"],
                "--resume",
            ),
            (
                "resume-without-brief-or-prompt",
                ["--headless", "--resume", "11111111-1111-1111-1111-111111111111", "--name", "feat#1",
                 "--step", "task-coordinator", "--model", "claude-sonnet-5-5"],
                "--resume",
            ),
            (
                "resume-with-both-brief-and-prompt",
                ["--headless", "--resume", "11111111-1111-1111-1111-111111111111", "--name", "feat#1",
                 "--step", "task-coordinator", "--model", "claude-sonnet-5-5",
                 "--brief", str(self.brief), "--prompt", "x"],
                "--prompt",
            ),
            (
                "resume-without-headless",
                ["--resume", "11111111-1111-1111-1111-111111111111", "--name", "feat#1",
                 "--step", "task-coordinator", "--model", "claude-sonnet-5-5", "--prompt", "x"],
                "--headless",
            ),
        ]
        for label, args, expected_hint in cases:
            with self.subTest(case=label):
                r = self.spawn(*args, extra_env={"FLOWY_CLAUDE_BIN": str(fake_claude)})
                self.assertEqual(r.returncode, 2, f"{label}: expected exit 2, got {r.returncode}; stderr={r.stderr!r}")
                self.assertNotIn("unknown arg", r.stderr, f"{label}: failed on arg parsing instead of validation")
                self.assertIn(expected_hint, r.stderr.lower(), f"{label}: stderr={r.stderr!r}")
                self.assertFalse(marker.exists(), f"{label}: must not spawn a process")

    def test_non_headless_refuses_in_harness_runtime(self):
        r = self.spawn(
            "--name", "feat#1",
            "--step", "task-coordinator",
            "--model", "claude-sonnet-5-5",
            "--brief", str(self.brief),
        )
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("docs/runtime.md", r.stderr)

    def test_headless_cost_binding_and_render(self):
        transcript = self.base / "transcript.jsonl"
        cost_py = self.fh / "bin" / "flowy-cost.py"
        fake_claude = self.make_fake_claude(
            "claude-cost",
            f"""#!/usr/bin/env python3
import json, os, pathlib, subprocess, sys
argv = sys.argv[1:]
if "--resume" in argv:
    sid = argv[argv.index("--resume") + 1]
    req_id, msg_id = "req-2", "msg-2"
else:
    sid = argv[argv.index("--session-id") + 1]
    req_id, msg_id = "req-1", "msg-1"
tp = pathlib.Path({str(transcript)!r})
line = json.dumps({{
    "requestId": req_id,
    "message": {{
        "id": msg_id,
        "model": "claude-sonnet-5-5",
        "usage": {{"input_tokens": 100000, "output_tokens": 50000}},
    }},
}})
with open(tp, "a") as fh:
    fh.write(line + "\\n")
hook_payload = json.dumps({{
    "session_id": sid,
    "transcript_path": str(tp),
    "cwd": os.getcwd(),
    "hook_event_name": "SessionEnd",
}})
subprocess.run(
    ["python3", "-I", {str(cost_py)!r}, "record"],
    input=hook_payload,
    text=True,
    check=True,
)
run_dir = pathlib.Path(os.environ["FLOWY_TASK_DIR"]) / ".run"
if "--resume" in argv:
    (run_dir / "status").write_text("DONE pr=https://example/pr/42\\n")
else:
    (run_dir / "questions.md").write_text("Continue?\\n")
""",
        )

        # 1. Initial headless launch
        r1 = self.spawn(
            "--headless",
            "--name", "feat#1",
            "--step", "task-coordinator",
            "--role", "coordinator",
            "--profile", "coordinator",
            "--brief", str(self.brief),
            extra_env={"FLOWY_CLAUDE_BIN": str(fake_claude)},
        )
        self.assertEqual(r1.returncode, 0, r1.stderr)
        sid = (self.task / ".run" / "coordinator.session").read_text().strip()
        spawn_id = (self.task / ".run" / "coordinator.spawn").read_text().strip()

        # 2. Resume headless launch
        r2 = self.spawn(
            "--headless",
            "--resume", sid,
            "--name", "feat#1",
            "--step", "task-coordinator",
            "--role", "coordinator",
            "--profile", "coordinator",
            "--prompt", "yes, continue",
            extra_env={"FLOWY_CLAUDE_BIN": str(fake_claude)},
        )
        self.assertEqual(r2.returncode, 0, r2.stderr)

        # Verify cost snapshot
        snap_path = self.task / "cost" / f"{sid}.json"
        self.assertTrue(snap_path.exists(), f"missing cost snapshot {snap_path}")
        snap = json.loads(snap_path.read_text())
        self.assertEqual(snap["step"], "task-coordinator")
        self.assertEqual(snap["spawn"], spawn_id)
        self.assertEqual(snap["models"]["claude-sonnet-5-5"]["input"], 200000)
        self.assertEqual(snap["models"]["claude-sonnet-5-5"]["output"], 100000)
        self.assertGreater(snap["usd"], 0)

        # Render feature cost.md
        rc = subprocess.run(
            ["python3", "-I", str(cost_py), "render", str(self.feature)],
            capture_output=True,
            text=True,
            check=True,
        )
        self.assertEqual(rc.returncode, 0, rc.stderr)
        md = (self.feature / "cost.md").read_text()
        self.assertIn("task-coordinator", md)
        self.assertIn("API-equivalent total: $1.40", md)
        self.assertIn("| task-coordinator | sonnet-5-5 | 1 | 200k | 0 | 0 | 100k | 1.40 |", md)
        self.assertNotIn("orchestrator", md)
        self.assertNotIn("not counted", md)
        self.assertNotIn("untracked", md)


if __name__ == "__main__":
    unittest.main()
