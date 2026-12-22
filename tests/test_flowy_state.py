"""bin/flowy-state: stages, phase command, state.md regeneration, lock timeout (run as a subprocess)."""
import datetime
import fcntl
import importlib.util
import json
import os
import pathlib
import shutil
import stat
import subprocess
import tempfile
import time
import unittest
from importlib.machinery import SourceFileLoader

from tests import test_flowy_feature_pr as feature_pr
from tests.helpers import BIN
from tests.test_flowy_state_close import FAKE_GH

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
        e.pop("FLOWY_RESULT", None)
        e.update(env or {})
        e = {k: v for k, v in e.items() if v is not None}  # a None value unsets the variable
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

    def reg(self, *ns):
        for n in ns:
            r = self.st("task", str(n), "stage=todo")
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_task_depends_set(self):
        self.init(MD)
        self.reg(1, 2, 3)
        r = self.st("task", "3", "depends=1,2")
        self.assertEqual(r.returncode, 0, r.stderr)
        tasks = self.state()["tasks"]
        self.assertEqual(tasks["3"]["depends"], [1, 2])
        self.assertNotIn("depends", tasks["1"])
        r = self.st("task", "3", "depends=2")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["tasks"]["3"]["depends"], [2])
        md = (self.dir / "state.md").read_text()
        self.assertIn("| Task | Phase | Branch | PR | Validation | Review | Cost | Note |", md)

    def test_task_depends_rejects_invalid(self):
        self.init(MD)
        self.reg(1, 2, 3)
        self.assertEqual(self.st("task", "3", "depends=1").returncode, 0)
        path = self.dir / "state.json"
        for value in ("9", "3", "1,1", "-1", "a", "1,", "1,,2", "1.5", "2b"):
            with self.subTest(depends=value):
                before = path.read_bytes()
                r = self.st("task", "3", f"depends={value}")
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertTrue(r.stderr.startswith("flowy-state:"), r.stderr)
                self.assertEqual(path.read_bytes(), before)
        before = path.read_bytes()
        r = self.st("task", "3", "note=x", "depends=9")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(path.read_bytes(), before)
        self.assertNotIn("note", self.state()["tasks"]["3"])

    def test_task_depends_cycle(self):
        self.init(MD)
        self.reg(1, 2, 3)
        self.assertEqual(self.st("task", "2", "depends=1").returncode, 0)
        self.assertEqual(self.st("task", "3", "depends=2").returncode, 0)
        path = self.dir / "state.json"
        for value in ("3", "2"):
            with self.subTest(depends=value):
                before = path.read_bytes()
                r = self.st("task", "1", f"depends={value}")
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertIn("cycle", r.stderr)
                self.assertEqual(path.read_bytes(), before)
        r = self.st("task", "1", "depends=")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_task_depends_clear(self):
        self.init(MD)
        self.reg(1, 2)
        self.assertEqual(self.st("task", "2", "depends=1").returncode, 0)
        r = self.st("task", "2", "depends=")
        self.assertEqual(r.returncode, 0, r.stderr)
        t = self.state()["tasks"]["2"]
        self.assertIn("depends", t)
        self.assertEqual(t["depends"], [])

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

    def _setup_workspace(self, ws="myws", feat="feat", log_calls=False):
        fake_bin = self.dir / "fake_bin"
        fake_bin.mkdir(exist_ok=True)
        ws_root = self.dir / "workspaces" / ws
        features_dir = ws_root / "features"
        fdir = features_dir / feat
        fdir.mkdir(parents=True, exist_ok=True)
        (ws_root / "flowy.yaml").write_text("name: " + ws + "\n")
        call_log = self.dir / "flowy_calls.txt"
        body = (
            "#!/usr/bin/env python3\n"
            "import os, sys\n"
            f"if {log_calls!r}:\n"
            f"    with open({str(call_log)!r}, 'a') as f:\n"
            "        f.write(f'{os.environ.get(\"FLOWY_WS\", \"\")}:{\" \".join(sys.argv[1:])}\\n')\n"
            f"if sys.argv[1:] == ['ws', 'features'] and os.environ.get('FLOWY_WS') == {ws!r}:\n"
            f"    print({str(features_dir)!r})\n"
            "    sys.exit(0)\n"
            "if sys.argv[1:] == ['ws', 'github.token_cmd']:\n"
            "    print('github.token_cmd not set in flowy.yaml', file=sys.stderr)\n"
            "    sys.exit(2)\n"
            "print('unknown workspace', file=sys.stderr)\n"
            "sys.exit(2)\n"
        )
        fake_flowy = fake_bin / "flowy"
        fake_flowy.write_text(body)
        fake_flowy.chmod(fake_flowy.stat().st_mode | stat.S_IEXEC)
        env = dict(os.environ)
        env["PATH"] = f"{fake_bin}{os.pathsep}{env['PATH']}"
        return fdir, env, call_log

    def _run_raw(self, *args, env=None, cwd=None):
        e = dict(os.environ)
        if env is not None:
            e = dict(env)
        else:
            e.pop("FLOWY_RESULT", None)
        return subprocess.run([SCRIPT, *args], capture_output=True, text=True, env=e, cwd=cwd, timeout=20)

    def test_workspace_feature_target_resolution(self):
        fdir, env, _ = self._setup_workspace("myws", "feat")
        (fdir / "state.md").write_text(MD)
        r = self._run_raw("myws", "feat", "init", "--title", "Demo", env=env, cwd=str(self.dir))
        self.assertEqual(r.returncode, 0, r.stderr)

        # Also initialize a reference <feature-dir> to confirm identical updates
        ref = self.dir / "ref_feat"
        ref.mkdir()
        (ref / "state.md").write_text(MD)
        r_ref = self._run_raw(str(ref), "init", "--title", "Demo", env=env, cwd=str(self.dir))
        self.assertEqual(r_ref.returncode, 0, r_ref.stderr)

        for cmd_args in (
            ("stage", "in-progress"),
            ("phase", "waiting-review"),
            ("task", "1", "stage=ai-review", "branch=b1", "note=hi"),
            ("sync",),
        ):
            r1 = self._run_raw("myws", "feat", *cmd_args, env=env, cwd=str(self.dir))
            r2 = self._run_raw(str(ref), *cmd_args, env=env, cwd=str(self.dir))
            self.assertEqual(r1.returncode, 0, f"{cmd_args}: {r1.stderr}")
            self.assertEqual(r2.returncode, 0, f"{cmd_args}: {r2.stderr}")

        r_show = self._run_raw("myws", "feat", "show", env=env, cwd=str(self.dir))
        self.assertEqual(r_show.returncode, 0, r_show.stderr)
        st_ws = json.loads(r_show.stdout)
        st_ref = json.loads((ref / "state.json").read_text())
        self.assertEqual(st_ws["stage"], st_ref["stage"])
        self.assertEqual(st_ws["phase"], st_ref["phase"])
        self.assertEqual(st_ws["tasks"]["1"]["stage"], st_ref["tasks"]["1"]["stage"])
        self.assertEqual(st_ws["tasks"]["1"]["branch"], st_ref["tasks"]["1"]["branch"])
        self.assertEqual(st_ws["tasks"]["1"]["note"], st_ref["tasks"]["1"]["note"])
        self.assertEqual((fdir / "state.md").read_text(), (ref / "state.md").read_text())

    def test_existing_dir_takes_precedence_over_workspace(self):
        _, env, call_log = self._setup_workspace("myws", "feat", log_calls=True)
        local_dir = self.dir / "myws"
        local_dir.mkdir()
        r_init = self._run_raw(str(local_dir), "init", "--title", "LocalDir", env=env, cwd=str(self.dir))
        self.assertEqual(r_init.returncode, 0, r_init.stderr)
        if call_log.exists():
            call_log.unlink()

        r = self._run_raw("myws", "show", env=env, cwd=str(self.dir))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["title"], "LocalDir")
        self.assertFalse(call_log.exists(), "fake flowy should not be called when argv[1] is an existing directory")

    def test_invalid_workspace_and_missing_feature_errors(self):
        fdir, env, _ = self._setup_workspace("myws", "feat")
        # Create a sibling directory outside features/ to verify traversal cannot escape
        sibling = fdir.parent.parent / "x"
        sibling.mkdir()

        cases = [
            ("unknown workspace", ("nope", "feat", "show"), "nope"),
            ("missing feature", ("myws", "missing", "show"), "missing"),
            ("absolute traversal", ("myws", "/tmp", "show"), None),
            ("parent traversal", ("myws", "../x", "show"), None),
        ]
        for label, args, needle in cases:
            with self.subTest(label):
                r = self._run_raw(*args, env=env, cwd=str(self.dir))
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertEqual(r.stdout, "")
                self.assertIn("flowy-state: no feature folder", r.stderr)
                if needle:
                    self.assertIn(needle, r.stderr)

    def test_missing_command_prints_usage(self):
        fdir, env, _ = self._setup_workspace("myws", "feat")
        for label, args in (("workspace+feature", ("myws", "feat")), ("feature-dir", (str(fdir),))):
            with self.subTest(label):
                r = self._run_raw(*args, env=env, cwd=str(self.dir))
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertEqual(r.stdout, "")
                self.assertIn("flowy-state", r.stderr)
                self.assertIn("sync", r.stderr)
                self.assertIn("show", r.stderr)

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


    def release_with_feature_pr(self, pr, state=None, branch=None):
        """`release` of a releasable feature with the recorded feature PR `pr`, against a fake gh; returns
        (result, gh calls)."""
        self.init(MD)
        self.put_state(["merged", "closed"], "release-ready")
        st = self.state()
        st["github_repo"] = "o/r"
        if pr is not None:
            st["pr"] = pr
        if branch:
            st["branch"] = branch
        (self.dir / "state.json").write_text(json.dumps(st, indent=1) + "\n")
        fake = self.dir / "fake"
        fake.mkdir()
        gh = fake / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
        (fake / "gh.json").write_text(json.dumps({"pr": {str(pr): state} if state else {}}))
        self.before = (self.dir / "state.json").read_bytes()
        r = self.st("release", env={"PATH": f"{fake}{os.pathsep}{os.environ['PATH']}", "FAKE_DIR": str(fake)})
        log = fake / "gh.log"
        return r, [json.loads(l) for l in log.read_text().splitlines()] if log.exists() else []

    def test_release_requires_merged_feature_pr(self):
        r, _ = self.release_with_feature_pr(7, "OPEN")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("feature PR #7 is OPEN", r.stderr)
        self.assertEqual((self.dir / "state.json").read_bytes(), self.before)

    def test_release_with_merged_feature_pr(self):
        r, calls = self.release_with_feature_pr(7, "MERGED")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([c[:3] for c in calls], [["pr", "view", "7"]])
        st = self.state()
        self.assertEqual(st["stage"], "released")
        self.assertEqual(st["tasks"]["1"]["stage"], "released")

    def test_release_without_feature_pr_unchanged(self):
        r, calls = self.release_with_feature_pr(None)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(calls, [])
        self.assertEqual(self.state()["stage"], "released")

    def test_release_refused_when_feature_pr_never_opened(self):
        r, calls = self.release_with_feature_pr(None, branch="epic/f")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("feature branch epic/f has no feature PR: run flowy-feature-pr first", r.stderr)
        self.assertEqual(calls, [])
        self.assertEqual((self.dir / "state.json").read_bytes(), self.before)

    NO_AGTERM = {"AGTERM_SESSION_ID": None, "AGTERM_PANE_ID": None}

    def ok(self, *args, env=None):
        r = self.st(*args, env=env)
        self.assertEqual(r.returncode, 0, f"{args}: {r.stderr}")
        return r

    def raw_state(self):
        return (self.dir / "state.json").read_bytes()

    def refused(self, code, *args, env=None):
        """Run a command that must exit with `code` and leave state.json untouched."""
        before = self.raw_state()
        r = self.st(*args, env=env)
        self.assertEqual(r.returncode, code, f"{args}: {r.stdout}{r.stderr}")
        self.assertEqual(self.raw_state(), before, args)
        return r

    def need(self, nid):
        return next(n for n in self.state()["needs"] if n["id"] == nid)

    def assert_iso(self, value):
        self.assertRegex(str(value), r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d$")

    def test_need_options_reply_to_kind(self):
        self.init()
        r = self.ok("need", "q1", "soft or hard?", "--option", "Soft (recommended)", "--option", "Hard",
                    "--reply", "board", "--to", "S1:p1", "--kind", "question", "--task", "2")
        self.assertEqual(r.stdout.strip(), "ok")
        n = self.need("q1")
        self.assertEqual(n["text"], "soft or hard?")
        self.assertEqual(n.get("options"), ["Soft (recommended)", "Hard"])
        self.assertEqual((n.get("reply"), n.get("to"), n.get("kind"), n.get("task")), ("board", "S1:p1", "question", "2"))
        self.assert_iso(n["since"])
        self.ok("need", "q2", "line1\r\nline2", "--option", "a\nb", "--kind", "plan-review")
        n = self.need("q2")
        self.assertEqual((n["text"], n.get("options"), n.get("kind")), ("line1 line2", ["a b"], "plan-review"))

    def test_need_plain_unchanged(self):
        self.init()
        for args, task in ((("x", "text"), None), (("y", "--not a flag", "--task", "3"), "3"), (("z", "--kind"), None)):
            with self.subTest(args=args):
                r = self.ok("need", *args, env={"AGTERM_SESSION_ID": "S9", "AGTERM_PANE_ID": "p2"})
                self.assertEqual(r.stdout.strip(), "ok")
                n = self.need(args[0])
                self.assertEqual(sorted(n), ["id", "since", "task", "text"])
                self.assertEqual((n["text"], n["task"]), (args[1], task))

    def test_need_bad_flags(self):
        self.init()
        cases = {
            "kind": ("--kind", "other"),
            "reply without to": ("--reply", "board"),
            "to without reply": ("--to", "S1"),
            "reply value": ("--reply", "mail", "--to", "S1"),
            "to leading dash": ("--reply", "board", "--to", "-S1"),
            "to space": ("--reply", "board", "--to", "S1 p1"),
            "unknown flag": ("--colour", "red"),
            "option without value": ("--option",),
            "task without value": ("--task",),
        }
        for name, flags in cases.items():
            with self.subTest(name=name):
                r = self.refused(2, "need", "q1", "text", *flags, env=self.NO_AGTERM)
                self.assertIn("flowy-state:", r.stderr)
                if name == "reply without to":
                    self.assertIn("--reply board needs --to or an agterm session", r.stderr)

    def test_need_id_rejected(self):
        self.init()
        for nid in ("../x", "a/b", "a b", "a" * 65, "a..b"):
            for args in (("need", nid, "text"), ("answer", nid, "text"), ("done", nid)):
                with self.subTest(args=args):
                    r = self.refused(2, *args)
                    self.assertIn("flowy-state:", r.stderr)
        self.ok("need", "a" * 64, "text")
        self.ok("need", "A.b_c-1", "text")

    def test_need_reply_default_to(self):
        self.init()
        self.ok("need", "q1", "text", "--reply", "board",
                env={"AGTERM_SESSION_ID": "S9", "AGTERM_PANE_ID": "p2"})
        n = self.need("q1")
        self.assertEqual((n.get("reply"), n.get("to")), ("board", "S9:p2"))

    def test_answer_stores_and_keeps_need(self):
        self.init()
        self.ok("need", "q1", "soft or hard?")
        r = self.ok("answer", "q1", "Soft — keep 30 days")
        self.assertEqual(r.stdout, "Soft — keep 30 days\n")
        n = self.need("q1")
        self.assertEqual((n["text"], n["answer"]), ("soft or hard?", "Soft — keep 30 days"))
        self.assert_iso(n["answered"])

    def test_answer_unknown_id(self):
        self.init()
        self.ok("need", "q1", "text")
        for args in (("nope", "x"), ("nope", "--sent"), ("nope", "--failed", "boom")):
            with self.subTest(args=args):
                r = self.refused(1, "answer", *args)
                self.assertIn("no need nope", r.stderr)

    def test_answer_delivery_flags(self):
        self.init()
        self.ok("need", "q1", "text")
        self.ok("answer", "q1", "yes")
        answered = self.need("q1")["answered"]
        r = self.ok("answer", "q1", "--failed", "boom")
        self.assertEqual(r.stdout.strip(), "ok")
        n = self.need("q1")
        self.assertEqual((n["delivery"], n["delivery_error"], n["answer"], n["answered"]),
                         ("failed", "boom", "yes", answered))
        r = self.ok("answer", "q1", "--sent")
        self.assertEqual(r.stdout.strip(), "ok")
        n = self.need("q1")
        self.assertEqual((n["delivery"], n["answer"]), ("sent", "yes"))
        self.assertNotIn("delivery_error", n)
        self.ok("answer", "q1", "--failed", "again")
        self.ok("answer", "q1", "no")  # a new answer is not delivered yet
        n = self.need("q1")
        self.assertEqual(n["answer"], "no")
        self.assertNotIn("delivery", n)
        self.assertNotIn("delivery_error", n)
        for args in (("q1",), ("q1", "--failed")):
            with self.subTest(args=args):
                self.refused(2, "answer", *args)

    def test_answer_after_double_dash_is_text(self):
        self.init()
        self.ok("need", "q1", "text")
        for text in ("--sent", "--failed", "plain"):
            with self.subTest(text=text):
                r = self.ok("answer", "q1", "--", text)
                self.assertEqual(r.stdout, f"{text}\n")
                n = self.need("q1")
                self.assertEqual(n["answer"], text)
                self.assertNotIn("delivery", n)
        for args in (("q1", "--"), ("q1", "--", "a", "b")):
            with self.subTest(args=args):
                self.refused(2, "answer", *args)

    def test_answer_overwrite(self):
        self.init()
        self.ok("need", "q1", "text")
        self.ok("answer", "q1", "first")
        self.ok("answer", "q1", "second")
        self.assertEqual(self.need("q1")["answer"], "second")
        self.assertEqual(len(self.state()["needs"]), 1)

    def test_answer_prints_normalised_text(self):
        self.init()
        self.ok("need", "q1", "text")
        r = self.ok("answer", "q1", "  one\ntwo\r\n\r\nthree\n")
        self.assertEqual(r.stdout, "one two three\n")
        self.assertEqual(self.need("q1")["answer"], "one two three")

    def test_request_add_and_done(self):
        self.init()
        self.ok("task", "1", "stage=todo")
        self.ok("task", "2", "stage=failed")
        payload = {"title": "T", "what": "W", "depends_on": [2]}
        r = self.ok("request", "add-task", json.dumps(payload))
        self.assertEqual(r.stdout, "r1\n")
        req = self.state()["requests"][0]
        self.assertEqual((req["id"], req["kind"], req["payload"], req["status"]), ("r1", "add-task", payload, "open"))
        self.assert_iso(req["since"])
        self.assertEqual(self.ok("request", "revise-plan", '{"text":"split task 1"}').stdout, "r2\n")
        self.assertEqual(self.ok("request", "retry", '{"task":2}').stdout, "r3\n")
        r = self.ok("request-done", "r1")
        self.assertEqual(r.stdout.strip(), "ok")
        self.assertEqual([(q["id"], q["status"]) for q in self.state()["requests"]],
                         [("r1", "done"), ("r2", "open"), ("r3", "open")])

    def test_request_add_task_with_planner(self):
        """`request add-task --planner ADDR` records the request and the planner marker under one lock."""
        from tests.test_flowy_action_session import AGTERMCTL_STUB
        stub = self.dir / "stub"
        stub.mkdir()
        (stub / "tree.json").write_text(json.dumps([{"id": "S1", "name": "a", "pid": 0},
                                                   {"id": "S9", "name": "b", "pid": 0}]))
        bindir = self.dir / "ctl"
        bindir.mkdir()
        listing = AGTERMCTL_STUB.replace('elif argv[:1] == ["tree"]:', 'elif argv[:2] == ["window", "list"]:\n'
                                         '    print(json.dumps({"result": {"windows": []}}))\n'
                                         'elif argv[:1] == ["tree"]:')
        self.assertIn('"window", "list"', listing)
        (bindir / "agtermctl").write_text(listing)
        (bindir / "agtermctl").chmod(0o755)
        env = {"FLOWY_RUNTIME": "agterm", "AGTERM_ENABLED": "1", "STUB_DIR": str(stub), "FLOWY_NOTIFY": "off",
               "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"}
        payload = json.dumps({"title": "Review comments of PR #105", "what": "C1,C2 of <task-dir>/pr/comments.md",
                              "depends_on": []})
        root = self.dir
        count = [0]

        def fresh():
            count[0] += 1
            sub = root / f"f{count[0]}"
            sub.mkdir()
            self.dir = sub
            self.init()
            return sub

        def ask(*extra, payload=payload, kind="add-task"):
            return self.st("request", kind, payload, *extra, env=env)

        def marker(sub, rid):
            return sub / ".run" / f"plan-{rid}.session"

        sub = fresh()
        with self.subTest("a: no marker"):
            r = ask("--planner", "S1:P1")
            self.assertEqual((r.returncode, r.stdout), (0, "r1\n"), r.stderr)
            self.assertEqual([(q["id"], q["status"]) for q in self.state()["requests"]], [("r1", "open")])
            self.assertEqual(marker(sub, "r1").read_text(), "S1:P1\n")
            self.assertEqual(stat.S_IMODE(marker(sub, "r1").stat().st_mode), 0o600)
        with self.subTest("b: pending marker of r1"):
            marker(sub, "r1").write_text("pending")
            before = self.raw_state()
            r = ask("--planner", "S1:P1")
            self.assertEqual(r.returncode, 3, r.stderr)
            self.assertIn("planner already running: r1", r.stderr)
            self.assertEqual(self.raw_state(), before)
            self.assertFalse(marker(sub, "r2").exists())
        with self.subTest("c: marker of a session that is not listed"):
            marker(sub, "r1").write_text("S5:P1\n")
            r = ask("--planner", "S1:P1")
            self.assertEqual((r.returncode, r.stdout), (0, "r2\n"), r.stderr)
            self.assertEqual(marker(sub, "r2").read_text(), "S1:P1\n")
        with self.subTest("g: a listed planner of r1"):
            sub = fresh()
            self.assertEqual(ask("--planner", "S1:P1").stdout, "r1\n")
            before = self.raw_state()
            r = ask("--planner", "S9:P1")
            self.assertEqual(r.returncode, 3, r.stderr)
            self.assertIn("planner already running: r1", r.stderr)
            self.assertEqual(self.raw_state(), before)
            self.assertFalse(marker(sub, "r2").exists())
        for name, age, code in (("h: recent request without a marker", 30, 3), ("i: old request without a marker", 200, 0)):
            with self.subTest(name):
                sub = fresh()
                self.assertEqual(self.ok("request", "add-task", payload).stdout, "r1\n")
                st = self.state()
                st["requests"][0]["since"] = (datetime.datetime.now()
                                              - datetime.timedelta(seconds=age)).isoformat(timespec="seconds")
                (sub / "state.json").write_text(json.dumps(st))
                before = self.raw_state()
                r = ask("--planner", "S9:P1")
                self.assertEqual(r.returncode, code, r.stderr)
                if code:
                    self.assertIn("planner already running: r1", r.stderr)
                    self.assertEqual(self.raw_state(), before)
                    self.assertFalse(marker(sub, "r2").exists())
                else:
                    self.assertEqual(r.stdout, "r2\n")
                    self.assertEqual(marker(sub, "r2").read_text(), "S9:P1\n")
        for name, args, kind, body in (("d: revise-plan", ("--planner", "S1:P1"), "revise-plan", '{"text":"x"}'),
                                       ("e: invalid address", ("--planner", "bad addr!"), "add-task", payload),
                                       ("e: address missing", ("--planner",), "add-task", payload)):
            with self.subTest(name):
                sub = fresh()
                before = self.raw_state()
                r = ask(*args, payload=body, kind=kind)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertEqual(self.raw_state(), before)
                self.assertFalse((sub / ".run").exists() and list((sub / ".run").glob("plan-*")))
        with self.subTest("f: inside an action"):
            sub = fresh()
            before = self.raw_state()
            r = self.st("request", "add-task", payload, "--planner", "S1:P1", env={**env, "FLOWY_RESULT": str(sub / "r.json")})
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertEqual(self.raw_state(), before)
            self.assertFalse((sub / ".run").exists() and list((sub / ".run").glob("plan-*")))
        with self.subTest("marker not writable"):
            sub = fresh()
            (sub / ".run").write_text("not a folder")
            before = self.raw_state()
            r = ask("--planner", "S1:P1")
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertEqual(self.raw_state(), before)
        with self.subTest("outside agterm"):
            sub = fresh()
            before = self.raw_state()
            r = self.st("request", "add-task", payload, "--planner", "S1:P1", env={**env, "FLOWY_RUNTIME": "harness"})
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("--planner needs agterm", r.stderr)
            self.assertEqual(self.raw_state(), before)

    def test_request_validates_payload(self):
        self.init()
        self.ok("task", "1", "stage=todo")
        bad = [
            ("add-task", '{"what":"W","depends_on":[]}'),
            ("add-task", '{"title":"T","what":"","depends_on":[]}'),
            ("add-task", '{"title":"T","what":"W","depends_on":[9]}'),
            ("add-task", '{"title":"T","what":"W","depends_on":[1,1]}'),
            ("add-task", '{"title":"T","what":"W","depends_on":"1"}'),
            ("add-task", '{"title":"T","what":"W","depends_on":["1"]}'),
            ("add-task", '{"title":"T","what":"W","depends_on":[true]}'),
            ("add-task", "not json"),
            ("add-task", "[1]"),
            ("revise-plan", "{}"),
            ("revise-plan", '{"text":""}'),
            ("retry", '{"task":9}'),
            ("retry", '{"task":1}'),  # todo is not retryable
            ("bogus", '{"text":"x"}'),
        ]
        for kind, payload in bad:
            with self.subTest(kind=kind, payload=payload):
                r = self.refused(2, "request", kind, payload)
                self.assertIn("flowy-state:", r.stderr)
                self.assertNotIn("unknown command", r.stderr)
        for stage in ("blocked", "stalled"):
            with self.subTest(stage=stage):
                self.ok("task", "1", f"stage={stage}")
                self.refused(2, "request", "retry", '{"task":"1"}')
                self.ok("request", "retry", '{"task":1}')

    def test_request_done_bad_id(self):
        self.init()
        r = self.refused(2, "request-done", "x1")
        self.assertIn("flowy-state:", r.stderr)
        self.assertNotIn("unknown command", r.stderr)
        r = self.refused(1, "request-done", "r9")
        self.assertIn("no request r9", r.stderr)

    def test_orchestrator_since(self):
        self.init()
        self.assertNotIn("orchestrator_since", self.state())
        before = datetime.datetime.now().isoformat(timespec="seconds")
        self.ok("orchestrator", "S1", "p1")
        st = self.state()
        self.assertIn("orchestrator_since", st)
        self.assert_iso(st["orchestrator_since"])
        self.assertTrue(before <= st["orchestrator_since"] <= st["updated"], st["orchestrator_since"])
        self.assertEqual(st["orchestrator"], {"session": "S1", "pane": "p1"})


@unittest.skipUnless(shutil.which("yq"), "yq is required")
class FeaturePrStateTest(feature_pr.FeaturePrFixture, unittest.TestCase):
    """sync runs flowy-feature-pr; release checks that the merged feature PR covers the branch."""

    def run_state(self, *args, **env):
        return subprocess.run([str(pathlib.Path(self.script).parent / "flowy-state"), str(self.fdir), *args],
                              cwd=self.root, env=self.env(**env), capture_output=True, text=True, timeout=60)

    def partly_merged(self):
        return {"1": {"stage": "merged", "issue": 11}, "2": {"stage": "todo", "issue": 12},
                "3": {"stage": "todo", "issue": 13}}

    def test_sync_feature_pr_failure_keeps_sync_ok(self):
        self.push_branch()
        self.gh(fail_create=1)
        self.write_state(self.partly_merged(), stage="in-progress")
        r = self.run_state("sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "ok\n")
        self.assertIn("FEATURE-PR-FAILED", r.stderr)
        self.assertIn("boom", r.stderr)
        self.assertNotIn("pr", self.state())
        r = self.run_state("sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "ok\n")
        self.assertNotIn("FEATURE-PR-FAILED", r.stderr)
        self.assertEqual(self.state().get("pr"), 42)

    def test_sync_skips_feature_pr_when_env_set(self):
        self.push_branch()
        self.write_state(self.partly_merged(), stage="in-progress")
        r = self.run_state("sync", FLOWY_SYNC_NO_FEATURE_PR="1")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.calls(), [])
        r = self.run_state("sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.calls("create")), 1)

    def test_sync_makes_no_gh_call_when_current(self):
        self.push_branch()
        self.write_state(pr=7, pr_issues="10,11,12")
        r = self.run_state("sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.calls(), [])
        # a reused merged PR records pr_issues, so the next sync has nothing to do
        self.gh(view={"7": "MERGED"}, head=self.head_sha())
        self.write_state(pr=7)
        r = self.run_state("sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.state().get("pr_issues"), "10,11,12")
        (self.fake / "gh.log").unlink()
        r = self.run_state("sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.calls(), [])

    def test_sync_turns_ready_pr_back_into_draft(self):
        self.push_branch()
        self.gh(view={"7": "OPEN"}, draft=False)
        self.write_state(self.partly_merged(), stage="in-progress", pr=7, pr_issues="10,11,12,13")
        r = self.run_state("sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        [ready] = self.calls("ready")
        self.assertIn("--undo", ready)
        self.assertNotIn("pr_issues", self.state())

    def test_sync_readies_recorded_draft_when_all_merged(self):
        self.push_branch()
        self.gh(view={"7": "OPEN"})
        self.write_state(pr=7)
        r = self.run_state("sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.calls("edit")), 1)
        [ready] = self.calls("ready")
        self.assertNotIn("--undo", ready)
        self.assertEqual(self.state().get("pr_issues"), "10,11,12")

    def assert_release_refused(self, message):
        before = (self.fdir / "state.json").read_bytes()
        r = self.run_state("release")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn(message, r.stdout + r.stderr)
        self.assertEqual((self.fdir / "state.json").read_bytes(), before)

    def assert_released(self):
        r = self.run_state("release")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.state()["stage"], "released")

    def test_release_refused_with_unmerged_task_and_open_pr(self):
        self.push_branch()
        self.gh(view={"7": "OPEN"})
        self.write_state(self.partly_merged(), stage="in-progress", pr=7)
        self.assert_release_refused("feature PR #7 is OPEN")

    def test_release_refused_when_branch_ahead_of_merged_pr(self):
        old = self.head_sha()
        self.git(self.repo, "-c", "user.name=t", "-c", "user.email=t@e.x", "commit", "-q", "--allow-empty", "-m", "l")
        self.push_branch()
        self.gh(view={"7": "MERGED"}, head=old)
        self.write_state(pr=7)
        self.assert_release_refused("epic/f")

    def test_release_refused_when_ls_remote_fails(self):
        self.gh(view={"7": "MERGED"}, head=self.head_sha())
        self.write_state(pr=7)
        self.git(self.repo, "remote", "set-url", "origin", str(self.root / "gone.git"))
        self.assert_release_refused("ls-remote")

    def test_release_with_branch_at_merged_head(self):
        self.push_branch()
        self.gh(view={"7": "MERGED"}, head=self.head_sha())
        self.write_state(pr=7)
        self.assert_released()

    def test_release_with_branch_deleted(self):
        self.gh(view={"7": "MERGED"}, head=self.head_sha())
        self.write_state(pr=7)
        self.assert_released()


class InitOriginTests(unittest.TestCase):
    # reuse StateTest's helpers without inheriting (and rerunning) its tests
    setUp = StateTest.setUp
    st = StateTest.st
    state = StateTest.state
    init = StateTest.init

    def test_origin_persisted(self):
        r = self.st("init", "--title", "Demo", "--origin", "automation")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["origin"], "automation")

    def test_unknown_origin_rejected(self):
        r = self.st("init", "--title", "Demo", "--origin", "Automation")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.dir / "state.json").exists())
        self.init()
        before = self.state()
        r = self.st("init", "--origin", "bogus")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.state(), before)
        self.assertNotIn("origin", self.state())

    def test_origin_rejected_on_existing_manual_state(self):
        self.init()
        before = self.state()
        r = self.st("init", "--origin", "automation")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.state(), before)
        self.assertNotIn("origin", self.state())

    def test_origin_malformed_args_rejected(self):
        r = self.st("init", "--title", "Demo", "--origin")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.dir / "state.json").exists())
        r = self.st("init", "--origin", "bogus", "--origin", "automation")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.dir / "state.json").exists())
        r = self.st("init", "--origin", "automation", "--origin", "automation")
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse((self.dir / "state.json").exists())

    def test_origin_kept_on_resume_init(self):
        r = self.st("init", "--title", "Demo", "--origin", "automation")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.st("init", "--budget", "5")
        self.assertEqual(r.returncode, 0, r.stderr)
        st = self.state()
        self.assertEqual(st["origin"], "automation")
        self.assertEqual(st["budget_usd"], 5.0)


if __name__ == "__main__":
    unittest.main()
