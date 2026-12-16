#!/usr/bin/env python3
"""The workspace's GitHub settings for `gh` calls, shared by flowy-issues, flowy-state and `flowy gh`.

Callers outside this directory import it from the engine's `bin` directory (sys.path.insert(0, <engine>/bin)).
`run_gh` resolves the owning workspace, evaluates github.token_cmd once per call and runs `gh` with GH_TOKEN set
only in the child's environment. A workspace without the setting keeps the native `gh` environment."""

from __future__ import annotations

import json
import os
import pathlib
import re
import shutil
import signal
import subprocess
import sys
import time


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
    """Workspace resolution, credential or target setup failed before GitHub was invoked. The text is safe to print."""


HOME = pathlib.Path(__file__).resolve().parent.parent
GITHUB_COM = "github.com"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
CLI_VERBS = {"issue": {"view", "list", "create", "edit"}, "pr": {"view", "list", "create", "checks"},
             "repo": {"view"}}
DENIED_GROUPS = {"auth", "extension", "ext", "alias", "config", "browse", "codespace", "ssh-key", "gpg-key"}
URL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
HOSTED_REPO_RE = re.compile(r"^([^/\s]+\.[^/\s]+)/[^/\s]+/[^/\s]+$")
BARE_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class _Deadline:
    def __init__(self, timeout):
        self.end = None if timeout is None else time.monotonic() + timeout

    def left(self, what):
        if self.end is None:
            return None
        rest = self.end - time.monotonic()
        if rest <= 0:
            raise GitHubError(f"{what} timed out")
        return rest


def _wsroot():
    return HOME / "workspaces"


def _load_cfg(name):
    """The parsed flowy.yaml of workspace `name`; any read problem is an error, never an absence."""
    y = _wsroot() / name / "flowy.yaml"
    if not y.is_file():
        raise GitHubError(f"no workspace {name}")
    try:
        r = subprocess.run(["yq", "-o=json", ".", str(y)], capture_output=True, text=True, timeout=30)
    except FileNotFoundError:
        raise GitHubError(f"workspace {name}: yq is required to read its config but was not found")
    except subprocess.TimeoutExpired:
        raise GitHubError(f"workspace {name}: reading its config timed out")
    if r.returncode != 0:
        raise GitHubError(f"workspace {name}: cannot read {y}")
    try:
        cfg = json.loads(r.stdout or "null")
    except ValueError:
        raise GitHubError(f"workspace {name}: cannot read {y}")
    if not isinstance(cfg, dict):
        raise GitHubError(f"workspace {name}: {y} is not a mapping")
    return cfg


def _registered_repo(name, cfg):
    repo = cfg.get("repo")
    if not isinstance(repo, str) or not repo:
        return None
    return pathlib.Path(os.path.expanduser(repo)).resolve()


def _all_workspaces():
    root = _wsroot()
    if not root.is_dir():
        return []
    return sorted(d.name for d in root.iterdir() if (d / "flowy.yaml").is_file())


def _checkout_top(cwd):
    """The main repo of the checkout or linked worktree at cwd, or None when cwd is not inside a git repo."""
    r = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=cwd,
                       capture_output=True, text=True)
    if r.returncode != 0 or not r.stdout.strip():
        return None
    return pathlib.Path(r.stdout.strip()).parent.resolve()


def _artifact_owner(path, kind):
    p = pathlib.Path(path).resolve()
    for name in _all_workspaces():
        feats = (_wsroot() / name / "features").resolve()
        try:
            rel = p.relative_to(feats).parts
        except ValueError:
            continue
        if not p.is_dir() or not rel:
            continue
        if kind == "task" and not (len(rel) >= 3 and rel[1] == "tasks"):
            continue
        return name
    raise GitHubError(f"{kind} directory {path} is not under a registered workspace's features")


