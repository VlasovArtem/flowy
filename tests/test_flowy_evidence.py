"""Check results are recorded per tree and `flowy-task-step gate` reports the required steps without a full pass."""
import datetime
import importlib.util
import json
import os
import pathlib
import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN, clone_fixture, copy_tree, write
from tests.state_helper import write_state

BRANCH = "feature/f/1-gate"
BASE_FILES = {".gitignore": "ignored.log\n", "a.txt": "aaaa\n", "keep.txt": "keep\n", "gone.txt": "gone\n",
              "kept.txt": "kept on disk\n", "api/x.yaml": "x: 1\n"}
ROWS = {"a.txt": "changed", "keep.txt": "changed"}
SHA = r"[0-9a-f]{40}"


def load_evidence():
    spec = importlib.util.spec_from_file_location("flowy_evidence", BIN / "flowy_evidence.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class GateFixture:
    """A temp FLOWY_HOME (copy of bin/, workspace `t`, task `f/1`) and a git repo with a bare origin.

    Commands source a script from `self.ctl` (outside the repo), so a test changes what a check does
    without changing the configured command.

    `_build` runs once per class; each test gets its own copy (ADR 0025 rule 1). A subclass extends `_paths` and `_build`.
    """

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._template = cls._temp_root(cls.addClassCleanup)
        cls._template.mkdir()
        builder = cls()
        builder._paths(cls._template)
        builder._build()

    @staticmethod
    def _temp_root(add_cleanup):
        tmp = tempfile.TemporaryDirectory(prefix="flowy gate ")  # the space exercises shell quoting
        add_cleanup(tmp.cleanup)
        return pathlib.Path(tmp.name).resolve() / "root"

    def setUp(self):
        root = self._temp_root(self.addCleanup)
        clone_fixture(self._template, root)
        self._paths(root)

    def _paths(self, root):
        self.root = root
        self.home = self.root / "home"
        self.ws = self.home / "workspaces" / "t"
        self.feature = self.ws / "features" / "f"
        self.task = self.feature / "tasks" / "1"
        self.ctl = self.root / "ctl"
        self.repo = self.root / "repo"
        self.origin = self.root / "origin.git"
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("FLOWY_", "GIT_")) and k != "AGTERM_SESSION_ID"}
        self.env.update(HOME=str(self.root), FLOWY_HOME=str(self.home), FLOWY_WS="t",
                        FLOWY_TASK_DIR=str(self.task), FLOWY_RUN_LOCK=str(root / "run.lock"))

    def _build(self):
        copy_tree(BIN, self.home / "bin")
        self.task.mkdir(parents=True)
        self.ctl.mkdir()
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", str(self.origin)], check=True, env=self.env)
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.repo)], check=True, env=self.env)
        self.git("config", "user.name", "T")
        self.git("config", "user.email", "t@example.com")
        self.git("config", "commit.gpgsign", "false")
        for rel, text in BASE_FILES.items():
            write(self.repo, rel, text)
        self.git("add", "--", *BASE_FILES)
        self.git("commit", "-q", "-m", "init")
        self.git("remote", "add", "origin", str(self.origin))
        self.git("push", "-q", "-u", "origin", "main")
        self.git("switch", "-q", "-c", BRANCH)

        for step in ("lint", "build", "unit", "integration"):
            self.script(step, "true\n")
        write_state(self.feature, {"repo": str(self.repo), "tasks": {"1": {"stage": "implementation", "branch": BRANCH}}})
        self.plan(ROWS)
        self.write_config({"lint": self.cmd("lint"), "unit": self.unit_cmd()})

    # --- repo, plan and config

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, env=self.env, capture_output=True, text=True,
                              check=True).stdout

    def edit(self, rel, text):
        return write(self.repo, rel, text)

    def plan(self, rows):
        table = "".join(f"| {p} | {kind} | x |\n" for p, kind in rows.items())
        (self.task / "0_plan.md").write_text(
            f"---\ntask: 1\nfeature: f\ntitle: Gate\nbranch: {BRANCH}\nbase: main\n---\n\n# Task 1\n\n"
            "## Files\n| File | New / changed | What |\n|---|---|---|\n" + table)

    def script(self, name, text):
        (self.ctl / f"{name}.sh").write_text(text)

    def cmd(self, name):
        return f". {shlex.quote(str(self.ctl / f'{name}.sh'))}"

    def unit_cmd(self):
        return {"run": self.cmd("unit"), "pkgs": self.cmd("unit") + " {pkgs}"}

    def config_head(self):
        return {"repo": str(self.repo), "git": {"base": "main"}}

    def write_config(self, commands):
        """flowy.yaml as JSON (valid YAML); commands=None leaves the key out."""
        config = self.config_head()
        if commands is not None:
            config["commands"] = commands
        (self.ws / "flowy.yaml").write_text(json.dumps(config, indent=2) + "\n")

    # --- running

    def run_tool(self, script, *args, cwd=None):
        return subprocess.run([str(self.home / "bin" / script), *args], cwd=cwd or self.repo, env=self.env,
                              capture_output=True, text=True, timeout=60)

    def run_check(self, *args):
        return self.run_tool("flowy-run", *args)

    def assert_run_passes(self, *args):
        r = self.run_check(*args)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith(f"PASS: {args[0]}"), r.stdout + r.stderr)

    def gate(self):
        r = self.run_tool("flowy-task-step", "gate", "--task-dir", str(self.task), "--repo", str(self.repo))
        return r.returncode, r.stdout.splitlines(), r.stderr

    def assert_gate_ok(self):
        """Returns the tree of the GATE-OK line."""
        code, lines, err = self.gate()
        self.assertEqual(code, 0, f"{lines} {err}")
        self.assertTrue(lines, err)
        self.assertRegex(lines[0], rf"^GATE-OK tree={SHA}$")
        return lines[0].split("=", 1)[1]

    def assert_blocked(self, expected):
        """The gate is blocked for exactly the {step: reason} pairs; returns {step: whole line}."""
        code, lines, err = self.gate()
        self.assertEqual(code, 1, f"{lines} {err}")
        self.assertTrue(lines, err)
        self.assertTrue(lines[0].startswith("GATE-BLOCKED "), lines)
        self.assertEqual(sorted(lines[0].removeprefix("GATE-BLOCKED ").split(", ")), sorted(expected), lines)
        found = {}
        for line in lines[1:]:
            if not line.startswith("left "):
                step = line.partition(": ")[0]
                found[step] = line
        reasons = {step: line.partition(": ")[2].partition(" (run: ")[0] for step, line in found.items()}
        self.assertEqual(reasons, expected, lines)
        return found

    # --- results

    def result_path(self, step, narrowed=False):
        return self.task / "validate" / "results" / f"{step}{'.narrowed' if narrowed else ''}.json"

    def record(self, step, narrowed=False):
        path = self.result_path(step, narrowed)
        self.assertTrue(path.is_file(), f"no result file {path.name}")
        return json.loads(path.read_text())


