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

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))  # python3 -I does not add it
from flowy_launch import script_argv  # noqa: E402
import flowy_config  # noqa: E402


class TokenError(Exception):
    """Raised when the workspace lookup or github.token_cmd fails, times out or prints nothing."""


def find_flowy_bin():
    return shutil.which("flowy") or str(pathlib.Path(__file__).resolve().parent / "flowy")


def run_flowy_ws(ws_name, key, timeout=None):
    """The finished `flowy ws <key>` process with FLOWY_WS=<ws_name>."""
    env = dict(os.environ)
    env["FLOWY_WS"] = ws_name
    return subprocess.run([*script_argv(find_flowy_bin()), "ws", key], capture_output=True, text=True, env=env, timeout=timeout)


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


def token_env(ws_name, timeout=None, cwd=None):
    """Env dict for `gh`, with GH_TOKEN from github.token_cmd when configured. The token is never printed.
    The command runs in `cwd`, default the workspace repo (flowy.local.yaml over flowy.yaml) when it is a dir."""
    env = dict(os.environ)
    cmd = lookup_token_cmd(ws_name, timeout)
    if not cmd:
        return env
    if cwd is None:
        try:
            repo = flowy_config.workspace_repo(ws_name, _wsroot())
            cwd = repo if repo is not None and repo.is_dir() else None
        except (flowy_config.ConfigError, OSError, ValueError):
            cwd = None
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout, cwd=cwd)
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


class GitHubTimeout(GitHubError):
    """`gh` itself outlived the caller's timeout. It had started, so a write may have taken effect: do not blindly retry."""


HOME = pathlib.Path(__file__).resolve().parent.parent
GITHUB_COM = "github.com"
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
CLI_VERBS = {"issue": {"view", "list", "create", "edit"}, "pr": {"view", "list", "create", "checks"},
             "repo": {"view"}, "run": {"view"}}
DENIED_GROUPS = {"auth", "extension", "ext", "alias", "config", "browse", "codespace", "ssh-key", "gpg-key"}
URL_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*://")
HOSTED_REPO_RE = re.compile(r"^([^/\s]+\.[^/\s]+)/[^/\s]+/[^/\s]+$")
BARE_REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
JQ_ENV_RE = re.compile(r"\benv\b|\$ENV\b", re.I)
# flags of the supported gh commands that take a value, so the value is never mistaken for a target
VALUE_LONG = {"repo", "title", "body", "body-file", "head", "base", "jq", "template", "assignee", "label", "milestone",
              "project", "reviewer", "state", "search", "limit", "author", "json", "branch", "hostname", "interval",
              "mention", "app", "recover", "add-label", "remove-label", "add-assignee", "remove-assignee",
              "add-project", "remove-project", "add-reviewer", "remove-reviewer", "field", "raw-field", "header",
              "input", "method", "preview", "cache", "job"}
VALUE_SHORT = set("RtbFHBqTalmprsSLAi")


class _Deadline:
    def __init__(self, timeout):
        self.end = None if timeout is None else time.monotonic() + timeout

    def left(self, what, cap=None):
        if self.end is None:
            return cap
        rest = self.end - time.monotonic()
        if rest <= 0:
            raise GitHubError(f"{what} timed out")
        return rest if cap is None else min(cap, rest)


def _proc(argv, deadline, what, *, cwd=None, cap=None, env=None):
    """A finished subprocess bounded by the shared deadline; start failures and timeouts become GitHubError."""
    try:
        return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                              timeout=deadline.left(what, cap), env=env)
    except subprocess.TimeoutExpired:
        raise GitHubError(f"{what} timed out")
    except OSError:
        raise GitHubError(f"{argv[0]} is required for {what} but could not be started")


def _wsroot():
    return HOME / "workspaces"


def _ws_dir(name):
    """The dir of the registered workspace `name`; a missing, invalid or duplicated name is a GitHubError."""
    try:
        return flowy_config.workspace_dir(name, _wsroot())
    except flowy_config.ConfigError as err:
        raise GitHubError(str(err))


