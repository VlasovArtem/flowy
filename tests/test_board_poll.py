"""Polled needs: the board records the answer and sends nothing; the tick raises them (AC-8, AC-9, AC-10)."""
import contextlib
import fcntl
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from tests import test_board_deliver as deliver_tests
from tests import test_board_screens as screens
from tests import test_flowy_tick as tick_tests
from tests.board_case import BoardCase
from tests.helpers import ROOT, write

sys.path.insert(0, str(ROOT / "tui"))
import agterm  # noqa: E402
import board_model  # noqa: E402

try:
    import textual  # noqa: F401
    from textual.widgets import Input, Static
except ImportError:
    board = None
else:
    import board

FLOWY = str(ROOT / "bin" / "flowy")
STATE = str(ROOT / "bin" / "flowy-state")
MSG = str(ROOT / "bin" / "flowy-msg")
SPAWN = str(ROOT / "bin" / "flowy-spawn")
SIZE = (160, 50)


def polled(nid="tq-1-1", text="which one?", **extra):
    """A need as the tick raises it: polled, with no address."""
    return {"id": nid, "text": text, "task": None, "reply": "board", "poll": True, "kind": "question",
            "since": "2026-01-02T10:00:00", **extra}


@contextlib.contextmanager
def feature(*needs):
    """One feature with these needs, read and written by the real flowy-state: yields its folder."""
    with screens.workspaces({"alpha": {"feat": {"needs": list(needs)}}}) as root, \
            mock.patch.dict(os.environ), \
            mock.patch.object(agterm, "has_agterm", return_value=True):
        os.environ.pop("FLOWY_RESULT", None)
        yield root / "alpha/features/feat"


@contextlib.contextmanager
def processes(tick_error=None):
    """Fake the detached tick, flowy-msg and flowy-spawn; yields the (argv, kwargs) of each. The rest is real."""
    real, seen = subprocess.Popen, []

    def popen(argv, *args, **kwargs):
        words = [str(a) for a in argv] if isinstance(argv, (list, tuple)) else [str(argv)]
        if words[0] in (FLOWY, MSG, SPAWN) and (words[0] != FLOWY or words[1:2] == ["tick"]):
            seen.append((words, kwargs))
            if words[0] == FLOWY and tick_error:
                raise tick_error
            fake = mock.MagicMock(pid=4242, returncode=0, args=words)
            fake.__enter__.return_value = fake
            fake.communicate.return_value = ("", "")
            fake.poll.return_value = fake.wait.return_value = 0
            return fake
        return real(argv, *args, **kwargs)

    with mock.patch.object(subprocess, "Popen", side_effect=popen):
        yield seen


def stored(fdir, i=0):
    return json.loads((fdir / "state.json").read_text(encoding="utf-8"))["needs"][i]


def preview(app):
    return app.screen.query_one("#preview", Static).render().plain


