#!/usr/bin/env python3
"""The workspace's GitHub settings for `gh` calls, shared by flowy-issues and flowy-state."""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess


class TokenError(Exception):
    """Raised when the workspace lookup or github.token_cmd fails, times out or prints nothing."""


def find_flowy_bin():
    return shutil.which("flowy") or str(pathlib.Path(__file__).resolve().parent / "flowy")


def run_flowy_ws(ws_name, key, timeout=None):
    """The finished `flowy ws <key>` process with FLOWY_WS=<ws_name>."""
    env = dict(os.environ)
    env["FLOWY_WS"] = ws_name
    return subprocess.run([find_flowy_bin(), "ws", key], capture_output=True, text=True, env=env, timeout=timeout)


def flowy_ws_get(ws_name, key):
    """Query `flowy ws <key>` with FLOWY_WS=<ws_name>; returns (rc, stdout)."""
    if not ws_name:
        return 1, ""
    flowy_bin = find_flowy_bin()
    if not pathlib.Path(flowy_bin).exists() and not shutil.which("flowy"):
        return 1, ""
    r = run_flowy_ws(ws_name, key)
    return r.returncode, r.stdout.strip()


def lookup_token_cmd(ws_name, timeout):
    """github.token_cmd of the workspace, "" only for an empty workspace name or an unset key.
    Any other `flowy ws` failure, including a workspace the launcher cannot find, raises:
    it must not silently fall back to the ambient gh account."""
    if not ws_name:
        return ""
    try:
        r = run_flowy_ws(ws_name, "github.token_cmd", timeout)
    except subprocess.TimeoutExpired:
        raise TokenError(f"flowy ws github.token_cmd timed out after {timeout:g}s")
    except OSError as e:
        raise TokenError(f"flowy ws github.token_cmd failed: {e}")
    if r.returncode == 0:
        return r.stdout.strip()
    err = r.stderr.strip()
    if re.search(r"^flowy: github\.token_cmd not set in ", err, re.M):
        return ""
    raise TokenError(f"flowy ws github.token_cmd failed (exit {r.returncode}): {err}")


def token_env(ws_name, timeout=None):
    """Env dict for `gh`, with GH_TOKEN from github.token_cmd when configured. The token is never printed."""
    env = dict(os.environ)
    cmd = lookup_token_cmd(ws_name, timeout)
    if not cmd:
        return env
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise TokenError(f"github.token_cmd timed out after {timeout:g}s")
    if r.returncode != 0:
        raise TokenError(f"github.token_cmd failed (exit {r.returncode}): {r.stderr.strip()}")
    token = r.stdout.strip()
    if not token:
        raise TokenError("github.token_cmd produced empty output")
    env["GH_TOKEN"] = token
    return env


class GitHubError(Exception):
    """Raised when workspace resolution or credential setup fails before GitHub is invoked."""


def run_gh(args, *, cwd, workspace=None, feature_dir=None, task_dir=None, allow_standalone=False,
           timeout=None, stdin=None, configured_args=()):
    """Run `gh args` under the owning workspace's credential. Not implemented yet (stub)."""
    raise GitHubError("not implemented")
