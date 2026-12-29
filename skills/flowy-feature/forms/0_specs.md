# Specs: <KEY or short-name> - <title>

Source: <ticket link / "idea from the developer, <date>">
Type: feature | fix | bugfix

## Problem / goal
<what is wrong or missing, for whom; 3-6 lines>

## Acceptance criteria
Each AC names what to observe (status code, row, event, log line). Use given/when/then when the trigger is not obvious; add the negative ones ("does not ...") and the non-functional ones (latency, idempotency, limits) that matter.
In a workspace with `design.reference`, an AC about the look ends with `screen <name>: diff ≤ <score>` (a screen of `design.screens`, score not below its `max_score`), never "matches the mockup" or a manual comparison.
- **AC-1** Given <state>, when <action>, then <observable result>
- **AC-2** ...

## Scope
- In: ...
- Out: ...

## Constraints and context
<linked tickets, Confluence, ADRs/docs (documentation/*.md), API contracts, data volume, rollout/flags>

## ADRs that apply
<from `flowy-adr list` and linked Confluence decisions: number | title | the rule it imposes on this change; "none in repo" when there is no ADR folder>

## Code context (from locators)
<pointers path:start-end - why it matters; no pasted code>

## Linked workspace context
<citations: `<workspace>@<sha> <path>:<start>-<end> - <summary>`; unresolved checks: `<workspace> (<kind>): <reason>`; "none" when no linked workspaces apply>

## Spec lint
<from flowy-spec-lint: one line per finding: kind ref: text → fixed | Qn | rejected: reason; "PASS", "SKIP" or "failed: <reason>">

## Open questions
- Q1 ... (answer: ...)
