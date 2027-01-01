"""Unit cases of bin/flowy_review_gap.py: missing reviewers of a revmux round (task 1 of 921)."""
import json
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests.helpers import BIN

if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))
import flowy_review_gap as gap  # noqa: E402

CODEX_TEXT = "codex failed: ERROR: You've hit your usage limit. Upgrade or try again at 8:20 PM."


def ev(agent, text):
    return {"type": "agent_degraded", "agent": agent, "text": text}


def entry(name, provider, rsn, resets=""):
    return {"name": name, "provider": provider, "model": "m", "lenses": [], "reason": rsn, "detail": "", "resets": resets}


MANIFEST = {
    "degraded": ["adversarial", "verify bin"],
    "agents": {
        "opus-bugs": {"executor": "claude", "actual_model": "claude-opus", "lenses": ["bugs"]},
        "adversarial": {"executor": "codex", "requested_model": "gpt-6.2-sol", "lenses": ["adversarial"]},
        "verify bin": {"executor": "claude", "requested_model": "x", "lenses": []},
    },
}


class ReasonTest(unittest.TestCase):
    def test_reason_from_last_event(self):
        for text, want in (
            (CODEX_TEXT, "usage-limit"),
            ("agent opus-bugs rate limited: rejected", "usage-limit"),
            ("rate_limit_error", "usage-limit"),
            ("quota exceeded", "usage-limit"),
            ("insufficient credits", "usage-limit"),
            ("codex crashed: signal 9", "failed"),
            ("", "unknown"),
        ):
            with self.subTest(text=text):
                self.assertEqual(gap.reason(text), want)
        with self.subTest("last event wins"):
            m = {"degraded": ["a"], "agents": {"a": {"executor": "codex"}}}
            e = gap.missing_entries(m, [ev("a", "quota exceeded"), ev("a", "crashed")])
            self.assertEqual([x["reason"] for x in e], ["failed"])
            e = gap.missing_entries(m, [ev("a", "crashed"), ev("a", "quota exceeded")])
            self.assertEqual([x["reason"] for x in e], ["usage-limit"])

    def test_resets_from_text(self):
        self.assertEqual(gap.resets("try again at 8:20 PM."), "8:20 PM")
        self.assertEqual(gap.resets("try again at 11:05 am"), "11:05 am")
        self.assertEqual(gap.resets("Claude usage limit reached"), "")


class MissingTest(unittest.TestCase):
    def test_missing_entries_from_manifest(self):
        got = gap.missing_entries(MANIFEST, [ev("adversarial", CODEX_TEXT)])
        self.assertEqual(len(got), 1, got)
        e = got[0]
        self.assertEqual(e["name"], "adversarial")
        self.assertEqual(e["provider"], "codex")
        self.assertEqual(e["model"], "gpt-6.2-sol")
        self.assertEqual(e["lenses"], ["adversarial"])
        self.assertEqual(e["reason"], "usage-limit")
        self.assertEqual(e["detail"], CODEX_TEXT)
        self.assertEqual(e["resets"], "8:20 PM")

    def test_no_manifest_or_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = pathlib.Path(tmp)
            with self.subTest("nothing"):
                manifest, events, warnings = gap.read_round(d)
                self.assertEqual(gap.missing_entries(manifest, events), [])
                self.assertTrue(warnings)
            with self.subTest("events only"):
                (d / "events.jsonl").write_text(json.dumps(ev("adversarial", "boom")) + "\n")
                manifest, events, _ = gap.read_round(d)
                self.assertIsNone(manifest)
                got = gap.missing_entries(manifest, events)
                self.assertEqual([e["name"] for e in got], ["adversarial"])
                self.assertEqual((got[0]["provider"], got[0]["model"]), ("", ""))
            with self.subTest("bad manifest"):
                (d / "manifest.json").write_text("{not json")
                manifest, events, warnings = gap.read_round(d)
                self.assertIsNone(manifest)
                self.assertTrue(warnings)