def _load_cfg(name, deadline, ydir=None):
    """The parsed flowy.yaml of workspace `name`; any read problem is an error, never an absence."""
    y = (ydir or _ws_dir(name)) / "flowy.yaml"
    if not y.is_file():
        raise GitHubError(f"no workspace {name}")
    r = _proc(["yq", "-o=json", ".", str(y)], deadline, f"reading the config of workspace {name}", cap=30)
    if r.returncode != 0:
        raise GitHubError(f"workspace {name}: cannot read {y}")
    try:
        cfg = json.loads(r.stdout or "null")
    except ValueError:
        raise GitHubError(f"workspace {name}: cannot read {y}")
    if not isinstance(cfg, dict):
        raise GitHubError(f"workspace {name}: {y} is not a mapping")
    return cfg


def _registered_repo(ws_dir):
    """The repo path of the workspace dir (flowy.local.yaml over flowy.yaml), or None when no repo is set.
    A file that cannot be read is a GitHubError, never an absent repo (ADR 0022)."""
    try:
        return flowy_config.workspace_repo(ws_dir)
    except flowy_config.ConfigError as err:
        raise GitHubError(str(err))


def _all_workspaces():
    return flowy_config.workspace_names(_wsroot())


def _clean_git_env():
    return {k: v for k, v in os.environ.items() if not (k.startswith("GIT_") and k in _REPO_GIT_VARS)}


_REPO_GIT_VARS = {"GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE", "GIT_PREFIX",
                  "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_NAMESPACE",
                  "GIT_CEILING_DIRECTORIES", "GIT_DISCOVERY_ACROSS_FILESYSTEM"}


def _checkout_top(cwd, deadline, clean_env=False):
    """The main repo of the checkout or linked worktree at cwd, or None when cwd is not inside a git repo.
    clean_env drops caller repo-local git variables (for probing registered paths)."""
    r = _proc(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], deadline,
              "resolving the git checkout", cwd=cwd, env=_clean_git_env() if clean_env else None)
    if r.returncode != 0 or not r.stdout.strip():
        return None
    return pathlib.Path(r.stdout.strip()).parent.resolve()


def _artifact_owner(path, kind):
    p = pathlib.Path(path).resolve()
    for _entry, real, message in flowy_config.broken_entries(_wsroot()):
        if (real / "features").resolve() in p.parents and p.is_dir():
            raise GitHubError(message)  # never "not under a registered workspace": the callers retry that one
    for name in _all_workspaces():
        feats = (_ws_dir(name) / "features").resolve()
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


def resolve_workspace(cwd, workspace=None, feature_dir=None, task_dir=None, deadline=None):
    """(name, None) for an owning workspace, (None, "standalone") for a verified checkout no workspace registers.
    Raises GitHubError for any config error, malformed or empty context, or ambiguity."""
    deadline = deadline or _Deadline(None)
    owners = set()
    for value, kind in ((task_dir, "task"), (feature_dir, "feature")):
        if value is not None:
            if not str(value).strip():
                raise GitHubError(f"the {kind} directory is empty")
            owners.add(_artifact_owner(value, kind))
    if len(owners) > 1:
        raise GitHubError("the feature and task directories belong to different workspaces")
    if owners:
        return owners.pop(), None
    named = workspace if workspace is not None else os.environ.get("FLOWY_WS")
    if workspace is not None or named:
        if not named or not NAME_RE.match(named) or ".." in named:
            raise GitHubError(f"invalid workspace name {named!r}")
        _ws_dir(named)
        return named, None
    top = _checkout_top(cwd, deadline)
    if top is None:
        raise GitHubError("not in a git repo (or set FLOWY_WS)")
    found, broken = [], []
    for entry, real, message in flowy_config.broken_entries(_wsroot()):
        if not (real / "flowy.yaml").is_file():
            continue  # a missing target registers no repo
        path = _registered_repo(real)
        if path is not None and ((_checkout_top(path, deadline, clean_env=True) if path.is_dir() else None) == top
                                 or path == top):
            raise GitHubError(f"cannot tell whether {top} is registered: {message}")
    for n in _all_workspaces():
        path = _registered_repo(_ws_dir(n))
        if path is None:
            broken.append(n)
            continue
        if (_checkout_top(path, deadline, clean_env=True) if path.is_dir() else None) == top or path == top:
            found.append(n)
    if len(found) > 1:
        raise GitHubError(f"ambiguous: {', '.join(found)} all register {top}")
    if found:
        return found[0], None
    if broken:
        raise GitHubError(f"cannot tell whether {top} is registered: workspace {', '.join(broken)} has no usable repo")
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
    if not cmd.strip():
        raise GitHubError(f"workspace {name}: github.token_cmd is blank")
    return cmd


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


