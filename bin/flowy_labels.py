"""GitHub label and comment helper for the plan approval (ADR 0073). Never writes state.json.

Stub: the calls come with the implementation.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import flowy_config  # noqa: E402,F401
import flowy_github  # noqa: E402,F401


def _gh(argv, env, body=None):
    return False, "", "not implemented"


def apply_label(fdir, st, label, comment=None, tries=3, sleep=None):
    return False, "not implemented"
