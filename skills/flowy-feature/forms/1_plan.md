---
feature: <KEY or short-name>
type: feature | fix | bugfix
approach: template <name> | planned
risk: low | medium | high
review: fast | standard | heavy
budget_usd: <expected total; stop and ask when exceeded by 50%>
status: draft | approved
plan_review: <rounds run>/<max>, <open findings handed to the developer>
approved_at:
---

# Plan: <title>

## Approach
<root cause (fix) or design (feature); the change in 5-15 lines; alternatives rejected in one line each; cite linked-repo evidence as `<workspace>@<sha> <path>:<start>-<end>` when applicable>

## Decisions
One line per design choice this change makes (cite linked-repo evidence as `<workspace>@<sha> <path>:<start>-<end>` when relevant). Mark a choice `ADR` when it needs a record (see the flowy-feature skill, step 3): a draft goes to `adr/<NNNN>-<slug>.md` in this feature folder and is reviewed with the plan.
| # | Decision | Why | ADR |
|---|---|---|---|
| D1 | <choice> | <reason; rejected alternatives> | - or adr/<NNNN>-<slug>.md |

## Risks
- <risk> → <how a task or test closes it>

## Cross-service follow-ups
- <workspace>: <follow-up> (none if single-repo; planning notes only — never execute tasks in linked repos)

## Tasks
One PR per task. Each task is testable and reviewable on its own and ideally starts from the base branch.

| # | Task | Depends on | Base | Review | Branch |
|---|---|---|---|---|---|
| 1 | <summary> | - | <git.base> | fast | <git.branch pattern> |

## AC coverage
| AC | Task | Tests |
|---|---|---|
| AC-1 | 1 | <test names> |

## Plan review
| Round | Reviewer (lens) | Finding | Severity | Resolution |
|---|---|---|---|---|
