"""The tests start scripts as flowy itself does: through the interpreter, never by path (ADR 0070).

A suite starts thousands of scripts, and macOS 26 leaks kernel memory for most of those started by path. So
`subprocess.Popen` puts the interpreter in front when a test, or flowy code in the test's own process, really starts a
script. In that process `flowy_launch.script_argv` leaves the path alone, so a fake `subprocess.run` compares the
script and its arguments. A flowy script that runs as a process of its own uses the real function."""
import functools
import importlib.util
import os
import pathlib
import subprocess
import sys

_spec = importlib.util.spec_from_file_location(
    "flowy_launch", pathlib.Path(__file__).resolve().parent.parent / "bin" / "flowy_launch.py")
_launch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_launch)
real_script_argv = _launch.script_argv
_launch.script_argv = lambda path: [os.fspath(path)]
sys.modules["flowy_launch"] = _launch


def _through_interpreter(init):
    @functools.wraps(init)
    def wrapped(self, args, *rest, **kwargs):
        plain = isinstance(args, (str, bytes, os.PathLike)) or rest or kwargs.get("shell") or kwargs.get("executable")
        if not plain and args and "/" in os.fspath(args[0]):
            args = [*real_script_argv(args[0]), *args[1:]]
        return init(self, args, *rest, **kwargs)
    return wrapped


subprocess.Popen.__init__ = _through_interpreter(subprocess.Popen.__init__)
