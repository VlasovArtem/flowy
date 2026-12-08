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


def load_script(name):
    """A bin/ script without extension loaded by path (SourceFileLoader)."""
    loader = SourceFileLoader(name.replace("-", "_"), str(BIN / name))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod
