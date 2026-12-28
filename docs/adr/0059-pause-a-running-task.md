# 0059. Pause a running task as a stopped flow that the developer continues

Status: Accepted
Date: 2026-12-28
Feature: 745_task-page-start-pause
Supersedes: - | Amends: 0033, 0051 | Superseded by: -

## Context
- Issue #745 asks for pause and start on the task page. flowy has no pause: a running task ends, blocks, asks, or is closed.
- An action is stopped by leaving `flow.open`: its launcher checks that every second and stops the process group (ADR 0033, `bin/flowy-action` `watch`). No cancel list is stored.
- A `blocked` or `failed` flow continues from the stored `before` as a new attempt (`flowy_flow.resume`), started by a `retry` request (ADR 0040).
- Flow steps are compared in about 35 places in `bin/` and `tui/`.
- ADR 0051 lets the task page record only the developer's answer.

## Decision
We will store a pause as a stopped flow: `step: blocked`, `paused: true`, `reason: paused by the developer`, `open: []` and `before` = the running flow, with task stage `blocked` and the reason as the note, in one write. `flowy-state <F> pause <n>` makes it: directly for a `tick` feature, as a `state-change` input with op `pause` for a `coordinator` feature. It refuses a flow that is not running, and one whose action has already reported (an undecided event, `accepted.json` or `result.json`). A paused flow frees its slot and gives no final row, so no orchestrator asks about it. It continues only by a `retry` request, from the interrupted step, as a new attempt; the step runs again from its beginning and the fix, round and retry counters start again. For a `coordinator` feature a `retry` is refused while an action of the task is still alive. The task page may record, besides answers, a pause and a `retry` request that the developer asks for with a button or key, and then start the engine. Agents inside actions cannot pause (`FLOWY_RESULT`).

## Alternatives considered
- A new flow step or task stage `paused` - every reader of steps and stages must learn it, on both engines and the board.
- Suspend the process group (SIGSTOP) - timeouts, the model connection and the prompt cache run out; a reboot loses the session.
- A `pause-task` request - it would wait for a scheduler pass.

## Consequences
- Good: the launcher, scheduler, `sync` and the board's Retry work unchanged on a paused task.
- Bad / cost: the tokens of the interrupted step are spent twice; a result written in the moment after the pause's check is dropped and the step repeats; the board shows a paused task among the blocked ones, with the note.
- Follow-ups: pause on the board and a Paused group there, if wanted.
