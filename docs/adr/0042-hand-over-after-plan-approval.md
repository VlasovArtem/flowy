# 0042. Hand over to a fresh planning session after plan approval

Status: Accepted
Date: 2026-12-22
Feature: -
Supersedes: - (amends 0011: a third hand-over point) | Superseded by: -

## Context
ADR 0011 ends the orchestrator session after analyze and after each verified task. Everything before that, from code context to the task plans, stays in one session on the planning model. In an 11-task feature that session reached about 275k tokens of context by the end of the plan phase and about 360k while writing the task plans, then ran out and was summarized during analyze. Of the $8.56 spent in the main session, $6.42 was cache writes and reads and $2.14 output. Steps 4 and 4b need the specs, the approved plan and pointers into the code, not the conversation that led to them.

## Decision
We will hand over once more, right after plan approval, when the plan has 3 or more tasks. The next session runs on the planning model (`agents.orchestrator`), writes the task files and runs analyze, then hands over to the runner as before. Before ending, the first session writes the pointers it found to `## Notes for the task files` in `state.md`, so the next one does not search again.

There is no such hand-over for templated features, automation runs (ADR 0024), planners on Codex or Agy, or planners started by `flowy resume`, whose launcher owns the hand-over.

## Alternatives considered
- Hand over between specs and plan too - the plan needs most of what the specs phase read, so the next session would load it again.
- Always hand over - with one or two tasks, loading a new session costs about what it saves.
- Write the task plans on the runner's Sonnet model - cheaper, but implementers follow these plans without exploring, and analyze is where integration mistakes are found.

## Consequences
- Good: task plans and analyze start from a short context; estimated saving about $1 per large feature, and no summary in the middle of planning.
- Bad / cost: one more step for the developer on the core runtime; a pointer missing from the notes costs a locator call.
- Follow-ups: compare the orchestrator rows in `cost.md` for the next large features with this one; drop the hand-over when it does not save.
