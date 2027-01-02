# 0044. Run a tick task's action sessions as companions of one task session

Status: Superseded
Date: 2026-12-23
Feature: tick-task-companions
Supersedes: - | Amends: 0038 (point 1: where the action session is placed; point 3: one more session to close) | Superseded by: 0082

## Context
- ADR 0038 point 1: each action of a tick task runs in its own top-level agterm session `<feature>#<n>.<attempt> <kind>` (bin/flowy_actions.py:301-313 `session_new`, bin/flowy-action:243-270 `start_session`). Pilot 2 of a one-task feature left 27 top-level sessions (docs/runtime.md:152).
- A model task's coordinator is one session that holds its companions; the developer reads a task as one row with its steps under it.
- agterm: `session new --parent SID` makes a companion; `tree --json` lists companions flat with `parent`; closing a parent closes its companions.
- The flowy-feature skill treats a live `tasks.<n>.session` as a running coordinator (cap, liveness, START checks).
- A tick pass is one-shot (ADR 0027); the action's `flowy-tick --run` child runs a pass after the action ends.

## Decision
We will group the action sessions of a tick task under one parent session per task.
1. **Parent.** The first action of task n under agterm creates `<feature>#<n>` with `agtermctl session new --no-select --name <feature>#<n> --cwd <task dir> --json --command 'tail -n +1 -F <task dir>/.run/tick.log'` and records `{id, name, window, closed}` in `tasks/<n>/.run/task-session.json`. Later actions, attempts and PR rounds reuse it while `tree --json` lists it; a missing, closed or unreadable record makes a new one. Get-or-create runs under the task-local flock `.run/task-session.lock`.
2. **Companions.** Each action session is created with `--parent <id>`. With no parent, or when `session new --parent` fails, the action session is created top-level as in 0038; the reason goes to `tick.log`. The action's `session.json`, its close and `recover` do not change.
3. **Not a coordinator.** The parent's id is never written to `tasks.<n>.session`.
4. **Close.** Every tick pass closes the parent of a task whose flow ended (`done`, `failed`, `blocked`) or whose stage is `merged`, `released` or `closed`, but only when `flowy_actions.alive(task_dir)` is None, under the same task lock; it then marks the record `closed: true`. A failed close stays open, is logged in `tick.log` and is retried by the next pass; it never blocks the flow.

## Alternatives considered
- Write the parent to `tasks.<n>.session` - the skill would count it as a running coordinator.
- One parent per attempt - a retry would leave a second row; the developer asked for one per task.
- Close the parent from the last action's launcher - the launcher does not know whether another action follows; the pass does.
- Hold `state_lock` for get-or-create - `session new` can take 20 s and would block state writes.

## Consequences
- Good: one sidebar row per tick task with its steps under it and a live log view.
- Bad / cost: one more file (`task-session.json`) and lock per task; a parent closed by hand is remade by the next action.
- Follow-ups: docs/runtime.md, Action sessions.
