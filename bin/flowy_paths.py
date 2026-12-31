"""Portable paths in shared records (ADR 0077). Stub: the real code comes with the task.

Tokens are data: no engine code builds a path to write or delete from them."""
import os
import pathlib

ENGINE = pathlib.Path(__file__).resolve().parent.parent
TOKENS = ("$WORKTREE", "$REPO", "$FEATURES", "$FLOWY")


def make_roots(worktree=None, repo=None, features=None, flowy=ENGINE, home=None):
    return []


def to_portable(text, roots):
    return text


def from_portable(text, roots):
    return text


def same_command(stored, live, roots):
    return False


def port_strings(value, roots):
    return value


def port_state(state, fdir):
    return state


def feature_roots(fdir, state=None, task=None):
    return []


def task_roots(task_dir):
    return []
