#!/usr/bin/env python3
"""The workspace's GitHub settings for `gh` calls, shared by flowy-issues and flowy-state."""

from __future__ import annotations

import os
import pathlib
import shutil
import subprocess


class TokenError(Exception):
    """Raised when github.token_cmd fails or prints nothing."""


def find_flowy_bin():
    return shutil.which("flowy") or str(pathlib.Path(__file__).resolve().parent / "flowy")


def flowy_ws_get(ws_name, key):
    """Query `flowy ws <key>` with FLOWY_WS=<ws_name>; returns (rc, stdout)."""
    if not ws_name:
        return 1, ""
    flowy_bin = find_flowy_bin()
    if not pathlib.Path(flowy_bin).exists() and not shutil.which("flowy"):
        return 1, ""
    env = dict(os.environ)
    env["FLOWY_WS"] = ws_name
    r = subprocess.run([flowy_bin, "ws", key], capture_output=True, text=True, env=env)
    return r.returncode, r.stdout.strip()


def token_env(ws_name):
    """Env dict for `gh`, with GH_TOKEN from github.token_cmd when configured. The token is never printed."""
    env = dict(os.environ)
    rc, cmd = flowy_ws_get(ws_name, "github.token_cmd")
    if rc != 0 or not cmd:
        return env
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True)
    if r.returncode != 0:
        raise TokenError(f"github.token_cmd failed (exit {r.returncode}): {r.stderr.strip()}")
    token = r.stdout.strip()
    if not token:
        raise TokenError("github.token_cmd produced empty output")
    env["GH_TOKEN"] = token
    return env
