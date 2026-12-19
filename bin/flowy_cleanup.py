#!/usr/bin/env python3
"""Cleanup of merged tasks: settings, safety rules and the dry-run plan (deletes nothing)."""

from __future__ import annotations

from dataclasses import dataclass, field


class Refused(Exception):
    """The whole plan is refused (AC-24); the text is safe to print."""


@dataclass
class Settings:
    delete_worktree: bool = False
    delete_local_branch: bool = False
    delete_remote_branch: bool = False
    auto: bool = False
    interval_minutes: int = 0
    disposable: list = field(default_factory=list)
    warnings: list = field(default_factory=list)


@dataclass
class Item:
    task: str | None
    kind: str
    target: str
    sha: str | None
    action: str
    reason: str = ""
    ignored: list = field(default_factory=list)


@dataclass
class Plan:
    items: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    hash: str = ""
    failed: bool = False  # a git or GitHub call failed (AC-16)


@dataclass
class Deps:
    gh: object  # gh(argv, body=None) -> (ok, out, err)
    git: object  # git(argv) -> (rc, out, err), in the service repo
    live_sessions: object = None
    update_state: object = None


def load_settings(fdir):
    return Settings()


def make_gh(fdir, run_gh, timeout=None):
    """gh(argv, body=None) under the owning workspace's token; a token failure is a failed call, redacted."""
    def gh(argv, body=None):
        return False, "", "not implemented"
    return gh


def plan(fdir, st, settings, deps, previous=None):
    return Plan()
