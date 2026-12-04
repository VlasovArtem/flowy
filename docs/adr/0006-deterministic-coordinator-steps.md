# 6. Deterministic coordinator steps run as scripts

Status: Proposed
Date: 2026-12-04

## Context
The coordinator is a model session, but much of what it does is mechanical: switch the branch, check that the RED run is valid, commit with the workspace's message pattern, update `state.md`/`state.json`, render the cost, open the draft PR. Each step is a model turn that re-reads the coordinator's context. The RED check today is: run `flowy-run unit`, ask `flowy-judge` (TypeSafe Jev or Claude Haiku) whether the new tests fail on assertions, and read the log when the judge says `no` or `unsure`. Test runners already say this precisely in machine-readable form: `go test -json` reports per test `pass`/`fail`/`skip` and build failures as a separate event; pytest (`--junitxml`), Jest (`--json`) and `cargo test` (`--format json`, nightly) have equivalents.

## Decision
We will move the mechanical steps into one script, `bin/flowy-task-step <step> --task-dir <dir>`, that the coordinator calls and that prints one result line:
- `red`: runs the unit check with the workspace's `commands.unit.json` (new, optional: the same command emitting machine-readable results, e.g. `go test -json {pkgs}`) and decides: build error → `RED-INVALID build`, a new test (from the plan's "Tests first") passing → `RED-INVALID passes <name>`, an old test failing → `RED-INVALID regress <name>`, else `RED-OK`. Without `json` it falls back to `flowy-judge` as today.
- `commit <kind>`: commits with `git.commit` from flowy.yaml (`test`, `impl`, `review-fixes`), filling ticket, scope and summary from the plan.
- `state <stage> [note]`: updates the task row in `state.md` and `flowy-state` together.
- `ship`: push, `gh pr create --draft` with the body from a filled form, `result.md` skeleton, cost render.
The coordinator keeps the decisions: what to send back to the implementer, `TEST-CHANGE?`, escalation, review triage.

## Alternatives considered
- Keep the judge for the RED check - costs a model call and a second check on `no`/`unsure`, for a question the runner already answers.
- Replace the coordinator with a script entirely - it still has to judge test quality, review findings and deviations.

## Consequences
- Good: fewer coordinator turns per task; the RED check cannot be fooled by a log that looks right; commits and state always follow the config.
- Bad / cost: one more script to maintain; the JSON parsers are per runner (start with Go, the stack flowy runs on).
- Follow-ups: `commands.unit.json` in docs/config.md; 0003 discovery should propose it.
