# 0086. Let the leader script merge into the base branch under the merge grant, and let models answer only allow-listed questions

Status: Accepted
Date: 2027-01-02
Feature: 873_team-leader-mode
Supersedes: - (amends 0026 point 4 and 0084) | Superseded by: -

## Context
ADR 0084 keeps the coordinator out of `git.base`. ADR 0073 defines a `merge` grant scope that nothing uses. ADR 0026 treats external text as data and gives authority only to recorded approvals. Questions of a running feature wait on the developer's board.

## Decision
We will let only `flowy lead` merge into `git.base`, and only under a live `merge` grant with budget left, for an issue whose merge rule is `script`, with a recorded and unchanged plan approval, finished flows, a clean review of exactly the merged head (the finished task head; for a feature PR only merges of recorded task PRs), the confirmed non-empty required checks successful, paths inside the approved files and no CI workflow or `flowy.yaml` change, no open thread or change request, and `--match-head-commit`. The confirmation, plan hash, required checks and base are kept under `~/.config/flowy/`.

The leader's other remote writes are, under the confirmed plan: one CI rerun per head, marking a PR ready and closing linked sub-issues and the parent (merge grant), creating an issue up to the plan's maximum, the `plan-failed` label and comment and the milestone removal. Branch deletion stays with the existing cleanup and its keys (ADR 0031).

A model may answer only a plain task question (flow question `question`, not a scope question). Its answer is marked as a model answer, never starts with `allow`, and has no authority to widen scope or acceptance criteria. Every other need is the developer's. No model output approves, merges, grants or edits the away plan. That a feature session never merges into `git.base` is a prompt rule, not enforcement; branch protection is the control.

## Alternatives considered
- Let sessions merge their own small PRs (today) - no single gate.
- Merge without a grant after the confirmed plan - the plan is a file an agent can write; the grant has expiry and a typed confirmation.
- A deny list of developer-only needs - a new need kind would reach a model.

## Consequences
- Good: one merge gate; new need kinds default to the developer.
- Bad / cost: without the grant every feature waits at ready-for-merge. The grant can be forged by a process of the same user (0073), and `gh pr merge` takes no base constraint (0084); branch protection is the operator's control.
- Follow-ups: docs/trust-boundaries.md.
