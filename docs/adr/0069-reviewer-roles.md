# 0069. Split the reviewer role into plan reviewer, code reviewer and verifier

Status: Accepted
Date: 2026-12-30
Feature: 770_split-reviewer-role
Supersedes: - (amends 0008: the verifier is a role of its own, not `reviewer` in a verify mode) | Superseded by: -

## Context
`agents/reviewer.md` covers four modes (spec, tasks, code, verify), so every review loads all four rule sets. `agents.reviewer` sets the model of code review and of the verifier together (bin/flowy_tick_spec.py `_role`), and never that of the plan reviewers, which are subagents of the planning session. Only verify mode writes a file. Workspaces and `~/.config/flowy/agents.json` set `reviewer` and `reviewer_heavy`. ADR 0068 reads each roles layer on its own before the merge.

## Decision
We will use three roles, each with its own agent file: `plan_reviewer` (`agents/plan-reviewer.md`: specs, plan and task plans), `code_reviewer` (`agents/code-reviewer.md`: a task's diff) and `verifier` (`agents/verifier.md`: merged findings; the only one with `Write`, for its output file). `reviewer` is a read alias: in each layer it fills that layer's missing `code_reviewer` and `verifier` before the merge, and never `plan_reviewer`. After the merge an unset `verifier` takes `code_reviewer`, and `agents.reviewer` resolves to `code_reviewer`. `sessions.budget_usd.reviewer` is the fallback cap of both roles within the same file. `reviewer_heavy` stays the role of heavy code reviews and the security lens. Setup saves the new keys; no file is rewritten on read. The tick action name `reviewer`, finding ids and the permission profile `reviewer` keep their names.

## Alternatives considered
- One agent file with modes - every review pays for the rules of the others, and tools and models stay shared.
- `reviewer` also fills `plan_reviewer` - would change the plan reviewers' model in existing workspaces.
- Rename `reviewer_heavy` to a heavy variant per role - breaks existing settings for no gain.

## Consequences
- Good: smaller prompts, a model and a cap per role, separate cost rows, no exception to "never edits" outside the verifier.
- Bad / cost: the finding format is repeated in two files; `flowy init` must run once to link the new agents.
- Follow-ups: #161 (role models of headless subagents), #162 (cost rows of subagents), the before/after comparison in docs/measurements.
