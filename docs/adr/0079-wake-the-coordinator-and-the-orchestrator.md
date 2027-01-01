# 0079. Start a stopped coordinator from its producers and waiters, and report stopped tasks through `wait --any`

Status: Accepted
Date: 2027-01-01
Feature: 720_coordinator-pilot-gaps
Supersedes: - (extends 0057) | Superseded by: -

## Context
ADR 0057 makes the coordinator a process that exits when idle and is started by whoever adds an input. A killed coordinator stays stopped although its agents go on: `flowy-exec` writes the result into `inbox/` and starts nothing (`bin/flowy-exec` `deliver()`). A stop need raised by `step()` only becomes a log line (`bin/flowy_commands.py` `notify`), and `wait --any` lists answers and requests only, so the pilot orchestrator learned of a blocked task five minutes late. A daemon or an OS supervisor is ruled out (0024, 0057).

## Decision
We will put one `wake(feature)` function in a shared module. It starts a coordinator only for a feature with `engine: coordinator`, whose lock is free and which has an inbox input, an open action, a timer or an unrun command in `coordinator.outbox` (by the held rule of `busy()`: while the plan approval is held, only inbox inputs, other timers and commands not held count).
- `flowy-exec` calls it after it delivers a result, without a rate limit (one call per result).
- `flowy-state wait --any` and the board sync pass call it at most once per 60 s per feature (marker in `.run/`).
- The board's auto-sync queues `sync` for a coordinator feature only when it has an open PR to poll or a feature PR still to open or update (no `pr` with a shipped task, or `pr_issues` behind the expected issues), at most once per 60 s.
The `flock` on `coordinator.lock` stays the only guard against two coordinators.
`notify` sends the desktop notification, and `wait --any` returns `{"kind": "stop", "id", "task", "text"}` once per raise (need id and `since`) of a `stop-<n>-a<k>` need.

## Alternatives considered
- A supervisor process or launchd job - a second long-lived process to install and watch (0057 design point 7).
- The wrapper only - nothing restarts a coordinator killed while no wrapper lives (for example between actions).
- Stop needs with `reply: board` - the board would offer an answer nothing applies.

## Consequences
- Good: a killed coordinator continues without a person; a stopped task wakes the orchestrator at once.
- Bad / cost: a coordinator that crashes on start is started again by each later producer or waiter; `coordinator.log` shows it.
- Follow-ups: #569 may drop the orchestrator's wait; `wake` stays for the wrapper and the board.
