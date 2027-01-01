# 78. Release only a green origin/main commit and publish the GitHub Release

Status: Accepted
Date: 2027-01-01
Feature: 927_release-checks
Supersedes: - | Superseded by: -

## Context
`bin/flowy-release` (ADR 0012) tags any clean local `main`, including an unpushed commit or one whose CI is red. The GitHub Release was a manual optional step. GitHub calls in `bin/` go through `flowy_github.run_gh`.

## Decision
- We will tag only when HEAD is the tip of `main` on origin and every check run of that commit passed (`success`, `skipped`, `neutral`), with a successful `ci` run. There is no override flag.
- `flowy-release --push` also creates the GitHub Release from the CHANGELOG section. The annotated tag stays the release; the GitHub Release is a copy of its notes.
- Rerunning `--push` with the tag already on origin at HEAD only completes the missing GitHub Release.
- `flowy-release` does not run tests. The checklist runs the full inventory.

## Alternatives considered
- Run `tests/run-parallel --all` inside the script - minutes per try and needs a venv with textual and playwright.
- A separate `--github-release` flag - the step gets forgotten again.
- Require only the `ci` check - a red nightly full-suite run on the same commit would be ignored.

## Consequences
- Good: a tag always names a pushed, green commit; releases appear on GitHub without a manual step.
- Bad / cost: releasing needs `gh` and network in every mode; a red or pending check on the commit blocks until it is rerun green.
- Follow-ups: none.
