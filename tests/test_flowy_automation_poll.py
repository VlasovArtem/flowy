"""Tests for `flowy automation poll`: listing, launching, bookkeeping, locking and errors.
`gh` and `flowy-spawn` are fakes on PATH; no network, no real session."""
import fcntl
import json
import os
import pathlib
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from tests.helpers import BIN, copy_tree, write_exec

HAS_YQ = shutil.which("yq") is not None
SYSTEM_PATH = "/usr/bin:/bin"

LOADER = (
    "import importlib.util, sys\n"
    "from importlib.machinery import SourceFileLoader\n"
    "l = SourceFileLoader('flowy_automation', sys.argv[1])\n"
    "s = importlib.util.spec_from_loader('flowy_automation', l)\n"
    "m = importlib.util.module_from_spec(s)\n"
    "l.exec_module(m)\n"
)

FAKE_GH = r"""#!/bin/bash
# fixture: $FAKE_GH_FIXTURE = JSON list of pages; prints each page as its own JSON array (like gh --paginate)
echo "$*" >> "$FAKE_GH_LOG"
[[ -n ${FAKE_GH_FAIL:-} ]] && { echo "gh: boom" >&2; exit 1; }
python3 -I -c 'import json,sys
for page in json.load(open(sys.argv[1])): print(json.dumps(page))' "$FAKE_GH_FIXTURE"
"""

FAKE_SPAWN = r"""#!/bin/bash
# logs: args | FLOWY_WS | FLOWY_TASK_DIR | cwd | pid | FLOWY_AUTOMATION_RUN. FAKE_SPAWN_FAIL="gh-2 gh-5": those names exit 1 without a session.
name=; prev=
for a in "$@"; do [[ $prev == --name ]] && name=$a; prev=$a; done
echo "$* | ws=${FLOWY_WS:-} | dir=${FLOWY_TASK_DIR:-} | cwd=$PWD | run=${FLOWY_AUTOMATION_RUN:-} | pid=$$" >> "$FAKE_SPAWN_LOG"
for f in ${FAKE_SPAWN_FAIL:-}; do [[ $f == "$name" ]] && { echo "spawn failed" >&2; exit 1; }; done
mkdir -p "$FLOWY_TASK_DIR/.run"
echo "sess-$name" > "$FLOWY_TASK_DIR/.run/coordinator.session"
[[ -n ${FAKE_SPAWN_SLEEP:-} ]] && exec sleep 60
exit 0
"""


def issue(n, created="2026-01-01T00:00:00Z", pr=False):
    d = {"number": n, "title": f"t{n}", "created_at": created, "state": "open"}
    if pr:
        d["pull_request"] = {"url": "x"}
    return d


