"""How flowy starts its own scripts: through the interpreter, never by path (ADR 0070).

macOS 26 leaks about 1 KB of kernel memory each time a `#!` script is started by path from the process tree of another
one, until the next reboot. `script_argv` does what the kernel does with the `#!` line, so the script sees the same
arguments, and the leak does not happen. Standard library only."""
import os


def script_argv(path):
    """The start of an argv that runs the script `path`: `[<interpreter>, [<argument>,] path]`.

    `[path]` when it is no executable `#!` script, so that starting it fails, or works, exactly as before."""
    path = os.fspath(path)
    if not os.access(path, os.X_OK):
        return [path]
    try:
        with open(path, "rb") as f:
            line = f.readline(512)
    except OSError:
        return [path]
    if not line.startswith(b"#!"):
        return [path]
    # what follows the interpreter stays one argument, as on Linux
    return [*os.fsdecode(line[2:].strip()).split(None, 1), path]
