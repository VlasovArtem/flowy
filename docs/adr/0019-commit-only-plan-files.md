# 0019. Commit only the paths in the task plan's Files table

Status: Accepted
Date: 2026-12-14
Feature: 176_scoped-commits
Supersedes: - | Superseded by: 0026 (in part)

## Context
The coordinator commits with `git add -A` (skills/flowy-task/coordinator.md:30, 37, 41) and the branch step ignores
untracked files (`cmd_branch`'s `git status --untracked-files=no`), so an unrelated local file can enter a commit and stay in history.
ADR 0006 (Proposed) planned a `commit` step in `flowy-task-step`. The Files table of `0_plan.md` is free text today;
only `flowy-analyze` reads it.

## Decision
We will make every task commit go through `flowy-task-step commit`. The Files table is its contract: one literal
repo-relative file path per row, read by one parser (`bin/flowy_scope.py`) that `flowy-analyze` also uses. The step
stages only those paths, blocks on staged or tracked changes outside them, leaves other untracked files alone, and
blocks on a missing or unreadable scope, removes a file only for a `deleted` row, and undoes its own commit when a hook
put a path outside the scope into it. Widening the scope is a plan change the developer approves.

## Alternatives considered
- Keep `git add -A` with a check before it - the check is prose today, and a new file can appear between check and add.
- Let the implementer report the files to commit - the model that changes the files would also approve them.
- Also block on unrelated untracked files - a developer's scratch file would stop every commit.

## Consequences
- Good: unrelated files cannot enter task history; scope drift shows up as a blocked commit.
- Bad / cost: the plan must list every file, generated ones included; an unlisted one needs an approval round.
- Follow-ups: `flowy-pr-fixer` still uses `git add -A` (separate issue).
