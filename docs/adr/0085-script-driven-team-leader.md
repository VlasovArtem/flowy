# 0085. Run a milestone with a script-driven leader, not a leader model session

Status: Accepted
Date: 2027-01-02
Feature: 873_team-leader-mode
Supersedes: - | Superseded by: -

## Context
Running a milestone needs a leader model session plus briefs and watcher scripts kept in one machine's agent memory. The session holds its context all run, its address goes stale when replaced, and its rules are lost at a hand-over. ADR 0057 and 0083 already run one feature from a script around a pure step function with short model sessions.

## Decision
We will run a milestone with `flowy lead`: one process per run, an flock, a pure step function and a store in `<workspace>/leader/<run>/`. It starts one feature at a time in agterm, decides progress from facts (state.json, PR state, CI), and starts a model only to draft the away plan and to answer a plain task question. It holds one live feature session at a time. It has no mail address and sends no signal a session waits for; a run's rules live in one file that sessions look up with `flowy lead rules <ticket>`. The developer confirms the run's away plan before it starts.

## Alternatives considered
- A resident leader model session (today) - context cost, stale address, lost rules.
- Extend the per-feature coordinator to several features - it owns one state.json; a second level of scheduling would mix two lifecycles.
- A daemon or launchd job - a process in an agterm session is visible and enough (#935 covers supervision).

## Consequences
- Good: no model turns while nothing is asked; a run resumes from disk.
- Bad / cost: judgement the leader session gave (fixing a red feature PR, editing a plan) now waits for the developer.
- Follow-ups: Haiku leader only after replay and a shadow run.
