---
feature: <KEY or short-name>
type: feature | fix | bugfix
approach: template <name> | planned
risk: low | medium | high
review: fast | standard | heavy
devtest: P0 | P0-P1 | P0-P2   (env: local | dev | both)
budget_usd: <expected total; stop and ask when exceeded by 50%>
status: draft | approved
approved_at:
---

# Plan: <title>

## Approach
<root cause (fix) or design (feature); the change in 5-15 lines; alternatives rejected in one line each>

## Risks
- <risk> → <how a task or test closes it>

## Tasks
One PR per task. Each task is testable and reviewable on its own and ideally starts from the base branch.

| # | Task | Depends on | Base | Review | Branch |
|---|---|---|---|---|---|
| 1 | <summary> | - | <git.base> | fast | <git.branch pattern> |

## AC coverage
| AC | Task | Tests | Dev scenario |
|---|---|---|---|
| AC-1 | 1 | <test names> | DT-01 |

## Dev testing cut
Tier <risk> → priorities <P0...>. Out of scope on dev and why: ...