class Base(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.base = pathlib.Path(self._tmp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        self.fh = self.base / "flowy"
        copy_tree(BIN, self.fh / "bin")
        self.ws_dir = self.fh / "workspaces" / "demo"
        self.ws_dir.mkdir(parents=True)
        self.auto_dir = self.ws_dir / "automation"
        self.runs_dir = self.auto_dir / "runs"
        self.script = self.fh / "bin" / "flowy-automation"
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.outside = self.base / "outside"
        self.outside.mkdir()
        self.stubs = self.base / "stubs"
        self.stubs.mkdir()
        for tool in ("yq", "python3", "git"):
            found = shutil.which(tool)
            if found:
                (self.stubs / tool).symlink_to(found)
        self.gh_log = self.base / "gh.log"
        self.spawn_log = self.base / "spawn.log"
        self.fixture = self.base / "fixture.json"
        self.fake("gh", FAKE_GH)
        self.fake("flowy-spawn", FAKE_SPAWN)
        self.set_pages([[]])
        self.env = {
            "PATH": f"{self.stubs}:{SYSTEM_PATH}",
            "HOME": str(self.home),
            "FAKE_GH_LOG": str(self.gh_log),
            "FAKE_GH_FIXTURE": str(self.fixture),
            "FAKE_SPAWN_LOG": str(self.spawn_log),
        }
        self.addCleanup(self.kill_spawned)

    def fake(self, name, text):
        p = self.stubs / name
        write_exec(p, text)

    def set_pages(self, pages):
        self.fixture.write_text(json.dumps(pages))

    def write_yaml(self, automation="  enabled: true\n  label: auto\n  max_concurrent: 5\n"):
        (self.ws_dir / "flowy.yaml").write_text(
            f"repo: {self.repo}\ngithub:\n  repo: o/r\nautomation:\n{automation}"
        )

    def poll(self, **env):
        e = dict(self.env)
        e.update(env)
        return subprocess.run(
            [str(self.script), "--workspace", "demo", "poll"],
            cwd=self.outside, env=e, capture_output=True, text=True, timeout=120,
        )

    def spawn_calls(self):
        return self.spawn_log.read_text().splitlines() if self.spawn_log.exists() else []

    def runs_json(self):
        path = self.auto_dir / "runs.json"
        return json.loads(path.read_text()) if path.exists() else {}

    def kill_spawned(self):
        for line in self.spawn_calls():
            pid = line.rsplit("pid=", 1)[-1]
            try:
                os.kill(int(pid), signal.SIGKILL)
            except (ValueError, OSError):
                pass


@unittest.skipUnless(HAS_YQ, "yq is required")
class ListTests(Base):
    def _numbers(self, pages):
        self.set_pages(pages)
        code = (
            LOADER
            + "import json\n"
            + "print(json.dumps([i['number'] for i in m.list_issues('auto', 'o/r')]))\n"
        )
        r = subprocess.run(
            [sys.executable, "-I", "-c", code, str(self.script)],
            env=self.env, capture_output=True, text=True, timeout=60,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)

    def test_order_paging_and_prs(self):
        page1 = [issue(1000 + i, created=f"2026-01-02T00:00:{i % 60:02d}Z") for i in range(100)]
        page1[5] = issue(7, created="2026-01-01T00:00:00Z")
        page2 = [
            issue(30, created="2026-01-03T00:00:00Z"),
            issue(20, created="2026-01-03T00:00:00Z"),  # tie with 30: lower number first
            issue(99, created="2026-01-01T12:00:00Z", pr=True),
        ]
        nums = self._numbers([page1, page2])
        self.assertEqual(len(nums), 102)
        self.assertNotIn(99, nums)
        self.assertEqual(nums[0], 7)
        self.assertLess(nums.index(20), nums.index(30))
        self.assertEqual(nums[-2:], [20, 30])
        calls = self.gh_log.read_text()
        self.assertIn("repos/o/r/issues", calls)
        self.assertIn("--paginate", calls)
        self.assertIn("labels=auto", calls)

    def test_pull_requests_skipped(self):
        self.write_yaml()
        self.set_pages([[issue(1), issue(2, pr=True), issue(3)]])
        r = self.poll()
        self.assertEqual(r.returncode, 0, r.stderr)
        names = [c.split("--name ")[1].split()[0] for c in self.spawn_calls()]
        self.assertEqual(names, ["gh-1", "gh-3"])
        self.assertFalse((self.runs_dir / "2").exists())

    def test_disabled_noop(self):
        self.write_yaml("  enabled: false\n  label: auto\n")
        self.set_pages([[issue(1)]])
        r = self.poll()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.gh_log.exists())
        self.assertEqual(self.spawn_calls(), [])


@unittest.skipUnless(HAS_YQ, "yq is required")
class PollTest(Base):
    def test_spawn_sets_automation_run(self):
        self.write_yaml()
        self.set_pages([[issue(7)]])
        r = self.poll(FAKE_SPAWN_SLEEP="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        calls = self.spawn_calls()
        self.assertEqual(len(calls), 1)
        run_dir = (self.runs_dir / "7").resolve()
        self.assertIn(f"run={run_dir} |", calls[0])


@unittest.skipUnless(HAS_YQ, "yq is required")
class StartTests(Base):
    def test_starts_and_records(self):
        self.write_yaml()
        self.set_pages([[issue(7)]])
        r = self.poll(FAKE_SPAWN_SLEEP="1")
        self.assertEqual(r.returncode, 0, r.stderr)
        run_dir = self.runs_dir / "7"
        self.assertTrue((run_dir / "brief.md").exists())
        self.assertTrue((run_dir / "run.json").exists())
        brief = (run_dir / "brief.md").read_text()
        self.assertIn("/flowy-feature 7 --automation", brief)
        calls = self.spawn_calls()
        self.assertEqual(len(calls), 1)
        call = calls[0]
        self.assertIn("--headless", call)
        self.assertIn("--name gh-7", call)
        self.assertIn("--role coordinator", call)
        self.assertIn("--step orchestrator", call)
        self.assertIn("--profile coordinator", call)
        self.assertIn(f"--cwd {self.repo.resolve()}", call)
        self.assertIn("ws=demo", call)
        self.assertIn(f"dir={run_dir.resolve()}", call)
        self.assertIn(f"cwd={self.repo.resolve()}", call)
        pid = int(call.rsplit("pid=", 1)[-1])
        run = json.loads((run_dir / "run.json").read_text())
        self.assertEqual((run["issue"], run["pid"], run["session"]), (7, pid, "sess-gh-7"))
        self.assertIn("7", self.runs_json())
        entry = self.runs_json()["7"]
        self.assertEqual(entry["issue"], 7)
        self.assertEqual(entry["pid"], pid)
        self.assertEqual(entry["session"], "sess-gh-7")
        self.assertEqual(entry["dir"], str(run_dir.resolve()))
        self.assertIsInstance(entry["started"], (int, float))

    def test_launch_does_not_block_poll(self):
        self.write_yaml()
        self.set_pages([[issue(7)]])
        t0 = time.monotonic()
        r = self.poll(FAKE_SPAWN_SLEEP="1")  # spawn stays alive 60s after writing the session
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertLess(time.monotonic() - t0, 15)

    def test_repo_tilde_expanded(self):
        (self.home / "r").mkdir()
        (self.ws_dir / "flowy.yaml").write_text(
            "repo: ~/r\ngithub:\n  repo: o/r\nautomation:\n  enabled: true\n  label: auto\n"
        )
        self.set_pages([[issue(7)]])
        r = self.poll()
        self.assertEqual(r.returncode, 0, r.stderr)
        call = self.spawn_calls()[0]
        self.assertIn(f"--cwd {(self.home / 'r').resolve()}", call)
        self.assertIn(f"cwd={(self.home / 'r').resolve()}", call)

    def test_second_poll_idempotent(self):
        self.write_yaml()
        self.set_pages([[issue(7)]])
        self.assertEqual(self.poll().returncode, 0)
        self.assertEqual(self.poll().returncode, 0)
        self.assertEqual(len(self.spawn_calls()), 1)
        self.assertEqual(list(self.runs_json()), ["7"])

    def test_launch_failure_not_recorded(self):
        self.write_yaml()
        self.set_pages([[issue(2)]])
        r = self.poll(FAKE_SPAWN_FAIL="gh-2")
        self.assertEqual(r.returncode, 1)
        runs = self.auto_dir / "runs.json"
        self.assertTrue(not runs.exists() or "2" not in json.loads(runs.read_text()))
        self.assertFalse((self.runs_dir / "2" / "run.json").exists())
        r = self.poll()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.spawn_calls()), 2)
        self.assertIn("2", self.runs_json())

    def test_adopts_orphan_run_json(self):
        self.write_yaml()
        self.set_pages([[issue(4)]])
        run_dir = self.runs_dir / "4"
        run_dir.mkdir(parents=True)
        orphan = {"issue": 4, "pid": 424242, "session": "sess-old", "started": 1700000000, "dir": str(run_dir)}
        (run_dir / "run.json").write_text(json.dumps(orphan))
        r = self.poll()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.spawn_calls(), [])
        self.assertEqual(self.runs_json().get("4"), orphan)


