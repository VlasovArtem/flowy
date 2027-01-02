"""flowy-state event / events / event-done / attempt and bin/flowy_events.py (run as a subprocess)."""
import contextlib
import fcntl
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from copy import deepcopy

from tests import flow_seed
from tests.helpers import BIN, ROOT, git_repo
from tests.state_helper import read_state, write_state

sys.path.insert(0, str(BIN))
import flowy_events  # noqa: E402

SCRIPT = str(BIN / "flowy-state")
FIXTURES = ROOT / "tests" / "fixtures" / "events"
REPO_NAME = "acme/widgets"
BRANCH = "feature/x"
REV = "0123456789abcdef0123456789abcdef01234567"
INVALID_FIELDS = {
    "unknown-major": "v",
    "missing-field": "attempt",
    "bad-id": "id",
    "bad-ref": "refs",
    "bad-pr": "data.pr",
    "multiline-text": "data.text",
    "wrong-feature": "feature",
    "old-attempt": "attempt",
}


def fixture(kind, name):
    return json.loads((FIXTURES / kind / f"{name}.json").read_text())


def event(id_="e-1", type_="blocked", data=None, **extra):
    e = {"v": "1.0", "id": id_, "feature": "feat", "task": "1", "attempt": 1, "type": type_,
         "producer": {"role": "coordinator", "session": "headless"}, "ts": "2026-12-18T10:00:00",
         "data": {"text": "stuck"} if data is None else data}
    e.update(extra)
    return e


class EventCase(unittest.TestCase):
    _template = None  # folder holding the class template: `repo` and `feat`

    @classmethod
    def setUpClass(cls):
        """The repo and the initialised feature folder, built once per class (ADR 0025)."""
        super().setUpClass()
        tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(tmp.cleanup)
        cls._template = pathlib.Path(tmp.name)
        builder = cls()
        builder._event_paths(cls._template)
        builder._event_build()

    def setUp(self):
        self.fresh()

    def fresh(self):
        """This test's own copy of the template."""
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = pathlib.Path(tmp.name)
        shutil.copytree(self._template, root, symlinks=True, dirs_exist_ok=True)
        self._event_paths(root)
        patcher = mock.patch.dict(os.environ, {"HOME": self.env["HOME"]})  # in-process engines see the same device
        patcher.start()
        self.addCleanup(patcher.stop)
        self.patch_state(repo=self.repo)  # the only copied value that holds an absolute path

    def _event_paths(self, root):
        self.repo = str(root / "repo")
        self.dir = root / "feat"
        self.env = dict(os.environ, FLOWY_NOTIFY="off", FLOWY_STATE_LOCK_TIMEOUT="30", HOME=str(root / "home"))
        self.env.pop("FLOWY_RESULT", None)

    def _event_build(self):
        subprocess.run(["git", "init", "-q", self.repo], check=True)
        self.git("checkout", "-q", "-b", BRANCH)
        self.commit()
        self.dir.mkdir()
        self.ok("init", "--title", "Feat")
        self.ok("task", "1", "stage=implementation", f"branch={BRANCH}")
        self.patch_state(repo=self.repo, github_repo=REPO_NAME,
                         plan_approval={"need": "plan-ok", "answer": "Approve", "ts": "t"})
        self.patch_task("1", attempt=1)

    def git(self, *args):
        cmd = ["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid",
               "-c", "commit.gpgsign=false", "-c", "core.hooksPath=/dev/null", *args]
        return subprocess.run(cmd, check=True, capture_output=True, text=True).stdout.strip()

    def commit(self):
        self.git("commit", "-q", "--allow-empty", "-m", "c")
        return self.git("rev-parse", "HEAD")

    def state(self):
        return read_state(self.dir)

    def write_state(self, st):
        """Replace state.json as flowy-state does (under its lock, with a rename), so a flowy-state process that
        runs meanwhile never reads a truncated file."""
        with open(self.dir / ".state.lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            write_state(self.dir, st, home=self.env["HOME"])

    def patch_state(self, **fields):
        st = self.state()
        st.update(fields)
        self.write_state(st)

    def patch_task(self, n, **fields):
        st = self.state()
        st["tasks"].setdefault(n, {"stage": "implementation"}).update(fields)
        self.write_state(st)

    def cmd(self, *args):
        return subprocess.run([SCRIPT, str(self.dir), *args], cwd=self.repo, env=self.env,
                              capture_output=True, text=True, timeout=60)

    def ok(self, *args):
        r = self.cmd(*args)
        self.assertEqual(r.returncode, 0, f"{args}: {r.stderr}")
        return r.stdout.splitlines()

    def send(self, e):
        return self.cmd("event", json.dumps(e, ensure_ascii=False))

    def accept(self, e):
        r = self.send(e)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [f"ok {e['id']}"])

    def refuse(self, e, field):
        before = self.snapshot()
        r = self.send(e)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stderr, rf"^flowy-state: event: {field.replace('.', chr(92) + '.')}: [^\n]+; [^\n]+")
        self.assertNotIn("Traceback", r.stderr)
        self.assertEqual(self.snapshot(), before)

    def snapshot(self):
        log = self.dir / "events.jsonl"
        return (self.dir / "state.json").read_bytes(), log.read_bytes() if log.exists() else None  # raw-state-ok

    def log_lines(self):
        log = self.dir / "events.jsonl"
        return log.read_text().splitlines() if log.exists() else []

    def rows(self, *args):
        return [json.loads(line) for line in self.ok("events", *args)]


