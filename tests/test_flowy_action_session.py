"""flowy-action run/recover with spec `agterm: true`: the wrapper is the command of an agterm session.

`agtermctl` is a fake on PATH: it logs its argv, keeps a session tree in a file and runs a session command with
`sh -c` in a clean environment, as agterm would (not the launcher's)."""
import fcntl
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
from unittest import mock

from tests import test_flowy_action as run_tests
from tests import test_flowy_action_recover as recover_tests
from tests import test_flowy_events as events
from tests.helpers import BIN, copy_tree, write, write_exec

sys.path.insert(0, str(BIN))
import flowy_actions  # noqa: E402
import flowy_events  # noqa: E402


def load_launcher():
    """bin/flowy-action as a module (it has no .py name)."""
    loader = importlib.machinery.SourceFileLoader("flowy_action_bin", str(BIN / "flowy-action"))
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module

AGTERMCTL_STUB = r'''#!/usr/bin/env python3
import json, os, pathlib, shlex, signal, subprocess, sys
root = pathlib.Path(os.environ["STUB_DIR"])
argv = sys.argv[1:]
tree = root / "tree.json"
sessions = json.loads(tree.read_text()) if tree.exists() else []
call = {"argv": argv}

def value(flag):
    return argv[argv.index(flag) + 1]

def save():
    tmp = root / "tree.json.tmp"
    tmp.write_text(json.dumps(sessions))
    os.replace(tmp, tree)

def log():
    with open(root / "calls.jsonl", "a") as f:
        f.write(json.dumps(call) + "\n")

if argv[:2] == ["session", "new"]:
    marker = os.environ.get("STUB_SESSION_JSON")
    if marker and os.path.exists(marker):
        call["session_json"] = json.loads(pathlib.Path(marker).read_text())
    log()
    mode = os.environ.get("STUB_NEW", "ok")
    if os.environ.get("STUB_NEW_FAIL_NAME") == value("--name") or (mode == "fail-parent" and "--parent" in argv):
        print("error: refused-by-stub " + value("--name"), file=sys.stderr)
        sys.exit(1)
    if mode == "fail":
        print("error: name-rejected-by-stub", file=sys.stderr)
        sys.exit(1)
    if mode == "sibling":  # this launch makes nothing; a parallel one of the same name made its session meanwhile
        sessions.append({"id": "S-SIB", "name": value("--name"), "pid": 0})
        save()
        print("error: name-rejected-by-stub", file=sys.stderr)
        sys.exit(1)
    if mode == "unwritable" and marker and os.path.exists(marker):  # session.json cannot be replaced once it exists
        os.remove(marker)
        os.mkdir(marker)
    made = [json.loads(line) for line in (root / "calls.jsonl").read_text().splitlines()]
    sid = "S-%d" % sum(r["argv"][:2] == ["session", "new"] for r in made)
    session = {"id": sid, "name": value("--name"), "pid": 0}
    if "--parent" in argv:
        session["parent"] = value("--parent")
    if mode == "badjson" or (mode == "badjson-parent" and "--parent" in argv):  # the session exists but its command is held back, and the answer is unreadable
        (root / "held-command").write_text(value("--command"))
        sessions.append(session)
        save()
        print("{not json")
        sys.exit(0)
    if "--wait" in argv:  # a parent that runs the task page: its view is the foreground process
        session["foreground"] = shlex.split(value("--command"))
        session["commandWait"] = True
    shell = ["/bin/sh", "-c", value("--command")]
    if os.environ.get("STUB_PTY") == "1":  # the command gets a pty as stdin, as in agterm
        shell = [sys.executable, "-c", "import pty,sys; pty.spawn(sys.argv[1:])", *shell]
    with open(root / (sid + ".log"), "ab") as out:
        child = subprocess.Popen(shell, cwd=value("--cwd"),
                                 env={"PATH": "/usr/bin:/bin"}, stdin=subprocess.DEVNULL, stdout=out, stderr=out,
                                 start_new_session=True)
    session["pid"] = child.pid
    with open(root / "pids", "a") as f:
        f.write("%d\n" % child.pid)
    sessions.append(session)
    save()
    print(json.dumps({"result": {"id": sid}}))
elif argv[:2] == ["session", "close"]:
    events = os.environ.get("STUB_EVENTS")
    if events:
        call["events"] = pathlib.Path(events).read_text() if os.path.exists(events) else ""
    log()
    if os.environ.get("STUB_WINDOW_ERROR"):
        print("error: " + os.environ["STUB_WINDOW_ERROR"], file=sys.stderr)
        sys.exit(1)
    sid = value("--target")
    fails = root / "close-fails"
    left = int(fails.read_text()) if fails.exists() else 0
    if left:
        fails.write_text(str(left - 1))
        print("error: close-refused-by-stub", file=sys.stderr)
        sys.exit(1)
    found = [s for s in sessions if s["id"] == sid]
    if not found:
        print("error: no such session", file=sys.stderr)
        sys.exit(1)
    sessions.remove(found[0])
    save()
    if found[0]["pid"]:
        try:
            os.killpg(found[0]["pid"], signal.SIGHUP)
        except (ProcessLookupError, PermissionError):
            pass
    print(json.dumps({"result": {}}))
elif argv[:1] == ["tree"]:
    log()
    if os.environ.get("STUB_WINDOW_ERROR"):
        print("error: " + os.environ["STUB_WINDOW_ERROR"], file=sys.stderr)
        sys.exit(1)
    print(json.dumps({"result": {"tree": {"workspaces": [
        {"id": "W", "sessions": [{"id": s["id"], "name": s["name"],
                                                                      "surfaces": s.get("surfaces") or [{"kind": "left", "paneID": "P-" + s["id"]}],
                                                                      **{k: s[k] for k in ("foreground", "commandWait", "splitForeground") if k in s}}
                                                                     for s in sessions]}]}}}))
elif argv[:2] == ["session", "restart"]:
    log()
    found = [s for s in sessions if s["id"] == value("--target")]
    if not found or "P-" + found[0]["id"] != value("--pane-id"):
        print("error: no such pane", file=sys.stderr)
        sys.exit(1)
    found[0]["foreground"] = shlex.split(value("--command"))
    found[0]["commandWait"] = True
    save()
    print(json.dumps({"result": {}}))
else:
    log()
'''

