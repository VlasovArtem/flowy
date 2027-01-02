import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from types import SimpleNamespace
from unittest import mock
from pathlib import Path

from tests.helpers import BIN, write
from tests.state_helper import write_state

sys.path.insert(0, str(BIN))
import flowy_cost_readers as fcr  # noqa: E402

_loader = SourceFileLoader("flowy_cost", str(BIN / "flowy-cost.py"))
fc = importlib.util.module_from_spec(importlib.util.spec_from_loader("flowy_cost", _loader))
_loader.exec_module(fc)
_findings_loader = SourceFileLoader("flowy_findings", str(BIN / "flowy-findings"))
findings = importlib.util.module_from_spec(importlib.util.spec_from_loader("flowy_findings", _findings_loader))
_findings_loader.exec_module(findings)


def snap(sid, spawn, usd, model="claude-sonnet-5-5"):
    t = {"input": 10, "output": 5, "cache_read": 0, "cache_write_5m": 0, "cache_write_1h": 0, "usd": usd}
    return json.dumps({"session_id": sid, "spawn": spawn, "step": "review", "models": {model: t}, "usd": usd or 0})


def render(d, *flags):
    summary = fc.summarize(d)
    fc.render(d, "--sessions" in flags, summary)
    return (Path(d) / "cost.md").read_text()


def add_finding(feature, *, stage, reviewer, severity, status, lens=None, risk=None):
    findings.add(SimpleNamespace(feature=str(feature), stage=stage, reviewer=reviewer, severity=severity,
                                 status=status, lens=lens, model=None, proven=False, task=None, risk=risk,
                                 note=None, verdict=None))


def mk(sid, usd, step="review", model="claude-sonnet-5-5", **extra):
    """A snapshot dict: 15 tokens for `model`; `step=None` leaves the key out; extra keys go on the snapshot."""
    t = {"input": 10, "output": 5, "cache_read": 0, "cache_write_5m": 0, "cache_write_1h": 0, "usd": usd}
    s = {"session_id": sid, "models": {model: t}, "usd": usd or 0, **extra}
    if step is not None:
        s["step"] = step
    return json.dumps(s)


def section(md, title):
    """The lines of the table that follows the heading line starting with `title`."""
    lines = md.splitlines()
    i = next(n for n, line in enumerate(lines) if line.startswith(title))
    out = []
    for line in lines[i + 1:]:
        if out and not line.startswith("|"):
            break
        if line.startswith("|"):
            out.append(line)
    return out


class FlowyCostTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.d = Path(self.tmp.name) / "feat"

    def tearDown(self):
        self.tmp.cleanup()

    def ledger(self, *entries):
        write(self.d, "tasks/1/.run/sessions.jsonl", "".join(json.dumps(e) + "\n" for e in entries))

    def test_spawned_session_without_snapshot_is_untracked(self):
        self.ledger({"spawn": "a-1", "name": "rev-a", "step": "review", "provider": "claude", "model": "m"},
                    {"spawn": "b-1", "name": "rev-b", "step": "review", "provider": "codex", "model": "gpt"})
        write(self.d, "tasks/1/cost/s1.json", snap("s1", "a-1", 1.5))
        md = render(self.d)
        self.assertIn("untracked (codex)", md)
        self.assertNotIn("untracked (claude)", md)
        self.assertIn("1 session(s) not counted", md)

    def test_snapshot_missing_keys_does_not_crash_render(self):
        write(self.d, "tasks/1/cost/ok.json", snap("ok", "a-1", 1.5))
        write(self.d, "tasks/1/cost/k.json", json.dumps({"session_id": "k"}))
        write(self.d, "tasks/1/cost/m.json", json.dumps({"session_id": "m", "step": "review", "models": {"x": {"input": 1}}}))
        md = render(self.d)
        self.assertIn("| review | sonnet-5-5 | 1 |", md)

    def test_corrupt_snapshot_skipped(self):
        write(self.d, "tasks/1/cost/s1.json", snap("s1", None, 1.5))
        write(self.d, "tasks/1/cost/bad.json", "{garbage")
        r = subprocess.run(["python3", "-I", str(BIN / "flowy-cost.py"), "render", str(self.d)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("1.50", (self.d / "cost.md").read_text())

    def test_unpriced_model_is_not_zero(self):
        write(self.d, "tasks/1/cost/s1.json", snap("s1", None, None, model="gpt-9"))
        md = render(self.d)
        self.assertIn("unpriced", md)
        self.assertIn("1 session(s) not counted", md)

    def test_complete_run_has_no_warning(self):
        self.ledger({"spawn": "a-1", "name": "rev-a", "step": "review", "provider": "claude", "model": "m"},
                    {"spawn": "x-1", "name": "tests", "step": "validate", "provider": "exec", "model": ""})
        write(self.d, "tasks/1/cost/s1.json", snap("s1", "a-1", 1.5))
        md = render(self.d)
        self.assertNotIn("not counted", md)
        self.assertIn("API-equivalent total", md)

    def test_by_stage_table_from_findings_ledger(self):
        write(self.d, "tasks/1/cost/s1.json", snap("s1", None, 4.0))
        for sev, st in (("critical", "accepted"), ("major", "accepted"), ("minor", "rejected")):
            add_finding(self.d, stage="review-r1", reviewer="r", severity=sev, status=st)
        md = render(self.d / "tasks" / "1")
        self.assertIn("| review | 3 | 1 | 1 | 0 | 1 | 4.00 | 2.00 |", md)

    def test_report_flags_drop_candidates_and_keeps(self):
        feats = Path(self.tmp.name) / "features"
        for i in range(20):
            d = feats / f"f{i}"
            d.mkdir(parents=True)
            for lens, sev in (("security", "minor"), ("technical", "major")):
                add_finding(d, stage="plan-r1", reviewer="x", lens=lens, severity=sev, status="accepted", risk="medium")
        out = subprocess.run([str(BIN / "flowy-findings"), "report", str(feats)], capture_output=True, text=True, check=True).stdout
        self.assertRegex(out, r"\| medium \| plan \| security \| 20 \| 20 \| 20 \| 0 \| drop candidate \|")
        self.assertRegex(out, r"\| medium \| plan \| technical \| 20 \| 20 \| 20 \| 20 \| keep \|")

    def cost_json(self, d=None, *flags):
        summary = fc.summarize(d or self.d)
        fc.render(d or self.d, "--sessions" in flags, summary)
        return fc.public(summary)

    def test_render_by_provider_and_role(self):
        self.ledger({"spawn": "c-1", "name": "c", "step": "review", "role": "reviewer", "provider": "codex", "model": "gpt-5"},
                    {"spawn": "a-1", "name": "a", "step": "implement", "role": "builder", "provider": "claude", "model": "m"})
        write(self.d, "tasks/1/cost/c.json", mk("c", 2.0, spawn="c-1", provider="codex", role="reviewer", model="gpt-5"))
        write(self.d, "tasks/1/cost/k.json", mk("k", 1.0, step="implementer"))
        write(self.d, "tasks/1/cost/o.json", mk("o", 3.0, step="orchestrator"))
        write(self.d, "tasks/1/cost/n.json", mk("n", 0.5, step=None))
        write(self.d, "tasks/1/cost/l.json", mk("l", 0.25, step="implement", spawn="a-1"))
        md = render(self.d)
        prov = section(md, "By provider")
        self.assertTrue(any(r.startswith("| codex |") for r in prov), prov)
        self.assertTrue(any(r.startswith("| claude |") for r in prov), prov)
        roles = {r.split("|")[1].strip() for r in section(md, "By role")}
        self.assertTrue({"reviewer", "implementer", "orchestrator", "unknown", "builder"} <= roles, roles)
        js = self.cost_json()
        by_role = {r["role"]: r for r in js["by_role"]}
        by_prov = {r["provider"]: r for r in js["by_provider"]}
        self.assertEqual(by_role["implementer"]["usd"], 1.0)
        self.assertEqual(by_role["orchestrator"]["usd"], 3.0)
        self.assertEqual(by_role["unknown"]["usd"], 0.5)
        self.assertEqual(by_role["builder"]["usd"], 0.25)
        self.assertEqual(by_prov["codex"]["usd"], 2.0)
        self.assertEqual(by_prov["claude"]["usd"], 4.75)

    def test_coverage_counts(self):
        self.ledger({"spawn": "c-1", "name": "c1", "step": "review", "provider": "codex", "model": "gpt"},
                    {"spawn": "c-2", "name": "c2", "step": "review", "provider": "codex", "model": "gpt"},
                    {"spawn": "c-2", "name": "c2", "step": "review", "provider": "codex", "model": "gpt"},
                    {"spawn": "x-1", "name": "t", "step": "validate", "provider": "exec", "model": ""})
        write(self.d, "tasks/1/cost/c1.json", mk("c1", None, spawn="c-1", provider="codex", model="gpt-9"))
        write(self.d, "tasks/1/cost/c2.json", mk("c2", 0.5, spawn="c-2", provider="codex", model="gpt-9", partial=True))
        cov = self.cost_json()["coverage"]
        self.assertEqual(cov["codex"], {"spawned": 2, "counted": 2, "priced": 1, "unpriced": 1, "partial": 1})
        self.assertNotIn("exec", cov)

    def test_unpriced_never_zero(self):
        write(self.d, "tasks/1/cost/a.json", mk("a", 1.5))
        write(self.d, "tasks/1/cost/u.json", mk("u", None, model="gpt-9", provider="codex"))
        md = render(self.d)
        self.assertIn("unpriced", md)
        self.assertIn("not counted", md)
        self.assertIn("API-equivalent total: $1.50", md)
        js = self.cost_json()
        self.assertEqual(js["total"], 1.5)
        codex = next(r for r in js["by_provider"] if r["provider"] == "codex")
        self.assertIsNone(codex["usd"])

    def test_total_includes_partial_priced(self):
        self.ledger({"spawn": "c-1", "name": "c1", "step": "review", "provider": "codex", "model": "gpt"},
                    {"spawn": "c-2", "name": "c2", "step": "review", "provider": "codex", "model": "gpt"})
        write(self.d, "tasks/1/cost/c1.json", mk("c1", 1.0, spawn="c-1", provider="codex", model="gpt-9"))
        write(self.d, "tasks/1/cost/c2.json", mk("c2", 0.5, spawn="c-2", provider="codex", model="gpt-9", partial=True))
        js = self.cost_json()
        self.assertEqual(js["total"], 1.5)
        self.assertEqual(js["coverage"]["codex"]["partial"], 1)
        self.assertIn("API-equivalent total: $1.50", (self.d / "cost.md").read_text())

    def test_need_sessions_are_listed_per_need(self):
        rows = [{"spawn": "need-1-a", "need": "stop-1-a1", "since": "s1", "step": "need", "role": "orchestrator",
                 "provider": "claude", "model": "m"},
                {"spawn": "need-1-b", "need": "stop-1-a1", "since": "s2", "step": "need", "role": "orchestrator",
                 "provider": "claude", "model": "m"},
                {"spawn": "need-1-c", "need": "stop-1-a2", "since": "s3", "step": "need", "role": "orchestrator",
                 "provider": "claude", "model": "m"}]
        self.ledger(*rows)
        write(self.d, "tasks/1/cost/a.json", mk("a", 0.5, step="need", spawn="need-1-a", role="orchestrator"))
        write(self.d, "tasks/1/cost/b.json", mk("b", 0.25, step="need", spawn="need-1-b", role="orchestrator"))
        write(self.d, "tasks/1/cost/r.json", mk("r", 1.0))
        by = {r["need"]: r for r in fc.summarize(self.d).get("by_need", [])}
        self.assertEqual(set(by), {"stop-1-a1", "stop-1-a2"})
        self.assertEqual((by["stop-1-a1"]["task"], by["stop-1-a1"]["sessions"], by["stop-1-a1"]["usd"]), ("1", 2, 0.75))
        self.assertEqual((by["stop-1-a2"]["sessions"], by["stop-1-a2"]["usd"]), (1, None))
        md = render(self.d)
        table = section(md, "By need:")
        self.assertTrue(any("stop-1-a1" in r and "0.75" in r for r in table), table)
        self.assertTrue(any("stop-1-a2" in r and "unpriced" in r for r in table), table)
        self.assertIn("orchestrator $0.75", md)
        import flowy_route
        self.assertEqual(flowy_route.feature_cost(self.d)[0], 1.75)
        # without need rows there is no such table
        other = Path(self.tmp.name) / "plain"
        write(other, "tasks/1/cost/r.json", mk("r", 1.0))
        self.assertNotIn("By need:", render(other))

    def test_sessions_flag(self):
        write(self.d, "tasks/1/cost/a.json", mk("a", 1.0, provider="codex", role="reviewer", duration_s=90))
        write(self.d, "tasks/1/cost/b.json", mk("b", 2.0, provider="claude", role="orchestrator", step="orchestrator"))
        plain = render(self.d)
        self.assertNotIn("Sessions\n", plain)
        self.assertFalse(any(line.startswith("Sessions") for line in plain.splitlines()))
        md = render(self.d, "--sessions")
        rows = section(md, "Sessions")
        self.assertIn("Billing", rows[0])
        ra = next(r for r in rows if "| reviewer |" in r)
        rb = next(r for r in rows if "| orchestrator |" in r)
        self.assertIn("1m30s", ra)
        self.assertIn("n/a", rb)
        js = self.cost_json(None, "--sessions")
        by = {s["role"]: s for s in js["sessions"]}
        self.assertEqual(by["reviewer"]["duration"], 90)
        self.assertIsNone(by["orchestrator"]["duration"])
        self.assertEqual({"step", "role", "provider", "model", "duration", "tokens", "usd", "billing", "startup"}, set(by["reviewer"]))

    def test_reasoning_not_billed(self):
        pricing = fc.load_pricing()
        base = {"input": 1000, "output": 500, "cache_read": 0, "cache_write_5m": 0, "cache_write_1h": 0}
        a, b = {"claude-sonnet-5-5": dict(base)}, {"claude-sonnet-5-5": dict(base, reasoning=500)}
        self.assertEqual(fc.price(a, pricing), fc.price(b, pricing))
        self.assertEqual(a["claude-sonnet-5-5"]["usd"], b["claude-sonnet-5-5"]["usd"])
        t = dict(base, usd=0.0105, reasoning=500)
        write(self.d, "tasks/1/cost/r.json", json.dumps({"session_id": "r", "step": "review", "models": {"gpt-9": t}, "usd": 0.0105}))
        md = render(self.d)
        self.assertIn("of which reasoning 500", md)
        self.assertIn("API-equivalent total: $0.01", md)

    def test_pricing_prefix(self):
        keys = list(fc.load_pricing())
        self.assertEqual([(a, b) for a in keys for b in keys if a != b and b.startswith(a)], [])

    def test_billing_label(self):
        write(self.d, "tasks/1/cost/a.json", mk("a", 1.0, provider="codex", model="gpt-a", billing="subscription"))
        write(self.d, "tasks/1/cost/b.json", mk("b", 2.0, provider="codex", model="gpt-b", billing="API-equivalent"))
        write(self.d, "tasks/1/cost/c.json", mk("c", 3.0, provider="claude"))
        md = render(self.d)
        rows = section(md, "By model")
        ra = next(r for r in rows if "gpt-a" in r)
        rb = next(r for r in rows if "gpt-b" in r)
        self.assertRegex(ra, r"\| 15 \|.*\| subscription \|")
        self.assertRegex(rb, r"\| 15 \|.*\| API-equivalent \|")
        prov = {r.split("|")[1].strip(): r for r in section(md, "By provider")}
        self.assertIn("| mixed |", prov["codex"])
        self.assertIn("| API-equivalent |", prov["claude"])
        js = self.cost_json()
        self.assertEqual({r["provider"]: r["billing"] for r in js["by_provider"]},
                         {"codex": "mixed", "claude": "API-equivalent"})

    def test_json_matches_md(self):
        write(self.d, "tasks/1/cost/a.json", mk("a", 1.23456789, provider="codex"))
        write(self.d, "tasks/1/cost/b.json", mk("b", 2.0, step="implement"))
        r = subprocess.run([str(BIN / "flowy-cost.py"), "render", str(self.d), "--json"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        js = json.loads(r.stdout)  # stdout is JSON only
        for k in ("total", "by_step", "by_provider", "by_role", "by_model", "sessions", "coverage"):
            self.assertIn(k, js)
        self.assertEqual(js["total"], round(1.23456789 + 2.0, 4))
        self.assertIn(1.2346, [row["usd"] for row in js["by_step"]])
        md = (self.d / "cost.md").read_text()
        self.assertIn(f"API-equivalent total: $%.2f" % js["total"], md)
        # flags are order-free
        r = subprocess.run([str(BIN / "flowy-cost.py"), "render", "--json", str(self.d), "--sessions"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(json.loads(r.stdout)["sessions"])

    def test_render_without_dir_is_usage_error(self):
        r = subprocess.run([str(BIN / "flowy-cost.py"), "render"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertIn("usage", r.stderr)

    def test_hook_path_no_readers(self):
        called = []
        fcr.READERS["boom"] = lambda root: called.append(root) or 1 / 0
        try:
            write(self.d, "tasks/1/cost/a.json", mk("a", 1.0))
            fc.render(self.d)
        finally:
            fcr.READERS.pop("boom", None)
        self.assertEqual(called, [])
        self.assertTrue((self.d / "cost.md").exists())

    def test_sync_never_raises(self):
        called = []
        fcr.READERS["boom"] = lambda root: called.append(root) or 1 / 0
        try:
            write(self.d, "tasks/1/cost/a.json", mk("a", 1.0))
            fcr.sync(self.d)  # must not raise
            self.assertEqual(len(called), 1)
            called.clear()
            with mock.patch.object(sys, "argv", ["flowy-cost.py", "render", str(self.d)]):
                fc.main()  # CLI path in-process: syncs readers once, a raising reader does not break it
            self.assertEqual(called, [fcr.features_root(self.d)])
            self.assertTrue((self.d / "cost.md").exists())
        finally:
            fcr.READERS.pop("boom", None)

    def test_mixed_priced_unpriced_group_keeps_priced_part(self):
        write(self.d, "tasks/1/cost/a.json", mk("a", 3.0, step="orchestrator", model="gpt-9"))
        write(self.d, "tasks/1/cost/b.json", mk("b", None, step="orchestrator", model="gpt-9"))
        js = self.cost_json()
        row = js["by_step"][0]
        self.assertIsNone(row["usd"])
        self.assertEqual(row["usd_priced"], 3.0)
        md = (self.d / "cost.md").read_text()
        self.assertIn("(tasks $0.00 + orchestrator $3.00)", md)
        self.assertTrue(any("unpriced" in r for r in section(md, "| Step")))

    def test_coverage_needs_tokens(self):
        self.ledger({"spawn": "c-1", "name": "c1", "step": "review", "provider": "codex", "model": "gpt"})
        write(self.d, "tasks/1/cost/c1.json", json.dumps({"session_id": "c1", "spawn": "c-1", "step": "review", "models": {}}))
        cov = self.cost_json()["coverage"]
        self.assertEqual(cov["codex"], {"spawned": 1, "counted": 0, "priced": 0, "unpriced": 0, "partial": 0})

    def test_counted_over_spawned(self):
        self.ledger({"spawn": "c-1", "name": "c1", "step": "review", "role": "reviewer", "provider": "codex", "model": "g"},
                    {"spawn": "c-2", "name": "c2", "step": "review", "role": "reviewer", "provider": "codex", "model": "g"})
        write(self.d, "tasks/1/cost/c1.json", mk("c1", 1.0, spawn="c-1", provider="codex", role="reviewer"))
        js = self.cost_json()
        self.assertEqual(js["by_provider"][0]["spawned"], 2)
        self.assertEqual(js["by_role"][0]["spawned"], 2)
        md = (self.d / "cost.md").read_text()
        self.assertTrue(any(r.startswith("| codex | 1 / 2 |") for r in section(md, "By provider")))
        self.assertTrue(any(r.startswith("| reviewer | 1 / 2 |") for r in section(md, "By role")))

    def test_billing_column_on_by_step(self):
        write(self.d, "tasks/1/cost/a.json", mk("a", 1.0, billing="subscription"))
        md = render(self.d)
        rows = [line for line in md.splitlines() if line.startswith("| Step | Model")] + [line for line in md.splitlines() if line.startswith("| review |")]
        self.assertTrue(rows[0].endswith("| Billing |"))
        self.assertTrue(rows[1].endswith("| subscription |"))

    def _tok_snap(self, sid, step, inp, w5, w1, read, out=0):
        t = {"input": inp, "output": out, "cache_read": read, "cache_write_5m": w5, "cache_write_1h": w1, "usd": 1.0}
        return json.dumps({"session_id": sid, "step": step, "models": {"claude-sonnet-5-5": t}, "usd": 1.0})

    @staticmethod
    def _step_table(md):
        """The by-step table as cell lists: header first, separator dropped."""
        lines = md.splitlines()
        start = next(n for n, line in enumerate(lines) if line.startswith("| Step | Model"))
        rows = []
        for line in lines[start:]:
            if not line.startswith("|"):
                break
            rows.append([c.strip() for c in line.strip("|").split("|")])
        return [rows[0]] + rows[2:]

    def test_cache_hit_per_step(self):
        write(self.d, "tasks/1/cost/a.json", self._tok_snap("a", "alpha", 100, 50, 50, 800))
        write(self.d, "tasks/1/cost/b.json", self._tok_snap("b", "beta", 900, 0, 0, 100))
        write(self.d, "tasks/1/cost/c.json", self._tok_snap("c", "gamma", 0, 0, 0, 500))
        js = self.cost_json()
        md = (self.d / "cost.md").read_text()
        header = self._step_table(md)[0]
        self.assertIn("Cache hit", header)
        i = header.index("Cache hit")
        self.assertEqual(header[i - 1], "Cache read")
        self.assertEqual(header[i + 1], "Output")
        cells = {}
        for parts in self._step_table(md)[1:]:
            cells[parts[0]] = parts[i]
        self.assertEqual(cells, {"alpha": "80%", "beta": "10%", "gamma": "100%"})
        hits = {r["step"]: r["cache_hit"] for r in js["by_step"]}
        self.assertEqual(hits, {"alpha": 80.0, "beta": 10.0, "gamma": 100.0})
        self.assertIn("cache hit: 56%", md)

    def test_cache_hit_without_input_tokens(self):
        write(self.d, "tasks/1/cost/a.json", self._tok_snap("a", "alpha", 0, 0, 0, 0, out=5))
        js = self.cost_json()
        md = (self.d / "cost.md").read_text()
        table = self._step_table(md)
        self.assertIn("Cache hit", table[0])
        i = table[0].index("Cache hit")
        row = table[1]
        self.assertEqual(row[i], "-")
        self.assertIsNone(js["by_step"][0]["cache_hit"])

    def test_top_level_reasoning_fallback(self):
        t = {"input": 1000, "output": 500, "cache_read": 0, "cache_write_5m": 0, "cache_write_1h": 0, "usd": 0.01}
        write(self.d, "tasks/1/cost/r.json", json.dumps({"session_id": "r", "step": "review", "reasoning": 200, "models": {"gpt-9": t}}))
        self.assertIn("of which reasoning 200", render(self.d))

    def test_unreadable_ledger_skipped(self):
        write(self.d, "tasks/1/cost/a.json", mk("a", 1.0))
        (self.d / "tasks/2/.run/sessions.jsonl").mkdir(parents=True)  # a directory with the ledger's name
        self.assertIn("$1.00", render(self.d))

    def test_snapshot_missing_keys_tolerated(self):
        write(self.d, "tasks/1/cost/m.json", json.dumps({"session_id": "m", "models": {"x": {"input": 7}}}))
        s = fc.summarize(self.d)
        role = next(r for r in s["by_role"] if r["role"] == "unknown")
        self.assertEqual(role["tokens"], 7)
        md = render(self.d)
        self.assertIn("unknown", md)

    def test_add_rejects_bad_severity(self):
        self.d.mkdir(parents=True)
        r = subprocess.run([str(BIN / "flowy-findings"), "add", str(self.d), "--stage", "x", "--reviewer", "r",
                            "--severity", "huge", "--status", "accepted"], capture_output=True)
        self.assertNotEqual(r.returncode, 0)

    def transcript(self, *requests):
        """A transcript in self.d with one line per (model, usage) request."""
        path = self.d / "transcript.jsonl"
        write(self.d, path.name, "".join(
            json.dumps({"message": {"id": f"m{i}", "model": model, "usage": usage}, "requestId": f"r{i}"}) + "\n"
            for i, (model, usage) in enumerate(requests)))
        return path

    def cost(self, *requests):
        p = fc.load_pricing()
        m = fc.scan([self.transcript(*requests)], pricing=p)
        return fc.price(m, p), m

    def test_claude_prices_confirmed_with_source(self):
        doc = json.loads((BIN.parent / "pricing.json").read_text())
        source = doc["_source"]
        self.assertIn("platform.claude.com/docs/en/about-claude/pricing", source)
        self.assertIn("2026-12-10", source)
        self.assertNotIn("assumed", source)
        self.assertNotIn("verify", source)
        expected = {"claude-opus-5-5": (4, 20, 0.2, 5, 8), "claude-sonnet-5-5": (2, 10, 0.1, 2.5, 4),
                    "claude-haiku-5-5": (0.1, 0.5, 0.01, 0.125, 0.2), "claude-fable-5-2": (8, 40, 0.2, 10, 16),
                    "claude-opus-5-6": (4, 20, 0.2, 5, 8), "claude-sonnet-5-6": (2, 10, 0.1, 2.5, 4)}
        for model, prices in expected.items():
            with self.subTest(model=model):
                self.assertEqual(tuple(doc["models"][model][f] for f in fc.FIELDS), prices)

    def test_haiku_long_context_rates(self):
        self.assertEqual(fc.load_pricing()["claude-haiku-5-5"].get("long_context"),
                         {"above": 100000, "input": 0.5, "output": 2.5, "cache_read": 0.05,
                          "cache_write_5m": 0.625, "cache_write_1h": 1})

    def test_long_prompt_request_uses_long_rates(self):
        total, _ = self.cost(("claude-haiku-5-5-20260101", {
            "input_tokens": 50000, "output_tokens": 2000, "cache_read_input_tokens": 40000,
            "cache_creation": {"ephemeral_5m_input_tokens": 10000, "ephemeral_1h_input_tokens": 10000}}))
        self.assertAlmostEqual(total, 0.04825, delta=0.0001)

    def test_threshold_is_per_request(self):
        request = ("claude-haiku-5-5", {"input_tokens": 100000, "output_tokens": 0})
        total, m = self.cost(request, request)
        self.assertAlmostEqual(total, 0.02, delta=0.0001)
        self.assertNotIn("long_context", m["claude-haiku-5-5"])

    def test_mixed_requests_sum_per_rate(self):
        total, m = self.cost(("claude-haiku-5-5", {"input_tokens": 200000, "output_tokens": 0}),
                             ("claude-haiku-5-5", {"input_tokens": 50000, "output_tokens": 0}))
        t = m["claude-haiku-5-5"]
        self.assertEqual(t["input"], 250000)
        self.assertEqual(t["messages"], 2)
        self.assertEqual(t.get("long_context", {}).get("input"), 200000)
        self.assertAlmostEqual(total, 0.105, delta=0.0001)

    def test_only_tiered_model_pays_long_rates(self):
        usage = {"input_tokens": 200000, "output_tokens": 0}
        _, m = self.cost(("claude-haiku-5-5", usage), ("claude-opus-5-5", usage), ("claude-sonnet-5-5", usage))
        for model, usd, tiered in (("claude-haiku-5-5", 0.1, True), ("claude-opus-5-5", 0.8, False),
                                   ("claude-sonnet-5-5", 0.4, False)):
            with self.subTest(model=model):
                self.assertAlmostEqual(m[model]["usd"], usd, delta=0.0001)
                self.assertEqual("long_context" in m[model], tiered)

    def test_docs_state_long_context_rule(self):
        docs = (BIN.parent / "docs" / "config.md").read_text()
        paragraph = next(line for line in docs.splitlines() if line.startswith("**Prices.**"))
        for text in ("Haiku 5.5", "100,000", "per request", "Codex and agy"):
            with self.subTest(text=text):
                self.assertIn(text, paragraph)

    def test_render_old_and_long_context_snapshots(self):
        write(self.d, "tasks/1/cost/old.json", mk("old", 1.0))
        new = json.loads(mk("new", 2.0, model="claude-haiku-5-5"))
        new["models"]["claude-haiku-5-5"]["long_context"] = dict.fromkeys(fc.FIELDS, 1)
        write(self.d, "tasks/1/cost/new.json", json.dumps(new))
        md = render(self.d, "--sessions")
        self.assertIn(f"API-equivalent total: {fc.USD}3.00", md)

    def test_long_prompt_missing_cache_fields(self):
        total, _ = self.cost(("claude-haiku-5-5", {
            "input_tokens": 150000, "output_tokens": 0, "cache_read_input_tokens": None}))
        self.assertAlmostEqual(total, 0.075, delta=0.0001)

    def test_record_snapshot_applies_long_context(self):
        transcript = write(self.d, "transcript.jsonl", json.dumps({
            "requestId": "req-1",
            "message": {"id": "msg-1", "model": "claude-haiku-5-5",
                        "usage": {"input_tokens": 200000, "output_tokens": 0}},
        }) + "\n")
        task = self.d / "tasks" / "1"
        task.mkdir(parents=True)
        payload = json.dumps({"session_id": "s1", "transcript_path": str(transcript), "cwd": str(self.d),
                              "hook_event_name": "SessionEnd"})
        r = subprocess.run([sys.executable, str(BIN / "flowy-cost.py"), "record"], input=payload, text=True,
                           capture_output=True, env={**os.environ, "HOME": self.tmp.name, "FLOWY_TASK_DIR": str(task)})
        self.assertEqual(r.returncode, 0, r.stderr)
        entry = json.loads((task / "cost" / "s1.json").read_text())["models"]["claude-haiku-5-5"]
        self.assertIn("long_context", entry)
        self.assertAlmostEqual(entry["usd"], 0.1, delta=0.0001)

    def test_record_snapshot_startup_tokens(self):
        lines = [{"requestId": "r1", "message": {"id": "m1", "model": "claude-haiku-5-5",
                                                  "usage": {"input_tokens": 100, "cache_creation_input_tokens": 900}}},
                 {"requestId": "r2", "message": {"id": "m2", "model": "claude-haiku-5-5",
                                                  "usage": {"input_tokens": 7}}}]
        transcript = write(self.d, "transcript.jsonl", "".join(json.dumps(x) + "\n" for x in lines))
        task = self.d / "tasks" / "1"
        task.mkdir(parents=True)
        payload = json.dumps({"session_id": "s1", "transcript_path": str(transcript), "cwd": str(self.d),
                              "hook_event_name": "SessionEnd"})
        r = subprocess.run([sys.executable, str(BIN / "flowy-cost.py"), "record"], input=payload, text=True,
                           capture_output=True, env={**os.environ, "HOME": self.tmp.name, "FLOWY_TASK_DIR": str(task)})
        self.assertEqual(r.returncode, 0, r.stderr)
        snap_ = json.loads((task / "cost" / "s1.json").read_text())
        self.assertEqual(snap_.get("startup"), {"tokens": 1000, "input": 100, "cache_write": 900})

    def test_render_sessions_startup_column(self):
        write(self.d, "tasks/1/cost/a.json", mk("a", 1.0, role="reviewer", startup={"tokens": 34154, "input": 154, "cache_write": 34000}))
        write(self.d, "tasks/1/cost/b.json", mk("b", 2.0, role="implementer"))
        md = render(self.d, "--sessions")
        rows = section(md, "Sessions")
        self.assertIn("Startup", rows[0])
        cols = [c.strip() for c in rows[0].strip("|").split("|")]
        i = cols.index("Startup")
        ra = next(r for r in rows if "| reviewer |" in r)
        rb = next(r for r in rows if "| implementer |" in r)
        self.assertEqual(ra.strip("|").split("|")[i].strip(), fc.fmt(34154))
        self.assertEqual(rb.strip("|").split("|")[i].strip(), "n/a")
        by = {s["role"]: s for s in self.cost_json(None, "--sessions")["sessions"]}
        self.assertEqual(by["reviewer"].get("startup"), 34154)
        self.assertIn("startup", by["implementer"])
        self.assertIsNone(by["implementer"]["startup"])

    def test_render_sessions_startup_invalid_is_na(self):
        write(self.d, "tasks/1/cost/a.json", mk("a", 1.0, role="reviewer", startup={"tokens": "34154"}))
        by = {s["role"]: s for s in self.cost_json(None, "--sessions")["sessions"]}
        self.assertIsNone(by["reviewer"]["startup"])

    def test_render_left_out_line(self):
        write(self.d, "tasks/1/cost/plain.json", mk("plain", 1.0))
        sm = self.cost_json()
        self.assertEqual(sm.get("before_bind"), {"sessions": 0, "requests": 0, "usd": 0})
        self.assertNotIn("Left out", (self.d / "cost.md").read_text())

        write(self.d, "tasks/1/cost/a.json", mk("a", 2.0, before_bind={"requests": 2, "usd": 1.5}))
        write(self.d, "tasks/1/cost/b.json", mk("b", 3.0, before_bind={"requests": 1, "usd": 0.25}))
        write(self.d, "tasks/1/cost/x.json", mk("x", 4.0, before_bind="x"))
        sm = self.cost_json()
        self.assertEqual(sm["before_bind"], {"sessions": 2, "requests": 3, "usd": 1.75})
        self.assertEqual(sm["total"], 10.0)
        md = (self.d / "cost.md").read_text()
        self.assertEqual([line for line in md.splitlines() if line.startswith("Left out")],
                         [f"Left out: 2 session(s) with usage before the FLOWY-BIND line (3 requests, {fc.USD}1.75); "
                          "it may belong to other work."])
        self.assertIn(f"API-equivalent total: {fc.USD}10.00", md)

    def test_output_tokens_do_not_count_toward_prompt_length(self):
        total, m = self.cost(("claude-haiku-5-5", {"input_tokens": 90000, "output_tokens": 20000}))
        self.assertNotIn("long_context", m["claude-haiku-5-5"])
        self.assertAlmostEqual(total, 0.019, delta=0.0001)


SLASH_FEATURE = ("<command-message>flowy-feature</command-message>\n"
                 "<command-name>/flowy-feature</command-name>\n<command-args>451</command-args>")


def command(name):
    return f"<command-name>{name}</command-name>\n<command-message>{name[1:]}</command-message>\n<command-args></command-args>"


class _BindCase(unittest.TestCase):
    """Helpers for tests of the `record` hook on a session that links itself with a FLOWY-BIND line."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.a = self.root / "feat-a"
        self.b = self.root / "feat-b"
        self.a.mkdir()
        self.b.mkdir()
        self.runs = 0
        self.clock = 0

    def stamp(self):
        self.clock += 1
        return f"2026-12-01T10:{self.clock // 60:02d}:{self.clock % 60:02d}.000Z"

    def user(self, content, ts=None, **extra):
        rec = {"type": "user", "timestamp": ts or self.stamp(), "message": {"role": "user", "content": content}, **extra}
        if ts == "":
            del rec["timestamp"]
        return rec

    def prompt(self, text, **extra):
        return self.user(text, **extra)

    def queued(self, text, mode="prompt", origin="human", **extra):
        return {"type": "attachment", "timestamp": self.stamp(),
                "attachment": {"type": "queued_command", "commandMode": mode, "origin": {"kind": origin}, "prompt": text},
                **extra}

    def req(self, rid, input_tokens, model="claude-sonnet-5-5", tools=(), content=None, ts=None, usage=None):
        """An assistant record; `ts=""` leaves the timestamp out; `tools` become tool_use blocks in the content."""
        msg = {"id": f"m{rid}", "model": model, "usage": usage or {"input_tokens": input_tokens, "output_tokens": 0}}
        if tools or content is not None:
            msg["content"] = (content or []) + [{"type": "tool_use", "id": f"u{rid}{n}", "name": t, "input": {"secret": "x"}}
                                                for n, t in enumerate(tools)]
        rec = {"type": "assistant", "timestamp": ts or self.stamp(), "requestId": f"r{rid}", "message": msg}
        if ts == "":
            del rec["timestamp"]
        return rec

    def bind(self, d, step="orchestrator", ts=None):
        return self.user([{"type": "tool_result", "tool_use_id": "t", "content": f"FLOWY-BIND={d} step={step}"}], ts=ts)

    def summary(self):
        return self.user("This session is being continued from a previous conversation.", isCompactSummary=True)

    def record(self, records, sub=(), env=None, sub_records=None):
        """Write the transcript (dicts, or raw lines) and run the hook on it."""
        def line(r):
            return (r if isinstance(r, str) else json.dumps(r)) + "\n"
        path = write(self.root, f"t{self.runs}.jsonl", "")
        path.write_bytes(b"".join(r + b"\n" if isinstance(r, bytes) else line(r).encode() for r in records))
        if sub:
            first = next(r["timestamp"] for r in records if isinstance(r, dict) and "timestamp" in r)
            write(self.root, f"t{self.runs}/subagents/x.jsonl", "".join(line({**r, "timestamp": first}) for r in sub))
        for name, (recs, meta) in (sub_records or {}).items():
            write(self.root, f"t{self.runs}/subagents/{name}.jsonl", "".join(line(r) for r in recs))
            if meta is not None:
                write(self.root, f"t{self.runs}/subagents/{name}.meta.json", json.dumps(meta))
        payload = json.dumps({"session_id": "s1", "transcript_path": str(path), "cwd": str(self.root),
                              "hook_event_name": "Stop"})
        clean = {k: v for k, v in os.environ.items() if k not in ("FLOWY_TASK_DIR", "FLOWY_STEP", "FLOWY_SPAWN")}
        with mock.patch.dict(os.environ, {**clean, "HOME": self.tmp.name, **(env or {})}, clear=True), \
                mock.patch.object(sys, "stdin", io.StringIO(payload)):
            fc.record()

    def fresh(self):
        """A new transcript and no snapshots, for the next subtest."""
        self.runs += 1
        for d in (self.a, self.b):
            (d / "cost" / "s1.json").unlink(missing_ok=True)

    def snapshot(self, d=None):
        return json.loads(((d or self.a) / "cost" / "s1.json").read_text())

    def tokens(self, d=None):
        return sum(m["input"] for m in self.snapshot(d)["models"].values())

    def files(self, d=None):
        return sorted(p.name for p in ((d or self.a) / "cost").glob("*"))


class BindTest(_BindCase):
    """The `record` hook for a session that links itself with a FLOWY-BIND line."""

    def test_bind_clean_session_counts_from_first_request(self):
        start = self.prompt(SLASH_FEATURE)
        first, second = self.req(1, 100), self.req(2, 200)
        self.record([start, first, second, second, self.bind(self.a), self.req(3, 400)], sub=[self.req(4, 1000)])
        snap = self.snapshot()
        self.assertEqual(self.tokens(), 1700)
        self.assertEqual(sum(m["messages"] for m in snap["models"].values()), 4)
        self.assertNotIn("before_bind", snap)
        self.assertEqual(snap["step"], "orchestrator")

    def test_bind_earlier_work_not_counted(self):
        for name, head in (("earlier prompt", lambda: [self.prompt("fix the typo"), self.req(1, 100)]),
                           ("compact summary", lambda: [self.summary()])):
            with self.subTest(name):
                self.fresh()
                self.record([*head(), self.prompt(SLASH_FEATURE), self.req(2, 200), self.bind(self.a), self.req(3, 400)])
                self.assertEqual(self.tokens(), 400)

    def test_bind_without_start_prompt_not_counted(self):
        self.record([self.prompt("look at the plan"), self.req(1, 100), self.bind(self.a), self.req(2, 400)])
        self.assertEqual(self.tokens(), 400)
        self.assertEqual(self.snapshot().get("before_bind", {}).get("requests"), 1)

    def test_bind_other_prompt_before_line_not_clean(self):
        for name, between in (("text prompt", lambda: self.prompt("also fix the typo")),
                              ("other arguments", lambda: self.prompt("/flowy-feature 999")),
                              ("model command", lambda: self.prompt(command("/model"))),
                              ("compact summary", self.summary),
                              ("queued prompt", lambda: self.queued("also fix the typo")),
                              ("queued blocks", lambda: self.queued([{"type": "text", "text": "also fix the typo"}]))):
            with self.subTest(name):
                self.fresh()
                self.record([self.prompt(SLASH_FEATURE), self.req(1, 100), between(), self.bind(self.a), self.req(2, 400)])
                self.assertEqual(self.tokens(), 400)

    def test_bind_two_features(self):
        records = [self.prompt(SLASH_FEATURE), self.req(1, 100), self.bind(self.a), self.req(2, 200)]
        self.record(records)
        self.assertEqual(self.tokens(self.a), 300)
        before = (self.a / "cost" / "s1.json").read_bytes()
        records += [self.bind(self.b), self.req(3, 400), self.bind(self.b), self.req(4, 800)]
        self.record(records)
        self.assertEqual((self.a / "cost" / "s1.json").read_bytes(), before)
        self.assertEqual(self.tokens(self.b), 1200)
        self.assertEqual(self.snapshot(self.b).get("before_bind", {}).get("requests"), 2)

    def test_bind_return_to_earlier_feature(self):
        self.record([self.prompt(SLASH_FEATURE), self.req(1, 100), self.bind(self.a), self.req(2, 200),
                     self.bind(self.b), self.req(3, 400), self.bind(self.a), self.req(4, 800)])
        self.assertEqual(self.tokens(), 800)
        self.assertEqual(self.snapshot().get("before_bind", {}).get("requests"), 3)

    def test_bind_repeated_line_same_feature(self):
        for name, head, want in (("clean", lambda: [], 700),
                                 ("not clean", lambda: [self.prompt("hi"), self.req(9, 50)], 600)):
            with self.subTest(name):
                self.fresh()
                self.record([*head(), self.prompt(SLASH_FEATURE), self.req(1, 100), self.bind(self.a), self.req(2, 200),
                             self.bind(self.a.name, step="other"), self.req(3, 400)])
                self.assertEqual(self.tokens(), want)
                self.assertEqual(self.snapshot()["step"], "other")

    def test_bind_start_prompt_forms(self):
        resume = "Read the Flowy resume skill at /x and the handoff at /y."
        for text, want in ((SLASH_FEATURE, 500), ("/flowy-feature 451", 500),
                           ("Run `/flowy-feature 451_x`; resume from state.md", 500), ("run /flowy-feature 451", 500),
                           (resume, 500), ([{"type": "text", "text": "/flowy-feature 451"}], 500),
                           ("/flowy-features 1", 400), ("why does /flowy-feature fail?", 400), ("/flowy-feature-x", 400)):
            with self.subTest(text=text):
                self.fresh()
                self.record([self.prompt(text), self.req(1, 100), self.bind(self.a), self.req(2, 400)])
                self.assertEqual(self.tokens(), want)

    def test_bind_ignores_non_prompts(self):
        records = [self.prompt(command("/clear")), self.prompt(command("/model")), self.prompt(command("/login")),
                   self.prompt("<local-command-stdout>ok</local-command-stdout>"),
                   self.prompt(SLASH_FEATURE), self.prompt("Base directory for this skill: /x", isMeta=True),
                   self.req(1, 100), self.prompt("[Request interrupted by user]"), self.prompt(SLASH_FEATURE),
                   self.prompt("<task-notification>done</task-notification>"), self.prompt("subagent task", isSidechain=True),
                   self.user([{"type": "tool_result", "tool_use_id": "t", "content": "ok"}]),
                   self.queued("from a peer", origin="peer", isMeta=True), self.queued("from a peer", origin="peer"),
                   self.queued("done", mode="task-notification"),
                   self.queued("<task-notification>done</task-notification>", mode="task-notification", origin="task-notification"),
                   self.bind(self.a), self.req(2, 400)]
        self.record(records)
        self.assertEqual(self.tokens(), 500)
        self.assertNotIn("before_bind", self.snapshot())

    def test_bind_left_out_in_snapshot(self):
        head = [self.prompt("hi"), self.req(1, 1000000), self.req(2, 7, model="gpt-9")]
        self.record([*head, self.bind(self.a), self.req(3, 400)], sub=[self.req(4, 500000)])
        snap = self.snapshot()
        self.assertEqual(snap.get("before_bind"), {"requests": 3, "usd": 3.0})
        self.assertEqual(snap["usd"], 0.0008)
        self.assertEqual(list(snap["models"]), ["claude-sonnet-5-5"])
        self.assertEqual(self.tokens(), 400)

        with self.subTest("only unpriced before the bind"):
            self.fresh()
            self.record([self.prompt("hi"), self.req(2, 7, model="gpt-9"), self.bind(self.a), self.req(3, 400)])
            self.assertEqual(self.snapshot().get("before_bind"), {"requests": 1, "usd": 0})

    def test_task_dir_env_ignores_bind(self):
        records = [self.prompt("hi"), self.req(1, 100), self.bind(self.b), self.req(2, 400)]
        self.record(records, env={"FLOWY_TASK_DIR": str(self.a)})
        self.assertEqual(self.tokens(self.a), 500)
        self.assertNotIn("before_bind", self.snapshot(self.a))
        self.assertFalse((self.b / "cost").exists())

        self.fresh()
        self.record([r for r in records if r != records[2]])
        self.assertEqual(list(self.root.glob("**/cost/*.json")), [])

    def test_bind_malformed_records(self):
        start, before = self.prompt(SLASH_FEATURE), self.req(1, 100)
        bad = ['{"type": "user", "usage": ',
               ["usage", "user"],
               {"type": "user", "timestamp": self.stamp(), "message": "usage"},
               {"type": "user", "timestamp": self.stamp(), "message": {"content": None, "usage": None, "role": "user"}},
               {"type": "user", "timestamp": self.stamp(), "message": {"content": ["usage", "user"]}},
               {"type": "attachment", "attachment": "queued_command", "usage": "user"},
               {"type": "attachment", "attachment": {"type": "queued_command", "commandMode": "prompt", "origin": "human",
                                                     "prompt": "usage"}, "message": {"role": "user", "usage": None}},
               self.queued(None, usage="user"), self.queued(["usage", "user"])]
        bad = [r if isinstance(r, str) else json.dumps(r) for r in bad]
        for line in bad:
            self.assertTrue('"queued_command"' in line or ('"usage"' in line and '"user"' in line), line)
        # a write cut inside a multi-byte character
        bad.append('{"type": "user", "usage": "\u044f'.encode()[:-1])
        self.record([start, before, *bad, self.bind(self.a), self.req(2, 400)])
        self.assertEqual(self.tokens(), 500)


STEPS = ("specs", "plan", "decompose", "orchestrator")
TOKEN_FIELDS = ("input", "output", "cache_read", "cache_write_5m", "cache_write_1h")


class PhaseTest(_BindCase):
    """`record` writes one snapshot per phase step and a row per request (feature 794)."""

    def phase(self, step, d=None):
        return json.loads(((d or self.a) / "cost" / f"s1.{step}.json").read_text())

    def phase_inputs(self, d=None):
        return {s: sum(m["input"] for m in self.phase(s, d)["models"].values())
                for s in STEPS if (self.a / "cost" / f"s1.{s}.json").exists()}

    def rows(self, d=None):
        path = (d or self.a) / "cost" / "s1.requests.jsonl"
        self.assertTrue(path.exists(), "no request rows file")
        text = path.read_text()
        return [json.loads(line) for line in text.splitlines()]

    def four_steps(self, sub_records=None, sub=()):
        recs = [self.prompt(SLASH_FEATURE), self.bind(self.a, "specs"), self.req(1, 100),
                self.bind(self.a, "plan"), self.req(2, 200), self.bind(self.a, "decompose"), self.req(3, 400),
                self.bind(self.a, "orchestrator"), self.req(4, 800)]
        return recs

    def test_phase_snapshot_per_step(self):
        self.record(self.four_steps())
        self.assertEqual(self.files(), ["s1.decompose.json", "s1.orchestrator.json", "s1.plan.json",
                                        "s1.requests.jsonl", "s1.specs.json"])
        self.assertEqual(self.phase_inputs(), {"specs": 100, "plan": 200, "decompose": 400, "orchestrator": 800})
        for step in STEPS:
            snap = self.phase(step)
            for key in ("session_id", "step", "models", "usd", "updated", "subagent_transcripts"):
                self.assertIn(key, snap, step)
            self.assertEqual((snap["session_id"], snap["step"]), ("s1", step))
        md = (self.a / "cost.md").read_text()
        table = section(md, "| Step")
        for step in STEPS:
            self.assertEqual(sum(1 for line in table if line.startswith(f"| {step} |")), 1, step)
        total = fc.summarize(self.a)["total"]
        self.assertGreater(total, 0)
        self.assertIn(f"tasks {fc.USD}0.00 + orchestrator {fc.USD}{total:.2f}", md)

    def test_phase_request_by_timestamp(self):
        t = lambda n: f"2026-12-01T11:00:{n:02d}.000Z"  # noqa: E731
        base = [self.prompt(SLASH_FEATURE, ts=t(0)), self.bind(self.a, "specs", ts=t(1)), self.req(1, 100, ts=t(2))]
        with self.subTest("request at exactly the bind time"):
            self.fresh()
            self.record([*base, self.bind(self.a, "plan", ts=t(10)), self.req(2, 200, ts=t(10)),
                         self.bind(self.a, "decompose", ts=t(20)), self.req(3, 400, ts=t(21))])
            self.assertEqual(self.phase_inputs(), {"specs": 100, "plan": 200, "decompose": 400})
        with self.subTest("request without timestamp"):
            self.fresh()
            self.record([*base, self.bind(self.a, "plan", ts=t(10)), self.req(2, 200, ts=t(11)),
                         self.req(3, 400, ts=""), self.bind(self.a, "decompose", ts=t(20)), self.req(4, 800, ts=t(21))])
            self.assertEqual(self.phase_inputs(), {"specs": 100, "plan": 600, "decompose": 800})
        with self.subTest("subagent request between binds"):
            self.fresh()
            self.record([*base, self.bind(self.a, "plan", ts=t(10)), self.req(2, 200, ts=t(11)),
                         self.bind(self.a, "decompose", ts=t(20)), self.req(3, 400, ts=t(21))],
                        sub_records={"agent-1": ([self.req(9, 1000, ts=t(15))], None)})
            self.assertEqual(self.phase_inputs(), {"specs": 100, "plan": 1200, "decompose": 400})

    def test_phase_sums_equal_single_snapshot(self):
        long_usage = {"input_tokens": 50000, "output_tokens": 2000, "cache_read_input_tokens": 40000,
                      "cache_creation": {"ephemeral_5m_input_tokens": 10000, "ephemeral_1h_input_tokens": 10000}}

        def records(step_of):
            return [self.prompt(SLASH_FEATURE), self.bind(self.a, step_of(0)), self.req(1, 100),
                    self.bind(self.a, step_of(1)), self.req(2, 200), self.req(5, 0, model="claude-haiku-5-5", usage=long_usage),
                    self.bind(self.a, step_of(2)), self.req(3, 400), self.bind(self.a, step_of(3)), self.req(4, 800)]
        subs = lambda: {"agent-1": ([self.req(9, 1000, ts="2026-12-01T10:00:05.000Z")], None)}  # noqa: E731
        self.record(records(lambda i: "orchestrator"), sub_records=subs())
        self.assertEqual(self.files(), ["s1.json", "s1.requests.jsonl"])
        single = self.snapshot()
        single_total = fc.summarize(self.a)["total"]
        self.fresh()
        for f in (self.a / "cost").glob("*"):
            f.unlink()
        self.record(records(lambda i: STEPS[i]), sub_records=subs())
        self.assertNotIn("s1.json", self.files())
        phases = [self.phase(s) for s in STEPS]
        self.assertEqual(set().union(*(p["models"] for p in phases)), set(single["models"]))
        for model, want in single["models"].items():
            got = [p["models"][model] for p in phases if model in p["models"]]
            for field in (*TOKEN_FIELDS, "messages"):
                self.assertEqual(sum(g[field] for g in got), want[field], (model, field))
            self.assertEqual(sum(g.get("long_context", {}).get("input", 0) for g in got),
                             want.get("long_context", {}).get("input", 0), model)
            self.assertAlmostEqual(sum(g["usd"] for g in got), want["usd"], delta=1e-4)
        self.assertIn("long_context", single["models"]["claude-haiku-5-5"])
        self.assertAlmostEqual(sum(p["usd"] for p in phases), single["usd"], delta=1e-4)
        self.assertAlmostEqual(fc.summarize(self.a)["total"], single_total, delta=1e-4)

    def test_phase_pre_bind_unknown_and_malformed(self):
        with self.subTest("clean session: before the first bind counts in its step"):
            self.fresh()
            self.record([self.prompt(SLASH_FEATURE), self.req(1, 100), self.bind(self.a, "specs"), self.req(2, 200),
                         self.bind(self.a, "plan"), self.req(3, 400)])
            self.assertEqual(self.phase_inputs(), {"specs": 300, "plan": 400})
            self.assertNotIn("before_bind", self.phase("specs"))
        with self.subTest("not clean: before_bind only on the earliest step"):
            self.fresh()
            self.record([self.prompt("hi"), self.req(1, 1000), self.bind(self.a, "specs"), self.req(2, 200),
                         self.bind(self.a, "plan"), self.req(3, 400)])
            self.assertEqual(self.phase_inputs(), {"specs": 200, "plan": 400})
            self.assertEqual(self.phase("specs")["before_bind"]["requests"], 1)
            self.assertNotIn("before_bind", self.phase("plan"))
        with self.subTest("unknown step is ignored"):
            self.fresh()
            self.record([self.prompt(SLASH_FEATURE), self.bind(self.a, "plan"), self.req(1, 100),
                         self.bind(self.a, "review"), self.req(2, 200), self.bind(self.a, "decompose"), self.req(3, 400)])
            self.assertEqual(self.phase_inputs(), {"plan": 300, "decompose": 400})
        with self.subTest("only unknown steps keep one file"):
            self.fresh()
            self.record([self.prompt(SLASH_FEATURE), self.bind(self.a, "review"), self.req(1, 100),
                         self.bind(self.a, "other"), self.req(2, 200)])
            self.assertEqual(self.files(), ["s1.json", "s1.requests.jsonl"])
            self.assertEqual(self.snapshot()["step"], "other")
            self.assertEqual(self.tokens(), 300)
        with self.subTest("malformed lines are skipped"):
            self.fresh()
            garbled = self.user([{"type": "tool_result", "tool_use_id": "t", "content": "FLOWY-BIND= step="}])
            self.record([self.prompt(SLASH_FEATURE), self.bind(self.a, "specs"), self.req(1, 100), '{"type": "assistant", "usage": ',
                         garbled, self.bind(self.a, "plan"), self.req(2, 200)])
            self.assertEqual(self.phase_inputs(), {"specs": 100, "plan": 200})
        with self.subTest("bind to another feature restarts counting"):
            self.fresh()
            for f in (self.a / "cost").glob("*"):
                f.unlink()
            self.record([self.prompt(SLASH_FEATURE), self.bind(self.b, "specs"), self.req(1, 100),
                         self.bind(self.b, "plan"), self.req(2, 200), self.bind(self.a, "specs"), self.req(3, 400),
                         self.bind(self.a, "plan"), self.req(4, 800)])
            self.assertEqual(self.phase_inputs(), {"specs": 400, "plan": 800})
            self.assertFalse((self.b / "cost").exists() and any((self.b / "cost").glob("s1.*.json")))

    def test_phase_single_step_keeps_one_file(self):
        with self.subTest("one distinct step removes stale phase files"):
            self.fresh()
            cost = self.a / "cost"
            cost.mkdir(exist_ok=True)
            for step in ("plan", "planning"):
                (cost / f"s1.{step}.json").write_text(json.dumps({"session_id": "s1", "step": step, "models": {}, "usd": 0}))
            self.record([self.prompt(SLASH_FEATURE), self.bind(self.a), self.req(1, 100), self.bind(self.a), self.req(2, 200)])
            self.assertEqual(self.files(), ["s1.json", "s1.requests.jsonl"])
            self.assertEqual(self.tokens(), 300)
        with self.subTest("task session is never split"):
            self.fresh()
            self.a.joinpath("cost", "s1.json").unlink(missing_ok=True)
            (self.a / "cost" / "s1.specs.json").write_text(json.dumps({"session_id": "s1", "step": "specs", "models": {}, "usd": 0}))
            self.record([self.prompt("hi"), self.bind(self.b, "specs"), self.req(1, 100), self.bind(self.b, "plan"), self.req(2, 200)],
                        env={"FLOWY_TASK_DIR": str(self.a), "FLOWY_STEP": "implement"})
            self.assertEqual(self.files(), ["s1.json", "s1.requests.jsonl"])
            self.assertEqual(self.snapshot()["step"], "implement")
            self.assertEqual(self.tokens(), 300)

    def test_phase_return_rerun_and_stale(self):
        def contents():
            out = {}
            for name in self.files():
                if name.endswith(".json"):
                    snap = json.loads((self.a / "cost" / name).read_text())
                    snap.pop("updated")
                    out[name] = snap
                else:
                    out[name] = (self.a / "cost" / name).read_text()
            return out
        records = [self.prompt(SLASH_FEATURE), self.bind(self.a, "specs"), self.req(1, 100), self.bind(self.a, "plan"),
                   self.req(2, 200), self.bind(self.a, "specs"), self.req(3, 400)]
        self.record(records)
        self.assertEqual(self.phase_inputs(), {"specs": 500, "plan": 200})
        first = contents()
        self.record(records)
        self.assertEqual(contents(), first)
        resumed = [*records, self.bind(self.a, "specs")]
        self.record(resumed)
        self.assertEqual(contents(), first)
        with self.subTest("a step without requests loses its file"):
            full = [self.prompt(SLASH_FEATURE), self.bind(self.a, "specs"), self.req(1, 100), self.bind(self.a, "plan"),
                    self.req(2, 200), self.bind(self.a, "decompose"), self.req(3, 400)]
            self.record(full)
            self.assertEqual(self.phase_inputs(), {"specs": 100, "plan": 200, "decompose": 400})
            self.record(full[:-1])
            self.assertEqual(self.phase_inputs(), {"specs": 100, "plan": 200})
            self.assertFalse((self.a / "cost" / "s1.decompose.json").exists())

    def test_request_rows(self):
        head = [self.prompt(SLASH_FEATURE), self.bind(self.a, "specs"), self.req(1, 100), self.bind(self.a, "plan")]
        first = self.req(7, 50, tools=("Bash",), usage={"input_tokens": 50, "output_tokens": 5, "cache_read_input_tokens": 7,
                                                        "cache_creation": {"ephemeral_5m_input_tokens": 3,
                                                                           "ephemeral_1h_input_tokens": 4}})
        second = {**first, "timestamp": self.stamp(), "message": {**first["message"], "content": [
            {"type": "tool_use", "id": "u72", "name": "Read", "input": {"file_path": "/secret"}}]}}
        records = [*head, first, second, self.bind(self.a, "decompose"), self.req(3, 400, content=[{"type": "text", "text": "PROMPTTEXT"}]),
                   self.bind(self.a, "orchestrator"), self.req(4, 800), self.req(6, 9, model="gpt-9")]
        late = "2026-12-01T10:59:00.000Z"
        self.record(records, sub_records={"agent-1": ([self.req(8, 1000, ts=late)], {"agentType": "implementer"}),
                                          "agent-2": ([self.req(10, 2000, ts=late)], None)})
        rows = self.rows()
        self.assertEqual(len(rows), 7)
        keys = ["ts", "phase", "model", "input", "output", "cache_read", "cache_write", "usd", "agent", "tools"]
        for row in rows:
            self.assertEqual(sorted(row), sorted(keys))
        dup = [r for r in rows if r["input"] == 50]
        self.assertEqual(len(dup), 1)
        self.assertEqual((dup[0]["tools"], dup[0]["cache_write"], dup[0]["phase"]), (["Bash", "Read"], 7, "plan"))
        self.assertEqual({r["agent"] for r in rows}, {"main", "implementer", "unknown"})
        self.assertEqual({r["agent"] for r in rows if r["input"] == 1000}, {"implementer"})
        self.assertEqual({r["agent"] for r in rows if r["input"] == 2000}, {"unknown"})
        self.assertIsNone(next(r for r in rows if r["model"] == "gpt-9")["usd"])
        text = (self.a / "cost" / "s1.requests.jsonl").read_text()
        for secret in ("PROMPTTEXT", "/secret", "file_path"):
            self.assertNotIn(secret, text)
        for step in STEPS:
            snap = self.phase(step)
            for model, t in snap["models"].items():
                mine = [r for r in rows if r["phase"] == step and r["model"] == model]
                self.assertEqual(len(mine), t["messages"], (step, model))
                for src, dst in (("input", "input"), ("output", "output"), ("cache_read", "cache_read")):
                    self.assertEqual(sum(r[src] for r in mine), t[dst], (step, model, src))
                self.assertEqual(sum(r["cache_write"] for r in mine), t["cache_write_5m"] + t["cache_write_1h"])
                self.assertAlmostEqual(sum(r["usd"] or 0 for r in mine), t["usd"] or 0, delta=1e-4)
        self.assertEqual(len(fcr.load_snapshots(self.a)), 5)


    def test_rows_reconcile_with_many_requests(self):
        records = [self.prompt(SLASH_FEATURE), self.bind(self.a, "specs")]
        records += [self.req(n, 1234, model="claude-haiku-5-5") for n in range(100)]
        records += [self.bind(self.a, "plan")] + [self.req(200 + n, 24) for n in range(4)]
        self.record(records)
        rows = self.rows()
        for step in ("specs", "plan"):
            snap = self.phase(step)
            for model, t in snap["models"].items():
                mine = [r["usd"] for r in rows if r["phase"] == step and r["model"] == model]
                self.assertAlmostEqual(sum(mine), t["usd"], delta=1e-4, msg=(step, model))

    def test_phase_usd_adds_up_to_unsplit_price(self):
        steps = ("specs", "plan", "decompose", "orchestrator")
        records = [self.prompt(SLASH_FEATURE)]
        for n, step in enumerate(steps):
            records += [self.bind(self.a, step), self.req(n, 24)]
        self.record(records)
        phased = sum(self.phase(step)["usd"] for step in steps)
        self.fresh()
        self.record([self.prompt(SLASH_FEATURE), self.bind(self.a, "orchestrator")] + [self.req(n, 24) for n in range(4)])
        self.assertAlmostEqual(phased, self.snapshot()["usd"], places=9)
        self.assertGreater(phased, 0)

    def test_phase_unstamped_request_inherits_after_since(self):
        self.record([self.prompt("hi"), self.req(1, 1000), self.bind(self.a, "specs"), self.req(2, 100),
                     self.bind(self.a, "plan"), self.req(3, 200), self.req(4, 400, ts="")])
        self.assertEqual(self.phase("plan")["models"]["claude-sonnet-5-5"]["input"], 600)
        self.assertEqual(self.phase("specs")["before_bind"]["requests"], 1)

    def test_rows_tools_from_records_without_usage(self):
        head = [self.prompt(SLASH_FEATURE), self.bind(self.a, "specs"), self.req(1, 100), self.bind(self.a, "plan")]
        counted = self.req(7, 50, tools=("Bash",))
        before = {**counted, "message": {k: v for k, v in counted["message"].items() if k != "usage"} | {
            "content": [{"type": "tool_use", "id": "p1", "name": "Glob", "input": {}}]}}
        after = {**before, "message": {**before["message"], "content": [
            {"type": "tool_use", "id": "p2", "name": "Read", "input": {}},
            {"type": "tool_use", "id": ["bad"], "name": "Grep", "input": {}}]}}
        dup = {**counted, "message": {**counted["message"], "content": [
            {"type": "tool_use", "name": "Edit", "input": {}}]}}
        self.record([*head, before, counted, after, dup, dup])
        row = next(r for r in self.rows() if r["input"] == 50)
        self.assertEqual(row["tools"], ["Glob", "Bash", "Read", "Grep", "Edit"])

    def test_phase_split_removes_total_and_keeps_no_lock_file(self):
        self.record([self.prompt(SLASH_FEATURE), self.bind(self.a, "orchestrator"), self.req(1, 100)])
        self.record([self.prompt(SLASH_FEATURE), self.bind(self.a, "specs"), self.req(1, 100),
                     self.bind(self.a, "plan"), self.req(2, 200)])
        self.assertEqual(self.files(), ["s1.plan.json", "s1.requests.jsonl", "s1.specs.json"])


MAPPED = {"implementer": ("implement", "implementer"), "template-implementer": ("implement", "implementer"),
          "fixer": ("validate-fixer", "fixer"), "pr-fixer": ("pr-fix", "fixer"),
          "code-reviewer": ("review", "code_reviewer"), "security-reviewer": ("review", "code_reviewer"),
          "verifier": ("review-verify", "verifier")}
LONG_USAGE = {"input_tokens": 50000, "output_tokens": 2000, "cache_read_input_tokens": 40000,
              "cache_creation": {"ephemeral_5m_input_tokens": 10000, "ephemeral_1h_input_tokens": 10000}}


class SubagentStepTest(_BindCase):
    """`record` splits the cost of mapped subagents into their own steps and roles (feature 162)."""

    ENV = lambda self: {"FLOWY_TASK_DIR": str(self.a), "FLOWY_STEP": "task-coordinator"}  # noqa: E731

    def subs(self):
        """One transcript per agent type of the table, each with its own input size (a power of two)."""
        out, n = {}, 1
        for i, kind in enumerate(MAPPED):
            n = 1000 * 2 ** i
            out[f"agent-{kind}"] = ([self.req(100 + i, n)], {"agentType": kind})
        return out

    def step_file(self, step):
        return json.loads((self.a / "cost" / f"s1.{step}.json").read_text())

    def inputs(self, snap):
        return sum(m["input"] for m in snap["models"].values())

    def clear(self):
        for f in (self.a / "cost").glob("*"):
            f.unlink()

    def test_subagent_steps_get_own_rows(self):
        self.record([self.prompt("hi"), self.req(1, 100)], sub_records=self.subs(), env=self.ENV())
        steps = ("task-coordinator", "implement", "validate-fixer", "pr-fix", "review", "review-verify")
        self.assertEqual(self.files(), sorted([*(f"s1.{s}.json" for s in steps), "s1.requests.jsonl"]))
        want = {"task-coordinator": 100, "implement": 1000 + 2000, "validate-fixer": 4000, "pr-fix": 8000,
                "review": 16000 + 32000, "review-verify": 64000}
        for step, tokens in want.items():
            snap = self.step_file(step)
            self.assertEqual((snap["step"], self.inputs(snap)), (step, tokens), step)
        roles = {"implement": "implementer", "validate-fixer": "fixer", "pr-fix": "fixer", "review": "code_reviewer",
                 "review-verify": "verifier"}
        for step, role in roles.items():
            snap = self.step_file(step)
            self.assertEqual((snap.get("role"), snap.get("subagent")), (role, True), step)
        parent = self.step_file("task-coordinator")
        self.assertNotIn("role", parent)
        self.assertNotIn("subagent", parent)
        self.assertEqual(getattr(fc, "AGENT_STEPS", None), MAPPED)
        sm = fc.summarize(self.a)
        fc.render(self.a, False, sm)
        md = (self.a / "cost.md").read_text()
        by_step = {r["step"]: r for r in sm["by_step"]}
        self.assertEqual({s: r["tokens"] for s, r in by_step.items()}, want)
        for step in steps:
            self.assertEqual(sum(1 for line in section(md, "| Step") if line.startswith(f"| {step} |")), 1, step)
        by_role = {r["role"]: r for r in sm["by_role"]}
        self.assertEqual(by_role["implementer"]["tokens"], 3000)
        self.assertEqual(by_role["fixer"]["tokens"], 12000)
        self.assertEqual(by_role["code_reviewer"]["tokens"], 48000)
        self.assertEqual(by_role["verifier"]["tokens"], 64000)
        for role in ("implementer", "fixer", "code_reviewer", "verifier"):
            self.assertEqual(by_role[role]["sessions"], 1, role)
            self.assertEqual(sum(1 for line in section(md, "| Role") if line.startswith(f"| {role} |")), 1, role)

    def test_subagent_split_sums_equal_single(self):
        def subs():
            out = self.subs()
            out["agent-implementer"] = ([self.req(300, 0, model="claude-haiku-5-5", usage=LONG_USAGE)],
                                        {"agentType": "implementer"})
            return out
        records = [self.prompt("hi"), self.req(1, 100), self.req(2, 0, model="claude-haiku-5-5", usage=LONG_USAGE)]
        self.record(records, sub_records=subs(), env=self.ENV())
        split = [json.loads(p.read_text()) for p in sorted((self.a / "cost").glob("s1.*.json"))]
        self.assertGreater(len(split), 1)
        split_total = fc.summarize(self.a)["total"]
        self.fresh()
        self.clear()
        self.record(records, sub_records={k: (v[0], None) for k, v in subs().items()}, env=self.ENV())
        self.assertEqual(self.files(), ["s1.json", "s1.requests.jsonl"])
        single = self.snapshot()
        self.assertIn("long_context", single["models"]["claude-haiku-5-5"])
        self.assertEqual(set().union(*(p["models"] for p in split)), set(single["models"]))
        for model, want in single["models"].items():
            got = [p["models"][model] for p in split if model in p["models"]]
            for field in (*TOKEN_FIELDS, "messages"):
                self.assertEqual(sum(g[field] for g in got), want[field], (model, field))
            self.assertEqual(sum(g.get("long_context", {}).get("input", 0) for g in got),
                             want.get("long_context", {}).get("input", 0), model)
            self.assertAlmostEqual(sum(g["usd"] for g in got), want["usd"], delta=1e-4)
        self.assertAlmostEqual(sum(p["usd"] for p in split), single["usd"], delta=1e-4)
        self.assertAlmostEqual(split_total, fc.summarize(self.a)["total"], delta=1e-4)

    def test_unmapped_or_bad_meta_stays_in_parent(self):
        write(self.root, "t0/subagents/agent-bad.meta.json", '{"agentType": ')
        write(self.root, "t0/subagents/agent-list.meta.json", '["fixer"]')
        subs = {"agent-locator": ([self.req(10, 1)], {"agentType": "locator"}),
                "agent-plan": ([self.req(11, 2)], {"agentType": "plan-reviewer"}),
                "agent-old": ([self.req(12, 4)], {"agentType": "reviewer"}),
                "agent-general": ([self.req(13, 8)], {"agentType": "general-purpose"}),
                "agent-none": ([self.req(14, 16)], None),
                "agent-bad": ([self.req(15, 32)], None),
                "agent-list": ([self.req(16, 64)], None),
                # a mapped agent whose transcript has no billable request
                "agent-fixer": ([self.prompt("fix it")], {"agentType": "fixer"})}
        self.record([self.prompt("hi"), self.req(1, 128)], sub_records=subs, env=self.ENV())
        self.assertEqual(self.files(), ["s1.json", "s1.requests.jsonl"])
        snap = self.snapshot()
        self.assertEqual(snap["step"], "task-coordinator")
        self.assertNotIn("subagent", snap)
        self.assertEqual(self.tokens(), 255)
        self.assertEqual(getattr(fc, "AGENT_STEPS", None), MAPPED)

    def test_subagent_step_with_phases(self):
        t = lambda n: f"2026-12-01T11:00:{n:02d}.000Z"  # noqa: E731
        records = [self.prompt("hi", ts=t(0)), self.req(1, 1000, ts=t(1)), self.bind(self.a, "plan", ts=t(10)),
                   self.req(2, 200, ts=t(11)), self.bind(self.a, "orchestrator", ts=t(20)), self.req(3, 400, ts=t(21))]
        subs = {"agent-1": ([self.req(9, 3000, ts=t(25))], {"agentType": "implementer"}),
                "agent-2": ([self.req(7, 700, ts=t(13))], {"agentType": "implementer"}),
                "agent-3": ([self.req(8, 5000, ts=t(12))], {"agentType": "locator"})}
        self.record(records, sub_records=subs)
        self.assertEqual(self.files(), ["s1.implement.json", "s1.orchestrator.json", "s1.plan.json", "s1.requests.jsonl"])
        plan, orch, impl = (json.loads((self.a / "cost" / f"s1.{s}.json").read_text())
                            for s in ("plan", "orchestrator", "implement"))
        self.assertEqual((self.inputs(plan), self.inputs(orch), self.inputs(impl)), (5200, 400, 3700))
        self.assertEqual((impl.get("role"), impl.get("subagent")), ("implementer", True))
        self.assertNotIn("subagent", plan)
        self.assertEqual(plan["before_bind"]["requests"], 1)
        for other in (orch, impl):
            self.assertNotIn("before_bind", other)
            self.assertNotIn("startup", other)
        rows = [json.loads(x) for x in (self.a / "cost" / "s1.requests.jsonl").read_text().splitlines()]
        self.assertEqual({r["input"]: r["phase"] for r in rows if r["agent"] != "main"},
                         {3000: "implement", 700: "implement", 5000: "plan"})

    def test_split_spawn_counted_once(self):
        def run(unpriced):
            self.clear()
            write(self.a, ".run/sessions.jsonl", "".join(json.dumps(e) + "\n" for e in (
                {"spawn": "c-1", "name": "coord", "step": "task-coordinator", "provider": "claude", "model": "m"},
                {"spawn": "i-1", "name": "impl", "step": "implement", "role": "implementer", "provider": "claude",
                 "model": "m"})))
            bad = {"model": "gpt-9", "usd": None} if unpriced else {}
            write(self.a, "cost/c.task-coordinator.json", mk("c", 1.0, "task-coordinator", spawn="c-1"))
            write(self.a, "cost/c.implement.json", mk("c", bad.get("usd", 1.0), "implement", spawn="c-1",
                                                      role="implementer", subagent=True,
                                                      **({"model": "gpt-9"} if unpriced else {})))
            write(self.a, "cost/c.review.json", mk("c", 1.0, "review", spawn="c-1", role="code_reviewer", subagent=True))
            write(self.a, "cost/i.json", mk("i", 1.0, "implement", spawn="i-1", role="implementer"))
            sm = fc.summarize(self.a)
            fc.render(self.a, False, sm)
            return sm, (self.a / "cost.md").read_text()
        sm, md = run(False)
        self.assertEqual(sm["coverage"]["claude"], {"spawned": 2, "counted": 2, "priced": 2, "unpriced": 0, "partial": 0})
        self.assertNotIn("Untracked", md)
        self.assertIn("| claude | 2 | 2 | 2 | 0 | 0 |", md)
        roles = {line.split("|")[1].strip(): [c.strip() for c in line.split("|")[2:-1]] for line in section(md, "| Role")}
        self.assertEqual(roles["implementer"][0], "1 / 1 + 1 subagent")
        self.assertEqual(roles["code_reviewer"][0], "1")
        self.assertEqual(roles["task-coordinator"][0], "1 / 1")
        sm, md = run(True)
        self.assertEqual(sm["coverage"]["claude"], {"spawned": 2, "counted": 2, "priced": 1, "unpriced": 1, "partial": 0})
        self.assertNotIn("Untracked", md)

    def test_subagent_split_rerun(self):
        cost = self.a / "cost"
        cost.mkdir(parents=True)
        (cost / "s1.json").write_text(mk("s1", 9.0, "task-coordinator"))
        records = [self.prompt("hi"), self.req(1, 100)]
        self.record(records, sub_records=self.subs(), env=self.ENV())
        names = self.files()
        total = fc.summarize(self.a)["total"]
        tokens = sum(self.inputs(json.loads(p.read_text())) for p in cost.glob("s1.*.json"))
        self.assertNotIn("s1.json", names)
        self.assertEqual(sorted(n for n in names if n != "s1.requests.jsonl"),
                         sorted(f"s1.{s}.json" for s in ("task-coordinator", "implement", "validate-fixer", "pr-fix",
                                                          "review", "review-verify")))
        self.assertEqual(tokens, 100 + sum(1000 * 2 ** i for i in range(len(MAPPED))))
        self.record(records, sub_records=self.subs(), env=self.ENV())
        self.assertEqual(self.files(), names)
        self.assertEqual(fc.summarize(self.a)["total"], total)
        self.assertEqual(sum(self.inputs(json.loads(p.read_text())) for p in cost.glob("s1.*.json")), tokens)

    def test_only_mapped_step_keeps_single_file(self):
        self.record([self.prompt("hi")], sub_records={"agent-1": ([self.req(5, 900)], {"agentType": "implementer"})},
                    env=self.ENV())
        self.assertEqual(self.files(), ["s1.json", "s1.requests.jsonl"])
        snap = self.snapshot()
        self.assertEqual((snap["step"], snap.get("role"), snap.get("subagent")), ("implement", "implementer", True))
        self.assertEqual(self.tokens(), 900)

    def test_by_stage_has_subagent_review_cost(self):
        task = self.root / "feat" / "tasks" / "1"
        task.mkdir(parents=True)
        add_finding(self.root / "feat", stage="review-r1", reviewer="r", severity="major", status="accepted")
        self.record([self.prompt("hi"), self.req(1, 100)],
                    sub_records={"agent-1": ([self.req(5, 1000000)], {"agentType": "code-reviewer"})},
                    env={"FLOWY_TASK_DIR": str(task), "FLOWY_STEP": "task-coordinator"})
        row = next(line for line in section((task / "cost.md").read_text(), "| Stage") if line.startswith("| review |"))
        cells = [c.strip() for c in row.strip("|").split("|")]
        self.assertEqual(cells[6], "2.00")


class BackfillTest(_BindCase):
    """`flowy-cost.py backfill` splits an old orchestrator snapshot at the first task event (feature 794)."""

    CUT = "2026-12-01T10:00:10+00:00"

    def setUp(self):
        super().setUp()
        self.home = self.root / "home"
        self.proj = self.home / ".claude" / "projects" / "p"
        self.proj.mkdir(parents=True)

    def t(self, n):
        return f"2026-12-01T10:00:{n:02d}.000Z"

    def make(self, sid="s1", sub=True):
        """Record a genuine single-step session: 1 request before the bind, 2 before the cut, 3 + a subagent after."""
        recs = [self.prompt("look at the plan", ts=self.t(0)), self.req(0, 100, ts=self.t(1)),
                self.bind(self.a, ts=self.t(2)), self.req(1, 10, ts=self.t(3)), self.req(2, 20, ts=self.t(4)),
                self.req(3, 40, ts=self.t(11)), self.req(4, 80, ts=self.t(12)), self.req(5, 160, ts=self.t(13))]
        path = self.proj / f"{sid}.jsonl"
        path.write_text("".join(json.dumps(r) + "\n" for r in recs))
        if sub:
            write(self.proj, f"{sid}/subagents/x.jsonl", json.dumps(self.req(6, 320, ts=self.t(14))) + "\n")
        payload = json.dumps({"session_id": sid, "transcript_path": str(path), "cwd": str(self.root),
                              "hook_event_name": "Stop"})
        clean = {k: v for k, v in os.environ.items() if k not in ("FLOWY_TASK_DIR", "FLOWY_STEP", "FLOWY_SPAWN")}
        with mock.patch.dict(os.environ, {**clean, "HOME": str(self.home)}, clear=True), \
                mock.patch.object(sys, "stdin", io.StringIO(payload)):
            fc.record()

    def event(self, ts=None):
        write(self.a, "events.jsonl", json.dumps({"ts": ts or self.CUT, "type": "x"}) + "\n")

    def cost(self, name):
        return self.a / "cost" / name

    def load(self, name):
        return json.loads(self.cost(name).read_text())

    def blobs(self):
        return {p.name: p.read_bytes() for p in sorted((self.a / "cost").glob("*"))}

    def inputs(self, snap):
        return sum(m["input"] for m in snap["models"].values())

    def test_backfill_total_usd_must_match(self):
        self.make()
        self.event()
        old = self.load("s1.json")
        old["usd"] = round(old["usd"] + 0.0002, 4)
        self.cost("s1.json").write_text(json.dumps(old))
        self.assertEqual(fc.backfill(self.a, home=self.home), [("s1", "sum differs")])

    def test_backfill_numeric_timestamp_does_not_abort_other_sessions(self):
        self.make()
        self.make("s2", sub=False)
        self.event()
        with open(self.proj / "s1.jsonl", "a") as f:
            f.write(json.dumps({**self.req(9, 5), "timestamp": 12345}) + "\n")
        got = dict(fc.backfill(self.a, home=self.home))
        self.assertEqual(got["s2"], "split")
        self.assertIn("s1", got)

    def test_backfill_recovers_interrupted_commit(self):
        self.make()
        self.event()
        self.cost("s1.json").replace(self.cost("s1.json.bak"))
        self.cost("s1.planning.json").write_text("{}")
        self.assertEqual(fc.backfill(self.a, home=self.home), [("s1", "split")])
        self.assertFalse(self.cost("s1.json.bak").exists())
        self.assertEqual(self.inputs(self.load("s1.planning.json")), 30)

    def test_backfill_splits_at_first_event(self):
        self.make()
        self.event()
        old = self.load("s1.json")
        old.update({"startup": {"tokens": 5}, "spawn": "x"})
        self.cost("s1.json").write_text(json.dumps(old))
        total = fc.summarize(self.a)["total"]
        got = fc.backfill(self.a, home=self.home)
        self.assertEqual(got, [("s1", "split")])
        self.assertFalse(self.cost("s1.json").exists())
        planning, run = self.load("s1.planning.json"), self.load("s1.orchestrator.json")
        self.assertEqual((planning["step"], run["step"]), ("planning", "orchestrator"))
        self.assertEqual(self.inputs(planning), 30)
        self.assertEqual(self.inputs(run), 600)
        self.assertEqual(sum(m["messages"] for m in planning["models"].values()), 2)
        self.assertEqual(sum(m["messages"] for m in run["models"].values()), 4)
        for model, m in old["models"].items():
            for key in (*fc.FIELDS, "messages"):
                self.assertEqual(planning["models"].get(model, {}).get(key, 0) + run["models"].get(model, {}).get(key, 0),
                                 m[key], key)
        self.assertAlmostEqual(planning["usd"] + run["usd"], old["usd"], delta=1e-4)
        for snap in (planning, run):
            self.assertEqual(snap["spawn"], "x")
            self.assertEqual(snap["session_id"], "s1")
        self.assertEqual(planning["startup"], {"tokens": 5})
        self.assertEqual(planning["before_bind"], old["before_bind"])
        self.assertNotIn("startup", run)
        self.assertNotIn("before_bind", run)
        self.assertAlmostEqual(fc.summarize(self.a)["total"], total, delta=1e-4)
        rows = [json.loads(line) for line in self.cost("s1.requests.jsonl").read_text().splitlines()]
        self.assertEqual([r["phase"] for r in rows].count("planning"), 2)
        self.assertEqual([r["phase"] for r in rows].count("orchestrator"), 4)
        self.assertTrue(all(r["phase"] == "planning" for r in rows if r["ts"] < "2026-12-01T10:00:10"))
        before = self.blobs()
        self.assertEqual(fc.backfill(self.a, home=self.home), [("s1", "phase files")])
        self.assertEqual(self.blobs(), before)

    def test_backfill_first_task_start_without_events(self):
        self.make()
        write_state(self.a, {"tasks": {"1": {"run": {"started": self.CUT}}}})
        self.assertEqual(fc.backfill(self.a, home=self.home), [("s1", "split")])
        self.assertEqual(self.inputs(self.load("s1.planning.json")), 30)
        self.assertEqual(self.inputs(self.load("s1.orchestrator.json")), 600)
        self.assertFalse(self.cost("s1.json").exists())

    def test_backfill_skips_with_reason(self):
        with self.subTest("no transcript"):
            self.make()
            self.event()
            (self.proj / "s1.jsonl").unlink()
            before = self.blobs()
            self.assertEqual(fc.backfill(self.a, home=self.home), [("s1", "no transcript")])
            self.assertEqual(self.blobs(), before)
        with self.subTest("no split point"):
            self.make()
            (self.a / "events.jsonl").unlink()
            before = self.blobs()
            self.assertEqual(fc.backfill(self.a, home=self.home), [("s1", "no split point")])
            self.assertEqual(self.blobs(), before)
        with self.subTest("phase files"):
            self.event()
            write(self.a, "cost/s1.plan.json", json.dumps({"session_id": "s1", "step": "plan", "models": {}}))
            before = self.blobs()
            self.assertEqual(fc.backfill(self.a, home=self.home), [("s1", "phase files")])
            self.assertEqual(self.blobs(), before)
            self.cost("s1.plan.json").unlink()
        with self.subTest("sum differs"):
            old = self.load("s1.json")
            for m in old["models"].values():
                m["input"] += 7
            self.cost("s1.json").write_text(json.dumps(old))
            before = self.blobs()
            self.assertEqual(fc.backfill(self.a, home=self.home), [("s1", "sum differs")])
            self.assertEqual(self.blobs(), before)
        with self.subTest("other snapshots untouched and not listed"):
            for name in ("s2.json", "s3.json"):
                write(self.a, f"cost/{name}", json.dumps({"session_id": name[:2], "step": "review", "models": {}}))
            write(self.a, "tasks/1/cost/s4.json", json.dumps({"session_id": "s4", "step": "orchestrator", "models": {}}))
            before = self.blobs()
            task_before = (self.a / "tasks/1/cost/s4.json").read_bytes()
            got = fc.backfill(self.a, home=self.home)
            self.assertEqual([sid for sid, _ in got], ["s1"])
            self.assertEqual(self.blobs(), before)
            self.assertEqual((self.a / "tasks/1/cost/s4.json").read_bytes(), task_before)

    def test_backfill_cli_exit_zero(self):
        (self.a / "cost").mkdir()
        write(self.a, "cost/s2.json", json.dumps({"session_id": "s2", "step": "review", "models": {}}))
        before = self.blobs()
        r = subprocess.run([sys.executable, str(BIN / "flowy-cost.py"), "backfill", str(self.a)],
                           capture_output=True, text=True, env={**os.environ, "HOME": str(self.home)})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("nothing to backfill", r.stdout)
        self.assertEqual(self.blobs(), before)


class FindingsVerdictTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)

    def add(self, *extra):
        return subprocess.run([str(BIN / "flowy-findings"), "add", str(self.d), "--stage", "review-r1", "--reviewer", "r",
                               "--severity", "major", "--status", "dropped", *extra], capture_output=True, text=True)

    def rows(self):
        path = self.d / "findings.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    def test_verdict_recorded_and_validated(self):
        r = self.add("--verdict", "refuted")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([row.get("verdict") for row in self.rows()], ["refuted"])

        r = self.add("--verdict", "maybe")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(len(self.rows()), 1)

        r = self.add()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("verdict", self.rows()[-1])


if __name__ == "__main__":
    unittest.main()