@unittest.skipUnless(HAS_YQ, "yq is required")
class LockTests(Base):
    def test_second_poll_exits_zero(self):
        self.write_yaml()
        self.set_pages([[issue(1)]])
        self.auto_dir.mkdir(parents=True)
        with open(self.auto_dir / "poll.lock", "w") as held:
            fcntl.flock(held, fcntl.LOCK_EX)
            r = self.poll()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.gh_log.exists())
        self.assertEqual(self.spawn_calls(), [])
        self.assertFalse((self.auto_dir / "runs.json").exists())

    def test_lock_released_after_poll(self):
        self.write_yaml()
        self.set_pages([[issue(1)]])
        self.assertEqual(self.poll(FAKE_SPAWN_SLEEP="1").returncode, 0)
        self.auto_dir.mkdir(parents=True, exist_ok=True)
        with open(self.auto_dir / "poll.lock", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)  # raises if the detached child holds it


@unittest.skipUnless(HAS_YQ, "yq is required")
class LimitTests(Base):
    def test_max_concurrent_and_closed_issue(self):
        self.write_yaml("  enabled: true\n  label: auto\n  max_concurrent: 1\n")
        alive = subprocess.Popen(["sleep", "60"])
        self.addCleanup(alive.wait)
        self.addCleanup(alive.kill)
        self.auto_dir.mkdir(parents=True)
        closed = {"issue": 3, "pid": 999999, "session": "s3", "started": 1, "dir": str(self.runs_dir / "3")}
        running = {"issue": 1, "pid": alive.pid, "session": "s1", "started": int(time.time()), "dir": str(self.runs_dir / "1")}
        (self.auto_dir / "runs.json").write_text(json.dumps({"1": running, "3": closed}))
        self.set_pages([[issue(1), issue(2, created="2026-01-02T00:00:00Z")]])  # 3 is closed: not listed
        r = self.poll()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.spawn_calls(), [])
        self.assertEqual(self.runs_json(), {"1": running, "3": closed})


