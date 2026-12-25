"""flowy-action session close paths (end, timeout, retry, recover, windows): the second half of test_flowy_action_session,
split so that each file stays under the run-parallel budget. The fake `agtermctl` and the helpers are in that module."""
import json
import os
import pathlib
import shlex
import stat
import subprocess
import sys
from unittest import mock

from tests import test_flowy_action as run_tests
from tests.helpers import BIN, write, write_exec
from tests.test_flowy_action_session import CLAUDE, REFUSED, SessionBase, load_launcher  # noqa: F401

sys.path.insert(0, str(BIN))
import flowy_actions  # noqa: E402


class SessionTest(SessionBase):
    # tests

    def test_session_closed_on_end(self):
        cases = {"result": self.done_steps(), "exit": [["exit", 3]], "timeout": [["hang"]], "stopped": [["hang"]]}
        for i, (case, steps) in enumerate(cases.items(), 1):
            with self.subTest(case):
                n = str(i)
                (self.stub / "calls.jsonl").unlink(missing_ok=True)
                aid = self.new_task(n)
                if case == "timeout":
                    self.rewrite(lambda t: t[n]["flow"]["open"][0].update(timeout=2))
                p = self.launch(n, aid, self.session_fields(self.rec(case), *steps, grace=0))
                if case == "stopped":
                    self.record(case, p)
                    self.rewrite(lambda t: t[n].update(stage="closed"))
                self.finish(p)
                self.assert_one_close(self.adir(n, aid))

    def test_close_on_timeout_and_stopped(self):
        with self.subTest("time limit"):
            aid = self.new_task("1")
            self.rewrite(lambda t: t["1"]["flow"]["open"][0].update(timeout=2))
            p = self.launch("1", aid, self.session_fields(self.rec("a"), ["hang"]))
            pgid = self.record("a", p)["pgid"]
            lines = self.finish(p)
            self.assert_recorded(lines, "1", aid, "agent-exited", {"code": -15, "timeout": True})
            self.assert_gone(pgid)
            self.assert_one_close(self.adir("1", aid))
        with self.subTest("closed action"):
            (self.stub / "calls.jsonl").unlink(missing_ok=True)
            aid = self.new_task("2")
            p = self.launch("2", aid, self.session_fields(self.rec("b"), ["hang"]))
            self.record("b", p)
            self.rewrite(lambda t: t["2"].update(stage="closed"))
            self.assertEqual(self.finish(p, timeout=15), ["STOPPED"])
            self.assertEqual(self.events_of("2"), [])
            self.assert_one_close(self.adir("2", aid))

    def test_close_retry_logged(self):
        for n, fails in (("1", 1), ("2", 2)):
            with self.subTest(fails=fails):
                (self.stub / "calls.jsonl").unlink(missing_ok=True)
                (self.stub / "tree.json").unlink(missing_ok=True)
                (self.stub / "close-fails").write_text(str(fails))
                aid = self.new_task(n)
                lines = self.finish(self.launch(n, aid, self.session_fields(*self.done_steps(), grace=0)))
                self.assert_recorded(lines, n, aid, "branch-ready", {})
                self.assertEqual([self.target(c) for c in self.calls("session", "close")], ["S-2", "S-2"])
                saved = self.session_file(self.adir(n, aid))
                self.assertIs(saved["closed"], fails == 1)
                if fails == 1:
                    self.assertEqual(self.action_tree(), [])
                else:
                    self.assertIn("S-2", self.tick_log(n))
                    self.assertIn("close-refused-by-stub", self.tick_log(n))

    def test_recover_closes_session(self):
        with self.subTest("launcher killed"):
            aid = self.new_task("1")
            p = self.launch("1", aid, self.session_fields(self.rec("a"), ["hang"]))
            pgid = self.record("a", p)["pgid"]
            p.kill()
            p.wait()
            self.assertEqual(len(self.action_tree()), 1)
            self.recover("1")
            self.assert_gone(pgid)
            self.assert_one_close(self.adir("1", aid))
            self.assertEqual(self.event_of("1", aid)["type"], "agent-exited")
        with self.subTest("event already recorded"):
            (self.stub / "calls.jsonl").unlink(missing_ok=True)
            folder = self.adir("1", aid)
            marker = self.session_file(folder) | {"closed": False}
            (folder / "session.json").write_text(json.dumps(marker))
            (self.stub / "tree.json").write_text(json.dumps([{"id": marker["id"], "name": marker["name"], "pid": 0}]))
            self.recover("1")
            self.assert_one_close(folder, marker["id"])
            self.assertEqual(len(self.events_of("1")), 1)
        with self.subTest("action not open"):
            (self.stub / "calls.jsonl").unlink(missing_ok=True)
            aid = self.new_task("2")
            folder = self.dead_session("2", aid, {"name": "n2", "id": "S-7", "closed": False})
            self.patch_task("2", stage="closed")
            self.assertEqual(self.recover("2"), [])
            self.assert_one_close(folder, "S-7")
        with self.subTest("only the pending marker"):
            (self.stub / "calls.jsonl").unlink(missing_ok=True)
            aid = self.new_task("3")
            folder = self.dead_session("3", aid, {"name": "n3", "id": None, "closed": False})
            self.recover("3")
            self.assert_one_close(folder, "S-9")

    def test_close_state_kept(self):
        aid = self.new_task("1")
        folder = self.dead_session("1", aid, {"name": "n", "id": "S-9", "closed": True}, listed=False)
        self.recover("1")
        self.assertEqual(self.event_of("1", aid)["type"], "agent-exited")
        self.assertEqual(self.calls("session", "close"), [])
        self.assertIs(self.session_file(folder)["closed"], True)
        with self.subTest("a session that is already gone is closed"):
            other = self.new_task("2")
            folder = self.dead_session("2", other, {"name": "n", "id": "S-8", "closed": False}, listed=False)
            self.recover("2")
            self.assertIs(self.session_file(folder)["closed"], True)
            self.assertNotIn("S-8", self.tick_log("2"))

    def test_session_gone_after_stop(self):
        aid = self.new_task("1")
        child = self.path("grandchild")
        p = self.launch("1", aid, self.session_fields(["grandchild", child], self.rec("a"), ["hang"]))
        record = self.record("a", p)
        self.assertEqual([s["name"] for s in self.action_tree()], [self.name_of("1")])
        self.rewrite(lambda t: t["1"].update(stage="closed"))
        self.assertEqual(self.finish(p, timeout=15), ["STOPPED"])
        self.assert_gone(record["pgid"])
        self.wait_for(lambda: not run_tests.alive(int(child.read_text())), "the grandchild to end")
        self.assertEqual(self.action_tree(), [])

    def test_fallback_child(self):
        aid = self.new_task("1")
        fields = self.session_fields(["append", self.path("ran")], *self.done_steps())
        p = self.launch("1", aid, fields, env={"STUB_NEW": "fail"})
        self.assert_recorded(self.finish(p), "1", aid, "branch-ready", {})
        self.assertEqual(len(self.calls("session", "new")), 2)  # the parent and the action
        self.assertEqual(self.path("ran").read_text(), "run\n")
        self.assertEqual(self.tree(), [])
        self.assertEqual(len(self.events_of("1")), 1)
        self.assertIn("name-rejected-by-stub", self.tick_log())

    def test_ambiguous_session_failure_closes_by_name(self):
        aid = self.new_task("1")
        folder = self.adir("1", aid)
        fields = self.session_fields(["append", self.path("ran")], *self.done_steps())
        p = self.launch("1", aid, fields, env={"STUB_NEW": "badjson"})
        self.assert_recorded(self.finish(p), "1", aid, "branch-ready", {})
        self.assertTrue(self.calls("tree"))
        self.assertEqual([self.target(c) for c in self.calls("session", "close")], ["S-2"])
        self.assertEqual(self.action_tree(), [])
        self.assertTrue(self.tick_log())
        before = (folder / "proc.json").read_bytes()
        held = (self.stub / "held-command").read_text()
        self.assertNotIn((folder / "nonce").read_text(), shlex.split(held))
        subprocess.run(["/bin/sh", "-c", held], cwd=self.repo, env={"PATH": "/usr/bin:/bin",
                       "FLOWY_ACTION_FIFO_WAIT": "1"}, stdin=subprocess.DEVNULL, capture_output=True, timeout=20)
        self.assertEqual((folder / "proc.json").read_bytes(), before)
        self.assertEqual(self.path("ran").read_text(), "run\n")

    def test_earlier_session_of_the_same_name_is_kept(self):
        def seed(name, *ids):
            (self.stub / "tree.json").write_text(json.dumps([{"id": i, "name": name, "pid": 0} for i in ids]))

        with self.subTest("ambiguous session new"):
            aid = self.new_task("1")
            seed(self.name_of("1"), "S-OLD")
            p = self.launch("1", aid, self.session_fields(*self.done_steps()), env={"STUB_NEW": "badjson"})
            self.assert_recorded(self.finish(p), "1", aid, "branch-ready", {})
            self.assertEqual([self.target(c) for c in self.calls("session", "close")], ["S-2"])
            self.assertEqual([s["id"] for s in self.action_tree()], ["S-OLD"])
        with self.subTest("recover with only the pending marker"):
            (self.stub / "calls.jsonl").unlink(missing_ok=True)
            aid = self.new_task("2")
            folder = self.dead("2", aid)
            (folder / "session.json").write_text(json.dumps(
                {"name": "n2", "id": None, "closed": False, "others": ["S-OLD"]}))
            seed("n2", "S-OLD", "S-9")
            self.recover("2")
            self.assertEqual([self.target(c) for c in self.calls("session", "close")], ["S-9"])
            self.assertEqual([s["id"] for s in self.tree()], ["S-OLD"])
            self.assertIs(self.session_file(folder)["closed"], True)

    def claude_run(self, n, env=None):
        """One claude action with `agterm: true`; returns (action id, its ledger rows, the fake claude's calls)."""
        aid = self.new_task(n)
        claude = write_exec(self.bin / "claude", CLAUDE)
        pathlib.Path(f"{claude}.calls").unlink(missing_ok=True)
        fields = self.brief_fields("Do the BRANCH job.\n", provider="claude") | {"agterm": True}
        self.assert_recorded(self.finish(self.launch(n, aid, fields, env=env)), n, aid, "branch-ready", {})
        rows = (self.dir / "tasks" / n / ".run" / "sessions.jsonl").read_text()
        calls = pathlib.Path(f"{claude}.calls").read_text()
        return aid, [json.loads(line) for line in rows.splitlines()], [json.loads(line) for line in calls.splitlines()]

    def test_cost_row_in_session(self):
        aid, rows, calls = self.claude_run("1")
        self.assertEqual(len(self.calls("session", "new")), 2)  # the parent and the action
        [row], [call] = rows, calls
        spawn = f"implementer-{self.dir.name}-{aid}"
        self.assertEqual((row["spawn"], row["provider"]), (spawn, "claude"))
        self.assertEqual(call["spawn"], spawn)
        if "session_id" in row:  # an id the agent was not given would match no session log
            self.assertIn(row["session_id"], call["argv"])

    def test_session_interactive_and_fallback_headless(self):
        with self.subTest("in a session: interactive"):
            _, rows, calls = self.claude_run("1")
            self.assertEqual(len(self.calls("session", "new")), 2)
            [row], [call] = rows, calls
            self.assertNotIn("-p", call["argv"])
        with self.subTest("no session: headless child"):
            (self.stub / "calls.jsonl").unlink(missing_ok=True)
            aid, rows, calls = self.claude_run("2", env={"STUB_NEW": "fail"})
            self.assertEqual(len(self.calls("session", "new")), 2)
            self.assertEqual(self.action_tree(), [])
            [row], [call] = rows, calls
            self.assertEqual(row["spawn"], f"implementer-{self.dir.name}-{aid}")
            self.assertEqual(call["argv"][0], "-p")
            self.assertEqual(self.option(call, "--session-id"), row["session_id"])
            brief = (self.adir("2", aid) / "brief.md").read_text().rstrip("\n")
            self.assertEqual(call["argv"][1], brief)

    def test_session_env_refusal(self):
        aid = self.new_task("1")
        script = write(self.tmp, "refused.py", REFUSED)
        out = self.path("refused.json")
        fields = {"agterm": True, "argv": [sys.executable, str(script), str(BIN / "flowy-state"), str(self.dir),
                                           str(out)]}
        env = {"FLOWY_WS": "ws-test", "AGTERM_SESSION_ID": "PARENT", "AGTERM_PANE_ID": "PANE",
               "AGTERM_SOCKET": str(self.path("sock")), "UNRELATED_SECRET": "s3cret-value"}
        self.assert_recorded(self.finish(self.launch("1", aid, fields, env=env)), "1", aid, "branch-ready", {})
        seen = json.loads(out.read_text())
        self.assertEqual(seen["env"]["FLOWY_RESULT"], str(self.adir("1", aid) / "result.json"))
        self.assertEqual(seen["env"]["FLOWY_TASK_DIR"], str(self.dir / "tasks" / "1"))
        self.assertEqual(seen["env"]["FLOWY_STEP"], "branch")
        self.assertEqual(seen["env"]["FLOWY_AGENT_SESSION"], "1")
        self.assertEqual(seen["env"]["FLOWY_STATE_HOOK"], "off")
        self.assertEqual(seen["env"]["FLOWY_SPAWN"], f"implementer-{self.dir.name}-{aid}")
        self.assertEqual(seen["env"]["FLOWY_WS"], "ws-test")
        self.assertEqual(seen["env"]["AGTERM_SOCKET"], env["AGTERM_SOCKET"])
        self.assertNotIn("UNRELATED_SECRET", seen["env"])
        [new] = self.new_calls()
        for hidden in ("s3cret-value", "AGTERM_SESSION_ID", "AGTERM_PANE_ID"):
            self.assertNotIn(hidden, self.option(new, "--command"))
        for verb in ("answer", "wait", "need"):
            code, err = seen["calls"][verb]
            self.assertEqual(code, 1, verb)
            self.assertIn("refused inside an action", err, verb)

    def test_later_sibling_survives_fallback(self):
        cases = {"its id is recorded": ("S-SIB", False), "still pending, launcher alive": (None, True)}
        for n, (case, (sid, live)) in enumerate(cases.items(), 1):
            n = str(n)
            with self.subTest(case):
                (self.stub / "calls.jsonl").unlink(missing_ok=True)
                (self.stub / "tree.json").unlink(missing_ok=True)
                aid = self.new_task(n)
                self.sibling(n, {"name": self.name_of(n), "id": sid, "closed": False}, live)
                p = self.launch(n, aid, self.session_fields(*self.done_steps()), env={"STUB_NEW": "sibling"})
                self.assert_recorded(self.finish(p), n, aid, "branch-ready", {})
                self.assertEqual(self.calls("session", "close"), [])
                self.assertEqual([s["id"] for s in self.action_tree()], ["S-SIB"])
                if live:
                    self.assertIn("S-SIB", self.tick_log(n))
                    self.assertIs(self.session_file(self.adir(n, aid))["closed"], False)

    def test_later_sibling_survives_recover(self):
        cases = {"its id is recorded": ("S-SIB", False), "still pending, launcher alive": (None, True)}
        for n, (case, (sid, live)) in enumerate(cases.items(), 1):
            n = str(n)
            with self.subTest(case):
                (self.stub / "calls.jsonl").unlink(missing_ok=True)
                aid = self.new_task(n)
                folder = self.dead_session(n, aid, {"name": "n", "id": None, "closed": False}, listed=False)
                self.sibling(n, {"name": "n", "id": sid, "closed": not live}, live)
                (self.stub / "tree.json").write_text(json.dumps([{"id": "S-SIB", "name": "n", "pid": 0}]))
                self.recover(n)
                self.assertEqual(self.calls("session", "close"), [])
                self.assertEqual([s["id"] for s in self.tree()], ["S-SIB"])
                if live:
                    self.assertIn("S-SIB", self.tick_log(n))
                    self.assertIs(self.session_file(folder)["closed"], False)

    def test_event_recorded_before_close(self):
        aid = self.new_task("1")
        p = self.launch("1", aid, self.session_fields(*self.done_steps(), grace=0),
                        env={"STUB_EVENTS": str(self.dir / "events.jsonl")})
        self.assert_recorded(self.finish(p), "1", aid, "branch-ready", {})
        [close] = self.calls("session", "close")
        self.assertIn(self.event_of("1", aid)["id"], close["events"])

    def test_agtermctl_timeouts(self):
        done = subprocess.CompletedProcess([], 0, json.dumps({"result": {"id": "S-1", "tree": {"workspaces": []}}}), "")
        with mock.patch.object(flowy_actions.subprocess, "run", return_value=done) as run:
            flowy_actions.sessions("")
            self.assertEqual(run.call_args.kwargs["timeout"], 5)
            flowy_actions.close_one("S-1", "")
            self.assertEqual(run.call_args.kwargs["timeout"], 5)
            flowy_actions.session_new("n", "/", "true", "")
            self.assertEqual(run.call_args.kwargs["timeout"], 20)

    def test_window_gone_or_not_open(self):
        for n, (error, closed) in enumerate((("no such window: WIN-1", True), ("window not open: WIN-1", False)), 1):
            n = str(n)
            for i, sid in enumerate(("S-7", None)):
                with self.subTest(error, sid=sid):
                    task = str(int(n) * 2 - i)
                    aid = self.new_task(task)
                    folder = self.dead_session(task, aid, {"name": "n", "id": sid, "closed": False, "window": "WIN-1"})
                    self.env["STUB_WINDOW_ERROR"] = error
                    self.recover(task)
                    del self.env["STUB_WINDOW_ERROR"]
                    self.assertIs(self.session_file(folder)["closed"], closed)
                    self.assertEqual("not closed" in self.tick_log(task), not closed)

    def test_pane_and_workspace_not_forwarded(self):
        aid = self.new_task("1")
        env = {"AGTERM_PANE": "right", "AGTERM_WORKSPACE_ID": "WS-9", "AGTERM_ENABLED": "1"}
        self.assert_recorded(self.finish(self.launch("1", aid, self.session_fields(*self.done_steps()), env=env)),
                             "1", aid, "branch-ready", {})
        [new] = self.new_calls()
        words = shlex.split(self.option(new, "--command"))
        keys = [w.partition("=")[0] for w in words[1:words.index("_wrap")]]
        self.assertIn("AGTERM_ENABLED", keys)
        self.assertNotIn("AGTERM_PANE", keys)
        self.assertNotIn("AGTERM_WORKSPACE_ID", keys)

    def test_codex_log_root_in_session(self):
        aid = self.new_task("1")
        write_exec(self.bin / "codex", CLAUDE)
        fields = self.brief_fields("Do the BRANCH job.\n", provider="codex") | {"agterm": True}
        env = {"CODEX_HOME": str(self.tmp / "codex-account")}
        self.assert_recorded(self.finish(self.launch("1", aid, fields, env=env)), "1", aid, "branch-ready", {})
        [row] = (self.dir / "tasks" / "1" / ".run" / "sessions.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(row)["log_root"], os.path.join(self.env["HOME"], ".codex"))

    def test_unwritable_session_json(self):
        aid = self.new_task("1")
        folder = self.adir("1", aid)
        fields = self.session_fields(["append", self.path("ran")], *self.done_steps())
        p = self.launch("1", aid, fields, env={"STUB_NEW": "unwritable",
                                               "STUB_SESSION_JSON": str(folder / "session.json")})
        self.assert_recorded(self.finish(p), "1", aid, "branch-ready", {})
        self.assertEqual([self.target(c) for c in self.calls("session", "close")], ["S-2"])
        self.assertEqual(self.action_tree(), [])
        self.assertEqual(self.path("ran").read_text(), "run\n")
        self.assertEqual(len(self.events_of("1")), 1)
        log = self.tick_log()
        self.assertIn("running as a child", log)
        self.assertIn("session S-2 closed, but session.json was not saved", log)
        self.assertNotIn("not closed", log)
        with self.subTest("no marker: no session was made, so none is reported"):
            (self.stub / "calls.jsonl").unlink(missing_ok=True)
            aid = self.new_task("2")
            (self.adir("2", aid) / "session.json").mkdir(parents=True)
            p = self.launch("2", aid, self.session_fields(*self.done_steps()))
            self.assert_recorded(self.finish(p), "2", aid, "branch-ready", {})
            self.assertEqual(self.new_calls(), [])
            self.assertEqual(self.calls("session", "close"), [])
            self.assertNotIn("not closed", self.tick_log("2"))

    def test_new_launch_replaces_the_fifo(self):
        launcher = load_launcher()
        launcher.new_launch(self.tmp)
        fd = os.open(self.tmp / "go", os.O_RDONLY | os.O_NONBLOCK)  # the wrapper of an abandoned launch
        self.addCleanup(os.close, fd)
        launcher.new_launch(self.tmp)
        self.assertTrue(stat.S_ISFIFO(os.lstat(self.tmp / "go").st_mode))
        self.assertNotEqual(os.fstat(fd).st_ino, os.lstat(self.tmp / "go").st_ino)