class TestEnvelope(EventCase):
    def test_valid_fixtures_accepted(self):
        names = sorted(p.stem for p in (FIXTURES / "valid").glob("*.json"))
        self.assertEqual(len(names), 6)
        for count, name in enumerate(names, 1):
            with self.subTest(name):
                self.accept(fixture("valid", name))
                self.assertEqual(len(self.log_lines()), count)

    def test_invalid_fixtures_refused(self):
        names = sorted(p.stem for p in (FIXTURES / "invalid").glob("*.json"))
        self.assertEqual(names, sorted(INVALID_FIELDS))
        for name in names:
            with self.subTest(name):
                self.refuse(fixture("invalid", name), INVALID_FIELDS[name])

    def test_schema_matches_validator(self):
        schema = json.loads((ROOT / "docs" / "event.schema.json").read_text())
        self.assertEqual(sorted(schema["required"]), sorted(flowy_events.REQUIRED))
        self.assertEqual(sorted(schema["properties"]["type"]["enum"]), sorted(flowy_events.TYPES))
        self.assertEqual(sorted(flowy_events.TYPES), ["blocked", "done", "escalate", "failed", "question"])
        self.assertIs(schema["additionalProperties"], True)

    def test_unknown_fields_and_minor_version_kept(self):
        self.accept(fixture("valid", "unknown-fields"))
        logged = json.loads(self.log_lines()[0])
        self.assertEqual(logged["v"], "1.7")
        self.assertEqual(logged["x_envelope"], "kept")
        self.assertEqual(logged["data"]["x_extra"], {"a": [1, 2]})

    def test_done_note_must_be_a_string(self):
        for note in (1, None, ["a"], {"a": "b"}):
            with self.subTest(note=note):
                self.refuse(event("d-1", "done", {"revision": REV, "pr": 3, "note": note}), "data.note")

    def test_schema_pr_definition(self):
        schema = json.loads((ROOT / "docs" / "event.schema.json").read_text())
        self.assertEqual(schema["properties"]["data"]["properties"]["pr"], {"$ref": "#/$defs/pr"})
        number, text = schema["$defs"]["pr"]["anyOf"]
        self.assertEqual((number["type"], number["minimum"]), ("integer", 1))
        for good in ("3", "https://github.com/acme/widgets/pull/3"):
            self.assertRegex(good, text["pattern"])
        for bad in (fixture("invalid", "bad-pr")["data"]["pr"], "0", ""):
            self.assertNotRegex(bad, text["pattern"])
        self.assertEqual(json.dumps(schema).count('"pr": {'), 1 + 1)  # $defs and the one use
        self.assertIn("2000 characters", schema["description"])

    def test_schema_patterns_refuse_control_characters(self):
        def patterns(node):
            if isinstance(node, dict):
                if "u007f" in repr(node.get("pattern", "")) or "\x7f" in repr(node.get("pattern", "")):
                    yield node["pattern"]
                for v in node.values():
                    yield from patterns(v)
            elif isinstance(node, list):
                for v in node:
                    yield from patterns(v)

        found = list(patterns(json.loads((ROOT / "docs" / "event.schema.json").read_text())))
        self.assertTrue(found)
        for pattern in found:
            for char in ("\x7f", "\x85", "\x9f", "\u2028", "\u2029"):
                self.assertIsNone(re.search(pattern, f"a{char}b"), (pattern, char))

    def test_error_format_and_no_write(self):
        self.accept(event())
        self.refuse(event("e-2", v="2.0"), "v")


