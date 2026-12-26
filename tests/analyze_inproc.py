"""bin/flowy-analyze run in this process, for the decision tests of ADR 0025's unit suite.

Its external calls without a workspace flowy.yaml are scripted: the git toplevel, the two git queries of the
ignored-file rule (nothing staged, nothing ignored) and `flowy-adr dir` (docs/adr when that folder exists). Any
other call fails the test. Real git, yq, flowy-adr and the CLI wiring stay in the integration cases.
"""
import contextlib
import importlib.machinery
import importlib.util
import io
import subprocess
import sys
from unittest import mock

from tests.helpers import BIN

SCRIPT = str(BIN / "flowy-analyze")
_code = None


def _load():
    """bin/flowy-analyze as a module, executed fresh so no cache is shared between calls."""
    global _code
    loader = importlib.machinery.SourceFileLoader("flowy_analyze_inproc", SCRIPT)
    if _code is None:
        _code = loader.get_code(loader.name)
    module = importlib.util.module_from_spec(importlib.util.spec_from_loader(loader.name, loader))
    module.__file__ = SCRIPT
    with mock.patch.object(sys, "path", [str(BIN), *sys.path]):
        exec(_code, module.__dict__)
    return module


def run_analyze(feature, repo):
    """`flowy-analyze <feature>` inside the checkout `repo` -> (exit code, stdout lines)."""
    module = _load()
    root = repo.resolve()

    def fake_run(argv, *args, **kwargs):
        if argv == ["git", "rev-parse", "--show-toplevel"]:
            return subprocess.CompletedProcess(argv, 0, f"{root}\n", "")
        if argv[:2] == ["git", "--literal-pathspecs"] and argv[2] in ("diff", "ls-files"):
            return subprocess.CompletedProcess(argv, 0, b"", b"")
        if argv[0] == str(BIN / "flowy-adr") and argv[1:] == ["dir"]:
            found = "docs/adr" if (root / "docs/adr").is_dir() else "none in repo"
            return subprocess.CompletedProcess(argv, 0, f"{found}\n", "")
        raise AssertionError(f"unexpected subprocess call: {argv}")

    out = io.StringIO()
    with mock.patch.object(module.subprocess, "run", fake_run), \
            mock.patch.object(sys, "argv", [SCRIPT, str(feature)]), contextlib.redirect_stdout(out):
        code = module.main()
    return code, out.getvalue().splitlines()
