"""bin/flowy-state: stages, phase command, state.md regeneration, lock timeout (run as a subprocess)."""
import fcntl
import json
import os
import pathlib
import subprocess
import tempfile
import unittest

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
        r = self.st("task", "1", "stage=released")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.dir / "state.md").read_text(), LEGACY_MD)
        self.assertTrue(r.stderr.strip(), "expected a warning on stderr")
        self.assertEqual(self.state()["tasks"]["1"]["stage"], "released")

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


if __name__ == "__main__":
    unittest.main()
