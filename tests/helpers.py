"""Shared helpers for the tests of the bin/ scripts (stdlib only)."""
import importlib.util
import pathlib
import subprocess
import tempfile
from importlib.machinery import SourceFileLoader

ROOT = pathlib.Path(__file__).resolve().parent.parent
BIN = ROOT / "bin"


def git_repo():
    """A fresh git repo in a temp dir; the caller cleans it up via .cleanup()."""
    tmp = tempfile.TemporaryDirectory()
    subprocess.run(["git", "init", "-q", tmp.name], check=True)
    return tmp


def run(script, *args, cwd):
    """Run a bin/ script; returns (exit code, stdout lines)."""
    r = subprocess.run([str(BIN / script), *args], cwd=cwd, capture_output=True, text=True)
    return r.returncode, r.stdout.splitlines()


def run_env(script, *args, cwd, env):
    """Run a bin/ script with an explicit environment; returns (exit code, stdout lines, stderr)."""
    r = subprocess.run([str(BIN / script), *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=60)
    return r.returncode, r.stdout.splitlines(), r.stderr


def write(base, rel, text):
    p = pathlib.Path(base) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def stub_bin(tmp, names):
    """Create executable no-op scripts named `names` in `tmp`; returns the directory."""
    d = pathlib.Path(tmp)
    d.mkdir(parents=True, exist_ok=True)
    for n in names:
        p = d / n
        p.write_text("#!/bin/sh\nexit 0\n")
        p.chmod(0o755)
    return d


def load_version_module():
    """bin/flowy_version.py loaded by path (it is not a package)."""
    loader = SourceFileLoader("flowy_version", str(BIN / "flowy_version.py"))
    spec = importlib.util.spec_from_loader("flowy_version", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod



FAKE_CLI = """#!/usr/bin/env python3
import json, pathlib, sys
me = str(pathlib.Path(sys.argv[0]).resolve())
stdin = sys.stdin.read() if "-" in sys.argv[1:] else ""
with open(me + ".calls", "a") as f:
    f.write(json.dumps({"argv": sys.argv[1:], "stdin": stdin}) + "\\n")
ans, code = pathlib.Path(me + ".answer"), pathlib.Path(me + ".code")
rc = int(code.read_text()) if code.exists() else 0
if rc:
    print("fake cli failure", file=sys.stderr)
else:
    sys.stdout.write(ans.read_text() if ans.exists() else "")
sys.exit(rc)
"""


def fake_cli(path, answer="", code=0):
    """An executable fake agent CLI: appends {argv, stdin} per call to `<path>.calls`, prints `answer`
    (stdin is read only when the argv has a `-` argument), exits `code` (stderr text when non-zero)."""
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(FAKE_CLI)
    p.chmod(0o755)
    pathlib.Path(str(p) + ".answer").write_text(answer)
    pathlib.Path(str(p) + ".code").write_text(str(code))
    pathlib.Path(str(p) + ".calls").unlink(missing_ok=True)
    return p


def fake_calls(path):
    """The calls recorded by a fake_cli: a list of {"argv": [...], "stdin": str}."""
    import json
    log = pathlib.Path(str(path) + ".calls")
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
