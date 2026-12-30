"""tui/nudge.py: the board types one fixed line into an idle Claude session about its planning answer (AC-8, AC-9)."""
import json
import shlex
import pathlib
import sys
import tempfile
import time
import unittest
from datetime import datetime
from unittest import mock

from tests.board_case import BoardCase, board
from tests.fakes import FakeClock
from tests.helpers import ROOT
from tests.test_board_deliver import ago, session, snapshot
from tests.test_board_screens import workspaces

sys.path.insert(0, str(ROOT / "tui"))
import agterm  # noqa: E402
import answers  # noqa: E402
import nudge  # noqa: E402

RULE = "─" * 40
ANSWER = "Approve with remarks about the migration"


def box(prompt="❯", top=RULE, below="  ? for shortcuts"):
    return f"previous output\n{top}\n{prompt}\n{RULE}\n{below}\n"


EMPTY = box()


def iso(ts):
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds")


def need(nid="approve-plan", answered=None, **extra):
    return {"id": nid, "text": "approve?", "reply": "board", "poll": True, "kind": "plan-review", "to": "ASK-1:left",
            "answer": ANSWER, "answered": answered or ago(10), **extra}


def live_of(*sids, **overrides):
    out = snapshot(*sids)
    for sid, change in overrides.items():
        out[sid.replace("_", "-").upper()] = {**session(sid.replace("_", "-").upper()), **change}
    return out


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.fdir = pathlib.Path(tmp.name) / "feat"
        self.fdir.mkdir()
        self.needs = [need()]

    def state(self, **extra):
        return {"feature": "feat", "needs": self.needs, "orchestrator": {"session": "ORCH-1", "pane": None},
                "orchestrator_since": ago(3600), "tasks": {}, "_dir": self.fdir, "_ws": "alpha", **extra}

    def count(self, nid="approve-plan"):
        try:
            return json.loads(self.count_file(nid).read_text())["count"]
        except (OSError, ValueError, KeyError):
            return None

    def count_file(self, nid="approve-plan"):
        return self.fdir / ".run" / "waiters" / f"nudge-{nid}.json"


