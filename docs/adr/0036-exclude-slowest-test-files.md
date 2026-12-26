# 0036. Leave the slowest test files out of the default run

Status: Superseded
Date: 2026-12-20
Feature: faster-tests
Supersedes: - (narrows ADR 0016) | Superseded by: 0052

## Context
The suite must be faster (CI target 150 s). `-j` tuning alone is unlikely to reach it. ADR 0016 fails CI on skipped tests.

## Decision
`tests/run-parallel` does not run these files, locally or in CI, and prints them as not run:
`test_flowy_ship_link`, `test_flowy_cleanup`, `test_flowy_task_step`, and, because they still went over the 60 s budget
in CI, `test_board_screens`, `test_board_start`, `test_board_actions`, `test_board_shortcuts`, `test_flowy_action` and
`test_flowy_action_recover`. Decided by the developer on 2026-12-20. This narrows ADR 0016: the files are excluded, not
reported as skips. `tests/run-parallel --all` also runs them; one can be run by hand with
`python3 -m unittest tests.<name>`.

2026-12-21: `test_flowy_tick` (375 s in CI) is also left out, temporarily; the developer will re-enable it.

2026-12-22: `test_flowy_pr_round` (about 65 s alone after its done-task flows were made to run once per process, 133 s
before; about 30 s of CPU) is also left out, on the developer's decision, to bring the epic's CI run back toward
`main`'s. Re-enable it when the per-action cost of a flow (about 0.5 s) is lower.

2026-12-22 (later): CI of the epic still took 5m38s, so `test_flowy_tick_needs`, `test_flowy_tick_requests` and
`test_flowy_tick_schedule` (together about 100 s of CPU of real tick passes) are left out too, until the per-action
cost of a flow is lower. Decided by the developer.

## Alternatives considered
- Split the slow files into several (plan decision D3) - not done; the developer chose to exclude them.

## Consequences
- Good: a shorter run.
- Bad: CI misses regressions only these files check, including much of the board's screens, start, actions and
  shortcuts and of `flowy-action`. Other files still cover parts of `flowy-task-step` (commit, start-gate, red, report,
  clear-worktree, ship gate).
