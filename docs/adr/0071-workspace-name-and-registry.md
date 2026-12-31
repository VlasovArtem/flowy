# 0071. Read the workspace name from flowy.yaml and register outside workspaces by a pointer file

Status: Accepted
Date: 2026-12-30
Feature: 868_workspace-name-from-config
Supersedes: - | Superseded by: -

## Context
The name is the folder name under `workspaces/`, and code re-derives it from resolved paths (`fdir.parent.parent.name`), so a symlinked workspace gets the link target's name. A symlink is today the only way to keep workspace files in the service repo. `flowy.yaml` already carries `name:`, unused.

## Decision
We will take a workspace's name from `name:` in its `flowy.yaml`, or from its entry name when the key is absent. A registry entry is a folder `workspaces/<entry>/` or a file `workspaces/<entry>.path` whose one line is the workspace dir. Only `bin/flowy_config.py` maps names to dirs and paths to names. A duplicated or invalid name resolves to nothing. `flowy workspace add --path` grants agents access to that dir only.

A pointer line is stripped of whitespace and is absolute or starts with `~`; an empty file, more than one non-empty line or a relative path is a broken entry, never resolved against the cwd. Only a regular file `*.path` is a pointer; it is written atomically.

## Alternatives considered
- One `workspaces/registry.yaml` - a shared file to parse and lock.
- A stub folder with a `flowy.yaml` holding `path:` - two different files of one name.
- Keep symlinks and resolve carefully - each new caller can repeat the bug.

## Consequences
- Good: a workspace may live anywhere; folder names stop mattering.
- Bad / cost: every lookup reads each `flowy.yaml` once per process.
- Follow-ups: docs/config.md; optional move from the symlink to a `.path` file.
