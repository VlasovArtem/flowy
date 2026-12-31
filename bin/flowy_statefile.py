"""The one reader of state.json (ADR 0076): only this module parses state.json.

`load` returns the stored dict and fills `repo` from the workspace of the feature folder (flowy_config.workspace_repo),
so an old `repo` value in state.json no longer counts in a registered workspace. Standard library only;
flowy_config is imported lazily (hooks must not pay for it).
"""
import copy
import json
import os
import pathlib
import subprocess

STATE = "state.json"
LOCAL = "state.local.json"
_REPO_CACHE = {}


def state_path(fdir):
    return pathlib.Path(fdir) / STATE


def _mtime(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return 0


def workspace_repo_of(fdir):
    """The repo of the registered workspace that holds the feature folder, as a string; None when there is none."""
    import flowy_config
    try:
        name, ws_dir = flowy_config.feature_workspace(fdir)
        if name is None:
            return None
        def signature():
            return (os.path.realpath(ws_dir), _mtime(pathlib.Path(ws_dir) / "flowy.yaml"),
                    _mtime(pathlib.Path(ws_dir) / "flowy.local.yaml"))
        key = signature()
        if key in _REPO_CACHE:
            return _REPO_CACHE[key]
        found = flowy_config.workspace_repo(ws_dir)
        value = None if found is None else str(found)
        if signature() == key:
            _REPO_CACHE[key] = value
        return value
    except flowy_config.ConfigError:
        return None


def load(fdir, *, repo=True):
    """The parsed state.json of the feature folder; errors are the reader's own (FileNotFoundError, OSError,
    UnicodeDecodeError, ValueError). A value that is not a dict is returned unchanged."""
    data = json.loads(state_path(fdir).read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        return data
    if isinstance(repo, str):
        data["repo"] = repo
    elif repo:
        ws = workspace_repo_of(fdir)
        if ws is not None:
            data["repo"] = ws
    return data


# -- local file (task 4 of 869): stubs until the implementation lands

class StateFileError(Exception):
    pass


def local_path(fdir):
    return pathlib.Path(fdir) / LOCAL


def device_id(*, create=False, home=None):
    return None


def merge(shared, local):
    return copy.deepcopy(shared)


def strip(shared):
    return copy.deepcopy(shared)


def split(data, *, fdir, device, adopted=None, keep_repo=True):
    return copy.deepcopy(data), {"dir": os.path.realpath(fdir), "device": device}


def status(fdir):
    return "local"


def is_foreign(fdir):
    return False


def adopt_line(fdir):
    return ""


def save(fdir, data, *, durable=False, ops=None, adopting=False):
    raise StateFileError("not implemented")


def _git(args, cwd):
    return subprocess.CompletedProcess(args, 1, "", "")