class EventsTest(EventCase):
    def test_append_stores_portable_paths(self):
        import flowy_paths
        repo = self.repo
        e = event(data={"text": f"at {repo}/a.py", "extra": [f"{repo}/b"]}, reason=f"{repo}/c")
        flowy_events.append(self.dir, e, roots=flowy_paths.make_roots(repo=repo, home=self.env["HOME"]))
        stored = flowy_events.read_events(self.dir)[-1]
        self.assertEqual(stored["data"], {"text": "at $REPO/a.py", "extra": ["$REPO/b"]})
        self.assertEqual(stored["reason"], "$REPO/c")
        for key in ("id", "feature", "task", "producer"):
            self.assertEqual(stored[key], e[key])
        self.assertEqual(e["reason"], f"{repo}/c", "the caller's event is not changed")

    def test_refused_start_is_a_final_row(self):
        def row(n, started, text):
            return {"id": f"start-{n}-1-{started}", "task": n, "attempt": 1, "type": "refused",
                    "data": {"text": text, "pr": None}, "status": "new"}

        def run(started, **extra):
            return {"attempt": 1, "started": started, **extra}

        # the normal case: engine is tick and `claim-refuse` writes no `runner`
        state = {"tasks": {"1": {"stage": "todo", "run": run("2026-12-22T10:00:00", refused="no plan")}}}
        self.assertEqual(flowy_events.final_rows(state, []), [row("1", "20261222100000", "no plan")])
        with self.subTest("a second refusal has its own id"):
            state["tasks"]["1"]["run"] = run("2026-12-22T11:30:00", refused="no plan")
            self.assertEqual(flowy_events.final_rows(state, []), [row("1", "20261222113000", "no plan")])
        with self.subTest("runner tick"):
            state["tasks"]["1"]["runner"] = "tick"
            self.assertEqual(flowy_events.final_rows(state, []), [row("1", "20261222113000", "no plan")])
        with self.subTest("an open claim is no row"):
            state = {"tasks": {"1": {"stage": "todo", "run": run("2026-12-22T10:00:00")}}}
            self.assertEqual(flowy_events.final_rows(state, []), [])
        with self.subTest("a model task is no row"):
            state = {"tasks": {"1": {"stage": "todo", "runner": "model",
                                     "run": run("2026-12-22T10:00:00", refused="no plan")}}}
            self.assertEqual(flowy_events.final_rows(state, []), [])
        with self.subTest("a refused run of an earlier attempt is no row"):
            old = {"stage": "todo", "attempt": 1, "run": run("2026-12-22T10:00:00", refused="no plan"),
                   "flow": {"attempt": 1, "step": "running"}}
            self.assertEqual(flowy_events.final_rows({"tasks": {"1": old}}, []), [])
        with self.subTest("an earlier refused run keeps the ended flow row"):
            old = {"stage": "todo", "attempt": 1, "run": run("2026-12-22T10:00:00", refused="no plan"),
                   "flow": {"attempt": 1, "step": "done", "pr": 7}}
            rows = flowy_events.final_rows({"tasks": {"1": old}}, [])
            self.assertEqual([r["id"] for r in rows], ["flow-1-1"])
        with self.subTest("flow rows are unchanged"):
            state = {"tasks": {"1": {"stage": "todo", "run": run("2026-12-22T10:00:00", refused="no plan")},
                               "2": {"stage": "in-progress", "attempt": 1,
                                     "flow": {"attempt": 1, "step": "done", "pr": 7}}}}
            rows = flowy_events.final_rows(state, [])
            self.assertEqual(sorted(r["id"] for r in rows), ["flow-2-1", "start-1-1-20261222100000"])
            flow_row = next(r for r in rows if r["id"] == "flow-2-1")
            self.assertEqual((flow_row["task"], flow_row["attempt"], flow_row["type"], flow_row["data"]["pr"]),
                             ("2", 1, "done", 7))

    def test_a_merged_task_closes_its_final_row_on_a_coordinator_feature(self):
        def status(engine, stage, step="done"):
            state = {"tasks": {"1": {"stage": stage, "attempt": 1, "flow": {"attempt": 1, "step": step, "pr": 7}}}}
            if engine:
                state["engine"] = engine
            (row,) = flowy_events.final_rows(state, [])
            return row["status"]

        for stage in ("merged", "released"):
            for step in ("done", "blocked", "failed"):
                with self.subTest(engine="coordinator", stage=stage, step=step):
                    self.assertEqual(status("coordinator", stage, step), "handled")
        for step in ("done", "blocked"):
            with self.subTest(engine="coordinator", stage="pr-review", step=step):
                self.assertEqual(status("coordinator", "pr-review", step), "new")
        for engine in (None, "tick", "model"):
            with self.subTest(engine=engine, stage="merged"):
                self.assertEqual(status(engine, "merged"), "new")
        with self.subTest("a refused start of a merged task"):
            state = {"engine": "coordinator", "tasks": {"1": {"stage": "todo", "run": {
                "attempt": 1, "started": "2026-12-22T10:00:00", "refused": "no plan"}}}}
            self.assertEqual([r["status"] for r in flowy_events.final_rows(state, [])], ["new"])

    def test_events_hides_a_closed_final_row_and_all_shows_it(self):
        st = self.state()
        st["engine"] = "coordinator"
        st["tasks"]["1"] = {"stage": "merged", "attempt": 1, "flow": {"attempt": 1, "step": "done", "pr": 3}}
        self.write_state(st)
        before = (self.dir / "state.json").read_bytes()  # raw-state-ok
        loader = importlib.machinery.SourceFileLoader("flowy_state_script", SCRIPT)
        script = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(script)

        def listed(show_all):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                script.list_events(self.dir, self.dir / "state.json", show_all)
            return [json.loads(line) for line in out.getvalue().splitlines()]

        self.assertEqual(listed(False), [])
        rows = listed(True)
        self.assertEqual([(r["id"], r["status"]) for r in rows], [("flow-1-1", "handled")])
        self.assertEqual((self.dir / "state.json").read_bytes(), before)  # raw-state-ok

    def test_a_paused_flow_is_no_final_row(self):
        def state(**flow):
            return {"tasks": {"1": {"stage": "blocked", "attempt": 1, "flow": {
                "attempt": 1, "step": "blocked", "open": [], "reason": "paused by the developer", **flow}}}}

        self.assertEqual(flowy_events.final_rows(state(paused=True), []), [])
        rows = flowy_events.final_rows(state(), [])
        self.assertEqual([(r["id"], r["type"]) for r in rows], [("flow-1-1", "blocked")])

    def test_events_unchanged_without_flow(self):
        first, second = event("e-1"), event("e-2", "question", {"text": "which?", "k": 1})
        for e in (first, second):
            self.accept(e)
        self.assertEqual(self.rows(), [{**first, "status": "new"}, {**second, "status": "new"}])
        self.ok("event-done", "e-1")
        self.assertEqual(self.rows(), [{**second, "status": "new"}])
        self.assertEqual(self.rows("--all"), [{**first, "status": "handled"}, {**second, "status": "new"}])
        before = self.snapshot()
        r = self.cmd("event-done", "flow-1-1")  # no flow: there is no final row to accept
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_stop_note_names_the_refusal(self):
        flow = {"attempt": 1, "reason": "retry limit"}

        def events(data):
            return [{"id": "x1", "type": "agent-exited", "task": "1", "attempt": 1, "data": data},
                    {"id": "d1", "type": "decision", "task": "1", "attempt": 1, "reason": "retry limit",
                     "event": "x1"}]

        refused = events({"code": 0, "rejected": "type: not allowed"})
        self.assertEqual(flowy_events.stop_note(refused, "1", flow), "retry limit: result refused: type: not allowed")
        self.assertEqual(flowy_events.stop_note(events({"code": 0}), "1", flow), "retry limit")


    def test_unshipped_work_is_refused(self):
        def ev(*pairs):
            return [{"type": t, "task": n} for t, n in pairs]
        cases = [
            ([], False),
            (ev(("tests-written", "3"), ("shipped", "3")), True),
            (ev(("shipped", "3"), ("implemented", "3")), False),
            (ev(("shipped", "3"), ("committed", "3"), ("shipped", "3")), True),
            (ev(("shipped", "3"), ("pr-fixed", "3")), False),
            (ev(("shipped", "3"), ("implemented", "4")), True),
            (ev(("shipped", "3"), ("generated", "3")), False),
            (ev(("shipped", "3"), ("fixed", "3")), False),
        ]
        for events, want in cases:
            with self.subTest(events=[e["type"] + e["task"] for e in events]):
                self.assertIs(flowy_events.shipped_continuable(events, "3"), want)
        self.assertTrue(flowy_events.has_shipped(ev(("shipped", "3")), "3"))
        self.assertFalse(flowy_events.has_shipped(ev(("shipped", "4")), "3"))


