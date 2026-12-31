"""The state of a feature of this device, as tests read and write it.

Task 4 of 869 makes it split machine values into state.local.json; tests never parse
state.json themselves (except raw-content checks marked `# raw-state-ok`).
"""
import json
import os
import pathlib


def state_path(fdir):
    return pathlib.Path(fdir) / "state.json"


def read_state(fdir, *, home=None):
    """The state of the feature folder `fdir`; `home` is the HOME of the engine (used from task 4)."""
    return json.loads(state_path(fdir).read_text(encoding="utf-8"))


def write_state(fdir, data, *, home=None):
    """Write `data` as the state of the feature folder `fdir`, by tmp and rename."""
    path = state_path(fdir)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name("state.json.tmp")
    tmp.write_text(json.dumps(data, indent=1) + "\n", encoding="utf-8")
    os.replace(tmp, path)
