# 0051. Let the task page record the developer's answer through the board's answer path

Status: Accepted
Date: 2026-12-25
Feature: 606_task-page-enhancements
Supersedes: - | Amends: 0046, 0048 | Superseded by: -
Amended by: 0059 (the page may also record a pause and a start)

## Context
- ADR 0046 makes the task page read-only: it writes nothing in `state.json` and makes no `flowy-msg` call. ADR 0048 names answering needs from the page as a follow-up.
- Today key `a` on a question only shows a hint to go to the board (`bin/flowy-task-view:50-68`), so a blocked task is answered in another window (issue #606, item 4).
- `flowy-state answer` only stores the text. The board Inbox then hands it on: a tick for `tq-`, `dep-` and `budget`, a revive for other polled needs, a message for the rest (`tui/screens/inbox.py:287-325`). A page that only stores the answer would leave the task waiting. A polled need keeps its first answer (`bin/flowy-state:333`); others accept a second one.

## Decision
We will let the page record one thing: the developer's typed answer to an open question of the tick scheduler for its task (a polled need `tq-*` or `dep-*`). The page shows the board's form (`AnswerForm`), records through `record_answer` (`flowy-state answer`) and then starts `flowy tick` through `agterm.trigger_tick`, the same two calls the Inbox makes. When the record is refused it starts nothing. Everything else stays read-only: the page never answers by itself, never edits `state.json` directly, makes no `flowy-msg` call and starts no orchestrator. Other needs keep the present behaviour (review tool, or a hint to the board).

## Alternatives considered
- Only record, and let the next tick pass find the answer - nothing starts that pass, so the task stays blocked.
- Answer every kind of need - the others need message delivery or an orchestrator start; its guard against a second orchestrator is per process (`tui/agterm.py:33-36`), so a second program doing it could start two.
- Keep the hint to the board - the issue asks for the answer on the page.

## Consequences
- Good: a blocked tick task is answered where it is watched; no new routing code.
- Bad / cost: the page can start a process and imports the board's `agterm` module; coordinator and orchestrator questions are still answered on the board.
- Follow-ups: other needs, if wanted, once the orchestrator start has a guard across processes.