class TestDelivery(EventCase):
    def test_replay_is_noop(self):
        self.accept(event())
        before = self.snapshot()
        r = self.send(event(ts="2026-12-19T00:00:00", producer={"role": "other", "session": "s2"}, refs=["a.md"]))
        self.assertEqual((r.returncode, r.stdout.splitlines()), (0, ["duplicate e-1"]), r.stderr)
        self.assertEqual(self.snapshot(), before)
        # a replay is recognised before the attempt and closed checks
        self.patch_task("1", attempt=2, stage="closed")
        r = self.send(event())
        self.assertEqual((r.returncode, r.stdout.splitlines()), (0, ["duplicate e-1"]), r.stderr)
        self.assertEqual(len(self.log_lines()), 1)

    def test_event_done_survives_restart(self):
        self.accept(event())
        self.ok("event-done", "e-1")
        self.ok("event-done", "e-1")
        self.assertEqual(self.state()["tasks"]["1"]["handled"], ["e-1"])
        self.assertEqual(self.ok("events"), [])
        rows = self.rows("--all")
        self.assertEqual([(r["id"], r["status"]) for r in rows], [("e-1", "handled")])

    def test_refuses_unknown_closed_old_attempt(self):
        self.refuse(event(task="7"), "task")
        self.refuse(event(attempt=2), "attempt")
        self.patch_task("1", stage="closed")
        self.refuse(event(), "task")
        self.assertEqual(self.log_lines(), [])

    def test_feature_mismatch_refused(self):
        self.refuse(fixture("invalid", "wrong-feature"), "feature")
        self.assertEqual(self.log_lines(), [])

    def test_done_on_moved_branch_is_stale(self):
        head = self.git("rev-parse", "HEAD")
        self.accept(event("d-1", "done", {"revision": head, "pr": 3}))
        self.assertEqual([r["status"] for r in self.rows()], ["new"])
        self.commit()
        before = self.snapshot()
        rows = self.rows()
        self.assertEqual([r["status"] for r in rows], ["stale"])
        self.assertTrue(rows[0]["reason"])
        self.assertEqual(self.snapshot(), before)

    def test_unresolved_branch_is_stale(self):
        self.patch_task("1", branch="feature/gone")
        self.accept(event("d-1", "done", {"revision": REV, "pr": 3}))
        rows = self.rows()
        self.assertEqual([r["status"] for r in rows], ["stale"])
        self.assertTrue(rows[0]["reason"])

    def test_order_and_old_attempt_stale(self):
        self.accept(event("b"))
        self.accept(event("a", data={"text": "second"}))
        rows = self.rows()
        self.assertEqual([(r["id"], r["status"]) for r in rows], [("b", "new"), ("a", "new")])
        self.assertNotIn("reason", rows[0])
        self.ok("attempt", "1")
        rows = self.rows()
        self.assertEqual([(r["id"], r["status"]) for r in rows], [("b", "stale"), ("a", "stale")])
        self.assertTrue(all(r["reason"] for r in rows))

    def test_same_id_other_payload_refused(self):
        self.accept(event())
        self.refuse(event(data={"text": "something else"}), "id")
        self.refuse(event(type_="failed"), "id")

    def test_question_resume_done(self):
        self.accept(event("q-1", "question", {"text": "which?", "k": 1}))
        self.ok("event-done", "q-1")
        self.accept(event("d-1", "done", {"revision": self.git("rev-parse", "HEAD"), "pr": 3}))
        self.assertEqual([(r["id"], r["status"]) for r in self.rows()], [("d-1", "new")])

    def test_attempt_starts_at_one(self):
        self.patch_task("2")
        self.assertEqual(self.ok("attempt", "2"), ["1"])
        self.assertEqual(self.ok("attempt", "2"), ["2"])
        self.assertEqual(self.state()["tasks"]["2"]["attempt"], 2)
        self.patch_task("2", stage="closed")
        for n in ("2", "7"):
            before = self.snapshot()
            r = self.cmd("attempt", n)
            self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
            self.assertEqual(self.snapshot(), before)


    def test_old_attempt_new_id_refused(self):
        self.ok("attempt", "1")
        self.refuse(event("new-id", attempt=1), "attempt")

    def test_partial_line_is_skipped_and_next_event_accepted(self):
        (self.dir / "events.jsonl").write_text('{"id":"cut')
        self.accept(event())
        r = self.cmd("events")
        self.assertEqual([json.loads(line)["id"] for line in r.stdout.splitlines()], ["e-1"], r.stderr)
        self.assertIn("events.jsonl line 1 skipped", r.stderr)

    def test_short_write_is_truncated_away(self):
        self.accept(event())
        before = (self.dir / "events.jsonl").read_bytes()
        write = os.write
        with mock.patch.object(flowy_events.os, "write", lambda fd, data: write(fd, data[:10])):
            with self.assertRaises(flowy_events.EventError):
                flowy_events.append(self.dir, event("e-2"))
        self.assertEqual((self.dir / "events.jsonl").read_bytes(), before)

    def test_git_env_does_not_redirect_the_revision(self):
        other = git_repo()
        self.addCleanup(other.cleanup)
        self.accept(event("d-1", "done", {"revision": self.git("rev-parse", "HEAD"), "pr": 3}))
        self.env["GIT_DIR"] = str(pathlib.Path(other.name) / ".git")
        self.assertEqual([r["status"] for r in self.rows()], ["new"])

    def test_sender_status_and_reason_are_not_listed(self):
        self.accept(event(status="handled", reason="sender says"))
        row = self.rows()[0]
        self.assertEqual(row["status"], "new")
        self.assertNotIn("reason", row)
        self.assertEqual(json.loads(self.log_lines()[0])["reason"], "sender says")