@unittest.skipIf(board is None, "textual is not installed")
class PollTest(BoardCase):
    def tick_fixture(self):
        """The `flowy-tick` fixture of tests/test_flowy_tick.py, as a helper of this test."""
        if not tick_tests.HAS_YQ:
            self.skipTest("yq is required")
        cls = type("TickFixture", (tick_tests.TickTest,), {})
        cls.setUpClass()
        self.addCleanup(cls.doClassCleanups)
        fixture = cls("test_one_call_reaches_done")
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        return fixture

    async def send(self, pilot, nid, text):
        """Open the form of the need, type a free-text answer and send it."""
        await screens.open_row(pilot, f"n:feat:{nid}")
        self.assertEqual(len(screens.forms(pilot.app)), 1, "the polled need is answerable")
        screens.choose(pilot.app, "Other")
        pilot.app.screen.query_one("#other", Input).value = text
        await screens.settle(pilot)
        pilot.app.clear_notifications()
        await pilot.press("ctrl+s")
        await screens.settle(pilot)

    def assert_note(self, app, text):
        found = [n for n in app._notifications if text in n.message]
        self.assertTrue(found, f"{text!r} not in {screens.notes(app)}")
        self.assertFalse(found[0].markup, "notifications with dynamic text must not parse markup")

    def test_tq_need_polled(self):
        tick = self.tick_fixture()
        tick.set_task(runner="tick")
        question = ["question", {"k": 1, "text": "which one?", "options": ["A", "B"]}]
        tick.behave(tests=[question], decider=[["decided", {"decision": "ask"}]])
        tick.env.update(AGTERM_SESSION_ID="TICK-SESSION", AGTERM_PANE_ID="left")  # the tick has no asker
        tick.tick()
        tick.asked("tq-3-1")
        (need,) = tick.needs()
        self.assertEqual((need.get("reply"), need.get("poll"), need.get("kind"), need.get("options")),
                         ("board", True, "question", ["A", "B"]))
        self.assertEqual(need["task"], "3")
        self.assertNotIn("to", need)
        self.assertIn("which one?", need["text"])

    async def test_board_answer_triggers_tick(self):
        for label, extra, has_agterm in (("no address", {}, True), ("with address", {"to": screens.ADDR}, True),
                                         ("harness", {}, False)):
            with self.subTest(label), feature(polled(**extra)) as fdir, processes() as seen, \
                    mock.patch.object(agterm, "has_agterm", return_value=has_agterm):
                async with board.Board().run_test(size=SIZE) as pilot:
                    await screens.open_inbox(pilot)
                    await self.send(pilot, "tq-1-1", "use A")
                    self.assertEqual(stored(fdir)["answer"], "use A")
                    self.assertNotIn("delivery", stored(fdir), "nothing is delivered")
                    self.assertEqual([argv for argv, _ in seen], [[FLOWY, "tick", "feat"]],
                                     "one tick, no flowy-msg, no spawn")
                    kwargs = seen[0][1]
                    self.assertTrue(kwargs.get("start_new_session"), "the tick is detached")
                    self.assertEqual(kwargs["env"]["FLOWY_WS"], "alpha")
                    self.assertFalse(kwargs.get("shell"))

    async def test_tick_trigger_failure_noted(self):
        with feature(polled()) as fdir, processes(tick_error=OSError("tick boom")) as seen:
            async with board.Board().run_test(size=SIZE) as pilot:
                await screens.open_inbox(pilot)
                await self.send(pilot, "tq-1-1", "use A")
                self.assertEqual(len(seen), 1, seen)
                self.assertEqual(stored(fdir)["answer"], "use A")
                self.assert_note(pilot.app, "tick boom")
                log = fdir / ".run" / "tick.log"
                self.assertTrue(log.is_file(), "the failure is logged")
                self.assertIn("tick boom", log.read_text(encoding="utf-8"))

    async def test_answer_length_limits(self):
        for label, text in (("empty", "   "), ("too long", "x" * 2001)):
            with self.subTest(label), feature(polled()) as fdir, processes() as seen, \
                    mock.patch.object(agterm, "run_flowy_state", wraps=agterm.run_flowy_state) as state:
                async with board.Board().run_test(size=SIZE) as pilot:
                    await screens.open_inbox(pilot)
                    await self.send(pilot, "tq-1-1", text)
                    state.assert_not_called()
                    self.assertNotIn("answer", stored(fdir))
                    self.assertEqual(seen, [])
                    self.assertTrue(screens.notes(pilot.app), "the refusal is shown")
                    self.assertEqual(len(screens.forms(pilot.app)), 1, "the form stays for another try")
        with self.subTest("longest allowed"), feature(polled()) as fdir, processes():
            async with board.Board().run_test(size=SIZE) as pilot:
                await screens.open_inbox(pilot)
                await self.send(pilot, "tq-1-1", "x" * 2000)
                self.assertEqual(stored(fdir)["answer"], "x" * 2000)

    async def test_freetext_no_options(self):
        with feature(polled()) as fdir, processes():
            async with board.Board().run_test(size=SIZE) as pilot:
                await screens.open_inbox(pilot)
                await screens.open_row(pilot, "n:feat:tq-1-1")
                self.assertEqual(screens.radio_labels(pilot.app), ["Other"])
                screens.choose(pilot.app, "Other")
                pilot.app.screen.query_one("#other", Input).value = "my own words"
                await screens.settle(pilot)
                self.assertIn("my own words", preview(pilot.app))
                self.assertNotIn("flowy-msg", preview(pilot.app), "a polled answer is not sent")
                await pilot.press("ctrl+s")
                await screens.settle(pilot)
                self.assertEqual(stored(fdir)["answer"], "my own words")

    async def test_second_answer_refused(self):
        with feature(polled()) as fdir, processes() as seen:
            async with board.Board().run_test(size=SIZE) as pilot:
                await screens.open_inbox(pilot)
                await screens.open_row(pilot, "n:feat:tq-1-1")
                # someone else answers after the board has read the need
                screens.edit_state(fdir, lambda st: st["needs"][0].update(answer="first", answered="2026-01-02"))
                await self.send(pilot, "tq-1-1", "second")
                self.assertEqual(stored(fdir)["answer"], "first")
                self.assert_note(pilot.app, "already answered: first")
                self.assertEqual(seen, [], "a refused answer starts nothing")

    def test_concurrent_answers_one_winner(self):
        with tempfile.TemporaryDirectory() as tmp:
            fdir = pathlib.Path(tmp) / "features" / "feat"
            write(fdir, "state.json", json.dumps({"feature": "feat", "stage": "todo", "tasks": {},
                                                  "needs": [polled()]}))
            env = {k: v for k, v in os.environ.items() if k != "FLOWY_RESULT"}
            running = {text: subprocess.Popen([STATE, str(fdir), "answer", "tq-1-1", "--", text], env=env,
                                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                       for text in ("one", "two")}
            done = {text: (p.communicate(timeout=60), p.returncode) for text, p in running.items()}
            self.assertEqual(sorted(code for _, code in done.values()), [0, 1], done)
            winner = next(text for text, (_, code) in done.items() if code == 0)
            self.assertEqual(stored(fdir)["answer"], winner)

    def test_many_triggers_one_answered(self):
        tick = self.tick_fixture()
        tick.ask(None)
        tick.asked("tq-3-1")
        (tick.hook / "unlock.hold").write_text("")
        holder = tick.start_tick()
        tick.until(lambda: (tick.hook / "unlock.at").exists(), "the holder of the lock")
        with open(tick.feature / ".run" / "tick.lock", "a") as lock:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        tick.state("answer", "tq-3-1", "use A")
        for _ in range(3):
            done = subprocess.run([str(tick.fh / "bin" / "flowy"), "tick", "demo"], cwd=tick.repo, env=tick.env,
                                  capture_output=True, text=True, timeout=tick_tests.WAIT)
            self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(tick.events("answered"), [], "the lock is held")
        (tick.hook / "unlock.go").write_text("")
        self.assertEqual(holder.wait(timeout=tick_tests.WAIT), 0)
        tick.ended("done")
        self.assertEqual([e["data"]["answer"] for e in tick.events("answered")], ["use A"])

    async def test_polled_answered_not_offered(self):
        needs = [polled("tq-1-1", answer="use A"), polled("tq-2-1")]
        items = board_model.inbox_items([{"feature": "feat", "stage": "todo", "tasks": {}, "needs": needs}])
        by_id = {i["need"]["id"]: i for i in items}
        self.assertEqual((by_id["tq-1-1"]["answerable"], by_id["tq-1-1"]["marker"]), (False, "answered (polled)"))
        self.assertEqual((by_id["tq-2-1"]["answerable"], by_id["tq-2-1"]["marker"]), (True, ""))

        with feature(polled("tq-1-1", "keep?", answer="use A")), processes() as seen:
            async with board.Board().run_test(size=SIZE) as pilot:
                await screens.open_inbox(pilot)
                self.assertIn("answered (polled)", "\n".join(screens.row_lines(pilot.app, "n:feat:tq-1-1")))
                await screens.open_row(pilot, "n:feat:tq-1-1")
                self.assertEqual(screens.forms(pilot.app), [])
                self.assertEqual(seen, [])

    def test_tq_id_without_poll_is_polled(self):
        old = {"id": "tq-3-1", "text": "which one?", "task": None, "since": "2026-01-02T10:00:00"}
        with feature(old):
            (item,) = board_model.inbox_items(board_model.load_features())
        self.assertEqual((item["need"].get("reply"), item["need"].get("poll"), item["answerable"]),
                         ("board", True, True))

    async def test_poll_need_no_message(self):
        with self.subTest("question"), feature(polled("q1", to=screens.ADDR)) as fdir, processes() as seen, \
                mock.patch.object(agterm, "deliver", return_value=True) as deliver:
            async with board.Board().run_test(size=SIZE) as pilot:
                await screens.open_inbox(pilot)
                await self.send(pilot, "q1", "Soft")
                self.assertEqual(stored(fdir)["answer"], "Soft")
                deliver.assert_not_called()
                self.assertEqual(seen, [], "no flowy-msg, no spawn, and no tick for a planning need")

        plan = polled("approve-plan", "approve the plan", kind="plan-review", to=screens.ADDR)
        with self.subTest("plan review"), feature(plan) as fdir, processes() as seen, \
                mock.patch.object(agterm, "webrev", return_value=(0, "looks good")), \
                mock.patch.object(agterm, "deliver", return_value=True) as deliver:
            write(fdir, "1_plan.md", "# plan\n")
            async with board.Board().run_test(size=SIZE) as pilot:
                await screens.open_inbox(pilot)
                await screens.open_row(pilot, "n:feat:approve-plan")
                await screens.settle(pilot)
                self.assertEqual(stored(fdir).get("answer"), "reviewed reviews/plan-1.json")
                deliver.assert_not_called()
                self.assertEqual(seen, [])

        with self.subTest("deliver"), tempfile.TemporaryDirectory() as tmp:
            fdir = pathlib.Path(tmp)
            st = {"feature": "feat", "repo": tmp, "tasks": {}, "needs": [polled("q1", to=screens.ADDR)],
                  "orchestrator": None}
            write(fdir, "state.json", json.dumps(st))
            run = deliver_tests.FakeRun()
            sent = agterm.deliver({**st, "_dir": fdir, "_ws": "alpha"}, "ANSWER q1: Soft", need_id="q1",
                                  to=screens.ADDR, brief_kind="answer", brief_ref="q1", live={}, complete=True,
                                  run=run)
            self.assertTrue(sent)
            self.assertEqual(run.argvs(MSG) + run.argvs(SPAWN), [])

    async def test_answer_nobody_waiting_shown(self):
        # a plan review needs agterm to be answered, so a free-text planning need stands in for approve-plan
        with feature(polled("q1", "keep?", to=screens.ADDR)) as fdir, processes() as seen, \
                mock.patch.object(agterm, "has_agterm", return_value=False):
            async with board.Board().run_test(size=SIZE) as pilot:
                await screens.open_inbox(pilot)
                await self.send(pilot, "q1", "Soft")
                self.assertEqual(stored(fdir)["answer"], "Soft")
                self.assert_note(pilot.app, "feat: q1 recorded, nobody is waiting: type `continue` in the session "
                                            "or run /flowy-feature feat")
                row = "\n".join(screens.row_lines(pilot.app, "n:feat:q1"))
                self.assertIn("nobody is waiting", row)
                self.assertEqual(seen, [], "no orchestrator spawned")

    async def test_asker_not_live_shown(self):
        live = {"ASKER-1": deliver_tests.session("ASKER-1")}
        exited = {"ASKER-1": deliver_tests.session("ASKER-1", exited=True)}
        for label, snapshot, complete, gone in (("gone", {}, True, True), ("live", live, True, False),
                                                ("incomplete snapshot", {}, False, False),
                                                ("exited", exited, True, True)):
            with self.subTest(label), feature(polled("q1", "keep?", to=screens.ADDR)), \
                    mock.patch.object(agterm, "live_snapshot", return_value=(snapshot, complete)):
                async with board.Board().run_test(size=SIZE) as pilot:
                    await screens.open_inbox(pilot)
                    row = "\n".join(screens.row_lines(pilot.app, "n:feat:q1"))
                    self.assertEqual("asker not live" in row, gone, row)
                    await screens.open_row(pilot, "n:feat:q1")
                    self.assertEqual(len(screens.forms(pilot.app)), 1, "still answerable")


if __name__ == "__main__":
    unittest.main()
