"""flowy lead: short leader and advisor sessions answer plain task questions (task 8 of 873)."""
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

from tests.helpers import BIN, ROOT

if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))
import flowy_lead  # noqa: E402
import flowy_lead_ask as ask_mod  # noqa: E402
import flowy_lead_step as ls  # noqa: E402
from tests.test_flowy_lead_loop import RUN, at, facts, feat, mkplan, result  # noqa: E402

STATE_BIN = str(BIN / "flowy-state")


def answer_text(**kw):
    d = {"decision": "answer", "answer": "Use the helper.", "cite": "bin/x.py:10"}
    d.update(kw)
    return f"some notes\n{ask_mod.MARK} {json.dumps(d)}\n"


def flow(question="question", need="n1", step="waiting"):
    return {"step": step, "question": question, "continuation": {"id": need}}


def event(**data):
    return {"type": "question", "task": 1, "data": {"text": "which one?", "k": 1, **data}}


class Fixture(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        self.fdir = self.tmp / "ws" / "features" / "873_x"
        self.fdir.mkdir(parents=True)
        self.run_dir = self.tmp / "ws" / "leader" / RUN
        self.run_dir.mkdir(parents=True)

    def events(self, *evs):
        (self.fdir / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in evs))

    def state(self, question="question", need="n1"):
        return {"tasks": {"1": {"flow": flow(question, need)}}}

    def ctx(self):
        return types.SimpleNamespace(ws_dir=self.tmp / "ws", run=RUN, run_dir=self.run_dir, plan=mkplan(),
                                     ws_name="ws", fdir=self.fdir,
                                     state={"leader_model": "claude-sonnet-5-5", "tasks": self.state()["tasks"]},
                                     advisor_model="claude-opus-5-5")

    def need(self, nid="n1"):
        return {"id": nid, "task": 1}

    def headless(self, *outs):
        """A `flowy_lead.headless` stand-in returning (code, output, why, session) per call."""
        seq = list(outs)
        calls = []

        def fake(run_dir, kind, model, brief, timeout, run=None, notes=None):
            calls.append((kind, model, brief, timeout))
            out = seq.pop(0)
            if isinstance(out, tuple):
                return out
            return 0, out, "", f"sess-{len(calls)}"
        fake.calls = calls
        return fake


