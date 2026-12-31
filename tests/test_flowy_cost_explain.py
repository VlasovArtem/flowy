"""flowy-cost.py explain: sessions, cost split, subagents, orchestrator and task totals (feature 448, task 1)."""
import contextlib
import importlib.util
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest import mock

from tests.helpers import BIN, write

sys.path.insert(0, str(BIN))
import flowy_cost_explain as explain  # noqa: E402

_loader = SourceFileLoader("flowy_cost", str(BIN / "flowy-cost.py"))
fc = importlib.util.module_from_spec(importlib.util.spec_from_loader("flowy_cost", _loader))
_loader.exec_module(fc)

MODEL = "claude-sonnet-5-6"  # input $2, output $10, cache read $0.1, cache write 5m $2.5 / 1h $4 per 1M
FIELDS = ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h")
M = 1_000_000
_n = [0]


def req(sec, model=MODEL, input=0, output=0, cache_read=0, cw5m=0, cw1h=0, tools=(), minute=0):
    return {"ts": f"2026-12-01T10:{minute:02d}:{sec:02d}.000Z", "model": model, "input": input, "output": output,
            "cache_read": cache_read, "cache_write_5m": cw5m, "cache_write_1h": cw1h, "tools": list(tools)}


def record(r, **extra):
    _n[0] += 1
    content = [{"type": "tool_use", "id": f"tu{_n[0]}-{i}", "name": t, "input": {}} for i, t in enumerate(r["tools"])]
    usage = {"input_tokens": r["input"], "output_tokens": r["output"], "cache_read_input_tokens": r["cache_read"],
             "cache_creation_input_tokens": r["cache_write_5m"] + r["cache_write_1h"],
             "cache_creation": {"ephemeral_5m_input_tokens": r["cache_write_5m"],
                                "ephemeral_1h_input_tokens": r["cache_write_1h"]}}
    return {"type": "assistant", "timestamp": r["ts"], "requestId": f"req{_n[0]}",
            "message": {"id": f"msg{_n[0]}", "model": r["model"], "usage": usage, "content": content}, **extra}


def lines(*records):
    return "".join(json.dumps(r) + "\n" for r in records)


def usd(r):
    p = json.loads((BIN.parent / "pricing.json").read_text())["models"].get(r["model"])
    return sum(r[f] * p[f] for f in FIELDS) / 1e6 if p else None


def snapshot(sid, reqs, usd_value=None, step="review", **extra):
    """A snapshot that counted `reqs` (all of one model)."""
    t = {f: sum(r[f] for r in reqs) for f in FIELDS} | {"messages": len(reqs)}
    total = round(sum(usd(r) or 0 for r in reqs) if usd_value is None else usd_value, 4)
    t["usd"] = total
    return json.dumps({"session_id": sid, "step": step, "models": {reqs[0]["model"]: t}, "usd": total,
                       "updated": "2026-12-01T11:00:00+00:00", **extra})


def numbers(text):
    return [float(x.replace(",", "")) for x in re.findall(r"\d[\d,]*(?:\.\d+)?", text)]


def has(text, value, tol=0.006):
    return any(abs(n - value) <= tol for n in numbers(text))


def shows_tokens(text, n):
    return any(s in text for s in (fc.fmt(n), str(n), f"{n:,}", f"{n / 1e6:g}M", f"{n / 1e3:g}k"))


def line_with(out, word):
    return next((l for l in out.splitlines() if word in l), "")


class ExplainTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.d = Path(self.tmp.name) / "feat"
        self.d.mkdir()
        env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("CLAUDE_CONFIG_DIR", None)

    def transcript(self, sid, reqs, proj="p"):
        return write(self.home, f".claude/projects/{proj}/{sid}.jsonl", lines(*[record(r) for r in reqs]))

    def snap(self, rel, text):
        return write(self.d, rel, text)

    def explain(self, d=None):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = explain.run(Path(d or self.d), fc)
        return code, out.getvalue(), err.getvalue()

    def test_session_split_adds_up_and_marks_unpriced(self):
        a = [req(1, input=M, cache_read=M, cw5m=M, output=100_000), req(2, input=M, cache_read=3 * M, cw1h=M)]
        self.transcript("sess-a", a)
        self.snap("cost/sess-a.json", snapshot("sess-a", a))
        code, out, _ = self.explain()
        self.assertEqual(code, 0)
        self.assertIn("sess-a", out)
        for part in (4.0, 0.4, 6.5, 1.0, 11.9):  # input, cache read, cache write (5m + 1h), output, total
            with self.subTest(part=part):
                self.assertTrue(has(out, part), f"{part} missing in:\n{out}")
        self.assertTrue(shows_tokens(out, 4 * M), "average context")
        self.assertTrue(shows_tokens(out, 5 * M), "max context")
        self.assertNotIn("unpriced", out)
        self.assertNotIn("partial", out)
        # a model without a price: tokens shown, $ reads unpriced, the total is partial
        b = [req(1, model="mystery-model-x", input=1000, output=500)]
        self.transcript("sess-b", b)
        self.snap("cost/sess-b.json", snapshot("sess-b", b, usd_value=0, step="implement"))
        code, out, _ = self.explain()
        self.assertEqual(code, 0)
        self.assertIn("unpriced", out)
        self.assertIn("partial", out)
        self.assertTrue(shows_tokens(out, 1000) and shows_tokens(out, 500))
        self.assertTrue(has(out, 11.9), "the priced session keeps its total")

    def test_subagents_listed_by_type(self):
        main = [req(1, input=M)]
        sid = "sess-sub"
        self.transcript(sid, main)
        sub = f".claude/projects/p/{sid}/subagents"
        write(self.home, f"{sub}/agent-a.jsonl", lines(record(req(2, input=M)), record(req(3, input=M))))
        write(self.home, f"{sub}/agent-a.meta.json", json.dumps({"agentType": "implementer"}))
        write(self.home, f"{sub}/agent-b.jsonl", lines(record(req(4, input=3 * M))))
        everything = main + [req(2, input=M), req(3, input=M), req(4, input=3 * M)]
        self.snap(f"cost/{sid}.json", snapshot(sid, everything))
        code, out, _ = self.explain()
        self.assertEqual(code, 0)
        impl, unknown = line_with(out, "implementer"), line_with(out, "unknown")
        self.assertTrue(impl, out)
        self.assertTrue(has(impl, 2, 0) and has(impl, 4.0), impl)  # 2 requests, $4
        self.assertTrue(unknown, out)
        self.assertTrue(has(unknown, 1, 0) and has(unknown, 6.0), unknown)  # 1 request, $6
        self.assertTrue(has(out, 12.0), "the session total is main + subagents")
        self.assertNotIn("differs", out)

    def test_total_matches_snapshot_in_bound_window(self):
        r = [req(i, input=i * M) for i in (1, 2, 3, 4)]  # $2, $4, $6, $8
        cases = {
            # before_bind skips the first request; requests.jsonl ends with an older subagent row; r5 came later
            "before_bind": dict(transcript=r + [req(5, input=5 * M)], counted=r[1:], expect=18.0, absent=28.0,
                                extra={"before_bind": {"requests": 1, "usd": 2.0}},
                                requests_jsonl=[r[1]["ts"], r[2]["ts"], r[3]["ts"], r[0]["ts"]]),
            # no requests.jsonl: the window ends 2 s after `updated`; the transcript grew after it
            "grown_after_updated": dict(transcript=r[:3] + [req(0, input=8 * M, minute=1)], counted=r[:3],
                                        expect=12.0, absent=20.0, extra={"updated": "2026-12-01T10:00:04+00:00"}),
            # a bound snapshot without before_bind counted the last 3 requests, found by their token sums
            "last_n_by_tokens": dict(transcript=r, counted=r[1:], expect=18.0, absent=20.0, extra={}),
            # same requests, the price changed since: same requests, the snapshot value shown as different
            "price_changed": dict(transcript=r, counted=r[1:], expect=18.0, absent=20.0, extra={}, snap_usd=9.0,
                                  differs=True),
            # matches nothing: every request is explained and the mark says so
            "no_match": dict(transcript=r, counted=[req(9, input=3 * M)] * 2, expect=20.0, absent=None, extra={},
                             differs=True),
        }
        for name, c in cases.items():
            with self.subTest(name), tempfile.TemporaryDirectory() as t:
                home, d = Path(t) / "home", Path(t) / "feat"
                write(home, ".claude/projects/p/w.jsonl", lines(*[record(x) for x in c["transcript"]]))
                write(d, "cost/w.json", snapshot("w", c["counted"], usd_value=c.get("snap_usd"), **c["extra"]))
                if "requests_jsonl" in c:
                    rows = [{"ts": ts, "phase": "review", "model": MODEL, "input": 1, "output": 0, "cache_read": 0,
                             "cache_write": 0, "usd": 0.0, "agent": "main", "tools": []} for ts in c["requests_jsonl"]]
                    rows[-1]["agent"] = "implementer"
                    write(d, "cost/w.requests.jsonl", lines(*rows))
                with mock.patch.dict(os.environ, {"HOME": str(home)}):
                    code, out, _ = self.explain(d)
                self.assertEqual(code, 0)
                self.assertTrue(has(out, c["expect"]), f"total {c['expect']} missing in:\n{out}")
                if c["absent"]:
                    self.assertFalse(has(out, c["absent"]), f"{c['absent']} must not be counted:\n{out}")
                if c.get("differs"):
                    self.assertIn("differs", out)
                    if "snap_usd" in c:
                        self.assertTrue(has(out, c["snap_usd"]), "the snapshot value is printed")
                else:
                    self.assertNotIn("differs", out)

    def test_missing_transcript_other_provider_and_empty_folder(self):
        self.snap("cost/missing-sid.json", snapshot("missing-sid", [req(1, input=M)], usd_value=3.33))
        self.snap("cost/codex-sid.json", snapshot("codex-sid", [req(1, input=M)], usd_value=7.77, provider="codex"))
        three = [req(i, input=3 * M // 2) for i in (1, 2, 3)]  # $3 each
        write(self.home, ".claude/projects/p/broken-sid.jsonl",
              lines(record(three[0]), record(three[1])) + "{ not json\n" + lines(record(three[2])))
        self.snap("cost/broken-sid.json", snapshot("broken-sid", three))
        big = [req(1, input=M), req(2, input=2 * M)]  # $6
        self.transcript("twin-sid", [req(1, input=M)], proj="small")
        self.transcript("twin-sid", big, proj="large")
        self.snap("cost/twin-sid.json", snapshot("twin-sid", big))
        code, out, err = self.explain()
        self.assertEqual(code, 0, err)
        self.assertIn("missing-sid", out)
        self.assertIn("transcript missing", out)
        self.assertTrue(has(out, 3.33))
        self.assertIn("codex-sid", out)
        self.assertIn("not explained", out)
        self.assertTrue(has(out, 7.77))
        self.assertTrue(has(line_with(out, "broken-sid"), 9.0) or has(out, 9.0), "broken line skipped, 3 requests = $9")
        self.assertTrue(has(out, 6.0), "the largest twin file is read")
        self.assertNotIn("differs", out)
        empty = Path(self.tmp.name) / "empty"
        write(empty, "state.json", "{}")
        code, out, _ = self.explain(empty)
        self.assertEqual(code, 0)
        self.assertIn("no sessions", out)
        code, out, err = self.explain(Path(self.tmp.name) / "nope")
        self.assertEqual(code, 2)
        self.assertTrue(err.strip(), "a message says why")

    def test_orchestrator_and_task_totals(self):
        for sid, rel, tokens, step in (("orch", "cost/orch.json", M // 2, "orchestrator"),  # $1
                                       ("impl", "tasks/1/cost/impl.json", M, "implement"),  # $2
                                       ("tick", "tasks/1/cost/tick.json", 2 * M, "action")):  # $4
            reqs = [req(1, input=tokens)]
            self.transcript(sid, reqs)
            self.snap(rel, snapshot(sid, reqs, step=step))
        code, out, _ = self.explain()
        self.assertEqual(code, 0)
        tail = out.splitlines()[-8:]
        orch = next((l for l in tail if "orchestrator" in l.lower()), "")
        tasks = next((l for l in tail if "task" in l.lower()), "")
        total = next((l for l in tail if "total" in l.lower()), "")
        self.assertTrue(has(orch, 1.0), f"orchestrator line: {orch!r}")
        self.assertTrue(has(tasks, 6.0), f"tasks line: {tasks!r}")  # $2 + $4
        self.assertTrue(has(total, 7.0), f"total line: {total!r}")

    def test_output_has_no_transcript_text(self):
        mark = "ZQMARKERZQ"
        r = req(1, input=M)
        rec = record(r, cwd=f"/work/{mark}/dir")
        rec["message"]["content"] = [
            {"type": "text", "text": f"say {mark}"},
            {"type": "tool_use", "id": "tu-x", "name": "Bash",
             "input": {"command": f"echo {mark}", "file_path": f"/{mark}"}}]
        prompt = {"type": "user", "timestamp": "2026-12-01T09:59:00.000Z", "cwd": f"/work/{mark}",
                  "message": {"role": "user", "content": f"prompt {mark}"}}
        result = {"type": "user", "timestamp": "2026-12-01T10:00:02.000Z",
                  "message": {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "tu-x",
                                                           "content": f"output {mark}"}]}}
        write(self.home, ".claude/projects/p/mk.jsonl", lines(prompt, rec, result))
        self.snap("cost/mk.json", snapshot("mk", [r]))
        code, out, err = self.explain()
        self.assertEqual(code, 0)
        self.assertIn("mk", out)
        self.assertNotIn(mark, out + err)

    def test_explain_writes_nothing(self):
        r = [req(1, input=M), req(2, input=M)]
        self.transcript("ro", r)
        write(self.home, ".claude/projects/p/ro/subagents/agent-a.jsonl", lines(record(req(3, input=M))))
        self.snap("cost/ro.json", snapshot("ro", r + [req(3, input=M)]))
        self.snap("tasks/1/cost/other.json", snapshot("other", r, step="implement"))

        def state():
            out = {}
            for root in (self.d, self.home / ".claude"):
                for p in sorted(root.rglob("*")):
                    st = p.stat()
                    out[str(p)] = (p.is_dir(), st.st_size, st.st_mtime_ns)
            return out
        before = state()
        env = {**os.environ, "HOME": str(self.home)}
        env.pop("CLAUDE_CONFIG_DIR", None)
        run = subprocess.run([sys.executable, str(BIN / "flowy-cost.py"), "explain", str(self.d)],
                             capture_output=True, text=True, env=env)
        self.assertEqual(run.returncode, 0, run.stderr)
        self.assertIn("ro", run.stdout)
        self.assertEqual(state(), before)


class ExplainFindingsTest(ExplainTest):
    """Reproductions of review findings (long context, mixed pricing, snapshot sums, windows, malformed usage)."""
    test_session_split_adds_up_and_marks_unpriced = test_subagents_listed_by_type = None
    test_total_matches_snapshot_in_bound_window = test_missing_transcript_other_provider_and_empty_folder = None
    test_orchestrator_and_task_totals = test_output_has_no_transcript_text = test_explain_writes_nothing = None

    def test_long_context_parts_add_up(self):
        r = [req(1, model="claude-haiku-5-5", input=200_000)]
        self.transcript("sess-lc", r)
        p = json.loads((BIN.parent / "pricing.json").read_text())["models"]["claude-haiku-5-5"]
        total = 200_000 * p["long_context"]["input"] / 1e6
        self.snap("cost/sess-lc.json", snapshot("sess-lc", r, usd_value=total))
        _, out, _ = self.explain()
        self.assertTrue(has(line_with(out, "input"), total), out)
        self.assertNotIn("differs", out)

    def test_mixed_models_show_priced_and_unpriced_separately(self):
        r = [req(1, input=M), req(2, model="mystery-model-x", input=123)]
        self.transcript("sess-mx", r)
        a, b = json.loads(snapshot("sess-mx", r[:1])), json.loads(snapshot("sess-mx", r[1:], usd_value=0))
        a["models"].update(b["models"])
        self.snap("cost/sess-mx.json", json.dumps(a))
        _, out, _ = self.explain()
        line = line_with(out, "input ")
        self.assertTrue(has(line, 2.0) and "123 unpriced" in line, out)

    def test_footer_uses_snapshot_usd(self):
        r = [req(1, input=M)]
        self.transcript("sess-ft", r)
        self.snap("cost/sess-ft.json", snapshot("sess-ft", r, usd_value=9))
        _, out, _ = self.explain()
        self.assertIn("total $9.00", out)

    def test_zero_request_snapshot_is_empty_window(self):
        r = [req(1, input=M)]
        self.transcript("sess-z", r)
        self.snap("cost/sess-z.json", json.dumps({"session_id": "sess-z", "step": "x", "models": {}, "usd": 0,
                                                  "updated": "2026-12-01T10:00:00+00:00"}))
        _, out, _ = self.explain()
        self.assertIn("requests 0", out)

    def test_malformed_usage_is_skipped(self):
        r = [req(1, input=M), req(3, input=M)]
        sid = "sess-bad"
        bad = {"type": "assistant", "timestamp": "2026-12-01T10:00:02.000Z", "message": {"id": "x", "model": MODEL, "usage": "oops"}}
        write(self.home, f".claude/projects/p/{sid}.jsonl", lines(record(r[0]), bad, record(r[1])))
        self.snap(f"cost/{sid}.json", snapshot(sid, r))
        _, out, _ = self.explain()
        self.assertIn("requests 2", out)

    def test_unstamped_request_follows_previous_stamp(self):
        sid = "sess-us"
        a, b, c = req(1, input=M), req(5, input=2 * M), req(6, input=3 * M)
        c_rec = record(c)
        c_rec.pop("timestamp")
        write(self.home, f".claude/projects/p/{sid}.jsonl", lines(record(a), record(b), c_rec))
        s = json.loads(snapshot(sid, [b, c]))
        s["before_bind"] = {"requests": 1, "usd": 2.0}
        self.snap(f"cost/{sid}.json", json.dumps(s))
        _, out, _ = self.explain()
        self.assertIn("requests 2", out)
        self.assertNotIn("differs", out)


if __name__ == "__main__":
    unittest.main()
