# 0064. Continue a task whose agent was already dead when the start was requested

Status: Accepted
Date: 2026-12-30
Feature: 299_board-start-task
Supersedes: - | Superseded by: -

## Context
ADR 0040 rule 5: only a request made after the stop continues a flow, so a start pressed while a task runs cannot override a later stop. A request stores `seen = {attempt, stopped}`. An agent that was killed is recorded only by the next pass. A start pressed in between sees `stopped: false`; its own pass then records the death, stops the flow and closes the start. The developer sees "already running" and a stopped task (feature 568, 2026-12-29).

## Decision
We will store `seen.dead`, the ids of the open actions, on a start or retry request when, under the state lock, the flow has open actions and every one is claimed, has no live launcher, a process group that is gone and no valid result. A `start-task` request continues a stopped flow of the same attempt when the event that stopped it is the end of one of these actions and the flow is not paused. While one of them is still open in the flow the request waits. Any other stop after the request (a live agent that blocked, a pause, a block of the relaunched agent) is still not overridden. The scheduler stays pure: `flowy-state` reads the processes.
A request that ends without a start stores why in `closed`; one that stays open stores why in `waiting`.

## Alternatives considered
- A boolean `seen.dead` - a relaunch keeps the attempt, so a later pause or block would be undone too.
- Continue every start whose attempt matches - overrides a stop that came after the press, which ADR 0040 forbids.
- Run recover before the request is recorded - the board would wait for a pass before the click is stored.
- Only fix the text and ask for a second press - the first press still does nothing.

## Consequences
- Good: one press is enough after a killed agent; every request says what came of it.
- Bad / cost: one process lookup per open action when a start is recorded.
- Follow-ups: a pass that notices dead agents without a start.