def resolve_workspace(cwd, workspace=None, feature_dir=None, task_dir=None):
    """(name, None) for an owning workspace, (None, "standalone") for a verified checkout no workspace registers.
    Raises GitHubError for any config error, malformed context or ambiguity."""
    owners = set()
    if task_dir:
        owners.add(_artifact_owner(task_dir, "task"))
    if feature_dir:
        owners.add(_artifact_owner(feature_dir, "feature"))
    if len(owners) > 1:
        raise GitHubError("the feature and task directories belong to different workspaces")
    if owners:
        return owners.pop(), None
    named = workspace or os.environ.get("FLOWY_WS") or ""
    if named:
        if not NAME_RE.match(named) or ".." in named:
            raise GitHubError(f"invalid workspace name {named!r}")
        if not (_wsroot() / named / "flowy.yaml").is_file():
            raise GitHubError(f"no workspace {named}")
        return named, None
    top = _checkout_top(cwd)
    if top is None:
        raise GitHubError("not in a git repo (or set FLOWY_WS)")
    found = [n for n in _all_workspaces() if _registered_repo(n, _load_cfg(n)) == top]
    if len(found) > 1:
        raise GitHubError(f"ambiguous: {', '.join(found)} all register {top}")
    if found:
        return found[0], None
    return None, "standalone"


def _token_cmd_of(name, cfg):
    gh = cfg.get("github")
    if gh is None:
        return None
    if not isinstance(gh, dict):
        raise GitHubError(f"workspace {name}: github must be a mapping")
    cmd = gh.get("token_cmd")
    if cmd is None:
        return None
    if not isinstance(cmd, str):
        raise GitHubError(f"workspace {name}: github.token_cmd must be a string")
    return cmd if cmd.strip() else None


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _evaluate_token(name, cmd, repo, deadline):
    """Run github.token_cmd once from the registered checkout with private output; returns the token."""
    if repo is None or not repo.is_dir():
        raise GitHubError(f"workspace {name}: its registered repo is missing, cannot run github.token_cmd")
    env = dict(os.environ)
    for k in ("GH_DEBUG", "DEBUG", "GH_TOKEN", "GITHUB_TOKEN"):
        env.pop(k, None)
    try:
        proc = subprocess.Popen(cmd, shell=True, cwd=repo, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True)
    except OSError:
        raise GitHubError(f"workspace {name}: github.token_cmd could not start")
    try:
        out, _ = proc.communicate(timeout=deadline.left("github.token_cmd"))
    except (subprocess.TimeoutExpired, GitHubError):
        _kill_group(proc)
        try:
            proc.communicate(timeout=2)
        except subprocess.TimeoutExpired:
            for f in (proc.stdout, proc.stderr):
                if f:
                    f.close()
        raise GitHubError(f"workspace {name}: github.token_cmd timed out")
    finally:
        _kill_group(proc)
    if proc.returncode != 0:
        raise GitHubError(f"workspace {name}: github.token_cmd failed (exit {proc.returncode})")
    token = out.decode("utf-8", "replace")
    token = re.sub(r"(\r?\n)+$", "", token)
    if not token.strip():
        raise GitHubError(f"workspace {name}: github.token_cmd produced no token")
    if re.search(r"\s|[\x00-\x1f\x7f]", token):
        raise GitHubError(f"workspace {name}: github.token_cmd output is not a single-line token")
    return token


def _remote_host(url):
    url = url.strip()
    m = re.match(r"^[A-Za-z][A-Za-z0-9+.-]*://(?:[^@/]*@)?([^/:]+)", url)
    if not m:
        m = re.match(r"^(?:[^@/]+@)?([^/:]+):", url)
    return m.group(1).lower() if m else None


def _remote_hosts(path):
    r = subprocess.run(["git", "remote", "-v"], cwd=path, capture_output=True, text=True)
    if r.returncode != 0:
        return set()
    hosts = set()
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            hosts.add(_remote_host(parts[1]) or "?")
    return hosts


def _flag_values(args, longs, shorts=()):
    """Values given to a flag, or True for a valueless use, in order."""
    out = []
    i = 0
    while i < len(args):
        a = args[i]
        for lg in longs:
            if a == lg:
                out.append(args[i + 1] if i + 1 < len(args) else "")
                i += 1
                break
            if a.startswith(lg + "="):
                out.append(a[len(lg) + 1:])
                break
        else:
            for sh in shorts:
                if a == sh:
                    out.append(args[i + 1] if i + 1 < len(args) else "")
                    i += 1
                    break
                if a.startswith(sh) and len(a) > 2 and not a.startswith("--"):
                    out.append(a[2:])
                    break
        i += 1
    return out


