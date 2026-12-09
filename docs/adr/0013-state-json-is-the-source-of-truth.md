# 13. state.json is the source of truth; board stages follow facts

Status: Accepted
Date: 2026-12-08
Feature: board-state-sync
Supersedes: - | Superseded by: 0016 (in part)

## Context
The board reads `state.json`, written only through `bin/flowy-state`. But every caller is a prose instruction to a model (coordinator.md, flowy-feature SKILL.md, flowy-pr-fixer, flowy-resume), so a missed update is neither enforced nor detected: tasks stay at `pr-review` after merge, `testing`/`release-ready`/`released` are never set, FAILED/BLOCKED and crashed sessions change nothing, and `state.md` (written by hand) and `state.json` can disagree. ADR 0006 plans `flowy-task-step` for the mechanical steps; ADR 0011 relies on `state.md` for handover (Next, AC map, checklist).

## Decision
We will make `state.json` the single source of truth for stage, phase, branch, PR and note, and derive from facts instead of from model memory:
- `flowy-state <dir> sync` reconciles `state.json` with GitHub (`gh pr view`), session liveness and the task list, and regenerates `state.md`'s `Phase:` line and task table; it never touches the free-text sections (AC → task, Verify checklist, Next).
- `flowy-task-step state|branch|ship` (the ADR 0006 steps needed here) set stages as a side effect of the mechanical action; failure sets `blocked` with the error as note.
- Claude Code hooks (`PostToolUse` on `git push`/`gh pr create`, `SessionEnd`) run `sync` / mark `stalled`; they never block and never call a model.
- `sync` fetches facts (`gh`, liveness) without the state lock and applies changes under it with a per-task compare-and-set, so a slow `gh` never blocks writers.
- On the core path `stalled` comes only from the `SessionEnd` hook (task found by git branch); `Stop` is never used for it.
- New task stages `failed`, `blocked`, `stalled`; stages and their facts live in `docs/stages.md`.
Merge means `released`; `testing` is manual only.

## Alternatives considered
- Keep prose instructions and add more reminders - they are the failure; models skip them.
- Make `state.md` the source and parse it - free text, fragile, no schema.
- Make the board run `gh` itself - the board stays read-only and offline; sync writes once and every consumer benefits.

## Consequences
- Good: the board reflects facts within one sync; crashes show as `stalled`; one writer path, tested.
- Bad / cost: `sync` calls `gh` (timeout 10 s); session liveness differs per runtime; `state.md` table columns Task/Phase/Branch/PR/Note are generated, hand edits there are overwritten.
- Follow-ups: ADR 0006 `commit`/`red` steps; a `testing` signal if one appears.
