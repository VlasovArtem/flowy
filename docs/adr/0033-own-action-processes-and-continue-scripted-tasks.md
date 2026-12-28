# 0033. Own action processes through locks, and continue a scripted task from its interrupted actions

Status: Accepted
Date: 2026-12-19
Feature: event-driven-coordinator-2
Supersedes: 0032 (in part: point 3, the status `started` is not written to state.json) | Superseded by: -
Amended by: 0041 (a new attempt can also start from a `done` flow, for a PR round), 0059 (a flow can also be stopped by a pause)

## Context
- ADR 0032 points 4, 7 and 8 ask for a claim per action, one atomic commit of each decision, and recovery when the launcher is gone. They do not say how a script knows that a launcher or an agent process is still its own. The repo checks liveness with `kill -0` on a pid file (bin/flowy-state `coordinator_running`), which a reused pid defeats.
- A decision that blocks or fails a task empties its open actions (`stop()` in bin/flowy_flow.py), while their processes may still write to the worktree.
- ADR 0030 continues a started task without resetting progress. For a scripted task the progress is the stored flow, not a brief for a model.
- ADR 0032 point 3 gives an action a status. Writing `started` to state.json would add a second record of what the claim file already says.

## Decision
We will keep one rule for every action process: it may run only while its action is open in the task's current attempt.
1. The flow is stored as `tasks.<n>.flow`, the config it was started with included. It is active while `flow.attempt` equals `tasks.<n>.attempt`. While active, the task takes only 1.1 events; otherwise the 1.0 rules apply unchanged. An action is open when the task is not closed, the flow is active and lists the action.
2. The claim is the record of `started`. `state.json` lists open actions as `pending` and is not written when one starts.
3. The launcher checks that the action is open, creates the claim and takes an exclusive `flock` on it, all before it releases the state lock, and holds the `flock` for its whole life. The descriptor is not inherited by any child. A launcher is alive exactly when that lock is held. Every probe runs under the state lock, and `recover` keeps the claim locked during its repair.
4. A small wrapper leads the agent's process group. It records its pid, start time (UTC, C locale) and boot id, then waits on a pipe for the launcher's go. It runs the agent as its child, records the exit code, and stays until the launcher stops the group, so the leader is alive whenever the group is signalled. When the pipe closes, the launcher is dead: the wrapper then stops the group itself (TERM, KILL after 5 seconds), or never starts the agent. It handles TERM, so it outlives a TERM to its own group and only KILL ends it. The launcher signals the group before it reaps the wrapper. Others signal the group only when boot id, pid and start time of the leader match the record. A group without its leader is reported, never signalled; another boot id, no such group, or a leader with another start time means that ours is gone.
5. No cancel list is stored. A launcher stops its process when it sees that the action is no longer open. `flowy-action recover` does it when the launcher is gone.
6. One event per action from its launcher, and one answer per waiting question. The ids are hashes of task, attempt, action id and which of the two it is, so a repeated record is a no-op and ids do not grow along the chain.
7. A decision that stops the task keeps the flow as it was before that decision. A continue is one write: new attempt, that earlier flow (or the current one when nothing stopped it) with its step, facts and pending question, its open actions pending again under new ids, and fresh per-attempt limits, because the developer asked for it. Facts (findings, unresolved issues, failures, `reviewed`, `pr`) are kept, so the gate and the review of unresolved findings still apply.
8. A start or continue is refused while a launcher or process of the task is alive (ADR 0030: never a second one), and a continue also while a finished result is not decided yet, so no finished step is lost.
9. Agent files are data: results are read without following links, with a size limit, and only after the launcher matched the action id against the open ones. The spec of an action (provider, command, brief) comes from the caller, outside the action folder, and is trusted.

## Alternatives considered
- `kill -0` on a pid file, as today - signals or trusts a stranger after pid reuse or a reboot.
- A cancel list in state.json - a second truth beside the open actions that recovery would have to reconcile.
- `started` in state.json - one more write and crash point per action, and recovery must check the claim anyway.
- Continue by replaying events into a fresh flow - repeats finished steps and pays for agents again.
- Keep counters across a continue - a task that failed on a limit would fail again at once.

## Consequences
- Good: a crash leaves no untracked process and no second writer. Late results of stopped siblings cannot advance a task.
- Good: recovery needs no state of its own and can run any number of times.
- Bad / cost: each launcher reads `state.json` once a second while its agent runs.
- Bad / cost: any process of the same user can call `flowy-state event` and forge a result, as with 1.0 events. Only role permissions (0026) close that.
- Bad / cost: an agent that moves a child to another session escapes the group stop.
- Bad / cost: a continue after a limit that was reached for the wrong reason can spend the whole budget again.
- Follow-ups: rollout step 3 calls `recover` first in each tick, builds the action specs and maps the flow to board stages.
