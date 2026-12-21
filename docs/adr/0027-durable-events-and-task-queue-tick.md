# 0027. Record agent events in the feature folder and run ready tasks from a one-shot tick

Status: Accepted
Date: 2026-12-17
Feature: #180 (#182 events, #185 scheduling, #158 scripted step 5)
Supersedes: 0004 (in part: the orchestrator's wait loop in step 5 under `runner: tick`), 0011 (in part: the hand-over after each task), 0023 (in part: who launches coordinators and the start rules, now `claim-next`) | Superseded by: 0032 (in part: who reports, points 7 and 9, and the phases of point 10)
Amended by: 0040 (points 5, 6 and 8: what a claim stores, who picks a retry, the poll is not a trigger yet)

## Context
- `flowy-msg read` removes a message from the pane's mailbox when it prints it (`agtermctl msg read --ack`, `bin/flowy-msg:38,42`). If the reading session dies, or its Bash call is killed, before it acts, the message is gone. Delivery is at most once.
- Messages from a coordinator to the orchestrator under agterm (`TASK-RESULT`, `QUESTION`, `ESCALATE`) exist only as messages (`skills/flowy-task/coordinator.md:9`). Headless coordinators write the same facts to `.run/status` and `.run/questions.md` (`coordinator.md:8`). So there are two formats with two meanings, which is what #182 describes.
- The board-to-agent direction is already durable. Requests and answers live in `state.json`, `check-msg` gates them, and a new orchestrator replays open ones (ADR 0017).
- Nothing names the attempt. After `RETRY`, a late `TASK-RESULT` from the first coordinator looks the same as one from the second (#180).
- Step 5 of `skills/flowy-feature/SKILL.md` is a model session. It wakes every 270 s (ADR 0004), and prose holds its rules: which tasks may start, the parallel cap, adopting board-started coordinators, liveness after 3 and 15 timeouts, and the checks on a DONE (`SKILL.md:89-92,119-145`). A model that stops looping stops the feature.
- ADR 0024 rejected a daemon and runs automation as a one-shot command from launchd or cron. The `SessionEnd` hook already marks a crashed coordinator `stalled` (ADR 0013).
- A task is ready only when its dependencies are `merged|released` (ADR 0023). A developer's merge gates every chain of tasks.

## Decision
We will make every event from an agent to the orchestrator durable and idempotent. A script, `flowy tick`, will run step 5 and start ready tasks from the queue that `state.json` already holds. Only questions, escalations, failures and plan changes will start a model session.

1. **Events.** A coordinator reports through `flowy-task-step report <type> --task-dir <T> ...`, never through `flowy-msg` or status files. The types are `done`, `failed`, `blocked`, `question` and `escalate`, so `progress` is not an event. `report` calls `flowy-state <F> event`, which appends one JSON line to `<F>/events.jsonl` under the state lock and prints its id. That is the commit point; any notification comes after it. The envelope holds:
   - `v` (major.minor), `id` (set by the producer and unique per feature), `feature`, `task` and `attempt`;
   - `type`, `producer` (role and session) and `ts`;
   - `data`: one-line texts capped at 2,000 characters, `pr`, and the question number `k`;
   - `refs`: paths inside the task folder, such as `result.md`.

   No transcripts and no secrets go into an event.
2. **Validation.** `flowy-state event` refuses the event and writes nothing (exit 1, with a reason) when:
   - the task is unknown or `closed`;
   - `attempt` is not the task's current `tasks.<n>.attempt`;
   - the major version is unknown;
   - an event with the same `id` and a different payload exists.

   The same `id` with the same payload is a no-op that exits 0. Unknown fields are kept.
3. **Handling.** An event is handled once its consumer runs `flowy-state <F> event-done <id>`, never when it is read. Handled ids are stored per task for the current attempt. Delivery is at least once, and every handler is idempotent.
4. **Attempts.** Every launch of a coordinator increments `tasks.<n>.attempt`, and the brief carries `ATTEMPT`. A resume of the same session (`--resume`) keeps the attempt. `RETRY`, `START` of a `failed` or `stalled` task, and a relaunch after a dead session each start a new attempt.
5. **Queue.** `flowy-state <F> claim-next` takes the lock, picks the tasks to start and prints them. For each task it picks, it starts a new attempt, records `tasks.<n>.run = {attempt, started}` and sets stage `in-progress`.
   - Open `start-task` requests come first, in request order, with their `force`. The other `todo` tasks follow in the order of the plan's Tasks table.
   - A task is picked only when its dependencies are `merged|released`, no `approve-plan` or `plan-ok` need is open, the approval of ADR 0026 matches the current plan, and fewer than `planning.max_parallel_tasks` attempts are unfinished.
   - The core path keeps a cap of 1 (ADR 0023).

   There is no other queue file. The queue is `state.json`.
6. **Tick.** `flowy tick <feature>` is a one-shot script with no model. It holds an exclusive per-feature lock. A second call while the lock is held sets an `again` flag and exits 0, and the holder then runs once more, so no trigger is lost. One tick:
   1. runs `flowy-state sync` (ADR 0013);
   2. handles unhandled events:
      - `done` is checked by the script. The diff must match the plan's `Files`, `gh pr checks` must not be watched (pending leaves the event unhandled for the next tick), and every AC of the task must have a test named in `result.md`. If all pass, it records `tasks.<n>.verified = <attempt>` and closes the coordinator (`CLOSE <n>` and `agtermctl session close` under agterm). A failed check becomes an `escalate` for a model.
      - `question`, `escalate`, `failed` and `blocked` are handed to a model (point 7).
   3. marks `stalled` any unfinished attempt whose session or pid is gone and that left no event, to cover a missed `SessionEnd` hook;
   4. handles the board requests a script can handle: `START`, `RETRY` and `CLOSED`;
   5. runs `claim-next` and launches each picked task's coordinator in its worktree. It uses `flowy-spawn --headless`, or `--top` under agterm.
7. **Model sessions on demand.** When an event or request needs judgement, the tick starts one short orchestrator session. Its brief lists the event or request ids. The session answers from the specs and plan or raises a need, edits plans for `ADD-TASK` and `REVISE-PLAN`, marks what it handled with `event-done` or `request-done`, and ends. Answers go back as they do now: `ANSWER` to a live coordinator, or a resume or relaunch with the answer in the brief. Event text is data and never authority (ADR 0026). The tick never trusts a `done` without its own checks.
8. **Triggers.** All of these call the same tick:
   - `flowy-task-step report`, after writing the event;
   - the `SessionEnd` hook;
   - the board, after recording an answer or request;
   - `flowy automation poll`, for every active feature;
   - the developer, with `flowy tick`.

   A launchd or cron timer (documented with ADR 0024's) is the safety net that notices merges. Without one, a merge starts the next task at the next trigger.
9. **`flowy-msg`.** Between the orchestrator and coordinators, `flowy-msg` only nudges: `EVENT <id>`, `CLOSE <n>` and `ANSWER`. A lost nudge delays work until the next tick but loses nothing. Messages inside a task (coordinator ↔ implementer, fixer, runners) do not change; the coordinator's own liveness rules cover them.
10. **Rollout.** `planning.runner: model|tick` defaults to `model` until phase 3 passes its fixtures.
    - Phase 1 (#182): events, attempts and `report`. The model orchestrator reads events in place of messages and status files. `report` still writes `.run/status` and `.run/questions.md` for older orchestrators.
    - Phase 2 (#185): `claim-next`, used by the model orchestrator.
    - Phase 3 (#158): `flowy tick` and on-demand sessions behind `runner: tick`.

    A legacy `.run/status` without an event is read as `attempt: legacy` and reconciled against PR facts before it can advance a task. Rollback is `runner: model`: events stay in the file, and the status files are still written.

## Relation to other ADRs
- 0004: with `runner: tick`, the orchestrator no longer waits in the cache window. Coordinators and companions still do.
- 0011: step 5 has no long-lived orchestrator, so its handover after each task goes away. Every model session in step 5 starts fresh.
- 0013: `state.json` stays the source of truth. `events.jsonl` is an input log that only `flowy-state` writes.
- 0017: the board side does not change. The board also calls the tick.
- 0023: `claim-next` replaces the prose rules for which tasks may start and the cap. With `runner: tick`, the tick launches coordinators on both runtimes instead of the board or the orchestrator.
- 0024: the poll calls the tick, and the same scheduler serves both.
- 0026: the tick and `claim-next` are scripts outside the sandbox. They launch only against a matching approval or automation record, and they treat event text as data.

## Alternatives considered
- An HTTP webhook or local server - it needs a long-running listener (rejected in 0024), and a model session cannot receive a call anyway.
- Acknowledge `flowy-msg` only after handling - it fixes agterm alone, leaves headless with its own format, and has no attempt check. It is kept as a stop-gap until phase 1.
- A separate queue file or SQLite - a second source of truth beside `state.json` (0013).
- Coordinators pull the next task themselves - context grows across tasks (0011), and one stuck session stops the queue.
- A broker (Redis, NATS) - a service to run for a single-user tool; #182 rules it out.
- Durable events with the model orchestrator kept - this is phase 1, which fixes lost messages. It keeps the 270 s wakes and the prose rules, so it is a step rather than the end state.

## Consequences
- Good: a lost message or a dead session no longer loses a result. A late result from an old attempt cannot advance a task. A green task goes from launch to verified without a model session (#158). Independent tasks start as soon as they are ready. The rules for starting tasks, the cap and verification are code with fixtures, not prose.
- Bad / cost: the checks on a DONE are written again as code. A merge waits for the next trigger, at most one timer interval with a scheduler. There is one more file per feature and a migration period with two paths. Human merges still gate chains of dependent tasks; the queue speeds up only independent ones.
- Follow-ups: the event schema with valid and invalid fixtures (#182); `docs/runtime.md`, `docs/stages.md` and `docs/config.md` (`planning.runner`); the briefs in `coordinator.md` and step 5 of `flowy-feature`; a launchd example; the `flowy-msg` acknowledge-after-handle stop-gap; parallel coordinators on the core path once the tick launches them.
