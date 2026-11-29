---
name: <kebab-name>
when: <one line: the kind of change this template covers>
not_when: <one line: what disqualifies it>
type: feature | fix | bugfix
risk: low | medium | high
review: fast | standard | heavy
devtest: P0 | P0-P1 | P0-P2
uses: 0
cost: <average USD per task, or unknown>
precedents: <tickets / PRs>
---

# Template: <name>

<2-3 lines: what the change is, precedents and how to find the latest one.>

## Parameters
| Parameter | Values | Default |
|---|---|---|

## Steps (implementer)
Numbered, each with the file, what to change and the anchor ("after the current last sibling"). Never line numbers.

## Tests (implementer)
Unit and integration tests with names, scenarios and expected values; fixture traps.

## Review checklist
Numbered items the reviewer answers with file:line.

## Dev testing
Scenarios for 0_testing.md: id, priority, env (local/dev/both), steps (API call and/or SQL), expected, cleanup.

## Pitfalls
Things that went wrong before and how to avoid them.
