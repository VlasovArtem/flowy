"""The board's Statistics screen (AC-13)."""
import contextlib
import os
import pathlib
import tempfile
import threading
import unittest
from unittest import mock

from tests.board_case import BoardCase, board
from tests.helpers import fake_calls, fake_cli
from tests.test_board_screens import screen_name, settle, static_text, workspaces

try:
    from screens import stats
except ImportError:
    stats = None


def kind(features=0, with_cost=0, total=0, avg=None):
    return {"features": features, "with_cost": with_cost, "total_usd": total, "avg_usd": avg}


DATA = {"features": 7, "tasks": 13,
        "by_type": {"feature": kind(4, 2, 3.0, 1.5), "fix": kind(3, 1, 4.25, 4.25), "bugfix": kind(),
                    "unknown": kind()},
        "disk": {"worktrees_bytes": 2 * 1024 * 1024, "features_bytes": None},
        "ram": {"board_bytes": 50 * 1024 * 1024, "agents_bytes": 300 * 1024 * 1024, "agent_processes": 3},
        "cleanup": {"off": 0, "pending": 1, "done": 5, "blocked": 2}}


@unittest.skipIf(board is None, "textual not installed")
class StatsScreenTest(BoardCase):
    async def open_stats(self, result, check):
        calls = []

        def fake(ws_dir, board_pid):
            calls.append((ws_dir, board_pid, threading.current_thread() is threading.main_thread()))
            return result

        with workspaces({"flowy": {"feat": {}}}) as root, mock.patch.object(stats, "read_stats", fake):
            app = board.Board()
            async with app.run_test(size=(140, 45)) as pilot:
                await settle(pilot)
                await pilot.press("enter")
                await pilot.pause()
                await pilot.press("t")
                await settle(pilot)
                self.assertEqual(screen_name(app), "StatsScreen")
                check(static_text(app))
                self.assertEqual(calls, [(root / "flowy", os.getpid(), False)])
                await pilot.press("escape")
                await pilot.pause()
                self.assertEqual(screen_name(app), "WorkspaceScreen")

    async def test_screen_shows_statistics(self):
        def check(text):
            for value in ("7", "13", "$3.00", "$1.50", "$4.25", "2.0 MB", "50.0 MB", "300.0 MB",
                          "feature folders: unknown"):
                self.assertIn(value, text)

        await self.open_stats((DATA, ""), check)

    def test_read_stats_runs_the_script(self):
        with workspaces({"flowy": {"feat": {}}}) as root:
            data, why = stats.read_stats(root / "flowy", os.getpid())
            self.assertEqual((why, data["features"]), ("", 1))
            self.assertGreater(data["ram"]["board_bytes"], 0)
            data, why = stats.read_stats(root / "nope", os.getpid())
            self.assertIsNone(data)
            self.assertIn("flowy-stats: no workspace at", why)

    async def test_screen_shows_failure(self):
        await self.open_stats((None, "flowy-stats [boom] failed"),
                              lambda text: self.assertIn("flowy-stats [boom] failed", text))

    @contextlib.asynccontextmanager
    async def stats_screen(self, answer):
        """The open Statistics screen with a fake claude CLI: yields (app, pilot, cli)."""
        with tempfile.TemporaryDirectory() as tmp:
            cli = fake_cli(pathlib.Path(tmp) / "claude", answer)
            env = {"FLOWY_CLAUDE_BIN": str(cli), "XDG_CONFIG_HOME": tmp}
            with mock.patch.dict(os.environ, env), workspaces({"flowy": {"feat": {}}}), \
                    mock.patch.object(stats, "read_stats", lambda ws_dir, board_pid: (DATA, "")):
                app = board.Board()
                async with app.run_test(size=(140, 45)) as pilot:
                    await settle(pilot)
                    await pilot.press("enter")
                    await pilot.pause()
                    await pilot.press("t")
                    await settle(pilot)
                    yield app, pilot, cli

    async def test_suggestions_only_on_request(self):
        async with self.stats_screen("Spend less on fixes.") as (app, pilot, cli):
            await pilot.press("g")
            await settle(pilot)
            app.screen.refresh_data()
            await settle(pilot)
            self.assertEqual(len(fake_calls(cli)), 0)
            await pilot.press("s")
            await settle(pilot)
            self.assertEqual(len(fake_calls(cli)), 1)
            self.assertIn("Spend less on fixes.", static_text(app))

    async def test_suggestion_shown_as_plain_text(self):
        answer = "[@click=app.quit]x[/]"
        async with self.stats_screen(answer) as (app, pilot, cli):
            await pilot.press("s")
            await settle(pilot)
            text = static_text(app)
            self.assertIn(answer, text)
            self.assertIn("$4.25", text)  # the statistics stay


if __name__ == "__main__":
    unittest.main()
