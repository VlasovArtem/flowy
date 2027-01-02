#!/usr/bin/env python3
"""flowy lead: merge into git.base under the merge grant (docs/leader.md "Merging", ADR 0086, #873).

Stubs: the gate and the merge are written after their tests (task 6)."""
import pathlib
import sys

BIN = pathlib.Path(__file__).resolve().parent
if str(BIN) not in sys.path:
    sys.path.insert(0, str(BIN))

import flowy_away  # noqa: E402,F401
import flowy_merge  # noqa: E402,F401

NOT_IMPLEMENTED = "not implemented"


def baseline(fdir):
    return {}


def pr_files(gh, repo, pr):
    return None


def gate(ctx, issue, pr):
    return False, NOT_IMPLEMENTED, {}


def merge(ctx, issue, pr):
    return {"ok": False, "refused": NOT_IMPLEMENTED}
