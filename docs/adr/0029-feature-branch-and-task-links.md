# 0029. Create issues always, verify the task link at ship, and base tasks on a feature branch

Status: Accepted
Date: 2026-12-17
Feature: 244
Supersedes: - | Superseded by: -
Amended by: 0037 (feature branch only for 3+ tasks, feature PR opened at the first merge)

## Context
On GitHub repos `flowy-issues create` runs only after an ask-once question (`skills/flowy-feature/SKILL.md:82`), automation skips it, and `flowy-task-step ship` (`bin/flowy-task-step:517-559`) never checks that the PR body carries `Closes #<sub-issue>` / `Part of #<parent>`; only the coordinator prompt asks for it (`skills/flowy-task/coordinator.md:50`, ADR 0015). Every task branches from `git.base` or a dependency branch (`bin/flowy-task-step:272-361`), so unfinished feature work can land piecemeal on the base branch.

## Decision
We will, on workspaces with a resolvable `github.repo`:
- Always create the parent issue and one sub-issue per task at step 4, in automation runs too, without asking.
- Make `flowy-task-step ship` enforce the task link: it blocks (`SHIP-BLOCKED`) when the task has no open, reachable `issue`, and appends any missing `Closes #<task issue>` / `Part of #<parent>` line to the PR body.
- Create `epic/<feature>` (not `feature/<feature>`: git cannot hold that ref beside the task branches `feature/<feature>/<n>-<slug>` of ADR 0015) from `git.base` when the first task starts (an existing one is accepted when it shares history with `git.base`), record it in `state.json`, use it as the `base` of tasks without dependencies (superseded by ADR 0037: dependent tasks base on it too, an explicit stacked base stays; registered bases and in-flight features are never rewritten), protect it like `git.base`, and have `bin/flowy-feature-pr` open one draft PR from it into `git.base` (its body also closes the task issues, since task PRs do not merge into the default branch) when every non-closed task is merged; the developer merges it. `release` waits for that merge and refuses a feature branch with no feature PR; `close` closes the PR (and the branch with `--delete-branch`).
Workspaces without `github.repo` are unchanged; the automation change applies to GitHub only.

## Alternatives considered
- Keep asking before creating issues - the developer already decided "always" in #244.
- Check the PR link only in the coordinator prompt - a model can skip it; the script cannot.
- Task PRs straight to `git.base` - no integration point for a whole feature.

## Consequences
- Good: every task PR traces to a task issue; a feature lands as one reviewable PR.
- Bad / cost: one more branch and PR per feature; dependent PRs are not retargeted after their dependency merges.
- Follow-ups: docs and skill text updated in the same change.
