# 0035. Board tests wait for pending messages instead of CPU idle

Status: Accepted
Date: 2026-12-20
Feature: faster-tests
Supersedes: - | Superseded by: -

## Context
Textual's pilot waits after input until the process looks idle (`textual._wait.wait_for_idle`, sampled every 20 ms,
up to 1 s), imported into `textual.pilot` and `textual.app`. Under parallel test load the board files spend more than
half of their wall-clock time waiting. ADR 0025 limits settles per input batch but not what one settle costs.
CI installs Textual unpinned.

## Decision
We will replace `wait_for_idle` in tests based on `BoardCase` with one helper in `tests/`. It takes the app from
`textual._context.active_app` and returns only when all of these hold twice in a row, with the same 1 s upper bound:
every message is processed, including one in flight; no pending `_callbacks` or `_next_callbacks`; no pending layout,
scroll, repaint, recompose or dirty widgets; the current screen is mounted. The patch is applied and restored per test,
and fails the test if a patched Textual name no longer exists.

## Alternatives considered
- Only more parallel processes - does not shorten a single file run.
- Fewer settles per test - large edit of about 200 tests for a smaller gain.
- Fixed short sleep - breaks ADR 0025 rule 4.

## Consequences
- Good: board files spend their time on work; faster under load.
- Bad / cost: depends on private Textual names (`active_app`, `_callbacks`, `_next_callbacks`, dirty and layout flags); a Textual upgrade can need a change to the helper.
- Follow-ups: none.
