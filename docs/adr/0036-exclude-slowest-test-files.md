# 0036. Leave the three slowest test files out of the default run

Status: Accepted
Date: 2026-12-20
Feature: faster-tests
Supersedes: - (narrows ADR 0016) | Superseded by: -

## Context
The suite must be faster (CI target 150 s). `-j` tuning alone is unlikely to reach it. ADR 0016 fails CI on skipped tests.

## Decision
`tests/run-parallel` does not run `test_flowy_ship_link`, `test_flowy_cleanup` and `test_flowy_task_step` (149 tests),
locally or in CI, and prints them as not run. Decided by the developer on 2026-12-20. This narrows ADR 0016: the files
are excluded, not reported as skips. `tests/run-parallel --all` also runs the three files;
one of them can be run by hand with `python3 -m unittest tests.<name>`.

## Alternatives considered
- Split the slow files into several (plan decision D3) - not done; the developer chose to exclude them.

## Consequences
- Good: a shorter run.
- Bad: CI misses regressions only those three test files check; other files still cover parts of
  `flowy-task-step` (commit, start-gate, red, report, clear-worktree, ship gate).
