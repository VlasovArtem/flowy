# 0023. Start tasks from the board and run ready tasks in parallel

Status: Accepted
Date: 2026-12-16
Feature: 224_board-task-graph
Supersedes: 0018 (in part: the board's "talks to agents" bullet, for the headless launch outside agterm) | Superseded by: 0027 (in part), 0030 (in part)
Amended by: 0040 (who counts against the cap; the start gate is not used for tick tasks)

## Context
The orchestrator runs a feature's tasks strictly one at a time (`skills/flowy-feature/SKILL.md` step 5), even when the plan's `Depends on` column shows independent tasks. The developer cannot start a task from the board; the board only records `add-task`/`revise-plan`/`retry` requests and delivers them (ADR 0017), and acts only through `flowy-state`, `flowy-msg` and `flowy-spawn` (ADR 0018). `flowy-spawn --top` and `flowy-msg` need agterm (`bin/flowy-spawn:38-41`, `bin/flowy-msg:14-17`); outside agterm only `flowy-spawn --headless` works. ADR 0011 hands the orchestrator over to a fresh session after each closed task. Every coordinator's `flowy-task-step branch` runs `git switch` in the one checkout (`bin/flowy-task-step:270-287`), so two coordinators cannot share it.

## Decision
- Every task coordinator runs in its own git worktree `<workspaces>/.worktrees/<ws>-<feature>-<n>`, created by `flowy-task-step worktree` (recorded as `tasks.<n>.worktree`) and passed to `flowy-spawn --cwd` on every coordinator launch and resume. Removing worktrees after merge stays manual for now.
- We add request kind `start-task {"task": n, "force": bool}` and message `START <rid>`, validated by `flowy-state request` and trusted by `check-msg` only for an open `start-task` request (explicit verb→kind map).
- Under agterm, the board records the request and delivers `START <rid>` like `RETRY` (live orchestrator, else a fresh orchestrator with the request in its brief). The orchestrator starts the task's coordinator only when the task is `todo|failed|stalled` and its dependencies are `merged|released` (or `force`), else closes the request and writes the reason to the task's `note`.
- Outside agterm, the board records the request and starts the task's coordinator itself with `flowy-spawn --headless` (brief filled by `skills/flowy-task/scripts/fill.sh`, `ORCH=headless`), detached, in the task's worktree, and closes the request; the coordinator sets the stage. This amends ADR 0018: there is no orchestrator to deliver to, so the board launches through `flowy-spawn --headless`. The next orchestrator adopts it: a task with `.run/status`, `.run/questions.md` or a live `.run/coordinator.pid` is verified or resumed, never relaunched.
- Under agterm the orchestrator runs up to `planning.max_parallel_tasks` (default 2) coordinators at once, in dependency order; a `START` at the cap stays open until a slot frees. The core path keeps one coordinator at a time. It hands over to a fresh session (ADR 0011) after a closed task only when no coordinator is running; queued `START`s do not hold the handover; its liveness check covers every running coordinator.

## Alternatives considered
- The board spawns an agterm coordinator directly - an orchestrator exists under agterm, and bypassing it skips its verify loop and parallel cap.
- Parallel coordinators in one checkout - they collide on `git switch` and the dirty-tree check.
- Disable Start outside agterm - leaves plain-terminal users without the feature (ADR 0002 keeps the core path whole).
- Keep one task at a time and let Start only reorder the queue - independent tasks still wait for each other.

## Consequences
- Good: independent tasks run in parallel; the developer starts work from the board on both runtimes; one request path for all board actions.
- Bad / cost: one worktree per task on disk; two coordinators run (and cost) at once; the orchestrator waits on several sessions; on the plain-terminal path a coordinator runs without an orchestrator until the next one verifies it.
- Follow-ups: `flowy-resume` and `docs/runtime.md` describe parallel coordinators; `docs/config.md` documents `planning.max_parallel_tasks`.