def _evaluate_token(name, cmd, repo, deadline):
    """Run github.token_cmd once from the registered checkout with private output; returns the token."""
    if repo is None or not repo.is_dir():
        raise GitHubError(f"workspace {name}: its registered repo is missing, cannot run github.token_cmd")
    wait = deadline.left("github.token_cmd")
    env = dict(os.environ)
    for k in ("GH_DEBUG", "DEBUG", "GH_TOKEN", "GITHUB_TOKEN"):
        env.pop(k, None)
    env["FLOWY_WS"] = name
    try:
        proc = subprocess.Popen(cmd, shell=True, cwd=repo, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, start_new_session=True)
    except OSError:
        raise GitHubError(f"workspace {name}: github.token_cmd could not start")
    try:
        out, _ = proc.communicate(timeout=wait)
    except subprocess.TimeoutExpired:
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


def _remote_host(url, deadline=None, resolve_alias=True):
    """The host a remote URL names; ssh aliases and ssh.github.com resolve to the host they connect to."""
    url = url.strip()
    m = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*)://(?:[^@/]*@)?([^/:]+)", url)
    if m:
        scheme, host = m.group(1).lower(), m.group(2).lower()
        ssh = scheme in ("ssh", "git+ssh", "ssh+git")
    else:
        m = re.match(r"^(?:[^@/]+@)?([^/:]+):", url)
        if not m:
            return None
        host, ssh = m.group(1).lower(), True
    if ssh and resolve_alias and host != GITHUB_COM:
        if host == "ssh.github.com":
            return GITHUB_COM
        try:
            r = _proc(["ssh", "-G", host], deadline or _Deadline(None), "resolving the ssh host", cap=5)
        except GitHubError:
            return host
        for line in r.stdout.splitlines():
            if line.lower().startswith("hostname "):
                resolved = line.split(None, 1)[1].strip().lower()
                return GITHUB_COM if resolved in (GITHUB_COM, "ssh.github.com") else host
    return host


def _remote_hosts(path, deadline):
    r = _proc(["git", "remote", "-v"], deadline, "listing the git remotes", cwd=path)
    if r.returncode != 0:
        return set()
    hosts = set()
    for line in r.stdout.splitlines():
        parts = line.split()
        if len(parts) >= 2:
            hosts.add(_remote_host(parts[1], deadline) or "?")
    return hosts


def _parse_args(args):
    """Split gh arguments into (positionals, [(flag, value-or-None)]); short flags are expanded from clusters
    and `-x=value`/`-xvalue` forms. A missing value of a value-taking flag is the empty string."""
    pos, flags = [], []
    i = 0
    while i < len(args):
        a = args[i]
        i += 1
        if a == "--":
            pos.extend(args[i:])
            break
        if a.startswith("--"):
            name, eq, val = a[2:].partition("=")
            if eq:
                flags.append((name, val))
            elif name in VALUE_LONG:
                flags.append((name, args[i] if i < len(args) else ""))
                i += 1
            else:
                flags.append((name, None))
        elif a.startswith("-") and len(a) > 1:
            j = 1
            while j < len(a):
                c = a[j]
                rest = a[j + 1:]
                if c in VALUE_SHORT:
                    if rest:
                        val = rest[1:] if rest.startswith("=") else rest
                    else:
                        val = args[i] if i < len(args) else ""
                        i += 1
                    flags.append((c, val))
                    break
                if rest.startswith("="):
                    flags.append((c, rest[1:]))
                    break
                flags.append((c, None))
                j += 1
        else:
            pos.append(a)
    return pos, flags


