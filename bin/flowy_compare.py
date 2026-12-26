"""Model-free compare report of two task sets on the #657 Part 7 metrics (stubs; the code comes with the task)."""
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))


class TaskRef:
    def __init__(self, feature="", task="", key=""):
        self.feature, self.task, self.key = feature, task, key


class _Empty(dict):
    """Zero value of a metric: any lookup gives another empty value."""

    def __missing__(self, key):
        return _Empty()


def select(ws_dir, spec):
    """The tasks a set spec names: a feature name, `feature#n,...` or `YYYY-MM-DD..YYYY-MM-DD`."""
    try:
        state = json.loads((pathlib.Path(ws_dir) / "features" / spec / "state.json").read_text())
    except (OSError, ValueError):
        return []
    return [TaskRef(spec, n, f"{spec}#{n}") for n in state.get("tasks", {})]


def collect(ws_dir, tasks, pr_size=None, bug_issues=None, home=None):
    """Per-task rows, aggregate metrics, unpriced models and cached PR sizes of a task set."""
    rows = [{"key": t.key, "review": None, "band": None, "flowy_version": None, "pr_size": None,
             "cost_usd": None, "retry_usd": None, "decider_usd": None, "bugs": None} for t in tasks]
    return {"tasks": rows, "metrics": _Empty(), "unpriced": None, "pr_sizes": {}}


def compare(a, b, group_by=("review", "band")):
    """Both sides' metrics and the groups (default: review level and diff-size band)."""
    return {"metrics": _Empty(), "groups": [], "unpriced": None}


def render(report):
    """The text of a compare report."""
    return ""
