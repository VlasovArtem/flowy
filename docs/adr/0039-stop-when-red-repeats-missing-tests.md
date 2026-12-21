# 0039. Stop a scripted task when red reports the same missing tests twice

Status: Accepted
Date: 2026-12-21
Feature: 446_tests-first-module-row
Supersedes: - (amends 0032: a repeated red-invalid with the same missing tests blocks the task) | Superseded by: -

## Context
In ADR 0032 a `red-invalid` result always starts the test writer again, with the reason. When a "Tests first" row names something that is not one test (a module), the tests stay missing whatever the agent writes: only the plan can be fixed, and agents may not change it. The only bound was the limit on all actions of an attempt. In a pilot (PR #438) the third test writer worked this out itself and reported `blocked`.

## Decision
We will have `red` list the missing tests in an optional `data.missing` of its `red-invalid` event, and `decide` keep the last list in the flow as `missing_tests`. When `red` reports the same set again, `decide` blocks the task with a reason that names the tests. A different set, or another kind of invalid RED (also one the decider judged), starts the test writer as before and forgets the earlier list. A continued flow (ADR 0033) starts without the list, as it does for the other per-attempt limits.

`flowy-analyze` also refuses rows that name a module, a file, a package folder or a class, so the stop is the second line of defence.

## Alternatives considered
- Ask the `decider` - it cannot change the plan (ADR 0032 point 10), and any answer it gives runs the same `red` again.
- Compare the `reason` text - it holds log paths and build output, and would tie the reducer to its wording.
- A fixed number of `red` rounds - stops a writer that makes progress, and does not say which row is wrong.

## Consequences
- Good: a wrong row costs one extra test writer at most, and the developer sees which row to fix.
- Bad / cost: a test writer that misses the same test twice for its own reasons also stops for the developer. The list holds at most 50 names, so with more than 50 missing tests progress beyond the first 50 is not seen.
- Follow-ups: none. The event field is optional, so older events and stored flows stay valid.