class DecideTest(unittest.TestCase):
    def test_decision_table(self):
        claude_ok = [{"name": "c", "executor": "claude", "provider": "claude"}]
        codex_ok = [{"name": "x", "executor": "codex", "provider": "codex"}]
        cases = (
            ("nobody", [], claude_ok, ("ok", "")),
            ("codex failed", [entry("a", "codex", "failed")], claude_ok, ("degraded", "")),
            ("codex unknown", [entry("a", "codex", "unknown")], claude_ok, ("degraded", "")),
            ("codex usage", [entry("a", "codex", "usage-limit")], claude_ok, ("degraded", "")),
            ("claude usage + codex failed", [entry("c", "claude", "usage-limit"), entry("a", "codex", "failed")],
             codex_ok, ("paused", "usage_limit")),
            ("both usage", [entry("c", "claude", "usage-limit"), entry("a", "codex", "usage-limit")], [],
             ("paused", "usage_limit")),
            ("codex-only usage", [entry("a", "codex", "usage-limit")], codex_ok, ("paused", "usage_limit")),
            ("claude failed", [entry("c", "claude", "failed")], codex_ok, ("failed", "reviewer_missing")),
            ("claude unknown", [entry("c", "claude", "unknown")], codex_ok, ("failed", "reviewer_missing")),
            ("everyone mixed", [entry("c", "claude", "failed"), entry("a", "codex", "usage-limit")], [],
             ("failed", "reviewer_missing")),
        )
        for label, missing, fin, want in cases:
            with self.subTest(label):
                self.assertEqual(gap.decide(missing, fin), want)


class NeedTest(unittest.TestCase):
    def test_need_text_and_raise(self):
        text = gap.need_text(1, [entry("opus-bugs", "claude", "usage-limit"),
                                 entry("adversarial", "codex", "usage-limit", "8:20 PM")])
        for part in ("task 1", "opus-bugs", "adversarial", "usage-limit", "resets 8:20 PM"):
            self.assertIn(part, text)
        self.assertNotIn("resets ,", text)
        with tempfile.TemporaryDirectory() as tmp:
            fdir = pathlib.Path(tmp)
            with self.subTest("no state.json"):
                run = mock.create_autospec(subprocess.run)
                self.assertFalse(gap.raise_need(fdir, 1, text, run=run))
                run.assert_not_called()
            (fdir / "state.json").write_text("{}")  # raw-state-ok
            with self.subTest("ok"):
                run = mock.create_autospec(subprocess.run)
                run.return_value = subprocess.CompletedProcess([], 0, "", "")
                self.assertTrue(gap.raise_need(fdir, 1, text, run=run))
                self.assertEqual(run.call_args.args[0], [
                    str(BIN / "flowy-state"), str(fdir), "need", "task-1", text, "--task", "1", "--reply", "board",
                    "--poll", "--kind", "question", "--option", "retry", "--option", "close task 1"])
            with self.subTest("oserror"):
                run = mock.create_autospec(subprocess.run, side_effect=OSError("x"))
                self.assertFalse(gap.raise_need(fdir, 1, text, run=run))
            with self.subTest("rc 1"):
                run = mock.create_autospec(subprocess.run)
                run.return_value = subprocess.CompletedProcess([], 1, "", "no")
                self.assertFalse(gap.raise_need(fdir, 1, text, run=run))


class RealFormatTest(unittest.TestCase):
    """Archived revmux files: agents is a list of objects with `name`, events carry `kind`."""

    def test_list_agents_and_kind_events(self):
        manifest = {"degraded": ["adversarial"], "agents": [
            {"name": "opus-bugs", "executor": "claude", "requested_model": "claude-opus", "lenses": ["bugs"]},
            {"name": "adversarial", "executor": "codex", "actual_model": "gpt-6.2-sol", "lenses": ["adversarial"]}]}
        events = [{"kind": "agent_degraded", "agent": "adversarial", "text": CODEX_TEXT}]
        missing = gap.missing_entries(manifest, events)
        self.assertEqual([(m["name"], m["provider"], m["model"], m["lenses"], m["reason"]) for m in missing],
                         [("adversarial", "codex", "gpt-6.2-sol", ["adversarial"], "usage-limit")])
        fin = gap.finished(manifest, missing)
        self.assertEqual(gap.decide(missing, fin), ("degraded", ""))

    def test_last_kind_event_wins_and_names_without_manifest(self):
        events = [{"kind": "agent_degraded", "agent": "x", "text": "boom"},
                  {"kind": "agent_degraded", "agent": "x", "text": "quota exceeded"}]
        self.assertEqual(gap.missing_entries(None, events)[0]["reason"], "usage-limit")


class FreshnessTest(unittest.TestCase):
    def test_only_this_runs_metadata(self):
        with tempfile.TemporaryDirectory() as d:
            d = pathlib.Path(d)
            (d / "manifest.json").write_text(json.dumps({"degraded": ["a"]}))
            old = json.dumps({"kind": "agent_degraded", "agent": "a", "text": "usage limit"}) + "\n"
            (d / "events.jsonl").write_text(old)
            before = gap.snapshot_round(d)
            m, e, w = gap.read_round(d, before)
            self.assertEqual((m, e), (None, []))
            self.assertTrue(w)
            new = json.dumps({"kind": "agent_degraded", "agent": "b", "text": "crash"}) + "\n"
            (d / "events.jsonl").write_text(old + new)
            m, e, w = gap.read_round(d, before)
            self.assertEqual([x["agent"] for x in e], ["b"])


