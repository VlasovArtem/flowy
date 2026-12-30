# 0062. Run one full integration suite at a time per machine and one worker per core

Status: Accepted
Date: 2026-12-29
Feature: 785
Supersedes: - | Superseded by: -

## Context
Several workspaces and task flows run `flowy-run integration` on one machine. Heavy test files are CPU-bound, so two suites at once slow each other down, and a file that takes 30 s alone went over the 90 s budget of ADR 0052 (#785). A baseline on 11 cores took 199-205 s per full run, and `tests/run-parallel` started `2 * cpus` workers (`default_jobs`, capped at 16). The flow stops an action after 3600 s (`FLOW_TIMEOUT` in `bin/flowy-tick`), `bin/flowy-tick-step` reads the first stdout line of `flowy-run` (`PASS:` or `FAIL: <check> (exit `), and ADR 0021 needs the recorded tree and duration to belong to the run.

## Decision
We will make `bin/flowy-run` take one lock per user and machine for a full `integration` run, and make `tests/run-parallel` start one worker per core outside CI.
- Only `integration` with scope `full` locks. A run over packages, `unit`, `lint`, `build` and `generate` steps never wait.
- The lock is `zsystem flock` (fcntl) on `${FLOWY_RUN_LOCK:-${XDG_CACHE_HOME:-$HOME/.cache}/flowy/integration.lock}`, shared by all workspaces. The kernel frees it when the holder dies, and a child of the test command never holds it.
- It is taken before `flowy_evidence.py start` and before the timer, so the recorded tree and `PASS: integration (<n>s ...)` leave out the wait.
- `flowy-run` exports `FLOWY_RUN_LOCKED=1` to the test command: a nested `flowy-run integration` does not lock.
- The wait is at most `FLOWY_RUN_LOCK_WAIT` seconds (default 1800, half of the flow's action limit; tests set a few seconds). When it ends, `flowy-run` runs anyway. When the lock file cannot be created, it runs without the lock. Both are said on stderr and in the log; stdout keeps the `PASS:` / `FAIL:` form, and a lock problem never fails a check.
- `tests/run-parallel` without `-j` starts `min(max(cpus - 1, 2), 16)` workers; in CI (`GITHUB_ACTIONS`) it keeps `min(2 * cpus, 16)`, the only setting measured there. Large files are sharded (ADR 0052).

## Alternatives considered
- Lock all of `tests/run-parallel` - a hand-run suite would block the gate only some of the time; the gate is the contended path, so lock it in `flowy-run`.
- A pid or lock directory - a killed holder leaves it behind and needs stale-lock cleanup.
- `flock(1)` - missing on macOS.
- Wait without limit - a stuck holder would stop every flow; the action limit is 3600 s.
- Fail the check after the wait - a lock problem is not a test failure.

## Consequences
- Good: a full run on an otherwise idle machine finishes within its file budgets; runs no longer slow each other down; a crashed run leaves no lock.
- Bad / cost: with several flows, a gate waits up to 30 min; after the limit two suites may overlap, as today. A run outside `flowy-run` (`tests/run-parallel` by hand) does not take the lock.
- Follow-ups: `docs/config.md` documents the variables.

## Amendment (2026-12-29, feature 677)

A full `unit` run also takes the lock (same file, shared with full `integration`), so two full runs never overlap. The default wait is 900 s for `unit` and 1800 s for `integration` because the flow stops an action after 3600 s and the wait cannot be excluded from that; `FLOWY_RUN_LOCK_WAIT` overrides both. Runs over packages, `lint`, `build` and generate steps never wait.
