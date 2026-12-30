# 0052. Keep every test file under a failing time budget and cap tests created by planning

Status: Accepted
Date: 2026-12-25
Feature: 631
Supersedes: 0036 | Superseded by: -

## Context
`tests/run-parallel --all` takes about 7 minutes; board and tick files set the wall time. ADR 0036 left 13 files out of the default run and CI. ADR 0025 only warns above 60 s. Planning adds tests with no limit on number or cost (`tests/run-parallel`, `bin/flowy-analyze`).

## Decision
We will shard the slow files with `SHARDS`. The default run is budgeted by total CPU (about 2,600 s, which keeps the CI job under 5 minutes on 4 cores): `EXCLUDED_SLOW` lists the heaviest files, each with its CPU-seconds, and a scheduled, non-blocking CI job `all-tests` runs `tests/run-parallel --all` so they stay covered. A file or shard over 90 s (times CI_BUDGET_FACTOR, 1.5, on GitHub Actions) fails the run, unless `BUDGET_OVERRIDES` in `tests/run-parallel` names its stem with a longer limit. `flowy-analyze` fails a task plan with more new tests than `limits.new_tests_per_task` (12) or more `ui`/`integration` rows than `limits.slow_tests_per_task` (2), unless the plan has a non-empty `Test budget reason:` line (then WARN). `flowy-task-step red` reports test durations as WARN lines and never changes its verdict. The 60 s writing target of ADR 0025 rule 6 for new or changed test files stays; 90 s is the failing limit for the run, not the target. A CI run over the limit is not retried: the developer shards the file, or adds a BUDGET_OVERRIDES entry with the reason, before merge.

## Alternatives considered
- pytest-xdist with `--dist loadfile` - third-party dependency, not needed yet.
- Keep excluding slow files - hides regressions from CI.
- Fail red on slow tests - would change the verdict rules of ADR 0039 and 0050.

## Consequences
- Good: CI covers all files again; planners see the cost of a test.
- Bad / cost: an override list can grow; the 12/2 defaults may need tuning.
- Follow-ups: `docs/config.md` documents both keys.

## Amendment (2026-12-26, feature 681)
The board is not the core of the application. The expensive board UI files (`ALL_ONLY` in `tests/run-parallel`) are left out of `--suite integration`, so PR runs skip them. `--all`, run by the scheduled and manual `all-tests` job, and naming a file still run them. A board change is checked by naming its files or running `--all`; a regression is otherwise found only after the merge.

## Amendment (2026-12-29, feature 677)

A file or shard over its time budget is a WARN (`WARN <module> over budget`, exit 0) outside CI, so no fixer starts for it. In CI (`GITHUB_ACTIONS` set) it stays an error (`::error::`, exit 1), and a CI run over the limit is not retried.