class TreeTest(GateFixture, unittest.TestCase):
    def tree(self, rows):
        with mock.patch.dict(os.environ, self.env, clear=True):
            return load_evidence().tree_id(self.repo, rows)

    def files(self, tree):
        return set(self.git("ls-tree", "-r", "--name-only", tree).split())

    def status(self):
        return self.git("--no-optional-locks", "status", "--porcelain", "--untracked-files=all")

    def test_tree_leaves_repo_unchanged(self):
        self.edit("a.txt", "staged\n")
        self.git("add", "a.txt")
        self.edit("keep.txt", "unstaged\n")
        (self.repo / "gone.txt").unlink()
        self.edit("new.txt", "new\n")
        rows = {**ROWS, "gone.txt": "deleted", "new.txt": "new"}
        index = self.repo / ".git" / "index"
        before = (self.status(), self.git("rev-parse", "HEAD"))
        index_before = index.read_bytes()

        tree = self.tree(rows)

        self.assertEqual(index.read_bytes(), index_before)
        self.assertEqual((self.status(), self.git("rev-parse", "HEAD")), before)
        self.assertRegex(tree, rf"^{SHA}$")
        self.assertIn("new.txt", self.files(tree))
        self.assertNotIn("gone.txt", self.files(tree))
        self.assertEqual(self.git("show", f"{tree}:a.txt"), "staged\n")
        self.assertEqual(self.git("show", f"{tree}:keep.txt"), "unstaged\n")

    def test_tree_matches_commit_of_same_content(self):
        self.edit("a.txt", "changed\n")
        self.edit("new.txt", "new\n")
        (self.repo / "gone.txt").unlink()
        self.git("rm", "-q", "--cached", "kept.txt")
        rows = {"a.txt": "changed", "new.txt": "new", "gone.txt": "deleted", "kept.txt": "deleted"}

        tree = self.tree(rows)

        self.git("add", "--", "a.txt", "new.txt")
        self.git("rm", "-q", "--cached", "gone.txt")
        self.git("commit", "-q", "-m", "same content")
        self.assertTrue((self.repo / "kept.txt").is_file())
        self.assertEqual(tree, self.git("rev-parse", "HEAD^{tree}").strip())

    def test_tree_ignores_unlisted_and_ignored_files(self):
        rows = {**ROWS, "ignored.log": "new"}
        before = self.tree(rows)
        self.edit("unlisted.txt", "u\n")
        self.edit("ignored.log", "i\n")

        self.assertEqual(self.tree(rows), before)
        listed = self.tree({**rows, "unlisted.txt": "new"})
        self.assertNotEqual(listed, before)
        self.assertIn("unlisted.txt", self.files(listed))
        self.assertNotIn("ignored.log", self.files(listed))

    def test_tree_sees_same_size_edit(self):
        # the edit keeps size, inode and mtime, so only git's racy-index check (index mtime <= file mtime) sees it
        self.git("config", "core.trustctime", "false")
        path, index = self.repo / "a.txt", self.repo / ".git" / "index"
        stamp = (1_700_000_000, 1_700_000_000)
        path.write_text("bbbb\n")
        os.utime(path, stamp)
        self.git("add", "a.txt")
        os.utime(index, stamp)
        before = self.tree(ROWS)
        path.write_text("cccc\n")
        os.utime(path, stamp)
        os.utime(index, stamp)

        after = self.tree(ROWS)

        self.assertNotEqual(after, before)
        self.assertEqual(self.git("show", f"{after}:a.txt"), "cccc\n")


