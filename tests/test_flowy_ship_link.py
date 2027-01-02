"""`flowy-task-step ship` requires an open task issue on GitHub features and links it from the PR body."""
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
import types
import unittest
from unittest import mock

from tests.helpers import BIN, write_exec
from tests.test_flowy_evidence import BRANCH, ROWS, GateFixture
from tests.state_helper import read_state

REAL_GIT = shutil.which("git")
UNIT = 'test "$(cat unit.txt)" = ok'
INTEGRATION = 'test "$(cat shared.txt)" = v1'
FILES = {"unit.txt": "ok\n", "shared.txt": "v1\n", "src.txt": "one\n", "gen.txt": "one\n"}
ALL_STEPS = ("lint", "unit", "integration")
PARENT, TASK = 50, 51
CLOSES, PART_OF = f"Closes #{TASK}", f"Part of #{PARENT}"
OPEN_ISSUE = """echo '{"state":"OPEN"}'"""


def write_executable(path, script):
    write_exec(path, "#!/bin/sh\n" + script)


def load_task_step():
    loader = importlib.machinery.SourceFileLoader("flowy_task_step_link", str(BIN / "flowy-task-step"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    with mock.patch.object(sys, "path", [str(BIN), *sys.path]):
        loader.exec_module(module)
    return module


def flowy_tick_report_module():
    with mock.patch.object(sys, "path", [str(BIN), *sys.path]):
        import flowy_tick_report
    return flowy_tick_report


class LinkedBodyTest(unittest.TestCase):
    """The rules for the link lines; ShipLinkTest checks that `ship` uses them."""

    def test_link_lines(self):
        linked_body = load_task_step().linked_body
        both = f"\n\n{CLOSES}\n{PART_OF}\n"
        url = "https://github.com/{}/issues/{}"
        cases = {
            "only one missing": (f"Summary\n\n{CLOSES}\n", f"\n\n{PART_OF}\n"),
            "any case": (f"closes #{TASK}\nPART OF #{PARENT}\n", None),
            "issue URL": (f"Closes {url.format('o/r', TASK)}\npart of {url.format('o/r', PARENT)}\n", None),
            "URL of another repo": (f"Closes {url.format('other/lib', TASK)}\n"
                                    f"Part of {url.format('other/lib', PARENT)}\n", both),
            "other numbers": ("Closes #510\nPart of #5\nCloses #52\n", both),
        }
        for name, (body, added) in cases.items():
            with self.subTest(name):
                expected = body if added is None else body.rstrip("\n") + added
                self.assertEqual(linked_body(body, "o/r", TASK, PARENT), expected)

    def test_visual_section_replaced(self):
        report = flowy_tick_report_module()
        start, end = report.VISUAL_START, report.VISUAL_END
        block = f"{start}\n## Visual check\nNEW\n{end}"
        old = f"Dev text\n\n{start}\nOLD\n{end}\n\nDev tail\n"
        appended = lambda body: body.rstrip("\n") + f"\n\n{block}\n"
        cases = {
            "both markers": (old, f"Dev text\n\n{block}\n\nDev tail\n"),
            "no markers": ("Dev text\n", appended("Dev text\n")),
            "only the start marker": (f"Dev\n{start}\nOLD\n", appended(f"Dev\n{start}\nOLD\n")),
            "end before start": (f"{end}\nx\n{start}\n", appended(f"{end}\nx\n{start}\n")),
        }
        for name, (body, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(report.replace_visual(body, block), expected)
        with self.subTest("visual_block"):
            self.assertEqual(report.visual_block(old), f"{start}\nOLD\n{end}")
            self.assertIsNone(report.visual_block("Dev text\n"))
            self.assertIsNone(report.visual_block(f"{start}\nonly"))
            self.assertIsNone(report.visual_block(f"{end}\nx\n{start}\n"))

    def test_malformed_bodies_keep_developer_text(self):
        report = flowy_tick_report_module()
        start, end = report.VISUAL_START, report.VISUAL_END
        block = f"{start}\n## Visual check\nNEW\n{end}"
        for name, body in {"orphan start": f"{start}\nNotes\n", "orphan end": f"{end}\nNotes\n"}.items():
            with self.subTest(name):
                for _ in range(3):
                    body = report.replace_visual(body, block)
                self.assertIn("Notes", body)
                self.assertEqual(body.count(block), 1, body)

    def test_stale_body_is_recomputed(self):
        import importlib
        task_step = load_task_step()
        report = flowy_tick_report_module()
        start, end = report.VISUAL_START, report.VISUAL_END
        bodies = [f"Dev\n{start}\nOLD\n{end}\n", f"Dev EDITED\n{start}\nOLD\n{end}\n"]
        bodies += [bodies[1], bodies[1]]
        edits = []

        def gh(ctx, cmd, repo, timeout, configured_args=()):
            if cmd[1] == "view":
                return types.SimpleNamespace(returncode=0, stdout=json.dumps({"body": bodies.pop(0)}), stderr="")
            edits.append(pathlib.Path(cmd[-1]).read_text())
            return types.SimpleNamespace(returncode=0, stdout="", stderr="")

        with mock.patch.object(task_step, "gh_task", gh):
            task_step.refresh_visual({}, ".", "77", f"{start}\nNEW\n{end}")
        self.assertEqual(len(edits), 1)
        self.assertIn("Dev EDITED", edits[0])
        self.assertIn("NEW", edits[0])

    def test_refresh_survives_local_failure(self):
        task_step = load_task_step()
        report = flowy_tick_report_module()
        text = f"{report.VISUAL_START}\nNEW\n{report.VISUAL_END}"
        gh = lambda *a, **k: types.SimpleNamespace(returncode=0, stdout=json.dumps({"body": "x"}), stderr="")
        with mock.patch.object(task_step, "gh_task", gh), \
                mock.patch.object(task_step.tempfile, "NamedTemporaryFile", side_effect=OSError("disk full")):
            task_step.refresh_visual({}, ".", "77", text)  # no exception
        self.assertIsNone(task_step._ship_text({"repo_dir": "/nonexistent"}, "gone.md", None))


class ShipLinkTest(GateFixture, unittest.TestCase):
    def _paths(self, root):
        super()._paths(root)
        self.bindir = root / "fakebin"
        self.push_log = root / "push-calls.log"
        self.gh_log = root / "gh-calls.log"
        self.token_log = root / "gh-token.log"
        self.body_file = root / "body.txt"
        self.pr_body = root / "pr-body.txt"
        self.pr_body_path = root / "pr-body-path.txt"
        self.env["PATH"] = f"{self.bindir}{os.pathsep}{self.env['PATH']}"

    def _build(self):
        """Up to a commit that passed every check: each test starts at `ship`."""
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
        self.fake_gh()

        self.edit("a.txt", "work\n")
        self.run_all()
        self.commit()

    # --- helpers

    def state(self, *args):
        r = self.run_tool("flowy-state", str(self.feature), *args)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def task_state(self):
        return read_state(self.feature)["tasks"]["1"]

    def link(self, parent=PARENT, task=TASK):
        self.state("link", "repo=o/r", *([f"issue={parent}"] if parent else []))
        if task:
            self.state("task", "1", f"issue={task}")

    def fake_gh(self, view=OPEN_ISSUE, create="echo https://github.com/o/r/pull/77"):
        write_executable(self.bindir / "gh", f'''echo "$*" >> "${{0%/*}}/../gh-calls.log"
case "$1 $2" in
"issue view")
  echo "$GH_TOKEN" >> "${{0%/*}}/../gh-token.log"
  {view}
  ;;
"pr create")
  while [ $# -gt 0 ]; do
    case "$1" in
    --body-file) printf '%s' "$2" > "${{0%/*}}/../pr-body-path.txt"; cp "$2" "${{0%/*}}/../pr-body.txt" ;;
    --body) printf '%s' "$2" > "${{0%/*}}/../pr-body.txt" ;;
    esac
    shift
  done
  {create}
  ;;
"pr view")
  cat "${{0%/*}}/../pr-view.json"
  ;;
"pr edit")
  while [ $# -gt 0 ]; do
    case "$1" in
    --body-file) cp "$2" "${{0%/*}}/../pr-edit-body.txt" ;;
    esac
    shift
  done
  ;;
esac
''')

    def calls(self, log):
        return log.read_text().splitlines() if log.exists() else []

    def commit(self):
        r = self.run_tool("flowy-task-step", "commit", "--task-dir", str(self.task), "--repo", str(self.repo),
                          "--type", "feat", "--scope", "gate", "--ticket", "1", "--summary", "change")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(r.stdout.startswith("COMMIT-OK "), r.stdout + r.stderr)

    def run_all(self):
        for step in ALL_STEPS:
            self.assert_run_passes(step)

    def ship(self, *extra):
        r = self.run_tool("flowy-task-step", "ship", "--task-dir", str(self.task), "--repo", str(self.repo),
                          "--no-cost", "--title", "t", *extra)
        return r.returncode, r.stdout.splitlines(), r.stderr

    def ship_body(self, body):
        self.body_file.write_text(body)
        return self.ship("--body-file", str(self.body_file))

    def assert_ship_ok(self, result):
        code, lines, err = result
        self.assertEqual(code, 0, f"{lines} {err}")
        self.assertIn("SHIP-OK pr=77 url=https://github.com/o/r/pull/77", lines, err)

    def ship_from_elsewhere(self, body_file, stdin=None):
        """Ship with a cwd that is not --repo."""
        r = subprocess.run([str(self.home / "bin" / "flowy-task-step"), "ship", "--task-dir", str(self.task),
                            "--repo", str(self.repo), "--no-cost", "--title", "t", "--body-file", body_file],
                           cwd=self.root, env=self.env, input=stdin, capture_output=True, text=True, timeout=60)
        return r.returncode, r.stdout.splitlines(), r.stderr

    def shipped_body(self, body):
        self.assert_ship_ok(self.ship_body(body))
        return self.pr_body.read_text()

    def view_calls(self):
        return [line for line in self.calls(self.gh_log) if line.startswith("issue view ")]

    def create_calls(self):
        return [line for line in self.calls(self.gh_log) if line.startswith("pr create ")]

    def assert_unchanged_after_check(self, body):
        self.assertEqual(self.shipped_body(body).encode(), body.encode())
        self.assertEqual(len(self.view_calls()), 1, self.calls(self.gh_log))

    def assert_link_blocked(self):
        """Blocked with nothing pushed and no PR; returns (first stdout line, task note)."""
        code, lines, err = self.ship_body("Summary only\n")
        self.assertEqual(code, 1, f"{lines} {err}")
        self.assertTrue(lines, err)
        self.assertTrue(lines[0].startswith("SHIP-BLOCKED "), f"{lines} {err}")
        self.assertEqual((self.create_calls(), self.calls(self.push_log)), ([], []))
        task = self.task_state()
        self.assertEqual(task["stage"], "blocked")
        return lines[0], task["note"]

    # --- the link lines (AC-4)

    def test_appends_both_missing_lines(self):
        self.link()

        body = self.shipped_body("Summary only\n")

        self.assertEqual((body.count("Summary only"), body.count(CLOSES), body.count(PART_OF)), (1, 1, 1), body)

    def test_complete_body_unchanged(self):
        self.link()

        self.assert_unchanged_after_check(f"Summary\n\n{CLOSES}\n{PART_OF}\n\n")

    def test_relative_body_file_resolves_in_repo(self):
        self.link()
        rel = self.repo / ".git" / "pr-body.md"
        rel.write_text("Relative summary\n")

        self.assert_ship_ok(self.ship_from_elsewhere(".git/pr-body.md"))

        self.assertIn("Relative summary", self.pr_body.read_text())

    def test_body_file_dash_reads_stdin(self):
        self.link()

        self.assert_ship_ok(self.ship_from_elsewhere("-", "From stdin\n"))

        body = self.pr_body.read_text()
        for part in ("From stdin", CLOSES, PART_OF):
            self.assertIn(part, body)

    def test_unreadable_body_file_blocks_before_push(self):
        self.link()

        code, lines, err = self.ship("--body-file", str(self.root / "no-such-body.md"))

        self.assertEqual((code, lines[:1]), (1, ["SHIP-BLOCKED body file unreadable"]), err)
        self.assertEqual((self.create_calls(), self.calls(self.push_log)), ([], []))

    def test_no_feature_issue_only_closes(self):
        self.link(parent=None)

        body = self.shipped_body("Summary only\n")

        self.assertEqual(body.count(CLOSES), 1, body)
        self.assertNotIn("Part of", body)

    def test_inline_body_gets_lines(self):
        self.link()

        self.assert_ship_ok(self.ship("--body", "text"))

        body = self.pr_body.read_text()
        for part in ("text", CLOSES, PART_OF):
            self.assertIn(part, body)

    # --- the task issue (AC-5)

    def test_no_task_issue_blocks(self):
        self.link(task=None)

        line, note = self.assert_link_blocked()

        for text in (line, note):
            self.assertIn("no issue", text)
            self.assertIn("flowy-issues create", text)

    def test_closed_issue_blocks(self):
        self.link()
        self.fake_gh(view="""echo '{"state":"CLOSED"}'""")

        line, note = self.assert_link_blocked()

        for text in (line, note):
            self.assertIn(f"#{TASK}", text)
            self.assertIn("closed", text)

    def test_missing_issue_blocks(self):
        self.link()
        self.fake_gh(view="echo 'Could not resolve to an issue' >&2; exit 1")

        line, _ = self.assert_link_blocked()

        self.assertIn(f"#{TASK}", line)
        self.assertRegex(line, "not found|missing")

    def test_lookup_failure_blocks_with_error(self):
        self.link()
        self.fake_gh(view="echo 'network down' >&2; exit 1")

        line, note = self.assert_link_blocked()

        self.assertIn("network down", f"{line}\n{note}")
        self.assertIn(f"#{TASK}", f"{line}\n{note}")

    def test_issue_checked_with_view_open_state(self):
        self.link()

        self.assert_ship_ok(self.ship_body("x\n"))

        calls = self.calls(self.gh_log)
        views = self.view_calls()
        self.assertEqual(len(views), 1, calls)
        self.assertTrue(views[0].startswith(f"issue view {TASK} "), views)
        self.assertIn("-R o/r", views[0])
        self.assertIn("--json state", views[0])
        self.assertLess(calls.index(views[0]), calls.index(self.create_calls()[0]))

    def test_unexpected_view_output_blocks(self):
        self.link()
        for view in ("exit 0", "echo not-json", """echo '{"state":"MERGED"}'"""):
            with self.subTest(view=view):
                self.fake_gh(view=view)

                line, note = self.assert_link_blocked()

                self.assertIn("unexpected output", line)
                self.assertIn("unexpected output", note)

    def test_bad_timeout_value_falls_back(self):
        self.link()
        for value in ("30s", "0", "-1", "inf", "nan"):
            with self.subTest(value=value):
                self.env["FLOWY_ISSUE_VIEW_TIMEOUT"] = value

                self.assert_ship_ok(self.ship_body("x\n"))

    # --- unchanged behaviour, the caller's file and the lookup (AC-13)

    def test_no_github_repo_unchanged(self):
        self.state("task", "1", f"issue={TASK}")
        self.assertNotIn("github_repo", read_state(self.feature))

        body = self.shipped_body("x")

        self.assertEqual(body, "x")
        self.assertEqual(self.view_calls(), [])

    def test_caller_body_file_not_mutated(self):
        self.link()

        self.assert_ship_ok(self.ship_body("Summary only\n"))

        self.assertEqual(self.body_file.read_text(), "Summary only\n")
        self.assertNotEqual(self.pr_body_path.read_text(), str(self.body_file))

    def test_temp_body_removed_after_ship(self):
        self.link()

        self.assert_ship_ok(self.ship_body("Summary only\n"))

        first = pathlib.Path(self.pr_body_path.read_text())
        self.assertNotEqual(first, self.body_file)
        self.assertFalse(first.exists(), first)

        self.pr_body_path.unlink()
        self.fake_gh(create="echo boom >&2; exit 1")
        code, lines, err = self.ship_body("Summary only\n")
        self.assertEqual((code, lines[:1]), (1, ["SHIP-BLOCKED gh pr create failed"]), err)
        second = pathlib.Path(self.pr_body_path.read_text())
        self.assertNotEqual(second, self.body_file)
        self.assertFalse(second.exists(), second)

    def test_reship_replaces_visual_section(self):
        self.link()
        create = 'echo "a pull request for branch \\"x\\" already exists: https://github.com/o/r/pull/77" >&2; exit 1'
        self.fake_gh(create=create)
        start, end = "<!-- flowy-visual:start -->", "<!-- flowy-visual:end -->"
        (self.root / "pr-view.json").write_text(json.dumps({"body": f"Dev note\n\n{start}\nOLD-SCORE\n{end}\n"}))
        edited = self.root / "pr-edit-body.txt"
        names = lambda: [line for line in self.calls(self.gh_log) if line.startswith(("pr view ", "pr edit "))]

        self.assert_ship_ok(self.ship_body(f"{start}\nNEW-SCORE\n{end}\n\n## ACs\n"))

        edits = [line for line in names() if line.startswith("pr edit 77 --body-file")]
        self.assertEqual(len(edits), 1, self.calls(self.gh_log))
        text = edited.read_text()
        self.assertIn("Dev note", text)
        self.assertIn("NEW-SCORE", text)
        self.assertNotIn("OLD-SCORE", text)
        before = names()

        self.assert_ship_ok(self.ship_body("## ACs\nno section\n"))

        self.assertEqual(names(), before, self.calls(self.gh_log))

    def test_lookup_uses_workspace_credential(self):
        head = {**self.config_head(), "github": {"token_cmd": "echo tok123"}}
        self.config_head = lambda: head
        self.write_config({"lint": self.cmd("lint"), "unit": UNIT, "integration": INTEGRATION})
        self.run_all()
        self.link()
        self.env["GH_HOST"] = "github.com"  # a credential needs a github.com target; origin is a local path

        self.assert_ship_ok(self.ship_body("x\n"))

        self.assertEqual(self.calls(self.token_log), ["tok123"], self.calls(self.gh_log))

    def test_lookup_timeout_blocks(self):
        self.link()
        self.fake_gh(view="exec sleep 30")
        self.env["FLOWY_ISSUE_VIEW_TIMEOUT"] = "1"
        start = time.monotonic()

        line, note = self.assert_link_blocked()

        self.assertLess(time.monotonic() - start, 20)
        self.assertIn("timed out", f"{line}\n{note}")


if __name__ == "__main__":
    unittest.main()
