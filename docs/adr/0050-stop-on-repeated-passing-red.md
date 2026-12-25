# 0050. Stop a scripted task when red reports the same passing tests twice

Status: Accepted
Date: 2026-12-25
Feature: 621_red-refactor-tasks
Supersedes: - (amends 0039: the same stop rule for passing tests) | Superseded by: -

## Context
A refactor or perf task names existing tests that already pass. `red` answers `RED-INVALID passes <test>`, the test writer cannot fix it, and ADR 0039 stops only repeated missing tests, so the task looped to the retry limit (feature 614).

## Decision
We will have `red` list passing tests in an optional `data.passing` of its `red-invalid` event, and `decide` keep the last list as `passing_tests`. The same set twice blocks the task with a reason that names the tests and suggests a plan fix. Missing tests take precedence. A plan can opt out of red with front matter `red: none` and a `red_reason`; `flowy-analyze` validates it and warns on all-`extend` plans.

## Alternatives considered
- Infer the exemption from all-`extend` rows - a guess; an extended test can go red.
- Skip the test writer for exempt tasks - another flow state for little gain.

## Consequences
- Good: a plan that cannot go red costs two rounds at most and names the tests.
- Bad / cost: a writer that needs a third try for its own reasons also stops.
- Follow-ups: none; the field is optional.
