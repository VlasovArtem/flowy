"""Shared pieces of the Codex and agy cost readers (ADR 0007): spawn ledger, matcher, snapshot I/O. No provider parsing."""
import json, os, pathlib

WINDOW = 120
REASONS = ("ambiguous match", "no matching log", "no cwd recorded", "write failed")


def features_root(d):
    raise NotImplementedError


def ledger(root):
    raise NotImplementedError


def match(log, spawns):
    raise NotImplementedError


def match_all(logs, spawns):
    raise NotImplementedError


def write_snapshot(task_dir, spawn, snap):
    raise NotImplementedError


def load_snapshots(d):
    raise NotImplementedError


def sync_provider(root, provider, logs_fn, parse_fn):
    raise NotImplementedError
