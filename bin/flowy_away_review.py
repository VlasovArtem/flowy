"""`flowy away review <F>`: one plan approval round by a plan_approver session (ADR 0073). Stub: task 4 writes the body."""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

ROUND_TIMEOUT_S = 1800
HOOK_GRACE_S = 60


def _state(fdir, *args):
    """bin/flowy-state <fdir> <args>."""
    return subprocess.CompletedProcess(list(args), 1, "", "not implemented")


def run_spawn(argv, env, cwd, log, timeout=ROUND_TIMEOUT_S, grace=HOOK_GRACE_S):
    """Run argv in its own process group, `log` is an open file; ("exit", rc) or ("timeout", None)."""
    return "exit", None


def record_round_cost(fdir, session, cwd) -> bool:
    return False


def review(fdir) -> int:
    print("away review: not implemented", file=sys.stderr)
    return 1