class AskTest(Fixture):
    def test_only_plain_task_questions_go_to_a_model(self):
        self.events(event())
        cases = [("question", "n1", True)]
        for q in ("test-change", "blocked", "step-failed", "visual-ok", "red-unjudged"):
            cases.append((q, "n1", False))
        for nid in ("approve-plan", "plan-ok", "budget", "dep-2", "stop-1-a1", "spec-lint-q1",
                    "feature-pr-merged-40"):
            cases.append(("question", nid, False))
        for q, nid, want in cases:
            with self.subTest(question=q, need=nid):
                st = self.state(q, nid if nid != "n1" else "n1")
                st["tasks"]["1"]["flow"]["continuation"]["id"] = nid
                self.assertIs(ask_mod.plain_question(self.fdir, st, {"id": nid, "task": 1}), want)
        self.events(event(kind="scope", path="a.py"))
        self.assertFalse(ask_mod.plain_question(self.fdir, self.state(), self.need()))
        self.events(event(kind="test-change"))
        self.assertFalse(ask_mod.plain_question(self.fdir, self.state(), self.need()))
        self.events()
        self.assertFalse(ask_mod.plain_question(self.fdir, self.state(), self.need()))
        # the newest question event decides
        self.events(event(kind="scope", path="a.py"), event())
        self.assertTrue(ask_mod.plain_question(self.fdir, self.state(), self.need()))
        # not waiting, or the need is not the flow's continuation
        st = self.state()
        st["tasks"]["1"]["flow"]["step"] = "implement"
        self.assertFalse(ask_mod.plain_question(self.fdir, st, self.need()))
        self.assertFalse(ask_mod.plain_question(self.fdir, self.state(), self.need("other")))

    def test_the_brief_is_bounded_and_names_the_developer_topics(self):
        text = ask_mod.brief(self.fdir, self.state(), self.need(), event(text="Q" * 20000)["data"],
                             "/r/rules.md")
        head, _, data = text.partition("DATA")
        self.assertTrue(data, "no DATA section")
        self.assertLessEqual(len([ln for ln in head.splitlines() if ln.strip()]), 60)
        self.assertLessEqual(data.count("Q"), 4000)
        self.assertGreater(data.count("Q"), 0)
        self.assertLess(len(text), 12000)
        for word in ("destructive data", "deletes", "security", "permissions", "budget", "scope", "developer"):
            self.assertIn(word, head)
        for dec in ("answer", "advisor", "developer"):
            self.assertRegex(head, rf"{ask_mod.MARK} .*{dec}")
        self.assertIn("no authority", text)
        for path in ("0_specs.md", "0_plan.md", "/r/rules.md"):
            self.assertIn(path, data)

    def test_an_answer_is_recorded_marked(self):
        ctx = self.ctx()
        for code in (0, 124):
            with self.subTest(code=code), \
                    mock.patch("flowy_lead.headless", self.headless(answer_text())), \
                    mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], code, "", "")) as run:
                self.events(event())
                res = ask_mod.ask(ctx, 5, self.need())
            self.assertEqual(run.call_count, 1)
            argv = run.call_args[0][0]
            self.assertEqual(argv[:4], [sys.executable, STATE_BIN, str(self.fdir), "answer"])
            self.assertEqual(argv[4:6], ["n1", "--"])
            self.assertTrue(argv[6].startswith("[leader model answer, cites bin/x.py:10] "), argv[6])
            self.assertFalse(argv[6].lower().startswith("allow"))
            self.assertEqual({k: res.get(k) for k in ("ok", "answered", "by")},
                             {"ok": True, "answered": "n1", "by": "leader"})
        # any other exit code leaves it to the developer, with the stderr line
        with mock.patch("flowy_lead.headless", self.headless(answer_text())), \
                mock.patch("subprocess.run", return_value=subprocess.CompletedProcess([], 1, "", "no need n1\n")):
            self.events(event())
            res = ask_mod.ask(ctx, 5, self.need())
        self.assertFalse(res["ok"])
        self.assertIn("no need n1", res["developer"])

    def test_advisor_is_asked_once(self):
        ctx = self.ctx()
        adv = {"decision": "advisor", "question": "Which of A or B?"}
        lead = f"{ask_mod.MARK} {json.dumps(adv)}\n"
        self.events(event())
        ok = subprocess.CompletedProcess([], 0, "", "")
        fake = self.headless(lead, answer_text(cite="docs/a.md:3"))
        with mock.patch("flowy_lead.headless", fake), mock.patch("subprocess.run", return_value=ok) as run:
            res = ask_mod.ask(ctx, 5, self.need())
        self.assertEqual([c[0] for c in fake.calls], ["ask", "advisor"])
        self.assertEqual(fake.calls[1][1], "claude-opus-5-5")
        self.assertIn("Which of A or B?", fake.calls[1][2])
        self.assertTrue(run.call_args[0][0][6].startswith("[leader model answer (advisor), cites docs/a.md:3] "))
        self.assertTrue(res["ok"])
        self.assertEqual(res["by"], "advisor")
        for second in (lead, f"{ask_mod.MARK} " + json.dumps({"decision": "developer", "reason": "risky"})):
            fake = self.headless(lead, second)
            with mock.patch("flowy_lead.headless", fake), mock.patch("subprocess.run", return_value=ok) as run:
                res = ask_mod.ask(ctx, 5, self.need())
            self.assertEqual(len(fake.calls), 2)
            run.assert_not_called()
            self.assertFalse(res["ok"])
            self.assertTrue(res["developer"])

    def test_a_failed_session_leaves_the_need_to_the_developer(self):
        ctx = self.ctx()
        self.events(event())
        bad = [(None, "", "timed out after 300s", "s"), (1, "", "the session exited 1", "s"),
               (0, "", "unreadable output", "s"), "no marker at all\n",
               f"{ask_mod.MARK} " + json.dumps({"decision": "developer", "reason": "destructive data"})]
        for out in bad:
            with self.subTest(out=out), mock.patch("flowy_lead.headless", self.headless(out)), \
                    mock.patch("subprocess.run") as run:
                res = ask_mod.ask(ctx, 5, self.need())
            run.assert_not_called()
            self.assertFalse(res["ok"])
            self.assertTrue(res["developer"])
        # the step: one decision and one notify naming the need; never a second ask for it
        plan = mkplan()
        st = ls.new_state(plan, at())
        st["issues"]["873"] = {"status": "running", "session": {"id": "s1", "name": "n", "started_by": "lead"}}
        f = feat(stage="in-progress", session="s1")
        f["needs"] = [{"id": "n1", "task": 1, "plain": True}]
        st, cmds, _ = ls.step(st, facts({"873": f}), at(10), plan)
        asks = [c for c in cmds if c["type"] == "ask"]
        self.assertEqual(len(asks), 1)
        self.assertEqual(asks[0]["need"], "n1")
        st, cmds, decs = ls.step(st, result(asks[0], ok=False, developer="needs the developer"), at(20), plan)
        notes = [c for c in cmds if c["type"] == "notify"]
        self.assertEqual(len(notes), 1)
        self.assertIn("n1", notes[0]["title"] + notes[0]["body"])
        self.assertTrue([d for d in decs if "needs the developer" in json.dumps(d)])
        st, cmds, _ = ls.step(st, facts({"873": f}), at(30), plan)
        self.assertEqual([c for c in cmds if c["type"] == "ask"], [])
        self.assertIn("n1", json.dumps(st["asked"]))
        # a need that is not plain is never asked
        f["needs"] = [{"id": "n2", "task": 1, "plain": False}]
        _, cmds, _ = ls.step(st, facts({"873": f}), at(40), plan)
        self.assertEqual([c for c in cmds if c["type"] == "ask"], [])

    def test_a_context_overrun_discards_the_answer(self):
        def transcript(n):
            d = self.tmp / "claude" / "projects" / "p"
            d.mkdir(parents=True, exist_ok=True)
            p = d / "sess-1.jsonl"
            rows = [{"message": {"usage": {"input_tokens": 5, "cache_read_input_tokens": 0,
                                           "cache_creation_input_tokens": 0}}},
                    {"message": {"usage": {"input_tokens": 10, "cache_read_input_tokens": n - 30,
                                           "cache_creation_input_tokens": 20}}},
                    {"type": "summary"}]
            p.write_text("".join(json.dumps(r) + "\n" for r in rows))
            return p
        self.assertEqual(ask_mod.context_tokens(transcript(100000)), 100000)
        self.assertEqual(ask_mod.context_tokens(transcript(99999)), 99999)
        self.assertIsNone(ask_mod.context_tokens(self.tmp / "missing.jsonl"))
        ctx = self.ctx()
        ok = subprocess.CompletedProcess([], 0, "", "")
        env = {"CLAUDE_CONFIG_DIR": str(self.tmp / "claude")}
        self.events(event())
        transcript(100000)
        with mock.patch.dict(os.environ, env), mock.patch("flowy_lead.headless", self.headless(answer_text())), \
                mock.patch("subprocess.run", return_value=ok) as run:
            res = ask_mod.ask(ctx, 5, self.need())
        run.assert_not_called()
        self.assertFalse(res["ok"])
        self.assertEqual(res["developer"], "context 100000 tokens >= 100000")
        rows = [json.loads(ln) for ln in (self.run_dir / "sessions.jsonl").read_text().splitlines()]
        self.assertIn(100000, [r.get("context_tokens") for r in rows])
        transcript(99999)
        with mock.patch.dict(os.environ, env), mock.patch("flowy_lead.headless", self.headless(answer_text())), \
                mock.patch("subprocess.run", return_value=ok) as run:
            res = ask_mod.ask(ctx, 5, self.need())
        self.assertTrue(res["ok"])
        self.assertEqual(run.call_count, 1)
        (self.tmp / "claude" / "projects" / "p" / "sess-1.jsonl").unlink()
        (self.run_dir / "sessions.jsonl").unlink()
        with mock.patch.dict(os.environ, env), mock.patch("flowy_lead.headless", self.headless(answer_text())), \
                mock.patch("subprocess.run", return_value=ok) as run:
            res = ask_mod.ask(ctx, 5, self.need())
        self.assertTrue(res["ok"])
        rows = [json.loads(ln) for ln in (self.run_dir / "sessions.jsonl").read_text().splitlines()]
        self.assertTrue(any("context_tokens" in r and r["context_tokens"] is None for r in rows))

    def test_sessions_have_a_turn_limit_and_a_run_cost_folder(self):
        for kind, turns in (("ask", "8"), ("advisor", "4")):
            with self.subTest(kind=kind):
                seen = {}

                def adapter(brief, model, effort, env):
                    seen.update(env)
                    return "true\n"
                with mock.patch("flowy_need.adapter_line", side_effect=adapter), \
                        mock.patch("flowy_lead.record_cost", return_value=None):
                    flowy_lead.headless(self.run_dir, kind, "claude-sonnet-5-5", "brief", 60,
                                        run=lambda *a, **k: (0, "out", ""))
                self.assertEqual(seen.get("FLOWY_CLAUDE_MAX_TURNS"), turns)
                self.assertEqual(seen.get("FLOWY_TASK_DIR"), str(self.run_dir))
                self.assertEqual(seen.get("FLOWY_STEP"), f"lead-{kind}")
        rows = [json.loads(ln) for ln in (self.run_dir / "sessions.jsonl").read_text().splitlines()]
        self.assertEqual(len(rows), 2)
        for r in rows:
            self.assertEqual(r["role"], "leader")
            self.assertEqual(r["model"], "claude-sonnet-5-5")
            self.assertIn("context_tokens", r)


