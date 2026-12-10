# Stages, phases and who sets them

Canonical reference (ADR 0013). The skills, the README and the board point here; keep this the only table.

**Source of truth.** `state.json` of a feature is the single source of truth. Agents and hooks write it only through `~/git/flowy/bin/flowy-state` (locked, atomic). Every write regenerates the `Phase:` line and the task table of `state.md`; its free-text sections (`AC → task`, `Verify checklist`, `Next`) are edited by hand and never touched. The board (`tui/board.py`) is read-only; it appends `stale?` to a stage for display only.

## Feature stages

Set with `flowy-state <dir> stage <name>`, or derived by `flowy-state <dir> sync`.

| Stage | Meaning | Set or derived by |
|---|---|---|
| `todo` | created, nothing started | default; set explicitly with `stage todo` |
| `planning` | specs and plan being written | `init`; flowy-feature, steps 1-3 |
| `decomposition` | plan approved, task files and analyze | flowy-feature after plan approval (also templated features at step 4) |
| `in-progress` | at least one task is running or open | flowy-feature when the first coordinator starts; `sync` |
| `release-ready` | every task is `release-ready` or `released` | `sync` |
| `released` | every task is `released` | `sync` |

## Task stages

Set with `flowy-state <dir> task <n> stage=<name>` or `flowy-task-step state --task-dir <dir> <name>`.

| Stage | Meaning | Set by |
|---|---|---|
| `todo` | registered, not started | flowy-feature (step 4) |
| `implementation` | branch, tests, code, validation | `flowy-task-step branch` |
| `ai-review` | reviewers on the diff | `flowy-task-step state ... ai-review` |
| `pr-review` | draft PR open, waiting for the developer | `flowy-task-step ship` (with `pr=<N>`); `sync` (PR open); flowy-pr-fixer rounds keep it |
| `testing` | manual: the developer tests the change | by hand; preserved by `sync` while the PR is open |
| `release-ready` | manual: ready to ship | by hand; preserved by `sync` while the PR is open |
| `released` | the PR is merged | `sync` (merge → `released`) |
| `failed` | the task could not be finished | coordinator via `flowy-task-step state ... failed "<reason>"`; `sync` (PR closed unmerged) |
| `blocked` | needs something from the developer | `flowy-task-step` on a branch or ship failure, or the coordinator |
| `stalled` | the session behind an active task is gone | `sync` (agterm liveness) or the `SessionEnd` hook through `stall-branch`; never the `Stop` hook |

`stalled` applies to active tasks only (`implementation`, `ai-review`).

## Feature phases

Set with `flowy-state <dir> phase <name>`; shown as `Phase:` in `state.md`.

| Phase | Meaning |
|---|---|
| `specs` | writing `0_specs.md` |
| `plan` | writing and reviewing `1_plan.md` |
| `approved` | plan approved, tasks decomposed |
| `running` | tasks are being run |
| `waiting-review` | PRs open, waiting for review (flowy-feature step 6) |
| `fixing` | flowy-pr-fixer is working on review comments |
| `merged` | PRs merged |
| `synced` | merged state reconciled |
| `done` | feature closed |

## Facts that move state

- `flowy-state <dir> sync` (or the shorthand `flowy-state <workspace> <feature> [<task>] sync`, where `<task>` scopes PR and liveness checks to one task) reconciles `state.json` with GitHub PRs recorded on the tasks, session liveness and the feature stage, then regenerates `state.md`.
- The `PostToolUse` hook (`git push`, `gh pr create` on a task branch) runs `sync`; the `SessionEnd` hook runs `stall-branch`.
- `flowy-task-step branch|state|ship` are the coordinator's mechanical steps; a failure sets `blocked` with a one-line note.