def _has_flag(args, longs, shorts=()):
    for a in args:
        if a in longs or a in shorts or any(a.startswith(lg + "=") for lg in longs):
            return True
    return False


def _host_of_repo_ref(ref, bare_ok_host):
    """Host a repo reference selects, or None for a bare OWNER/NAME (needs the effective host)."""
    if URL_RE.match(ref):
        h = _remote_host(ref)
        if not h:
            raise GitHubError(f"unsupported repository reference {ref!r}")
        return h
    m = HOSTED_REPO_RE.match(ref)
    if m:
        return m.group(1).lower()
    if BARE_REPO_RE.match(ref):
        return None
    raise GitHubError(f"unsupported repository reference {ref!r}")


def _check_configured_args(args, cwd, repo):
    """Reject forms that can expose or forward the credential or pick an unsupported host."""
    if len(args) < 1:
        raise GitHubError("no GitHub command given")
    group = args[0]
    if group in DENIED_GROUPS:
        raise GitHubError(f"'gh {group}' is not available with a workspace credential")
    sub = args[1] if len(args) > 1 else ""
    if _has_flag(args, ("--web", "--show-token"), ("-w",)):
        raise GitHubError("browser and credential-display flags are not available with a workspace credential")
    if sub in ("create", "edit") and _has_flag(args, ("--editor",), ("-e",)):
        raise GitHubError("editor flags are not available with a workspace credential")
    if group in ("issue", "pr") and sub == "create":
        if not _flag_values(args, ("--title",), ("-t",)) and not _has_flag(args, ("--fill", "--fill-first"), ("-f",)):
            raise GitHubError(f"'gh {group} create' needs --title; prompting is not available")
        if not (_flag_values(args, ("--body", "--body-file"), ("-b", "-F")) or
                _has_flag(args, ("--fill", "--fill-first"), ("-f",))):
            raise GitHubError(f"'gh {group} create' needs --body or --body-file; prompting is not available")
        if group == "pr" and not _flag_values(args, ("--head",), ("-H",)):
            raise GitHubError("'gh pr create' needs an explicit --head that is already published")
    hosts = set()
    explicit = False
    env_repo = os.environ.get("GH_REPO")
    refs = _flag_values(args, ("--repo",), ("-R",))
    if env_repo and not refs:
        refs = [env_repo]
    for h in _flag_values(args, ("--hostname",)):
        hosts.add(h.lower())
    for ref in refs:
        explicit = True
        hosts.add(_host_of_repo_ref(ref, None))
    positional = [a for a in args[2:] if not a.startswith("-")]
    if group == "repo":
        for a in positional[:1]:
            explicit = True
            hosts.add(_host_of_repo_ref(a, None))
    for a in args[1:]:
        if URL_RE.match(a):
            hosts.add(_host_of_repo_ref(a, None))
    env_host = os.environ.get("GH_HOST", "").strip().lower()
    if env_host and env_host != GITHUB_COM:
        raise GitHubError(f"GH_HOST={env_host} is not supported with a workspace credential (github.com only)")
    named = {h for h in hosts if h}
    if any(h != GITHUB_COM for h in named):
        raise GitHubError("only github.com targets are supported with a workspace credential")
    needs_checkout_host = (None in hosts) or not explicit
    if needs_checkout_host and env_host != GITHUB_COM:
        remote_hosts = _remote_hosts(cwd) if _checkout_top(cwd) else set()
        if not remote_hosts and repo is not None:
            remote_hosts = _remote_hosts(repo)
        if remote_hosts != {GITHUB_COM}:
            raise GitHubError("cannot determine a supported github.com target for this checkout; "
                              "pass -R github.com/OWNER/NAME")


def _gh_env(token):
    env = dict(os.environ)
    for k in ("GH_DEBUG", "DEBUG", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN",
              "GH_BROWSER", "BROWSER", "GH_EDITOR", "GIT_EDITOR", "EDITOR", "VISUAL"):
        env.pop(k, None)
    env.update({"GH_TOKEN": token, "GH_PROMPT_DISABLED": "1", "GH_PAGER": "cat", "PAGER": "cat",
                "GH_NO_UPDATE_NOTIFIER": "1", "GH_NO_EXTENSION_UPDATE_NOTIFIER": "1", "NO_COLOR": "1"})
    return env


