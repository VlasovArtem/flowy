"""The one reader of state.json (ADR 0076): only this module parses state.json.

Stub of task 3 of feature 869: `load` is not implemented yet.
"""
import pathlib

STATE = "state.json"
_REPO_CACHE = {}


def state_path(fdir):
    return pathlib.Path()


def workspace_repo_of(fdir):
    return None


def load(fdir, *, repo=True):
    return {}
