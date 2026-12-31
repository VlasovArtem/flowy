"""What the two team-leader scripts share (docs/leader.md): the milestone label and the leader's folder."""
import os
import pathlib
import re
import subprocess

FL = pathlib.Path(__file__).resolve().parent.parent
LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9.-]*")


class LeaderError(Exception):
    pass


def label(value):
    """A milestone label: it prefixes session names, so no `_`, `#` or blanks."""
    if not LABEL.fullmatch(value):
        raise LeaderError(f"milestone label {value!r}: use letters, digits, '.' and '-' (for example m3)")
    return value


def ws_value(checkout, key):
    """`flowy ws <key>` of the checkout."""
    p = subprocess.run(["bash", str(FL / "bin" / "flowy"), "ws", key], cwd=checkout, capture_output=True, text=True)
    if p.returncode != 0:
        raise LeaderError((p.stderr or p.stdout).strip() or f"flowy ws {key} failed in {checkout}")
    return p.stdout.strip()


def leader_dir(checkout, milestone):
    """<workspace>/leader/<milestone>/.run: briefs, watcher state and handover notes. Workspaces ignore .run/."""
    path = pathlib.Path(ws_value(checkout, "dir")) / "leader" / milestone / ".run"
    path.mkdir(parents=True, exist_ok=True)
    return path


def agterm_env(*names):
    missing = [n for n in names if not os.environ.get(n)]
    if missing:
        raise LeaderError(f"not set: {', '.join(missing)} (run this from an agterm session)")
    return [os.environ[n] for n in names]


def sessions(tree):
    """Every session node of an `agtermctl tree --json` answer."""
    if isinstance(tree, dict):
        if "name" in tree and "id" in tree:
            yield tree
        for value in tree.values():
            yield from sessions(value)
    elif isinstance(tree, list):
        for value in tree:
            yield from sessions(value)
