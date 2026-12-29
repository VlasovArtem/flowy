"""The usage-panel recipe: parsing the limits each CLI reports."""
import importlib.util
import json
import re
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from tests.helpers import ROOT

RECIPE = ROOT / "cookbook/agterm/usage-panel"
spec = importlib.util.spec_from_file_location("usage_panel_collect", RECIPE / "collect.py")
collect = importlib.util.module_from_spec(spec)
spec.loader.exec_module(collect)

BERLIN = ZoneInfo("Europe/Berlin")
NOW = datetime(2026, 12, 29, 10, 0, tzinfo=BERLIN).timestamp()
CLAUDE = """You are currently using your subscription

Current session: 3% used · 7m of 5h · resets Dec 29 at 3:10pm (Europe/Berlin)
Current week (all models): 17% used · day 6 of 7 · resets Dec 31 at 2am (Europe/Berlin)
Current week (Fable): 0% used · resets Dec 31 at 2am (Europe/Berlin)

Last 24h · 2232 requests
"""


def at(*parts):
    return int(datetime(*parts, tzinfo=BERLIN).timestamp())


class ClaudeTest(unittest.TestCase):
    def test_limits(self):
        out = collect.claude_limits(CLAUDE, NOW)
        self.assertEqual((out["week"]["used"], out["week"]["reset"]), (17, at(2026, 12, 31, 2)))
        self.assertEqual((out["short"]["used"], out["short"]["reset"]), (3, at(2026, 12, 29, 15, 10)))
        self.assertEqual([x["name"] for x in out["extra"]], ["Fable"])

    def test_reset_in_the_next_year(self):
        self.assertEqual(collect.claude_reset("Jan 2 at 12am (Europe/Berlin)", NOW), at(2027, 1, 2, 0))

    def test_changed_wording_is_an_error(self):
        with self.assertRaisesRegex(RuntimeError, "no weekly limit"):
            collect.claude_limits("Weekly: 17 percent", NOW)


class CodexTest(unittest.TestCase):
    def test_windows_are_told_apart_by_length(self):
        week = {"usedPercent": 4, "windowDurationMins": 10080, "resetsAt": 200}
        short = {"usedPercent": 2, "windowDurationMins": 300, "resetsAt": 100}
        for first, second in ((short, week), (week, short), (week, None)):
            out = collect.codex_limits({"primary": first, "secondary": second, "planType": "plus"})
            self.assertEqual((out["week"]["used"], out["week"]["reset"], out["plan"]), (4, 200, "plus"))


class AgyTest(unittest.TestCase):
    def test_limits(self):
        def bucket(window, left, **more):
            return {"window": window, "remaining_fraction": left, **more}
        out = collect.agy_limits([
            {"name": "Gemini Models", "buckets": [bucket("weekly", 0.75, reset_time="2027-01-05T09:17:11Z"),
                                                  bucket("5h", 1)]},
            {"name": "Claude and GPT models", "buckets": [bucket("weekly", 0.9), bucket("5h", 1)]}])
        self.assertEqual((out["week"]["used"], out["week"]["reset"]), (25, at(2027, 1, 5, 10, 17, 11)))
        self.assertEqual(out["short"]["used"], 0)
        self.assertEqual([(x["name"], x["used"], x["reset"]) for x in out["extra"]], [("Claude and GPT", 10, None)])


class MainTest(unittest.TestCase):
    def test_a_failed_agent_keeps_its_last_numbers(self):
        week = collect.limit(10, 500, collect.WEEK)
        good = {"week": week, "short": None, "extra": []}
        with tempfile.TemporaryDirectory() as d:
            here = Path(d)
            (here / "data.json").write_text(json.dumps(
                {"at": 100, "agents": [{"id": "codex", "name": "Codex", "at": 100, "error": None, **good}]}))
            with mock.patch.multiple(collect, HERE=here, DATA=here / "data.js", CACHE=here / "data.json",
                                     claude=lambda now: good, codex=mock.Mock(side_effect=RuntimeError("down")),
                                     agy=mock.Mock(side_effect=FileNotFoundError("agy"))):
                collect.main()
            agents = {a["id"]: a for a in json.loads((here / "data.json").read_text())["agents"]}
            self.assertTrue((here / "data.js").read_text().startswith("window.usageData({"))
        self.assertIsNone(agents["claude"]["error"])
        self.assertEqual((agents["codex"]["week"], agents["codex"]["at"], agents["codex"]["error"]), (week, 100, "down"))
        self.assertEqual((agents["agy"]["name"], agents["agy"]["week"], agents["agy"]["error"]), ("Gemini", None, "agy"))


class FlowyTest(unittest.TestCase):
    def test_a_failure_keeps_the_last_report(self):
        report = {"at": 100, "waiting": [{"feature": "f"}], "running": [], "idle": 2}
        with tempfile.TemporaryDirectory() as d:
            here = Path(d)
            with mock.patch.multiple(collect, HERE=here, FLOWY_DATA=here / "flowy.js", FLOWY_CACHE=here / "flowy.json"), \
                    mock.patch.object(collect.sys, "argv", ["collect.py", "--flowy"]), \
                    mock.patch.object(collect, "run", side_effect=[RuntimeError("first"), report, RuntimeError("down")]):
                for want in ({"at": None, "waiting": [], "running": [], "idle": 0, "error": "first"},
                             {**report, "error": None}, {**report, "error": "down"}):
                    collect.main()
                    self.assertEqual(json.loads((here / "flowy.json").read_text()), want)
            self.assertTrue((here / "flowy.js").read_text().startswith("window.flowyData({"))
            self.assertFalse((here / "data.js").exists())


class RecipeTest(unittest.TestCase):
    def test_refresh_command_names_match_the_readme(self):
        names = re.findall(r"command: '(.+?)'", (RECIPE / "index.html").read_text())
        self.assertEqual(len(names), 2)
        for name in names:
            self.assertIn(f'command "{name}"', (RECIPE / "README.md").read_text())


if __name__ == "__main__":
    unittest.main()
