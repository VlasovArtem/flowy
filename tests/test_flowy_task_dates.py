"""Task timestamps: flowy-state records `created`; the board shows Created at and Updated at (AC-4)."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from tests.board_case import BoardCase
from tests.helpers import BIN

sys.path.insert(0, str(BIN.parent / "tui"))
from board_model import format_time, parse_time  # noqa: E402

try:
    from tests.test_board_screens import board, highlight, open_feature, screen_name, settle, workspaces
    from textual.widgets import Static
except ImportError:
    board = None

SCRIPT = str(BIN / "flowy-state")
OLD = "2020-01-01T00:00:00"


class TaskDatesTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ws = pathlib.Path(tmp.name).resolve() / "myws"
        self.dir = ws / "features" / "feat"
        self.dir.mkdir(parents=True)
        (ws / "flowy.yaml").write_text("name: myws\n")
        old = {"stage": "todo", "title": "old", "updated": OLD}
        (self.dir / "state.json").write_text(json.dumps(
            {"feature": "feat", "stage": "in-progress", "tasks": {"2": old}, "needs": []}))

    def st(self, *args):
        env = {k: v for k, v in os.environ.items() if k != "FLOWY_WS"}
        return subprocess.run([SCRIPT, str(self.dir), *args], capture_output=True, text=True, env=env, timeout=20)

    def task(self, n):
        return json.loads((self.dir / "state.json").read_text())["tasks"][n]

    def ok(self, *args):
        r = self.st(*args)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_task_creation_time(self):
        before = datetime.now().replace(microsecond=0)
        self.ok("task", "1", "stage=todo")
        after = datetime.now()
        first = self.task("1")
        self.assertIn("created", first)
        self.assertEqual(first["created"], first["updated"])
        self.assertTrue(before <= datetime.fromisoformat(first["created"]) <= after, first["created"])

        # backdate both, so a rewrite of `created` is seen even within the same second
        state = json.loads((self.dir / "state.json").read_text())
        state["tasks"]["1"].update(created=OLD, updated=OLD)
        (self.dir / "state.json").write_text(json.dumps(state))
        self.ok("task", "1", "title=renamed")
        self.assertEqual(self.task("1")["created"], OLD)
        self.assertNotEqual(self.task("1")["updated"], OLD)

        self.ok("task", "2", "title=still old")
        self.assertNotIn("created", self.task("2"))
        self.assertNotEqual(self.task("2")["updated"], OLD)

        raw = (self.dir / "state.json").read_text()
        for n in ("1", "3"):
            r = self.st("task", n, "created=x")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("unknown task field created", r.stderr)
        self.assertEqual((self.dir / "state.json").read_text(), raw)


class TimeFunctionsTest(unittest.TestCase):
    def test_values(self):
        naive, offset, zulu = "2026-01-02T03:04:05", "2026-03-04T05:06:07+03:17", "2026-03-05T06:07:08Z"
        valid = {
            naive: datetime(2026, 1, 2, 3, 4, 5).astimezone(),
            offset: datetime(2026, 3, 4, 5, 6, 7, tzinfo=timezone(timedelta(hours=3, minutes=17))),
            zulu: datetime(2026, 3, 5, 6, 7, 8, tzinfo=timezone.utc),
        }
        for value, expected in valid.items():
            with self.subTest(value=value):
                parsed = parse_time(value)
                self.assertEqual(parsed, expected)
                self.assertIsNotNone(parsed.tzinfo)
                self.assertEqual(format_time(value), expected.astimezone().strftime("%Y-%m-%d %H:%M:%S"))
        for value in (None, "", "yesterday", "2026-13-01T00:00:00", 12345, ["2026-01-01"], {},
                      "0001-01-01T00:00:00+14:00"):
            with self.subTest(value=value):
                self.assertIsNone(parse_time(value))
                self.assertEqual(format_time(value), "-")


def local(value):
    return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone().strftime("%Y-%m-%d %H:%M:%S")


# task number -> (state.json timestamps, expected Created at, expected Updated at)
def date_cases():
    offset, zulu = "2026-03-04T05:06:07+03:17", "2026-03-05T06:07:08Z"
    return {
        "1": ({"created": "2026-01-02T03:04:05", "updated": "2026-02-03T04:05:06"},
              "2026-01-02 03:04:05", "2026-02-03 04:05:06"),
        "2": ({"created": offset, "updated": zulu}, local(offset), local(zulu)),
        "3": ({"updated": "2026-04-05T06:07:08"}, "-", "2026-04-05 06:07:08"),
        "4": ({"created": "2026-05-06T07:08:09", "updated": "yesterday [/]"}, "2026-05-06 07:08:09", "-"),
        "5": ({"created": 12345, "updated": ["2026-01-01"]}, "-", "-"),
    }


@unittest.skipIf(board is None, "textual is not installed")
class TaskDatesBoardTest(BoardCase):
    def detail(self, app):
        panel = app.screen.query_one("#detail", Static)
        self.assertTrue(panel.display)
        return panel.render().plain

    def assert_detail(self, app, n, created, updated):
        self.assertEqual(self.detail(app).splitlines()[0], f"#{n} · Created at {created} · Updated at {updated}")

    async def test_task_date_panels(self):
        cases = date_cases()
        tasks = {n: {"stage": "todo", "title": f"task {n}", **fields} for n, (fields, _, _) in cases.items()}
        with workspaces({"alpha": {"feat": {"stage": "in-progress", "tasks": tasks}}}) as root:
            async with board.Board().run_test(size=(143, 40)) as pilot:
                await open_feature(pilot)
                app = pilot.app
                for n, (_, created, updated) in cases.items():
                    with self.subTest(screen="feature", task=n):
                        await highlight(pilot, f"t:{n}")
                        self.assert_detail(app, n, created, updated)

                await highlight(pilot, "t:1")
                path = root / "alpha/features/feat/state.json"
                state = json.loads(path.read_text())
                state["tasks"]["1"]["updated"] = "2026-06-07T08:09:10"
                path.write_text(json.dumps(state))
                app.action_refresh()
                await settle(pilot)
                self.assert_detail(app, "1", "2026-01-02 03:04:05", "2026-06-07 08:09:10")
                cases["1"] = (cases["1"][0], "2026-01-02 03:04:05", "2026-06-07 08:09:10")

                for n, (_, created, updated) in cases.items():
                    with self.subTest(screen="task", task=n):
                        await highlight(pilot, f"t:{n}")
                        await pilot.press("enter")
                        await pilot.pause()
                        self.assertEqual(screen_name(app), "TaskScreen")
                        lines = app.screen.query_one("#facts", Static).render().plain.splitlines()
                        self.assertIn(f"Created at {created}", [line.rstrip() for line in lines])
                        self.assertIn(f"Updated at {updated}", [line.rstrip() for line in lines])
                        self.assertFalse([line for line in lines if line.startswith("updated")], lines)
                        await pilot.press("escape")
                        await pilot.pause()

            async with board.Board().run_test(size=(60, 40)) as pilot:  # narrow: one date per line
                await open_feature(pilot)
                await highlight(pilot, "t:3")
                lines = [line.strip() for line in self.detail(pilot.app).splitlines()]
                self.assertEqual(len(lines), 2, lines)
                self.assertIn("#3", lines[0])
                self.assertIn("Created at -", lines[0])
                self.assertNotIn("Updated at", lines[0])
                self.assertIn("Updated at 2026-04-05 06:07:08", lines[1])
