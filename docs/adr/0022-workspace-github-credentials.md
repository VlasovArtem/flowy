# 0022. Resolve GitHub CLI credentials for the owning workspace

Status: Accepted
Date: 2026-12-09
Feature: 72_workspace-github-auth
Supersedes: - | Superseded by: -

## Context

`github.token_cmd` currently affects issue creation, documented tracker reads, state close and board sync, each through its own per-caller lookup. PR shipping and feedback still inherit the active GitHub CLI account, and no shared runner enforces host, argument or timeout rules. Worktrees share a service repository and artifact-based helpers may run from another directory. Some trackers use a repository other than the workspace's default. Sync must continue to follow ADR 0013 on timeouts and lock scope.

## Decision

Use `flowy gh` for workflow commands and the same implementation for programmatic GitHub callers. Artifact callers use an owner verified against the canonical registered workspace. Other calls use an explicit workspace or the existing checkout and worktree resolver. Keep workspace absence distinct from resolution errors. Keep the GitHub repository and working directory chosen by the caller.

Evaluate the configured shell command privately from the registered service checkout for each GitHub CLI invocation. Validate the effective GitHub.com target and pass the token in `GH_TOKEN` only to the GitHub process. Reject unsupported hosts for configured auth and limit the workflow entry point to supported built-in commands. Do not expose auth or extension commands through it. Preserve native GitHub CLI behavior when the setting is absent, and return a safe workspace-specific error when configured auth fails. Keep existing Git transport credentials and leave the global GitHub CLI login unchanged. Use the same entry point for the read-only workspace access check in `flowy doctor`.

## Alternatives considered

- Switch the active GitHub account before every operation. This changes shared CLI state and can race between different workspaces.
- Export a session token to agents and companions. This extends credential lifetime and exposure to launchers and unrelated tools.
- Let every caller implement token lookup. The existing split already produces inconsistent behavior and error handling.

## Consequences

- GitHub account selection follows workspace ownership without changing repository targeting.
- Batch operations can fail between calls and must preserve successfully recorded progress. Existing caller timeouts must include credential lookup.
- Runtime coverage and permissions need to track the documented workflow command, while genuine standalone callers can retain the CLI login.