def _run(args, *, cwd, workspace, feature_dir, task_dir, allow_standalone, timeout, stdin, configured_args, capture):
    args = [str(a) for a in args]
    deadline = _Deadline(timeout)
    name, standalone = resolve_workspace(cwd, workspace, feature_dir, task_dir)
    token = None
    repo = None
    if name is not None:
        cfg = _load_cfg(name)
        cmd = _token_cmd_of(name, cfg)
        repo = _registered_repo(name, cfg)
        if cmd is not None:
            full = args + [str(a) for a in configured_args]
            try:
                _check_configured_args(full, str(cwd), repo)
            except GitHubError as e:
                raise GitHubError(f"workspace {name}: {e}")
            token = _evaluate_token(name, cmd, repo, deadline)
            args = full
    elif not allow_standalone:
        raise GitHubError(f"no workspace registers the checkout at {cwd} (flowy list)")
    try:
        left = deadline.left("gh")
    except GitHubError as e:
        raise GitHubError(f"workspace {name}: {e}")
    kw = {"cwd": str(cwd), "stdin": stdin, "timeout": left}
    if token is None:
        kw["env"] = None
        if capture:
            kw.update(capture_output=True, text=True)
        try:
            return subprocess.run(["gh", *args], **kw)
        except subprocess.TimeoutExpired:
            raise GitHubError("gh timed out")
        except FileNotFoundError:
            raise GitHubError("gh was not found on PATH")
    kw.update(env=_gh_env(token), capture_output=True, text=True)
    try:
        r = subprocess.run(["gh", *args], **kw)
    except subprocess.TimeoutExpired:
        raise GitHubError(f"workspace {name}: gh timed out")
    except FileNotFoundError:
        raise GitHubError("gh was not found on PATH")
    return subprocess.CompletedProcess(r.args, r.returncode, (r.stdout or "").replace(token, "***"),
                                       (r.stderr or "").replace(token, "***"))


def run_gh(args, *, cwd, workspace=None, feature_dir=None, task_dir=None, allow_standalone=False,
           timeout=None, stdin=None, configured_args=()):
    """Run `gh args` from `cwd` under the owning workspace's credential; returns a CompletedProcess whose output
    has the token redacted. A workspace without github.token_cmd (or, with allow_standalone, a verified checkout no
    workspace registers) runs gh natively with the unchanged environment. Raises GitHubError before invoking gh
    on any resolution, token or target problem; gh's own exit status is returned as is.
    Precedence: artifact owner (task_dir, feature_dir), then `workspace`, then FLOWY_WS, then the checkout."""
    return _run(args, cwd=cwd, workspace=workspace, feature_dir=feature_dir, task_dir=task_dir,
                allow_standalone=allow_standalone, timeout=timeout, stdin=stdin,
                configured_args=configured_args, capture=True)


def main(argv):
    """`flowy gh [--task-dir DIR] <issue|pr|repo ...>`"""
    task_dir = None
    argv = list(argv)
    if argv[:1] == ["--task-dir"]:
        if len(argv) < 2:
            print("flowy gh: --task-dir needs a directory", file=sys.stderr)
            return 2
        task_dir = argv[1]
        argv = argv[2:]
    if len(argv) < 2 or argv[1] not in CLI_VERBS.get(argv[0], ()):
        print("usage: flowy gh [--task-dir DIR] issue view|list|create|edit | pr view|list|create|checks | repo view ...",
              file=sys.stderr)
        return 2
    try:
        r = _run(argv, cwd=os.getcwd(), workspace=None, feature_dir=None, task_dir=task_dir,
                 allow_standalone=False, timeout=None, stdin=None, configured_args=(), capture=False)
    except GitHubError as e:
        print(f"flowy gh: {e}", file=sys.stderr)
        return 2
    if r.stdout:
        sys.stdout.write(r.stdout)
    if r.stderr:
        sys.stderr.write(r.stderr)
    return r.returncode


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
