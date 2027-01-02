# 0083. Run a feature without a resident model; start one short session per stop

Status: Accepted
Date: 2027-01-02
Feature: 569_run-without-resident-model
Supersedes: - (amends 0031 and 0079) | Superseded by: -

## Context
Since ADR 0082 the coordinator runs every task, but an orchestrator model session stays open only to receive stop needs (ADR 0079), `revise-plan` requests and to do end-of-feature steps; each wake re-reads its context. ADR 0057 keeps one process around a pure step function. ADR 0079 states that no timer polls GitHub.

## Decision
We will end the orchestrator session once the coordinator runs. The coordinator polls open task PRs from a timer, does the end-of-feature steps with scripts, and for each raise of a stop need starts one headless `orchestrator` session with a bounded brief. That session is read-only (`Read`, `Grep`, `Glob`) and returns `retry` with an optional note or `escalate`; the coordinator applies it. Limits: one per raise, two per task, a timeout; anything else goes to the developer, who answers on the board. `sessions.need: off` turns it off.

Amending ADR 0031: the coordinator may run the automatic cleanup pass. Only that child process gets an environment without the agent-session variables, as with the board; `cleanup.auto` and the `delete_*` keys stay the authority, and a cleanup command from an agent session is still refused.

## Alternatives considered
- Keep the resident session and shorten its context - it still pays one context per wake.
- A new `flowy run` daemon or launchd job - `flowy coordinate` already is the background process.
- Let the need session repair code, plan or state - its input is untrusted text and the task plan is the authority of the run.

## Consequences
- Good: zero model turns without stops; bounded, attributed cost per need.
- Bad / cost: the coordinator process lives while PRs are open and calls `gh` every interval; stops that need a plan or code change reach the developer, which a resident session could have fixed.
- Follow-ups: a supervisor for a dead coordinator stays with #935. This replaces the "no timer polls GitHub" statement of ADR 0079.