class TestLegacy(EventCase):
    def run_file(self, name, text):
        p = self.dir / "tasks" / "1" / ".run" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return "legacy-t1-" + hashlib.sha256(p.read_bytes()).hexdigest()[:12]

    def test_status_without_event_is_legacy(self):
        status_id = self.run_file("status", "DONE pr=3\nmore\n")
        self.assertEqual(self.rows(), [{"id": status_id, "task": "1", "attempt": "legacy", "type": "legacy",
                                        "status": "legacy", "data": {"file": "status", "text": "DONE pr=3"}}])
        question_id = self.run_file("questions.md", "q" * 2500 + "\n")
        rows = {r["data"]["file"]: r for r in self.rows()}
        self.assertEqual(sorted(rows), ["questions.md", "status"])
        self.assertEqual(rows["questions.md"]["id"], question_id)
        self.assertEqual(rows["questions.md"]["data"]["text"], "q" * 2000)
        # a task with any event, of any attempt, has no legacy rows
        self.accept(event())
        self.ok("attempt", "1")
        self.assertEqual([r["id"] for r in self.rows("--all")], ["e-1"])

    def test_legacy_row_is_done_once(self):
        legacy_id = self.run_file("status", "BLOCKED no token\n")
        self.ok("event-done", legacy_id)
        self.assertEqual(self.state()["tasks"]["1"]["handled"], [legacy_id])
        self.assertEqual(self.ok("events"), [])
        before = self.snapshot()
        r = self.cmd("event-done", "no-such-id")
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.snapshot(), before)


    def test_event_logged_during_listing_hides_the_legacy_row(self):
        self.run_file("status", "DONE pr=3\n")
        self.accept(event())
        loader = importlib.machinery.SourceFileLoader("flowy_state_script", SCRIPT)
        script = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
        loader.exec_module(script)
        read = script.flowy_events.read_events
        calls = []

        def first_read_misses_the_event(fdir):
            calls.append(fdir)
            return [] if len(calls) == 1 else read(fdir)

        out = io.StringIO()
        with mock.patch.object(script.flowy_events, "read_events", first_read_misses_the_event):
            with contextlib.redirect_stdout(out):
                script.list_events(self.dir, self.dir / "state.json", False)
        self.assertEqual(out.getvalue(), "")

    def test_merged_task_has_no_legacy_row(self):
        self.run_file("status", "DONE pr=3\n")
        self.patch_task("1", stage="merged")
        self.assertEqual(self.ok("events"), [])


