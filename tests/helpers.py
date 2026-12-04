"""Shared helpers for the tests of the bin/ scripts (stdlib only)."""
import pathlib
import subprocess
import tempfile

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


def write(base, rel, text):
    p = pathlib.Path(base) / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p