class DecideTest(Case):
    def decide(self, live, screen, n=None, now=None):
        return nudge.decide(self.state(), n or need(), live=live, complete=True, screen=screen,
                            now=time.time() if now is None else now)

    def test_held_table(self):
        shown = []

        def screen(text):
            def read(sid, window, pane):
                shown.append((sid, window, pane))
                return text
            return read

        with self.subTest("a live, idle Claude session with an empty prompt is nudged"):
            self.assertEqual(self.decide(live_of("ASK-1"), screen(EMPTY)), (True, ""))
        cases = [
            ("active", live_of(ask_1={"status": "active"}), EMPTY, (False, "session is busy")),
            ("blocked", live_of(ask_1={"status": "blocked"}), EMPTY, (False, "session asks something")),
            ("not claude", live_of(ask_1={"foreground": ["zsh"]}), EMPTY, (False, "not a Claude session")),
            ("not in the snapshot", live_of("OTHER-1"), EMPTY, (False, "")),
            ("pane unknown to agterm", live_of("ASK-1"), None, (False, "agterm error")),
            ("unsent text", live_of("ASK-1"), box("❯ fix the"), (False, "unsent text or unknown prompt")),
            ("unrecognised box", live_of("ASK-1"), "just some output\n$ ", (False, "unsent text or unknown prompt")),
        ]
        for name, live, text, expected in cases:
            with self.subTest(name):
                self.assertEqual(self.decide(live, screen(text)), expected)
        with self.subTest("an agtermctl query that fails"):
            self.assertEqual(self.decide(live_of("ASK-1"), lambda *a: None), (False, "agterm error"))
        with self.subTest("a status that agterm omits passes"):
            omitted = live_of("ASK-1")
            del omitted["ASK-1"]["status"]
            self.assertEqual(self.decide(omitted, screen(EMPTY)), (True, ""))
        with self.subTest("completed passes"):
            self.assertEqual(self.decide(live_of(ask_1={"status": "completed"}), screen(EMPTY)), (True, ""))
        with self.subTest("an answer 2 s old waits"):
            self.assertEqual(self.decide(live_of("ASK-1"), screen(EMPTY), need(answered=ago(2)))[0], False)
        with self.subTest("nothing is read before the cheap checks"):
            shown.clear()
            self.decide(live_of(ask_1={"status": "active"}), screen(EMPTY))
            self.decide(live_of("OTHER-1"), screen(EMPTY))
            self.assertEqual(shown, [])
        with self.subTest("not a planning answer"):
            for n in (need("tq-1-1"), need("dep-2"), need("budget"), need(kind="visual-ok"), need(poll=False)):
                self.assertEqual(self.decide(live_of("ASK-1"), screen(EMPTY), n), (False, ""), n["id"])
        with self.subTest("a waiter covers the answer"):
            with mock.patch.object(answers, "waiting", return_value=True):
                self.assertEqual(self.decide(live_of("ASK-1"), screen(EMPTY)), (False, ""))
        with self.subTest("picked up"):
            with mock.patch.object(answers.flowy_waiters, "picked_up", return_value=True):
                self.assertEqual(self.decide(live_of("ASK-1"), screen(EMPTY)), (False, ""))

    def test_prompt_box(self):
        labelled = f"{'─' * 30} my-session ──"
        cases = [
            ("empty box", box(), True),
            ("NBSP after the prompt sign", box("❯\xa0"), True),
            ("a rule that carries a session name", box(top=labelled), True),
            ("text after the prompt sign", box("❯ fix the migration"), False),
            ("ghost suggestion text", box("❯ Try \"how does tui/answers.py work?\""), False),
            ("no rules", "output\n❯\nmore\n", None),
            ("one rule", f"output\n{RULE}\n❯\n", None),
        ]
        for name, text, expected in cases:
            with self.subTest(name):
                self.assertIs(nudge.prompt_empty(text), expected)


class NudgeTest(Case):
    def setUp(self):
        super().setUp()
        self.read = []
        patches = [mock.patch.object(agterm, "session_text", autospec=True, side_effect=self.text),
                   mock.patch.object(agterm, "session_type", autospec=True, return_value=True)]
        self.text_mock, self.type_mock = (p.start() for p in patches)
        for p in patches:
            self.addCleanup(p.stop)

    def text(self, sid, window, pane):
        self.read.append((sid, window, pane))
        return EMPTY

    def run_once(self, live=None, now=None, complete=True):
        (self.fdir / "state.json").write_text(json.dumps({"feature": "feat", "needs": self.needs, "tasks": {}}))
        nudge.run([self.state()], live_of("ASK-1") if live is None else live, complete,
                  now=(lambda: time.time()) if now is None else now)

    def test_types_fixed_line(self):
        for status in ("idle", None, "completed"):
            with self.subTest(status=status):
                self.type_mock.reset_mock()
                self.read.clear()
                live = live_of("ASK-1")
                if status is None:
                    del live["ASK-1"]["status"]
                else:
                    live["ASK-1"]["status"] = status
                self.count_file().unlink(missing_ok=True)
                self.run_once(live)
                self.type_mock.assert_called_once()
                args = self.type_mock.call_args.args
                typed = args[-1]
                self.assertTrue(typed.endswith("\n"), typed)
                self.assertEqual(typed.count("\n"), 1)
                self.assertTrue(typed.startswith("flowy: need approve-plan of feat was answered."), typed)
                self.assertIn(f"flowy-state {shlex.quote(str(self.fdir))} wait approve-plan", typed)
                self.assertNotIn(ANSWER, typed)
                self.assertNotIn("migration", typed)
                self.assertEqual(self.read[-1], args[:-1], "the typed pane is the pane that was read")
        with self.subTest("an answer 2 s old is not nudged yet"):
            self.type_mock.reset_mock()
            self.needs[:] = [need(answered=ago(2))]
            self.count_file().unlink(missing_ok=True)
            self.run_once()
            self.type_mock.assert_not_called()

    def test_interval_and_limit(self):
        clock = FakeClock(time.time())
        typed_at = []

        def type_(*args):
            typed_at.append(clock.now - t0)
            return True

        self.type_mock.side_effect = type_
        t0 = clock.now
        self.needs[:] = [need(answered=iso(t0 - 10))]
        for step in (0, 60, 240, 300, 300):  # t0, +60 s, +5 min, +10 min, +15 min
            clock.advance(step)
            self.run_once(now=clock.monotonic)
        self.assertEqual(typed_at, [0, 300, 600])
        with self.subTest("a new answer time starts a new count"):
            self.needs[:] = [need(answered=iso(clock.now - 10))]
            self.run_once(now=clock.monotonic)
            self.assertEqual(len(typed_at), 4)
            clock.advance(60)
            self.run_once(now=clock.monotonic)
            self.assertEqual(len(typed_at), 4)
        with self.subTest("after done the need is closed"):
            clock.advance(3600)
            self.needs[:] = []
            self.run_once(now=clock.monotonic)
            self.assertEqual(len(typed_at), 4)

    def test_two_boards(self):
        inner = []

        def second_board(*args):
            inner.append(args)
            self.run_once()
            return True

        self.type_mock.side_effect = second_board
        self.run_once()
        self.assertEqual(len(inner), 1)
        self.assertEqual(self.type_mock.call_count, 1, "the second board finds the count and the window")
        self.assertEqual(self.count(), 1)

    def test_failed_typing_counts(self):
        self.type_mock.return_value = False
        t0 = time.time()
        self.run_once(now=lambda: t0)
        self.assertEqual(self.count(), 1)
        self.run_once(now=lambda: t0 + 60)
        self.assertEqual(self.type_mock.call_count, 1)

    def test_target_order(self):
        (self.fdir / ".run").mkdir()
        st = self.state(tasks={"2": {"session": "COORD-1"}})
        with self.subTest("a live plan-only asker"):
            (self.fdir / ".run" / "plan-r1.session").write_text("ASK-1")
            got = answers.target(st, need(), live_of("ASK-1", "ORCH-1"), True)
            self.assertEqual(got and got[0], "ASK-1")
            (self.fdir / ".run" / "plan-r1.session").unlink()
        with self.subTest("the live coordinator of the need's task"):
            got = answers.target(st, need(task=2, to="COORD-1:left"), live_of("COORD-1", "ORCH-1"), True)
            self.assertEqual(got and got[0], "COORD-1")
        with self.subTest("the recorded orchestrator; an old orchestrator that asked is never nudged"):
            got = answers.target(st, need(to="OLD-1:left"), live_of("OLD-1", "ORCH-1"), True)
            self.assertEqual(got and got[0], "ORCH-1")
        with self.subTest("the asker when the orchestrator is gone"):
            got = answers.target(st, need(), live_of("ASK-1"), True)
            self.assertEqual(got and got[0], "ASK-1")
        with self.subTest("nobody live"):
            self.assertIsNone(answers.target(st, need(), live_of("OTHER-1"), True))


