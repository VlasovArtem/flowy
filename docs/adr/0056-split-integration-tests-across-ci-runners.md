# 0056. Run the integration suite as four partitions on separate CI runners

Status: Accepted
Date: 2026-12-26
Feature: 681
Amends: 0016 (one job becomes a unit and lint job, four integration jobs and one aggregate check), 0025 (separate CI shard jobs are no longer rejected) | Supersedes: - | Superseded by: -

## Context
ADR 0025 kept CI in one job and rejected "separate CI shard jobs - each repeats the apt and venv install". Since
then the suite grew: `tests/run-parallel --suite integration` takes about 500 s of an 8-9 minute job on one
runner, about 3,900 s of summed module time on 8 jobs (#711). Moving decisions into unit tests (#712, #713)
cut the summed time to about 3,100 s on a developer machine, but the step stayed near 500 s in CI. Each runner repeats the install, but the installs run in parallel and the integration step is the longest part of the job.

## Decision
We will split the integration suite over four runners in one workflow and keep one check that decides the result.
1. `tests/run-parallel --partition I/N` runs partition I of N of the processes (files, or shards of a sharded file)
   that the selected suite starts. The split is greedy: heaviest process first onto the lightest partition, using
   the per-file seconds in `COSTS` divided by the file's shard count, and `DEFAULT_COST` for any file not listed.
   It depends only on the set of processes, so every runner computes the same split and each process, a new
   unweighted file included, runs in exactly one partition (`tests/test_runner_selection.py`).
2. `ci.yml` job `test` runs unit tests, lint and the syntax check once. Job `integration` is a matrix of
   partitions 1-4 with `fail-fast: false`, each running `--suite integration --partition I/4`. Job `ci`
   needs both, runs always, and fails unless every result is `success`; it is the one check to require.
3. Time budgets (ADR 0052), the skip rule (ADR 0016) and the unit boundary guard apply to every partition as
   before. No test is excluded and no budget is raised.
4. ADR 0025 still holds for how tests are written and for running files in parallel on one runner; only its
   rejection of separate CI jobs is replaced by this decision. `COSTS` is a balance hint, not a limit: a stale
   entry makes the split uneven but never drops a test.

## Alternatives considered
- Keep one job and cut tests further - done in #712 and #713, did not shorten the CI step.
- pytest-xdist or a duration-file plugin - third-party dependency (as in ADR 0025).
- Partition by file count - the heaviest files take 100-300 s each, so counts say little about time.
- A bigger runner - paid, and the step did not get faster when other modules got cheaper (cause unknown).

## Consequences
- Good: the integration wall time is about a quarter of the summed time plus the install, and one partition
  failing names its own log.
- Bad / cost: four installs per run (more runner minutes); `COSTS` needs a refresh now and then; a required-check
  setting must name `ci` instead of `test`.
- Follow-ups: refresh `COSTS` when a file changes cost a lot.

## Amendment (2027-01-01, browser job)

The real-browser files (`BROWSER_FILES` in `tests/run-parallel`) run in a `browser` job of their own, which is the only PR job that installs Chromium. The partitions pass `--without-browser`, and `ci` needs the `browser` job too. Installing the browser in every partition downloaded the same packages four times, and a slow Ubuntu mirror made the step take up to 7 minutes. Without `--without-browser`, `--suite integration` still runs these files.
