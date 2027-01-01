"""bin/flowy-action run: claim, launch, time limit, result file (ADR 0033), run as a subprocess.

Every agent is a small fake script; the tests synchronise on files with a bounded poll (ADR 0025)."""
import contextlib
import fcntl
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from tests import test_flowy_flow_state as flow_state
from tests.helpers import BIN, ROOT, write, write_exec
from tests.test_flowy_events import BRANCH, REPO_NAME, EventCase
from tests.state_helper import read_state, write_state

sys.path.insert(0, str(BIN))
import flowy_actions  # noqa: E402
import flowy_claude_tools  # noqa: E402
import flowy_events  # noqa: E402
import flowy_flow  # noqa: E402

ACTION = str(BIN / "flowy-action")
CAP = json.loads((ROOT / "tests" / "fixtures" / "claude-tools.json").read_text())["budget_cap"]
LEAN_FLAGS = ("--strict-mcp-config", "--mcp-config", "--disable-slash-commands", "--tools")
# Helpers borrowed from FlowStateTest. A namespace, not the TestCase class: a module-level TestCase
# alias is discovered a second time under this module, duplicating its tests.
STATE = types.SimpleNamespace(**{name: getattr(flow_state.FlowStateTest, name) for name in (
    "task", "flow", "open_actions", "action", "start", "make", "decide", "step", "to_checks", "to_gate",
    "to_reviews", "logged", "decisions", "action_events", "in_process")})
WAIT = 20

# argv agent: runs the steps given as JSON in argv[1]
AGENT = r'''
import json, os, pathlib, signal, subprocess, sys, time
result = pathlib.Path(os.environ["FLOWY_RESULT"])

def put(path, text):
    tmp = pathlib.Path(str(path) + ".tmp")
    tmp.write_text(text)
    os.replace(tmp, path)

def wait(path):
    end = time.monotonic() + 40
    while not os.path.exists(path):
        if time.monotonic() > end:
            sys.exit(97)
        time.sleep(0.02)

for op, *args in json.loads(sys.argv[1]):
    if op == "record":
        brief = result.parent / "brief.md"
        put(args[0], json.dumps({
            "pid": os.getpid(), "pgid": os.getpgrp(), "tty": sys.stdin.isatty(), "cwd": os.getcwd(),
            "env": {k: v for k, v in os.environ.items() if k.startswith("FLOWY_")},
            "brief": brief.read_text() if brief.exists() else None}))
    elif op == "ignore-term":
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
    elif op == "grandchild":  # inherits the ignored TERM
        child = subprocess.Popen([sys.executable, "-c", "import time\nwhile True: time.sleep(1)"])
        put(args[0], str(child.pid))
    elif op == "result":
        put(result, args[0])
    elif op == "symlink":
        os.symlink(args[0], result)
    elif op == "fifo":
        os.mkfifo(result)
    elif op == "dir":
        os.mkdir(result)
    elif op == "append":
        with open(args[0], "a") as f:
            f.write("run\n")
    elif op == "touch":
        put(args[0], "x")
    elif op == "wait":
        wait(args[0])
    elif op == "wait-accepted":
        wait(result.parent / "accepted.json")
    elif op == "hang":
        end = time.monotonic() + 50
        while time.monotonic() < end:
            time.sleep(0.05)
    elif op == "readonly-folder":  # nothing can be written there any more, `exit` included
        os.chmod(result.parent, 0o500)
    elif op == "exit":
        sys.exit(args[0])
'''

# fake provider CLI (claude, codex, agy): records its call and writes $FAKE_RESULT
CLI = r'''#!/usr/bin/env python3
import json, os, sys
argv = sys.argv[1:]
# claude reads a prompt that starts with "-" as an option
if sys.argv[0].endswith("claude") and "-p" in argv and argv[argv.index("-p") + 1].startswith("-"):
    print("error: unknown option", file=sys.stderr)
    sys.exit(1)
if "exec" in argv and "-a" in argv[argv.index("exec"):]:
    print("unexpected argument '-a'", file=sys.stderr)
    sys.exit(2)
call = {"argv": argv, "stdin": sys.stdin.read() if "-" in argv else "", "tty": sys.stdin.isatty(),
        "pgid": os.getpgrp(), "env": {k: v for k, v in os.environ.items() if k.startswith("FLOWY_")}}
with open(os.path.abspath(sys.argv[0]) + ".calls", "a") as f:
    f.write(json.dumps(call) + "\n")
result = os.environ.get("FLOWY_RESULT")
if result:
    with open(result + ".tmp", "w") as f:
        f.write(os.environ["FAKE_RESULT"])
    os.replace(result + ".tmp", result)
'''


def result(type_, data=None):
    return json.dumps({"type": type_, "data": {} if data is None else data})


def alive_group(pgid):
    try:
        os.killpg(pgid, 0)
    except (ProcessLookupError, PermissionError):  # PermissionError: macOS, only a zombie is left
        return False
    return True


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


