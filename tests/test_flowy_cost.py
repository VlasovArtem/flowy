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


class BindTest(unittest.TestCase):
    """The `record` hook for a session that links itself with a FLOWY-BIND line."""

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

    def user(self, content, **extra):
        return {"type": "user", "timestamp": self.stamp(), "message": {"role": "user", "content": content}, **extra}

    def prompt(self, text, **extra):
        return self.user(text, **extra)

    def queued(self, text, mode="prompt", origin="human", **extra):
        return {"type": "attachment", "timestamp": self.stamp(),
                "attachment": {"type": "queued_command", "commandMode": mode, "origin": {"kind": origin}, "prompt": text},
                **extra}

    def req(self, rid, input_tokens, model="claude-sonnet-5-5"):
        return {"type": "assistant", "timestamp": self.stamp(), "requestId": f"r{rid}",
                "message": {"id": f"m{rid}", "model": model, "usage": {"input_tokens": input_tokens, "output_tokens": 0}}}

    def bind(self, d, step="orchestrator"):
        return self.user([{"type": "tool_result", "tool_use_id": "t", "content": f"FLOWY-BIND={d} step={step}"}])

    def summary(self):
        return self.user("This session is being continued from a previous conversation.", isCompactSummary=True)

    def record(self, records, sub=(), env=None):
        """Write the transcript (dicts, or raw lines) and run the hook on it."""
        def line(r):
            return (r if isinstance(r, str) else json.dumps(r)) + "\n"
        path = write(self.root, f"t{self.runs}.jsonl", "")
        path.write_bytes(b"".join(r + b"\n" if isinstance(r, bytes) else line(r).encode() for r in records))
        if sub:
            first = next(r["timestamp"] for r in records if isinstance(r, dict) and "timestamp" in r)
            write(self.root, f"t{self.runs}/subagents/x.jsonl", "".join(line({**r, "timestamp": first}) for r in sub))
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
