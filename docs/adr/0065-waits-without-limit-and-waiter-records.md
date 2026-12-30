# 0065. Wait for board answers without a time limit and record who waits

Status: Accepted
Date: 2026-12-30
Feature: 825
Amends: 0043 (the bounded background wait), 0038 (point 4: how a planning asker waits) | Supersedes: - | Superseded by: -

## Context
- The board stores an answer in `state.json`; a polled asker reads it with `flowy-state <F> wait` (ADR 0038, 0043). While planning, the model restarts a 270 s foreground wait; an all-tick orchestrator restarts a 3600 s background one. When the model stops restarting it, nobody waits, and nobody can tell: the only trace of a waiter is its command line in `ps`.
- The end of a background command wakes an idle Claude session (ADR 0043 point 2).

## Decision
1. `flowy-state <F> wait ... --timeout 0` waits without a limit. Sessions with background commands run `wait --any --timeout 0` in the background for every polled need, also while planning. A plan-only session, whose needs `--any` leaves out, runs `wait <id> --timeout 0`. The default (270 s) and `1..3600` stay for providers without background commands (ADR 0004).
2. An unlimited wait ends by itself (exit 1) when one of the processes that were its ancestors at the start is gone, or the feature is closed, released or deleted. An unlimited `--any` whose session is not the recorded orchestrator (both known) stays silent and gives up its waiter record instead of exiting: any exit would wake a handed-over session next to its successor.
3. A waiter holds `flock` on its own file `<F>/.run/waiters/<pid>-<random>.json` (what it waits for, its session) while it runs. A reader that can take the lock knows that the waiter is dead. No pid or start time is compared. The file is locked before it gets its final name, and readers probe with a shared lock.
4. A waiter that prints an answer writes `<F>/.run/waiters/read-<id>.json` with the answer time before it lets its own file go; readers look at waiters first, then at this record. `--any` writes it only for needs of its own session, or of any asker when its session is the recorded orchestrator (or a session is unknown): another session that lists the answers does not hide them. It is a hint for the board. `done <id>` stays the only acknowledgement, and `wait` writes nothing to `state.json`.

## Alternatives considered
- A timeout of a day - the model still has to restart it, and a dead session leaves a waiter for a day.
- Find waiters with `ps` - it cannot tell which need or session, and matches other commands; the Stop hook keeps it as a cheap check.
- Pid and start time in the file - needs a process query per check; the lock is released by the kernel.
- A waiter field in `state.json` - a second writer for a fact that dies with a process (ADR 0013).

## Consequences
- Good: no model turns while waiting; the board can tell whether somebody waits.
- Bad / cost: small files in `.run/waiters`; a detached wait whose launching shell exits ends with exit 1.
