"""bin/flowy-state run in this process, for the decision tests of ADR 0025's unit suite.

`run_state` gives what the CLI gives: argv, environment, streams and exit code. Its only external calls, git's
branch lookup (`git rev-parse --verify refs/heads/<branch>`, answered from `branches`) and other git questions
(answered `not a repository`), are scripted; any non-git subprocess call fails the test. Real CLI wiring, locks and processes stay in the integration modules.
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import shutil
import os
import subprocess
import sys
import time
import types
from unittest import mock

from tests.helpers import BIN

SCRIPT = str(BIN / "flowy-state")
REV = "0123456789abcdef0123456789abcdef01234567"


_code = None


def load_script():
    """bin/flowy-state as a module (it has no .py suffix), executed fresh so no state is shared between calls.
    The source is compiled once per process."""
    global _code
    loader = importlib.machinery.SourceFileLoader("flowy_state_inproc", SCRIPT)
    if _code is None:
        _code = loader.get_code(loader.name)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    saved_path = list(sys.path)  # the script puts its own directory on sys.path too
    sys.path.insert(0, str(BIN))
    try:
        exec(_code, module.__dict__)
    finally:
        sys.path[:] = saved_path
    return module


def run_state(fdir, *args, env=None, branches=None, flowy=None, clock=None, tools=None):
    """flowy-state <fdir> <args> -> CompletedProcess; `env` is the whole environment, `branches` {name: revision}
    (None: every local branch exists at REV).
    `flowy(argv, env)` -> (returncode, stdout) answers `flowy ws <key>` calls; without it they fail the test.
    `tools` {name: fn(argv, kwargs) -> CompletedProcess} answers calls of `gh`, `agtermctl` and the like;
    `tools['shell']` answers a `shell=True` string, `tools['flowy']` the `flowy ws <key>` calls.
    `clock` (tests.fakes.FakeClock) replaces the script's sleep and monotonic time, so waits take no real time."""
    module = load_script()

    def fake_run(argv, *a, **kw):
        if list(argv[:1]) == ["git"] and "rev-parse" in argv and "--verify" in argv:
            ref = str(argv[-1]).removeprefix("refs/heads/")
            revision = REV if branches is None else branches.get(ref)
            if revision:
                return subprocess.CompletedProcess(argv, 0, revision + "\n", "")
            return subprocess.CompletedProcess(argv, 1, "", "")
        if isinstance(argv, str):  # shell=True: a token command
            if tools and "shell" in tools:
                return tools["shell"](argv, kw)
            raise AssertionError(f"unexpected shell call: {argv}")
        if tools and list(argv[:1]) and argv[0] in tools:
            return tools[argv[0]](list(argv), kw)
        if list(argv[:1]) == ["git"] and argv[1:3] == ["check-ref-format", "--branch"]:
            name = argv[3]
            bad = name.startswith("-") or ".." in name or " " in name or name.endswith(("/", ".lock"))
            return subprocess.CompletedProcess(argv, 1 if bad else 0, name + "\n", "")
        if tools and "flowy" in tools and len(argv) > 1 and argv[1] == "ws" and not argv[0].startswith("git"):
            return tools["flowy"](list(argv), kw)
        if flowy is not None and len(argv) > 1 and argv[1] == "ws":
            rc, out = flowy(list(argv), kw.get("env") or {})
            return subprocess.CompletedProcess(argv, rc, out, "")
        if list(argv[:1]) == ["git"]:  # any other git question: this is not a repository
            return subprocess.CompletedProcess(argv, 128, "", "fatal: not a git repository\n")
        raise AssertionError(f"unexpected subprocess call: {argv}")

    if clock is not None:
        fake_time = types.SimpleNamespace(**{n: getattr(time, n) for n in dir(time) if not n.startswith("__")})
        fake_time.sleep, fake_time.monotonic = clock.sleep, clock.monotonic
        module.time = fake_time
    argv = [SCRIPT, str(fdir), *map(str, args)]
    out, err, code = io.StringIO(), io.StringIO(), 0
    environ = dict(os.environ if env is None else env)
    environ.pop("FLOWY_RESULT", None) if env is None else None
    real_which = shutil.which

    def fake_which(name, *a, **kw):  # a scripted tool exists whatever this machine has installed
        return f"/fake/bin/{name}" if tools and name in tools else real_which(name, *a, **kw)

    with mock.patch.object(shutil, "which", fake_which), mock.patch.object(module.subprocess, "run", fake_run), \
            mock.patch.object(module.flowy_schedule_inputs, "IN_PROCESS", False), mock.patch.dict(os.environ, environ, clear=True), \
            mock.patch.object(sys, "argv", argv), mock.patch.object(sys, "path", [str(BIN), *sys.path]), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            module.main()
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
    return subprocess.CompletedProcess(argv[1:], code, out.getvalue(), err.getvalue())