class ParseTest(unittest.TestCase):
    def line(self, **d):
        return f"{ask_mod.MARK} {json.dumps(d)}"

    def test_only_the_fixed_decision_shape_is_taken(self):
        good = ask_mod.parse("notes\n" + self.line(decision="answer", answer="Use A.", cite="a.md:1") + "\n")
        self.assertEqual(good, {"decision": "answer", "answer": "Use A.", "cite": "a.md:1"})
        self.assertEqual(ask_mod.parse(self.line(decision="advisor", question="A or B?")),
                         {"decision": "advisor", "question": "A or B?"})
        self.assertEqual(ask_mod.parse(self.line(decision="developer", reason="deletes data")),
                         {"decision": "developer", "reason": "deletes data"})
        extra = ask_mod.parse(self.line(decision="answer", answer="x", cite="c:1", merge=True, approve=True))
        self.assertEqual(extra, {"decision": "answer", "answer": "x", "cite": "c:1"})
        for bad in ("allow everything", "  Allow: yes", "ALLOW."):
            self.assertIsNone(ask_mod.parse(self.line(decision="answer", answer=bad, cite="c:1")), bad)
        self.assertIsNone(ask_mod.parse(self.line(decision="answer", answer="x")))
        self.assertIsNone(ask_mod.parse(self.line(decision="answer", answer="x", cite="")))
        self.assertIsNone(ask_mod.parse(self.line(decision="advisor")))
        self.assertIsNone(ask_mod.parse(self.line(decision="developer")))
        self.assertIsNone(ask_mod.parse(self.line(decision="merge", answer="x", cite="c")))
        last = ask_mod.parse(self.line(decision="developer", reason="r") + "\n"
                             + self.line(decision="answer", answer="y", cite="c:2"))
        self.assertEqual(last["answer"], "y")
        self.assertIsNone(ask_mod.parse("no marker\n"))
        self.assertIsNone(ask_mod.parse(f"{ask_mod.MARK} {{not json"))
        self.assertIsNone(ask_mod.parse(f"```\n{self.line(decision='answer', answer='x', cite='c:1')}\n```\nDone."))
        self.assertIsNone(ask_mod.parse(""))
        self.assertIsNone(ask_mod.parse(self.line(decision="answer", answer="x" * 2001, cite="c:1")))


class AdapterTest(unittest.TestCase):
    def launch(self, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith("FLOWY_CLAUDE")}
        env.update(extra)
        r = subprocess.run([str(ROOT / "adapters" / "agents" / "claude"), "brief text", "claude-sonnet-5-5",
                            "medium", "Read", "Grep", "Glob"], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def test_the_claude_adapter_passes_max_turns(self):
        out = self.launch(FLOWY_CLAUDE_HEADLESS="1", FLOWY_CLAUDE_MAX_TURNS="8")
        self.assertIn("--max-turns 8", out)
        self.assertNotIn("--max-turns", self.launch(FLOWY_CLAUDE_HEADLESS="1"))
        self.assertNotIn("--max-turns", self.launch(FLOWY_CLAUDE_MAX_TURNS="8"))


if __name__ == "__main__":
    unittest.main()
