# 0037. Make a feature branch only for three or more tasks, and open its PR at the first task merge

Status: Accepted
Date: 2026-12-20
Feature: feature-status-epic-pr
Supersedes: - (amends 0029) | Superseded by: -

## Context
ADR 0029 creates `epic/<feature>` for every GitHub feature with an independent task and opens its PR only when every task has merged (`bin/flowy-task-step:310-358`, `bin/flowy-feature-pr:57-146`). One- and two-task features pay for an extra branch and PR. The developer wants the PR visible early, but GitHub refuses a PR with no commits between head and base. ADR 0013 makes `state.json` the source of truth; ADR 0006 keeps deterministic steps in scripts.

## Decision
We will create the feature branch only when the feature has 3 or more non-closed registered tasks at the time the first branch is made; a recorded feature branch is kept whatever the count becomes; a task whose base already names `epic/<feature>` creates it whatever the count. `flowy-state sync` will run `bin/flowy-feature-pr` after the state lock is released whenever the feature branch needs a PR (none recorded and a task merged) or a final update (all non-closed tasks merged and the recorded issue list differs), or must go back to draft (a recorded list and an unmerged task). The script opens a draft, and when all tasks are merged it rewrites the body and marks the PR ready. It records the body's issue list as `pr_issues`; if a task is later unmerged again, the PR goes back to draft. `release` also requires that the merged PR covers the feature branch. A failure never fails sync.

Every task on the feature branch, also one with `depends`, bases on it once the feature has one; an explicit stacked base (a dependency branch) stays, and `flowy-analyze` warns when a plan `Base` differs from the stored `base` (this supersedes the "tasks without dependencies" rule of ADR 0029).

## Alternatives considered
- An empty commit on the new branch, PR opened at once - the developer preferred no artificial commit.
- Let the orchestrator model open the PR - merges happen after its session ended.

## Consequences
- Good: small features go straight to `git.base`; the feature PR shows progress and is never ready too early.
- Bad / cost: `sync` can now write to GitHub (create, edit, ready); `sync` replaces a feature PR a developer closed with a new one only once all tasks are merged; running `flowy-feature-pr` directly opens a new draft as soon as one task is merged.
- Follow-ups: README, docs/config.md, docs/stages.md, trackers/github.md, flowy-feature skill, CHANGELOG.