class FallbackModelTest(unittest.TestCase):
    def test_parse_fallback_model(self):
        for value, want in ((None, "auto"), ("", "auto"), ("auto", "auto"), ("none", "none"),
                            ("claude/sonnet:high", "claude/sonnet:high"), ("claude/opus", "claude/opus")):
            with self.subTest(value=value):
                self.assertEqual(gap.parse_fallback_model(value), want)
        for value in ("codex/gpt-6.2-sol", "claude", "claude/", "x/y:z:w", "42"):
            with self.subTest(value=value):
                with self.assertRaises(ValueError) as cm:
                    gap.parse_fallback_model(value)
                self.assertIn("review.revmux.fallback_model", str(cm.exception))

    def test_auto_model(self):
        def agent(model, lenses):
            return {"name": "a", "provider": "claude", "executor": "claude", "requested_model": model, "lenses": lenses}
        self.assertEqual(gap.auto_model([agent("claude-sonnet-4-6", ["bugs"])]), "claude/opus:high")
        self.assertEqual(gap.auto_model([agent("claude-opus", ["bugs"])]), "claude/sonnet:high")
        self.assertEqual(gap.auto_model([agent("claude-sonnet-4-6", ["design"])]), "claude/sonnet:high")
        self.assertEqual(gap.auto_model([]), "claude/sonnet:high")

    def test_none_and_invalid_stop(self):
        fin = [{"name": "a", "provider": "claude", "requested_model": "claude-opus", "lenses": ["bugs"]}]
        self.assertIsNone(gap.plan_fallback({"fallback_model": "none"}, "degraded", fin))
        self.assertEqual(gap.plan_fallback({"fallback_model": "claude/sonnet:high"}, "degraded", fin), "claude/sonnet:high")
        self.assertEqual(gap.plan_fallback({}, "degraded", fin), "claude/sonnet:high")
        self.assertIsNone(gap.plan_fallback({"fallback_model": "claude/sonnet:high"}, "ok", fin))
        self.assertIsNone(gap.plan_fallback({"fallback_model": "claude/sonnet:high"}, "failed", fin))
        with self.assertRaises(ValueError):
            gap.plan_fallback({"fallback_model": "codex/gpt"}, "degraded", fin)
        with self.assertRaises(ValueError):
            gap.plan_fallback({"fallback_model": "codex/gpt"}, "ok", fin)


class FallbackProfileTest(unittest.TestCase):
    def test_profile_roster_only_missing(self):
        text = ("---\nname: comprehensive\nroster:\n"
                "  - {name: opus-bugs, lenses: [bugs], model: claude/opus:high}\n"
                "  - {name: adversarial, lenses: [adversarial], model: codex/gpt-6.2-sol}\n---\nBody text\n")
        missing = [{"name": "adversarial", "lenses": ["adversarial"], "provider": "codex"}]
        out = gap.fallback_profile(text, "comprehensive-fallback", missing, "claude/sonnet:high")
        self.assertIn("{name: adversarial, lenses: [adversarial], model: claude/sonnet:high}", out)
        self.assertNotIn("opus-bugs", out)
        self.assertNotIn("gpt-6.2-sol", out)
        self.assertIn("Body text", out)
        self.assertIn("comprehensive-fallback", out)


class MergeTest(unittest.TestCase):
    def test_merge_findings_and_reports(self):
        first = [{"id": "f1", "severity": "major", "issue": "a"}]
        second = [{"id": "x1", "severity": "minor", "issue": "b"}]
        merged = gap.merge_findings(first, second)
        self.assertEqual(len(merged), 2)
        self.assertEqual(json.dumps(merged[0]), json.dumps(first[0]))
        self.assertEqual(merged[1]["id"], "fallback-x1")
        self.assertEqual(merged[1]["source"], "fallback")
        self.assertEqual(merged[1]["issue"], "b")
        self.assertEqual(first, [{"id": "f1", "severity": "major", "issue": "a"}])
        rep = gap.merge_reports("A\n", "B\n", "claude/sonnet:high")
        self.assertTrue(rep.startswith("A"))
        self.assertIn("## Fallback review (claude/sonnet:high)", rep)
        self.assertTrue(rep.rstrip().endswith("B"))
        self.assertLess(rep.index("A"), rep.index("## Fallback review"))


if __name__ == "__main__":
    unittest.main()
