"""Notify the developer when a feature gets a new Inbox item (flowy-state calls it). Stdlib only."""
from __future__ import annotations

import os
import pathlib
import subprocess
import sys


def new_items(before: dict | None, after: dict) -> list[tuple[str, str]]:
    """(title, body) of the Inbox items of `after` that `before` did not have."""
    raise NotImplementedError


def runtime(fdir: pathlib.Path) -> str:
    """"agterm" or "harness", as `flowy runtime` says for the feature's workspace."""
    raise NotImplementedError


def send(fdir: pathlib.Path, items: list) -> None:
    """Send one notification per item; never raises."""
    raise NotImplementedError
