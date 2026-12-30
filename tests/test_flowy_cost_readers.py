import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import tracemalloc
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

from tests.helpers import BIN, ROOT, git_repo, run_env, write, write_exec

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
        stubs = Path(tmp.name) / "bin"
        write_exec(stubs / "agtermctl", '#!/bin/sh\necho \'{"result":{"id":"sess-1"}}\'\n')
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


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def rec(ts, kind, payload):
    return json.dumps({"timestamp": iso(ts), "type": kind, "payload": payload}, separators=(",", ":"))


def token_count(ts, input=1000, cached=400, cache_write=0, output=50, reasoning=0, flag=True, plan="plus"):
    info = {"total_token_usage": {"input_tokens": input, "cached_input_tokens": cached,
                                  "cache_write_input_tokens": cache_write, "output_tokens": output,
                                  "reasoning_output_tokens": reasoning}}
    if flag is not None:
        info["last_usage_includes_reasoning"] = flag
    limits = {} if plan == "missing" else {"plan_type": plan}
    return rec(ts, "event_msg", {"type": "token_count", "info": info, "rate_limits": limits})


def complete(ts):
    return rec(ts, "event_msg", {"type": "task_complete", "turn_id": "t"})


def rollout(cwd, prompt="do the thing", start=T0 + 5, model="gpt-6.2-sol", events=None, done=True):
    """Rollout lines in the real record shapes; `events` are the token_count lines."""
    def user(text):
        return rec(start + 1, "response_item", {"type": "message", "role": "user",
                                               "content": [{"type": "input_text", "text": text}]})
    lines = [rec(start, "session_meta", {"id": "sid", "cwd": str(cwd), "timestamp": iso(start)}),
             user("<environment_context>\n  <cwd>x</cwd>\n</environment_context>"),
             user(prompt),
             rec(start + 1, "event_msg", {"type": "item_completed",
                                          "item": {"type": "UserMessage", "content": [{"type": "text", "text": prompt}]}}),
             rec(start + 2, "turn_context", {"cwd": str(cwd), "model": model})]
    lines += [token_count(start + 10)] if events is None else events
    if done:
        lines.append(complete(start + 20))
    return "\n".join(lines) + "\n"


def put_rollout(home, text, start=T0 + 5, name="a"):
    day = time.strftime("%Y/%m/%d", time.localtime(start))
    return write(home, f"sessions/{day}/rollout-{day.replace('/', '-')}T00-00-00-{name}.jsonl", text)


class SplitCostTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def transcript(self, name, rows):
        lines = [json.dumps({"timestamp": ts, "requestId": rid,
                             "message": {"id": mid, "model": "claude-sonnet-5-5", "usage": {"output_tokens": out}}})
                 for ts, rid, mid, out in rows]
        path = self.dir / name
        path.write_text("\n".join(lines) + "\n")
        return path

    def epoch(self, ts):
        return datetime.fromisoformat(ts).replace(tzinfo=timezone.utc).timestamp()

    def test_split_and_streamed_chunks_count_once(self):
        t = self.transcript("a.jsonl", [("2026-12-20T09:00:00.000Z", "r1", "m1", 1000),
                                        ("2026-12-20T09:00:01.000Z", "r1", "m1", 1000),
                                        ("2026-12-20T11:00:00.000Z", "r2", "m2", 3000)])
        before, after = fcr.split_cost([t], self.epoch("2026-12-20T10:00:00"))
        self.assertAlmostEqual(after, 3 * before)

    def test_none_without_priced_request_or_timestamp(self):
        empty = self.dir / "e.jsonl"
        empty.write_text("{}\n")
        self.assertIsNone(fcr.split_cost([empty], 0))
        self.assertIsNone(fcr.split_cost([self.dir / "missing.jsonl"], 0))
        unpriced = self.dir / "u.jsonl"
        unpriced.write_text(json.dumps({"timestamp": "2026-12-20T09:00:00.000Z", "requestId": "r", "message": {
            "id": "m", "model": "no-such-model", "usage": {"output_tokens": 10}}}) + "\n")
        self.assertIsNone(fcr.split_cost([unpriced], self.epoch("2026-12-20T10:00:00")))

    def test_skip_and_until_restrict_the_interval(self):
        t = self.transcript("a.jsonl", [("2026-12-20T08:00:00.000Z", "r0", "m0", 5000),
                                        ("2026-12-20T09:00:00.000Z", "r1", "m1", 1000),
                                        ("2026-12-20T11:00:00.000Z", "r2", "m2", 1000),
                                        ("2026-12-20T13:00:00.000Z", "r3", "m3", 9000)])
        before, after = fcr.split_cost([t], self.epoch("2026-12-20T10:00:00"), skip=1,
                                       until=self.epoch("2026-12-20T12:00:00"))
        self.assertAlmostEqual(before, after)


class CodexCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.cwd = self.base / "repo"
        self.cwd.mkdir()
        self.root = self.base / "features"
        self.task = self.root / "f/tasks/1"
        self.codex = self.base / "codex"
        env = mock.patch.dict(os.environ, {"CODEX_HOME": str(self.codex), "HOME": str(self.base / "home")})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("FLOWY_FEATURES", None)

    def spawn(self, *entries):
        write(self.task, ".run/sessions.jsonl", "".join(json.dumps(e) + "\n" for e in entries))

    def sync(self):
        return fcr.READERS["codex"](self.root)

    def snapshot(self, sid="a-1"):
        p = self.task / "cost" / f"{sid}.json"
        self.assertTrue(p.exists(), f"no snapshot written for {sid}")
        return json.loads(p.read_text())

    def tokens(self, sid="a-1"):
        (t,) = self.snapshot(sid)["models"].values()
        return t

    def parse(self, text):
        s = fcr.parse_codex(write(self.base, "r.jsonl", text))
        self.assertIsNotNone(s, "parse_codex found no usage")
        return s

    def render(self):
        r = subprocess.run([str(BIN / "flowy-cost.py"), "render", str(self.task)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        return (self.task / "cost.md").read_text()


class CodexReaderTest(CodexCase):
    def test_codex_reader_snapshot(self):
        self.spawn(entry("a-1", self.cwd, brief_sha256=sha("do the thing")))
        put_rollout(self.codex, rollout(self.cwd))
        md = self.render()
        s = self.snapshot()
        self.assertEqual((s["spawn"], s["session_id"], s["provider"], s["role"], s["step"]),
                         ("a-1", "a-1", "codex", "reviewer", "review"))
        self.assertEqual(list(s["models"]), ["gpt-6.2-sol"])
        t = self.tokens()
        self.assertEqual((t["input"], t["cache_read"], t["cache_write_5m"], t["cache_write_1h"], t["output"]),
                         (600, 400, 0, 0, 50))
        self.assertIn("usd", t)
        self.assertFalse(s["partial"])
        self.assertEqual(s["duration_s"], 20)
        self.assertNotIn("untracked (codex)", md)

    def test_codex_cache_write_mapped(self):
        s = self.parse(rollout(self.cwd, events=[token_count(T0 + 15, cache_write=30)]))
        t = s["models"]["gpt-6.2-sol"]
        self.assertEqual((t["cache_write_5m"], t["cache_write_1h"], t["input"]), (30, 0, 600))

    def test_last_cumulative_event_wins(self):
        null = rec(T0 + 17, "event_msg", {"type": "token_count", "info": None, "rate_limits": {"plan_type": None}})
        s = self.parse(rollout(self.cwd, events=[token_count(T0 + 15), token_count(T0 + 16, input=3000, output=90),
                                                 null]))
        t = s["models"]["gpt-6.2-sol"]
        self.assertEqual((t["input"], t["output"]), (2600, 90))
        self.assertEqual(s["billing"], "subscription")

    def test_codex_model_switch_priced_per_model(self):
        def turn(ts, model):
            return rec(ts, "turn_context", {"cwd": str(self.cwd), "model": model})
        events = [token_count(T0 + 11, input=1000, cached=400, output=50, reasoning=10),
                  turn(T0 + 12, "gpt-6-luna"),
                  token_count(T0 + 13, input=3000, cached=900, cache_write=30, output=90, reasoning=25),
                  token_count(T0 + 14, input=3000, cached=900, cache_write=30, output=90, reasoning=25)]
        s = self.parse(rollout(self.cwd, events=events))
        keys = ("input", "cache_read", "cache_write_5m", "output", "reasoning")
        self.assertEqual({m: tuple(t[k] for k in keys) for m, t in s["models"].items()},
                         {"gpt-6.2-sol": (600, 400, 0, 50, 10), "gpt-6-luna": (1500, 500, 30, 40, 15)})
        for m, t in s["models"].items():
            self.assertAlmostEqual(t["usd"], fcr._usd(m, t))
        self.assertAlmostEqual(s["usd"], sum(t["usd"] for t in s["models"].values()))

    def test_fail_soft_missing_malformed_empty(self):
        self.spawn(entry("a-1", self.cwd, brief_sha256=sha("do the thing")))
        good = rollout(self.cwd)
        cases = {"missing dir": None, "truncated json": good[:40],
                 "no token_count": rollout(self.cwd, events=[])}
        for label, text in cases.items():
            with self.subTest(label):
                if text is not None:
                    put_rollout(self.codex, text)
                md = self.render()
                self.assertFalse((self.task / "cost" / "a-1.json").exists())
                self.assertIn("untracked (codex)", md)
        self.assertIsNone(fcr.parse_codex(self.base / "nope.jsonl"))
        self.assertIsNone(fcr.parse_codex(write(self.base, "r.jsonl", "{garbage\n[1]\nnull\n")))
        # positive control: the same setup with a valid rollout is counted
        put_rollout(self.codex, good)
        md = self.render()
        self.assertEqual(self.tokens()["output"], 50)
        self.assertNotIn("untracked (codex)", md)

    def test_codex_partial(self):
        self.spawn(entry("a-1", self.cwd))
        events = [complete(T0 + 12), token_count(T0 + 15)]
        path = put_rollout(self.codex, rollout(self.cwd, events=events, done=False))
        self.sync()
        self.assertIs(self.snapshot()["partial"], True)
        path.write_text(path.read_text() + complete(T0 + 25) + "\n")
        self.sync()
        self.assertIs(self.snapshot()["partial"], False)
        # a shorter, unfinished log never replaces the final snapshot
        path.write_text(rollout(self.cwd, events=[token_count(T0 + 15, input=500)], done=False))
        self.sync()
        self.assertIs(self.snapshot()["partial"], False)
        self.assertEqual(self.tokens()["input"], 600)

    def test_codex_later_turn_changes_totals(self):
        self.spawn(entry("a-1", self.cwd))
        path = put_rollout(self.codex, rollout(self.cwd))
        self.sync()
        self.assertEqual(self.tokens()["output"], 50)
        path.write_text(path.read_text() + token_count(T0 + 40, input=2000, output=120) + "\n"
                        + complete(T0 + 41) + "\n")
        self.sync()
        self.assertEqual((self.tokens()["input"], self.tokens()["output"]), (1600, 120))

    def test_source_cache_skip(self):
        self.spawn(entry("a-1", self.cwd))
        path = put_rollout(self.codex, rollout(self.cwd))
        with mock.patch.object(fcr, "parse_codex", wraps=fcr.parse_codex) as parser:
            self.sync()
            self.sync()
            self.assertEqual(parser.call_count, 1)
            path.write_text(path.read_text() + complete(T0 + 50) + "\n")
            self.sync()
            self.assertEqual(parser.call_count, 2)

    def test_codex_reasoning_inside_output(self):
        s = self.parse(rollout(self.cwd, events=[token_count(T0 + 15, reasoning=20)]))
        t = s["models"]["gpt-6.2-sol"]
        self.assertEqual((t["reasoning"], t["output"]), (20, 50))
        s = self.parse(rollout(self.cwd, events=[token_count(T0 + 15, reasoning=20, flag=None)]))
        t = s["models"]["gpt-6.2-sol"]
        self.assertNotIn("reasoning", t)
        self.assertNotIn("reasoning", s)
        self.assertEqual(t["output"], 50)

    def test_codex_billing(self):
        for plan, want in (("plus", "subscription"), ("api", "API-equivalent"), (None, "API-equivalent"),
                           ("", "API-equivalent"), ("missing", "API-equivalent")):
            with self.subTest(plan=plan):
                s = self.parse(rollout(self.cwd, events=[token_count(T0 + 15, plan=plan)]))
                self.assertEqual(s["billing"], want)

    def test_codex_ambiguous_parallel(self):
        self.spawn(entry("a-1", self.cwd, brief_sha256=sha("brief one")),
                   entry("b-1", self.cwd, brief_sha256=sha("brief two")))
        put_rollout(self.codex, rollout(self.cwd, prompt="brief one\n"), name="one")
        put_rollout(self.codex, rollout(self.cwd, prompt="brief two", events=[token_count(T0 + 15, output=77)]),
                    name="two")
        self.sync()
        self.assertEqual(self.tokens("a-1")["output"], 50)
        self.assertEqual(self.tokens("b-1")["output"], 77)

    def test_codex_log_root_from_ledger(self):
        account = self.base / "account"
        self.spawn(entry("a-1", self.cwd, log_root=str(account)))
        put_rollout(self.codex, rollout(self.cwd, events=[token_count(T0 + 15, output=11)]), name="default")
        with self.subTest("default as fallback"):
            self.sync()
            self.assertEqual(self.tokens()["output"], 11)
        (self.task / "cost" / "a-1.json").unlink(missing_ok=True)
        put_rollout(account, rollout(self.cwd, events=[token_count(T0 + 15, output=22)]), name="account")
        with self.subTest("log_root first"):
            self.sync()
            self.assertEqual(self.tokens()["output"], 22)

    def test_codex_date_dirs_within_one_day(self):
        for days, name in ((-3, "old"), (-1, "prev"), (0, "same"), (1, "next"), (3, "late")):
            put_rollout(self.codex, rollout(self.cwd), start=T0 + days * 86400, name=name)
        found = sorted(Path(lg["path"]).stem.rsplit("-", 1)[1] for lg in fcr.codex_logs(self.codex, T0))
        self.assertEqual(found, ["next", "prev", "same"])

    def test_large_log(self):
        filler = rec(T0 + 11, "response_item", {"type": "function_call_output", "output": "x" * 2000}) + "\n"
        path = self.base / "big.jsonl"
        with path.open("w") as f:
            f.write(rollout(self.cwd, done=False))
            for _ in range(50 * 1024 * 1024 // len(filler) + 1):
                f.write(filler)
            f.write(token_count(T0 + 30, output=99) + "\n" + complete(T0 + 31) + "\n")
        self.assertGreaterEqual(path.stat().st_size, 50 * 1024 * 1024)
        started = time.monotonic()
        s = fcr.parse_codex(path)
        self.assertLess(time.monotonic() - started, 5)
        self.assertIsNotNone(s, "parse_codex found no usage")
        self.assertEqual(s["models"]["gpt-6.2-sol"]["output"], 99)
        tracemalloc.start()
        try:
            fcr.parse_codex(path)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertLess(peak, 10 * 1024 * 1024)


class CodexPricingTest(CodexCase):
    def test_pricing_has_codex_defaults(self):
        spec = importlib.util.spec_from_file_location("flowy_agents_t", BIN / "flowy_agents.py")
        agents = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(agents)
        pricing = json.loads((ROOT / "pricing.json").read_text())["models"]
        defaults = {m for m in agents.PROVIDER_ROLE_DEFAULTS["codex"].values() if m}
        self.assertTrue(defaults)
        for model in sorted(defaults):
            with self.subTest(model=model):
                t = self.parse(rollout(self.cwd, model=model))["models"][model]
                self.assertIn(model, pricing)
                p = pricing[model]
                for field in ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h"):
                    self.assertIsInstance(p[field], (int, float))
                self.assertRegex(p["_source"], r"\d{4}-\d{2}-\d{2}")
                want = (600 * p["input"] + 400 * p["cache_read"] + 50 * p["output"]) / 1e6
                self.assertAlmostEqual(t["usd"], round(want, 4))

    def test_pricing_has_added_openai_models(self):
        pricing = json.loads((ROOT / "pricing.json").read_text())["models"]
        fields = ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h")
        want = {"gpt-6.3-astra": (8, 40, 0.4, 10, 20), "gpt-6.1-terra": (1, 5, 0.05, 1.25, 2.5),
                "gpt-5.5": (5, 30, 0.5, 0, 0)}
        for model, rates in want.items():
            with self.subTest(model=model):
                self.assertIn(model, pricing)
                self.assertEqual(tuple(pricing[model][f] for f in fields), rates)
                self.assertIn("developers.openai.com/api/docs/pricing, fetched 2026-12-29", pricing[model]["_source"])


# agy transcripts: one record per line, per-record (not cumulative) usage; no cwd key anywhere in them.
def iso(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def agy_rec(t, source, kind, **extra):
    return json.dumps({"step_index": 0, "source": source, "type": kind, "status": "DONE", "created_at": iso(t),
                       **extra})


def user_input(t, brief):
    return agy_rec(t, "USER_EXPLICIT", "USER_INPUT", content=(
        f"<USER_REQUEST>\n{brief}\n</USER_REQUEST>\n<ADDITIONAL_METADATA>\n"
        f"The current local time is: {iso(t)}.\n</ADDITIONAL_METADATA>"))


def system_message(t, brief, sender="aaaa"):
    return agy_rec(t, "SYSTEM", "SYSTEM_MESSAGE", content=(
        "The following is a <SYSTEM_MESSAGE> not actually sent by the user. It is provided by the system as "
        f"important information to pay attention to.\n\n<SYSTEM_MESSAGE>\n[Message] timestamp={iso(t)} "
        f"sender={sender} priority=MESSAGE_PRIORITY_HIGH content={brief}\n</SYSTEM_MESSAGE>"))


def planner(t, model="gemini-4-hydrogen-medium", inp=100, cached=40, out=10, final=False, **extra):
    r = {"model": model, "input_tokens": inp, "cache_read_tokens": cached, "output_tokens": out}
    if final:
        r["content"] = "Done."
    else:
        r["tool_calls"] = [{"name": "run_command", "args": {}}]
    r.update(extra)
    return agy_rec(t, "MODEL", "PLANNER_RESPONSE", **{k: v for k, v in r.items() if v is not None})


def transcript(brief="do the thing", records=None, start=T0 + 5, wrap=user_input):
    records = [planner(start + 5), planner(start + 20, final=True)] if records is None else records
    return "\n".join([wrap(start, brief), *records]) + "\n"


def put_transcript(home, cid, text, *cwds, uris=None):
    """Writes <home>/.gemini/antigravity-cli/{brain/<cid>/...,cache/conversation_metadata.json}."""
    app = Path(home) / ".gemini" / "antigravity-cli"
    path = write(app, f"brain/{cid}/.system_generated/logs/transcript_full.jsonl", text)
    meta = app / "cache" / "conversation_metadata.json"
    data = json.loads(meta.read_text()) if meta.exists() else {"conversations": {}}
    uris = [Path(c).as_uri() for c in cwds] if uris is None else uris
    data["conversations"][cid] = {"summary": {"ID": cid, "WorkspaceURIs": uris}, "is_internal": False}
    write(app, "cache/conversation_metadata.json", json.dumps(data))
    return Path(path)


def agy_entry(spawn, cwd, brief="do the thing", **extra):
    extra.setdefault("provider", "agy")
    return entry(spawn, cwd, brief_sha256=sha(brief), model="gemini-4-hydrogen-medium", **extra)


class AgyCase(CodexCase):
    def setUp(self):
        super().setUp()
        self.home = self.base / "home"

    def sync(self):
        return fcr.READERS["agy"](self.root)

    def put(self, text=None, cid="c-1", home=None, cwds=None):
        text = transcript() if text is None else text
        return put_transcript(home or self.home, cid, text, *(cwds or [self.cwd]))

    def parse(self, text):
        s = fcr.parse_agy(write(self.base, "t.jsonl", text))
        self.assertIsNotNone(s, "parse_agy found no usage")
        return s

    def usage(self, snap, model="gemini-4-hydrogen-medium"):
        t = snap["models"][model]
        return t["input"], t["cache_read"], t["output"]


class AgyReaderTest(AgyCase):
    def test_agy_reader_sums_per_model(self):
        self.spawn(agy_entry("a-1", self.cwd))
        self.put(transcript(records=[
            planner(T0 + 10, inp=100, cached=40, out=10),
            planner(T0 + 15, model="gemini-4-neon-medium", inp=7, cached=3, out=2),
            agy_rec(T0 + 18, "MODEL", "GENERIC", content="tool output"),
            planner(T0 + 30, inp=200, cached=500, out=20, final=True)]))
        md = self.render()
        s = self.snapshot()
        self.assertEqual((s["spawn"], s["session_id"], s["provider"], s["role"], s["step"]),
                         ("a-1", "a-1", "agy", "reviewer", "review"))
        self.assertEqual(sorted(s["models"]), ["gemini-4-hydrogen-medium", "gemini-4-neon-medium"])
        self.assertEqual(self.usage(s), (300, 540, 30))
        self.assertEqual(self.usage(s, "gemini-4-neon-medium"), (7, 3, 2))
        for t in s["models"].values():
            self.assertEqual((t["cache_write_5m"], t["cache_write_1h"]), (0, 0))
            self.assertIn("usd", t)
        self.assertFalse(s["partial"])
        self.assertEqual(s["duration_s"], 25)
        self.assertNotIn("untracked (agy)", md)

    def test_agy_match_workspace_uris(self):
        spaced = self.base / "my repo"
        other = self.base / "other"
        link = self.base / "link"
        spaced.mkdir()
        other.mkdir()
        link.symlink_to(spaced)
        self.spawn(agy_entry("a-1", spaced, "first brief\nsecond line"), agy_entry("b-1", spaced, "other brief"),
                   agy_entry("c-1", self.cwd, "first brief\nsecond line"))
        # the brief hash picks the spawn among two in the same cwd, in both wrappers; URIs are decoded and resolved
        self.put(transcript("first brief\nsecond line", records=[planner(T0 + 9, out=11, final=True)]), "c-a",
                 cwds=[other, link])
        self.put(transcript("other brief", records=[planner(T0 + 9, out=22, final=True)], wrap=system_message),
                 "c-b", cwds=[other, spaced])
        self.sync()
        self.assertEqual(self.tokens("a-1")["output"], 11)
        self.assertEqual(self.tokens("b-1")["output"], 22)
        self.assertFalse((self.task / "cost" / "c-1.json").exists(), "cwd not among the WorkspaceURIs")

    def test_agy_match_history_workspace(self):
        app = self.home / ".gemini" / "antigravity-cli"

        def history(cid, workspace):
            return json.dumps({"display": "hi", "timestamp": 1, "workspace": str(workspace), "conversationId": cid})

        self.spawn(agy_entry("a-1", self.cwd, "cached elsewhere"), agy_entry("b-1", self.cwd, "not cached"))
        # a-1's conversation is cached with another folder only; b-1's is not in the cache at all
        self.put(transcript("cached elsewhere", records=[planner(T0 + 9, out=11, final=True)]), "c-a",
                 cwds=[self.base / "other"])
        write(app, "brain/c-b/.system_generated/logs/transcript_full.jsonl",
              transcript("not cached", records=[planner(T0 + 9, out=22, final=True)]))
        write(app, "history.jsonl", "\n".join([
            "{nope", "[1]", json.dumps({"display": "/clear", "workspace": str(self.cwd)}),
            history(7, self.cwd), history("c-gone", self.cwd), history("c-a", self.cwd),
            history("c-b", self.cwd), history("c-b", self.cwd)]) + "\n")
        self.sync()
        self.assertEqual(self.tokens("a-1")["output"], 11)
        self.assertEqual(self.tokens("b-1")["output"], 22)

    def test_agy_bad_records_skipped(self):
        s = self.parse(transcript(records=[
            planner(T0 + 10, model=None, inp=1000),
            planner(T0 + 11, inp="1000"),
            planner(T0 + 12, out="9"),
            planner(T0 + 13, model=7),
            "{not json",
            "[1, 2]",
            planner(T0 + 20, inp=5, cached=6, out=7, final=True)]))
        self.assertEqual(list(s["models"]), ["gemini-4-hydrogen-medium"])
        self.assertEqual(self.usage(s), (5, 6, 7))

    def test_agy_fail_soft(self):
        self.spawn(agy_entry("a-1", self.cwd))
        cases = (("missing dir", None, "no matching log"),
                 ("malformed lines", "{nope\n\x00\n[1]\n", "no matching log"),
                 ("no usage", transcript(records=[agy_rec(T0 + 9, "MODEL", "GENERIC", content="x")]),
                  "unreadable log: no usage found"))
        for name, text, reason in cases:
            with self.subTest(name):
                if text is not None:
                    self.put(text)
                self.assertEqual(self.sync(), {"written": [], "reasons": {"a-1": reason}})
                md = self.render()
                self.assertFalse((self.task / "cost" / "a-1.json").exists())
                self.assertIn("untracked (agy)", md)

    def test_agy_partial(self):
        final = transcript(records=[planner(T0 + 10, out=10), planner(T0 + 20, out=5, final=True)])
        unfinished = transcript(records=[planner(T0 + 10, out=10)])
        self.assertTrue(self.parse(unfinished)["partial"])
        self.assertFalse(self.parse(final)["partial"])
        self.assertTrue(self.parse(final + user_input(T0 + 30, "more") + "\n")["partial"], "a new turn started")
        self.assertTrue(self.parse(final + system_message(T0 + 30, "more") + "\n")["partial"],
                        "a message from another agent started a new turn")
        self.spawn(agy_entry("a-1", self.cwd))
        path = self.put(unfinished)
        self.sync()
        self.assertTrue(self.snapshot()["partial"])
        self.put(final)
        self.sync()
        self.assertFalse(self.snapshot()["partial"])
        path.write_text(unfinished)  # shrunk: a partial parse never replaces the final snapshot
        self.sync()
        self.assertFalse(self.snapshot()["partial"])
        self.assertEqual(self.tokens()["output"], 15)

    def child(self, cid, parent, records=None, home=None):
        """An internal subagent conversation: no WorkspaceURIs, opened by a message from its parent."""
        records = [planner(T0 + 12, inp=1000, cached=0, out=1, final=True)] if records is None else records
        text = "\n".join([system_message(T0 + 8, "do the thing", sender=parent), *records]) + "\n"
        return put_transcript(home or self.home, cid, text, uris=[])

    def test_agy_subagents_summed(self):
        self.spawn(agy_entry("a-1", self.cwd))
        self.put(transcript(records=[planner(T0 + 10, inp=1, cached=0, out=100, final=True)]), "c-p")
        self.child("kid", "c-p")
        self.child("grandkid", "kid", [
            planner(T0 + 14, model="gemini-4-neon-medium", inp=7, cached=3, out=2, final=True)])
        self.child("stranger", "c-p-other")
        self.sync()
        s = self.snapshot()
        self.assertEqual(self.usage(s), (1001, 0, 101))
        self.assertEqual(self.usage(s, "gemini-4-neon-medium"), (7, 3, 2))
        self.assertFalse(s["partial"])

    def test_agy_subagents_counted_once_and_cycle_safe(self):
        self.spawn(agy_entry("a-1", self.cwd), agy_entry("b-1", self.cwd, "other brief"))
        # the parent was opened by a message from its own child: a loop; it has a folder, so it is no child itself
        self.put(transcript(records=[planner(T0 + 10, inp=1, out=100, final=True)], wrap=lambda t, b:
                            system_message(t, b, sender="kid")), "c-p")
        self.child("kid", "c-p")
        self.child("loop-a", "loop-b")
        self.child("loop-b", "loop-a")
        # a session of its own that got a message from c-p is not its subagent
        self.put(transcript("other brief", records=[planner(T0 + 10, inp=1, out=50, final=True)], wrap=lambda t, b:
                            system_message(t, b, sender="c-p")), "c-q")
        # only the exact first-record sender links: not one quoted in a brief or sent later
        put_transcript(self.home, "quoter", "\n".join([
            system_message(T0 + 8, "reply to sender=c-p priority=x", sender="zzzz"),
            system_message(T0 + 9, "later", sender="c-p"),
            planner(T0 + 12, inp=5000, final=True)]) + "\n", uris=[])
        self.sync()
        self.assertEqual(self.tokens("a-1")["output"], 101)
        self.assertEqual(self.tokens("b-1")["output"], 50)

    def test_agy_unfinished_or_unreadable_subagent_is_partial(self):
        self.spawn(agy_entry("a-1", self.cwd))
        self.put(transcript(records=[planner(T0 + 10, inp=1, out=100, final=True)]), "c-p")
        kid = self.child("kid", "c-p", [planner(T0 + 12, out=1)])
        self.sync()
        self.assertTrue(self.snapshot()["partial"], "no final answer")
        self.assertEqual(self.tokens()["output"], 101)
        (lg,) = fcr.agy_logs(self.home)
        kid.unlink()
        kid.mkdir()  # listed, then unreadable
        s = fcr.parse_agy(lg["path"], lg["children"])
        self.assertTrue(s["partial"])
        self.assertEqual(self.usage(s)[2], 100)

    def test_agy_changed_subagent_is_reread(self):
        self.spawn(agy_entry("a-1", self.cwd))
        self.put(transcript(records=[planner(T0 + 10, inp=1, out=100, final=True)]), "c-p")
        self.child("kid", "c-p", [planner(T0 + 12, out=1)])
        self.sync()
        self.assertEqual(self.tokens()["output"], 101)
        self.child("kid", "c-p", [planner(T0 + 12, out=1), planner(T0 + 13, out=2, final=True)])
        self.sync()
        self.assertEqual(self.tokens()["output"], 103)
        self.assertFalse(self.snapshot()["partial"])
        self.child("kid-2", "c-p")
        self.sync()
        self.assertEqual(self.tokens()["output"], 104)

    def test_agy_log_root_home(self):
        account = self.base / "account"
        self.spawn(agy_entry("a-1", self.cwd, log_root=str(account)))
        self.put(transcript(records=[planner(T0 + 10, out=11, final=True)]), "c-default")
        with self.subTest("default HOME as fallback"):
            self.sync()
            self.assertEqual(self.tokens()["output"], 11)
        (self.task / "cost" / "a-1.json").unlink(missing_ok=True)
        self.put(transcript(records=[planner(T0 + 10, out=22, final=True)]), "c-account", home=account)
        with self.subTest("log_root first"):
            self.sync()
            self.assertEqual(self.tokens()["output"], 22)

    def test_agy_billing(self):
        s = self.parse(transcript())
        self.assertEqual(s["billing"], "API-equivalent")
        for t in s["models"].values():
            self.assertNotIn("reasoning", t)


class AgyPricingTest(AgyCase):
    def test_pricing_has_agy_defaults(self):
        spec = importlib.util.spec_from_file_location("flowy_agents_t", BIN / "flowy_agents.py")
        agents = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(agents)
        pricing = json.loads((ROOT / "pricing.json").read_text())["models"]
        defaults = {m for m in agents.PROVIDER_ROLE_DEFAULTS["agy"].values() if m}
        self.assertTrue(defaults)
        for model in sorted(defaults):
            with self.subTest(model=model):
                usd = self.parse(transcript(records=[planner(T0 + 9, model, 600, 400, 50, final=True)]))
                usd = usd["models"][model]["usd"]
                self.assertIn(model, pricing)
                p = pricing[model]
                for field in ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h"):
                    self.assertIsInstance(p[field], (int, float))
                self.assertRegex(p["_source"], r"\d{4}-\d{2}-\d{2}")
                self.assertAlmostEqual(usd, round((600 * p["input"] + 400 * p["cache_read"]
                                                   + 50 * p["output"]) / 1e6, 4))


def result(session="s-1", model="claude-opus-5-6", inp=1000, out=100, read=10_000, write5=2000, cost=9.0):
    return json.dumps({"type": "result", "session_id": session, "modelUsage": {model: {
        "inputTokens": inp, "outputTokens": out, "cacheReadInputTokens": read, "cacheCreationInputTokens": write5,
        "cacheCreationEphemeral5mInputTokens": write5, "cacheCreationEphemeral1hInputTokens": 0,
        "costUSD": cost}}}) + "\n"


class RevmuxReaderTest(CodexCase):
    """0.018 USD for one default `result`: 1000 x 4 + 100 x 20 + 10000 x 0.2 + 2000 x 5, per 1M tokens."""

    def round(self, logs, stages=(), name="r1", tokens=500):
        run = f".run/revmux/f-task-1/{name}"
        for agent, text in logs.items():
            if text is not None:
                write(self.task, f"{run}/agents/{agent}.jsonl", text)
        write(self.task, f"{run}/manifest.json", json.dumps({
            "duration_ms": 2000, "agents": [{"name": a, "actual_model": "m", "tokens": tokens} for a in logs],
            "stages": [{"name": "find", "tokens": 999}, *stages]}))

    def test_round_counts_in_total_and_review_stage(self):
        write(self.root / "f", "findings.jsonl", json.dumps(
            {"stage": "review-r1", "severity": "major", "status": "accepted"}) + "\n")
        self.round({"bugs": result(), "docs": result("s-2")})
        md = self.render()
        self.assertIn("total: $0.04**", md)
        self.assertIn("| review | 1 | 0 | 1 | 0 | 0 | 0.04 | 0.04 |", md)
        self.assertNotIn("not counted", md)
        s = self.snapshot("revmux-f-task-1-r1")
        self.assertEqual((s["usd"], s["duration_s"], s["uncounted"]), (0.036, 2, []))

    def test_revmux_role(self):
        self.round({"bugs": result()})
        self.render()
        s = self.snapshot("revmux-f-task-1-r1")
        self.assertEqual(s["role"], "code_reviewer")

    def test_token_only_stages_are_reported_not_priced(self):
        self.round({"bugs": result(), "adversarial": None}, [{"name": "verify", "model": "opus", "tokens": 7000}])
        md = self.render()
        self.assertIn("total: $0.02**", md)
        self.assertIn("2 session(s) not counted", md)
        self.assertIn("(verify 7k, adversarial 500)", md)

    def test_last_result_per_session_and_retries_add(self):
        self.round({"bugs": result(inp=1) + result() + result("retry")})
        self.render()
        self.assertEqual(self.snapshot("revmux-f-task-1-r1")["usd"], 0.036)

    def test_model_without_price_uses_reported_cost(self):
        self.round({"bugs": result(model="claude-next")})
        self.render()
        self.assertEqual(self.snapshot("revmux-f-task-1-r1")["usd"], 9.0)

    def test_broken_or_running_round_does_not_hide_others(self):
        write(self.task, ".run/revmux/f-task-1/r0/manifest.json", '{"agents": [1]}')
        write(self.task, ".run/revmux/f-task-1/r2/agents/bugs.jsonl", result())
        self.round({"bugs": result()})
        self.assertEqual(fcr.READERS["revmux"](self.root)["written"], ["revmux-f-task-1-r1"])
        self.assertEqual(fcr.READERS["revmux"](self.root)["written"], [])


class RepriceTest(CodexCase):
    def test_finished_session_gets_a_later_price(self):
        t = {"input": 1_000_000, "output": 0, "cache_read": 0, "cache_write_5m": 0, "cache_write_1h": 0, "usd": None}
        write(self.task, "cost/a-1.json", json.dumps({"session_id": "a-1", "step": "orchestrator", "usd": 1.5, "models": {
            "claude-opus-5-6": t, "no-price": t, "claude-sonnet-5-5": {**t, "usd": 1.5}}}))
        self.render()
        s = self.snapshot()
        self.assertEqual((s["usd"], s["models"]["claude-opus-5-6"]["usd"], s["models"]["no-price"]["usd"]), (5.5, 4.0, None))


class StartupTokensTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)

    @staticmethod
    def line(mid, rid, usage, ts=None):
        rec = {"requestId": rid, "message": {"id": mid, "usage": usage}}
        if ts:
            rec["timestamp"] = ts
        return json.dumps(rec) + "\n"

    def test_first_request_input_plus_cache_writes(self):
        first = self.line("m0", "r0", {"input_tokens": 10, "cache_creation": {
            "ephemeral_1h_input_tokens": 300, "ephemeral_5m_input_tokens": 20}})
        second = self.line("m1", "r1", {"input_tokens": 5, "cache_creation_input_tokens": 50})
        p = write(self.d, "t.jsonl", json.dumps({"type": "user"}) + "\n" + first + first + second)
        self.assertEqual(fcr.startup_tokens(p), {"tokens": 330, "input": 10, "cache_write": 320})

    def test_since_missing_and_old_usage_shape(self):
        p = write(self.d, "t.jsonl",
                  self.line("m0", "r0", {"input_tokens": 1, "cache_creation_input_tokens": 1}, "2026-01-01T00:00:00Z")
                  + self.line("m1", "r1", {"input_tokens": 4, "cache_creation_input_tokens": 6}, "2026-01-02T00:00:00Z"))
        with self.subTest("since"):
            self.assertEqual(fcr.startup_tokens(p, "2026-01-01T12:00:00Z"),
                             {"tokens": 10, "input": 4, "cache_write": 6})
        with self.subTest("missing file"):
            self.assertIsNone(fcr.startup_tokens(self.d / "nope.jsonl"))
        with self.subTest("no usage line"):
            q = write(self.d, "u.jsonl", json.dumps({"type": "user"}) + "\n")
            self.assertIsNone(fcr.startup_tokens(q))
        with self.subTest("old shape"):
            q = write(self.d, "o.jsonl", self.line("m", "r", {"input_tokens": 2, "cache_creation_input_tokens": 40}))
            self.assertEqual((fcr.startup_tokens(q) or {}).get("tokens"), 42)


    def test_synthetic_first_message_skipped(self):
        syn = json.dumps({"requestId": "rs", "message": {"id": "ms", "model": "<synthetic>",
                                                         "usage": {"input_tokens": 0}}}) + "\n"
        p = write(self.d, "s.jsonl", syn + self.line("m", "r", {"input_tokens": 3, "cache_creation_input_tokens": 7}))
        self.assertEqual(fcr.startup_tokens(p), {"tokens": 10, "input": 3, "cache_write": 7})

    def test_read_error_returns_none(self):
        p = write(self.d, "bad.jsonl", b"\xff\n".decode("latin1"))
        with mock.patch("builtins.open", side_effect=OSError):
            self.assertIsNone(fcr.startup_tokens(p))


if __name__ == "__main__":
    unittest.main()