def _values(flags, *names):
    return [v for n, v in flags if n in names]


def _host_of_repo_ref(ref):
    """Host a repo reference selects, or None for a bare OWNER/NAME (needs the effective host)."""
    if URL_RE.match(ref):
        h = _remote_host(ref, resolve_alias=False)
        if not h:
            raise GitHubError(f"unsupported repository reference {ref!r}")
        return h
    m = HOSTED_REPO_RE.match(ref)
    if m:
        return m.group(1).lower()
    if BARE_REPO_RE.match(ref):
        return None
    raise GitHubError(f"unsupported repository reference {ref!r}")


def _check_configured_args(args, cwd, repo, deadline=None):
    """Reject forms that can expose or forward the credential or pick an unsupported host."""
    deadline = deadline or _Deadline(None)
    if not args:
        raise GitHubError("no GitHub command given")
    pos, flags = _parse_args(args)
    group = pos[0] if pos else ""
    sub = pos[1] if len(pos) > 1 else ""
    if group in DENIED_GROUPS or args[0] in DENIED_GROUPS:
        raise GitHubError(f"'gh {args[0]}' is not available with a workspace credential")
    names = {n for n, _ in flags}
    if names & {"web", "show-token", "w"}:
        raise GitHubError("browser and credential-display flags are not available with a workspace credential")
    if sub in ("create", "edit") and names & {"editor", "e"}:
        raise GitHubError("editor flags are not available with a workspace credential")
    for filt in _values(flags, "jq", "q"):
        if JQ_ENV_RE.search(filt or ""):
            raise GitHubError("a jq filter that reads the environment is not available with a workspace credential")
    fill = bool(names & {"fill", "fill-first", "f"})
    if group in ("issue", "pr") and sub == "create":
        if not _values(flags, "title", "t") and not fill:
            raise GitHubError(f"'gh {group} create' needs --title; prompting is not available")
        if not _values(flags, "body", "body-file", "b", "F") and not fill:
            raise GitHubError(f"'gh {group} create' needs --body or --body-file; prompting is not available")
        if group == "pr":
            heads = _values(flags, "head", "H")
            if not heads or not (heads[-1] or "").strip():
                raise GitHubError("'gh pr create' needs an explicit, non-empty --head that is already published")
    hosts = set()
    explicit = False
    refs = _values(flags, "repo", "R")
    if not refs and os.environ.get("GH_REPO"):
        refs = [os.environ["GH_REPO"]]
    for ref in refs:
        explicit = True
        hosts.add(_host_of_repo_ref(ref or ""))
    for h in _values(flags, "hostname"):
        hosts.add((h or "").lower())
    if group == "repo" and len(pos) > 2:
        explicit = True
        hosts.add(_host_of_repo_ref(pos[2]))
    for a in pos[2:] if group != "repo" else pos[3:]:
        if URL_RE.match(a):
            hosts.add(_host_of_repo_ref(a))
    env_host = os.environ.get("GH_HOST", "").strip().lower()
    if env_host and env_host != GITHUB_COM:
        raise GitHubError(f"GH_HOST={env_host} is not supported with a workspace credential (github.com only)")
    if any(h and h != GITHUB_COM for h in hosts):
        raise GitHubError("only github.com targets are supported with a workspace credential")
    if (None in hosts or not explicit) and env_host != GITHUB_COM:
        remote_hosts = _remote_hosts(cwd, deadline) if _checkout_top(cwd, deadline) else set()
        if not remote_hosts and repo is not None and repo.is_dir():
            remote_hosts = _remote_hosts(repo, deadline)
        if remote_hosts != {GITHUB_COM}:
            raise GitHubError("cannot determine a supported github.com target for this checkout; "
                              "pass -R github.com/OWNER/NAME")