class RunTest(GateFixture, unittest.TestCase):
    def test_full_run_records_fields(self):
        self.assert_run_passes("unit")

        record = self.record("unit")
        self.assertEqual(record["task"], "f/1")
        self.assertEqual(record["step"], "unit")
        self.assertEqual(record["scope"], "full")
        self.assertEqual(record["command"], self.cmd("unit").replace(str(self.root), "~"))
        self.assertEqual(record["packages"], [])
        self.assertRegex(record["tree_before"], rf"^{SHA}$")
        self.assertEqual(record["tree_after"], record["tree_before"])
        self.assertEqual(record["exit"], 0)
        time = datetime.datetime.fromisoformat(record["time"].replace("Z", "+00:00"))
        self.assertEqual(time.utcoffset(), datetime.timedelta(0))

    def test_time_is_the_start_of_the_run(self):
        started = self.ctl / "started"
        self.script("unit", f"date -u +%s > {shlex.quote(str(started))}\nsleep 1.1\n")

        self.assert_run_passes("unit")

        time = datetime.datetime.fromisoformat(self.record("unit")["time"].replace("Z", "+00:00"))
        self.assertLessEqual(time.timestamp(), int(started.read_text()))

    def test_run_without_task_plan_or_gate_check_records_nothing(self):
        self.write_config({"unit": self.unit_cmd(), "test_one": self.cmd("unit")})
        self.env["TMPDIR"] = str(self.root)  # logs of a run without a task folder
        planless = self.feature / "tasks" / "2"
        planless.mkdir()
        cases = {"no FLOWY_TASK_DIR": (None, "unit"), "task folder without a plan": (planless, "unit"),
                 "not a gate check": (self.task, "test_one")}
        for name, (task_dir, check) in cases.items():
            with self.subTest(name):
                self.env.pop("FLOWY_TASK_DIR", None)
                if task_dir:
                    self.env["FLOWY_TASK_DIR"] = str(task_dir)

                self.assert_run_passes(check)

                self.assertEqual(list(self.root.rglob("validate/results")), [])

    def test_unwritable_result_fails(self):
        marker = self.ctl / "ran"
        self.script("unit", f"touch {shlex.quote(str(marker))}\n")
        (self.task / "validate").mkdir()
        (self.task / "validate" / "results").write_text("not a folder\n")

        r = self.run_check("unit")

        self.assertNotEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("FAIL: unit"), r.stdout + r.stderr)
        self.assertFalse(marker.exists(), "the command ran without a place for its result")

    def test_narrowed_run_keeps_full_result(self):
        self.assert_run_passes("unit")
        full = self.result_path("unit")
        self.assertTrue(full.is_file(), "no result file for the full run")
        before = full.read_bytes()
        self.script("unit", "false\n")

        r = self.run_check("unit", "pkg")

        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(full.read_bytes(), before)
        record = self.record("unit", narrowed=True)
        self.assertEqual(record["scope"], "narrowed")
        self.assertEqual(record["exit"], 1)
        self.assertEqual(record["packages"], ["pkg"])

    def test_finish_ignores_other_run(self):
        def evidence(*args):
            return subprocess.run(["python3", "-I", str(self.home / "bin" / "flowy_evidence.py"), *args],
                                  cwd=self.repo, env=self.env, capture_output=True, text=True, timeout=60)

        where = ("--task-dir", str(self.task), "--step", "unit", "--scope", "full")
        first = evidence("start", *where, "--command", "true")
        second = evidence("start", *where, "--command", "true")
        self.assertEqual((first.returncode, second.returncode), (0, 0), first.stderr + second.stderr)
        first_id, second_id = first.stdout.strip(), second.stdout.strip()
        self.assertTrue(first_id)
        self.assertNotEqual(first_id, second_id)

        evidence("finish", *where, "--run", first_id, "--exit", "0")

        record = self.record("unit")
        self.assertNotIn("exit", record)
        self.assertNotIn("tree_after", record)
        r = evidence("finish", *where, "--run", second_id, "--exit", "0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.record("unit")["exit"], 0)

    def test_multiline_command_passes_gate(self):
        head = self.config_head()
        (self.ws / "flowy.yaml").write_text(
            f"repo: {json.dumps(head['repo'])}\ngit:\n  base: main\ncommands:\n  lint: |\n    true\n    true\n")

        self.assert_run_passes("lint")

        self.assert_gate_ok()


class GateTest(GateFixture, unittest.TestCase):
    def test_gate_compares_raw_or_normalized_command(self):
        live = self.cmd("unit")
        cases = {"raw": (live, None), "portable": (live.replace(str(self.root), "~"), None),
                 "another home": (live.replace(str(self.root), str(self.root.parent / "other")), "command changed"),
                 "another command": (". '~/ctl/lint.sh'", "command changed")}
        for name, (stored, expected) in cases.items():
            with self.subTest(name), mock.patch.dict(os.environ, {"HOME": str(self.root)}):
                record = {"task": "f/1", "step": "unit", "scope": "full", "command": stored, "packages": [],
                          "tree_before": "t", "tree_after": "t", "exit": 0, "time": "2026-12-18T10:00:00Z"}
                self.result_path("unit").parent.mkdir(parents=True, exist_ok=True)
                self.result_path("unit").write_text(json.dumps(record))
                got = load_evidence().step_reason(self.task, "t", lambda: "t", "unit", live)
                self.assertEqual(got, expected)

    def test_narrowed_pass_does_not_satisfy_gate(self):
        self.write_config({"unit": self.unit_cmd()})
        self.assert_run_passes("unit", "pkg")

        self.assert_blocked({"unit": "narrowed run only"})

    def test_change_during_run_does_not_count(self):
        self.write_config({"lint": self.cmd("lint")})
        self.script("lint", "echo more >> a.txt\n")
        self.assert_run_passes("lint")

        self.assert_blocked({"lint": "changed during the run"})

    def test_killed_run_discards_previous_pass(self):
        self.write_config({"unit": self.unit_cmd()})
        self.assert_run_passes("unit")
        self.assertEqual(self.record("unit")["exit"], 0)
        self.script("unit", "kill -9 $PPID\n")

        r = self.run_check("unit")

        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertNotIn("exit", self.record("unit"))
        self.assert_blocked({"unit": "not finished"})

    def test_gate_reasons(self):
        config = {"unit": self.unit_cmd()}
        state = (self.feature / "state.json").read_bytes()  # raw-state-ok

        def passed():
            self.assert_run_passes("unit")

        def failed():
            self.script("unit", "false\n")
            self.run_check("unit")

        def edited():
            passed()
            self.edit("a.txt", "edited\n")

        def other_task():
            passed()
            self.result_path("unit").write_text(json.dumps({**self.record("unit"), "task": "f/2"}))

        def command_changed():
            passed()
            self.write_config({"unit": {"run": "true"}})

        def invalid_json():
            passed()
            self.record("unit")
            self.result_path("unit").write_text("{")

        def pkgs_only():
            self.write_config({"unit": {"pkgs": "true {pkgs}"}})

        cases = [(lambda: None, "no result"), (failed, "failed (exit 1)"), (edited, None),
                 (other_task, "other task"), (command_changed, "command changed"),
                 (invalid_json, "unreadable result"), (pkgs_only, "no run command (add run in flowy.yaml)")]
        for arrange, reason in cases:
            with self.subTest(reason or "other code"):
                shutil.rmtree(self.task / "validate", ignore_errors=True)
                self.edit("a.txt", BASE_FILES["a.txt"])
                self.script("unit", "true\n")
                self.write_config(config)
                arrange()
                if reason:
                    self.assert_blocked({"unit": reason})
                else:
                    code, lines, err = self.gate()
                    self.assertEqual(code, 1, f"{lines} {err}")
                    self.assertEqual(lines[0], "GATE-BLOCKED unit")
                    self.assertRegex(lines[1], r"^unit: other code \([0-9a-f]{7}, now [0-9a-f]{7}\) \(run: ")
                self.assertEqual((self.feature / "state.json").read_bytes(), state)  # raw-state-ok

    def test_only_configured_and_matching_steps_required(self):
        self.write_config({"lint": self.cmd("lint"),
                           "generate": [{"name": "api", "run": "true", "when": ["api/*.yaml"]},
                                        {"name": "docs", "run": "true", "when": ["**/*.md"]}]})
        self.plan({**ROWS, "api/x.yaml": "changed", "notes.md": "new"})
        self.assert_run_passes("lint")
        self.assertEqual(self.assert_gate_ok(), self.record("lint")["tree_after"])

        self.edit("api/x.yaml", "x: 2\n")
        self.assert_run_passes("lint")
        self.assert_blocked({"api": "no result"})

        self.edit("notes.md", "# top level\n")
        self.assert_run_passes("lint")
        self.assert_blocked({"api": "no result", "docs": "no result"})

    def test_empty_and_pkgs_only_commands(self):
        def gogen(**extra):
            return {"generate": [{"name": "gogen", "pkgs": "true {pkgs}", **extra}]}

        with self.subTest("empty commands are not required"):
            self.write_config({"lint": "", "build": {}, "unit": None})
            self.assert_gate_ok()
        with self.subTest("no commands"):
            self.write_config(None)
            self.assert_gate_ok()
        with self.subTest("pkgs-only check"):
            self.write_config({"unit": {"pkgs": "true {pkgs}"}})
            line = self.assert_blocked({"unit": "no run command (add run in flowy.yaml)"})["unit"]
            self.assertNotIn("(run: ", line)
        self.edit("a.txt", "changed\n")
        with self.subTest("pkgs-only generate without when"):
            self.write_config(gogen())
            self.assert_gate_ok()
        with self.subTest("pkgs-only generate, when does not match"):
            self.write_config(gogen(when=["api/*.yaml"]))
            self.assert_gate_ok()
        with self.subTest("pkgs-only generate, when matches"):
            self.write_config(gogen(when=["a.txt"]))
            line = self.assert_blocked({"gogen": "no result"})["gogen"]
            self.assertIn("PACKAGES (replace with the changed packages)", line)
            self.assert_run_passes("gogen", "pkg")
            self.assert_gate_ok()

    def test_when_matching(self):
        def only(when):
            self.write_config({"generate": [{"name": "gen", "run": "true", "when": [when]}]})

        def reset():
            self.git("reset", "-q", "--hard")
            self.git("clean", "-q", "-fd")

        with self.subTest("**/ matches no directory"):
            self.plan({"lib/main.dart": "new"})
            self.edit("lib/main.dart", "main\n")
            only("lib/**/*.dart")
            self.assert_blocked({"gen": "no result"})
        reset()
        with self.subTest("file moved out of the folder"):
            self.plan({"api/x.yaml": "deleted", "x.yaml": "new"})
            self.git("mv", "api/x.yaml", "x.yaml")
            only("api/*.yaml")
            self.assert_blocked({"gen": "no result"})
        reset()
        with self.subTest("non-ASCII name"):
            self.plan({"docs/übersicht.txt": "new"})
            self.edit("docs/übersicht.txt", "text\n")
            only("docs/*.txt")
            self.assert_blocked({"gen": "no result"})

    def test_printed_command_records_result(self):
        self.write_config({"unit": self.unit_cmd()})
        line = self.assert_blocked({"unit": "no result"})["unit"]
        self.assertIn(" (run: ", line)
        self.assertTrue(line.endswith(")"), line)
        command = line.partition(" (run: ")[2][:-1]
        env = {k: v for k, v in self.env.items() if k not in ("FLOWY_TASK_DIR", "FLOWY_WS")}

        r = subprocess.run(["sh", "-c", command], cwd=self.root, env=env, capture_output=True, text=True,
                           timeout=60)

        self.assertEqual(r.returncode, 0, command + "\n" + r.stdout + r.stderr)
        self.assert_gate_ok()

    def test_no_merge_base_blocks(self):
        self.write_config({"lint": self.cmd("lint"),
                           "generate": [{"name": "api", "run": "true", "when": ["api/*.yaml"]}]})
        self.assert_run_passes("lint")
        self.git("update-ref", "-d", "refs/remotes/origin/main")

        line = self.assert_blocked({"generate": "no merge base with origin/main"})["generate"]

        self.assertNotIn("(run: ", line)


if __name__ == "__main__":
    unittest.main()
