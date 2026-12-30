# 0063. Narrow fix-round rechecks to touched and failed test files and run the full suite at the gate

Status: Accepted
Date: 2026-12-29
Feature: 677_tick-touched-tests-fix-rounds
Supersedes: - | Superseded by: -

## Context
After every fix the tick flow reruns the failed check in full (`bin/flowy_flow.py:551`, `targeted=True` is not used by `bin/flowy-tick-step` `check()`), and the gate (ADR 0021) then needs a full pass on the tree. A full unit run takes ~3.5 min alone, over 7 min with two tasks (#677). `bin/flowy-run` already runs a `pkgs` command with packages and records scope `narrowed`, which `flowy_evidence.step_reason` never accepts for the gate.

## Decision
We will make a `check` action with `targeted` run the check with packages when the check's command has a `pkgs` form: the test modules changed in the task (vs the merge base), the modules `test_*` whose name contains the stem of a changed source file, and the modules that failed in earlier runs of this check in the task, kept in `validate/failed-<check>.json` in the task folder (union, cleared on a full pass; modules whose file is gone are dropped). When no module is found, or the command has no `pkgs` form, the full command runs. We will make the `gate` step run each required check whose only record is `narrowed run only` in full, before it reports GATE-OK; a failure there is a failed check (fix round, ADR 0047 counting). The flow (`decide`) is unchanged; `ship` keeps ADR 0021: only a full pass on the shipped tree counts.

## Alternatives considered
- Add `--scope touched` to the flow - the scope is already recorded by `flowy-run`; no new concept needed.
- Store failed files in the flow state - adds a schema field and a flow change; the task folder is enough and not shared.
- Skip the full run when CI will run it - the gate must prove the tree before the PR (#657 task 1 found a failure in an unlisted file).

## Consequences
- Good: a fix round costs the touched files, one full run per check happens on the final code.
- Bad / cost: a fix that breaks an untouched file is found at the gate, one round later.
- Follow-ups: `docs/config.md` describes the `pkgs` form's use by fix rounds.