def _gh_env(token):
    env = dict(os.environ)
    for k in ("GH_DEBUG", "DEBUG", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN",
              "GH_BROWSER", "BROWSER", "GH_EDITOR", "GIT_EDITOR", "EDITOR", "VISUAL"):
        env.pop(k, None)
    env.update({"GH_TOKEN": token, "GH_HOST": GITHUB_COM, "GH_PROMPT_DISABLED": "1", "GH_PAGER": "cat",
                "PAGER": "cat", "GH_NO_UPDATE_NOTIFIER": "1", "GH_NO_EXTENSION_UPDATE_NOTIFIER": "1",
                "NO_COLOR": "1"})
    return env


def _run(args, *, cwd, workspace, feature_dir, task_dir, allow_standalone, timeout, stdin, configured_args, capture):
    args = [str(a) for a in args]
    deadline = _Deadline(timeout)
    if not os.path.isdir(cwd):
        raise GitHubError(f"{cwd} is not a directory")
    name, standalone = resolve_workspace(cwd, workspace, feature_dir, task_dir, deadline)
    token = None
    repo = None
    if name is not None:
        cfg = _load_cfg(name, deadline)
        cmd = _token_cmd_of(name, cfg)
        repo = _registered_repo(_ws_dir(name))
        if cmd is not None:
            full = args + [str(a) for a in configured_args]
            try:
                _check_configured_args(full, str(cwd), repo, deadline)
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
            raise GitHubTimeout("gh timed out")
        except FileNotFoundError:
            raise GitHubError("gh was not found on PATH")
    kw.update(env=_gh_env(token), capture_output=True, text=True)
    try:
        r = subprocess.run(["gh", *args], **kw)
    except subprocess.TimeoutExpired:
        raise GitHubTimeout(f"workspace {name}: gh timed out")
    except FileNotFoundError:
        raise GitHubError("gh was not found on PATH")
    return subprocess.CompletedProcess(r.args, r.returncode, (r.stdout or "").replace(token, "***"),
                                       (r.stderr or "").replace(token, "***"))


def run_gh(args, *, cwd, workspace=None, feature_dir=None, task_dir=None, allow_standalone=False,
           timeout=None, stdin=None, configured_args=()):
    """Run `gh args` from `cwd` under the owning workspace's credential; returns a CompletedProcess whose output
    has the token redacted. A workspace without github.token_cmd (or, with allow_standalone, a verified checkout no
    workspace registers) runs gh natively with the unchanged environment. Raises GitHubError before invoking gh
    on any resolution, token or target problem; gh's own exit status is returned as is. GitHubTimeout (a
    GitHubError) means gh itself timed out after starting, so a write may have taken effect.
    Precedence: artifact owner (task_dir, feature_dir), then `workspace`, then FLOWY_WS, then the checkout.
    An empty task_dir, feature_dir or workspace is an error, never "not given"."""
    return _run(args, cwd=cwd, workspace=workspace, feature_dir=feature_dir, task_dir=task_dir,
                allow_standalone=allow_standalone, timeout=timeout, stdin=stdin,
                configured_args=configured_args, capture=True)


def main(argv):
    """`flowy gh [--task-dir DIR] <issue|pr|repo|run view ...>`"""
    task_dir = None
    argv = list(argv)
    if argv[:1] == ["--task-dir"]:
        if len(argv) < 2:
            print("flowy gh: --task-dir needs a directory", file=sys.stderr)
            return 2
        task_dir = argv[1]
        argv = argv[2:]
    if len(argv) < 2 or argv[1] not in CLI_VERBS.get(argv[0], ()):
        print("usage: flowy gh [--task-dir DIR] issue view|list|create|edit | pr view|list|create|checks | repo view | run view ...",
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
