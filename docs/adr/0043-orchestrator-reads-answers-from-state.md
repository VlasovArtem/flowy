# 0043. The orchestrator of a tick feature reads answers and requests from the state

Status: Accepted
Date: 2026-12-22
Feature: event-driven-coordinator-5
Amends: 0017 (delivery by message, for a feature whose open tasks are all tick tasks; the fallback after a timeout at the orchestrator, for all features), 0038 (polled answers, from the tick to the orchestrator) | Supersedes: - | Superseded by: 0082

## Context
- ADR 0038 delivers answers to the tick by state. The orchestrator still gets its own answers and the `ADD-TASK` and `REVISE-PLAN` requests as `flowy-msg` messages.
- `flowy-msg read` removes a message when it prints it, and nothing reads the queue while the orchestrator is idle. In pilot 2 of this feature an answer was read late and arrived twice, and three leftover readers shared one queue.
- The board writes every answer and request to `state.json` before it sends anything, so the message is a copy.

## Decision
We will let the orchestrator of a feature whose open tasks are all tick tasks read answers and requests from the feature folder with one command, `flowy-state <F> wait --any`, and send it no messages for its needs.
1. The command lists every answered, still open board need and every open `add-task` or `revise-plan` request that is the orchestrator's to handle, and takes nothing away. Items of a live plan-only session or a live model coordinator are left out; it finds them by the planner markers and the session listing, where unknown counts as live. `done` and `request-done` are the acknowledgement, and the id makes a repeat harmless.
2. The orchestrator runs it as a background command. Its end wakes an idle session, so nothing types into a terminal.
3. When the developer answers such a need and both its asker and the recorded orchestrator are known to be gone, the board starts a new orchestrator, as ADR 0017 does for messages. When one of them lives it starts nothing. For all features, a message that times out at the recorded orchestrator does not lead to a second one, because it may have arrived. The needs of the tick (`tq-`, `dep-`, `budget`) start a pass, as in ADR 0038.
4. A feature with an open model task keeps `flowy-msg` until ADR 0032 step 7 removes it.

## Alternatives considered
- Type the answer into the idle session (`agtermctl session type`) - works only at an empty prompt, and an answer that is typed into a running dialog is lost or acts as input.
- Message ids and an acknowledgement after handling in `flowy-msg` - repairs a channel that ADR 0032 removes.
- One event log with a dispatcher for all messages - the larger design; it gets its own ADR (`draft-event-log-dispatcher.md` in the feature folder).

## Consequences
- Good: no late, lost or double answer; a new orchestrator session sees the same list.
- Bad / cost: two ways to wait until the model runner is gone; a provider without background commands must poll in the foreground.
- Follow-ups: use it for model features in ADR 0032 step 7.
