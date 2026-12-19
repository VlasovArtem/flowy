# 0030. Delete only what the merged PR contains, and let the board clean automatically on opt-in

Status: Accepted
Date: 2026-12-19
Feature: 309_feature-cleanup
Supersedes: 0026 (in part: points 4 and 5, branch deletion by cleanup) | Superseded by: -

## Context
Issue 309 asks to delete worktrees, local and remote branches of merged tasks, by button and automatically.
Nothing deletes local branches today; `flowy-state close` deletes a remote ref only on request (`bin/flowy-state:1007-1019`).
ADR 0018: the board acts only through flowy-state. ADR 0026: authority comes only from recorded approvals.
Squash merges make `git branch -d` refuse branches that are fully merged.

## Decision
We will implement cleanup as `flowy-state <feature> cleanup` (logic in `bin/flowy_cleanup.py`).
We will delete a branch only when its tip is the merged PR's head SHA or an ancestor of it, and only by compare-and-delete: `git update-ref -d <ref> <sha>` locally, GraphQL `updateRefs` with `beforeOid` remotely.
We will never force-remove a worktree, and keep anything whose safety cannot be verified as `blocked`.
We will run it without confirmation only when the developer set `cleanup.auto: true` in `flowy.yaml`; that setting is the recorded approval. All settings default to false.
This narrows ADR 0026: `flowy.yaml` is administrator policy (`docs/trust-boundaries.md`), and the merged-PR checks plus compare-and-delete replace the per-action approval. A manual run is confirmed by the developer on the board or in their shell; its hash is not an ADR 0026 approval record. Executing modes refuse to run inside agent sessions (environment markers, a guard against mistakes, not enforcement).
A branch also needs: PR MERGED, head branch and repo matching, base `epic/<feature>`, `git.base` or a task branch already merged into them after this one (AC-7), not protected, no open PR using it.

## Alternatives considered
- `git branch -d` / `-D` - `-d` refuses squash-merged branches, `-D` deletes unmerged commits.
- `gh api -X DELETE` after a SHA read - a push between read and delete is lost.
- A separate cron job - needs install per machine; the board already walks features.

## Consequences
- Good: no commit that is not in a merged PR can be removed by cleanup.
- Bad / cost: automatic cleanup runs only while the board runs.
- Bad / cost: ignored files go with a removed worktree; the automatic pass blocks on ones not listed as disposable.
- Follow-ups: docs/config.md, docs/stages.md, docs/runtime.md, docs/trust-boundaries.md.
