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
            (fdir / "state.json").write_text("{}")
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


if __name__ == "__main__":
    unittest.main()
