"""The merge helper of a task PR (docs/coordinator.md section 4, ADR 0084). Not implemented yet."""
import sys


def run(fdir, n, pr, head, base, gh, git_base=None, notify=None):
    """Re-check the PR live, mark it ready and squash-merge it. Returns the exit code (0 done or refused, 1 failed)."""
    print("merge-pr: not implemented", file=sys.stderr)
    return 1
