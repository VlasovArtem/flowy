# 0057. Run each feature in one coordinator process around a pure step function

Status: Accepted
Date: 2026-12-27
Feature: 720_feature-coordinator
Supersedes: - (for features on this engine, in part: 0027 points 3 and 6, 0032 points 2-4 and 7-8, 0033 points 2-6, 0038 points 1-2, 0040 points 1 and 7) | Superseded by: -

## Context
No engine process stays alive between steps. Each action starts `flowy-tick --run`, `flowy-action` and a wrapper, and the pass after it runs `flowy-state` and `flowy-action recover` as separate processes. They coordinate through lock files, launch markers, claims, a FIFO, `tick.again` and three separate writes per event. The rules are hard to read, and many can only be tested by starting real processes.

#681 moves many of those decisions into unit tests inside the current structure. This issue changes the structure itself.

- `decide()` in `bin/flowy_flow.py` is already pure and has 84 JSON fixtures.
- ADR 0024 rejected a daemon.
- Nothing in `bin/` or `tui/` calls `fsync`, and the 1.1 events reach `events.jsonl` and `state.json` as separate writes.

## Decision
One coordinator process per feature. It is a script, not a model, and it runs the feature's tasks in parallel.

```
agent results, answers, PR states, timers
        -> inbox/ -> step(state, input, now) -> save -> run commands
```

1. **One writer.** For a feature on this engine, only the coordinator writes `state.json`.
2. **One way in.** Everything else drops a file into `inbox/`.
3. **One pure function decides.** `step()` returns the new state and a list of commands. It covers task steps, scheduling and recovery, and does no I/O.
4. **Save, then act.** State is on disk (`fsync`) before a command runs and before the input is deleted. Inputs have ids, so a repeated input changes nothing.
5. **Agents outlive a coordinator crash.** A small wrapper enforces the time limit and drops the result into `inbox/`.
6. **Nothing slow in the loop.** Checks, `git push`, `gh` and CI waits run as background actions, so one task never holds up another.
7. **It is not a daemon.** The coordinator exits when nothing is running or ready.

`decide()` and its fixtures stay the core of the task flow. The workflow steps, briefs and mechanical scripts do not change.

**Language:** Python, standard library only. Go stays open in #191.

The engine is `engine: coordinator`, opt-in per feature. A feature keeps the engine it started with.

## Alternatives considered
- One process per task - the cap, dependencies and `state.json` are shared, so the processes would still coordinate.
- Interfaces with mocks around the current scripts - copies the file protocols that this removes.
- Keep the tick and only extract pure functions (#681) - better tests, but the markers, claims and separate commit points stay.
- Go now - the design does not depend on it, and Python reuses `decide()`; open in #191.
- SQLite - 30 files in `bin/` and `tui/` name `state.json`; can be reconsidered later.

## Consequences
- Good: one loop, one writer, one save per input. A whole feature can be tested in memory.
- Bad / cost: a third engine to maintain until the tick is removed.
- Bad / cost: `flowy-state` writes become inputs, and callers wait for the outcome.
- Bad / cost: one coordinator failure pauses the whole feature until something starts it again.
- Unchanged: a feature takes about as long, because agents dominate the time.
- Follow-ups: default engine and removal of the tick after the pilot; `docs/runtime.md`, `docs/config.md`.
- Formats: the input, state and command formats are in `docs/coordinator.md`.
