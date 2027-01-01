"""The board tells the developer about the Inbox: its agterm session status, else the bell."""
import contextlib
import json
import os
import unittest
from unittest import mock

from tests.test_board_screens import agterm, board, empty_agterm, need, settle, workspaces
from tests.state_helper import read_state, write_state


class Recorder:
    """An agterm_fn that records the `session status` calls; `failures` of them return None."""

    def __init__(self, failures=0):
        self.calls = []
        self.failures = failures

    def __call__(self, *args):
        if args[:2] != ("session", "status"):
            return empty_agterm(*args)
        self.calls.append(args)
        if self.failures:
            self.failures -= 1
            return None
        return {"ok": True}

    def states(self):
        return [c[2] for c in self.calls]


@contextlib.contextmanager
def session(me):
    """The board running in agterm session `me`; None: outside agterm."""
    with mock.patch.dict(os.environ, {"AGTERM_ENABLED": "1" if me else "0"}), \
            mock.patch.object(agterm, "ME", me), mock.patch.object(agterm, "MY_WINDOW", None):
        for k in ("AGTERM_PANE_ID", "FLOWY_RUNTIME"):
            os.environ.pop(k, None)
        yield


def set_needs(root, needs):
    path = root / "alpha/features/f/state.json"
    state = read_state(root / "alpha/features/f")
    state["needs"] = needs
    write_state(root / "alpha/features/f", state)


async def refresh(pilot):
    await pilot.press("g")
    await settle(pilot)


def spec(needs):
    return {"alpha": {"f": {"stage": "in-progress", "needs": needs}}}


@unittest.skipIf(board is None, "textual is not installed")
class SignalTest(unittest.IsolatedAsyncioTestCase):
    # AC-6
    async def test_board_sets_session_status(self):
        agt = Recorder()
        with session("B1"), workspaces(spec([need()]), agterm_fn=agt) as root:
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                await refresh(pilot)
                self.assertEqual(agt.calls, [("session", "status", "blocked", "--target", "B1")])
                set_needs(root, [])
                await refresh(pilot)
                self.assertEqual(agt.states(), ["blocked", "idle"])

        agt = Recorder()
        with session("B1"), workspaces(spec([]), agterm_fn=agt):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                self.assertEqual(agt.states(), ["idle"])

        agt = Recorder(failures=1)
        with session("B1"), workspaces(spec([need()]), agterm_fn=agt):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                self.assertEqual(agt.states(), ["blocked"])
                await refresh(pilot)
                self.assertEqual(agt.states(), ["blocked", "blocked"])
                await refresh(pilot)
                self.assertEqual(agt.states(), ["blocked", "blocked"])
                self.assertEqual(list(pilot.app._notifications), [])

    # AC-6
    async def test_board_status_targets_its_window_and_pane(self):
        agt = Recorder()
        with session("B1"), workspaces(spec([need()]), agterm_fn=agt), \
                mock.patch.object(agterm, "MY_WINDOW", "W1"), \
                mock.patch.dict(os.environ, {"AGTERM_PANE_ID": "P1"}):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                self.assertEqual(agt.calls, [("session", "status", "blocked", "--target", "B1",
                                              "--window", "W1", "--pane-id", "P1")])

    # AC-6
    async def test_board_restores_a_status_agterm_cleared(self):
        agt = Recorder()
        row = {"id": "B1"}  # agterm omits the status of an idle session

        def agterm_fn(*args):
            if args[:1] == ("tree",):
                return {"result": {"tree": {"workspaces": [{"sessions": [dict(row)]}]}}}
            return agt(*args)

        with session("B1"), workspaces(spec([need()]), agterm_fn=agterm_fn):
            async with board.Board().run_test() as pilot:
                await settle(pilot)
                self.assertEqual(agt.states(), ["blocked"])
                row["status"] = "blocked"
                await refresh(pilot)
                self.assertEqual(agt.states(), ["blocked"])
                del row["status"]  # a keypress reset it
                await refresh(pilot)
                self.assertEqual(agt.states(), ["blocked", "blocked"])

    # AC-7
    async def test_board_quit_clears_status(self):
        agt = Recorder()
        with session("B1"), workspaces(spec([need()]), agterm_fn=agt):
            app = board.Board()
            async with app.run_test() as pilot:
                await settle(pilot)
                self.assertEqual(agt.states(), ["blocked"])
                await pilot.press("q")
            self.assertEqual(agt.states(), ["blocked", "idle"])
            app.signal_status(True)  # a load worker that finishes after the quit
            self.assertEqual(agt.states(), ["blocked", "idle"])

    # AC-8
    async def test_board_bell_outside_agterm(self):
        agt = Recorder()
        first = need()
        with session(None), workspaces(spec([first]), agterm_fn=agt) as root:
            app = board.Board()
            with mock.patch.object(app, "bell") as bell:
                async with app.run_test() as pilot:
                    await settle(pilot)
                    self.assertEqual(bell.call_count, 0)
                    await refresh(pilot)
                    self.assertEqual(bell.call_count, 0)
                    set_needs(root, [first, {**need("another"), "id": "m"}])
                    await refresh(pilot)
                    self.assertEqual(bell.call_count, 1)
        self.assertEqual(agt.calls, [])


if __name__ == "__main__":
    unittest.main()
