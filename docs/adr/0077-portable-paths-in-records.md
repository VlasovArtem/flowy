# 0077. Write paths in shared records as tokens or ~

Status: Accepted
Date: 2026-12-31
Feature: 869_device-independent-data
Supersedes: - | Superseded by: -

## Context
Engine-written records outside `.run/` (validation results, events, cleanup log, notes and stop reasons in `state.json`) and agent-written notes hold absolute home paths. `bin/flowy_evidence.py` even compares a stored command with the live one, so a result made on another device never counts.

## Decision
We will pass every path-bearing text through `flowy_paths.to_portable(text, roots)` when an engine script writes a shared record. It replaces the longest matching root first, only at a path boundary: the task worktree to `$WORKTREE`, the repo to `$REPO`, the workspace's features folder to `$FEATURES`, the engine to `$FLOWY`, the home directory to `~`. Comparisons accept equal raw text or equal normalized text. Tokens are data: nothing builds a path to write or delete from one. Agent prose is checked, not intercepted: `flowy-portable check|fix`, and `flowy-analyze` fails on home paths in specs, ADR drafts and open plans. Files bound to an approval by hash are never rewritten.

`.run/`, `inbox/` and `cost/*.json` are local as a whole. `.run/` holds launch scripts, prompts with real paths, process files and raw tool output. What is worth sharing is written outside it.

## Alternatives considered
- Tokens inside `.run/` too - prompts and launch scripts need real paths, and raw transcripts of agents and revmux cannot be rewritten reliably.
- Only a cleanup script before commit - it is forgotten, and stored commands still would not compare.

## Consequences
- Good: shared records read the same on every device; validation evidence carries over.
- Bad / cost: a person copying a path from a record must resolve the token.
- Follow-ups: `docs/config.md` explains the tokens.
