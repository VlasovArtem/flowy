#!/usr/bin/env python3
"""Resolve and validate directional linked_workspaces in flowy.yaml."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

_BIN_DIR = str(Path(__file__).resolve().parent)
if _BIN_DIR not in sys.path:
    sys.path.insert(0, _BIN_DIR)


class YamlLoadError(Exception):
    """Raised when yq fails to parse a flowy.yaml file."""


class RepoValidationError(Exception):
    """Raised when a target repository path is not a valid committed git repo."""


def expand_path(raw: str, home: Path) -> Path:
    """Expand a leading ~ or ~/ against the provided home directory."""
    if raw == "~":
        return home
    if raw.startswith("~/"):
        return home / raw[2:]
    return Path(raw)


def load_yaml_json(path: Path) -> dict:
    """Parse a YAML file via yq -o=json and return a dict."""
    try:
        proc = subprocess.run(
            ["yq", "-o=json", ".", str(path)],
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as err:
        detail = (err.stderr or "").strip() or str(err)
        raise YamlLoadError(f"failed to parse {path}: {detail}") from err
    except OSError as err:
        raise YamlLoadError(f"failed to parse {path}: {err}") from err
    try:
        data = json.loads(proc.stdout or "{}")
    except json.JSONDecodeError as err:
        raise YamlLoadError(f"invalid JSON from yq for {path}: {err}") from err
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise YamlLoadError(f"expected mapping in {path}, got {type(data).__name__}")
    return data


def is_safe_workspace_name(name: object) -> bool:
    """Return True if name is a safe single-segment workspace directory name."""
    if not isinstance(name, str) or not name:
        return False
    if name in (".", "..") or ".." in name:
        return False
    if "/" in name or "\\" in name or "\x00" in name:
        return False
    if any(ord(c) < 32 or ord(c) == 127 or c.isspace() for c in name):
        return False
    return True


def validate_git_repo(repo_path: Path) -> str:
    """Verify repo_path is a git repo root with a resolvable HEAD commit SHA."""
    if not repo_path.is_dir():
        raise RepoValidationError(f"repository directory does not exist: {repo_path}")

    git_env = {
        k: v
        for k, v in os.environ.items()
        if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE")
    }
    top_proc = subprocess.run(
        ["git", "-C", str(repo_path), "rev-parse", "--path-format=absolute", "--show-toplevel"],
        capture_output=True,
        text=True,
        env=git_env,
    )
    if top_proc.returncode != 0:
        raise RepoValidationError(f"not a git repository: {repo_path}")

    toplevel = Path(top_proc.stdout.strip()).resolve()
    if toplevel != repo_path.resolve():
        raise RepoValidationError(
            f"path is inside parent git repository {toplevel}, not a repository root: {repo_path}"
        )

    head_proc = subprocess.run(
        ["git", "-C", str(repo_path), "rev-parse", "--verify", "--quiet", "HEAD^{commit}"],
        capture_output=True,
        text=True,
        env=git_env,
    )
    sha = head_proc.stdout.strip()
    if head_proc.returncode != 0 or len(sha) != 40:
        raise RepoValidationError(f"repository has no commits or unresolvable HEAD: {repo_path}")
    return sha


def _diag(
    kind: str,
    index: int | None,
    workspace: str | None,
    message: str,
    hint: str,
) -> dict:
    return {
        "kind": kind,
        "index": index,
        "workspace": workspace,
        "message": message,
        "hint": hint,
    }


def resolve_linked_workspaces(
    ws_dir: Path | str,
    ws_root: Path | str | None = None,
    home: Path | str | None = None,
    cfg: dict | None = None,
) -> dict:
    """Resolve and validate linked_workspaces declared in a workspace's flowy.yaml. ConfigError when the registry
    lists that dir under an invalid or duplicated name."""
    import flowy_config  # here: flowy_config imports this module

    ws_path = Path(ws_dir)
    root_path = Path(ws_root) if ws_root is not None else None  # None: the registry of workspaces/
    try:
        owning = flowy_config.workspace_name_of(ws_path, root_path)
    except flowy_config.ConfigError:
        # a duplicated or invalid name is refused; an owner file that does not parse yields the `malformed` result
        if cfg is not None:
            raise
        try:
            load_yaml_json(ws_path / "flowy.yaml")
        except YamlLoadError:
            owning = None
        else:
            raise
    if owning is None:  # a dir that no registry lists: its folder name, its parent as the root
        owning = ws_path.name  # workspace-name-ok
        root_path = root_path or ws_path.parent
    home_path = Path(home) if home is not None else Path.home()

    if cfg is None:
        owner_yaml = ws_path / "flowy.yaml"
        try:
            cfg = load_yaml_json(owner_yaml)
        except YamlLoadError as err:
            return {
                "workspace": owning,
                "links": [],
                "diagnostics": [
                    _diag(
                        "malformed",
                        None,
                        None,
                        str(err),
                        f"fix syntax errors in {owner_yaml}",
                    )
                ],
            }

    raw = cfg.get("linked_workspaces")
    if raw is None or raw == []:
        return {"workspace": owning, "links": [], "diagnostics": []}

    if not isinstance(raw, list):
        return {
            "workspace": owning,
            "links": [],
            "diagnostics": [
                _diag(
                    "malformed",
                    None,
                    None,
                    f"linked_workspaces must be a list, got {type(raw).__name__}",
                    "set linked_workspaces to a list of {workspace: <name>, context?: <hint>} entries",
                )
            ],
        }

    links: list[dict] = []
    diagnostics: list[dict] = []
    seen: set[str] = set()

    for idx, entry in enumerate(raw):
        if not isinstance(entry, dict):
            diagnostics.append(
                _diag(
                    "malformed",
                    idx,
                    None,
                    f"linked_workspaces[{idx}] must be a mapping",
                    "use {workspace: <name>, context?: <hint>}",
                )
            )
            continue

        name = entry.get("workspace")
        if not is_safe_workspace_name(name):
            diagnostics.append(
                _diag(
                    "malformed",
                    idx,
                    name if isinstance(name, str) else None,
                    f"linked_workspaces[{idx}].workspace is missing or invalid",
                    "provide a registered workspace name without slashes, spaces, or '..'",
                )
            )
            continue

        if name in seen:
            diagnostics.append(
                _diag(
                    "duplicate",
                    idx,
                    name,
                    f"duplicate linked workspace '{name}'",
                    "remove duplicate linked_workspaces entries",
                )
            )
            continue

        seen.add(name)

        context = entry.get("context")
        if context is not None and not isinstance(context, str):
            diagnostics.append(
                _diag(
                    "malformed",
                    idx,
                    name,
                    f"linked_workspaces[{idx}].context must be a string",
                    "set context to a short string or omit it",
                )
            )
            continue

        if name == owning:
            diagnostics.append(
                _diag(
                    "self",
                    idx,
                    name,
                    f"workspace '{name}' cannot link to itself",
                    "remove the self-referential entry from linked_workspaces",
                )
            )
            continue

        try:
            target_dir = flowy_config.workspace_dir(name, root_path)
        except flowy_config.UnknownWorkspace:
            missing = (root_path or flowy_config.WSROOT) / name / "flowy.yaml"
            diagnostics.append(
                _diag(
                    "unknown",
                    idx,
                    name,
                    f"unknown linked workspace '{name}' (missing {missing})",
                    f"register '{name}' with flowy workspace add or remove it from linked_workspaces",
                )
            )
            continue
        except flowy_config.ConfigError as err:
            own_yaml = (root_path or flowy_config.WSROOT) / name / "flowy.yaml"
            try:
                load_yaml_json(own_yaml)
                kind, hint = "malformed", "fix the name: of the workspaces named in the message"
            except YamlLoadError:
                kind, hint = "invalid_repo", "fix the YAML syntax of the target flowy.yaml"
            except OSError:
                kind, hint = "malformed", "fix the name: of the workspaces named in the message"
            diagnostics.append(_diag(kind, idx, name, str(err), hint))
            continue

        target_yaml = target_dir / "flowy.yaml"
        if not target_yaml.is_file():
            diagnostics.append(
                _diag(
                    "unknown",
                    idx,
                    name,
                    f"unknown linked workspace '{name}' (missing {target_yaml})",
                    f"register '{name}' with flowy workspace add or remove it from linked_workspaces",
                )
            )
            continue

        try:
            target_cfg = load_yaml_json(target_yaml)
        except YamlLoadError as err:
            diagnostics.append(
                _diag(
                    "invalid_repo",
                    idx,
                    name,
                    str(err),
                    f"fix syntax errors in {target_yaml}",
                )
            )
            continue

        try:
            repo_path = flowy_config.workspace_repo(target_dir, home=home_path)
        except flowy_config.ConfigError as err:
            diagnostics.append(_diag("invalid_repo", idx, name, str(err), f"fix {target_dir / flowy_config.LOCAL_FILE}"))
            continue
        if repo_path is None:
            diagnostics.append(
                _diag(
                    "invalid_repo",
                    idx,
                    name,
                    f"linked workspace '{name}' has missing or empty repo in flowy.yaml",
                    f"set repo: in {target_yaml}",
                )
            )
            continue

        if not repo_path.is_dir():
            diagnostics.append(
                _diag(
                    "unavailable",
                    idx,
                    name,
                    f"linked workspace '{name}' repo directory not found: {repo_path}",
                    f"check out the repository at {repo_path} or update repo: in {target_yaml}",
                )
            )
            continue

        try:
            sha = validate_git_repo(repo_path)
        except RepoValidationError as err:
            diagnostics.append(
                _diag(
                    "invalid_repo",
                    idx,
                    name,
                    str(err),
                    f"ensure {repo_path} is a git repository root with at least one commit",
                )
            )
            continue

        links.append(
            {
                "workspace": name,
                "context": (context or "").strip(),
                "workspace_dir": str(target_dir.resolve()),
                "repo": str(repo_path.resolve()),
                "head": sha,
            }
        )

    return {"workspace": owning, "links": links, "diagnostics": diagnostics}


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for flowy_links."""
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2 or args[0] != "resolve":
        sys.stderr.write("usage: flowy_links.py resolve <ws-dir>\n")
        return 2
    import flowy_config
    try:
        result = resolve_linked_workspaces(args[1])
    except flowy_config.ConfigError as err:
        sys.stderr.write(f"flowy: {err}\n")
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
