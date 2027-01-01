# 0080. Merge the base into a task branch whose PR conflicts

Status: Accepted
Date: 2027-01-01
Feature: 1020_coordinator-pr-conflict
Supersedes: - | Superseded by: -

## Context
A task PR that conflicts with its base gets no CI run. The CI wait (bin/flowy-tick-step:696) blocks it after 600 s as
"developer required". ADR 0019 commits only the plan's Files paths; ADR 0021 ships only a fully validated tree.

## Decision
We will merge `origin/<base>` into the task branch (a merge commit, never a rebase or force-push). A script step does
the merge; the task's fix agent only edits the conflicted files when git cannot merge them, and the script concludes the
merge. The merge commit is the one exception to ADR 0019: it carries the paths the base changed and the resolved files.
Nothing is pushed before the required checks pass on the merged tree (ADR 0021). At most 2 merges per task attempt.

## Alternatives considered
- Rebase the task branch - needs a force-push and rewrites reviewed commits.
- GitHub "update branch" - cannot resolve conflicts, and pushes a tree no check has run on.
- Only a clearer stop reason - the developer still merges by hand.

## Consequences
- Good: a sibling merge no longer stops a task.
- Bad / cost: a conflict resolution gets no review round; checks and the PR review are what cover it.
- Follow-ups: docs/coordinator.md.