@contextlib.contextmanager
def state_lock(fdir):
    with open(fdir / ".state.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def load_action():
    """bin/flowy-action as a module; it has no .py suffix."""
    loader = importlib.machinery.SourceFileLoader("flowy_action_cli", ACTION)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    loader.exec_module(module)
    return module


class ActionTest(EventCase):
    task = flow_state.FlowStateTest.task
    flow = flow_state.FlowStateTest.flow
    open_actions = flow_state.FlowStateTest.open_actions
    action = flow_state.FlowStateTest.action
    start = flow_state.FlowStateTest.start
    make = flow_state.FlowStateTest.make
    decide = flow_state.FlowStateTest.decide
    step = flow_state.FlowStateTest.step
    to_checks = flow_state.FlowStateTest.to_checks
    to_gate = flow_state.FlowStateTest.to_gate
    to_reviews = flow_state.FlowStateTest.to_reviews
    logged = flow_state.FlowStateTest.logged
    action_events = flow_state.FlowStateTest.action_events

    def setUp(self):
        super().setUp()
        self.dir = self.dir.resolve()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name).resolve()
        self.env = {k: v for k, v in self.env.items() if not k.startswith(("FLOWY_", "AGTERM"))}
        self.env.update(FLOWY_NOTIFY="off", FLOWY_STATE_LOCK_TIMEOUT="30")
        self.patch_state(github_repo=REPO_NAME)
        self.agent = write(self.tmp, "agent.py", AGENT)
        self.count = 0
        self.pgids = set()
        self.addCleanup(self.kill_leftovers)

    # helpers

    def kill_leftovers(self):
        for record in self.tmp.glob("record-*.json"):
            self.pgids.add(json.loads(record.read_text())["pgid"])
        for pgid in self.pgids - {os.getpgrp()}:
            if alive_group(pgid):
                os.killpg(pgid, signal.SIGKILL)

    def new_task(self, n):
        """A task with a started flow; returns the id of its `branch` action."""
        if n not in self.state()["tasks"]:
            self.patch_task(n, stage="implementation", branch=BRANCH, attempt=1)
        self.start(n)
        return self.action("branch", n)

    def rewrite(self, change):
        """Change state.json as flowy-state does: under the lock, with a rename."""
        with state_lock(self.dir):
            st = self.state()
            change(st["tasks"])
            write_state(self.dir, st)

    def adir(self, n, aid, fdir=None):
        return (fdir or self.dir) / "tasks" / n / ".run" / "actions" / aid

    def path(self, name):
        return self.tmp / name

    def argv(self, *steps):
        return [sys.executable, str(self.agent), json.dumps(steps, default=str)]

    def spec(self, fields):
        self.count += 1
        base = {"cwd": self.repo, "role": "tests", "name": "implementer"}
        return write(self.tmp, f"spec-{self.count}.json", json.dumps(base | fields))

    def launch(self, n, aid, fields, fdir=None, env=None):
        """Start `run` in its own session; returns the Popen."""
        p = subprocess.Popen([ACTION, "run", str(fdir or self.dir), n, aid, "--spec", str(self.spec(fields))],
                             cwd=self.repo, env=self.env | (env or {}), stdin=subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, start_new_session=True)

        def stop():
            if p.poll() is None:
                p.kill()
            p.communicate()
        self.addCleanup(stop)
        return p

    def finish(self, p, code=0, timeout=40):
        """Wait for a launcher; returns its stdout lines."""
        try:
            out, err = p.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.fail(f"launcher still running after {timeout} s")
        self.assertEqual(p.returncode, code, f"stdout: {out}\nstderr: {err}")
        return out.splitlines()

    def wait_for(self, check, what, proc=None):
        end = time.monotonic() + WAIT
        while time.monotonic() < end:
            if check():
                return
            if proc is not None and proc.poll() is not None and not check():
                out, err = proc.communicate()
                self.fail(f"launcher ended ({proc.returncode}) before {what}: {out} {err}")
            time.sleep(0.01)
        self.fail(f"timed out waiting for {what}")

    def record(self, name, proc=None):
        path = self.path(f"record-{name}.json")
        self.wait_for(path.exists, f"agent {name} to start", proc)
        record = json.loads(path.read_text())
        self.pgids.add(record["pgid"])
        return record

    def rec(self, name):
        return ["record", self.path(f"record-{name}.json")]

    def events_of(self, n, aid=None):
        return [e for e in self.action_events()
                if e["task"] == n and e["action"] != "claim-next" and (aid is None or e["action"] == aid)]

    def event_of(self, n, aid):
        events = self.events_of(n, aid)
        self.assertEqual(len(events), 1, events)
        return events[0]

    def assert_recorded(self, lines, n, aid, type_, data=None):
        e = self.event_of(n, aid)
        self.assertEqual(lines, [f"RECORDED {e['id']} {type_}"])
        self.assertEqual(e["type"], type_)
        self.assertEqual(e["id"], flowy_events.action_event_id(n, e["attempt"], aid))
        self.assertEqual(e["producer"]["role"], "launcher")
        self.assertTrue(e["producer"]["session"].endswith(f"-{aid}"), e["producer"])
        if data is not None:
            self.assertEqual(e["data"], data)
        return e

    def assert_gone(self, pgid):
        self.wait_for(lambda: not alive_group(pgid), f"process group {pgid} to end")

    # tests

    def test_one_claim(self):
        aid = self.new_task("1")
        ran, release = self.path("ran"), self.path("release")
        fields = {"argv": self.argv(["append", ran], self.rec("a"), ["wait", release],
                                    ["result", result("branch-ready")])}
        both = [self.launch("1", aid, fields), self.launch("1", aid, fields)]
        self.wait_for(lambda: any(p.poll() is not None for p in both), "one launcher to give up")
        loser = next(p for p in both if p.poll() is not None)
        winner = next(p for p in both if p is not loser)
        self.assertEqual(self.finish(loser), ["ALREADY-CLAIMED"])
        self.record("a", winner)
        release.write_text("x")
        self.assert_recorded(self.finish(winner), "1", aid, "branch-ready", {})
        self.assertEqual(ran.read_text(), "run\n")
        self.assertEqual(len(self.events_of("1")), 1)

    def test_not_open(self):
        aid = self.new_task("1")
        closed = self.new_task("2")
        self.patch_task("2", stage="closed")
        fields = {"argv": self.argv(["append", self.path("ran")])}
        for name, n, action in (("unknown action", "1", "nosuch"), ("path", "1", "../x"),
                                ("closed task", "2", closed)):
            with self.subTest(name):
                self.assertEqual(self.finish(self.launch(n, action, fields)), ["NOT-OPEN"])
        with self.subTest("unknown task"):
            self.finish(self.launch("9", aid, fields), code=2)
        for n in ("1", "2", "9"):
            self.assertFalse((self.dir / "tasks" / n / ".run" / "actions").exists(), n)
        self.assertFalse((self.dir / "tasks" / "9").exists())
        self.assertFalse((self.dir / "tasks" / "1" / ".run" / "x").exists())
        self.assertFalse(self.path("ran").exists())

    def openai_server(self, answer):
        requests = []

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
                body = json.dumps({"output_text": answer, "usage": {}}).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        env = {"FLOWY_OPENAI_URL": f"http://127.0.0.1:{server.server_address[1]}/v1/responses",
               "OPENAI_API_KEY": "test-key", "FLOWY_BASE": "main", "no_proxy": "127.0.0.1",
               "NO_PROXY": "127.0.0.1"}
        return env, requests

    def cli(self, name):
        return write_exec(self.tmp / f"fake-{name}", CLI)

    def calls(self, path):
        log = pathlib.Path(f"{path}.calls")
        calls = [json.loads(line) for line in log.read_text().splitlines()]
        self.pgids.update(c["pgid"] for c in calls)
        return calls

    def brief_fields(self, text, **extra):
        brief = write(self.tmp, f"brief-{self.count}-{len(extra)}.md", text)
        return {"model": "test-model", "effort": "low", "brief": str(brief)} | extra

    def check_brief(self, brief, n, aid):
        self.assertIn("Do the BRANCH job.", brief)
        self.assertIn(f"OUTPUT: {self.adir(n, aid) / 'result.json'}", brief)
        for type_ in flowy_flow.RESULTS["branch"]:
            self.assertIn(type_, brief)
        self.assertIn("text", brief)

    def test_providers(self):
        names = ("claude", "codex", "agy", "openai", "argv")
        aids = {name: self.new_task(str(i)) for i, name in enumerate(names, 1)}
        env, requests = self.openai_server(result("branch-ready", {"note": "openai"}))
        clis = {name: self.cli(name) for name in ("claude", "codex", "agy")}
        env.update({f"FLOWY_{name.upper()}_BIN": str(path) for name, path in clis.items()})
        running = {}
        for i, name in enumerate(names, 1):
            if name == "argv":
                fields = {"argv": self.argv(self.rec("argv"), ["result", result("branch-ready", {"note": name})])}
            else:
                fields = self.brief_fields("Do the BRANCH job.\n", provider=name)
            running[name] = self.launch(str(i), aids[name], fields,
                                        env=env | {"FAKE_RESULT": result("branch-ready", {"note": name})})
        for i, name in enumerate(names, 1):
            with self.subTest(name):
                n, aid = str(i), aids[name]
                lines = self.finish(running[name])
                self.assert_recorded(lines, n, aid, "branch-ready", {"note": name})
                folder = self.adir(n, aid)
                self.assertEqual(folder.stat().st_mode & 0o777, 0o700)
                brief = (folder / "brief.md").read_text()
                if name == "argv":
                    record = self.record("argv")
                    self.assertFalse(record["tty"])
                    self.assertEqual(record["env"]["FLOWY_RESULT"], str(folder / "result.json"))
                    for type_ in flowy_flow.RESULTS["branch"]:
                        self.assertIn(type_, record["brief"])
                    self.assertIn(str(folder / "result.json"), record["brief"])
                    continue
                self.check_brief(brief, n, aid)
                if name == "openai":
                    self.assertEqual(len(requests), 1)
                    self.assertIn(brief.rstrip("\n"), requests[0]["input"])
                    continue
                [call] = self.calls(clis[name])
                self.assertFalse(call["tty"])
                sent = call["stdin"] if name == "codex" else call["argv"][call["argv"].index("-p") + 1]
                self.assertEqual(sent.rstrip("\n"), brief.rstrip("\n"))
                if name == "claude":
                    self.assertIn(f"Write(/{folder / 'result.json'})", call["argv"])

        with self.subTest("lean flags by action kind"):
            action = load_action()
            for provider in ("claude", "codex", "agy"):
                for kind in ("tests", "decider"):
                    folder = self.tmp / f"held-{provider}-{kind}"
                    folder.mkdir()
                    held = {"folder": folder, "action": {"id": "x", "kind": kind}, "attempt": 1, "spawn": "s"}
                    spec = {"provider": provider, "model": "m", "effort": "low", "cwd": str(self.repo), "brief_text": "",
                            "allow": ["Bash(git status*)"] if provider == "claude" else []}
                    action.launch_line(held, spec, dict(os.environ, FLOWY_TASK_DIR=str(folder)), True)
                    text = (folder / "launch.sh").read_text()
                    with self.subTest(provider=provider, kind=kind):
                        if provider != "claude":
                            for flag in LEAN_FLAGS:
                                self.assertNotIn(flag, text)
                            continue
                        argv = [l for l in text.splitlines() if l.startswith("exec ")]
                        argv = shlex.split(argv[0])
                        self.assertIn("--strict-mcp-config", argv)
                        self.assertEqual(argv[argv.index("--mcp-config") + 1], '{"mcpServers":{}}')
                        self.assertIn("--disable-slash-commands", argv)
                        self.assertEqual(argv[argv.index("--tools") + 1],
                                         ",".join(flowy_claude_tools.TABLE[f"action:{kind}"]))
                        self.assertIn("Write", argv[argv.index("--tools") + 1].split(","))
                        self.assertIn(f"Write(/{folder / 'result.json'})", argv)
                        self.assertNotIn("--bare", argv)
        with self.subTest("a kind without a table entry keeps today's flags"):
            folder = self.tmp / "held-branch"
            folder.mkdir()
            held = {"folder": folder, "action": {"id": "x", "kind": "branch"}, "attempt": 1, "spawn": "s"}
            spec = {"provider": "claude", "model": "m", "effort": "low", "cwd": str(self.repo), "brief_text": "", "allow": []}
            action.launch_line(held, spec, dict(os.environ), True)
            for flag in LEAN_FLAGS + ("--max-budget-usd",):
                self.assertNotIn(flag, (folder / "launch.sh").read_text())

    def test_cache_5m_by_kind(self):
        action = load_action()
        cached = ("decider", "tests", "review", "verify")
        with mock.patch.dict(os.environ):
            os.environ.pop("FORCE_PROMPT_CACHING_5M", None)
            envs = {}
            for kind in cached + ("implement", "fix"):
                folder = self.tmp / f"held-{kind}"
                folder.mkdir()
                held = {"folder": folder, "action": {"id": "x", "kind": kind}, "attempt": 1, "spawn": "s"}
                spec = {"provider": "claude", "model": "m", "effort": "low", "cwd": str(self.repo), "brief_text": "job",
                        "allow": []}
                envs[kind] = action.prepare(self.dir, "1", held, spec)
        for kind, env in envs.items():
            with self.subTest(kind):
                if kind in cached:
                    self.assertEqual(env.get("FORCE_PROMPT_CACHING_5M"), "1")
                else:
                    self.assertNotIn("FORCE_PROMPT_CACHING_5M", env)
        with self.subTest("agterm forwards it"):
            for kind in ("tests", "implement"):
                held = {"folder": self.tmp / f"held-{kind}", "action": {"id": "x", "kind": kind}, "attempt": 1, "spawn": "s"}
                seen = {}

                def command(variables, wrapper):
                    seen.update(variables)
                    return "true"

                spec = {"provider": "claude", "model": "m", "effort": "low", "cwd": str(self.repo), "brief_text": "",
                        "allow": [], "agterm": True}
                with mock.patch.object(action, "task_session", return_value=""), \
                        mock.patch.object(action, "sessions", return_value={}), \
                        mock.patch.object(action, "write_session"), \
                        mock.patch.object(action, "session_command", side_effect=command), \
                        mock.patch.object(action, "session_new", return_value="S-1"), \
                        mock.patch.object(action.flowy_schedule_inputs, "companion_layout", return_value="standard"):
                    action.start_session(self.dir, "1", held, spec, ["true"], envs[kind])
                self.assertEqual("FORCE_PROMPT_CACHING_5M" in seen, kind == "tests", (kind, sorted(seen)))
                if kind == "tests":
                    self.assertEqual(seen["FORCE_PROMPT_CACHING_5M"], "1")

    def test_budget_capped_output_never_blocks_on_a_fifo(self):
        action = load_action()
        folder = self.tmp / "fifo-action"
        folder.mkdir()
        os.mkfifo(folder / "output.log")
        self.assertFalse(action.budget_capped_output(folder))  # no writer: a blocking open would hang here
        (folder / "output.log").unlink()
        (folder / "output.log").write_text(f"x\nError: {CAP['marker']}\n")
        self.assertTrue(action.budget_capped_output(folder))

    def test_budget_cap_ending(self):
        aid = self.new_task("1")
        self.adir("1", aid).mkdir(parents=True, exist_ok=True)
        (self.adir("1", aid) / "budget-cap").write_text("0.0001\n")  # as launch_line leaves it when it applied a cap
        fake = write_exec(self.tmp / "fake-cap", f'#!/bin/sh\necho "Error: {CAP["marker"]} (0.0001)"\nexit {CAP["exit"]}\n')
        p = self.launch("1", aid, self.brief_fields("Do the BRANCH job.\n", provider="claude"),
                        env={"FLOWY_CLAUDE_BIN": str(fake)})
        e = self.assert_recorded(self.finish(p), "1", aid, "agent-exited")
        self.assertEqual(e["data"]["code"], CAP["exit"])
        self.assertIs(e["data"].get("budget_cap"), True)
        log = (self.dir / "tasks" / "1" / ".run" / "tick.log").read_text()
        self.assertIn("budget cap reached", log)
        with self.subTest("an ordinary failure is not a cap ending"):
            aid = self.new_task("2")
            plain = write_exec(self.tmp / "fake-fail", '#!/bin/sh\necho "boom"\nexit 3\n')
            p = self.launch("2", aid, self.brief_fields("Do the BRANCH job.\n", provider="claude"),
                            env={"FLOWY_CLAUDE_BIN": str(plain)})
            e = self.assert_recorded(self.finish(p), "2", aid, "agent-exited")
            self.assertNotIn("budget_cap", e["data"])
        with self.subTest("the cap text without an applied cap is a plain agent-exited"):
            aid = self.new_task("3")
            p = self.launch("3", aid, self.brief_fields("Do the BRANCH job.\n", provider="claude"),
                            env={"FLOWY_CLAUDE_BIN": str(fake)})
            e = self.assert_recorded(self.finish(p), "3", aid, "agent-exited")
            self.assertNotIn("budget_cap", e["data"])

    def test_headless_lines(self):
        brief = write(self.tmp, "work/brief.md", "do it\n")
        task = self.path("task-folder")

        def line(provider, **env):
            clean = {k: v for k, v in self.env.items() if not k.startswith("FLOWY_")}
            r = subprocess.run([str(ROOT / "adapters" / "agents" / provider), str(brief), "m1", "low"],
                               env=clean | env, capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout.rstrip("\n")

        self.assertEqual(line("codex"), "exec codex -s danger-full-access -a never -m m1 "
                         f'-c model_reasoning_effort=low "$(cat {brief})"')
        self.assertEqual(line("agy"), f"exec agy --sandbox --add-dir {brief.parent}/.. --model m1 --effort low "
                         f'--prompt-interactive "$(cat {brief})"')

        headless = {"FLOWY_HEADLESS": "1", "FLOWY_TASK_DIR": str(task)}
        codex = line("codex", **headless)
        self.assertTrue(codex.startswith("exec codex -s danger-full-access -a never exec "), codex)
        self.assertTrue(codex.endswith(f" - < {brief}"), codex)
        self.assertIn(" -m m1", codex)
        self.assertIn(" -c model_reasoning_effort=low", codex)
        agy = line("agy", **headless)
        self.assertIn(" --sandbox --mode auto --no-server ", agy)
        self.assertIn(f"--add-dir {task} ", agy)
        self.assertIn(f' -p "$(cat {brief})"', agy)
        self.assertNotIn("--prompt-interactive", agy)
        self.assertIn(" --model m1", agy)

        fake = self.cli("codex")
        run = line("codex", FLOWY_CODEX_BIN=str(fake), **headless)
        r = subprocess.run(["bash", "-c", run], env=self.env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls_stdin(fake), "do it\n")

    def calls_stdin(self, path):
        return json.loads(pathlib.Path(f"{path}.calls").read_text().splitlines()[0])["stdin"]

    def test_hostile_brief(self):
        claude, openai = self.new_task("1"), self.new_task("2")
        odd = self.tmp / "it's a dir" / "feat"
        shutil.copytree(self.dir, odd)
        write_state(odd, read_state(self.dir), home=self.env["HOME"])  # the copy is a feature of this device
        self.dir = odd
        marker = self.path("X")
        text = (f"Do the BRANCH job. $(touch {marker}) `touch {marker}` $(touch X) \"double\" 'single' "
                "\\ $HOME ${PATH}\n")
        env, requests = self.openai_server(result("branch-ready"))
        fake = self.cli("claude")
        env.update(FLOWY_CLAUDE_BIN=str(fake), FAKE_RESULT=result("branch-ready"))
        first = self.launch("1", claude, self.brief_fields(text, provider="claude"), env=env)
        second = self.launch("2", openai, self.brief_fields(text, provider="openai"), env=env)
        self.assert_recorded(self.finish(first), "1", claude, "branch-ready")
        self.assert_recorded(self.finish(second), "2", openai, "branch-ready")
        [call] = self.calls(fake)
        sent = call["argv"][call["argv"].index("-p") + 1]
        self.assertTrue(sent.startswith(text.rstrip("\n")), sent)
        self.assertIn(text.rstrip("\n"), requests[0]["input"])
        self.assertFalse(marker.exists())
        self.assertFalse((pathlib.Path(self.repo) / "X").exists())
        self.assertTrue((self.adir("2", openai) / "result.json").is_file())

    def test_brief_starting_with_dash(self):
        cases = {"dash": "- Do this one.\n", "front matter": "---\na: b\n---\nDo it.\n", "empty": "", "blank": "\n\n"}
        fake = self.cli("claude")
        env = {"FLOWY_CLAUDE_BIN": str(fake), "FAKE_RESULT": result("branch-ready")}
        running = {}
        for i, (name, text) in enumerate(cases.items(), 1):
            aid = self.new_task(str(i))
            fields = self.brief_fields(text, provider="claude", **{f"k{i}": None})
            del fields[f"k{i}"]  # the key only names the brief file apart
            running[name] = (str(i), aid, self.launch(str(i), aid, fields, env=env))
        for name, (n, aid, p) in running.items():
            with self.subTest(name):
                self.assert_recorded(self.finish(p), n, aid, "branch-ready")
                brief = (self.adir(n, aid) / "brief.md").read_text()
                self.assertIn(cases[name].strip(), brief)

    def test_footer_states_the_contract(self):
        footer = load_action().footer
        kinds = {t: kind for kind, types in flowy_flow.RESULTS.items() for t in types}
        for type_, words in (("review-done", ("findings", "id", "severity", "minor", "major", "critical")),
                             ("verified", ("verdicts", "id", "verdict", "CONFIRMED", "REFUTED", "UNSETTLED")),
                             ("decided", ("decision", "ask", "plan", "allow", "refuse", "valid", "invalid",
                                          "fail", "answer", "reason"))):
            with self.subTest(type_):
                text = footer(kinds[type_], "/r")
                line = next(x for x in text.splitlines() if x.startswith(f"- {type_}:"))
                for word in words:
                    self.assertRegex(line, rf"\b{word}\b")
                self.assertIn("2000", text)
        [line] = [x for x in footer(kinds["decided"], "/r").splitlines() if x.startswith("- decided:")]
        self.assertIn("data also needs the key answer", line)
        self.assertIn("data also needs the key reason", line)

    def test_only_a_content_refusal_replaces_the_result(self):
        action = load_action()
        aid = self.new_task("1")
        held = {"folder": self.tmp, "action": {"id": aid, "kind": "branch"}, "attempt": 1, "spawn": "s"}
        failures = {"short write": (1, "flowy-state: event: event: partly written; free disk space"),
                    "traceback": (1, "Traceback (most recent call last):\nOSError: [Errno 28] No space left"),
                    "signal": (-9, "")}
        refusal = (1, "flowy-state: event: data.note: over 2000 characters; shorten it")
        for name, (code, err) in (failures | {"refusal": refusal}).items():
            with self.subTest(name), mock.patch.object(action, "is_open", return_value=True), \
                    mock.patch.object(action, "state_event",
                                      return_value=subprocess.CompletedProcess([], code, "", err)) as sent, \
                    contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(action.record(self.dir, "1", held, "branch-ready", {}), 1)
                types = [c.args[-1]["type"] for c in sent.call_args_list]
                self.assertEqual(types, ["branch-ready"] + (["agent-exited"] if name == "refusal" else []))
                write(self.tmp, "result.json", result("branch-ready"))
                poll = action.Result(self.dir, "1", held)
                poll.poll()
                self.assertIsNone(poll.accepted)
                self.assertEqual(poll.pending is None, name == "refusal")

    def test_lost_exit_write(self):
        aid = self.new_task("1")
        self.rewrite(lambda t: t["1"]["flow"]["open"][0].update(timeout=20))
        folder = self.adir("1", aid)
        self.addCleanup(lambda: folder.exists() and folder.chmod(0o700))
        p = self.launch("1", aid, {"argv": self.argv(["readonly-folder"], ["exit", 3])})
        self.assert_recorded(self.finish(p), "1", aid, "agent-exited", {"code": -1})

    def test_spec_refusals(self):
        aid = self.new_task("1")
        argv = self.argv(["result", result("branch-ready")])
        clean = str(write(self.tmp, "clean.md", "Do it.\n"))
        output = str(write(self.tmp, "output.md", "Do it.\nOUTPUT: /tmp/x\n"))
        provider = {"provider": "claude", "model": "m", "effort": "low"}
        cases = {
            "brief with OUTPUT": provider | {"brief": output},
            "argv and provider": provider | {"brief": clean, "argv": argv},
            "neither": {},
            "unknown key": {"argv": argv, "extra": 1},
            "source not a string": {"argv": argv, "source": 3},
            "grace too long": {"argv": argv, "grace": 601},
            "negative grace": {"argv": argv, "grace": -1},
            "argv not a list": {"argv": "true"},
            "claude without a model": {"provider": "claude", "brief": clean},
            "openai without a model": {"provider": "openai", "model": "", "brief": clean},
        }
        env = {"FLOWY_CLAUDE_BIN": str(self.cli("claude")), "FAKE_RESULT": result("branch-ready")}
        for name, fields in cases.items():
            with self.subTest(name):
                self.finish(self.launch("1", aid, fields, env=env), code=2)
                self.assertFalse((self.adir("1", aid) / "claim.json").exists())
        with self.subTest("spec below .run/actions"):
            inside = write(self.dir, "tasks/1/.run/actions/other/spec.json",
                           json.dumps({"argv": argv, "cwd": self.repo}))
            r = subprocess.run([ACTION, "run", str(self.dir), "1", aid, "--spec", str(inside)],
                               cwd=self.repo, env=self.env, capture_output=True, text=True, timeout=30)
            self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
            self.assertFalse((self.adir("1", aid) / "claim.json").exists())
        self.assertEqual(self.events_of("1"), [])
        # the same action still runs with a good spec, at the largest grace
        lines = self.finish(self.launch("1", aid, {"argv": argv, "grace": 600, "source": "review"}))
        self.assert_recorded(lines, "1", aid, "branch-ready")

    def test_end_conditions(self):
        aids = {c: self.new_task(str(i)) for i, c in enumerate("abcdefghi", 1)}
        tasks = {c: str(i) for i, c in enumerate("abcdefghi", 1)}

        def limit(case, seconds):
            self.rewrite(lambda t: t[tasks[case]]["flow"]["open"][0].update(timeout=seconds))

        limit("d", 3)
        limit("h", 3)

        def res(note):
            return ["result", result("branch-ready", {"note": note})]

        specs = {
            "a": {"argv": self.argv(self.rec("a"), res("a"))},
            "b": {"argv": self.argv(self.rec("b"), res("b"), ["hang"]), "grace": 0},
            "c": {"argv": self.argv(self.rec("c"), ["exit", 3])},
            "d": {"argv": self.argv(self.rec("d"), ["hang"])},
            "e": {"argv": self.argv(self.rec("e"), res("e"), ["exit", 0]), "grace": 30},
            "f": {"argv": self.argv(self.rec("f"), res("first"), ["wait-accepted"], res("second")),
                  "grace": 30},
            "g": {"argv": self.argv(self.rec("g"), res("g"), ["hang"]), "grace": 60},
            "h": {"argv": self.argv(self.rec("h"), res("h"), ["hang"]), "grace": 60},
            "i": {"argv": self.argv(self.rec("i"), ["hang"])},
        }
        began = time.monotonic()
        running = {c: self.launch(tasks[c], aids[c], spec) for c, spec in specs.items()}
        records = {c: self.record(c, running[c]) for c in specs if c != "d"}

        accepted = self.adir(tasks["g"], aids["g"]) / "accepted.json"
        self.wait_for(accepted.exists, "the result of g to be accepted", running["g"])
        self.rewrite(lambda t: t[tasks["g"]]["flow"].update(open=[]))

        proc = self.adir(tasks["i"], aids["i"]) / "proc.json"
        self.wait_for(proc.exists, "the wrapper record of i", running["i"])
        wrapper = json.loads(proc.read_text())["pid"]
        self.assertEqual(wrapper, records["i"]["pgid"])
        self.assertNotEqual(wrapper, records["i"]["pid"])
        os.kill(wrapper, signal.SIGKILL)

        lines = {c: self.finish(p) for c, p in running.items()}
        self.assertLess(time.monotonic() - began, 25)  # no case waits for the 30 s limit or a long grace
        for case, note in (("a", "a"), ("b", "b"), ("e", "e"), ("f", "first"), ("h", "h")):
            with self.subTest(case):
                self.assert_recorded(lines[case], tasks[case], aids[case], "branch-ready", {"note": note})
        with self.subTest("c"):
            self.assert_recorded(lines["c"], tasks["c"], aids["c"], "agent-exited", {"code": 3})
        with self.subTest("d"):
            e = self.assert_recorded(lines["d"], tasks["d"], aids["d"], "agent-exited")
            # the wrapper outlives the TERM to its group, so the exit code of the agent is known
            self.assertEqual(e["data"], {"code": -15, "timeout": True})
        with self.subTest("g"):
            self.assertEqual(lines["g"], ["STOPPED"])
            self.assertEqual(self.events_of(tasks["g"]), [])
        with self.subTest("i"):
            self.assert_recorded(lines["i"], tasks["i"], aids["i"], "agent-exited", {"code": -1})
        for case in specs:
            with self.subTest(case=case, check="group"):
                if self.path(f"record-{case}.json").exists():
                    self.assert_gone(self.record(case)["pgid"])

    def test_wrapper_survives_term(self):
        aid = self.new_task("1")
        child = self.path("grandchild")
        began = time.monotonic()
        p = self.launch("1", aid, {"argv": self.argv(["ignore-term"], ["grandchild", child], self.rec("a"),
                                                     ["result", result("branch-ready")], ["hang"]),
                                   "grace": 0})
        record = self.record("a", p)
        grandchild = int(child.read_text())
        lines = self.finish(p)
        self.assertGreaterEqual(time.monotonic() - began, 4)  # TERM first, KILL 5 seconds later
        self.assert_recorded(lines, "1", aid, "branch-ready", {})
        self.assert_gone(record["pgid"])
        self.wait_for(lambda: not alive(record["pid"]) and not alive(grandchild), "agent and grandchild to die")

    def test_invalid_results(self):
        fenced = f"```json\n{result('branch-ready', {'note': 'fence'})}\n```\n"
        cases = {
            "not JSON": "nonsense",
            "type of another kind": result("tests-written"),
            "agent-exited by the agent": result("agent-exited", {"code": 99}),
            "newline in text": result("blocked", {"text": "a\nb"}),
            "over 16 KiB": result("branch-ready") + " " * 17000,  # size is all that is wrong
            "other key": json.dumps({"type": "branch-ready", "data": {}, "id": "mine"}),
            "fence": fenced,
        }
        rule = {"not JSON": "not JSON", "type of another kind": "type", "agent-exited by the agent": "type",
                "newline in text": "data.text", "over 16 KiB": "16384", "other key": "only the keys type and data"}
        running = {}
        for i, (name, text) in enumerate(cases.items(), 1):
            aid = self.new_task(str(i))
            steps = [["result", text]] + ([] if name == "fence" else [["exit", 4]])
            running[name] = (str(i), aid, self.launch(str(i), aid, {"argv": self.argv(*steps)}))
        for name, (n, aid, p) in running.items():
            with self.subTest(name):
                lines = self.finish(p)
                if name == "fence":
                    self.assert_recorded(lines, n, aid, "branch-ready", {"note": "fence"})
                else:
                    e = self.assert_recorded(lines, n, aid, "agent-exited")
                    self.assertEqual(set(e["data"]), {"code", "rejected"})
                    self.assertEqual(e["data"]["code"], 4)
                    self.assertIn(rule[name], e["data"]["rejected"])
                    self.assertNotIn("\n", e["data"]["rejected"])

    def test_result_file_kinds(self):
        valid = write(self.tmp, "valid.json", result("branch-ready"))
        steps = {"symlink": ["symlink", valid], "fifo": ["fifo"], "directory": ["dir"]}
        running = {}
        for i, (name, step) in enumerate(steps.items(), 1):
            aid = self.new_task(str(i))
            running[name] = (str(i), aid, self.launch(str(i), aid, {"argv": self.argv(step)}))
        for name, (n, aid, p) in running.items():
            with self.subTest(name):
                e = self.assert_recorded(self.finish(p, timeout=20), n, aid, "agent-exited")
                self.assertEqual(e["data"]["code"], 0)
                self.assertIn("not a regular file", e["data"].get("rejected", ""))
                self.assertFalse((self.adir(n, aid) / "accepted.json").exists())

    def refusals(self, n):
        """The `result refused: ` lines of the tick.log of task n."""
        log = self.dir / "tasks" / n / ".run" / "tick.log"
        text = log.read_text() if log.exists() else ""
        return [line for line in text.splitlines() if "result refused: " in line]

    def test_refused_result_is_reported(self):
        token = "ghp_" + "a1" * 18
        grace = 1
        valid = result("branch-ready", {"note": "late"})
        cases = {
            "a": ["nonsense"],
            "b": [result("tests-written")],
            "d": [result("blocked", {"text": f"use {token}"})],
        }
        for case, (text,) in cases.items():
            with self.subTest(case):
                n = {"a": "1", "b": "2", "d": "3"}[case]
                aid = self.new_task(n)
                self.rewrite(lambda t: t[n]["flow"]["open"][0].update(timeout=600))
                go = self.path(f"go-{case}")
                steps = [self.rec(case), ["result", text]]
                if case == "b":  # the same content again, a new file version
                    steps += [["wait", go], ["result", text]]
                p = self.launch(n, aid, {"argv": self.argv(*steps, ["hang"]), "grace": grace})
                self.record(case, p)
                if case == "b":
                    self.wait_for(lambda: len(self.refusals(n)) == 1, "the first refusal in tick.log", p)
                    go.write_text("x")
                began = time.monotonic()
                lines = self.finish(p, timeout=grace + 15)
                self.assertLess(time.monotonic() - began, grace + 5)  # not the 600 s limit
                e = self.assert_recorded(lines, n, aid, "agent-exited")
                self.assertEqual(set(e["data"]), {"code", "rejected"})
                self.assertTrue(e["data"]["rejected"])
                self.assertNotIn(token, e["data"]["rejected"])
                self.assertEqual(len(self.refusals(n)), 1, self.refusals(n))
                self.assertNotIn(token, "\n".join(self.refusals(n)))
        with self.subTest("c"):
            aid = self.new_task("4")
            self.rewrite(lambda t: t["4"]["flow"]["open"][0].update(timeout=600))
            p = self.launch("4", aid, {"argv": self.argv(["result", "nonsense"], ["result", valid], ["hang"]),
                                       "grace": grace})
            self.assert_recorded(self.finish(p, timeout=grace + 15), "4", aid, "branch-ready", {"note": "late"})
            self.assertNotIn("rejected", self.event_of("4", aid)["data"])
        with self.subTest("e"):
            aid = self.new_task("5")
            self.rewrite(lambda t: t["5"]["flow"]["open"][0].update(timeout=600))
            go = self.path("go-e")
            p = self.launch("5", aid, {"argv": self.argv(self.rec("e"), ["wait", go], ["result", valid], ["hang"]),
                                       "grace": grace}, env={"FLOWY_STATE_LOCK_TIMEOUT": "1"})
            self.record("e", p)
            with state_lock(self.dir):
                go.write_text("x")
                release = time.monotonic() + 2
                self.wait_for(lambda: time.monotonic() >= release, "the hold of the state lock")
            self.assert_recorded(self.finish(p, timeout=grace + 20), "5", aid, "branch-ready", {"note": "late"})
            self.assertEqual(self.refusals("5"), [])
        with self.subTest("f"):
            action = load_action()
            aid = self.new_task("6")
            (self.dir / "tasks" / "6" / ".run").mkdir(parents=True, exist_ok=True)
            held = {"folder": self.tmp, "action": {"id": aid, "kind": "branch"}, "attempt": 1, "spawn": "s"}
            refusal = subprocess.CompletedProcess(
                [], 1, "", "flowy-state: event: data.text: looks like a credential; remove the secret\n")
            done = subprocess.CompletedProcess([], 0, "", "")
            with mock.patch.object(action, "is_open", return_value=True), \
                    mock.patch.object(action, "state_event", side_effect=[refusal, done]) as sent, \
                    contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(action.record(self.dir, "6", held, "blocked", {"text": f"use {token}"}), 0)
            last = sent.call_args_list[-1].args[-1]
            self.assertEqual(last["type"], "agent-exited")
            self.assertTrue(last["data"]["rejected"].startswith("data.text: looks like a credential"), last["data"])
            self.assertEqual(len(self.refusals("6")), 1, self.refusals("6"))

    def test_refusal_names_no_agent_text(self):
        schema = json.loads(flowy_events.SCHEMA_PATH.read_text())
        error = "flowy-state: event: "
        table = {
            "secret key": (error + "data.zzz.secret: looks like a credential; remove the secret",
                           "data.<other>.<other>: looks like a credential", ("zzz",)),
            "long": (error + "data.text: over 2000 characters; shorten it or point to a file in refs",
                     "data.text: over 2000 characters", ()),
            "long path": (error + "data." + "q" * 5000 + ": over 2000 characters; shorten it", "data.<other>", ()),
            "newline": (error + "data.text: bad\nsecond line", "data.text", ("second line",)),
            "colon in key": (error + "data.note: the password is hunter2: control character; send one line",
                             "data.<other>: control character; send one line", ("hunter2",)),
            "event field": (error + "event: over 65536 bytes; shorten it", "event: over 65536 bytes", ()),
            "numeric key": (error + "data.4111111111111111: control character; send one line",
                            "data.<other>: control", ("4111",)),
            "indexed key": (error + "data.text[4111111111111111]: control character; send one line",
                            "data.<other>: control", ("4111",)),
            "not an event": ("Traceback (most recent call last):\nboom", "refused by flowy-state", ("boom",)),
        }
        for name, (stderr, start, absent) in table.items():
            with self.subTest(name):
                reason = flowy_actions.refusal_reason(stderr, schema)
                self.assertTrue(reason.startswith(start), reason)
                self.assertNotIn("\n", reason)
                self.assertLessEqual(len(reason), 2000)
                for text in absent:
                    self.assertNotIn(text, reason)
        self.assertNotIn("q" * 20, flowy_actions.refusal_reason(table["long path"][0], schema))
        token = "ghp_" + "a1" * 18
        files = {"unknown top key": json.dumps({"type": "blocked", "data": {"text": token}, "mine": 1}),
                 "token as key": json.dumps({"type": "blocked", "data": {}, token: 1}),
                 "not an object": json.dumps({"type": "blocked", "data": [token]}),
                 "not JSON": token}
        for name, text in files.items():
            with self.subTest(name):
                path = write(self.tmp, "r.json", text)
                value, reason = flowy_actions.parse_result(path.read_bytes())
                self.assertIsNone(value)
                self.assertTrue(reason)
                for text in (token, "mine"):
                    self.assertNotIn(text, reason)
        write(self.tmp, "ok.json", result("blocked", {"text": "x"}))
        self.assertIsNone(flowy_actions.parse_result((self.tmp / "ok.json").read_bytes())[1])
        self.assertIn("16384", flowy_actions.parse_result(None)[1])
        # a type that is not in the schema is never named
        action = load_action()
        aid = self.new_task("1")
        (self.dir / "tasks" / "1" / ".run").mkdir(parents=True, exist_ok=True)
        folder = self.tmp / "unknown-type"
        folder.mkdir()
        write(folder, "result.json", result("sk-live-xyz"))
        held = {"folder": folder, "action": {"id": aid, "kind": "branch"}, "attempt": 1, "spawn": "s"}
        poll = action.Result(self.dir, "1", held)
        poll.poll()
        self.assertIn("<other>", poll.refused or "")
        self.assertNotIn("sk-live-xyz", poll.refused or "")
        self.assertIsNone(poll.accepted)

    def test_footer_names_field_rules(self):
        footer = load_action().footer
        for kind in ("implement", "pr-fix"):
            with self.subTest(kind):
                text = footer(kind, "/r")
                [line] = [x for x in text.splitlines() if x.startswith("- question:")]
                self.assertIn('"k": <whole number, 1 or more>', line)
                self.assertIn('optional "kind" (one of question, test-change, scope)', line)
                self.assertIn('"text": <one line of text>', line)

    def test_siblings_stopped(self):
        self.to_reviews()
        first, second = (self.action("review", name=name) for name in ("a", "b"))
        go = self.path("go")
        blocked = result("blocked", {"text": "stop", "cause": "scope"})
        one = self.launch("1", first, {"argv": self.argv(self.rec("a"), ["wait", go], ["result", blocked])})
        two = self.launch("1", second, {"argv": self.argv(self.rec("b"), ["hang"])})
        self.record("a", one)
        sibling = self.record("b", two)
        go.write_text("x")
        self.assert_recorded(self.finish(one), "1", first, "blocked")
        began = time.monotonic()
        self.decide()
        self.assertEqual(self.flow()["step"], "blocked")
        self.assertEqual(self.finish(two, timeout=15), ["STOPPED"])
        self.assert_gone(sibling["pgid"])
        self.assertLess(time.monotonic() - began, 15)
        self.assertEqual(self.events_of("1", second), [])

    def test_closed_task_stops(self):
        aid = self.new_task("1")
        p = self.launch("1", aid, {"argv": self.argv(self.rec("a"), ["hang"])})
        record = self.record("a", p)
        self.rewrite(lambda t: t["1"].update(stage="closed"))
        self.assertEqual(self.finish(p, timeout=15), ["STOPPED"])
        self.assert_gone(record["pgid"])
        self.assertEqual(self.events_of("1"), [])

    def test_cost_ledger(self):
        claude, codex = self.new_task("1"), self.new_task("2")
        self.patch_task("3", stage="implementation", branch=BRANCH, attempt=1)
        self.to_reviews("3")
        reviews = [self.action("review", "3", name) for name in ("a", "b")]
        clis = {name: self.cli(name) for name in ("claude", "codex")}
        env = {f"FLOWY_{name.upper()}_BIN": str(path) for name, path in clis.items()}
        env.update(CODEX_HOME=str(self.path("codex-home")),
                   FAKE_RESULT=result("branch-ready"))
        running = [
            self.launch("1", claude, self.brief_fields("Do the BRANCH job.\n\n\n", provider="claude"), env=env),
            self.launch("2", codex, self.brief_fields("Do the BRANCH job.\n", provider="codex"), env=env)]
        running += [self.launch("3", aid, {"argv": self.argv(self.rec(f"r{i}"), ["result", result(
            "review-done", {"findings": []})]), "role": "reviewer", "name": "reviewer"})
                    for i, aid in enumerate(reviews)]
        for p in running:
            self.finish(p)

        def rows(n):
            text = (self.dir / "tasks" / n / ".run" / "sessions.jsonl").read_text()
            return [json.loads(line) for line in text.splitlines()]

        def check(row, envs, n, aid, kind, provider, name, role):
            spawn = f"{name}-{self.dir.name}-{aid}"
            self.assertEqual(row["spawn"], spawn)
            self.assertEqual((row["name"], row["step"], row["role"], row["provider"]),
                             (name, kind, role, provider))
            brief = (self.adir(n, aid) / "brief.md").read_bytes().rstrip(b"\n")
            self.assertEqual(row["brief_sha256"], hashlib.sha256(brief).hexdigest())
            self.assertEqual(row["cwd"], str(pathlib.Path(self.repo).resolve()))
            self.assertIs(type(row["started"]), int)
            self.assertEqual(envs["FLOWY_TASK_DIR"], str(self.dir / "tasks" / n))
            self.assertEqual(envs["FLOWY_STEP"], kind)
            self.assertEqual(envs["FLOWY_SPAWN"], spawn)
            self.assertEqual(envs["FLOWY_STATE_HOOK"], "off")
            self.assertEqual(envs["FLOWY_AGENT_SESSION"], "1")

        for n, aid, provider in (("1", claude, "claude"), ("2", codex, "codex")):
            with self.subTest(provider):
                [row] = rows(n)
                [call] = self.calls(clis[provider])
                check(row, call["env"], n, aid, "branch", provider, "implementer", "tests")
                self.assertEqual(row["model"], "test-model")
                if provider == "claude":
                    self.assertEqual(row["session_id"],
                                     call["argv"][call["argv"].index("--session-id") + 1])
                else:
                    self.assertEqual(row["log_root"], env["CODEX_HOME"])
        siblings = {row["spawn"]: row for row in rows("3")}
        self.assertEqual(len(siblings), 2)
        for i, aid in enumerate(reviews):
            with self.subTest(sibling=i):
                check(siblings[f"reviewer-{self.dir.name}-{aid}"], self.record(f"r{i}")["env"], "3", aid, "review", "exec",
                      "reviewer", "reviewer")

    def test_event_lock_busy(self):
        aid = self.new_task("1")
        dirs = {}
        for case in "abc":  # one lock per feature copy, so the cases run together
            dirs[case] = self.tmp / case / "feat"
            shutil.copytree(self.dir, dirs[case])
            write_state(dirs[case], read_state(self.dir), home=self.env["HOME"])  # a copy of this device
        env = {"FLOWY_STATE_LOCK_TIMEOUT": "1"}
        res = ["result", result("branch-ready", {"note": "n"})]

        def run(case, *steps, **fields):
            return self.launch("1", aid, {"argv": self.argv(self.rec(case), *steps)} | fields,
                               fdir=dirs[case], env=env)

        go = {case: self.path(f"go-{case}") for case in "abc"}
        running = {"a": run("a", res, ["wait", go["a"]], grace=60),
                   "b": run("b", ["wait", go["b"]], res, ["touch", self.path("wrote-b")], ["hang"], grace=0),
                   "c": run("c", ["wait", go["c"]], res)}
        for case in "abc":
            self.record(case, running[case])

        def log(case):
            text = (dirs[case] / "events.jsonl").read_text()
            return [e for e in map(json.loads, text.splitlines())
                    if e.get("action") == aid and e.get("type") != "decision"]

        accepted = self.adir("1", aid, dirs["a"]) / "accepted.json"
        self.wait_for(accepted.exists, "the result of a to be accepted", running["a"])
        with state_lock(dirs["a"]), state_lock(dirs["c"]):
            with state_lock(dirs["b"]):
                for path in go.values():
                    path.write_text("x")
                self.wait_for(self.path("wrote-b").exists, "the result of b", running["b"])
                # Hold b's lock past one lock timeout. The length only sets how hard the case is:
                # releasing early would still pass.
                release = time.monotonic() + 2.5
                self.wait_for(lambda: time.monotonic() >= release, "the hold of b")
                self.assertIsNone(running["b"].poll())
                self.assertFalse((self.adir("1", aid, dirs["b"]) / "accepted.json").exists())
            lines = self.finish(running["b"])
            self.finish(running["a"], code=1)
            self.finish(running["c"], code=1)
        self.assertEqual([e["type"] for e in log("b")], ["branch-ready"])
        self.assertEqual(lines, [f"RECORDED {log('b')[0]['id']} branch-ready"])
        self.assertTrue(accepted.is_file())
        self.assertEqual(log("a"), [])
        self.assertEqual(log("c"), [])
        self.assertFalse((self.adir("1", aid, dirs["c"]) / "accepted.json").exists())


if __name__ == "__main__":
    unittest.main()
