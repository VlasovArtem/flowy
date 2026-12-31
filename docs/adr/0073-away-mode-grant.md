# 0073. Accept AI plan approval only under a developer-started, expiring away grant

Status: Accepted
Date: 2026-12-31
Feature: 872_away-mode
Supersedes: - (amends 0026 point 5) | Superseded by: -

## Context
ADR 0026 lets only the developer (board or CLI outside agents) approve a plan. Away runs stop there; `--automation` (0024) skips the review. `plan_approval` stores no approver (bin/flowy-state:3120-3133). Agents run as the developer's user and no sandbox exists (#268, #273).

## Decision
We will accept an AI plan approval only while a grant made by `flowy away on` is valid: named scope, mandatory duration (max 72h) and budget, kept in `~/.config/flowy/away.json`. `flowy-state` checks the grant and the time itself, requires an approver name, refuses the plan's author sessions and other workspaces, and binds the approval to the reviewed plan revision (sha256) and, for a model, to an open review round. `on` adds only `flowy away approve|reject|review` allow rules, records which it added, and they are removed at `off` or by a sweep after expiry. The developer's typed confirmation and the environment check are guards against mistakes, not a security boundary.

## Alternatives considered
- Extend `--automation` to approve - it has no grant, expiry or reviewer.
- Wait for the sandbox (milestone 4) - blocks away runs for a whole milestone.
- Allow all of `flowy-state` - far wider than the one action needed.

## Consequences
- Good: runs continue with a second model's review, visibly marked.
- Bad / cost: an agent can still forge the grant file or a developer answer; documented in docs/trust-boundaries.md. Coordinator, implementer and fixer spawn profiles already pre-allow `bin/*`, so there only the checks in `flowy-state` protect `away approve`, not the developer's rules.
- The approval is bound to the revision only at the moment it is recorded; gates test presence, as for the developer, except while an AI review is open (no todo task starts), and task plans written afterwards are not covered (`away status` shows a changed plan).
- Follow-ups: enforce with the sandbox (#273); the developer runs the permission test.
