# 0040. Schedule the tick tasks of a feature with claims in state.json

Status: Superseded
Date: 2026-12-21
Feature: event-driven-coordinator-5
Amends: 0023 (who counts against the cap; the start gate is not used for tick tasks), 0027 (points 5, 6 and 8: what a claim stores, who picks a retry, the poll is not a trigger yet), 0038 (point 6: the board's start) | Supersedes: - | Superseded by: 0082

## Context
- ADR 0027 points 5 and 6 and ADR 0032 step 5 ask for `claim-next` and a tick that schedules the feature. They say that a claim starts the attempt and stores `tasks.<n>.run`, but `flow-start` (bin/flowy-state `flow_start`) raises the attempt itself and needs a config that the tick builds from the plan and flowy.yaml.
- The one-task limit is a loop in `check_start` (bin/flowy-tick). No code reads `planning.max_parallel_tasks`.
- The board records a request and then runs `flowy tick --task` (tui/headless.py `start_tick`). When the tick also handles requests, both could start the task.
- `flowy-task-step worktree` fetches, may push the feature branch and adds a worktree in the shared repository, without a lock.
- The approval record of ADR 0026 is not built; only the open `approve-plan` and `plan-ok` needs exist.

## Decision
We will make `flowy-state claim-next` the only place that picks tick tasks, and `flowy tick` the only place that starts them.
1. **Claim.** `claim-next` stores `tasks.<n>.run = {attempt, started, request?}`, where `attempt` is the attempt that will start. A claim is open while `run.attempt` is above `tasks.<n>.attempt`. An open claim counts against the cap and is returned again until `flow-start` or `flow-continue` raises the attempt; the same write closes its request. `claim-refuse` stores `run.refused` with the reason, the task note and the closed request in one write: the claim no longer counts, and the task is picked again only for a new request or `--task`.
2. **Order.** Open claims, then open `start-task` and `retry` requests of tick tasks in request order, then `todo` tick tasks in plan order; no automatic pick while a tick task is stopped (`blocked`/`failed`, not paused) in its `branch` step, while requests and `--task` still start.
3. **Queue gate.** Tasks without a request are picked only while the feature stage is `in-progress`. The orchestrator sets it once the plan is approved and the task plans are checked, so registering tasks starts nothing. The first started task sets it too.
4. **Cap.** 1 on the core path, else `planning.max_parallel_tasks` (2 when not set). Model coordinators and PR rounds count, and so does a flow that waits for the developer; a merged, released or closed task never counts.
5. **Requests.** `claim-next` gives every open `start-task` and `retry` request of a tick task one outcome: pick, refuse, close, or wait for a slot, a dependency or an approval. A request stores the attempt it saw and whether the flow was stopped then; only a request made after the stop continues it. So a start pressed while a task runs cannot override a stop that comes later. The board records the request and runs a plain pass. Requests of model tasks stay with the orchestrator.
6. **Budget.** Above 1.5 x `budget_usd` only requested tasks start, and the developer gets a need. The orchestrator made this check after each task; an automatic start has no orchestrator.
7. **Triggers.** A trigger asks the state, not for a change: `claim-next --dry-run` says whether a pass has work (picks, requests to end, needs to raise or apply), and the board starts a pass after its sync when it does. A merge that another process recorded is therefore not missed. Only features with a tick task are asked, and `planning.runner: tick` with an open queue is the developer's opt-in to automatic starts.
8. **Repository lock.** The worktree and branch steps hold a `flock` in the git common directory around fetch, feature branch creation and `git worktree add`.

## Alternatives considered
- `claim-next` starts the flow itself - `flowy-state` would have to read plans and check commands under its lock.
- Trigger only when a sync changes a task to `merged` - a sync by a hook or another tick hides the change from the board.
- Keep `--task` in the board and skip its request in the tick - two starters again, and no queue at the cap.
- The poll of ADR 0024 as a trigger - outside agterm it would use the core path's cap and run agents without sessions; left for later.
- A lock around the whole branch step - the generate steps can take minutes.

## Consequences
- Good: one set of rules, in code, for the board, the orchestrator and the tick; a crash between claim and start loses nothing and starts nothing twice.
- Bad / cost: with `planning.runner: tick` a developer who starts one task from the board opens the queue for the others.
- Bad / cost: two tasks that change the same file can now run at once; the plan has to make one depend on the other.
- Bad / cost: with the board closed, a merge starts the next task only at the next pass; a timer that runs `flowy tick <feature>` closes the gap.
- Follow-ups: the poll as a trigger; the approval record of ADR 0026 as a further condition; file overlap (#185); step 6 of ADR 0032.
