# 0084. Merge task PRs into the feature branch only on opt-in, never into the base branch

Status: Accepted
Date: 2027-01-02
Feature: 569_run-without-resident-model
Supersedes: - | Superseded by: -

## Context
Flowy opens draft task PRs and the developer merges them. With a feature branch (ADR 0037) dependent tasks wait for those merges, which was a manual step in both coordinator pilots. The developer still reviews the feature PR into `git.base`.

## Decision
We will let the coordinator mark ready and squash-merge a task PR only when `coordinator.merge_task_prs` is true (default false), the live PR base is the recorded feature branch, the task flow is finished with nothing open (action, PR round, request, need, review thread), checks passed, the head is the finished one, the recorded review is clean and the ship gate does not require a draft. It tries once per head commit and never merges into `git.base`. This narrows ADR 0026 for remote writes, as ADR 0031 did; the away `merge` grant (ADR 0073, #873) is a separate authority and is not used.

## Alternatives considered
- Always merge into the feature branch - changes what the developer approves without asking.
- Leave merges manual - the run cannot finish unattended.

## Consequences
- Good: a feature can reach a ready feature PR without hands.
- Bad / cost: with the opt-in, task PRs are reviewed by the developer only as part of the feature PR.
- Limit (accepted risk): the merge is opt-in and only into the feature branch; the helper pins the head (`--match-head-commit`) and checks the base in its last live read, but `gh pr merge` takes no base constraint, so a retarget to `git.base` between that read and the merge call is not closed client-side. A branch protection or ruleset on `git.base` that the merging identity cannot bypass is the operator's control.
- Follow-ups: document the setting in docs/config.md.
