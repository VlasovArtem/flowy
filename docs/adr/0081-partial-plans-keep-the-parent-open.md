# 0081. Keep the parent issue open while the plan has unregistered tasks

Status: Accepted
Date: 2027-01-01
Feature: 1024_issues-create-epic-body
Supersedes: - (amends 0037) | Superseded by: -

## Context
A staged feature registers only the tasks of the current stage; the other rows stay in the `## Tasks` table of `1_plan.md`. `flowy-issues create` registered those rows as bare tasks (bin/flowy-issues:136-176, 288-306), and `flowy-feature-pr` wrote `Closes #<parent>` once the registered tasks were merged (bin/flowy-feature-pr:113-119). ADR 0037 rewrites the body when all registered tasks are merged; ADR 0013 makes `state.json` the source of truth for tasks.

## Decision
We will treat a plan row as a task only once it is registered in `state.tasks`: `flowy-issues` creates no issue for any other row. While the plan has an unregistered row, the ready feature PR body has `Part of #<parent>` and `Closes` lines for the task issues only, and `pr_issues` records the task issues only.

## Alternatives considered
- A state field or command option naming the stage - needs the developer to set it; the plan already says it.
- Keep a hand edited body - the script cannot tell a hand edit from its own stale body.

## Consequences
- Good: a stage PR needs no hand edit and closes no unfinished parent.
- Bad / cost: a row dropped from the plan without being registered must be removed from the table, or the parent stays open; after such a removal (or after the remaining rows are registered and closed) on a ready partial PR, `flowy-feature-pr` must be run by hand; `release` is unchanged.
- Follow-ups: docs/config.md, flowy-feature skill, CHANGELOG.