@unittest.skipUnless(HAS_YQ, "yq is required")
class DeadEntryTests(Base):
    def test_dead_pid_entry_does_not_use_slot(self):
        self.write_yaml("  enabled: true\n  label: auto\n  max_concurrent: 1\n")
        self.auto_dir.mkdir(parents=True)
        dead = {"issue": 3, "pid": 999999, "session": "s3", "started": 1, "dir": str(self.runs_dir / "3")}
        (self.auto_dir / "runs.json").write_text(json.dumps({"3": dead}))
        self.set_pages([[issue(5)]])
        r = self.poll()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.spawn_calls()), 1)
        self.assertEqual(sorted(self.runs_json()), ["3", "5"])


@unittest.skipUnless(HAS_YQ, "yq is required")
class ErrorTests(Base):
    def test_continues_after_failure_exits_nonzero(self):
        self.write_yaml()
        self.set_pages([[issue(1), issue(2, created="2026-01-02T00:00:00Z"), issue(3, created="2026-01-03T00:00:00Z")]])
        r = self.poll(FAKE_SPAWN_FAIL="gh-2")
        self.assertEqual(r.returncode, 1)
        self.assertIn("2", r.stderr)
        runs = self.runs_json()
        self.assertEqual(sorted(runs), ["1", "3"])
        self.assertEqual(len(self.spawn_calls()), 3)

    def test_gh_failure_exits_nonzero(self):
        self.write_yaml()
        r = self.poll(FAKE_GH_FAIL="1")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.spawn_calls(), [])

    def test_invalid_config_before_gh(self):
        self.write_yaml("  enabled: true\n  label: ''\n")
        r = self.poll()
        self.assertEqual(r.returncode, 2)
        self.assertIn("label", r.stderr)
        self.assertFalse(self.gh_log.exists())


if __name__ == "__main__":
    unittest.main()
