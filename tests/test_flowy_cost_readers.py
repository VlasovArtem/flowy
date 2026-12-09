import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tests.helpers import BIN, ROOT, git_repo, run_env, stub_bin, write

sys.path.insert(0, str(BIN))
import flowy_cost_readers as fcr  # noqa: E402

T0 = 1_800_000_000


def sha(text):
    return hashlib.sha256(text.encode()).hexdigest()


def entry(spawn, cwd, started=T0, brief_sha256=None, **extra):
    e = {"spawn": spawn, "name": spawn, "step": "review", "role": "reviewer", "provider": "codex",
         "model": "gpt", "started": started}
    if cwd is not None:
        e["cwd"] = str(cwd)
    if brief_sha256 is not None:
        e["brief_sha256"] = brief_sha256
    e.update(extra)
    return e


def log(cwd, start=T0 + 5, first_user_sha=None, path="/x/rollout.jsonl"):
    return {"cwd": str(cwd), "start": start, "first_user_sha": first_user_sha, "path": path}


def spawns_of(*entries):
    return {e["spawn"]: (Path("/t"), e) for e in entries}


class MatcherTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = Path(self.tmp.name).resolve() / "repo"
        self.cwd.mkdir()

    def tearDown(self):
        self.tmp.cleanup()

    def test_match_unique_by_brief_hash(self):
        sp = spawns_of(entry("a-1", self.cwd, brief_sha256=sha("one")), entry("b-1", self.cwd, brief_sha256=sha("two")))
        self.assertEqual(fcr.match(log(self.cwd, first_user_sha=sha("two")), sp), ("b-1", None))

    def test_match_cwd_fallback_unique(self):
        link = Path(self.tmp.name) / "link"
        link.symlink_to(self.cwd)
        sp = spawns_of(entry("a-1", self.cwd))
        self.assertEqual(fcr.match(log(link, start=T0 + 30), sp), ("a-1", None))

    def test_ambiguous_two_spawns_same_cwd(self):
        sp = spawns_of(entry("a-1", self.cwd), entry("b-1", self.cwd))
        self.assertEqual(fcr.match(log(self.cwd, first_user_sha=sha("none")), sp), (None, "ambiguous match"))
        matches, reasons = fcr.match_all([log(self.cwd)], sp)
        self.assertEqual(matches, {})
        self.assertEqual(reasons, {"a-1": "ambiguous match", "b-1": "ambiguous match"})

    def test_ambiguous_across_tasks(self):
        feats = Path(self.tmp.name) / "features" / "f"
        for t, name in (("1", "a-1"), ("2", "b-1")):
            write(feats, f"tasks/{t}/.run/sessions.jsonl", json.dumps(entry(name, self.cwd)) + "\n")
        sp = fcr.ledger(feats.parent)
        self.assertEqual(set(sp), {"a-1", "b-1"})
        _, reasons = fcr.match_all([log(self.cwd)], sp)
        self.assertEqual(reasons, {"a-1": "ambiguous match", "b-1": "ambiguous match"})
        # rendering one task dir resolves the same workspace-wide ledger
        root = fcr.features_root(feats / "tasks" / "1")
        self.assertEqual(Path(root).resolve(), feats.parent.resolve())
        self.assertEqual(set(fcr.ledger(root)), {"a-1", "b-1"})

    def test_no_matching_log(self):
        matches, reasons = fcr.match_all([], spawns_of(entry("a-1", self.cwd)))
        self.assertEqual((matches, reasons), ({}, {"a-1": "no matching log"}))

    def test_old_record_without_cwd(self):
        sp = spawns_of(entry("a-1", None))
        self.assertEqual(fcr.match(log(self.cwd), sp)[0], None)
        matches, reasons = fcr.match_all([log(self.cwd)], sp)
        self.assertEqual((matches, reasons), ({}, {"a-1": "no cwd recorded"}))

    def test_unparsable_timestamp_never_matches(self):
        sp = spawns_of(entry("a-1", self.cwd))
        for bad in ("garbage", None, ""):
            self.assertIsNone(fcr.match(log(self.cwd, start=bad), sp)[0])

    def test_outside_window(self):
        sp = spawns_of(entry("a-1", self.cwd))
        self.assertIsNone(fcr.match(log(self.cwd, start=T0 + 121), sp)[0])
        self.assertIsNone(fcr.match(log(self.cwd, start=T0 - 1), sp)[0])
        self.assertEqual(fcr.match(log(self.cwd, start=T0 + 120), sp)[0], "a-1")

    def test_ambiguous_one_spawn_two_logs(self):
        sp = spawns_of(entry("a-1", self.cwd))
        logs = [log(self.cwd, path="/x/1.jsonl"), log(self.cwd, start=T0 + 9, path="/x/2.jsonl")]
        matches, reasons = fcr.match_all(logs, sp)
        self.assertEqual(matches, {})
        self.assertEqual(reasons, {"a-1": "ambiguous match"})


class SnapshotTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        for p in self.root.rglob("cost"):
            os.chmod(p, 0o755)
        self.tmp.cleanup()

    def test_write_failed_exit_zero(self):
        task = self.root / "tasks" / "1"
        (task / "cost").mkdir(parents=True)
        os.chmod(task / "cost", 0o555)
        if os.access(task / "cost", os.W_OK):
            self.skipTest("directory permissions are not enforced")
        self.assertEqual(fcr.write_snapshot(task, "a-1", {"models": {}}), "write failed")

    def test_snapshot_lands_in_task_cost_dir(self):
        cwd = self.root / "repo"
        cwd.mkdir()
        write(self.root, "f/tasks/2/.run/sessions.jsonl", json.dumps(entry("a-1", cwd)) + "\n")
        task_dir, _ = fcr.ledger(self.root / "f")["a-1"]
        self.assertIsNone(fcr.write_snapshot(task_dir, "a-1", {"session_id": "other", "models": {}}))
        p = self.root / "f/tasks/2/cost/a-1.json"
        self.assertEqual(json.loads(p.read_text())["spawn"], "a-1")
        self.assertEqual(json.loads(p.read_text())["session_id"], "a-1")
        self.assertEqual([q.name for q in p.parent.iterdir()], ["a-1.json"])

    def test_load_snapshots_skips_unreadable(self):
        write(self.root, "tasks/1/cost/ok.json", json.dumps({"session_id": "ok", "step": "s", "models": {}}))
        write(self.root, "tasks/1/cost/bad.json", "{garbage")
        write(self.root, "tasks/1/cost/partial.json", json.dumps({"session_id": "p"}))
        self.assertEqual([s["session_id"] for s in fcr.load_snapshots(self.root)], ["ok"])


class SyncProviderTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.cwd = self.root / "repo"
        self.cwd.mkdir()
        write(self.root, "f/tasks/1/.run/sessions.jsonl", json.dumps(entry("a-1", self.cwd)) + "\n")
        self.src = write(self.root, "rollout.jsonl", "x")
        self.calls = 0
        self.partial = True

    def tearDown(self):
        self.tmp.cleanup()

    def logs_fn(self):
        st = self.src.stat()
        return [{**log(self.cwd, path=str(self.src)), "size": st.st_size, "mtime": st.st_mtime}]

    def parse_fn(self, lg):
        self.calls += 1
        return {"models": {"gpt": {"input": 1, "output": 1, "cache_read": 0, "cache_write_5m": 0,
                                    "cache_write_1h": 0, "usd": 0.5}}, "partial": self.partial}

    def sync(self):
        return fcr.sync_provider(self.root / "f", "codex", self.logs_fn, self.parse_fn)

    def snapshot(self):
        return json.loads((self.root / "f/tasks/1/cost/a-1.json").read_text())

    def test_sync_provider_cache_and_partial(self):
        self.sync()
        s = self.snapshot()
        self.assertTrue(s["partial"])
        self.assertEqual((s["spawn"], s["session_id"], s["provider"], s["role"], s["step"]),
                         ("a-1", "a-1", "codex", "reviewer", "review"))
        self.assertEqual(self.calls, 1)
        # unchanged source: not re-parsed
        self.sync()
        self.assertEqual(self.calls, 1)
        # grown source, now final: replaces the partial
        self.src.write_text("xxxx")
        self.partial = False
        self.sync()
        self.assertEqual(self.calls, 2)
        self.assertFalse(self.snapshot().get("partial"))
        # unchanged again
        self.sync()
        self.assertEqual(self.calls, 2)
        # a partial parse of a not-grown (touched) source never replaces the final
        os.utime(self.src, (T0, T0))
        self.partial = True
        self.sync()
        self.assertFalse(self.snapshot().get("partial"))
        # a grown source supersedes the final
        self.src.write_text("xxxxxxxx")
        self.sync()
        self.assertTrue(self.snapshot()["partial"])

    def test_sync_provider_unreadable_log(self):
        for bad in (lambda lg: None, self.boom):
            self.parse_fn = bad
            res = self.sync()
            self.assertFalse((self.root / "f/tasks/1/cost/a-1.json").exists())
            self.assertEqual(res["reasons"]["a-1"], "unreadable log: no usage found")
            self.assertEqual(res["written"], [])

    def boom(self, lg):
        raise ValueError("bad")

    def test_sync_provider_no_snapshot_when_ambiguous(self):
        write(self.root, "f/tasks/2/.run/sessions.jsonl", json.dumps(entry("b-1", self.cwd)) + "\n")
        res = self.sync()
        self.assertFalse((self.root / "f/tasks/1/cost/a-1.json").exists())
        self.assertEqual(res["reasons"]["a-1"], "ambiguous match")
        self.assertEqual(self.calls, 0)


