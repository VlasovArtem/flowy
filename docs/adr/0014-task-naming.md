# 0014. Derive task identifiers, sub-issue titles, and branch names from one task summary

Status: Accepted
Date: 2026-12-09
Feature: github-issue-links
Supersedes: - | Superseded by: -

## Context
A Flowy feature splits into tasks that appear across `1_plan.md`, `tasks/<n>/0_plan.md`, `state.json`, the TUI board (`tui/board.py`), git branches (`git.branch`), GitHub sub-issues (`bin/flowy-issues`), commit messages (`bin/flowy-commit-msg`), and pull requests (`bin/flowy-task-step ship`). Without a single naming rule, each surface invents its own title or prefix, making it hard to correlate a board row, a branch, a sub-issue, and a PR.

## Decision
We will give each task one canonical name (`summary`) and derive every other identifier from it:
- **Summary**: the task `title` in `tasks/<n>/0_plan.md` frontmatter and `state.json`. Imperative, lowercase start, at most 70 characters, with no feature key and no task number inside it.
- **Task id**: `<feature>#<n>`, where `<feature>` is the feature folder name and `<n>` is the task number in `1_plan.md`.
- **Sub-issue title**: `[<feature>#<n>] <summary>`.
- **Branch**: `feature/<feature>/<n>-<slug>`, where `<slug>` is a kebab-case shortening of the summary (at most 4 words); this follows `git.branch` (`feature/{ticket}/{slug}`) with `{ticket}` = `<feature>` and the task number prefixed to the slug.
- **PR title and commit subject**: unchanged (`<type>(<scope>): <KEY> | <summary>` via `bin/flowy-commit-msg`), using the same `<summary>` and `<KEY>` (ticket key or feature folder name).
- **PR body**: `Closes #<sub-issue>` for the task's sub-issue and `Part of #<parent>` for the feature's parent issue when linked in `state.json`.

`bin/flowy-issues` reads the summary from `tasks/<n>/0_plan.md` frontmatter `title` (falling back to `1_plan.md` `## Tasks`) and does not retype or paraphrase it.

## Alternatives considered
- Free-form sub-issue titles per skill prompt — drifts from board rows and branches across tasks.
- Putting the GitHub issue number in the branch name — issue numbers may not exist when task plans are written.

## Consequences
- Good: board row, sub-issue, branch, and PR match mechanically and are easy to scan.
- Bad / cost: task titles must stay short (<= 70 chars) and omit redundant feature/task prefixes.
- Follow-ups: `docs/adr/0014-task-naming.md` ships with Task 4 (`Status: Accepted`); future `flowy-analyze` checks can enforce the length/prefix rule.
