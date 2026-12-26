# 0025. Write tests that run fast, alone and in parallel

Status: Accepted
Date: 2026-12-16
Feature: 220
Supersedes: - | Superseded by: -
Amended by: 0056 (separate CI jobs for integration partitions)

## Context
The suite (about 1000 stdlib unittest tests) took about 590 s serially and 340-415 s in CI under a 15-minute
job timeout (#220). No single test was slow. The time came from habits: an expensive git fixture rebuilt by
calling `setUp()` inside subTest loops (`tests/test_flowy_task_step.py`, `tests/test_flowy_task_commit.py`), one
Textual app per test with a full settle after every key, and serial execution. One test relied on a 0.5 s
timeout and failed under load. ADR 0016 requires that a skipped test fails CI.

## Decision
We will run test files in parallel, one `unittest` process per file, with `tests/run-parallel`, in the single CI
job of ADR 0016. The runner fails when any file fails, errors, times out or reports a skip. It warns, without
failing, when a file takes longer than its time budget (default 60 s).

Every test file follows these rules:
1. Build expensive fixtures (git repos, workspaces, feature folders) once per class in `setUpClass` and give each
   test or subTest case its own copy (a `fresh()` method that copies the template and points its absolute paths at
   the copy; `setUp` calls it). Never call `setUp()` in a loop.
2. Pass alone and alongside other files: temp dirs only, `HOME` and `PATH` set per test, no fixed shared paths.
3. Never rely on a timeout below 1 s expiring.
4. Never use a fixed sleep to synchronise; poll for a condition with a bounded wait.
5. Textual tests: one settle after a batch of input, `yq` and workspace loading mocked, and a pilot only for key
   bindings and screen flow. Pure model and formatting functions get plain unit tests.
6. New or changed test files stay within the per-file time budget, 60 s wall-clock by default, that
   `tests/run-parallel` warns about.
7. Test new decision branches directly as unit tests with small state fixtures and mocks at stable external
   boundaries (process, session, command, Git or GitHub adapters). An integration test must name the real
   interaction it covers; keep representative boundary checks and mock decision-only combinations.

## Alternatives considered
- pytest with xdist - a third-party dependency for a stdlib-only suite.
- Separate CI shard jobs - each repeats the apt and venv install.
- A hard time budget per file - existing slow files would fail CI today.

## Consequences
- Good: CI time halves; a slow or order-dependent test shows up as a warning or a failure for one file, with that file's log tail
  printed in the CI job log.
- Bad / cost: one Python start-up per file; a file that is not safe to run in parallel fails nondeterministically
  until it follows rule 2.
- Follow-ups: bring `test_flowy_ship_gate`, `test_flowy_state_close`, `test_flowy_state_sync` and
  `test_flowy_resume` within budget when they are next touched.
