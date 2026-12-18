# 0028. Optional worktree, start options and a shared start gate

Status: Accepted
Date: 2026-12-18
Feature: 243_improve-task-page
Supersedes: 0023 (in part: the `start-task` payload, a worktree for every coordinator, manual worktree removal), 0018 (in part: the board also runs `clear-worktree`) | Superseded by: -

## Context
ADR 0023 says every coordinator runs in its own worktree, fixes the `start-task` payload as `{task, force}` and leaves worktree removal manual. Issue #243 asks for free text on start, an in-place start, worktree clearing after merge, and start refusals.

## Decision
- `start-task` payload gains optional `text` (<=2000 chars, trimmed by the board) and `worktree` (bool, default true).
- `tasks.<n>.run_in` (`worktree` default | `checkout`) records the mode; resume, adopt and `--cwd` honour it. `checkout` runs only while no other coordinator runs, and no worktree starts while a checkout coordinator runs.
- Text is placed in the brief in a fenced data block with a no-authority sentence (ADR 0026).
- `flowy-task-step start-gate` (script, ADR 0006) refuses 2+ distinct resolved dependencies and an unresolvable base, and fills an unset state `base`. The board pre-checks it and the orchestrator START row re-gates; the orchestrator writes the task note. Step 5 auto-start is unchanged.
- `flowy-task-step clear-worktree` removes the worktree of a merged/released/closed task and clears `tasks.<n>.worktree`; the board runs it as a board action next to flowy-state (amends ADR 0018 wording for this script).

## Consequences
Supersedes the three ADR 0023 statements above; the rest of 0023 stands. More state to keep consistent (`run_in`).