# fake claude of a session: it gets no FAKE_RESULT, the session environment is clean
CLAUDE = r'''#!/usr/bin/env python3
import json, os, sys
with open(os.path.abspath(sys.argv[0]) + ".calls", "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "spawn": os.environ.get("FLOWY_SPAWN")}) + "\n")
result = os.environ["FLOWY_RESULT"]
with open(result + ".tmp", "w") as f:
    f.write('{"type": "branch-ready", "data": {}}')
os.replace(result + ".tmp", result)
'''

# argv agent: tries what only the orchestrator may do, notes its environment, then reports
REFUSED = r'''
import json, os, subprocess, sys
state, folder, out = sys.argv[1:]
calls = {}
for args in (["answer", "q1", "yes"], ["wait", "q1"], ["need", "q1", "text"]):
    r = subprocess.run([sys.executable, state, folder, *args], capture_output=True, text=True, timeout=30)
    calls[args[0]] = [r.returncode, r.stderr]
with open(out, "w") as f:
    json.dump({"env": dict(os.environ), "calls": calls}, f)
with open(os.environ["FLOWY_RESULT"], "w") as f:
    f.write('{"type": "branch-ready", "data": {}}')
'''


class SessionBase(events.EventCase):
    # only modules are imported, so that their tests stay out of this one; the helpers are borrowed
    task = run_tests.flow_state.FlowStateTest.task
    flow = run_tests.flow_state.FlowStateTest.flow
    open_actions = run_tests.flow_state.FlowStateTest.open_actions
    action = run_tests.flow_state.FlowStateTest.action
    start = run_tests.flow_state.FlowStateTest.start
    make = run_tests.flow_state.FlowStateTest.make
    decide = run_tests.flow_state.FlowStateTest.decide
    step = run_tests.flow_state.FlowStateTest.step
    to_checks = run_tests.flow_state.FlowStateTest.to_checks
    to_gate = run_tests.flow_state.FlowStateTest.to_gate
    to_reviews = run_tests.flow_state.FlowStateTest.to_reviews
    logged = run_tests.flow_state.FlowStateTest.logged
    action_events = run_tests.flow_state.FlowStateTest.action_events

    new_task = run_tests.ActionTest.new_task
    rewrite = run_tests.ActionTest.rewrite
    adir = run_tests.ActionTest.adir
    path = run_tests.ActionTest.path
    argv = run_tests.ActionTest.argv
    spec = run_tests.ActionTest.spec
    launch = run_tests.ActionTest.launch
    finish = run_tests.ActionTest.finish
    wait_for = run_tests.ActionTest.wait_for
    record = run_tests.ActionTest.record
    rec = run_tests.ActionTest.rec
    events_of = run_tests.ActionTest.events_of
    event_of = run_tests.ActionTest.event_of
    assert_recorded = run_tests.ActionTest.assert_recorded
    assert_gone = run_tests.ActionTest.assert_gone
    brief_fields = run_tests.ActionTest.brief_fields

    recover_process = recover_tests.RecoverTest.recover_process
    recover = recover_tests.RecoverTest.recover
    claimed = recover_tests.RecoverTest.claimed
    dead = recover_tests.RecoverTest.dead

    def setUp(self):
        super().setUp()
        self.dir = self.dir.resolve()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        self.stub = self.tmp / "stub"
        self.stub.mkdir()
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        write_exec(self.bin / "agtermctl", AGTERMCTL_STUB)
        self.env = {k: v for k, v in self.env.items() if not k.startswith(("FLOWY_", "AGTERM", "STUB_"))}
        self.env.update(FLOWY_NOTIFY="off", FLOWY_STATE_LOCK_TIMEOUT="30", STUB_DIR=str(self.stub),
                        PATH=f"{self.bin}{os.pathsep}{self.env['PATH']}")
        self.patch_state(github_repo=events.REPO_NAME)
        self.agent = write(self.tmp, "agent.py", run_tests.AGENT)
        self.count = 0
        self.pgids = set()
        self.addCleanup(self.kill_leftovers)

    # helpers

    def kill_leftovers(self):
        run_tests.ActionTest.kill_leftovers(self)
        pids = self.stub / "pids"
        for pid in pids.read_text().split() if pids.exists() else []:
            if run_tests.alive_group(int(pid)):
                os.killpg(int(pid), signal.SIGKILL)

    def calls(self, *verb):
        log = self.stub / "calls.jsonl"
        rows = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        return [r for r in rows if r["argv"][:len(verb)] == list(verb)]

    def tree(self):
        path = self.stub / "tree.json"
        return json.loads(path.read_text()) if path.exists() else []

    def action_tree(self):
        """The sessions of the tree that host an action (`<feature>#<n>.<attempt> <kind>`), not a task's parent."""
        return [s for s in self.tree() if re.search(r"#\d+\.\d+ ", s["name"])]

    def new_calls(self, parent=False):
        """The `session new` calls: those of the actions, or with `parent` those of the task parents."""
        return [c for c in self.calls("session", "new")
                if bool(re.search(r"#\d+\.\d+ ", self.option(c, "--name"))) != parent]

    def parent_name(self, n="1"):
        return f"{self.dir.name}#{n}"

    def task_record(self, n="1"):
        return json.loads((self.dir / "tasks" / n / ".run" / "task-session.json").read_text())

    def target(self, call):
        return call["argv"][call["argv"].index("--target") + 1]

    def option(self, call, flag):
        return call["argv"][call["argv"].index(flag) + 1]

    def session_file(self, folder):
        self.assertTrue((folder / "session.json").is_file(), "no session.json")
        return json.loads((folder / "session.json").read_text())

    def tick_log(self, n="1"):
        path = self.dir / "tasks" / n / ".run" / "tick.log"
        return path.read_text() if path.exists() else ""

    def session_fields(self, *steps, **extra):
        return {"agterm": True, "argv": self.argv(*steps), **extra}

    def done_steps(self):
        return [["result", run_tests.result("branch-ready")]]

    def name_of(self, n, kind="branch"):
        return f"{self.dir.name}#{n}.{self.task(n)['attempt']} {kind}"

    def assert_one_close(self, folder, sid="S-2"):  # S-1 is the parent of the task
        closes = self.calls("session", "close")
        self.assertEqual([self.target(c) for c in closes], [sid], closes)
        self.assertEqual(self.action_tree(), [])
        self.assertIs(self.session_file(folder)["closed"], True)

    def dead_session(self, n, aid, marker, listed=True, **files):
        """A dead launcher that left session.json, with its session still in the tree."""
        folder = self.dead(n, aid, **files)
        (folder / "session.json").write_text(json.dumps(marker))
        if listed:
            (self.stub / "tree.json").write_text(json.dumps(
                [{"id": marker.get("id") or "S-9", "name": marker["name"], "pid": 0}]))
        return folder

    def tui_home(self, layout):
        """An own flowy home with a workspace `ws` whose tick.companion_layout is `layout` (None: not set); the
        feature moves into it, so the launcher asks its own `flowy ws`. Returns the engine bin of that home."""
        home = self.tmp / "fh"
        flowy_bin = copy_tree(BIN, home / "bin")
        yaml = f"repo: {self.repo}\n" + (f"tick:\n  companion_layout: {layout}\n" if layout else "")
        write(home, "workspaces/ws/flowy.yaml", yaml)
        (home / "docs").mkdir()
        shutil.copy2(flowy_events.SCHEMA_PATH, home / "docs" / flowy_events.SCHEMA_PATH.name)
        features = home / "workspaces" / "ws" / "features"
        features.mkdir()
        moved = features / self.dir.name
        shutil.move(str(self.dir), str(moved))
        self.dir = moved
        self.patch_state()  # the folder moved: record its new real path in the local file
        patcher = mock.patch.object(run_tests, "ACTION", str(flowy_bin / "flowy-action"))
        patcher.start()
        self.addCleanup(patcher.stop)
        return flowy_bin

    def view_command(self, flowy_bin, n="1"):
        return shlex.join([str(flowy_bin / "flowy-task-view"), str(self.dir), n])

    def parent_calls(self):
        return [c for c in self.calls("session", "new") if not re.search(r"#\d+\.\d+ ", self.option(c, "--name"))]

    def sibling(self, n, session, live=False):
        """Another action folder of the task with a session.json; `live` holds its claim, as a launcher does."""
        folder = self.adir(n, "sibling")
        folder.mkdir(parents=True)
        (folder / "claim.json").write_text("{}")
        (folder / "session.json").write_text(json.dumps(session))
        if live:
            fd = os.open(folder / "claim.json", os.O_RDONLY)
            self.addCleanup(os.close, fd)
            fcntl.flock(fd, fcntl.LOCK_EX)
        return folder


