# 0048. Show a step journal in the task page and close the companion only by hand

Status: Accepted
Date: 2026-12-23
Feature: 492_task-companion-status
Supersedes: - | Superseded by: -

## Context
ADR 0046 gives each tick task one companion that tails raw action logs and that the tick pass closes once the flow is done or the task is merged. First use (pilot 1 of the page, 2026-12-23) found: raw `claude` output is too long to follow; the Review tab shows implementation output; there is no stage for fixes after a review; the companion closed when the PR went to review, so PR fixes had no page; the developer wants to close it, and to reopen it from the board.

## Decision
We will show per stage a step journal (one row per action: step, status, start, duration, cost, outcome, attempt), built from `.run/actions/<id>/{result.json,exit}`, `.run/specs/`, `cost/` and `state.json`; the raw log stays one key away. Stages become Plan, Implementation, Validate, Review, Fix, PR review, PR fixes, Merged. The tick pass no longer closes the parent (`close_parents` is removed); the developer closes it. `flowy-task-view <feature-dir> <n> --open` (also a board action) makes or restores it. The tick pass writes `.run/page.txt` once, when the flow reaches PR review, so the page content survives a closed companion.

## Alternatives considered
- Keep auto close, add only reopen - the developer asked for manual close; PR fixes need the page.
- Let the view write the snapshot - ADR 0046 keeps the view read-only; the tick pass already owns task files.
- Log the steps in a new journal file written by the actions - a second copy of facts the action files already hold.

## Consequences
- Good: short readable progress; page available for the whole PR life; one place per fact.
- Bad / cost: orphan companions of merged tasks stay until closed by hand; the journal parser depends on the `result.json` shape.
- Follow-ups: answer needs from the page (annotate-document in agterm) - issue to open.
