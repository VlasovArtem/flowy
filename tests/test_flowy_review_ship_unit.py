"""Single-provider review in ship: newest attempts, PR section, gate, acceptance digest (pure module)."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import BIN

sys.path.insert(0, str(BIN))
import flowy_away  # noqa: E402
import flowy_review_ship as rs  # noqa: E402

MISSING = {"name": "adversarial", "provider": "codex", "model": "gpt-6.2-sol", "lenses": ["adversarial"],
           "reason": "usage-limit", "detail": "codex failed: ERROR: ...", "resets": "8:20 PM"}
FALLBACK = {"outcome": "ok", "model": "claude/sonnet:high", "lenses": ["adversarial"], "round_dir": "x"}


def summary(rnd="r1", outcome="degraded", level="standard", reason="", fallback=FALLBACK):
    s = {"level": level, "round": rnd, "outcome": outcome, "reason": reason}
    if outcome == "degraded":
        s.update(missing=[MISSING], fallback=fallback)
    return s


def write(run, name, data, mtime):
    p = Path(run) / name
    p.write_text(data if isinstance(data, str) else json.dumps(data))
    os.utime(p, (mtime, mtime))
    return p


def att(*items):
    """attempts dict from (round, summary) pairs; the path is a fake name."""
    return {r: (Path(f"revmux-{r}.json"), s) for r, s in items}


class AttemptsTest(unittest.TestCase):
    def test_newest_attempt_per_round(self):
        with tempfile.TemporaryDirectory() as d:
            write(d, "revmux-r1.json", summary("r1"), 1)
            retry = write(d, "revmux-r1-retry.json", summary("r1", "ok"), 2)
            r2 = write(d, "revmux-r2.json", summary("r2"), 10)
            write(d, "revmux-r2-retry2.json", summary("r2", "paused"), 5)
            write(d, "revmux-x.json", summary("r3"), 20)
            write(d, "revmux-r4.json", "{not json", 20)
            got = rs.newest_attempts(d)
        self.assertEqual(sorted(got), ["r1", "r2"])
        self.assertEqual(got["r1"][0].name, retry.name)
        self.assertEqual(got["r1"][1]["outcome"], "ok")
        self.assertEqual(got["r2"][0].name, r2.name)
        self.assertEqual(got["r2"][1]["outcome"], "degraded")


class SectionTest(unittest.TestCase):
    def test_pr_section_line(self):
        text = rs.section(att(("r1", summary())))
        self.assertTrue(text.startswith("<!-- flowy:review-gap -->\n"), text)
        self.assertTrue(text.endswith("\n<!-- /flowy:review-gap -->"), text)
        self.assertIn("Single-provider review in r1: adversarial (codex, gpt-6.2-sol) missing; "
                      "filled by claude/sonnet:high.", text)
        self.assertEqual(text.count("\n") + 1, 3)
        none = rs.section(att(("r1", summary(fallback=None))))
        self.assertIn("Single-provider review in r1: adversarial (codex, gpt-6.2-sol) missing; no fallback ran.",
                      none)
        self.assertEqual(rs.section(att(("r1", summary("r1", "ok")))), "")
        self.assertEqual(rs.section({}), "")

    def test_section_replaced_not_duplicated(self):
        sec = rs.section(att(("r1", summary())))
        new = rs.section(att(("r1", summary(fallback=None))))
        appended = rs.with_section("body\n", sec)
        self.assertEqual(appended.count(rs.OPEN), 1)
        self.assertTrue(appended.startswith("body\n"))
        self.assertIn(sec, appended)
        replaced = rs.with_section(appended + "\ntail\n", new)
        self.assertEqual(replaced.count(rs.OPEN), 1)
        self.assertIn(new, replaced)
        self.assertNotIn("filled by", replaced)
        self.assertTrue(replaced.endswith("tail\n"))
        self.assertEqual(rs.with_section(replaced, new), replaced)
        removed = rs.with_section(replaced, "")
        self.assertNotIn(rs.OPEN, removed)
        self.assertIn("body", removed)
        self.assertIn("tail", removed)
        self.assertEqual(rs.with_section("plain\n", ""), "plain\n")

    def test_marker_mentioned_in_inline_code_is_not_a_section(self):
        sec = rs.section(att(("r1", summary())))
        body = f"Notes: the `{rs.OPEN}` marker.\n\nkeep me\n\n{sec}\n\ntail\n"
        out = rs.with_section(body, rs.section(att(("r1", summary(fallback=None)))))
        self.assertIn("keep me", out)
        self.assertIn(f"`{rs.OPEN}` marker", out)
        self.assertIn("no fallback ran", out)
        self.assertTrue(out.endswith("tail\n"))
        self.assertIn("keep me", rs.with_section(body, ""))


class GateTest(unittest.TestCase):
    def test_gate_decision(self):
        with tempfile.TemporaryDirectory() as d:
            p1 = write(d, "revmux-r1.json", summary("r1"), 1)
            p2 = write(d, "revmux-r2.json", summary("r2"), 1)
            d1, d12 = rs.digest([p1]), rs.digest([p1, p2])
            a1 = {"r1": (p1, summary("r1"))}
            a12 = {**a1, "r2": (p2, summary("r2"))}
            heavy_round = {"r1": (p1, summary("r1", level="heavy"))}
            failed = att(("r1", summary("r1", "failed", reason="fallback_failed")))
            cases = [
                ("heavy degraded, no acceptance", "heavy", a1, None, False, "blocked"),
                ("heavy degraded, accepted", "heavy", a1, d1, False, "ship"),
                ("older acceptance, later degraded r2", "heavy", a12, d1, False, "blocked"),
                ("both accepted", "heavy", a12, d12, False, "ship"),
                ("standard degraded", "standard", a1, None, False, "ship"),
                ("fast degraded", "fast", a1, None, False, "ship"),
                ("standard task, heavy round", "standard", heavy_round, None, False, "blocked"),
                ("paused at fast", "fast", att(("r1", summary("r1", "paused"))), None, False, "blocked"),
                ("fallback_failed at standard", "standard", failed, None, False, "blocked"),
                ("failed reviewer_missing", "standard",
                 att(("r1", summary("r1", "failed", reason="reviewer_missing"))), None, False, "ship"),
                ("paused replaced by ok retry", "heavy", att(("r1", summary("r1", "ok"))), None, False, "ship"),
                ("heavy degraded, away", "heavy", a1, None, True, "draft-note"),
            ]
            for name, level, attempts, accepted, away, want in cases:
                with self.subTest(name):
                    got, message = rs.gate(level, attempts, accepted, away)
                    self.assertEqual(got, want)
                    if want == "blocked":
                        self.assertTrue(message)

    def test_acceptance_digest(self):
        with tempfile.TemporaryDirectory() as d:
            a = write(d, "revmux-r1.json", '{"a": 1}', 1)
            b = write(d, "revmux-r2.json", '{"b": 2}', 1)
            one = rs.digest([a, b])
            self.assertRegex(one, r"^[0-9a-f]{64}$")
            self.assertEqual(rs.digest([a, b]), one)
            self.assertEqual(rs.digest([b, a]), one)
            b.write_text('{"b": 3}')
            self.assertNotEqual(rs.digest([a, b]), one)

    def test_away_for_this_workspace(self):
        with tempfile.TemporaryDirectory() as d:
            ws = os.path.realpath(d)
            with mock.patch.object(flowy_away, "active_grant", autospec=True) as grant:
                grant.return_value = None
                self.assertFalse(rs.away_ok(d))
                grant.return_value = {"workspace": ws}
                self.assertTrue(rs.away_ok(d))
                grant.return_value = {"workspace": ws + "-other"}
                self.assertFalse(rs.away_ok(d))


if __name__ == "__main__":
    unittest.main()
