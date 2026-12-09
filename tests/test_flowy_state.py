"""bin/flowy-state: stages, phase command, state.md regeneration, lock timeout (run as a subprocess)."""
import fcntl
import importlib.util
import json
import os
import pathlib
import subprocess
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader

from tests.helpers import BIN

SCRIPT = str(BIN / "flowy-state")

MD = """# State: demo

Updated: 2026-01-01 00:00 by test
Phase: running

| Task | Phase | Branch | PR | Validation | Review | Cost |
|---|---|---|---|---|---|---|
| 1 | planned | - | - | green | clean | $1.20 |
| 2 | planned | - | - | - | - | - |

## AC → task
| AC | Task | Test named in result.md |
|---|---|---|
| AC-1 | 1 | tests.x.Test |

## Verify checklist (per task, from step 5)
- [ ] `result.md` read
- [x] `gh pr checks <pr>` green

## Next
Run   task 2 and
keep  odd   spacing here.
"""

LEGACY_MD = """# State: old

Phase: merged

| Task | Status | PR | Notes |
|---|---|---|---|
| 1 | merged | https://github.com/o/r/pull/9 | done |

## Next
nothing
"""


class StateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = pathlib.Path(self._tmp.name)

    def st(self, *args, env=None, fdir=None):
        e = dict(os.environ)
        e.update(env or {})
        try:
            return subprocess.run([SCRIPT, str(fdir or self.dir), *args], capture_output=True, text=True, env=e, timeout=20)
        except subprocess.TimeoutExpired:
            self.fail("flowy-state blocked on the lock")

    def state(self):
        return json.loads((self.dir / "state.json").read_text())

    def init(self, md=None):
        if md is not None:
            (self.dir / "state.md").write_text(md)
        r = self.st("init", "--title", "Demo")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_task_sets_fields_and_md(self):
        self.init(MD)
        r = self.st("task", "1", "stage=pr-review", "pr=5", "note=x", "branch=b")
        self.assertEqual(r.returncode, 0, r.stderr)
        t = self.state()["tasks"]["1"]
        self.assertEqual((t["stage"], t["pr"], t["note"], t["branch"]), ("pr-review", 5, "x", "b"))
        md = (self.dir / "state.md").read_text()
        row = next(l for l in md.splitlines() if l.startswith("| 1 |"))
        cells = [c.strip() for c in row.strip("|").split("|")]
        self.assertEqual(cells[1:4], ["pr-review", "b", "5"])
        self.assertEqual(cells[-1], "x")
        self.assertIn("| Task | Phase | Branch | PR | Validation | Review | Cost | Note |", md)

    def test_new_stages(self):
        self.init()
        for stage in ("failed", "blocked", "stalled"):
            r = self.st("task", "1", f"stage={stage}")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.state()["tasks"]["1"]["stage"], stage)
        r = self.st("task", "1", "stage=bogus")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.state()["tasks"]["1"]["stage"], "stalled")

    def test_stall_branch_skips_finished_feature(self):
        self.init()
        self.st("task", "1", "stage=implementation", "branch=b")
        for stage in ("released", "closed"):
            with self.subTest(stage=stage):
                st = self.state()
                st["stage"] = stage
                (self.dir / "state.json").write_text(json.dumps(st))
                before = (self.dir / "state.json").read_text()
                r = self.st("stall-branch", "b")
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual((self.dir / "state.json").read_text(), before)

    def test_phase_command(self):
        self.init(MD)
        r = self.st("phase", "waiting-review")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["phase"], "waiting-review")
        self.assertIn("\nPhase: waiting-review\n", (self.dir / "state.md").read_text())
        r = self.st("phase", "nonsense")
        self.assertEqual(r.returncode, 2)
        self.assertIn("flowy-state:", r.stderr)
        self.assertEqual(self.state()["phase"], "waiting-review")

    def test_md_regeneration_keeps_free_text(self):
        self.init(MD)
        r = self.st("task", "1", "stage=ai-review")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.st("task", "3", "stage=todo", "branch=b3")
        self.assertEqual(r.returncode, 0, r.stderr)
        md = (self.dir / "state.md").read_text()
        # free text sections byte-identical
        self.assertEqual(md[md.index("## AC"):], MD[MD.index("## AC"):])
        self.assertEqual(md[:md.index("| Task")].replace("Phase: running", ""), MD[:MD.index("| Task")].replace("Phase: running", ""))
        rows = {l.split("|")[1].strip(): [c.strip() for c in l.strip("|").split("|")]
                for l in md.splitlines() if l.startswith("| ") and l.split("|")[1].strip().isdigit()}
        self.assertEqual(sorted(rows), ["1", "2", "3"])
        self.assertEqual(rows["1"][1], "ai-review")
        self.assertEqual(rows["1"][4:7], ["green", "clean", "$1.20"])
        self.assertEqual(rows["3"][1:3], ["todo", "b3"])
        self.assertEqual(rows["3"][4:7], ["-", "-", "-"])

    def test_unknown_header_left_alone(self):
        self.init(LEGACY_MD)
        r = self.st("task", "1", "stage=merged")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.dir / "state.md").read_text(), LEGACY_MD)
        self.assertTrue(r.stderr.strip(), "expected a warning on stderr")
        self.assertEqual(self.state()["tasks"]["1"]["stage"], "merged")

    def test_no_state_md_is_fine(self):
        self.init()
        r = self.st("task", "1", "stage=todo")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.dir / "state.md").exists())

    def test_concurrent_writers(self):
        self.init()
        procs = [subprocess.Popen([SCRIPT, str(self.dir), "task", str(n), "stage=todo"],
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for n in range(1, 9)]
        for p in procs:
            p.communicate(timeout=60)
            self.assertEqual(p.returncode, 0)
        self.assertEqual(sorted(self.state()["tasks"], key=int), [str(n) for n in range(1, 9)])

    def test_invalid_inputs_exit_2(self):
        self.init()
        before = (self.dir / "state.json").read_text()
        for args in (("task", "1", "stage=bad"), ("task", "1", "colour=red"), ("phase", "bad"), ("bogus",)):
            r = self.st(*args)
            self.assertEqual(r.returncode, 2, args)
            self.assertIn("flowy-state:", r.stderr)
            self.assertEqual((self.dir / "state.json").read_text(), before, args)
        r = self.st("task", "1", "stage=todo", fdir=self.dir / "missing")
        self.assertEqual(r.returncode, 2)
        self.assertIn("flowy-state:", r.stderr)
        empty = self.dir / "empty"
        empty.mkdir()
        r = self.st("task", "1", "stage=todo", fdir=empty)
        self.assertEqual(r.returncode, 2)
        self.assertIn("flowy-state:", r.stderr)
        self.assertFalse((empty / "state.json").exists())

    def test_lock_timeout(self):
        self.init()
        with open(self.dir / ".state.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            r = self.st("task", "1", "stage=todo", env={"FLOWY_STATE_LOCK_TIMEOUT": "1"})
        self.assertEqual(r.returncode, 2)
        self.assertIn("flowy-state: lock busy", r.stderr)
        self.assertNotIn("1", self.state()["tasks"])

    def md_rows(self):
        md = (self.dir / "state.md").read_text()
        return md, [l for l in md.splitlines() if l.startswith("| ") and l.split("|")[1].strip().isdigit()]

    def test_multiline_note_across_writes(self):
        self.init(MD)
        for _ in range(3):
            r = self.st("task", "1", "note=line1\nline2\r\nline3|x", "branch=a\nb")
            self.assertEqual(r.returncode, 0, r.stderr)
        md, rows = self.md_rows()
        self.assertEqual(len(rows), 2)
        self.assertEqual(md.count("line1"), 1)
        self.assertEqual(md.count("line2"), 1)
        self.assertEqual(md[md.index("## AC"):], MD[MD.index("## AC"):])
        cells = [c.strip() for c in rows[0].strip("|").split("|")]
        self.assertEqual(len(cells), 8)
        self.assertEqual(cells[-1], "line1 line2 line3/x")

    def test_pr_special_chars(self):
        self.init(MD)
        # legacy non-numeric pr values: regex metachars must not break render_md
        loader = SourceFileLoader("flowy_state_special", SCRIPT)
        spec = importlib.util.spec_from_loader("flowy_state_special", loader)
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        for v in ("(", "[x", "a.b*"):
            st = {"phase": "running", "tasks": {"1": {"stage": "todo", "pr": v}}}
            out = mod.render_md(st, MD)
            row = next(l for l in out.splitlines() if l.startswith("| 1 |"))
            self.assertEqual([c.strip() for c in row.strip("|").split("|")][3], v)
        r = self.st("task", "1", "pr=")
        self.assertEqual(r.returncode, 0, r.stderr)
        _, rows = self.md_rows()
        self.assertEqual([c.strip() for c in rows[0].strip("|").split("|")][3], "-")

    def test_pr_cell_keeps_url(self):
        self.init(LEGACY_MD.replace("| Task | Status | PR | Notes |", "| Task | Phase | Branch | PR | Validation | Review | Cost |")
                  .replace("|---|---|---|---|", "|---|---|---|---|---|---|---|")
                  .replace("| 1 | merged | https://github.com/o/r/pull/9 | done |",
                           "| 1 | merged | b | https://github.com/o/r/pull/9 | - | - | - |"))
        r = self.st("task", "1", "pr=9")
        self.assertEqual(r.returncode, 0, r.stderr)
        _, rows = self.md_rows()
        self.assertEqual([c.strip() for c in rows[0].strip("|").split("|")][3], "https://github.com/o/r/pull/9")
        r = self.st("task", "1", "pr=5")
        _, rows = self.md_rows()
        self.assertEqual([c.strip() for c in rows[0].strip("|").split("|")][3], "5")

    def test_eight_column_header_kept(self):
        md8 = MD.replace("| Cost |\n|---|---|---|---|---|---|---|", "| Cost | Note |\n|---|---|---|---|---|---|---|---|") \
            .replace("| $1.20 |", "| $1.20 | hi |").replace("| 2 | planned | - | - | - | - | - |", "| 2 | planned | - | - | - | - | - | - |")
        self.init(md8)
        r = self.st("task", "1", "note=n")
        self.assertEqual(r.returncode, 0, r.stderr)
        md, rows = self.md_rows()
        self.assertEqual(md.count("| Task | Phase | Branch | PR | Validation | Review | Cost | Note |"), 1)
        self.assertEqual([c.strip() for c in rows[0].strip("|").split("|")][4:], ["green", "clean", "$1.20", "n"])

    def test_bad_utf8_md_still_writes_json(self):
        (self.dir / "state.md").write_bytes(b"Phase: running\n\xff\xfe\n")
        r = self.st("init", "--title", "Demo")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.st("phase", "done")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("flowy-state: state.md not regenerated:", r.stderr)
        self.assertEqual(self.state()["phase"], "done")
        self.assertEqual((self.dir / "state.md").read_bytes(), b"Phase: running\n\xff\xfe\n")

    def test_md_write_error_still_writes_json(self):
        self.init(MD)
        (self.dir / "state.md.tmp").mkdir()
        r = self.st("phase", "done")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("flowy-state: state.md not regenerated:", r.stderr)
        self.assertEqual(self.state()["phase"], "done")

    def test_phase_updated_without_table(self):
        self.init("# State\n\nPhase: running\n\n## Next\nfree text\n")
        r = self.st("phase", "done")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.dir / "state.md").read_text(), "# State\n\nPhase: done\n\n## Next\nfree text\n")

    def test_table_without_separator_keeps_first_row(self):
        md = MD.replace("|---|---|---|---|---|---|---|\n", "", 1)
        self.init(md)
        r = self.st("task", "3", "stage=todo")
        self.assertEqual(r.returncode, 0, r.stderr)
        _, rows = self.md_rows()
        self.assertEqual([r_.split("|")[1].strip() for r_ in rows], ["1", "2", "3"])
        self.assertEqual([c.strip() for c in rows[0].strip("|").split("|")][4:7], ["green", "clean", "$1.20"])

    def test_lock_timeout_nan_and_negative_use_default(self):
        self.init()
        for v in ("nan", "-3"):
            with open(self.dir / ".state.lock", "w") as lock:
                fcntl.flock(lock, fcntl.LOCK_EX)
                t0 = time.monotonic()
                r = self.st("task", "1", "stage=todo", env={"FLOWY_STATE_LOCK_TIMEOUT": v})
                elapsed = time.monotonic() - t0
            self.assertEqual(r.returncode, 2, v)
            self.assertIn("flowy-state: lock busy", r.stderr)
            self.assertGreater(elapsed, 3, v)

    def test_crlf_preserved(self):
        crlf = MD.replace("\n", "\r\n")
        (self.dir / "state.md").write_bytes(crlf.encode())
        self.assertEqual(self.st("init", "--title", "Demo").returncode, 0)
        r = self.st("task", "1", "stage=ai-review", "note=a\nb")
        self.assertEqual(r.returncode, 0, r.stderr)
        raw = (self.dir / "state.md").read_bytes()
        self.assertNotIn(b"\r\r", raw)
        self.assertEqual(raw.count(b"\n"), raw.count(b"\r\n"))
        self.assertIn(b"ai-review", raw)
        self.assertEqual(raw[raw.index(b"## AC"):], crlf.encode()[crlf.encode().index(b"## AC"):])

    def test_stage_need_done(self):
        self.init()
        r = self.st("stage", "in-progress")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["stage"], "in-progress")
        r = self.st("stage", "nope")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(self.state()["stage"], "in-progress")
        self.assertEqual(self.st("need", "n1", "review PR", "--task", "2").returncode, 0)
        self.assertEqual(self.st("need", "n2", "other").returncode, 0)
        needs = {n["id"]: n for n in self.state()["needs"]}
        self.assertEqual((needs["n1"]["text"], needs["n1"]["task"], needs["n2"]["task"]), ("review PR", "2", None))
        self.assertEqual(self.st("need", "n1", "again").returncode, 0)
        self.assertEqual([n["text"] for n in self.state()["needs"] if n["id"] == "n1"], ["again"])
        self.assertEqual(self.st("done", "n1").returncode, 0)
        self.assertEqual([n["id"] for n in self.state()["needs"]], ["n2"])
        self.assertEqual(self.st("need", "only-id").returncode, 2)
        self.assertEqual(self.st("done").returncode, 2)

    def test_orchestrator_aliases(self):
        self.init()
        for cmd in ("orchestrator", "coordinator", "session"):
            r = self.st(cmd, f"s-{cmd}", f"p-{cmd}")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.state()["orchestrator"], {"session": f"s-{cmd}", "pane": f"p-{cmd}"})
        r = self.st("orchestrator", "only")
        self.assertEqual(self.state()["orchestrator"], {"session": "only", "pane": None})
        env = {"AGTERM_SESSION_ID": "envS", "AGTERM_PANE_ID": "envP"}
        r = self.st("orchestrator", env=env)
        self.assertEqual(self.state()["orchestrator"], {"session": "envS", "pane": "envP"})

    def test_show_writes_nothing(self):
        self.init(MD)
        self.st("task", "1", "stage=todo")
        before = [(self.dir / f).stat().st_mtime_ns for f in ("state.json", "state.md")]
        time.sleep(0.05)
        r = self.st("show")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["tasks"]["1"]["stage"], "todo")
        self.assertEqual([(self.dir / f).stat().st_mtime_ns for f in ("state.json", "state.md")], before)

    def put_state(self, stages, stage):
        """Write task stages straight into state.json: released/closed can't be set with `task`."""
        st = self.state()
        st["stage"] = stage
        st["tasks"] = {str(n): {"stage": s, "updated": "2026-01-01T00:00:00"} for n, s in enumerate(stages, 1)}
        (self.dir / "state.json").write_text(json.dumps(st, indent=1) + "\n")

    def test_stage_refuses_released_closed(self):
        self.init()
        self.assertEqual(self.st("task", "1", "stage=todo").returncode, 0)
        before = (self.dir / "state.json").read_bytes()
        for args in (("stage", "released"), ("stage", "closed"), ("task", "1", "stage=released"),
                     ("task", "1", "stage=closed")):
            with self.subTest(args=args):
                r = self.st(*args)
                self.assertEqual(r.returncode, 2, r.stdout)
                self.assertIn("use release / close", r.stderr)
                self.assertEqual((self.dir / "state.json").read_bytes(), before)
        r = self.st("task", "1", "stage=merged")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["tasks"]["1"]["stage"], "merged")

    def test_write_does_not_derive(self):
        self.init()
        initial = self.state()["stage"]
        for n in ("1", "2"):
            r = self.st("task", n, "stage=merged")
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["stage"], initial)

    def test_release_moves_merged_to_released(self):
        self.init(MD)
        self.put_state(["merged", "released", "closed"], "release-ready")
        r = self.st("release")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "ok")
        st = self.state()
        self.assertEqual([st["tasks"][n]["stage"] for n in "123"], ["released", "released", "closed"])
        self.assertEqual(st["stage"], "released")
        self.assertNotEqual(st["tasks"]["1"]["updated"], "2026-01-01T00:00:00")
        _, rows = self.md_rows()
        self.assertEqual([r_.split("|")[2].strip() for r_ in rows], ["released", "released", "closed"])

    def test_release_refuses_open_task(self):
        self.init(MD)
        self.put_state(["merged", "pr-review"], "release-ready")
        before = (self.dir / "state.json").read_bytes()
        r = self.st("release")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("not release-ready: task 2 is pr-review", r.stderr)
        self.assertEqual((self.dir / "state.json").read_bytes(), before)

    def test_release_nothing_to_release(self):
        self.init()
        for stages in ([], ["closed", "closed"]):
            with self.subTest(stages=stages):
                self.put_state(stages, "in-progress")
                before = (self.dir / "state.json").read_bytes()
                r = self.st("release")
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn("nothing to release", r.stderr)
                self.assertEqual((self.dir / "state.json").read_bytes(), before)

    def test_old_released_state_loads(self):
        self.init()
        self.put_state(["released", "released"], "released")
        r = self.st("need", "x", "y")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([t["stage"] for t in self.state()["tasks"].values()], ["released", "released"])

    def test_task_write_refused_on_closed(self):
        self.init()
        self.put_state(["todo", "closed"], "in-progress")
        before = (self.dir / "state.json").read_bytes()
        for kv in ("stage=pr-review", "pr=9", "branch=x"):
            with self.subTest(kv=kv):
                r = self.st("task", "2", kv)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("task 2 is closed", r.stderr)
                self.assertEqual((self.dir / "state.json").read_bytes(), before)
        r = self.st("task", "2", "note=x")
        self.assertEqual(r.returncode, 0, r.stderr)
        t = self.state()["tasks"]["2"]
        self.assertEqual((t["stage"], t["note"]), ("closed", "x"))

    def test_stage_refused_on_closed_feature(self):
        self.init()
        self.put_state(["closed"], "closed")
        before = (self.dir / "state.json").read_bytes()
        r = self.st("stage", "in-progress")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("feature is closed", r.stderr)
        self.assertEqual((self.dir / "state.json").read_bytes(), before)

    def test_release_refused_on_closed_feature(self):
        self.init(MD)
        self.put_state(["merged", "closed"], "closed")
        before = [(self.dir / f).read_bytes() for f in ("state.json", "state.md")]
        r = self.st("release")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("feature is closed", r.stderr)
        self.assertEqual([(self.dir / f).read_bytes() for f in ("state.json", "state.md")], before)


if __name__ == "__main__":
    unittest.main()
