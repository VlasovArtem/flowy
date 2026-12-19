# 0030. Continue a started task in a new session, never start a second one

Status: Accepted
Date: 2026-12-19
Feature: board-start-continue
Supersedes: 0023 (in part: which task stages a start accepts, and that a restart resets the task) | Superseded by: -

## Context
The board refuses a start by stage and by an open request only, so a todo task whose coordinator has not reached its
branch step can be started again. A started task whose session is closed is either refused or restarted as new
(tui/screens/task.py, tui/headless.py, the START row of flowy-feature).

## Decision
We will treat a task as running when its recorded session or headless pid is live, and never record or spawn anything
for it. We will keep at most one open start-task request per task, enforced by flowy-state. We will start a started task
with no live session as a new coordinator session whose brief carries a continue block built from state and the task
folder, and we will reset no progress.

## Alternatives considered
- Resume the old model session (--resume) - its context may be large, expired or bound to another account.
- Reset and start again, as RETRY does - loses the link to the PR and repeats finished work.

## Consequences
- Good: one coordinator per task; finished work is kept.
- Bad / cost: a continue reads the task folder and git history again.
- Follow-ups: none.
