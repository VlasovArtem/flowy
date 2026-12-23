"""flowy_task_view: the read-only data of a task page (header, stage mapping, log selection). Stub."""
import collections

STAGES = ("plan", "implementation", "validate", "review", "pr-review", "pr-fixes")
KIND_STAGE = {}
View = collections.namedtuple("View", "fdir n state task flow error")
Action = collections.namedtuple("Action", "id kind attempt started ended stage")


def load(fdir, n):
    return View(fdir, n, {}, {}, {}, "not implemented")


def header(view):
    return {}


def stage_of(kind):
    return ""


def actions(view):
    return []


def active_stage(view):
    return None


def stage_log(view, stage, lines=200):
    return ""


def progress(view):
    return None


def once_text(fdir, n, lines=20):
    return ""


def parse_args(argv):
    return None
