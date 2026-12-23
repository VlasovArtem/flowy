# 0045. Stop a tick flow when a check fails the same after a fix

Status: Accepted
Date: 2026-12-23
Feature: 541_tick-fix-loop-same-failure
Supersedes: - (amends 0032: a repeated check failure blocks the task before the validation limit) | Superseded by: -

## Context
In ADR 0032 a failed check starts a `fix`, then the checks run again, up to 3 validation rounds, then the task fails with `validation limit` (`bin/flowy_flow.py`, `validate()` and the `checks-failed` branch). In feature 492 (task 2, issue #541) a fix round spent the whole budget on one failing test, and the failure said nothing about which test. ADR 0039 solved the same shape for `red`: the step reports a comparable value, `decide` stores it and blocks on a repeat.

## Decision
We will have `flowy-tick-step check` add an optional `sig` string to `checks-failed` (one check per event): the first non-blank line after the `FAIL:` header of the `flowy-run` output, control characters made spaces, digit runs replaced by `N`, whitespace collapsed, cut to 200 characters (omitted when there is no such line). `decide` keeps the last signature per check in the flow as `fail_sigs`, replaced on every `checks-failed` and removed by a pass or an event without a signature. When a check fails again with the stored signature, `decide` stops the task as `blocked` with `<check> fails the same after a fix: <signature>`, once the sibling checks of the round have reported, and before the `validation limit`. `gate` sends no signature. A continued flow (ADR 0033) starts without `fail_sigs`.

## Alternatives considered
- Compare the full output - it holds timings and log paths, so equal failures differ.
- Parse test names per language - one parser per runner; the first failing line is runner-neutral.
- Stop at the first fix whatever the result - stops a fixer that makes progress on a different failure.

## Consequences
- Good: a fix loop that cannot clear a failure costs one fix round at most, and the reason names the check and the failing line.
- Bad / cost: two different failures that print the same first line (for example a bare `FAILED`, `# pkg` or `FAIL pkg`) stop the task early; the developer continues it with `flowy tick --task <n>`.
- Follow-ups: #542 names the check and test in the `validation limit` reason, using the same line.
