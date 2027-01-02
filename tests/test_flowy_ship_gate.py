"""`flowy-task-step ship` pushes only a tree that passed every required step in full."""
import json
import os
import re
import shutil
import subprocess
import unittest

from tests.helpers import BIN, write_exec
from tests.test_flowy_evidence import BRANCH, ROWS, GateFixture
from tests.state_helper import read_state

REAL_GIT = shutil.which("git")
ENGINE = BIN.parent
UNIT = 'test "$(cat unit.txt)" = ok'
INTEGRATION = 'test "$(cat shared.txt)" = v1'
FILES = {"unit.txt": "ok\n", "shared.txt": "v1\n", "src.txt": "one\n", "gen.txt": "one\n"}
ALL_STEPS = ("lint", "unit", "integration")


def write_executable(path, script):
    write_exec(path, "#!/bin/sh\n" + script)


class ShipGateTest(GateFixture, unittest.TestCase):
    def _paths(self, root):
        super()._paths(root)
        self.bindir = root / "fakebin"
        self.push_log = root / "push-calls.log"
        self.gh_log = root / "gh-calls.log"
        self.env["PATH"] = f"{self.bindir}{os.pathsep}{self.env['PATH']}"

    def _build(self):
        super()._build()
        for rel, text in FILES.items():
            self.edit(rel, text)
        self.git("add", "--", *FILES)
        self.git("commit", "-q", "-m", "task files")
        self.plan({**ROWS, **{rel: "changed" for rel in FILES}, "new.txt": "new"})
        self.write_config({"lint": self.cmd("lint"), "unit": UNIT, "integration": INTEGRATION})

        (self.feature / "state.json").unlink()
        (self.feature / "state.md").write_text(
            "# F\n\nPhase: running\n\n| Task | Phase | Branch | PR | Validation | Review | Cost |\n"
            "|---|---|---|---|---|---|---|\n| 1 | todo | - | - | - | - | - |\n")
        self.state("init", "--title", "F")
        st = read_state(self.feature)
        st["engine"] = "model"
        st.pop("coordinator", None)
        (self.feature / "state.json").write_text(json.dumps(st))  # raw-state-ok
        self.state("task", "1", "stage=implementation", f"branch={BRANCH}")

        write_executable(self.bindir / "git",
                         f'if [ "$1" = "push" ]; then echo "$*" >> "${{0%/*}}/../push-calls.log"; fi\n'
                         f'exec "{REAL_GIT}" "$@"\n')
        self.fake_gh("echo https://github.com/o/r/pull/77\n")

    # --- helpers

    def state(self, *args):
        r = self.run_tool("flowy-state", str(self.feature), *args)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def task_state(self):
        return read_state(self.feature)["tasks"]["1"]

    def fake_gh(self, script):
        write_executable(self.bindir / "gh", f'echo "$*" >> "${{0%/*}}/../gh-calls.log"\n' + script)

    def calls(self, log):
        return log.read_text().splitlines() if log.exists() else []

    def clear_logs(self):
        self.push_log.unlink(missing_ok=True)
        self.gh_log.unlink(missing_ok=True)

    def origin_refs(self):
        return subprocess.run([REAL_GIT, "show-ref"], cwd=self.origin, env=self.env, capture_output=True,
                              text=True, check=True).stdout

    def commit(self):
        r = self.run_tool("flowy-task-step", "commit", "--task-dir", str(self.task), "--repo", str(self.repo),
                          "--type", "feat", "--scope", "gate", "--ticket", "1", "--summary", "change")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("COMMIT-OK "), r.stdout + r.stderr)

    def ship(self):
        r = self.run_tool("flowy-task-step", "ship", "--task-dir", str(self.task), "--repo", str(self.repo),
                          "--no-cost")
        return r.returncode, r.stdout.splitlines(), r.stderr

    def run_all(self, *steps):
        for step in steps or ALL_STEPS:
            self.assert_run_passes(step)

    def assert_ship_ok(self):
        code, lines, err = self.ship()
        self.assertEqual(code, 0, f"{lines} {err}")
        self.assertIn("SHIP-OK pr=77 url=https://github.com/o/r/pull/77", lines, err)
        head = self.git("rev-parse", "HEAD").strip()
        self.assertIn(f"{head} refs/heads/{BRANCH}\n", self.origin_refs())
        task = self.task_state()
        self.assertEqual((task["stage"], task["pr"]), ("pr-review", 77))

    def assert_ship_blocked(self, steps):
        """Blocked for exactly `steps`, with no push and no gh call; returns {step: whole line}."""
        before = self.origin_refs()
        self.clear_logs()
        code, lines, err = self.ship()
        self.assertEqual(code, 1, f"{lines} {err}")
        self.assertTrue(lines, err)
        self.assertEqual(lines[0], "SHIP-BLOCKED validation: " + ", ".join(steps), f"{lines} {err}")
        self.assertEqual((self.calls(self.push_log), self.calls(self.gh_log)), ([], []))
        self.assertEqual(self.origin_refs(), before)
        task = self.task_state()
        self.assertEqual(task["stage"], "blocked")
        self.assertIn("validation: " + ", ".join(steps), task["note"])
        found = {line.partition(": ")[0]: line for line in lines[1:] if not line.startswith("left ")}
        self.assertEqual(sorted(found), sorted(steps), lines)
        return found

    # --- tests

    def test_unit_fix_that_breaks_integration_cannot_ship(self):
        self.edit("unit.txt", "bad\n")
        self.assert_run_passes("lint")
        self.assert_run_passes("integration")
        r = self.run_check("unit")
        self.assertTrue(r.stdout.startswith("FAIL: unit"), r.stdout + r.stderr)

        self.edit("unit.txt", "ok\n")
        self.edit("shared.txt", "v2\n")
        self.run_all("lint", "unit")
        self.commit()

        self.assert_ship_blocked(["integration"])

        r = self.run_check("integration")
        self.assertTrue(r.stdout.startswith("FAIL: integration"), r.stdout + r.stderr)

    def test_edit_after_full_pass_blocks_ship(self):
        self.edit("a.txt", "work\n")
        self.run_all()
        self.commit()
        self.edit("a.txt", "review fix\n")
        self.commit()

        lines = self.assert_ship_blocked(list(ALL_STEPS))

        for step, line in lines.items():
            self.assertRegex(line, rf"^{step}: other code ")

        self.run_all()
        self.assert_ship_ok()

    def test_generator_change_blocks_until_rerun(self):
        self.write_config({"generate": [{"name": "gen", "run": "cp src.txt gen.txt"}], "lint": self.cmd("lint"),
                           "unit": UNIT, "integration": INTEGRATION})
        self.edit("src.txt", "two\n")
        self.run_all()
        self.assert_run_passes("gen")
        self.assertEqual((self.repo / "gen.txt").read_text(), "two\n")
        self.commit()

        lines = self.assert_ship_blocked(["gen", *ALL_STEPS])

        self.assertRegex(lines["gen"], r"^gen: changed during the run")
        for step in ALL_STEPS:
            self.assertRegex(lines[step], rf"^{step}: other code ")

        self.run_all("gen", *ALL_STEPS)
        self.assert_ship_ok()

    def test_full_pass_then_identical_commit_ships(self):
        self.edit("a.txt", "work\n")
        self.edit("new.txt", "new\n")
        self.run_all()
        results = {step: self.result_path(step).read_bytes() for step in ALL_STEPS}

        self.commit()

        self.assertIn("new.txt", self.git("ls-tree", "--name-only", "HEAD").split())
        self.assert_ship_ok()
        self.assertEqual({step: self.result_path(step).read_bytes() for step in ALL_STEPS}, results)

    def test_ship_blocks_without_results(self):
        self.write_config({"lint": self.cmd("lint"), "unit": UNIT})
        self.edit("a.txt", "work\n")
        self.commit()
        self.assertFalse((self.task / "validate" / "results").exists())

        lines = self.assert_ship_blocked(["lint", "unit"])

        env = {k: v for k, v in self.env.items() if k not in ("FLOWY_TASK_DIR", "FLOWY_WS")}
        for step, line in lines.items():
            self.assertRegex(line, rf"^{step}: no result \(run: .*\)$")
            command = line.partition(" (run: ")[2][:-1]
            self.assertIn("FLOWY_WS=", command)
            self.assertIn("FLOWY_TASK_DIR=", command)
            self.assertRegex(command, rf"flowy-run'? {step}$")
            r = subprocess.run(["sh", "-c", command], cwd=self.root, env=env, capture_output=True, text=True,
                               timeout=60)
            self.assertTrue(r.stdout.startswith(f"PASS: {step}"), command + "\n" + r.stdout + r.stderr)

        self.assert_ship_ok()

    def test_gate_runs_on_pr_recovery(self):
        self.edit("a.txt", "work\n")
        self.run_all()
        self.commit()
        self.assert_ship_ok()
        self.fake_gh("echo 'a pull request for this branch already exists:' >&2\n"
                     "echo https://github.com/o/r/pull/77 >&2\nexit 1\n")
        self.edit("a.txt", "more\n")
        self.commit()

        self.assert_ship_blocked(list(ALL_STEPS))

    def test_uncommitted_validated_change_says_commit(self):
        self.edit("a.txt", "work\n")
        self.run_all()

        lines = self.assert_ship_blocked(list(ALL_STEPS))

        for step, line in lines.items():
            self.assertEqual(line, f"{step}: not committed: run flowy-task-step commit")

        self.commit()
        self.assert_ship_ok()

    def test_ship_blocks_without_merge_base(self):
        self.write_config({"generate": [{"name": "gen", "run": "true"}], "lint": self.cmd("lint"),
                           "unit": UNIT, "integration": INTEGRATION})
        self.edit("a.txt", "work\n")
        self.run_all("gen", *ALL_STEPS)
        self.commit()
        self.git("update-ref", "-d", "refs/remotes/origin/main")

        lines = self.assert_ship_blocked(["generate"])

        self.assertEqual(lines["generate"], "generate: no merge base with origin/main")

    def test_malformed_commands_entry_is_a_gate_error(self):
        self.edit("a.txt", "work\n")
        self.commit()
        self.write_config({"lint": True, "unit": UNIT})
        before = self.origin_refs()
        self.clear_logs()

        code, lines, err = self.ship()

        self.assertEqual(code, 1, f"{lines} {err}")
        self.assertEqual(lines, ["SHIP-BLOCKED gate error"], err)
        self.assertNotIn("Traceback", err)
        self.assertEqual((self.calls(self.push_log), self.calls(self.gh_log)), ([], []))
        self.assertEqual(self.origin_refs(), before)
        self.assertEqual(self.task_state()["stage"], "blocked")

    def test_fixer_brief_gates_full_runs_only(self):
        def read(rel):
            return (ENGINE / rel).read_text(encoding="utf-8")

        fixer = read("skills/flowy-validate/briefs/fixer.md")
        skill = read("skills/flowy-validate/SKILL.md")
        step2 = re.search(r"^## 2\. Write the fixer brief\n(.*?)(?=^## )", skill, re.M | re.S).group(1)

        self.assertIn("Scope: {{SCOPE}}", fixer)
        self.assertIn("{{SCOPE}}", step2)
        full = re.search(r"^ *- `Scope: full` and all checks.*$", fixer, re.M)
        partial = re.search(r"^ *- `Scope: touched` or a `Checks` subset.*$", fixer, re.M)
        self.assertIsNotNone(full, "no rule for a full run")
        self.assertIsNotNone(partial, "no rule for a touched or subset run")
        self.assertIn("GATE-OK", full.group(0))
        self.assertIn("the requested checks pass", partial.group(0))
        self.assertIn("do not run `flowy-task-step gate`", partial.group(0))
        self.assertIn("never run an excluded check", partial.group(0))
        self.assertEqual(fixer.count("GATE-OK"), 1)

    def test_coordinator_ends_review_fixes_with_a_full_run(self):
        coordinator = (ENGINE / "skills/flowy-task/coordinator.md").read_text(encoding="utf-8")
        review = re.search(r"^## 6\. Review.*?\n(.*?)(?=^## )", coordinator, re.M | re.S).group(1)
        board = re.search(r"^- Board state goes only through.*$", coordinator, re.M).group(0)

        self.assertIn("`--scope full`", review)
        self.assertRegex(board, r"`SHIP-BLOCKED validation` is followed by validation `FAILED`.*"
                                r"state --task-dir \{\{TASK_DIR\}\} failed \"<reason>\"")

    def test_adr_limits_package_only_exception_to_generate_steps(self):
        adr = (ENGINE / "docs/adr/0021-ship-only-a-fully-validated-tree.md").read_text(encoding="utf-8")

        self.assertIn("A generate step with only `pkgs` is gated only when", adr)
        self.assertRegex(adr, r"`lint`, `build`, `unit` or `integration` entry with only `pkgs`.*needs a `run` command")

    def test_validation_docs_require_full_pass(self):
        def read(rel):
            return (ENGINE / rel).read_text(encoding="utf-8")

        skill = read("skills/flowy-validate/SKILL.md")
        fixer = read("skills/flowy-validate/briefs/fixer.md")
        coordinator = read("skills/flowy-task/coordinator.md")
        ship = re.search(r"^## 7\. Ship\n(.*?)(?=^## |\Z)", coordinator, re.M | re.S)

        self.assertIn("flowy-task-step gate", skill)
        self.assertIn("flowy-task-step gate", fixer)
        self.assertIsNotNone(ship, "coordinator.md has no `## 7. Ship` section")
        self.assertIn("SHIP-BLOCKED validation", ship.group(1))
        self.assertIn("`--rounds N` (default 3)", skill)
        self.assertIn("ESCALATE", skill)


if __name__ == "__main__":
    unittest.main()