class TestFixtureCopies(EventCase):
    def test_fixture_copies_are_isolated(self):
        self.assertIsNotNone(self._template, "EventCase builds no class template")
        template = pathlib.Path(self._template).resolve()
        template_repo = template / "repo"
        template_state = template / "feat" / "state.json"
        self.assertNotIn(template, pathlib.Path(self.repo).resolve().parents)
        self.assertNotIn(template, self.dir.resolve().parents)
        self.assertEqual(self.state()["repo"], self.repo)

        def template_git(*args):
            return subprocess.run(["git", "-C", str(template_repo), *args], check=True,
                                  capture_output=True, text=True).stdout

        head = template_git("rev-parse", "HEAD").strip()
        refs = template_git("for-each-ref")
        state = template_state.read_bytes()
        self.assertEqual(self.git("rev-parse", "HEAD"), head)
        self.assertNotEqual(self.commit(), head)
        self.patch_task("1", attempt=2)
        self.assertEqual(template_git("rev-parse", "HEAD").strip(), head)
        self.assertEqual(template_git("for-each-ref"), refs)
        self.assertEqual(template_state.read_bytes(), state)


class TestLimits(EventCase):
    def test_text_limit_2000(self):
        self.accept(event(data={"text": "é" * 2000}))
        self.refuse(event("e-2", data={"text": "é" * 2001}), "data.text")

    def test_event_size_and_control_chars(self):
        big = {"text": "x", **{f"k{i}": "y" * 1900 for i in range(10)}}
        self.refuse(event(data=big), "[^:]+")
        self.refuse(event(data={"text": "a\tb"}), "data.text")
        self.refuse(event(data={"text": "a\x7fb"}), "data.text")

    def test_unicode_control_characters_refused(self):
        for char in ("\x80", "\x85", "\x9f", "\u2028", "\u2029"):
            with self.subTest(char=repr(char)):
                self.refuse(event(data={"text": f"a{char}b"}), "data.text")

    def test_each_credential_pattern_refused(self):
        secrets = ("github_" + "pat_" + "a1" * 12, "sk-" + "ant-" + "a1" * 12, "AK" + "IA" + "A1" * 8,
                   "-----BEGIN " + "RSA PRIVATE" + " KEY-----")
        for i, secret in enumerate(secrets):
            with self.subTest(pattern=i):
                self.refuse(event(data={"text": f"use {secret}"}), "data.text")

    def test_id_pr_refs_validation(self):
        self.refuse(event("a b"), "id")
        self.refuse(event("x" * 101), "id")
        for pr in ("https://github.com/other/repo/pull/3", True, 0, "", "0", 1.5):
            with self.subTest(pr=pr):
                self.refuse(event("d-1", "done", {"revision": REV, "pr": pr}), "data.pr")
        self.refuse(event(refs=["/etc/passwd"]), "refs")
        self.refuse(event("d-1", "done", {"revision": "abc", "pr": 3}), "data.revision")
        self.refuse(event("q-1", "question", {"text": "?", "k": 0}), "data.k")
        self.patch_state(github_repo=None)
        self.refuse(event("d-1", "done", {"revision": REV, "pr": "https://github.com/acme/widgets/pull/3"}), "data.pr")

    def test_credentials_refused(self):
        token = "ghp_" + "a1" * 18
        self.refuse(event(data={"text": f"use {token}"}), "data.text")
        self.refuse(event(data={"text": "x", "deep": [{"k": token}]}), "[^:]+")
        self.refuse(event(data={"text": "x", "deep": {token: 1}}), "[^:]+")
        r = self.send(event(data={"text": f"use {token}"}))
        self.assertNotIn(token, r.stdout + r.stderr)
        self.accept(event(data={"text": "the AKIA prefix"}))

    def test_concurrent_events_append_whole_lines(self):
        ids = [f"c-{i}" for i in range(8)]
        procs = [subprocess.Popen([SCRIPT, str(self.dir), "event", json.dumps(event(i, data={"text": i * 300}))],
                                  env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                 for i in ids]
        for p in procs:
            _, err = p.communicate(timeout=60)
            self.assertEqual(p.returncode, 0, err)
        self.assertEqual(sorted(json.loads(line)["id"] for line in self.log_lines()), ids)


class Event11Test(EventCase):
    """`event` with a 1.1 payload on a flow seeded by writing the state (tests/flow_seed.py)."""
    task = flow_seed.task
    flow = flow_seed.flow
    open_actions = flow_seed.open_actions
    action = flow_seed.action
    start = flow_seed.start
    make = flow_seed.make
    decide = flow_seed.decide
    step = flow_seed.step
    to_checks = flow_seed.to_checks
    to_gate = flow_seed.to_gate
    to_reviews = flow_seed.to_reviews
    logged = flow_seed.logged
    decisions = flow_seed.decisions
    action_events = flow_seed.action_events

    def setUp(self):
        super().setUp()
        self.patch_state(github_repo=REPO_NAME)
        self.patch_state(plan_approval={"need": "approve-plan", "answer": "reviewed x", "ts": "2026-01-01T00:00:00"})

    def refuse_both(self, e, field):
        """`event` and `event --check` give the same refusal and write nothing."""
        self.refuse(e, field)
        before = self.snapshot()
        r = self.cmd("event", "--check", json.dumps(e, ensure_ascii=False))
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertRegex(r.stderr, rf"^flowy-state: event: {field.replace('.', chr(92) + '.')}: ")
        self.assertEqual(self.snapshot(), before)
        return r.stderr

    def duplicate(self, e, first_id):
        before = self.snapshot()
        r = self.send(e)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [f"duplicate {first_id}"])
        self.assertEqual(self.snapshot(), before)

    def kept(self, n="1"):
        flow = self.flow(n)
        return {k: flow.get(k) for k in ("step", "open", "count", "reason", "before")}

    def test_event_admission(self):
        self.start()
        action = self.action("branch")
        first = self.make("branch-ready", action)
        self.accept(first)
        self.duplicate(first, first["id"])
        self.duplicate(self.make("blocked", action, {"text": "x"}, id="other-id"), first["id"])
        self.patch_task("2", attempt=0)
        self.start("2")
        fresh = self.make("branch-ready", self.action("branch", "2"), n="2")
        before = self.snapshot()
        r = self.cmd("event", "--check", json.dumps(fresh))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), ["valid"])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual([e["id"] for e in self.action_events()], [first["id"]])
        self.decide()
        self.duplicate(first, first["id"])  # a retry that comes after the decision

    def test_event_refusals(self):
        self.start()
        a = self.action("branch")
        secret = "ghp_" + "a" * 36
        cases = {
            "wrong attempt": (self.make("branch-ready", a, attempt=1), "attempt"),
            "not open": (self.make("branch-ready", "nope"), "action"),
            "wrong type for kind": (self.make("fixed", a, {"unresolved": []}), "type"),
            "claim-next": (self.make("claim-next", "claim-next"), "type"),
            "missing data field": (self.make("blocked", a), "data.text"),
            "wrong id": (self.make("branch-ready", a, id="e-1"), "id"),
            "newline": (self.make("blocked", a, {"text": "a\nb"}), "data.text"),
            "long text": (self.make("blocked", a, {"text": "a" * 2001}), "data.text"),
            "too large": (self.make("blocked", a, {"text": "x", "more": ["a" * 1900] * 10}), "event"),
            "credential": (self.make("blocked", a, {"text": secret}), "data.text"),
            "not waiting": (self.make("answered", a, {"answer": "yes"}), "action"),
            "other repo": (self.make("shipped", a, {"pr": "https://github.com/other/repo/pull/3"}), "data.pr"),
            "unknown task": (self.make("branch-ready", a, n="1", task="9"), "task"),
        }
        for name, (e, field) in cases.items():
            with self.subTest(name):
                err = self.refuse_both(e, field)
                self.assertNotIn(secret, err)
                if name == "not open":
                    self.assertIn("action: not open; stop: ", err)
        with self.subTest("closed task"):
            closed = self.make("branch-ready", a)
            self.patch_task("1", stage="closed")
            self.refuse_both(closed, "task")

    def test_schema_interpreter(self):
        schema = json.loads((ROOT / "docs/event-1.1.schema.json").read_text())
        cases = json.loads((ROOT / "tests/fixtures/flow/transitions.json").read_text())
        rules = {r["if"]["properties"]["type"]["const"]: r["then"]["properties"]["data"]
                 for r in schema["allOf"]}
        removed = set()
        for case in cases:
            e = case["event"]
            with self.subTest(case["name"]):
                flowy_events.check_schema(e, schema, schema, "")
            for key in rules.get(e["type"], {}).get("required", []):
                with self.subTest(case["name"], removed=key):
                    bad = deepcopy(e)
                    del bad["data"][key]
                    with self.assertRaises(flowy_events.EventError) as caught:
                        flowy_events.check_schema(bad, schema, schema, "")
                    self.assertEqual(caught.exception.field, f"data.{key}")
                    removed.add(e["type"])
        self.assertLessEqual({"blocked", "fixed", "decided", "review-done", "shipped"}, removed)
        sample = cases[0]["event"]
        secret = "not-to-be-repeated"
        for bad in (dict(sample, attempt=True), dict(sample, v="1.0"), dict(sample, type=secret),
                    dict(sample, action="")):
            with self.subTest(bad=bad), self.assertRaises(flowy_events.EventError) as caught:
                flowy_events.check_schema(bad, schema, schema, "")
            self.assertNotIn(secret, str(caught.exception))
        unknown = {"type": "object", "maxProperties": 1}
        with self.assertRaises(ValueError):
            flowy_events.check_schema({}, unknown, unknown, "")

    def test_red_invalid_missing_schema(self):
        schema = json.loads((ROOT / "docs/event-1.1.schema.json").read_text())
        sample = {"v": "1.1", "id": "e", "feature": "f", "task": "1", "attempt": 1, "type": "red-invalid",
                  "producer": {}, "ts": "now", "action": "a", "data": {"reason": "r"}}
        for name, data in (("no missing", {}), ("a list of names", {"missing": ["a"]})):
            with self.subTest(name):
                flowy_events.check_schema(dict(sample, data={"reason": "r", **data}), schema, schema, "")
        for name, missing in (("a text", "a"), ("a number in the list", [1])):
            with self.subTest(name):
                with self.assertRaises(flowy_events.EventError) as caught:
                    flowy_events.check_schema(dict(sample, data={"reason": "r", "missing": missing}),
                                              schema, schema, "")
                self.assertEqual(caught.exception.field, "data.missing")
        for name, data in (("no passing", {}), ("a list of names", {"passing": ["a"]}),
                           ("both lists", {"passing": ["a"], "missing": ["b"]})):
            with self.subTest(name):
                flowy_events.check_schema(dict(sample, data={"reason": "r", **data}), schema, schema, "")
        for name, passing in (("a text", "a"), ("a number in the list", [1])):
            with self.subTest("passing " + name):
                with self.assertRaises(flowy_events.EventError) as caught:
                    flowy_events.check_schema(dict(sample, data={"reason": "r", "passing": passing}),
                                              schema, schema, "")
                self.assertEqual(caught.exception.field, "data.passing")

    def test_question_and_answer(self):
        self.start()
        self.step("branch-ready", self.action("branch"))
        tests = self.action("tests")
        self.step("question", tests, {"k": 1, "text": "which?"})
        self.assertEqual(self.flow()["step"], "decider")
        decider = self.action("decider")
        self.refuse(self.make("answered", tests, {"answer": "early"}), "action")  # still with the decider
        self.assertEqual(self.step("decided", decider, {"decision": "ask"}), [])
        self.assertEqual(self.flow()["step"], "waiting")
        self.refuse(self.make("answered", decider, {"answer": "yes"}), "action")
        answer = self.make("answered", tests, {"answer": "yes"})
        self.assertNotEqual(answer["id"], flowy_events.action_event_id("1", 2, tests))
        self.accept(answer)
        actions = self.decide()
        self.assertEqual([(a["kind"], a.get("answer")) for a in actions], [("tests", "yes")])
        self.assertNotEqual(actions[0]["id"], tests)
        self.assertEqual(self.flow()["step"], "tests")
        self.duplicate(dict(answer, id="second-answer"), answer["id"])

    def test_event_done_refused(self):
        self.start()
        e = self.make("branch-ready", self.action("branch"))
        self.accept(e)
        for event_id in (e["id"], self.decisions()[0]["id"]):
            with self.subTest(event_id):
                before = self.snapshot()
                r = self.cmd("event-done", event_id)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertEqual(self.snapshot(), before)
                self.assertNotIn(event_id, self.task().get("handled", []))

    def test_late_sibling_events(self):
        self.to_reviews()
        a, b = self.action("review", name="a"), self.action("review", name="b")
        blocked = self.make("blocked", a, {"cause": "scope", "text": "outside the plan"})
        late = self.make("review-done", b, {"findings": []})
        self.accept(blocked)
        self.accept(late)
        self.assertEqual(self.decide(), [])
        self.assertEqual((self.flow()["step"], self.open_actions()), ("blocked", []))
        self.assertEqual([x["id"] for x in self.flow()["before"]["open"]], [a, b])
        kept = self.kept()
        self.assertEqual(self.decide(), [])
        self.assertIn(late["id"], self.task()["handled"])
        self.assertEqual(self.kept(), kept)
        self.assertTrue(self.decisions(late["id"])[0]["refused"])
        self.assertNotIn("refused", self.decisions(blocked["id"])[0])

        with self.subTest("sent after the decision"):
            self.patch_task("2", attempt=0)
            self.to_reviews("2")
            a, b = self.action("review", "2", "a"), self.action("review", "2", "b")
            self.step("blocked", a, {"cause": "scope", "text": "x"}, n="2")
            self.refuse(self.make("review-done", b, {"findings": []}, n="2"), "action")

        with self.subTest("earlier attempt"):
            self.patch_task("3", attempt=0)
            self.start("3")
            old = self.make("branch-ready", self.action("branch", "3"), n="3")
            self.accept(old)
            self.ok("attempt", "3")
            self.start("3")
            kept = self.kept("3")
            self.assertEqual(self.decide("3"), [])
            self.assertIn(old["id"], self.task("3")["handled"])
            self.assertEqual(self.kept("3"), kept)
            self.assertTrue(self.decisions(old["id"])[0]["refused"])


if __name__ == "__main__":
    unittest.main()
