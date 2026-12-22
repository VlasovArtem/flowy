# 0032. Run each task with a scripted, event-driven coordinator and remove flowy-msg

Status: Accepted
Date: 2026-12-19
Feature: event-driven-coordinator (#180; #181 transitions, #183 recovery, #158 and #185 scheduling)
Supersedes: 0004 (the rest of it: no model session waits), 0005 (the coordinator as its own model session), 0006 (in part: its rejection of a scripted coordinator), 0017 (in part: delivery by message), 0027 (in part: who reports, points 7 and 9, and the phases of point 10) | Superseded by: 0033 (in part: point 3, the status `started` is not written to state.json)
Amended by: 0041 (a finished flow can take a PR round as a new attempt)

## Context
- ADR 0027 made events between a coordinator and the orchestrator durable: `events.jsonl`, attempts, `event-done`. `flowy tick` and `claim-next`, its phases 2 and 3, are not built.
- Inside a task nothing is durable. The coordinator, implementer, fixer, reviewers and runners talk through `flowy-msg` (0027 point 9 keeps it). `flowy-msg read` acknowledges a message when it prints it, so a session that dies before it acts loses the message.
- The coordinator is a model session that mostly waits and routes: it wakes every 270 s (0004), and prose in `skills/flowy-task/coordinator.md` holds its transitions, round limits and liveness rules. Its mechanical steps are already scripts: `flowy-task-step branch|red|commit|gate|ship`, `flowy-run`, `flowy-review`.
- The two runtimes run the same step in different ways: subagents on the core path, companions and messages under agterm.
- Providers end differently. `claude -p` exits when it is done. Claude, Codex and Agy companions are interactive and stay open. The `openai` adapter is one API call without tools. Only Claude has a headless mode in flowy (`adapters/agents/`).

## Decision
We will replace the model coordinator with a Python script that handles one event at a time and starts one-shot agents. No agent waits for a message, and `flowy-msg` is removed.

1. **Coordinator.** `flowy tick <feature>` (0027 point 6) also runs the steps inside a task. Its core is a pure function in `bin/flowy_flow.py`: `decide(task, event, config) -> (task, actions)`. It does no I/O and calls no model. An event with no row in the transition table sets the task `blocked`; it is never ignored or guessed at.
2. **One event at a time.** The tick holds one exclusive lock per feature and handles events in log order. A trigger that finds the lock held sets the `again` flag of 0027. The lock covers decisions and launches only. Agents, checks, reviews, pushes and other slow work run outside it as actions, so tasks still run in parallel.
3. **Actions.** An action is one run of an agent or a script. It has an id derived from the event that caused it, a kind, a status (`pending`, `started`, `finished`) and a time limit. At most one action that can write to a task's worktree is open at a time, and no check or review runs beside it. Independent checks run in parallel, and so do reviewers.
4. **Launcher.** Every action runs under one launcher, for all providers and in both runtimes:
   - it claims the action by creating its claim file exclusively, so a second launch of the same action does nothing;
   - it starts the agent or script, headless or in an agterm session;
   - the action ends when a valid result file exists, the process exits or the time limit passes. The launcher then stops any process it started that is still running;
   - it records exactly one event and triggers the tick.
5. **Agents report by file.** An agent does one job, writes `<T>/.run/actions/<action>/result.json` and stops. Only the launcher turns that file into an event. Agents never call `flowy-state` or message each other. A missing or invalid result becomes `agent-exited` with the exit code.
6. **Events.** The envelope of 0027 goes to version 1.1 with a new field, `action`, and the types in the table below. `flowy-state event` refuses an event whose action is not open in the task's current attempt. Event text stays data and never gives authority (0026).
7. **Commit point.** `state.json` stays the source of truth (0013). One atomic write stores the new step, the round counters, the handled event id and the `pending` actions. Actions start only after that write. The decision is then appended to `events.jsonl` as a `decision` line for audit; a tick adds any that is missing. This is an event-driven workflow, not full event sourcing: state is not rebuilt from the log.
8. **Recovery.** Each tick first compares open actions with their claims:
   - `pending`, or `started` with no claim: launch it;
   - claimed, launcher gone, valid result present: record its event;
   - claimed, launcher gone, no result: stop what is left of the process, then record `agent-exited`.

   Script actions with outside effects must be safe to repeat: before they act they look for the existing commit, remote branch or PR, as `ship` already does for a PR.
9. **Limits.** Validation rounds, review rounds (0008), retries after `agent-exited` (one per step) and total actions per attempt are counted in `state.json` and checked by `decide`. A reached limit sets the task `failed` or `blocked` with the reason.
10. **Judgement.** When a step needs a judgement, the tick starts a one-shot agent in a new role, `decider`. It gets the question, the task plan and the ACs, and must pick one of the answers the table allows for that question: allow or refuse a test change, RED valid or not, an answer found in the specs or plan, ask the developer, or fail. It cannot change the scope or the Files table; that goes to the developer as a plan change (0026).
11. **Developer answers.** The board and `flowy` record answers and requests with `flowy-state` as today, then trigger the tick. No message is sent. The tick starts a new action with the answer in its brief. It resumes the session that asked when the provider supports that, else it starts a fresh one.
12. **Planning** (specs, plan, approval) stays an interactive model session. Under agterm it waits for a board answer with `flowy-state wait <need>`, which reads `state.json`.

### Transitions

| Step | Event | Next |
|---|---|---|
| start | task claimed (`claim-next`) | `branch`, then implementer: write tests |
| tests | `tests-written` | `flowy-task-step red` |
| red | `red-ok` | commit the tests, then implementer: implement |
| red | `red-invalid` | implementer: fix the tests, with the reason |
| red | `red-unjudged` | decider |
| implement | `implemented` | generate steps, then lint, build, unit and integration |
| validate | `checks-passed` (`GATE-OK`) | commit; then review, or ship when review is complete |
| validate | `checks-failed` | fixer with all failures in one batch |
| fix | `fixed` | rerun the failed checks, then the full gate (0021) |
| review | `review-done`, from every reviewer | verifier when there are critical or major findings, else ship |
| verify | `verified` | fixer for accepted and disputed findings (0008), else ship |
| ship | `shipped` | wait for CI without a session |
| ci | `ci-passed` | the script checks of 0027 point 6, then `done` |
| ci | `ci-failed` | fixer, then validate and ship again |
| any | `question` | decider, then resume or ask the developer |
| any | `answered` | continue the step that asked |
| any | `blocked`, `step-failed` | decider, or `blocked` when the cause is metadata |
| any | `agent-exited` | retry once, then `failed` |

Work the model coordinator does today moves as follows:
- The verifier merges and deduplicates findings. A script enforces that `REFUTED` alone never drops a protected finding (0008).
- Scripts write `result.md`, `review.md` and the PR body from the plan, the results and the events. The task plan gets `type` and `scope` fields for the commit subject.
- A `left` file after a commit, or a path outside the Files table, stops the task for the developer.

### Language
The coordinator is written in Python, standard library only, like `flowy-state` and `flowy_events.py`. This settles #191 for this component only. Transitions are tested with JSON fixtures of events and expected actions, so a later port can reuse them.

## Rollout
`planning.runner: model|tick` (0027 point 10) defaults to `model`. Each task records its runner when it starts and keeps it until it ends, so a running task is never migrated. The superseded ADRs keep applying to tasks on `model` until step 7.
1. `decide`, the event types and the fixtures. Nothing calls them yet.
2. The launcher, with a result file for every provider, and recovery tests that kill it at each point.
3. `flowy tick` runs one task on the core path. The model orchestrator still starts tasks; it sees only the task's final events.
4. The same under agterm, and board answers without messages.
5. `claim-next` and feature-level scheduling (0027 points 5 and 6), and `flowy-pr-fixer` on the same launcher.
6. `tick` becomes the default once flowy has shipped several of its own features with it and cost per task is no higher than with `model` (0007).
7. When no unfinished task uses `model`: remove `flowy-msg`, `flowy-runner`, `coordinator.md`, the `model` runner, and the `agtermctl msg` permissions in `flowy-spawn`.

Rollback before step 7 is `runner: model` for new tasks; a `tick` task finishes or is retried on `model` as a new attempt. After step 7 it means installing the previous release.

## Alternatives considered
- Keep a model coordinator that reads events - smallest change, but it still pays for wake-ups and routing, and the transitions stay prose that a model can skip.
- Full event sourcing, with `state.json` rebuilt from the log - gives replay and history, but every `flowy-state` command writes state directly today, and facts from GitHub and from the developer would all have to become events first. Point 7 leaves this open.
- Make `flowy-msg` durable - fixes lost messages under agterm only, and agents still wait.
- A long-running coordinator process - reacts at once, but needs supervision and restart; 0024 rejected a daemon.
- Agents record their own events - fails for providers that cannot run flowy's scripts, needs write access for every role, and an agent can keep editing after it has reported.
- Agents start the next agent themselves - no single place for limits, recovery or the transition rules.

## Consequences
- Good: a crash at any point leaves either a result to record or an action to retry. Transitions and limits are code with tests. Both runtimes and all providers share one path. A task without questions needs no coordinator model.
- Good: each agent has its own session, so its cost and model are per role on the core path too (#161, #162).
- Bad / cost: fresh agents read the plan and code again, where a companion kept its context. Resuming after the prompt cache expires writes the context again. Step 6 of the rollout measures this.
- Bad / cost: a case the table does not foresee blocks the task, where a model might have improvised. Expect more `blocked` tasks at first.
- Bad / cost: under agterm the developer can no longer steer a task by typing to its coordinator, only through the board. Agent sessions close when their result is in.
- Bad / cost: two runners to maintain until step 7.
- Bad / cost: if the launcher dies, for example on a reboot, the task waits for the next trigger. A timer (0027 point 8) is needed for unattended runs.
- Follow-ups: the event schema 1.1; `docs/runtime.md`, `stages.md`, `config.md` and the cookbooks; the `decider` role in the workspace config and the role matrix of 0026; default time limits; which providers can resume a session; re-check #159, #160 and #164, which improve the parts this replaces.
