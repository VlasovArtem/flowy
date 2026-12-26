# 0053. Judge red rows in the run that executes them, and stop on any repeated red reason

Status: Accepted
Date: 2026-12-26
Feature: 657_cheaper-feature-runs
Supersedes: - (extends 0039, 0050; amends 0032 for the coordinator's red call) | Superseded by: -

## Context
`cmd_red` plans only the rows of the requested kind (`bin/flowy-task-step:809-860`, `bin/flowy_red.py:36-46`). In a workspace with no integration command, an integration row in the same module as a unit row runs in the unit run and its expected failure is reported as `regress`: 26 of 52 invalid RED runs, 23 in one task. When the rows are in another module, RED is `unjudged`. Replaying with both kinds planned turns 19 of 23 failed logs into `RED-OK`. ADR 0039 and 0050 stop only on repeated `missing` and `passes` (`bin/flowy_flow.py:327-341`).

## Decision
We will judge red in one adopting run per attempt and stop on any repeat.
1. **Adopting run.** The run of the one kind with a `json` command (the `unit` run when several kinds have one) gets the union of the packages of its own rows and of the rows of every kind without a `json` command, and judges all of them. A kind whose rows were adopted is not run on its own. Kinds that have their own `json` command keep their own rows.
2. **Unjudged rows.** An adopted row the run does not report is `unjudged`, never `missing`. Red is `red-unjudged`, naming the kind and the rows, when only such rows are left or no kind has a `json` command.
3. **Signature.** Each red-invalid result carries a signature: the sorted set of (kind, test name, reason) for test reasons and `error`, or the build output without paths, times and numbers for `build`. A `build` failure of the adopting run gives every row that reason.
4. **Stop.** The flow stops `blocked` when a red-invalid has the same signature as the previous red-invalid of the same attempt, and at the second decider `invalid` answer for the same unjudged rows in the attempt (the rewritten tests are judged once). A resume and a new attempt start with no stored signature.
5. `red` without `--kind` applies the rule in one call; `red --kind <k>` for an adopted kind prints `RED-ADOPTED <kind>` and exits 0. The model-engine coordinator (`skills/flowy-task/coordinator.md`) makes one call without `--kind`. `flowy-analyze` warns on rows no run can judge.

## Alternatives considered
- Require an integration command in every workspace - breaks existing workspaces (AC-34).
- Stop after N red runs whatever the reason - stops valid progress.

## Consequences
- Good: no RED reason starts a third identical `tests` session.
- Bad / cost: the signature must ignore volatile text (paths, times); a too-strict signature lets a loop run one round longer.
- Follow-ups: docs/runtime.md known limit 2 updated.
