"""bin/flowy-state, second half of StateTest (split from test_flowy_state to stay under the run-parallel budget)."""
import datetime
import fcntl
import hashlib
import json
import os
import pathlib
import stat
import sys
import tempfile
import types
from unittest import mock

from tests.test_flowy_state import MD, StateBase
from tests.test_flowy_state_close import FAKE_GH
from tests.state_helper import read_local, read_state, write_state

import flowy_engine  # noqa: E402
import flowy_statefile  # noqa: E402
import flowy_step  # noqa: E402

AGENT_VARS = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "CODEX_THREAD_ID", "FLOWY_TASK_DIR")


class StateTest(StateBase):
    def test_missing_command_prints_usage(self):
        fdir, env, _ = self._setup_workspace("myws", "feat")
        for label, args in (("workspace+feature", ("myws", "feat")), ("feature-dir", (str(fdir),))):
            with self.subTest(label):
                r = self._run_raw(*args, env=env, cwd=str(self.dir))
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertEqual(r.stdout, "")
                self.assertIn("flowy-state", r.stderr)
                self.assertIn("sync", r.stderr)
                self.assertIn("show", r.stderr)

    def test_stage_refuses_released_closed(self):
        self.init()
        self.assertEqual(self.st("task", "1", "stage=todo").returncode, 0)
        before = (self.dir / "state.json").read_bytes()  # raw-state-ok
        for args in (("stage", "released"), ("stage", "closed"), ("task", "1", "stage=released"),
                     ("task", "1", "stage=closed")):
            with self.subTest(args=args):
                r = self.st(*args)
                self.assertEqual(r.returncode, 2, r.stdout)
                self.assertIn("use release / close", r.stderr)
                self.assertEqual((self.dir / "state.json").read_bytes(), before)  # raw-state-ok
        r = self.st("task", "1", "stage=merged")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["tasks"]["1"]["stage"], "merged")

    def test_write_does_not_derive(self):
        self.init()
        initial = self.state()["stage"]
        for n in ("1", "2"):
            r = self.st("task", n, "stage=merged")
            self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.state()["stage"], initial)

    def test_tick_task_requests_and_attempt_are_refused_and_close_still_works(self):
        self.init(MD)
        self.put_state(["blocked", "blocked"], "in-progress")
        st = self.state()
        st["engine"] = "tick"
        st["github_repo"] = "o/r"
        st["tasks"]["1"]["runner"] = "tick"
        st["tasks"]["2"]["runner"] = "model"
        write_state(self.dir, st)
        fake = self.dir / "fake"
        fake.mkdir()
        gh = fake / "gh"
        gh.write_text(FAKE_GH)
        gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
        (fake / "gh.json").write_text(json.dumps({}))
        env = {"PATH": f"{fake}{os.pathsep}{os.environ['PATH']}", "FAKE_DIR": str(fake)}
        before = self.raw_state()
        for args in (("request", "retry", '{"task":1}'), ("request", "start-task", '{"task":1}'), ("attempt", "1")):
            with self.subTest(args=args):
                r = self.st_real(*args, env=env)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                for needle in ("task 1", "engine coordinator", f"flowy {flowy_engine.LAST_TICK_RELEASE}"):
                    self.assertIn(needle, r.stderr)
                self.assertNotIn("flowy tick", r.stderr)
                self.assertEqual(self.raw_state(), before)
        with self.subTest("a model task of the same feature"):
            r = self.st_real("request", "retry", '{"task":2}', env=env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(self.state()["requests"][-1]["kind"], "retry")
            self.assertEqual(self.state()["requests"][-1]["payload"]["task"], 2)
            self.assertIn("seen", self.state()["requests"][-1]["payload"])
        with self.subTest("close --task of the tick task"):
            dry = self.st_real("close", "--task", "1", "--dry-run", env=env)
            self.assertEqual(dry.returncode, 0, dry.stderr)
            expect = dry.stdout.splitlines()[-1].split()[-1]
            r = self.st_real("close", "--task", "1", "--expect", expect, "--reason", "dropped", env=env)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(self.state()["tasks"]["1"]["stage"], "closed")

    def test_release_moves_merged_to_released(self):
        self.init(MD)
        self.put_state(["merged", "released", "closed"], "release-ready")
        r = self.st("release")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "ok")
        st = self.state()
        self.assertEqual([st["tasks"][n]["stage"] for n in "123"], ["released", "released", "closed"])
        self.assertEqual(st["stage"], "released")
        self.assertNotEqual(st["tasks"]["1"]["updated"], "2026-01-01T00:00:00")
        _, rows = self.md_rows()
        self.assertEqual([r_.split("|")[2].strip() for r_ in rows], ["released", "released", "closed"])

    def test_release_refuses_open_task(self):
        self.init(MD)
        self.put_state(["merged", "pr-review"], "release-ready")
        before = (self.dir / "state.json").read_bytes()  # raw-state-ok
        r = self.st("release")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("not release-ready: task 2 is pr-review", r.stderr)
        self.assertEqual((self.dir / "state.json").read_bytes(), before)  # raw-state-ok

    def test_release_nothing_to_release(self):
        self.init()
        for stages in ([], ["closed", "closed"]):
            with self.subTest(stages=stages):
                self.put_state(stages, "in-progress")
                before = (self.dir / "state.json").read_bytes()  # raw-state-ok
                r = self.st("release")
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertIn("nothing to release", r.stderr)
                self.assertEqual((self.dir / "state.json").read_bytes(), before)  # raw-state-ok

    def test_old_released_state_loads(self):
        self.init()
        self.put_state(["released", "released"], "released")
        r = self.st("need", "x", "y")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([t["stage"] for t in self.state()["tasks"].values()], ["released", "released"])

    def test_task_write_refused_on_closed(self):
        self.init()
        self.put_state(["todo", "closed"], "in-progress")
        before = (self.dir / "state.json").read_bytes()  # raw-state-ok
        for kv in ("stage=pr-review", "pr=9", "branch=x"):
            with self.subTest(kv=kv):
                r = self.st("task", "2", kv)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("task 2 is closed", r.stderr)
                self.assertEqual((self.dir / "state.json").read_bytes(), before)  # raw-state-ok
        r = self.st("task", "2", "note=x")
        self.assertEqual(r.returncode, 0, r.stderr)
        t = self.state()["tasks"]["2"]
        self.assertEqual((t["stage"], t["note"]), ("closed", "x"))

    def test_stage_refused_on_closed_feature(self):
        self.init()
        self.put_state(["closed"], "closed")
        before = (self.dir / "state.json").read_bytes()  # raw-state-ok
        r = self.st("stage", "in-progress")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("feature is closed", r.stderr)
        self.assertEqual((self.dir / "state.json").read_bytes(), before)  # raw-state-ok

    def test_release_refused_on_closed_feature(self):
        self.init(MD)
        self.put_state(["merged", "closed"], "closed")
        before = [(self.dir / f).read_bytes() for f in ("state.json", "state.md")]
        r = self.st("release")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("feature is closed", r.stderr)
        self.assertEqual([(self.dir / f).read_bytes() for f in ("state.json", "state.md")], before)

    def test_release_requires_merged_feature_pr(self):
        r, _ = self.release_with_feature_pr(7, "OPEN")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("feature PR #7 is OPEN", r.stderr)
        self.assertEqual((self.dir / "state.json").read_bytes(), self.before)  # raw-state-ok

    def test_release_with_merged_feature_pr(self):
        r, calls = self.release_with_feature_pr(7, "MERGED")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual([c[:3] for c in calls], [["pr", "view", "7"]])
        st = self.state()
        self.assertEqual(st["stage"], "released")
        self.assertEqual(st["tasks"]["1"]["stage"], "released")

    def test_release_without_feature_pr_unchanged(self):
        r, calls = self.release_with_feature_pr(None)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(calls, [])
        self.assertEqual(self.state()["stage"], "released")

    def test_release_refused_when_feature_pr_never_opened(self):
        r, calls = self.release_with_feature_pr(None, branch="epic/f")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("feature branch epic/f has no feature PR: run flowy-feature-pr first", r.stderr)
        self.assertEqual(calls, [])
        self.assertEqual((self.dir / "state.json").read_bytes(), self.before)  # raw-state-ok

    def test_need_options_reply_to_kind(self):
        self.init()
        r = self.ok("need", "q1", "soft or hard?", "--option", "Soft (recommended)", "--option", "Hard",
                    "--reply", "board", "--to", "S1:p1", "--kind", "question", "--task", "2")
        self.assertEqual(r.stdout.strip(), "ok")
        n = self.need("q1")
        self.assertEqual(n["text"], "soft or hard?")
        self.assertEqual(n.get("options"), ["Soft (recommended)", "Hard"])
        self.assertEqual((n.get("reply"), n.get("to"), n.get("kind"), n.get("task")), ("board", "S1:p1", "question", "2"))
        self.assert_iso(n["since"])
        self.ok("need", "q2", "line1\r\nline2", "--option", "a\nb", "--kind", "plan-review")
        n = self.need("q2")
        self.assertEqual((n["text"], n.get("options"), n.get("kind")), ("line1 line2", ["a b"], "plan-review"))
        self.ok("need", "q3", "sign off", "--kind", "visual-ok", "--option", "Approve",
                "--option", "Request changes", "--option", "Accept as is")
        n = self.need("q3")
        self.assertEqual((n.get("kind"), n.get("options")), ("visual-ok", ["Approve", "Request changes", "Accept as is"]))

    def test_visual_answer_event_needs_the_developers_stored_answer(self):
        self.init()
        self.reg(1)
        st = self.state()
        action = {"id": "s", "kind": "signoff", "status": "pending", "timeout": 9}
        st["tasks"]["1"].update(attempt=1, flow={"feature": self.dir.name, "task": "1", "attempt": 1, "step": "waiting",
                                                 "open": [], "count": 3, "continuation": action,
                                                 "question": "visual-ok"})
        st["needs"] = [{"id": "tq-1-1", "text": "sign off", "task": "1", "kind": "visual-ok", "since": "2026-01-01T00:00:00"},
                       {"id": "tq-1-2", "text": "sign off", "task": "1", "kind": "visual-ok", "answer": "Approve",
                        "since": "2026-01-01T00:00:00"}]
        write_state(self.dir, st)
        event = {"v": "1.1", "id": "t1-a1-" + hashlib.sha256(json.dumps(["1", 1, "s", "answered"]).encode()).hexdigest()[:16], "feature": self.dir.name,
                 "task": "1", "attempt": 1, "type": "answered", "producer": {"role": "tick"},
                 "ts": "2026-01-01T00:00:00", "action": "s", "data": {"answer": "Approve"}}
        raw = json.dumps(event)
        for label, args in (("no need", ("event", raw)), ("unanswered need", ("event", "--done", "tq-1-1", raw)),
                            ("other text", ("event", "--done", "tq-1-2", json.dumps({**event, "data": {"answer": "Accept as is"}})))):
            with self.subTest(label):
                r = self.st(*args)
                self.assertEqual(r.returncode, 1, r.stdout)
                self.assertFalse((self.dir / "events.jsonl").exists() and "answered" in (self.dir / "events.jsonl").read_text())
        r = self.st("event", "--done", "tq-1-2", raw)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_need_plain_unchanged(self):
        self.init()
        for args, task in ((("x", "text"), None), (("y", "--not a flag", "--task", "3"), "3"), (("z", "--kind"), None)):
            with self.subTest(args=args):
                r = self.ok("need", *args, env={"AGTERM_SESSION_ID": "S9", "AGTERM_PANE_ID": "p2"})
                self.assertEqual(r.stdout.strip(), "ok")
                n = self.need(args[0])
                self.assertEqual(sorted(n), ["id", "since", "task", "text"])
                self.assertEqual((n["text"], n["task"]), (args[1], task))

    def test_need_bad_flags(self):
        self.init()
        cases = {
            "kind": ("--kind", "other"),
            "reply without to": ("--reply", "board"),
            "to without reply": ("--to", "S1"),
            "reply value": ("--reply", "mail", "--to", "S1"),
            "to leading dash": ("--reply", "board", "--to", "-S1"),
            "to space": ("--reply", "board", "--to", "S1 p1"),
            "unknown flag": ("--colour", "red"),
            "option without value": ("--option",),
            "task without value": ("--task",),
        }
        for name, flags in cases.items():
            with self.subTest(name=name):
                r = self.refused(2, "need", "q1", "text", *flags, env=self.NO_AGTERM)
                self.assertIn("flowy-state:", r.stderr)
                if name == "reply without to":
                    self.assertIn("--reply board needs --to or an agterm session", r.stderr)

    def test_need_id_rejected(self):
        self.init()
        for nid in ("../x", "a/b", "a b", "a" * 65, "a..b"):
            for args in (("need", nid, "text"), ("answer", nid, "text"), ("done", nid)):
                with self.subTest(args=args):
                    r = self.refused(2, *args)
                    self.assertIn("flowy-state:", r.stderr)
        self.ok("need", "a" * 64, "text")
        self.ok("need", "A.b_c-1", "text")

    def test_need_reply_default_to(self):
        self.init()
        self.ok("need", "q1", "text", "--reply", "board",
                env={"AGTERM_SESSION_ID": "S9", "AGTERM_PANE_ID": "p2"})
        n = self.need("q1")
        self.assertEqual((n.get("reply"), n.get("to")), ("board", "S9:p2"))

    def test_answer_stores_and_keeps_need(self):
        self.init()
        self.ok("need", "q1", "soft or hard?")
        r = self.ok("answer", "q1", "Soft — keep 30 days")
        self.assertEqual(r.stdout, "Soft — keep 30 days\n")
        n = self.need("q1")
        self.assertEqual((n["text"], n["answer"]), ("soft or hard?", "Soft — keep 30 days"))
        self.assert_iso(n["answered"])

    def test_answer_unknown_id(self):
        self.init()
        self.ok("need", "q1", "text")
        for args in (("nope", "x"), ("nope", "--sent"), ("nope", "--failed", "boom")):
            with self.subTest(args=args):
                r = self.refused(1, "answer", *args)
                self.assertIn("no need nope", r.stderr)

    def test_answer_delivery_flags(self):
        self.init()
        self.ok("need", "q1", "text")
        self.ok("answer", "q1", "yes")
        answered = self.need("q1")["answered"]
        r = self.ok("answer", "q1", "--failed", "boom")
        self.assertEqual(r.stdout.strip(), "ok")
        n = self.need("q1")
        self.assertEqual((n["delivery"], n["delivery_error"], n["answer"], n["answered"]),
                         ("failed", "boom", "yes", answered))
        r = self.ok("answer", "q1", "--sent")
        self.assertEqual(r.stdout.strip(), "ok")
        n = self.need("q1")
        self.assertEqual((n["delivery"], n["answer"]), ("sent", "yes"))
        self.assertNotIn("delivery_error", n)
        self.ok("answer", "q1", "--failed", "again")
        self.ok("answer", "q1", "no")  # a new answer is not delivered yet
        n = self.need("q1")
        self.assertEqual(n["answer"], "no")
        self.assertNotIn("delivery", n)
        self.assertNotIn("delivery_error", n)
        for args in (("q1",), ("q1", "--failed")):
            with self.subTest(args=args):
                self.refused(2, "answer", *args)

    def test_answer_after_double_dash_is_text(self):
        self.init()
        self.ok("need", "q1", "text")
        for text in ("--sent", "--failed", "plain"):
            with self.subTest(text=text):
                r = self.ok("answer", "q1", "--", text)
                self.assertEqual(r.stdout, f"{text}\n")
                n = self.need("q1")
                self.assertEqual(n["answer"], text)
                self.assertNotIn("delivery", n)
        for args in (("q1", "--"), ("q1", "--", "a", "b")):
            with self.subTest(args=args):
                self.refused(2, "answer", *args)

    def test_answer_overwrite(self):
        self.init()
        self.ok("need", "q1", "text")
        self.ok("answer", "q1", "first")
        self.ok("answer", "q1", "second")
        self.assertEqual(self.need("q1")["answer"], "second")
        self.assertEqual(len(self.state()["needs"]), 1)

    def test_answer_prints_normalised_text(self):
        self.init()
        self.ok("need", "q1", "text")
        r = self.ok("answer", "q1", "  one\ntwo\r\n\r\nthree\n")
        self.assertEqual(r.stdout, "one two three\n")
        self.assertEqual(self.need("q1")["answer"], "one two three")

    def test_request_add_and_done(self):
        self.init()
        self.ok("task", "1", "stage=todo")
        self.ok("task", "2", "stage=failed")
        payload = {"title": "T", "what": "W", "depends_on": [2]}
        r = self.ok("request", "add-task", json.dumps(payload))
        self.assertEqual(r.stdout, "r1\n")
        req = self.state()["requests"][0]
        self.assertEqual((req["id"], req["kind"], req["payload"], req["status"]), ("r1", "add-task", payload, "open"))
        self.assert_iso(req["since"])
        self.assertEqual(self.ok("request", "revise-plan", '{"text":"split task 1"}').stdout, "r2\n")
        self.assertEqual(self.ok("request", "retry", '{"task":2}').stdout, "r3\n")
        r = self.ok("request-done", "r1")
        self.assertEqual(r.stdout.strip(), "ok")
        self.assertEqual([(q["id"], q["status"]) for q in self.state()["requests"]],
                         [("r1", "done"), ("r2", "open"), ("r3", "open")])

    def test_request_add_task_with_planner(self):
        """`request add-task --planner ADDR` records the request and the planner marker under one lock."""
        from tests.test_flowy_action_session import AGTERMCTL_STUB
        stub = self.dir / "stub"
        stub.mkdir()
        (stub / "tree.json").write_text(json.dumps([{"id": "S1", "name": "a", "pid": 0},
                                                   {"id": "S9", "name": "b", "pid": 0}]))
        bindir = self.dir / "ctl"
        bindir.mkdir()
        listing = AGTERMCTL_STUB.replace('elif argv[:1] == ["tree"]:', 'elif argv[:2] == ["window", "list"]:\n'
                                         '    print(json.dumps({"result": {"windows": []}}))\n'
                                         'elif argv[:1] == ["tree"]:')
        self.assertIn('"window", "list"', listing)
        (bindir / "agtermctl").write_text(listing)
        (bindir / "agtermctl").chmod(0o755)
        env = {"FLOWY_RUNTIME": "agterm", "AGTERM_ENABLED": "1", "STUB_DIR": str(stub), "FLOWY_NOTIFY": "off",
               "PATH": f"{bindir}{os.pathsep}{os.environ['PATH']}"}
        payload = json.dumps({"title": "Review comments of PR #105", "what": "C1,C2 of <task-dir>/pr/comments.md",
                              "depends_on": []})
        root = self.dir
        count = [0]

        def fresh():
            count[0] += 1
            sub = root / f"f{count[0]}"
            sub.mkdir()
            self.dir = sub
            self.init()
            return sub

        def ask(*extra, payload=payload, kind="add-task"):
            return self.st_real("request", kind, payload, *extra, env=env)

        def marker(sub, rid):
            return sub / ".run" / f"plan-{rid}.session"

        sub = fresh()
        with self.subTest("a: no marker"):
            r = ask("--planner", "S1:P1")
            self.assertEqual((r.returncode, r.stdout), (0, "r1\n"), r.stderr)
            self.assertEqual([(q["id"], q["status"]) for q in self.state()["requests"]], [("r1", "open")])
            self.assertEqual(marker(sub, "r1").read_text(), "S1:P1\n")
            self.assertEqual(stat.S_IMODE(marker(sub, "r1").stat().st_mode), 0o600)
        with self.subTest("b: pending marker of r1"):
            marker(sub, "r1").write_text("pending")
            before = self.raw_state()
            r = ask("--planner", "S1:P1")
            self.assertEqual(r.returncode, 3, r.stderr)
            self.assertIn("planner already running: r1", r.stderr)
            self.assertEqual(self.raw_state(), before)
            self.assertFalse(marker(sub, "r2").exists())
        with self.subTest("c: marker of a session that is not listed"):
            marker(sub, "r1").write_text("S5:P1\n")
            r = ask("--planner", "S1:P1")
            self.assertEqual((r.returncode, r.stdout), (0, "r2\n"), r.stderr)
            self.assertEqual(marker(sub, "r2").read_text(), "S1:P1\n")
        with self.subTest("g: a listed planner of r1"):
            sub = fresh()
            self.assertEqual(ask("--planner", "S1:P1").stdout, "r1\n")
            before = self.raw_state()
            r = ask("--planner", "S9:P1")
            self.assertEqual(r.returncode, 3, r.stderr)
            self.assertIn("planner already running: r1", r.stderr)
            self.assertEqual(self.raw_state(), before)
            self.assertFalse(marker(sub, "r2").exists())
        for name, age, code in (("h: recent request without a marker", 30, 3), ("i: old request without a marker", 200, 0)):
            with self.subTest(name):
                sub = fresh()
                self.assertEqual(self.ok("request", "add-task", payload).stdout, "r1\n")
                st = self.state()
                st["requests"][0]["since"] = (datetime.datetime.now()
                                              - datetime.timedelta(seconds=age)).isoformat(timespec="seconds")
                write_state(sub, st)
                before = self.raw_state()
                r = ask("--planner", "S9:P1")
                self.assertEqual(r.returncode, code, r.stderr)
                if code:
                    self.assertIn("planner already running: r1", r.stderr)
                    self.assertEqual(self.raw_state(), before)
                    self.assertFalse(marker(sub, "r2").exists())
                else:
                    self.assertEqual(r.stdout, "r2\n")
                    self.assertEqual(marker(sub, "r2").read_text(), "S9:P1\n")
        for name, args, kind, body in (("d: revise-plan", ("--planner", "S1:P1"), "revise-plan", '{"text":"x"}'),
                                       ("e: invalid address", ("--planner", "bad addr!"), "add-task", payload),
                                       ("e: address missing", ("--planner",), "add-task", payload)):
            with self.subTest(name):
                sub = fresh()
                before = self.raw_state()
                r = ask(*args, payload=body, kind=kind)
                self.assertEqual(r.returncode, 2, r.stderr)
                self.assertEqual(self.raw_state(), before)
                self.assertFalse((sub / ".run").exists() and list((sub / ".run").glob("plan-*")))
        with self.subTest("f: inside an action"):
            sub = fresh()
            before = self.raw_state()
            r = self.st("request", "add-task", payload, "--planner", "S1:P1", env={**env, "FLOWY_RESULT": str(sub / "r.json")})
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertEqual(self.raw_state(), before)
            self.assertFalse((sub / ".run").exists() and list((sub / ".run").glob("plan-*")))
        with self.subTest("marker not writable"):
            sub = fresh()
            (sub / ".run").write_text("not a folder")
            before = self.raw_state()
            r = ask("--planner", "S1:P1")
            self.assertEqual(r.returncode, 1, r.stderr)
            self.assertEqual(self.raw_state(), before)
        with self.subTest("outside agterm"):
            sub = fresh()
            before = self.raw_state()
            r = self.st_real("request", "add-task", payload, "--planner", "S1:P1", env={**env, "FLOWY_RUNTIME": "harness"})
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn("--planner needs agterm", r.stderr)
            self.assertEqual(self.raw_state(), before)

    def test_request_validates_payload(self):
        self.init()
        self.ok("task", "1", "stage=todo")
        bad = [
            ("add-task", '{"what":"W","depends_on":[]}'),
            ("add-task", '{"title":"T","what":"","depends_on":[]}'),
            ("add-task", '{"title":"T","what":"W","depends_on":[9]}'),
            ("add-task", '{"title":"T","what":"W","depends_on":[1,1]}'),
            ("add-task", '{"title":"T","what":"W","depends_on":"1"}'),
            ("add-task", '{"title":"T","what":"W","depends_on":["1"]}'),
            ("add-task", '{"title":"T","what":"W","depends_on":[true]}'),
            ("add-task", "not json"),
            ("add-task", "[1]"),
            ("revise-plan", "{}"),
            ("revise-plan", '{"text":""}'),
            ("retry", '{"task":9}'),
            ("retry", '{"task":1}'),  # todo is not retryable
            ("bogus", '{"text":"x"}'),
        ]
        for kind, payload in bad:
            with self.subTest(kind=kind, payload=payload):
                r = self.refused(2, "request", kind, payload)
                self.assertIn("flowy-state:", r.stderr)
                self.assertNotIn("unknown command", r.stderr)
        for stage in ("blocked", "stalled"):
            with self.subTest(stage=stage):
                self.ok("task", "1", f"stage={stage}")
                self.refused(2, "request", "retry", '{"task":"1"}')
                self.ok("request", "retry", '{"task":1}')

    def test_request_done_bad_id(self):
        self.init()
        r = self.refused(2, "request-done", "x1")
        self.assertIn("flowy-state:", r.stderr)
        self.assertNotIn("unknown command", r.stderr)
        r = self.refused(1, "request-done", "r9")
        self.assertIn("no request r9", r.stderr)

    def test_orchestrator_since(self):
        self.init()
        self.assertNotIn("orchestrator_since", self.state())
        before = datetime.datetime.now().isoformat(timespec="seconds")
        self.ok("orchestrator", "S1", "p1")
        st = self.state()
        self.assertIn("orchestrator_since", st)
        self.assert_iso(st["orchestrator_since"])
        self.assertTrue(before <= st["orchestrator_since"] <= st["updated"], st["orchestrator_since"])
        self.assertEqual(st["orchestrator"], {"session": "S1", "pane": "p1"})

    # -- adopt (ADR 0076): a feature folder that git brought from another device

    def raw(self, fdir):
        return (fdir / "state.json").read_bytes()  # raw-state-ok

    def make_foreign(self, fdir):
        (fdir / "state.local.json").unlink()
        self.assertTrue(flowy_statefile.is_foreign(fdir))

    def pulled(self, name, **fields):
        """A feature folder written on this device whose local file is then deleted: it reads as foreign."""
        fdir = self.dir / name
        st = {"feature": name, "title": "T", "stage": "in-progress", "needs": [], "approval_required": True,
              "created": "2026-12-20T00:00:00", "requests": [],
              "tasks": {"2": {"stage": "todo", "updated": "2026-12-20T00:00:00"},
                        "3": {"stage": "todo", "updated": "2026-12-20T00:00:00"}}}
        st.update(fields)
        write_state(fdir, st)
        self.make_foreign(fdir)
        return fdir

    def adopt(self, fdir, typed="yes", tty=True, env=None):
        """`flowy-state <fdir> adopt` as a developer at a terminal types `typed`; sets self.shown (stdout at the prompt)."""
        clean = {k: None for k in os.environ if k in AGENT_VARS or k.startswith("CODEX_")}
        self.shown = None

        def fake_input(prompt=""):
            self.shown = sys.stdout.getvalue() if hasattr(sys.stdout, "getvalue") else ""
            if isinstance(typed, BaseException):
                raise typed
            return typed

        stdin = types.SimpleNamespace(isatty=lambda: tty, readline=lambda: "")
        with mock.patch.object(sys, "stdin", stdin), mock.patch("builtins.input", fake_input):
            return self.st("adopt", env={**clean, **(env or {})}, fdir=fdir)

    def coordinator_folder(self, name):
        fdir = self.dir / name
        fdir.mkdir()
        raw = {"feature": name, "stage": "planning", "engine": "coordinator", "tasks": {}, "needs": [],
               "coordinator": {"seen": [], "outbox": [], "timers": [], "seq": 0}}
        (fdir / "state.json").write_text(json.dumps(raw, indent=1) + "\n")  # raw-state-ok
        return fdir

    def test_removed_tick_commands_are_refused(self):
        self.init()
        self.reg(1, 2)
        self.approve()
        before = self.raw(self.dir)
        removed = (("flow-start", "1", "--config", "{}"), ("decide", "1"), ("flow-continue", "1"),
                   ("flow-pr-round", "1", "--round", "1"), ("claim-next",), ("claim-next", "--dry-run"),
                   ("claim-refuse", "1", "x"), ("needs-plan",), ("event", "--done", "n1", "{}"),
                   ("task", "1", "runner=tick"))
        for args in removed:
            with self.subTest(args=args):
                r = self.st(*args)
                self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
                self.assertEqual(self.raw(self.dir), before)
        for args in (("events",), ("attempt", "1")):
            with self.subTest(kept=args):
                self.assertNotEqual(self.st(*args).returncode, 2, args)

    def test_foreign_refuses_requests_and_flow_starts(self):
        self.init()
        self.reg(1, 2)
        self.approve()
        self.make_foreign(self.dir)
        line = flowy_statefile.adopt_line(self.dir)
        before = self.raw(self.dir)
        refused = (("request", "start-task", '{"task":1}'), ("request", "retry", '{"task":2}'),
                   ("request", "add-task", '{"title":"t","what":"w","depends_on":[1]}'),
                   ("orchestrator", "S1", "P1"), ("task", "1", "session=T1"), ("task", "1", "worktree=/w/1"))
        for args in refused:
            with self.subTest(args=args):
                r = self.st(*args)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn(line, r.stderr)
                self.assertEqual(self.raw(self.dir), before)
        for args in (("flow-start", "1", "--config", "{}"), ("claim-next",)):
            with self.subTest(removed=args):
                self.assertEqual(self.st(*args).returncode, 2)
        self.assertEqual(self.st("show").returncode, 0)
        self.assertTrue(flowy_statefile.is_foreign(self.dir))
        with self.subTest("coordinator feature"):
            fdir = self.coordinator_folder("coord")
            r = self.st("need", "x", "y", fdir=fdir)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertIn(flowy_statefile.adopt_line(fdir), r.stderr)
            self.assertFalse((fdir / "inbox").exists() and list((fdir / "inbox").iterdir()))

    def test_adopt_refused_in_agent_session(self):
        cases = [("no terminal", {"tty": False}), ("typed no", {"typed": "no"}), ("EOF", {"typed": EOFError()})]
        cases += [(var, {"env": {var: "1"}}) for var in AGENT_VARS]
        cases += [("coordinator holds the feature", {"hold": True}), ("corrupt local file", {"corrupt": True})]
        for n, (label, kw) in enumerate(cases):
            with self.subTest(label):
                fdir = self.pulled(f"f{n}")
                local = fdir / "state.local.json"
                if kw.get("corrupt"):
                    local.write_text("{bad")
                before = self.raw(fdir)
                held = open(fdir / "coordinator.lock", "a+") if kw.get("hold") else None
                try:
                    if held:
                        fcntl.flock(held, fcntl.LOCK_EX)
                    r = self.adopt(fdir, **{k: v for k, v in kw.items() if k in ("typed", "tty", "env")})
                finally:
                    if held:
                        held.close()
                self.assertNotEqual(r.returncode, 0, r.stdout)
                self.assertEqual(self.raw(fdir), before)
                if kw.get("corrupt"):
                    self.assertEqual(local.read_text(), "{bad")
                    self.assertIn("state.local.json", r.stderr)
                else:
                    self.assertFalse(local.exists())
        with self.subTest("control"):
            fdir = self.pulled("control")
            r = self.adopt(fdir)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse(flowy_statefile.is_foreign(fdir))
            self.assertTrue(read_local(fdir)["device"])
            with self.subTest("already taken over"):
                files = (self.raw(fdir), (fdir / "state.local.json").read_bytes())
                r = self.adopt(fdir)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("already taken over", r.stdout)
                self.assertEqual(files, (self.raw(fdir), (fdir / "state.local.json").read_bytes()))
        with self.subTest("empty HOME creates the device id"), tempfile.TemporaryDirectory() as home:
            fdir = self.pulled("emptyhome")
            device = pathlib.Path(home) / ".config" / "flowy" / "device-id"
            with mock.patch.dict(os.environ, {"HOME": home}):
                self.assertFalse(device.exists())
                r = self.adopt(fdir)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertTrue(device.exists())
                self.assertFalse(flowy_statefile.is_foreign(fdir))
        with self.subTest("coordinator feature"):
            fdir = self.coordinator_folder("coord")
            self.assertTrue(flowy_statefile.is_foreign(fdir))
            r = self.adopt(fdir)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertFalse((fdir / "inbox").exists() and list((fdir / "inbox").iterdir()))
            self.assertFalse(flowy_statefile.is_foreign(fdir))

    def adopt_world(self, name, approval=None, origin=None):
        flow = {"attempt": 1, "step": "implement", "open": []}
        requests = [{"id": "r1", "kind": "start-task", "payload": {"task": 3}, "status": "open", "since": "2026-12-20T00:00:00"},
                    {"id": "r2", "kind": "retry", "payload": {"task": 2}, "status": "open", "since": "2026-12-20T00:00:00"}]
        fields = {"requests": requests}
        if approval:
            fields["plan_approval"] = approval
        if origin:
            fields["origin"] = origin
        fdir = self.pulled(name, **fields)
        st = read_state(fdir)
        st["tasks"]["2"].update(stage="implementation", attempt=1, flow=flow)
        write_state(fdir, st)
        self.make_foreign(fdir)
        return fdir

    def test_adopt_drops_ai_approval_and_requests(self):
        ai = {"need": "approve-plan", "answer": "approved by leader", "ts": "2026-12-20T10:00:00", "approver": "leader"}
        dev = dict(ai, answer="Approve", approver="developer")
        with self.subTest("AI approval"):
            fdir = self.adopt_world("ai", approval=ai)
            r = self.adopt(fdir)
            self.assertEqual(r.returncode, 0, r.stderr)
            for want in ("approval: leader at 2026-12-20T10:00:00", "request: r1 start-task task 3",
                         "request: r2 retry task 2", "active flow: task 2 at implement", "ready: task 3"):
                self.assertIn(want, self.shown or "")
            self.assertIn("adopted: ai", r.stdout)
            st = read_state(fdir)
            self.assertNotIn("plan_approval", st)
            self.assertEqual([n["id"] for n in st["needs"]], ["approve-plan"])
            self.assertTrue(st["approval_required"])
            for req in st["requests"]:
                self.assertEqual(req["status"], "done")
                self.assertIn("adopted", req.get("closed", ""))
            self.assertTrue(all(read_local(fdir).get(k) for k in ("dir", "device", "adopted")))
        with self.subTest("developer approval"):
            fdir = self.adopt_world("dev", approval=dev)
            r = self.adopt(fdir)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("approval: developer at 2026-12-20T10:00:00", self.shown or "")
            st = read_state(fdir)
            self.assertEqual(st["plan_approval"], dev)
            self.assertEqual(st["needs"], [])
        with self.subTest("automation with a developer approval"):
            fdir = self.adopt_world("autodev", approval=dev, origin="automation")
            self.assertEqual(self.adopt(fdir).returncode, 0)
            st = read_state(fdir)
            self.assertEqual(st["plan_approval"], dev)
            self.assertEqual(st["needs"], [])
        with self.subTest("automation without a developer approval"):
            fdir = self.adopt_world("auto", approval=ai, origin="automation")
            self.assertEqual(self.adopt(fdir).returncode, 0)
            st = read_state(fdir)
            self.assertEqual([n["id"] for n in st["needs"]], ["approve-plan"])
            self.assertTrue(st["approval_required"])
            self.assertIn("plan approval not recorded", flowy_step._approval_refusal(st) or "")
        with self.subTest("automation with no approval at all"):
            fdir = self.adopt_world("auto-none", origin="automation")
            self.assertEqual(self.adopt(fdir).returncode, 0)
            st = read_state(fdir)
            self.assertEqual([n["id"] for n in st["needs"]], ["approve-plan"])
            self.assertTrue(st["approval_required"])
            self.assertIn("plan approval not recorded", flowy_step._approval_refusal(st) or "")

    def test_adopt_refuses_unknown_owner_and_changed_summary(self):
        with self.subTest("git could not place the file"):
            fdir = self.adopt_world("unk")
            before = (fdir / "state.json").read_bytes()
            with mock.patch.object(flowy_statefile, "status", return_value="unknown"):
                r = self.adopt(fdir)
            self.assertEqual(r.returncode, 1)
            self.assertIn("git could not tell", r.stderr)
            self.assertEqual((fdir / "state.json").read_bytes(), before)
            self.assertTrue(flowy_statefile.is_foreign(fdir))
        with self.subTest("state changed while the prompt was open"):
            fdir = self.adopt_world("chg")

            def change(prompt=""):
                raw = json.loads((fdir / "state.json").read_text())  # raw-state-ok
                raw["requests"][0]["status"] = "done"
                (fdir / "state.json").write_text(json.dumps(raw))  # raw-state-ok
                return "yes"

            clean = {k: None for k in os.environ if k in AGENT_VARS or k.startswith("CODEX_")}
            stdin = types.SimpleNamespace(isatty=lambda: True, readline=lambda: "")
            with mock.patch.object(sys, "stdin", stdin), mock.patch("builtins.input", change):
                r = self.st("adopt", env=clean, fdir=fdir)
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn("changed while you were asked", r.stderr)
            self.assertTrue(flowy_statefile.is_foreign(fdir))