class ReviewFixTest(NudgeTest):
    """Reproductions of the review findings (new tests; the inherited ones run again, so they are skipped here)."""

    def test_types_fixed_line(self):
        pass

    test_interval_and_limit = test_two_boards = test_failed_typing_counts = test_target_order = test_types_fixed_line

    def typed_line(self):
        self.run_once()
        return self.type_mock.call_args.args[-1]

    def test_command_names_the_folder(self):
        self.assertIn(f"flowy-state {self.fdir} wait approve-plan", self.typed_line())

    def test_partial_snapshot_holds(self):
        self.run_once(complete=False)
        self.type_mock.assert_not_called()
        self.assertIn("agterm error", self.count_file().read_text())

    def test_closed_or_released_feature_is_skipped(self):
        for stage in ("closed", "released"):
            nudge.run([self.state(stage=stage)], live_of("ASK-1"), True)
            self.type_mock.assert_not_called()

    def test_need_done_during_the_screen_read(self):
        def gone(sid, window, pane):
            self.needs[:] = []
            (self.fdir / "state.json").write_text(json.dumps({"feature": "feat", "needs": [], "tasks": {}}))
            return EMPTY
        self.text_mock.side_effect = gone
        self.run_once()
        self.type_mock.assert_not_called()

    def test_unknown_status_and_foreign_program_hold(self):
        for live in (live_of(ask_1={"status": "weird"}), live_of(ask_1={"foreground": ["vim", "claude"]})):
            self.run_once(live)
            self.type_mock.assert_not_called()

    def test_exhausted_makes_no_screen_read(self):
        self.count_file().parent.mkdir(parents=True)
        self.count_file().write_text(json.dumps({"answered": self.needs[0]["answered"], "count": 3, "last": 0, "held": ""}))
        self.run_once()
        self.assertEqual(self.read, [])
        self.assertIn("nudged 3 times", self.count_file().read_text())

    def test_stale_held_is_cleared(self):
        t0 = time.time()
        self.run_once(live_of(ask_1={"status": "active"}), now=lambda: t0)
        self.run_once(now=lambda: t0 + 1)
        self.assertEqual(json.loads(self.count_file().read_text())["count"], 1)
        self.run_once(live_of(ask_1={"status": "active"}), now=lambda: t0 + 2)
        self.run_once(now=lambda: t0 + 3)
        self.assertEqual(json.loads(self.count_file().read_text())["held"], "")


class SessionTypeTest(unittest.TestCase):
    def test_no_delimiter_before_the_text(self):
        with mock.patch.object(agterm, "agterm", return_value={"ok": True}) as call:
            self.assertTrue(agterm.session_type("S-1", None, "S-1:left", "flowy: x"))
        args = call.call_args.args
        self.assertEqual(args[-1], "flowy: x")
        self.assertNotIn("--", args)


class NextStepTest(Case):
    def test_known_hold_from_the_snapshot(self):
        st, n = self.state(), need()
        live = live_of(ask_1={"foreground": ["codex"]})
        self.assertIn("nudge held (not a Claude session)", answers.next_step(st, n, live=live, complete=True, fdir=self.fdir))
        live = live_of(ask_1={"status": "active"})
        self.assertEqual(answers.next_step(st, n, live=live, complete=True, fdir=self.fdir), "nudge held (session is busy)")

    def test_exhaustion_comes_first(self):
        n = need()
        self.count_file().parent.mkdir(parents=True)
        self.count_file().write_text(json.dumps({"answered": n["answered"], "count": 3, "held": "session is busy"}))
        got = answers.next_step(self.state(), n, live=live_of("ASK-1"), complete=True, fdir=self.fdir)
        self.assertTrue(got.startswith("nudge held (nudged 3 times)"), got)


@unittest.skipIf(board is None, "textual is not installed")
class BoardHookTest(BoardCase):
    async def run_load(self, in_agterm):
        live = {"S-1": session("S-1")}
        with workspaces({"alpha": {"feat": {}}}), \
                mock.patch.object(agterm, "live_snapshot", return_value=(live, True)), \
                mock.patch.object(nudge, "run") as run:
            app = board.Board()
            app.in_agterm = in_agterm
            with mock.patch.object(app, "signal_status"):
                async with app.run_test() as pilot:
                    await pilot.app.workers.wait_for_complete()
                    await pilot.pause()
                    return run, app.features, live

    async def test_load_nudges_in_agterm(self):
        run, features, live = await self.run_load(True)
        run.assert_called()
        args = run.call_args.args
        self.assertEqual([st["feature"] for st in args[0]], ["feat"])
        self.assertEqual(len(args[0]), len(features))
        self.assertEqual(args[1], live)
        self.assertEqual(args[2], True)
        run, _, _ = await self.run_load(False)
        run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