class SessionTest(SessionBase):
    # tests

    def test_session_command_and_name(self):
        aid = self.new_task("1")
        env = {"AGTERM_SOCKET": str(self.path("sock")), "AGTERM_WINDOW_ID": "WIN-1"}
        fields = self.session_fields(self.rec("a"), *self.done_steps())
        self.assert_recorded(self.finish(self.launch("1", aid, fields, env=env)), "1", aid, "branch-ready", {})
        [new] = self.new_calls()
        argv = new["argv"]
        self.assertEqual(self.option(new, "--parent"), "S-1")
        self.assertIn("--no-select", argv)
        self.assertIn("--json", argv)
        self.assertEqual(self.option(new, "--name"), self.name_of("1"))
        self.assertEqual(self.option(new, "--cwd"), os.path.realpath(self.repo))
        self.assertEqual(self.option(new, "--socket"), env["AGTERM_SOCKET"])
        self.assertEqual(self.option(new, "--window"), "WIN-1")
        command = self.option(new, "--command")
        self.assertEqual(argv.count("--command"), 1)
        words = shlex.split(command)
        self.assertEqual(words[0], "env")
        self.assertIn("_wrap", words)
        self.assertEqual(words[words.index("_wrap") + 1], str(self.adir("1", aid)))
        self.assertEqual(self.record("a")["cwd"], os.path.realpath(self.repo))
        with self.subTest("agterm is a bool"):
            other = self.new_task("2")
            self.finish(self.launch("2", other, {"agterm": "yes", "argv": ["true"]}), code=2)
            self.assertFalse(self.adir("2", other).exists())

    def printing_argv(self, text):
        """An agent that prints `text` and then reports its result."""
        code = ("import os, sys\nprint(sys.argv[1], flush=True)\n"
                "open(os.environ['FLOWY_RESULT'], 'w').write(sys.argv[2])")
        return [sys.executable, "-c", code, text, run_tests.result("branch-ready")]

    def log_has(self, folder, text):
        path = folder / "output.log"
        return lambda: path.is_file() and text in path.read_text(errors="replace")

    def test_agterm_action_writes_output_log(self):
        aid = self.new_task("1")
        fields = {"agterm": True, "argv": self.printing_argv("hello-out")}
        self.assert_recorded(self.finish(self.launch("1", aid, fields, env={"STUB_PTY": "1"})), "1", aid,
                             "branch-ready", {})
        self.wait_for(self.log_has(self.adir("1", aid), "hello-out"), "hello-out in output.log")

    def test_fixer_writes_output_log(self):
        aid = self.new_task("1")
        fields = {"agterm": True, "role": "fixer", "name": "fixer", "argv": self.printing_argv("fixer-out")}
        self.assert_recorded(self.finish(self.launch("1", aid, fields, env={"STUB_PTY": "1"})), "1", aid,
                             "branch-ready", {})
        self.wait_for(self.log_has(self.adir("1", aid), "fixer-out"), "fixer-out in output.log")

    def test_parent_created_with_live_view(self):
        aid = self.new_task("1")
        env = {"AGTERM_WINDOW_ID": "WIN-1"}
        self.assert_recorded(self.finish(self.launch("1", aid, self.session_fields(*self.done_steps()), env=env)),
                             "1", aid, "branch-ready", {})
        task_dir = self.dir / "tasks" / "1"
        first, second = self.calls("session", "new")
        self.assertEqual(self.option(first, "--name"), self.parent_name())
        self.assertNotIn("--parent", first["argv"])
        self.assertEqual(self.option(first, "--cwd"), str(task_dir))
        self.assertEqual(self.option(first, "--window"), "WIN-1")
        self.assertEqual(shlex.split(self.option(first, "--command")),
                         ["tail", "-n", "+1", "-F", str(task_dir / ".run" / "tick.log")])
        self.assertEqual(self.option(second, "--name"), self.name_of("1"))
        self.assertEqual(self.task_record(), {"id": "S-1", "name": self.parent_name(), "window": "WIN-1",
                                              "closed": False})
        self.assertEqual([s["name"] for s in self.tree() if "parent" not in s], [self.parent_name()])

    def test_parent_command_is_task_view(self):
        flowy_bin = self.tui_home("tui")
        aid = self.new_task("1")
        env = {"AGTERM_WINDOW_ID": "WIN-1"}
        self.assert_recorded(self.finish(self.launch("1", aid, self.session_fields(*self.done_steps()), env=env)),
                             "1", aid, "branch-ready", {})
        [parent] = self.parent_calls()
        self.assertEqual(self.option(parent, "--name"), self.parent_name())
        self.assertIn("--wait", parent["argv"])
        self.assertEqual(self.option(parent, "--command"), self.view_command(flowy_bin))
        self.assertEqual(self.task_record(), {"id": "S-1", "name": self.parent_name(), "window": "WIN-1",
                                              "closed": False, "pane": "P-S-1"})
        [action] = self.new_calls()
        self.assertNotIn("--wait", action["argv"])
        self.assertEqual(self.option(action, "--parent"), "S-1")

    def test_standard_runs_tail(self):
        self.tui_home("standard")
        aid = self.new_task("1")
        self.assert_recorded(self.finish(self.launch("1", aid, self.session_fields(*self.done_steps()))),
                             "1", aid, "branch-ready", {})
        [parent] = self.parent_calls()
        task_dir = self.dir / "tasks" / "1"
        self.assertEqual(shlex.split(self.option(parent, "--command")),
                         ["tail", "-n", "+1", "-F", str(task_dir / ".run" / "tick.log")])
        self.assertNotIn("--wait", parent["argv"])
        self.assertNotIn("pane", self.task_record())
        self.assertEqual(self.calls("tree"), [self.calls("tree")[0]] if self.calls("tree") else [])

    def test_two_tasks_own_companions(self):
        flowy_bin = self.tui_home("tui")
        first, second = self.new_task("1"), self.new_task("2")
        for n, aid in (("1", first), ("2", second)):
            self.assert_recorded(self.finish(self.launch(n, aid, self.session_fields(*self.done_steps()))),
                                 n, aid, "branch-ready", {})
        commands = {self.option(c, "--name"): self.option(c, "--command") for c in self.parent_calls()}
        self.assertEqual(commands, {self.parent_name("1"): self.view_command(flowy_bin, "1"),
                                    self.parent_name("2"): self.view_command(flowy_bin, "2")})
        self.assertNotEqual(self.task_record("1")["pane"], self.task_record("2")["pane"])
        with mock.patch.dict(os.environ, {"STUB_DIR": str(self.stub), "PATH": self.env["PATH"]}):
            flowy_actions.close_task_session(self.dir / "tasks" / "1", lambda text: None)
        listed = [s["name"] for s in self.tree() if "parent" not in s]
        self.assertEqual(listed, [self.parent_name("2")])
        self.assertIs(self.task_record("1")["closed"], True)
        self.assertIs(self.task_record("2")["closed"], False)

    def test_no_agterm_no_companion(self):
        self.tui_home("tui")
        aid = self.new_task("1")
        fields = {"argv": self.argv(["append", self.path("ran")], *self.done_steps())}
        self.assert_recorded(self.finish(self.launch("1", aid, fields)), "1", aid, "branch-ready", {})
        self.assertEqual(self.path("ran").read_text(), "run\n")
        self.assertEqual(self.calls(), [])  # no session new, status, info, tree
        self.assertFalse((self.dir / "tasks" / "1" / ".run" / "task-session.json").exists())

    def test_close_logs_stay(self):
        self.tui_home("tui")
        aid = self.new_task("1")
        run = self.dir / "tasks" / "1" / ".run"
        run.mkdir(parents=True, exist_ok=True)
        (run / "tick.log").write_text("earlier line\n")
        fields = {"agterm": True, "argv": self.printing_argv("kept-out")}
        self.assert_recorded(self.finish(self.launch("1", aid, fields, env={"STUB_PTY": "1"})), "1", aid,
                             "branch-ready", {})
        self.wait_for(self.log_has(self.adir("1", aid), "kept-out"), "kept-out in output.log")
        with mock.patch.dict(os.environ, {"STUB_DIR": str(self.stub), "PATH": self.env["PATH"]}):
            flowy_actions.close_task_session(self.dir / "tasks" / "1", lambda text: None)
        self.assertIs(self.task_record()["closed"], True)
        self.assertIn("kept-out", (self.adir("1", aid) / "output.log").read_text(errors="replace"))
        self.assertIn("earlier line", (run / "tick.log").read_text())

    def test_manual_close_recorded(self):
        self.tui_home("tui")
        aid = self.new_task("1")
        self.assert_recorded(self.finish(self.launch("1", aid, self.session_fields(*self.done_steps()))),
                             "1", aid, "branch-ready", {})
        self.assertIs(self.task_record()["closed"], False)
        # the developer closes the parent: it is gone from the tree
        (self.stub / "tree.json").write_text(json.dumps([s for s in self.tree() if s["id"] != "S-1"]))
        task_dir = self.dir / "tasks" / "1"
        logged = []
        with mock.patch.dict(os.environ, {"STUB_DIR": str(self.stub), "PATH": self.env["PATH"]}):
            for _ in range(2):  # the restart pass runs on every tick
                flowy_actions.restart_view(task_dir, "", logged.append, self.tree())
        self.assertIs(self.task_record()["closed"], True, logged)
        self.assertEqual(self.calls("session", "restart"), [], logged)
        self.assertEqual(len(self.parent_calls()), 1)
        self.decide("1")
        [other] = self.open_actions("1")
        fields = self.session_fields(["result", run_tests.result("tests-written")])
        self.finish(self.launch("1", other["id"], fields))
        self.assertEqual(len(self.parent_calls()), 2, self.calls("session", "new"))  # the next action makes a new parent
        self.assertNotEqual(self.task_record()["id"], "S-1")
        self.assertIs(self.task_record()["closed"], False)

    def test_open_restores_parent(self):
        flowy_bin = self.tui_home("tui")
        self.new_task("1")
        self.rewrite(lambda tasks: tasks["1"]["flow"].update(step="done"))  # the flow ended, no parent exists
        self.assertEqual(self.calls("session", "new"), [])
        env = self.env | {"AGTERM_ENABLED": "1", "AGTERM_WINDOW_ID": "WIN-1"}

        def open_page():
            r = subprocess.run([str(flowy_bin / "flowy-task-view"), str(self.dir), "1", "--open"], env=env,
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

        open_page()
        [parent] = self.parent_calls()
        self.assertEqual(self.option(parent, "--name"), self.parent_name())
        self.assertEqual(self.option(parent, "--command"), self.view_command(flowy_bin))
        self.assertIs(self.task_record()["closed"], False)
        open_page()
        self.assertEqual(len(self.parent_calls()), 1, self.calls("session", "new"))
        self.assertEqual(self.new_calls(), [])  # no action ran

    def test_stale_tree_does_not_close_live_parent(self):
        self.tui_home("tui")
        aid = self.new_task("1")
        self.finish(self.launch("1", aid, self.session_fields(*self.done_steps())))
        task_dir = self.dir / "tasks" / "1"
        logged = []
        with mock.patch.dict(os.environ, {"STUB_DIR": str(self.stub), "PATH": self.env["PATH"]}):
            # the tree was read before the parent was made: it lacks it, the live tree has it
            flowy_actions.restart_view(task_dir, "", logged.append, [])
        self.assertIs(self.task_record()["closed"], False, logged)

    def test_open_restores_in_other_window_and_shows_page(self):
        self.tui_home("standard")
        self.new_task("1")
        task_dir = self.dir / "tasks" / "1"
        logged = []
        with mock.patch.dict(os.environ, {"STUB_DIR": str(self.stub), "PATH": self.env["PATH"]}):
            sid = flowy_actions.task_session(task_dir, "WIN-1", logged.append, layout="standard")
            self.assertEqual(self.calls("session", "restart"), [])
            self.assertEqual(flowy_actions.task_session(task_dir, "WIN-2", logged.append, layout="standard"), None)
            self.assertEqual(flowy_actions.task_session(task_dir, "WIN-2", logged.append, layout="tui", restore=True), sid)
        [restart] = self.calls("session", "restart")
        self.assertEqual(self.option(restart, "--target"), sid)
        self.assertEqual(self.option(restart, "--command"), shlex.join(flowy_actions.view_command(task_dir)))
        self.assertEqual(len(self.parent_calls()), 1)
        self.assertEqual(self.task_record()["pane"], "P-" + sid, logged)

    def test_parent_reused_across_actions(self):
        aid = self.new_task("1")
        self.assert_recorded(self.finish(self.launch("1", aid, self.session_fields(*self.done_steps()))),
                             "1", aid, "branch-ready", {})
        self.decide("1")
        [other] = self.open_actions("1")
        self.assertNotEqual(other["id"], aid)
        fields = self.session_fields(["result", run_tests.result("tests-written")])
        self.finish(self.launch("1", other["id"], fields))
        parents = [c for c in self.calls("session", "new") if self.option(c, "--name") == self.parent_name()]
        self.assertEqual(len(parents), 1, self.calls("session", "new"))
        actions = self.new_calls()
        self.assertEqual(len(actions), 2)
        for call in actions:
            self.assertEqual(self.option(call, "--parent"), "S-1")
        self.assertEqual(self.task_record()["id"], "S-1")

    def test_dead_parent_replaced(self):
        def write_record(n, record):
            run = self.dir / "tasks" / n / ".run"
            run.mkdir(parents=True, exist_ok=True)
            (run / "task-session.json").write_text(record if isinstance(record, str) else json.dumps(record))

        def launched(n, **extra):
            (self.stub / "calls.jsonl").unlink(missing_ok=True)
            aid = self.new_task(n)
            self.assert_recorded(self.finish(self.launch(n, aid, self.session_fields(*self.done_steps()))),
                                 n, aid, "branch-ready", {})
            [parent] = [c for c in self.calls("session", "new") if self.option(c, "--name") == self.parent_name(n)]
            self.assertNotIn("--parent", parent["argv"])
            [call] = self.new_calls()
            self.assertEqual(self.option(call, "--parent"), "S-1")
            self.assertEqual(self.task_record(n), {"id": "S-1", "name": self.parent_name(n), "window": "",
                                                   "closed": False, **extra})

        with self.subTest("not in the tree"):
            write_record("1", {"id": "S-GONE", "name": self.parent_name(), "window": "", "closed": False})
            launched("1", replaced=[{"id": "S-GONE", "window": ""}])
        with self.subTest("closed, its id still listed"):
            (self.stub / "tree.json").write_text(json.dumps([{"id": "S-OLD", "name": self.parent_name("2"), "pid": 0}]))
            write_record("2", {"id": "S-OLD", "name": self.parent_name("2"), "window": "", "closed": True})
            launched("2")
        for n, text in (("3", "{not json"), ("4", '{"id": 5}')):
            with self.subTest("unusable record", text=text):
                write_record(n, text)
                launched(n)
                self.assertEqual(len(self.tick_log(n).splitlines()), 1, self.tick_log(n))
                self.assertIn("task-session.json", self.tick_log(n))
                write_record(n, text)
                (self.stub / "calls.jsonl").unlink(missing_ok=True)
                logged = []
                with mock.patch.dict(os.environ, {"STUB_DIR": str(self.stub), "PATH": self.env["PATH"]}):
                    flowy_actions.close_task_session(self.dir / "tasks" / n, logged.append)
                self.assertEqual(self.calls("session", "close"), [])

    def test_parent_fallback_top_level(self):
        with self.subTest("the parent cannot be made"):
            aid = self.new_task("1")
            p = self.launch("1", aid, self.session_fields(["append", self.path("ran-a")], *self.done_steps()),
                            env={"STUB_NEW_FAIL_NAME": self.parent_name()})
            self.assert_recorded(self.finish(p), "1", aid, "branch-ready", {})
            [parent, action] = self.calls("session", "new")
            self.assertEqual(self.option(parent, "--name"), self.parent_name())
            self.assertEqual(self.option(action, "--name"), self.name_of("1"))
            self.assertNotIn("--parent", action["argv"])
            self.assertEqual(self.path("ran-a").read_text(), "run\n")
            self.assertEqual([s["name"] for s in self.tree()], [])
            self.assertEqual(self.session_file(self.adir("1", aid))["id"], "S-2")
            self.assertFalse((self.dir / "tasks" / "1" / ".run" / "task-session.json").exists())
            self.assertEqual(len(self.tick_log("1").splitlines()), 1, self.tick_log("1"))
            self.assertIn(self.parent_name(), self.tick_log("1"))
        with self.subTest("a call with --parent fails"):
            (self.stub / "calls.jsonl").unlink(missing_ok=True)
            aid = self.new_task("2")
            p = self.launch("2", aid, self.session_fields(["append", self.path("ran-b")], *self.done_steps()),
                            env={"STUB_NEW": "fail-parent"})
            self.assert_recorded(self.finish(p), "2", aid, "branch-ready", {})
            parent, with_parent, without = self.calls("session", "new")
            self.assertEqual(self.option(parent, "--name"), self.parent_name("2"))
            self.assertEqual(self.option(with_parent, "--parent"), "S-1")
            self.assertEqual(self.option(without, "--name"), self.name_of("2"))
            self.assertNotIn("--parent", without["argv"])
            self.assertEqual(self.path("ran-b").read_text(), "run\n")
            self.assertEqual(self.session_file(self.adir("2", aid))["id"], "S-3")
            self.assertEqual(len(self.tick_log("2").splitlines()), 1, self.tick_log("2"))

    def test_parent_alive_in_other_window_is_kept(self):
        run = self.dir / "tasks" / "1" / ".run"
        run.mkdir(parents=True)
        record = {"id": "S-LIVE", "name": self.parent_name(), "window": "WIN-2", "closed": False}
        (run / "task-session.json").write_text(json.dumps(record))
        (self.stub / "tree.json").write_text(json.dumps([{"id": "S-LIVE", "name": self.parent_name(), "pid": 0}]))
        aid = self.new_task("1")
        env = {"AGTERM_WINDOW_ID": "WIN-1"}
        self.assert_recorded(self.finish(self.launch("1", aid, self.session_fields(*self.done_steps()), env=env)),
                             "1", aid, "branch-ready", {})
        self.assertEqual(self.task_record(), record)
        [call] = self.calls("session", "new")
        self.assertEqual(self.option(call, "--name"), self.name_of("1"))
        self.assertNotIn("--parent", call["argv"])

    def test_replaced_parent_is_closed_too(self):
        run = self.dir / "tasks" / "1" / ".run"
        run.mkdir(parents=True)
        (run / "task-session.json").write_text(json.dumps(
            {"id": "S-GONE", "name": self.parent_name(), "window": "", "closed": False}))
        aid = self.new_task("1")
        self.assert_recorded(self.finish(self.launch("1", aid, self.session_fields(*self.done_steps()))),
                             "1", aid, "branch-ready", {})
        self.assertEqual(self.task_record()["id"], "S-1")
        (self.stub / "calls.jsonl").unlink(missing_ok=True)
        with mock.patch.dict(os.environ, {"STUB_DIR": str(self.stub), "PATH": self.env["PATH"]}):
            flowy_actions.close_task_session(self.dir / "tasks" / "1", lambda text: None)
        self.assertEqual({self.target(c) for c in self.calls("session", "close")}, {"S-1", "S-GONE"})
        self.assertIs(self.task_record()["closed"], True)

    def test_active_selector_is_not_a_parent_id(self):
        run = self.dir / "tasks" / "1" / ".run"
        run.mkdir(parents=True)
        (run / "task-session.json").write_text(json.dumps(
            {"id": "active", "name": self.parent_name(), "window": "", "closed": False}))
        record, reason = flowy_actions.read_task_session(self.dir / "tasks" / "1")
        self.assertIsNone(record)
        self.assertIn("task-session.json", reason)

    def test_unreadable_answer_with_parent_is_not_retried(self):
        aid = self.new_task("1")
        fields = self.session_fields(["append", self.path("ran")], *self.done_steps())
        p = self.launch("1", aid, fields, env={"STUB_NEW": "badjson-parent"})
        self.assert_recorded(self.finish(p), "1", aid, "branch-ready", {})
        self.assertEqual(len(self.calls("session", "new")), 2)  # the parent and one action call, no retry
        self.assertEqual(self.path("ran").read_text(), "run\n")
        self.assertEqual(self.action_tree(), [])

    def test_parent_kept_while_action_alive(self):
        task_dir = self.dir / "tasks" / "1"
        (task_dir / ".run").mkdir(parents=True)
        record = {"id": "S-1", "name": self.parent_name(), "window": "", "closed": False}
        (task_dir / ".run" / "task-session.json").write_text(json.dumps(record))
        (self.stub / "tree.json").write_text(json.dumps([{"id": "S-1", "name": self.parent_name(), "pid": 0}]))
        folder = self.sibling("1", {"name": "n", "id": None, "closed": True})
        fd = os.open(folder / "claim.json", os.O_RDONLY)
        self.addCleanup(lambda: os.close(fd) if fd >= 0 else None)
        fcntl.flock(fd, fcntl.LOCK_EX)
        logged = []
        with mock.patch.dict(os.environ, {"STUB_DIR": str(self.stub), "PATH": self.env["PATH"],
                                          "FLOWY_STATE_LOCK_TIMEOUT": "30"}):
            flowy_actions.close_task_session(task_dir, logged.append)
            self.assertEqual(self.calls("session", "close"), [])
            self.assertIs(self.task_record()["closed"], False)
            os.close(fd)
            fd = -1
            flowy_actions.close_task_session(task_dir, logged.append)
        self.assertEqual([self.target(c) for c in self.calls("session", "close")], ["S-1"])
        self.assertIs(self.task_record()["closed"], True)
        self.assertEqual(self.tree(), [])

    def test_session_json_pending_then_id(self):
        aid = self.new_task("1")
        folder = self.adir("1", aid)
        fields = self.session_fields(*self.done_steps())
        self.finish(self.launch("1", aid, fields, env={"STUB_SESSION_JSON": str(folder / "session.json")}))
        [new] = self.new_calls()
        pending = new.get("session_json")
        self.assertIsNotNone(pending, "no marker before `session new`")
        self.assertEqual(pending["name"], self.name_of("1"))
        self.assertFalse(pending.get("id"))
        self.assertFalse(pending.get("closed"))
        saved = self.session_file(folder)
        self.assertEqual((saved["name"], saved["id"], saved["closed"]), (self.name_of("1"), "S-2", True))

    def test_session_name_sanitised(self):
        self.assertEqual(flowy_actions.session_name("a b/c", "1", 1, "branch"), "a b-c#1.1 branch")
        self.assertEqual(flowy_actions.session_name("f'$(x);é\n", "2", 3, "fix"), "f---x----#2.3 fix")
        self.assertEqual(flowy_actions.session_name("A.z_0#- ", "1", 1, "review"), "A.z_0#- #1.1 review")

    def test_command_quoting_injection(self):
        name = "a b';touch x;$(touch x)'"
        renamed = self.dir.parent / name
        self.dir.rename(renamed)
        self.dir = renamed
        self.patch_state()  # the folder moved: record its new real path in the local file
        aid = self.new_task("1")
        fields = self.session_fields(*self.done_steps())
        self.assert_recorded(self.finish(self.launch("1", aid, fields)), "1", aid, "branch-ready", {})
        [new] = self.new_calls()
        self.assertIn(str(self.adir("1", aid)), shlex.split(self.option(new, "--command")))
        self.assertEqual(self.option(new, "--name"), f"a b--touch x---touch x--#1.{self.task('1')['attempt']} branch")
        for where in (pathlib.Path(self.repo), self.dir.parent, self.dir, self.tmp):
            self.assertFalse((where / "x").exists(), where)
