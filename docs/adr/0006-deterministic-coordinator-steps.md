# 6. Deterministic coordinator steps run as scripts

Status: Accepted
Date: 2026-12-04
Supersedes: - | Superseded by: 0032 (in part: the rejection of a scripted coordinator)

## Context
The coordinator is a model session, but much of what it does is mechanical: switch the branch, check that the RED run is valid, commit with the workspace's message pattern, update `state.md`/`state.json`, render the cost, open the draft PR. Each step is a model turn that re-reads the coordinator's context. The RED check today is: run `flowy-run unit`, ask `flowy-judge` (TypeSafe Jev or Claude Haiku) whether the new tests fail on assertions, and read the log when the judge says `no` or `unsure`. Test runners already say this precisely in machine-readable form: `go test -json` reports per test `pass`/`fail`/`skip` and build failures as a separate event; pytest (`--junitxml`), Jest (`--json`) and `cargo test` (`--format json`, nightly) have equivalents.

## Decision
We moved the mechanical steps into one script, `bin/flowy-task-step <step> --task-dir <dir>`, that the coordinator calls and that prints one result line:
- `red`: runs the check's `commands.unit.json` (or `commands.integration.json` with `--kind integration`; optional, the same command emitting `go test -json`-shaped events: one JSON object per line with `Action`, `Package`, `Test`, `Output` and, for a failure, an optional `FailureKind` of `assert` or `error`) and judges the new tests named in the plan's "Tests first" table with one parser (`bin/flowy_red.py`), not one per runner: a runner only has to emit the events. It prints one line and exits with it: `RED-OK` (exit 0), `RED-INVALID <build|error|regress|passes|missing> [name]` (exit 1: a build or setup error, a new test that errors instead of failing on an assertion, an existing test that fails, a new test that passes, a new test that never ran) or `RED-UNJUDGED <reason>` (exit 3: no `json` command, no new tests, no packages, unreadable output, a failing exit without a failing test). It writes no state and no check result; its log is in `<task-dir>/validate/logs/`. The coordinator sends a `RED-INVALID` reason to the implementer as `FIX-TESTS`; on `RED-UNJUDGED` it falls back to `flowy-run` and `flowy-judge` as before. Stubs must return errors: a package aborted by a panic cannot be judged test by test.
- Runners: `go test -json` for Go; `bin/flowy-unittest-json` for Python `unittest`, which prints the same events with a `FailureKind` (`assert` for an assertion or `NotImplementedError`, `error` for any other exception or a failure in a setup). Other runners (Jest, pytest) can emit the same events later.
- `commit`: commits only the paths in the plan's Files table with `git.commit` from flowy.yaml, delivered by ADR 0019.
- `state` and `ship`: the stage update, and push plus `gh pr create --draft`, delivered by ADR 0013 (state.json is the source of truth).
The coordinator keeps the decisions: what to send back to the implementer, `TEST-CHANGE?`, escalation, review triage. `result.md` and PR body scripting are not part of this decision.

## Alternatives considered
- Keep the judge for the RED check - costs a model call and a second check on `no`/`unsure`, for a question the runner already answers.
- Replace the coordinator with a script entirely - it still has to judge test quality, review findings and deviations.

## Consequences
- Good: fewer coordinator turns per task; the RED check cannot be fooled by a log that looks right; commits and state always follow the config.
- Bad / cost: one more script to maintain; a runner without a JSON mode needs a small emitter (as `flowy-unittest-json`); until `json` is set, `red` returns `RED-UNJUDGED` and the judge path stays.
- Follow-ups: 0003 discovery should propose `json` for more stacks (`flowy workspace add` proposes it for Go); emitters for Jest and pytest; scripting `result.md` and the PR body.
