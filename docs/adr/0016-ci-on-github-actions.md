# 0016. Run CI on GitHub Actions, on Linux, and fail on skipped tests

Status: Accepted
Date: 2026-12-10
Feature: 166_ci-test-suite
Supersedes: - | Superseded by: -
Amended by: 0056 (the integration suite runs as four partitions on separate runners; one `ci` job is the check)

## Context
The test suite ran only when someone ran it locally (#166). The suite needs `zsh` and mikefarah `yq`;
some test classes are skipped when `yq` or `textual` is missing, and unittest reports such a run as OK.
Developers use macOS; the suite also passes on Ubuntu 24.04. The lint and syntax commands are defined in
the flowy workspace config, which is outside the repo.

## Decision
We will run one GitHub Actions job on `ubuntu-24.04` for every pull request and every push to `main`:
the test suite, shellcheck on the bash scripts and a syntax check of the python and zsh scripts. The job
uses a read-only token and no secrets, and it triggers on `pull_request`, never `pull_request_target`.
A skipped test fails the job.

## Alternatives considered
- A macOS job as well - slower, and agterm itself cannot be tested there headless; add it when a macOS-only break gets through.
- Accept skips - a missing tool would silently reduce coverage.
- Tests only - leaves lint and syntax errors to local runs.

## Consequences
- Good: every PR and `main` get the same checks.
- Bad / cost: the lint and syntax commands exist twice (workflow and workspace config); a platform-specific skip needs a change to the workflow.
- Follow-ups: making the check required is a repository setting, not part of this change.
