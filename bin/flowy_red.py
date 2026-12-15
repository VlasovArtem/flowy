"""The RED verdict (ADR 0006): planned tests, test events, and the verdict over them. Pure functions, no process, no state."""
import json  # noqa: F401
import re  # noqa: F401

import flowy_scope  # noqa: F401

BUILD = "build"
ERROR = "error"
REGRESS = "regress"
PASSES = "passes"
MISSING = "missing"


class Unreadable(Exception):
    """The test output holds no test events."""


class Events:
    """Parsed test output: `events` (JSON objects with an Action) and `text` (the other lines)."""

    def __init__(self, events=None, text=None):
        self.events = events or []
        self.text = text or []


def planned_tests(plan_text, kind):
    raise NotImplementedError("not implemented")


def parse_events(text):
    raise NotImplementedError("not implemented")


def matches(planned, package, test):
    return False


def verdict(planned, events, exit_code, packages_given=True):
    """(result_line, details): details is a list of lines, one violation each."""
    return "", []
