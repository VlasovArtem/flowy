# 0053. Rerun the failed CI jobs once when a fix left the head unchanged

Status: Accepted
Date: 2026-12-26
Feature: 673_tick-ci-rerun-unchanged-head
Supersedes: - | Superseded by: -

## Context
After `ci-failed`, a fixer may change nothing (a flaky test). `ship` then pushes nothing, GitHub starts no run, and the `ci` step reads the old failure again, which ADR 0047 counts as another fix.
Model sessions use `flowy gh`, which allows only `run view` (ADR 0026). An action process may die and be retried (ADR 0033).

## Decision
We will put the head and short keys of the failed check links into the `ci-failed` data, and the scripted `ci` step will read them from `events.jsonl` and never report the same ones twice for the same head in a task attempt.
When the head is unchanged, the step will rerun the failed jobs once per task attempt and wait for the new run attempt.
It will record the request in `.run/ci.json` before calling GitHub, so the request is sent at most once, and put the rerun head and run ids in its result data.
It will call `gh run rerun --failed` through `flowy_github.run_gh`; the `flowy gh` command line stays unchanged.
If it cannot rerun, or the rerun was already used, it stops the flow with a `metadata` `blocked`, without a decider.

## Alternatives considered
- Let the flow end the task at once when a CI fix commits nothing - a flaky test would still cost a manual restart.
- A separate `rerun` action and event type - more flow states and schema for the same outward call.
- Allow `run rerun` in `flowy gh` - gives every model session the write verb.

## Consequences
- Good: a flaky CI run costs one rerun instead of a second check round and a manual restart.
- Bad / cost: a kill between the record and the call loses the rerun; the step stops after 10 minutes.
