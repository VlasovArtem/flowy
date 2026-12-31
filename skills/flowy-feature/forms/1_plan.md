---
feature: <KEY or short-name>
type: feature | fix | bugfix
approach: template <name> | planned
risk: low | medium | high
developer_only: none | <what only the developer may decide or change>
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

## Consumers
Everything that reads or writes what this change alters. Include indirect readers: displays, recovery, other languages. Or `none: <reason>`.
| Changed item | Writers | Named readers (count) | Expected behaviour |
|---|---|---|---|
| <value, file or function> | <who writes it> | <names (count)> | <what each must do> |

## Invariants
Only for shared state: a stored value, file or external record with two or more writers, or written in one process or task and read in another. Or `none: <reason>`.
| Invariant | Owning task | Tasks that must keep it | Breaking example | Observable check |
|---|---|---|---|---|
| <what always holds> | <n> | <n, n> | <sequence that breaks it> | <test or command> |

## Complexity
The first line is `RAISED: <which triggers hold>` when any of these holds, else `none: <reason>`:
- a fact has two or more stored copies that must agree, or needs a repair pass
- an outward effect can be retried or sent by two paths
- a lifecycle has more than six states, or three or more writers
- the secondary parts have more tasks or expected `Files` rows than the parts that serve the goal

When raised, add one line each: the goal; what drives the size; the cheapest cut that keeps the goal; what that cut loses.

## Paths
Every file the tasks change, one `- <repo-relative file>` line each (no wildcard, no directory); the route script reads it.
- <path>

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
