"""The durable state of a coordinator feature (<F>/state.json), docs/coordinator.md section 1.

Only the coordinator saves. A save writes two files, state.local.json first (when changed), then state.json; each is:
write a .tmp, fsync it, rename it over the file, fsync the folder.
Reads go through flowy_statefile. A reader sees the old state or the new one, never half of one. Standard library only."""
import json, os, pathlib

import flowy_statefile


class StoreError(Exception):
    pass


class FileOps:
    """The three file operations a durable write needs. Tests pass a subclass to make one of them fail."""

    def fsync_file(self, fd):
        os.fsync(fd)

    def replace(self, src, dst):
        os.replace(src, dst)

    def fsync_dir(self, folder):
        fd = os.open(folder, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def write_durable(path, data, ops=None):
    """Write bytes to `path` so that it appears complete or not at all: tmp, fsync, rename, fsync of the folder."""
    ops = ops or FileOps()
    path = pathlib.Path(path)
    tmp = path.with_name(path.name + ".tmp")
    try:
        tmp.unlink()  # a stale tmp (or a symlink planted there) is removed, never followed
    except FileNotFoundError:
        pass
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o644)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            ops.fsync_file(f.fileno())
        ops.replace(tmp, path)
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    ops.fsync_dir(path.parent)


def load(folder):
    """The committed state of the feature folder, or None when there is none yet.

    A leftover state.json.tmp is a save that stopped before its rename: it is ignored (the next save overwrites it)."""
    path = flowy_statefile.state_path(folder)
    try:
        state = flowy_statefile.load(folder)
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as exc:
        raise StoreError(f"cannot read {path}: {exc}") from None
    except ValueError as exc:
        raise StoreError(f"{path} is not valid JSON: {exc}") from None
    if not isinstance(state, dict):
        raise StoreError(f"{path} is not a JSON object")
    return state


def save(folder, state, ops=None):
    """Durably replace <folder>/state.local.json (when it changes), then <folder>/state.json with `state`."""
    try:
        flowy_statefile.save(folder, state, durable=True, ops=ops)
    except flowy_statefile.StateFileError as exc:
        raise StoreError(str(exc)) from None
