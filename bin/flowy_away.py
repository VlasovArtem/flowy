#!/usr/bin/env python3
"""flowy away: the developer's time- and budget-limited grant (ADR 0073). Stub: the code is not written yet."""
import contextlib
import pathlib
import sys

NOT_IMPLEMENTED = "flowy away: not implemented"


def grant_path() -> pathlib.Path:
    return pathlib.Path.home() / ".config" / "flowy" / "away.json"


def load_grant():
    return None


def save_grant(g):
    return None


def active_grant(now=None):
    return None


def check(scope, workspace_dir=None, now=None):
    return False, NOT_IMPLEMENTED


def budget_spent(g) -> float:
    return 0.0


def update_grant(fn):
    return None


@contextlib.contextmanager
def grant_lock():
    yield


def rules_for(g) -> list:
    return []


def apply_rules(g):
    return None


def remove_rules(g):
    return None


def sweep(now=None):
    return None


def main(argv=None) -> int:
    print(NOT_IMPLEMENTED, file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
