# Measurements

Model-free before/after comparison of task sets (#657 Part 7). No model call is made anywhere on this path.

## Run

```
bin/flowy-stats --ws-dir <workspace> --compare <A> <B> [--save FILE] [--json]
bin/flowy-stats --ws-dir <workspace> --compare - <B> --baseline FILE   # set A from a saved file
```

`-` as B means no set. The saved baseline `baseline-2026-12-26.json` was made with:

```
bin/flowy-stats --ws-dir <workspace> --compare 606_task-page-enhancements,614_flaky-board-config-test,621_red-refactor-tasks,631_test-suite-speed-guardrails - --save docs/measurements/baseline-2026-12-26.json
```

It holds `version` (flowy VERSION), `created`, `sets`, `tasks` (one row per task of set A), `metrics`, `groups`, `unpriced`
and `pr_sizes` (the diff sizes read from GitHub, reused on a rerun so gh is not asked twice).

## Set selectors

Comma-separated items: a feature name (all its tasks, closed ones skipped), `feature#n` (one task) or
`YYYY-MM-DD..YYYY-MM-DD` (tasks whose `created` date is in the range, inclusive). An unknown feature is an error.

## Metric sources

| Metric | Source |
|---|---|
| cost per task (median, mean), tokens | `tasks/<n>/cost/*.json`: `usd`, and the sum of `input, output, cache_read, cache_write_5m, cache_write_1h` over `models` |
| orchestrator share (planning, run) | feature-level snapshots with `step` orchestrator only; planning = the requests of the session transcript and its subagent transcripts before the first event of `events.jsonl` (both stamps normalised to UTC; events are local time unless they carry an offset), run = the rest; only the requests the snapshot recorded count (after its bind line, up to its `updated` time), priced with the snapshot recorder's scan and price, and the share is applied as a fraction of the snapshot cost (without a transcript or events: planning = `updated` before the first event); share of the whole feature's cost (feature-level plus all its tasks, whichever tasks are selected) |
| invalid RED runs | `red-invalid` events out of `red-invalid` + `red-ok` + `red-unjudged` |
| cost of RED retries | `usd` of the `tests` sessions of a task after its first |
| companion startup size | `startup.tokens` of a snapshot, else the first request (input plus cache writes) of the transcript `~/.claude/projects/*/<session_id>.jsonl`; `startup_sessions` says how many sessions had a value |
| decider cost per task | snapshots of step `decider` |
| CI failures, failed unit checks | `ci-failed` events; `checks-failed` events with `unit` in `data.failed` |
| accepted critical and major findings | `findings.jsonl` rows with `status` accepted and `severity` critical or major, every stage but `analyze`; by `task`, plus the taskless ones (plan reviews) once per feature when all its open tasks are in the set |
| bugs after merge | GitHub issues labelled `bug` whose title or body names the task PR as `#<pr>` or by its PR URL |
| developer questions per task | `question` events / tasks |
| overruled small-model answers | no source yet: always `n/a` |

A metric with no source or an unreadable source prints `n/a` (JSON `null`), never 0. A model without a price in a cost
snapshot is listed as `unpriced: <model>` and left out of the dollar totals.

## Groups

Tasks are grouped by review level (`review:` of `tasks/<n>/0_plan.md`, else `unknown`) and diff-size band: changed lines
(additions plus deletions of the task PR, `gh pr view --json additions,deletions`) under 100, 100-400, over 400, or
`unknown` when the size cannot be read (no PR, gh failure, `FLOWY_COMPARE_OFFLINE=1`). Tasks can also be grouped by
`flowy_version` (`--group-by review,band,flowy_version`) (`tasks.<n>.flowy_version`, `unknown` for tasks before it was recorded). Each group shows its task count
per side; a group with fewer than 5 tasks on a side that has tasks is flagged `(too small)`.

`FLOWY_COMPARE_OFFLINE=1` makes no gh call: sizes are `unknown` and bugs `n/a`.

A task with no cost snapshots, or a feature with no `events.jsonl` or `findings.jsonl`, has `n/a` for those metrics (left out of medians, means and sums), not zero.

## Reviewer roles (#770)

The reviewer role was split into `plan_reviewer`, `code_reviewer` and `verifier`. The baseline
`baseline-2026-12-30-reviewer-roles.json` holds the tasks of four features finished before the split. It was made with:

```
bin/flowy-stats --ws-dir <workspace> --compare 565_planner-orchestrator-split,752_design-track,813_visual-tile-score,848_tick-ci-setting - --save docs/measurements/baseline-2026-12-30-reviewer-roles.json
```

After the split, plan and run at least 3 features, then compare:

```
bin/flowy-stats --ws-dir <workspace> --compare - <feature>,<feature>,<feature> --baseline docs/measurements/baseline-2026-12-30-reviewer-roles.json
```

Read `cost_usd` (cost per task) and `accepted_critical_major` (accepted critical/major findings). The cost per role is in each
feature's `cost.md` under "By role" (`code_reviewer`, `reviewer_heavy`, `verifier`). The after run is still to be done: it needs real
features and does not block the merge.

## Milestone 2 close (#949)

The report is `949-milestone-2-check.md`. Set A of `baseline-2027-01-01-milestone-2.json` holds the tasks of the
21 milestone 2 features; use it as `--baseline` at the next close. `test-times-2027-01-01.json` holds the seconds per
test file of one nightly `all-tests` job.

To save the nightly times as such a file, download the job log and convert it (no test runs):

```
gh api repos/{owner}/{repo}/actions/jobs/<id>/logs --allow-escape-sequences > job.log
python3 tests/run-parallel --from-log job.log --json FILE
```

`python3 tests/run-parallel <selection> --json FILE` writes the same shape for a local run.

## Test stability

```
python3 bin/flowy-flaky [--since YYYY-MM-DD]
```

Reads the runs of `ci.yml` created since the date (default: 30 days ago) and lists each test that failed in attempt 1 of a run
and passed in a later attempt of the same job: id, number of runs, links of the runs. A module that timed out or crashed is listed
by module name; one that only went over budget as `<module> (over budget)`. It only reads from GitHub and calls no model.

Exit codes: 0 = everything read, nothing found (prints `ok (<n> runs read)`); 1 = flaky tests found; 3 = nothing found, but
something could not be read; 2 = usage error.

`unknown: <run link or source>: <reason>` means that source could not be read (gh error, expired log, a run list cut off at the
API limit, a test run without a `summary:` line, a test id that is not printable). Such a run is neither cleared nor listed, so
`ok` is never printed while anything is unknown.
