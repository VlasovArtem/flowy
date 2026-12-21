# 0041. Run a PR fix round as a new attempt of the task's flow

Status: Accepted
Date: 2026-12-21
Feature: event-driven-coordinator-5
Amends: 0032 (the transition table: a `done` flow can take a PR round), 0033 (point 7: a new attempt also from `done`) | Supersedes: - | Superseded by: -

## Context
- ADR 0032 step 5 moves `flowy-pr-fixer` to the launcher. `flowy-action` runs only an action that is open in the active flow of the current attempt (ADR 0033), and a flow at `done` accepts no event (bin/flowy_flow.py).
- After a fix the same steps are needed as in a task: generate, checks, gate, commit, push, CI. The flow has them, with limits and recovery. Today the skill repeats them in prose and commits with `git add -A`.
- Collecting comments and posting replies need the developer (withheld comments, approval) and stay in the skill.

## Decision
We will run each PR round of a tick task as a new attempt of its flow that begins with a new action kind, `pr-fix`.
1. `flowy tick <feature> --pr-round <n>` checks the task, fast-forwards its worktree to the PR branch, stores the current plan hash, and calls `flowy-state <F> flow-pr-round <n>`, which stores a flow with a synthetic `pr-round` event, as `flow-start` does with `claim-next`. It is accepted only from a flow at `done` with a PR.
2. The new flow keeps `pr` and the config and no other fact of the finished attempt (such as `missing_tests`, ADR 0039), sets `reviewed`, and has fresh limits. It stores `pr_round = {round, only}`.
3. `pr-fix` reports `pr-fixed {changed}`. With `changed: true` the flow goes on with generate, checks, gate, commit, ship, CI and final; with `false`, with final only. Failures use the existing `fix` rows. There is no review round of ADR 0008, as in the skill today: a person is reviewing the PR and sees the change.
4. The agent writes the round file and the draft replies in the task folder. The flow never posts. Final refuses a worktree with changes and sets `approved: false` on every draft (so does the start of a round), so only the developer's answer in the skill approves a reply.
5. A round that stops is continued as any other flow (`--task`, ADR 0033 point 7).
6. A round is not refused by the cap, because the developer asked for it, but it counts as a running task.

## Alternatives considered
- Launch `flowy-action` outside a flow - needs a second ownership rule, second limits and a second recovery beside ADR 0033.
- Reuse the `fix` kind - its result has findings or failed checks, and its brief must not decide about replies.
- Reopen the finished attempt - late events of that attempt would be accepted again.

## Consequences
- Good: a PR round gets the gate, the Files rule (ADR 0019), CI, limits and recovery without new code paths; no message.
- Bad / cost: a fix outside the plan's Files table stops for the developer, where the skill used to commit it.
- Bad / cost: the `result.md` and the final event of the task are written again for each round.
- Follow-ups: a review round for large PR fixes, if they turn out to need one.
