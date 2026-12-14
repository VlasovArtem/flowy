# 0021. Ship only a tree that every required check passed in full

Status: Accepted
Date: 2026-12-14
Feature: 177
Supersedes: - | Superseded by: -

## Context
Validation reruns only failed checks after a fix, so passes from different code are combined, and `flowy-task-step ship` checks none of them.
Validation runs before commit, so HEAD does not identify the code a check saw. `commit` stages only the plan's Files paths (ADR 0019).
`bin/flowy-run` is the single entry point of a check, on the core path and through `flowy-runner` (ADR 0002).

## Decision
We will record every gate check run by `flowy-run` as a JSON file under `<task-dir>/validate/results/`, with the git tree id of the code before and after the run.
The tree is HEAD plus tracked changes plus the untracked files of the plan's Files table, written through a temporary copy of the index.
`flowy-task-step ship` will push only when each configured `lint`, `build`, `unit`, `integration` and each applicable `generate` step has a full passing record whose two tree ids equal `HEAD^{tree}` and whose task and command match.
A generate step therefore counts only when a rerun on the final tree changes nothing.
A generate step with only `pkgs` is gated only when it has a `when` match, and its package run counts; which packages it covered is recorded, not checked.
A `lint`, `build`, `unit` or `integration` entry with only `pkgs` is always required and needs a `run` command.
There is no override flag.

## Alternatives considered
- Rerun every check inside `ship` - repeats slow suites that already passed on the same tree.
- Identify code by HEAD or a commit - validation runs before the commit.
- One command that runs all checks and writes one result - loses the parallel runners and the reuse of single passes.
- Trust the VALIDATED message of the fixer - a model's claim, not evidence.

## Consequences
- Good: combined passes from different code cannot ship; a content-identical commit reuses the pass.
- Bad / cost: one full pass after the last change; a generator whose output never stabilises blocks ship; a change made and reverted inside one run is not seen.
- Bad / cost: an untracked file outside the Files table is not part of the tree, so checks that pass only because of it can ship; `gate` and `commit` list such files. A `pkgs`-only generate step without `when` is not gated.
- Follow-ups: gate the `flowy-pr-fixer` push (#199).
