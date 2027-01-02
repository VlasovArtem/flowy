"""Unit tests for bin/flowy-spawn headless coordinator mode and adapters/agents/claude."""
import hashlib
import json
import os
import pathlib
import shlex
import shutil
import subprocess
import tempfile
import unittest
import uuid

from tests.helpers import BIN, copy_tree, ROOT, write, write_exec

HAS_YQ = shutil.which("yq") is not None
SYSTEM_PATH = "/usr/bin:/bin"
LEAN_FLAGS = ("--strict-mcp-config", "--mcp-config", "--disable-slash-commands", "--tools")


def exec_argv(script):
    """The argv of the `exec claude ...` line of a launch script."""
    [line] = [l for l in script.splitlines() if l.startswith("exec ")]
    return shlex.split(line)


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
                "engine: model",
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
        # the new name is exported; a stale old name is never exported with another value
        r = self.spawn(
            "--dry-run", "--name", "feat#1", "--step", "task-coordinator", "--role", "coordinator",
            "--brief", str(self.brief),
            extra_env={"FLOWY_PLANNER_AGENT": "codex_1", "FLOWY_ORCHESTRATOR_AGENT": "stale"},
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("export FLOWY_PLANNER_AGENT=codex_1", r.stdout)
        self.assertNotIn("FLOWY_ORCHESTRATOR_AGENT=stale", r.stdout)
        r = self.spawn(
            "--dry-run", "--name", "feat#1", "--step", "task-coordinator", "--role", "coordinator",
            "--brief", str(self.brief), extra_env={"FLOWY_PLANNER_AGENT": "codex_1"},
        )
        self.assertIn("export FLOWY_PLANNER_AGENT=codex_1", r.stdout)
        for line in r.stdout.splitlines():
            if "FLOWY_ORCHESTRATOR_AGENT=" in line:
                self.assertIn("FLOWY_ORCHESTRATOR_AGENT=codex_1", line)
        r = self.spawn("--dry-run", "--name", "feat#1", "--step", "task-coordinator", "--role", "coordinator",
                       "--brief", str(self.brief))
        self.assertNotIn("FLOWY_AGENT=", r.stdout)
        self.assertIn("FLOWY_AGENT_SESSION=1", r.stdout)

    def set_agents(self, block):
        path = self.ws_dir / "flowy.yaml"
        head, rest = path.read_text().split("agents:\n", 1)
        tail = rest.split("permissions:", 1)[1]
        path.write_text(head + "agents:\n" + block + "permissions:" + tail)

    def dry_role(self, role, **env):
        return self.spawn("--dry-run", "--name", "feat#1", "--step", "s", "--role", role,
                          "--brief", str(self.brief), extra_env=env)

    def test_spawn_unset_role_message(self):
        r = self.dry_role("no_such_role")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("agents.no_such_role.provider not set", r.stderr)
        self.assertIn("agents.no_such_role is not set in flowy.yaml", r.stderr)

    def test_spawn_role_without_model_and_effort(self):
        self.set_agents("  bare:\n    provider: codex\n  noprov:\n    model: m1\n"
                        "  nlmodel:\n    provider: claude\n    model: \"a\\nb\"\n"
                        "  nulmodel:\n    provider: claude\n    model: \"m1\\0low\"\n    effort: high\n"
                        "  trailnl:\n    provider: claude\n    model: |\n      m1\n    effort: high\n"
                        "  esceffort:\n    provider: claude\n    model: m1\n    effort: \"x\\e[0m\"\n")
        with self.subTest("provider only"):
            r = self.dry_role("bare")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertNotIn("null", r.stdout + r.stderr)
            self.assertRegex(r.stdout, r"exec codex\b")
            self.assertNotIn("--model", r.stdout)
            self.assertNotIn("effort", r.stdout)
        with self.subTest("no provider"):
            r = self.dry_role("noprov")
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("agents.noprov is not set in flowy.yaml", r.stderr)
        with self.subTest("override without model"):
            r = self.dry_role("coordinator", FLOWY_AGENT="claude")
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("agents.coordinator is not set in flowy.yaml", r.stderr)
        with self.subTest("trailing newline stripped per field"):
            r = self.dry_role("trailnl")
            self.assertEqual(r.returncode, 0, r.stderr)
        for role in ("nlmodel", "esceffort", "nulmodel"):
            with self.subTest("control characters " + role):
                r = self.dry_role(role)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("model or effort contains terminal control characters", r.stderr)

    SAFE_COMMANDS = ("commands:\n  test_one: \"mytest-runner {pkgs}.{name}\"\n"
                     "  unit: {run: \"mytest-all\", pkgs: \"mytest-runner {pkgs}\"}\n"
                     "  integration: {run: \"mytest-int\", pkgs: \"mytest-i {pkgs}\"}\n")

    def add_commands(self, text=None):
        path = self.ws_dir / "flowy.yaml"
        path.write_text(path.read_text() + (text or self.SAFE_COMMANDS))

    def allowed_of(self, *args):
        r = self.spawn("--headless", "--dry-run", "--name", "feat#1", "--step", "pr-fix", "--model", "claude-sonnet-5-5",
                       *args)
        self.assertEqual(r.returncode, 0, r.stderr)
        line = next(l for l in r.stdout.splitlines() if "allowedTools" in l)
        return line.replace("\\", "")

    def test_spawn_grants_test_commands(self):
        self.add_commands()
        rules = ("Bash(mytest-all)", "Bash(mytest-int)", "Bash(mytest-runner *)", "Bash(mytest-i *)")
        for profile in ("implementer", "fixer", "coordinator"):
            with self.subTest(profile):
                allowed = self.allowed_of("--profile", profile, "--brief", str(self.brief))
                for rule in rules:
                    self.assertIn(rule, allowed)
        with self.subTest("coordinator resume"):
            allowed = self.allowed_of("--profile", "coordinator", "--resume", "sess-1", "--prompt", "go on")
            for rule in rules:
                self.assertIn(rule, allowed)
        with self.subTest("reviewer"):
            allowed = self.allowed_of("--profile", "reviewer", "--brief", str(self.brief))
            for rule in rules:
                self.assertNotIn(rule, allowed)
        with self.subTest("unsafe test_one: fallback for implementer and fixer only"):
            path = self.ws_dir / "flowy.yaml"
            path.write_text(path.read_text().replace('test_one: "mytest-runner {pkgs}.{name}"',
                                                     "test_one: 'oddrun -c \"x\" {pkgs}'"))
            for profile in ("implementer", "fixer"):
                self.assertIn("Bash(oddrun *)", self.allowed_of("--profile", profile, "--brief", str(self.brief)))
            self.assertNotIn("Bash(oddrun *)", self.allowed_of("--profile", "coordinator", "--brief", str(self.brief)))
        with self.subTest("absent commands: no error, no rule"):
            path.write_text(path.read_text().split("commands:")[0])
            allowed = self.allowed_of("--profile", "fixer", "--brief", str(self.brief))
            self.assertNotIn("mytest", allowed)

    def test_plan_approver_gets_reviewer_profile(self):
        sid = "123e4567-e89b-42d3-a456-426614174000"
        rule = f"Write({self.feature}/reviews/plan-1.json)"
        r = self.spawn("--headless", "--dry-run", "--name", "feat#plan-approver-1", "--step", "plan-approval",
                       "--role", "plan_approver", "--session-id", sid, "--brief", str(self.brief), "--allow", rule)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout.replace("\\", "")
        self.assertIn("--model claude-opus-5-5", out)
        self.assertIn(sid, out)
        self.assertIn(rule, out)
        allowed = next(l for l in out.splitlines() if "allowedTools" in l)
        self.assertNotIn("/bin/*", allowed)
        self.assertNotIn("away", allowed)
        for bad in ("x", sid.upper(), sid + "0"):
            with self.subTest(bad=bad):
                r = self.spawn("--headless", "--dry-run", "--name", "feat#1", "--step", "plan-approval",
                               "--role", "plan_approver", "--session-id", bad, "--brief", str(self.brief))
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("session-id", r.stderr)
        r = self.spawn("--headless", "--dry-run", "--name", "feat#1", "--step", "plan-approval", "--role", "plan_approver",
                       "--session-id", sid, "--resume", sid, "--prompt", "go")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("session-id", r.stderr)

    def test_plan_approver_refuses_another_profile(self):
        for profile in ("custom", "coordinator", "implementer"):
            with self.subTest(profile=profile):
                r = self.spawn("--headless", "--dry-run", "--name", "feat#1", "--step", "plan-approval",
                               "--role", "plan_approver", "--profile", profile, "--brief", str(self.brief))
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("reviewer profile", r.stderr)
        r = self.spawn("--headless", "--dry-run", "--name", "feat#1", "--step", "plan-approval",
                       "--role", "plan_approver", "--profile", "reviewer", "--brief", str(self.brief))
        self.assertEqual(r.returncode, 0, r.stderr)

    def launch_fixer(self, *extra):
        capture = self.base / "capture.json"
        fake = self.make_fake_claude(
            "claude-capture",
            f"""#!/usr/bin/env python3
import json, sys, pathlib
pathlib.Path({str(capture)!r}).write_text(json.dumps({{"argv": sys.argv[1:]}}))
""",
        )
        r = self.spawn("--headless", "--name", "feat#1", "--step", "pr-fix", "--model", "claude-sonnet-5-5",
                       *extra, extra_env={"FLOWY_CLAUDE_BIN": str(fake)})
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(capture.read_text())["argv"]

    def test_spawn_brief_copy_names_commands(self):
        self.add_commands()
        original = self.brief.read_text()
        argv = self.launch_fixer("--profile", "fixer", "--brief", str(self.brief))
        self.assertEqual(self.brief.read_text(), original, "the caller's brief must not change")
        [copy] = list((self.task / ".run").glob("brief-feat_1.*.md"))  # unique per launch
        text = copy.read_text()
        self.assertTrue(text.startswith(original.rstrip("\n")), text)
        self.assertIn("\n\n", text[len(original.rstrip("\n")):][:3])
        for command in ("mytest-runner {pkgs}.{name}", "mytest-all", "mytest-int"):
            self.assertIn(f"`{command}`", text)
        self.assertIn("unittest discover", text)
        self.assertEqual(argv[argv.index("-p") + 1], text.rstrip("\n"))
        allowed = argv[argv.index("--allowedTools") + 1:]
        for rule in ("Bash(mytest-all)", "Bash(mytest-int)", "Bash(mytest-runner *)"):
            self.assertIn(rule, allowed)
        # AC-8: the ledger hashes the copy the agent reads, added lines included
        run_dir = self.task / ".run"
        [row] = [json.loads(l) for l in (run_dir / "sessions.jsonl").read_text().splitlines() if l.strip()]
        self.assertEqual(row["brief_sha256"], hashlib.sha256(text.encode().rstrip(b"\n")).hexdigest())
        self.assertNotEqual(row["brief_sha256"], hashlib.sha256(original.encode().rstrip(b"\n")).hexdigest())

    def test_spawn_other_profile_brief_unchanged(self):
        self.add_commands()
        run_dir = self.task / ".run"
        argv = self.launch_fixer("--profile", "coordinator", "--brief", str(self.brief))
        self.assertEqual(argv[argv.index("-p") + 1], "Coordinate task 1 carefully.")
        self.assertFalse(list(run_dir.glob("brief-*.md")))
        argv = self.launch_fixer("--profile", "fixer", "--resume", "sess-1", "--prompt", "go on")
        self.assertEqual(argv[argv.index("-p") + 1], "go on")
        self.assertFalse(list(run_dir.glob("brief-*.md")))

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

        with self.subTest("a workspace with no sessions and no permissions keys launches as before"):
            write(self.ws_dir, "flowy.yaml", f"repo: {self.repo}\nagents:\n  coordinator:\n    provider: claude\n"
                  "    model: claude-sonnet-5-5\n    effort: high\n")
            task3 = self.feature / "tasks" / "3"
            task3.mkdir(parents=True)
            capture3 = self.base / "capture3.json"
            fake3 = self.make_fake_claude(
                "claude-plain",
                f"""#!/usr/bin/env python3
import json, os, pathlib, sys
pathlib.Path({str(capture3)!r}).write_text(json.dumps({{"argv": sys.argv[1:], "lean": os.environ.get("FLOWY_CLAUDE_LEAN")}}))
""")
            r3 = self.spawn("--headless", "--name", "feat#3", "--step", "task-coordinator", "--role", "coordinator",
                            "--profile", "custom", "--brief", str(self.brief), task=task3,
                            extra_env={"FLOWY_CLAUDE_BIN": str(fake3)})
            self.assertEqual(r3.returncode, 0, r3.stderr)
            got = json.loads(capture3.read_text())
            for flag in LEAN_FLAGS + ("--max-budget-usd", "--bare"):
                self.assertNotIn(flag, got["argv"])
            self.assertIn("--allowedTools", got["argv"])
            self.assertIsNone(got["lean"])
            capture4 = self.base / "capture4.json"
            fake4 = self.make_fake_claude(
                "claude-plain2",
                f"""#!/usr/bin/env python3
import json, os, pathlib, sys
pathlib.Path({str(capture4)!r}).write_text(json.dumps({{"argv": sys.argv[1:], "lean": os.environ.get("FLOWY_CLAUDE_LEAN")}}))
""")
            r4 = self.spawn("--headless", "--name", "feat#3", "--step", "task-coordinator", "--role", "coordinator",
                            "--profile", "implementer", "--brief", str(self.brief), task=task3,
                            extra_env={"FLOWY_CLAUDE_BIN": str(fake4)})
            self.assertEqual(r4.returncode, 0, r4.stderr)
            got4 = json.loads(capture4.read_text())
            self.assertIsNone(got4["lean"], "the variable is for the adapter only, never in the session env")
            self.assertIn("--strict-mcp-config", got4["argv"])
            self.assertNotIn("--max-budget-usd", got4["argv"])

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

        def dry(*args, headless=True):
            r = self.spawn(*(["--headless"] if headless else []), "--dry-run", "--name", "feat#1", "--step", "task-coordinator",
                           "--model", "claude-sonnet-5-5", "--brief", str(self.brief),
                           *args, extra_env={"FLOWY_CLAUDE_BIN": str(fake_claude)})
            self.assertEqual(r.returncode, 0, r.stderr)
            return exec_argv(r.stdout)

        with self.subTest("--profile implementer starts lean"):
            argv = dry("--profile", "implementer")
            self.assertIn("--strict-mcp-config", argv)
            self.assertEqual(argv[argv.index("--mcp-config") + 1], '{"mcpServers":{}}')
            self.assertIn("--disable-slash-commands", argv)
            names = argv[argv.index("--tools") + 1].split(",")
            for name in ("Read", "Grep", "Glob", "Edit", "Write", "Bash"):
                self.assertIn(name, names)
            self.assertIn("--allowedTools", argv)
            self.assertNotIn("--bare", argv)
        with self.subTest("--profile custom keeps today's flags"):
            argv = dry("--profile", "custom")
            for flag in LEAN_FLAGS + ("--bare",):
                self.assertNotIn(flag, argv)
            self.assertIn("--allowedTools", argv)
        with self.subTest("--top keeps today's flags"):
            argv = dry("--profile", "coordinator", "--top", headless=False)
            for flag in LEAN_FLAGS + ("--bare",):
                self.assertNotIn(flag, argv)
            self.assertIn("--allowedTools", argv)
        with self.subTest("the coordinator keeps slash commands"):
            argv = dry("--profile", "coordinator")
            self.assertNotIn("--disable-slash-commands", argv)
            self.assertIn("--strict-mcp-config", argv)
            self.assertIn("--tools", argv)
        with self.subTest("an mcp__ permission keeps the user's MCP config"):
            write(self.ws_dir, "flowy.yaml", (self.ws_dir / "flowy.yaml").read_text()
                  + '  implementer:\n    - "mcp__jira__get_issue"\n')
            argv = dry("--profile", "implementer")
            self.assertNotIn("--strict-mcp-config", argv)
            self.assertNotIn("--mcp-config", argv)
            self.assertIn("--disable-slash-commands", argv)
            self.assertIn("--tools", argv)

    def test_budget_cap_flag(self):
        yaml = (self.ws_dir / "flowy.yaml").read_text()
        write(self.ws_dir, "flowy.yaml", yaml.replace("permissions:", "  implementer:\n    provider: claude\n"
                                                      "    model: claude-sonnet-5-5\n    effort: low\n"
                                                      "sessions:\n  budget_usd:\n    coordinator: 2.5\npermissions:"))

        def dry(role, *args, headless=True):
            r = self.spawn(*(["--headless"] if headless else []), "--dry-run", "--name", "feat#1", "--step", "task-coordinator",
                           "--role", role, "--profile", role, "--brief", str(self.brief), *args)
            self.assertEqual(r.returncode, 0, r.stderr)
            return exec_argv(r.stdout)

        argv = dry("coordinator")
        self.assertIn("--max-budget-usd", argv)
        self.assertEqual(argv[argv.index("--max-budget-usd") + 1], "2.5")
        with self.subTest("a role without a value has no cap"):
            self.assertNotIn("--max-budget-usd", dry("implementer"))
        with self.subTest("--top has no cap"):
            self.assertNotIn("--max-budget-usd", dry("coordinator", "--top", headless=False))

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
        self.assertIn("| task-coordinator | sonnet-5-5 | 1 | 200k | 0 | 0 | 0% | 100k | 1.40 |", md)
        self.assertNotIn("orchestrator", md)
        self.assertNotIn("not counted", md)
        self.assertNotIn("untracked", md)


if __name__ == "__main__":
    unittest.main()
