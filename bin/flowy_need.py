"""The need session of ADR 0083: one read-only headless session for one raise of a stop need, decision output only.

Stubs: the code comes after its tests."""
import pathlib
import sys

BIN = pathlib.Path(__file__).resolve().parent
if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))

MAX_BRIEF = 8000
MAX_NOTE = 2000
MARK = "FLOWY-NEED-DECISION"


def brief(fdir, state, n, need):
    return ""


def parse_decision(text):
    return None


def result_input(feature, n, attempt, need_id, since, decision, spawn, session, ts):
    return {}


def ledger_row(*args, **kwargs):
    return {}


def role_settings(fdir):
    return ("", "", "")


def budget_usd(fdir):
    return ""


def adapter_line(brief_path, model, effort, env):
    raise OSError("not implemented")


def record_cost(task_dir, session_id, spawn, cwd):
    return "not implemented"


def run(fdir, n, need_id, since, timeout, run=None, now=None):
    return "not implemented"
