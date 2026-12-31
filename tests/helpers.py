"""Shared helpers for the tests of the bin/ scripts (stdlib only)."""
import atexit
import contextlib
import hashlib
import importlib.util
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
from importlib.machinery import SourceFileLoader

ROOT = pathlib.Path(__file__).resolve().parent.parent
BIN = ROOT / "bin"


def feature_skill_text():
    """SKILL.md + planning.md + running.md of skills/flowy-feature, in that order (a missing file counts as empty)."""
    base = ROOT / "skills" / "flowy-feature"
    return "\n".join(p.read_text() if p.is_file() else "" for p in (base / n for n in ("SKILL.md", "planning.md", "running.md")))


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


_script_store = None


def script_store():
    """The folder with one read-only file per distinct script text: the run's own (tests/run-parallel) or this process's."""
    global _script_store
    if _script_store is None:
        shared = os.environ.get("TESTS_SCRIPT_STORE")
        if shared and os.path.isdir(shared):
            _script_store = pathlib.Path(shared)
        else:
            _script_store = pathlib.Path(tempfile.mkdtemp(prefix="flowy-scripts-"))
            atexit.register(shutil.rmtree, _script_store, ignore_errors=True)
    return _script_store


def _link_script(data, path):
    """`path` becomes a hard link to the stored script with this content.

    macOS checks every new executable file on its first run (about 0.1 s, one at a time for the whole machine), so
    equal scripts share one file. It is read-only: an edit in place fails instead of changing the other tests' scripts."""
    entry = script_store() / hashlib.sha256(data).hexdigest()
    if not entry.exists():
        fd, tmp = tempfile.mkstemp(dir=entry.parent)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.chmod(tmp, 0o555)
        os.replace(tmp, entry)
    if os.path.lexists(path):
        os.unlink(path)
    try:
        os.link(entry, path)
    except OSError:  # another file system, or too many links
        shutil.copy2(entry, path)


def write_exec(path, text):
    """An executable script at `path`, replacing any file there; to change it later, call this again."""
    p = pathlib.Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    _link_script(text.encode(), p)
    return p


def _copy_file(src, dst):
    """copytree's copy_function: scripts are shared, other files are copied."""
    if os.access(src, os.X_OK):
        _link_script(pathlib.Path(src).read_bytes(), dst)
        return dst
    return shutil.copy2(src, dst)


def copy_tree(src, dst):
    """A copy of the engine folder `src` (bin/, adapters/, skills/) without `__pycache__`; see `_link_script`."""
    return shutil.copytree(src, dst, copy_function=_copy_file, ignore=shutil.ignore_patterns("__pycache__"))


def _repoint_clone(root, old, new):
    """After `cp -c`: scripts become shared links again (see `_link_script`), files naming `old` name `new`."""
    for base, dirs, files in os.walk(root, followlinks=False):
        for name in files:
            path = os.path.join(base, name)
            if name.endswith(".lock"):  # git lock files come and go in the template
                with contextlib.suppress(FileNotFoundError):
                    os.unlink(path)
                continue
            if os.path.islink(path):
                continue
            try:
                data = pathlib.Path(path).read_bytes()
            except FileNotFoundError:
                continue
            executable = os.access(path, os.X_OK)
            if old in data and b"\0" not in data:
                data = data.replace(old, new)
                mode = os.stat(path).st_mode | 0o200
                if executable:
                    _link_script(data, path)
                else:
                    os.chmod(path, mode)
                    pathlib.Path(path).write_bytes(data)
            elif executable:
                _link_script(data, path)


def clone_fixture(template, root):
    """A copy of the fixture folder `template` at the new path `root`, with its own absolute path repointed (ADR 0025).

    Cloned with `cp -c` on APFS (copy on write, no data copied); elsewhere, or when `cp -c` fails, copied file by file."""
    old, new = str(template).encode(), str(root).encode()
    if sys.platform == "darwin":
        r = subprocess.run(["cp", "-c", "-R", str(template), str(root)], capture_output=True)
        if r.returncode == 0:
            _repoint_clone(root, old, new)
            return root
        shutil.rmtree(root, ignore_errors=True)

    def copy(src, dst):
        data = pathlib.Path(src).read_bytes()
        if old not in data or b"\0" in data:
            return _copy_file(src, dst)
        if os.access(src, os.X_OK):
            _link_script(data.replace(old, new), dst)  # rewritten scripts stay shared hard links too
            return dst
        pathlib.Path(dst).write_bytes(data.replace(old, new))
        os.chmod(dst, os.stat(src).st_mode | 0o200)
        return dst

    return shutil.copytree(template, root, symlinks=True, copy_function=copy,
                           ignore=shutil.ignore_patterns("*.lock"))


def stub_bin(tmp, names):
    """Create executable no-op scripts named `names` in `tmp`; returns the directory."""
    d = pathlib.Path(tmp)
    d.mkdir(parents=True, exist_ok=True)
    for n in names:
        write_exec(d / n, "#!/bin/sh\nexit 0\n")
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
    p = write_exec(path, FAKE_CLI)
    pathlib.Path(str(p) + ".answer").write_text(answer)
    pathlib.Path(str(p) + ".code").write_text(str(code))
    pathlib.Path(str(p) + ".calls").unlink(missing_ok=True)
    return p


def fake_calls(path):
    """The calls recorded by a fake_cli: a list of {"argv": [...], "stdin": str}."""
    import json
    log = pathlib.Path(str(path) + ".calls")
    return [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []


def use_wsroot(case, root):
    """Make `root` the workspaces/ folder flowy_config reads in this process (ADR 0071: a workspace is known by
    its registry entry, not by the folder name); undone when `case` ends."""
    from unittest import mock
    if str(BIN) not in sys.path:
        sys.path.insert(0, str(BIN))
    import flowy_config
    patcher = mock.patch.object(flowy_config, "WSROOT", pathlib.Path(root))
    patcher.start()
    case.addCleanup(patcher.stop)
    return pathlib.Path(root)


def register_workspace(case, ws_dir, name=None, root=None):
    """Register workspace dir `ws_dir` as `name` (default: its folder name) under a temp workspaces/ root by a
    symlink, and make that root the one flowy_config reads. Returns the registered name."""
    ws_dir = pathlib.Path(ws_dir)
    name = name or ws_dir.name
    if root is None:
        root = pathlib.Path(tempfile.mkdtemp(prefix="flowy-wsroot-")).resolve()
        case.addCleanup(shutil.rmtree, root, ignore_errors=True)
    link = pathlib.Path(root) / name
    if not link.exists() and not link.is_symlink():
        link.symlink_to(ws_dir)
    use_wsroot(case, root)
    return name