class SpawnLedgerKeysTest(unittest.TestCase):
    def run_spawn(self, *args):
        repo = git_repo()
        self.addCleanup(repo.cleanup)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        stubs = stub_bin(Path(tmp.name) / "bin", ["agtermctl"])
        (stubs / "agtermctl").write_text('#!/bin/sh\necho \'{"result":{"id":"sess-1"}}\'\n')
        task = Path(repo.name) / "task"
        task.mkdir()
        env = {**os.environ, "PATH": f"{stubs}:{os.environ['PATH']}", "AGTERM_ENABLED": "1",
               "AGTERM_SESSION_ID": "top-1", "FLOWY_TASK_DIR": str(task)}
        env.pop("FLOWY_RUNTIME", None)
        env.pop("CODEX_HOME", None)
        code, out, err = run_env("flowy-spawn", *args, cwd=repo.name, env=env)
        self.assertEqual(code, 0, err)
        lines = (task / ".run" / "sessions.jsonl").read_text().splitlines()
        return json.loads(lines[-1]), Path(repo.name).resolve(), task

    def test_spawn_ledger_keys(self):
        e, repo, task = self.run_spawn("--name", "x", "--step", "validate", "--exec", "true")
        self.assertEqual(e["cwd"], str(repo))
        self.assertEqual(e["brief_sha256"], "")
        self.assertEqual(e["log_root"], "")
        self.assertEqual(e["provider"], "exec")
        brief = task / "brief.md"
        brief.write_text("do the thing\n")
        e, repo, _ = self.run_spawn("--name", "y", "--step", "implement", "--model", "claude-sonnet-5-5",
                                    "--brief", str(brief))
        self.assertEqual(e["brief_sha256"], hashlib.sha256(b"do the thing").hexdigest())
        self.assertEqual(e["cwd"], str(repo))
        self.assertEqual(e["log_root"], "")

    def test_empty_or_missing_brief_has_empty_hash(self):
        repo = git_repo()
        self.addCleanup(repo.cleanup)
        empty = Path(repo.name) / "empty.md"
        empty.write_text("")
        e, _, _ = self.run_spawn("--name", "z", "--step", "implement", "--model", "claude-sonnet-5-5",
                                 "--brief", str(empty))
        self.assertEqual(e["brief_sha256"], "")
        e, _, _ = self.run_spawn("--name", "m", "--step", "implement", "--model", "claude-sonnet-5-5",
                                 "--brief", str(Path(repo.name) / "nope.md"))
        self.assertEqual(e["brief_sha256"], "")
        # log_root for codex/agy needs a workspace flowy.yaml role lookup; covered by the reader tests instead


if __name__ == "__main__":
    unittest.main()
