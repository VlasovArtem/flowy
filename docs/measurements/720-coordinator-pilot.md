# #720 coordinator pilot: feature 921 on `engine: coordinator`

First feature run on the opt-in coordinator engine (#731). Numbers come from the feature's cost report, its state and the orchestrator's pilot notes. Where a number was not recorded it says `not measured` and why; nothing is estimated.

## What ran

| Item | Value |
|---|---|
| Feature | 921_missing-reviewer-fallback, 4 tasks (tasks 1 and 2 in parallel, then 3, then 4) |
| Engine | `coordinator` (set in the feature's state) |
| Date | 2026-12-31 (start about 15:45, local) |
| Task PRs | [#941](https://github.com/VlasovArtem/flowy/pull/941) (task 1), [#942](https://github.com/VlasovArtem/flowy/pull/942) (task 2), [#944](https://github.com/VlasovArtem/flowy/pull/944) (task 3), task 4 pending at the snapshot (this report); draft epic PR [#943](https://github.com/VlasovArtem/flowy/pull/943) |
| Cost | 13.76 USD at the time of writing (tasks 4.77 + orchestrator 8.99), 27 sessions, cache hit 95% |

Task 4 and the final sync were not finished when the cost figure was taken, so the total is a lower bound.

## Manual steps

The pilot notes have no separate table; the steps below are the ones they record in the gap list.

| # | When | What | Why | Scope of #569 |
|---|---|---|---|---|
| 1 | 2026-12-31 | Created and pushed `epic/921_missing-reviewer-fallback` from `origin/main` | the engine did not create the epic branch | branch creation |
| 2 | 2026-12-31 | `flowy-state $F stage in-progress` | starts the coordinator | start of the run |
| 3 | 16:01 | Fixed the "Tests first" names in all task plans (missing `tests.` prefix) and ran `flowy-state $F request retry` for tasks 1 and 2 | red stop needs open since 15:56 | stop handling |
| 4 | about 16:2x | `gh pr ready` and `gh pr merge --squash` for #941 and #942; `flowy-state sync`; removed the worktrees and branches of tasks 1 and 2 | task PRs into the epic | merge and cleanup |
| 5 | about 16:28 (30 s after the kill at 16:27:57) | `flowy coordinate` restart after the kill | no auto-respawn | restart |
| 6 | 2026-12-31 | Hand check of the cost against the 35 USD budget | `init --budget` is refused on a coordinator feature | budget |

## Orchestrator model turns

Counted after `stage in-progress`. Planning turns (specs, plan, approval, task files) are the same on every engine and are not counted.

| # | When | Trigger | What was done |
|---|---|---|---|
| 1 | 16:01 | leader message (not the board) | open stop needs for tasks 1 and 2; fixed the plans, retried both tasks |
| 2 | 16:2x | watcher notice: task 1 PR green | merged #941 and #942, synced, cleaned up |
| 3 | 16:5x | watcher notice: `stop-4-a1` "review limit" (task 4 reviewers) | fixed the source data (kill test row, numbers), requested a retry of task 4 |

Count recorded in the notes: 3. Turns after the notes end are `not measured`.

## Kill tests

| During | Pid | Action id | Recovered |
|---|---|---|---|
| agent run (task 3 `tests`, implementer running), 16:27:57 | 62506 (kill -9) | t3-a1-e88ba728f390e72a.0 | yes, by hand: a manual `flowy coordinate` restart (new lock holder 36673, 30 s later); the same action id stayed pending and went on, step unchanged, no second launch, no retry |
| check (task 4, attempt 1; lint/build passed, unit and integration open), 16:48:11 | 7382 (kill -9) | t4-a1-2c14d1d1485939c3.2 (unit), .3 (integration) | yes, by hand: a manual `flowy coordinate` restart (new lock holder 15098); both action ids stayed pending, one action dir each (launch count 1, no second launch), each finished once (unit PASS 11 s, integration PASS 206 s), no retry; the task went on to commit, review and gate |

Both kills meet the recovery rule, each only with a manual restart; the engine does not respawn itself.

## Failed or blocked tasks

- Tasks 1 and 2 were blocked at red about 15:56 (planned test names lacked the `tests.` package prefix; a planning error). The orchestrator noticed only at 16:01 after a leader message, fixed the plans and retried both; both flows then went on. Time blocked: about 5 min.
- Failed checks: task 1 had one `checks-failed` event (integration), fixed; tasks 2 and 3 had none. Task 3 raised one question event, answered by the coordinator flow.
- CI integration runs passed on each PR (1/4 to 4/4 SUCCESS).
- No other failed or blocked task was recorded.

## Comparison with 878_routing-rules-decision-log (tick)

| Measure | 878 (tick) | 921 (coordinator) |
|---|---|---|
| Tasks | 2 | 4 |
| Cost | 10.60 USD (tasks 6.93 + orchestrator 3.68) | 13.76 USD so far (tasks 4.77 + orchestrator 8.99) |
| Sessions | 24 | 27 |
| Unit check time per run | about 10 s | 11 s (task 4, attempt 1; tasks 1-3 `not measured`, results carry no timings) |
| Integration check time per full run | 188-196 s | 206 s (task 4, attempt 1; tasks 1-3 `not measured`) |
| Integration test rows planned | 3 (task 1: 1, task 2: 2) | 6 (tasks 1-3: 2+2+2; task 4 has none, documents only) |
| Failed checks | 4 (task 1, integration), 0 (task 2) | 1 (task 1: 1, task 2: 0, task 3: 0), snapshot of tasks 1-3 |
| Task attempts | 5 | 5 at the snapshot (task 1: 2, task 2: 2, task 3: 1); task 4 pending |
| Red stops (kept apart from failed checks) | not recorded | 2 red-invalid each in tasks 1 and 2 (tests prefix error) |

921 counts are the snapshot after task 3 merged (about 16:50, same cutoff as the cost). Unit and integration times come from the task 4 check run (docs only) after the check kill; earlier tasks have no timings. The two features differ in size, so the cost columns are not a like-for-like comparison.

## Known gaps

- Final sync, cost report, folder commit and template offer are not done by the engine.
- `add-task` and `revise-plan` requests are not handled on a coordinator feature.
- `flowy-state <F> init --budget N` is refused ("the state of a coordinator feature changes only through its coordinator"); feature planning step 3.5 needs it, so `budget_usd` stays null and the cost is checked by hand.
- A `blocked` stop raises a need (`stop-<n>-a<k>`) but `flowy-state wait --any` lists only answers and requests, so the orchestrator was not woken; delay about 5 min.
- Plan analyze did not catch the missing `tests.` prefix; the error appeared at red time.
- The coordinator does not fill "Validation" and "Review" in `result.md` (task 1 shows "no check results recorded" and "0 findings" although CI ran).
- No auto-respawn after a coordinator kill.
- `flowy ws engine` prints `tick` for the workspace; the feature keeps `engine: coordinator` from its state.
- The epic branch is not created by the engine.
- The pilot report is itself a task of the pilot, so its numbers race the pilot; run the kill tests before the report task starts.

## After the pilot (720_coordinator-pilot-gaps)

Closed:

| Gap | Closed by |
|---|---|
| No restart after a coordinator kill | `wake` from `flowy-exec`, `wait --any`, the board sync pass and writing commands (ADR 0079) |
| The orchestrator was not woken, and nobody notified, on a stopped task | `wait --any` returns the `stop` item once per raise and `notify` sends a desktop notification (ADR 0079) |
| `init --budget` refused; cost never checked | `init --budget` sets `budget_usd`; the coordinator keeps `coordinator.cost` and stops automatic starts above 1.5 x the budget |
| `result.md` without Validation and Review | both sections are filled from the recorded checks and the review |
| Analyze missed a test name without its package | `flowy-analyze` fails it and names the full id |

Left:

| Gap | Owner |
|---|---|
| Epic branch creation, PR merges, worktree cleanup, final sync, cost report, feature folder commit, template offer | #569 |
| Coordinator as the default engine, removal of tick | #771 |
| Test leaks and flaky tests | #990, #976 |
| A supervisor that restarts a coordinator when no starter runs | #935 |
| The budget total leaves out headless coordinator agents until `flowy-cost` syncs their snapshots | #720 |

Not gaps: `flowy ws engine` prints the workspace value (the feature keeps its own engine), and `add-task` and `revise-plan` are recorded on purpose and handled by the orchestrator.

The verdict stays `fix` until a later real run on the engine. That run is recorded in [#771 run](#771-run-stage-a-on-the-coordinator).

## Verdict

`fix`

The coordinator ran the feature through implementation, red, CI and merge without a model turn per step, and recovered a killed agent run and a killed check. It is not ready for default use: it needs a manual restart, it does not wake the orchestrator on stop needs, `init --budget` is refused, and unit and integration times were collected only for task 4. Both kill tests recovered with the same action id finished once, so the engine itself is sound.

## #771 run (stage A on the coordinator)

### What ran

| Item | Value |
|---|---|
| Feature | `771_coordinator-default`, engine `coordinator` |
| Date | 2027-01-01 (kill -9 at 19:37:12) |
| Stage A | tasks 1-3: PRs #1016 (task 1), #1014 (task 2), #1017 (task 3), all merged; epic PR merged by hand after merging `main` into it |
| Stage B | epic recreated from `main` 7dce2e3; task 4 PR #1018 (merged), task 5 (this record) |
| Coordinator commit | `~/git/flowy` at 7dce2e3 |

Cost and times: `not measured` (not collected for this run).

### Exercises

| Exercise | Ran | Result | Evidence |
|---|---|---|---|
| `kill -9` | ran | A new coordinator ran within 20 s by wake, no manual restart, and the kill was recovered; task 5 then blocked with "invalid event data" because a later decider result had `answer` nested under `plan` (#1023), not because of the kill | killed pid 51961 at 19:37:12 while task 5 was at step decider; pid 60577 at 19:38:36 |
| `wait --any` | ran | passed in delivery and retry; the stop came by killing the coordinator, not an agent | `stop-5-a1` returned by `wait --any`, notification sent, `request retry {"task": 5}` continued the task |
| `PR fix round` | ran | passed after two correct refusals (no `pr/comments.json`, then no open items) | task 4, PR #1018: one inline review comment, `flowy-pr-comments 1018`, request accepted, round 1 fixed it, CI green |
| `cleanup` | ran | passed by the automatic pass; manual `cleanup --expect` not exercised (refused in an agent session by design) | worktrees and branches of tasks 1-3 gone, `tasks/2/.run/cleanup.log` shows `close-session: done`, `cleanup --dry-run` says `gone` |

### Manual steps

| # | When | What | Why |
|---|---|---|---|
| 1 | Stage A, task 1 | answered the scope question for a `Files` row (`bin/flowy-state` send_input) | scope question; does not count (defect of the task's own plan) |
| 2 | Stage A, task 1 | added two `Files` rows to `tasks/1/0_plan.md`, `request retry` | COMMIT-BLOCKED outside Files; does not count (defect of the task's own plan) |
| 3 | Stage A, task 1 | merged the epic into the task branch, pushed, `done stop-1-a2`, `request retry` | PR #1016 conflicted with the epic; does not count (merge conflict); gap #1020 |
| 4 | Stage A | merged `main` into the epic branch, reset the epic PR body to `Part of #771` | epic PR conflicted with `main` (CHANGELOG, 0.19.0); does not count (merge conflict); body rewrite is #1024 |
| 5 | Stage A | removed tasks 4-8 from `state.json` by hand | `flowy-issues create` registered them (#1024); hand repair of state |
| 6 | Stage B, task 4 | `flowy-pr-comments 1018` before the round request | the round needs a complete `pr/comments.json` |
| 7 | Stage B, task 5 | `request retry` after the kill | task blocked "invalid event data": a later decider result with `answer` nested under `plan` (#1023), not the kill |

### Failed or blocked tasks

| Task | Stop | Cause |
|---|---|---|
| 1 | question need, then COMMIT-BLOCKED | missing `Files` rows |
| 1 | `stop-1-a2` (developer required) | PR conflicted with the epic, no CI ran (#1020) |
| 5 | `stop-5-a1` "invalid event data" | a later, malformed decider result (`answer` nested under `plan`, #1023), after the kill -9 of the coordinator; the kill itself was recovered |

### Open gaps

| Gap | Issue |
|---|---|
| A task PR that conflicts with its base blocks with "developer required"; no rebase or merge step | #1020 |
| `done` events stay `new` after merge; `event-done` is refused on a coordinator feature | #1021 |
| "feature-pr: a previous helper still runs, skipped" repeats with no helper running | #1022 |
| a malformed decider result (block after the kill, not from the kill) blocked the task with "invalid event data" | #1023 |
| `flowy-issues create` registers plan rows; `flowy-feature-pr` resets the epic PR body to `Closes` | #1024 |
| Rename of `flowy_tick_spec`, `flowy_tick_report`, `flowy-tick-step`, `flowy-action` names and the `tick.*` keys (D6) | #1025 |

### Verdict

`fix`

The rule: `go` when all four exercises ran and passed and no other step needed a manual coordinator restart or a hand repair of state; merge conflicts and defects of a task's own code or plan do not count; anything else is `fix`. All four exercises ran, but `kill -9` did not pass: the task blocked afterwards, from a later, malformed decider result (#1023) and not from the kill, and needed `request retry`. Tasks 6-8 are not registered; #771 stays open. The rerun after #1020-#1024 were fixed is in the section `## #771 rerun (task 9 on the coordinator)`.

## #771 rerun (task 9 on the coordinator)

### What ran

| Item | Value |
|---|---|
| Feature | `771_coordinator-default`, engine `coordinator` |
| Date | 2027-01-01 to 2027-01-02 (kill -9 at 23:30:24) |
| Tasks | task 9 (issue #976, PR #1037, merged into the epic about 00:06); task 10 (this record, issue #1040) |
| Epic PR | #1038, body `Part of #771` |
| Coordinator commit | `~/git/flowy` at 689d3f7 (#1020-#1024 on `main`), epic recreated from it |

Cost and times: `not measured` (not collected for this run).

### Exercises

| Exercise | Ran | Result | Evidence |
|---|---|---|---|
| `kill -9` | ran | passed | killed pid 99086 at 23:30:24 while task 9 ran (step tests); pid 3535 started 23:30:33 by wake, no manual restart; the action finished and the task went on; no stop, no block |
| `wait --any` | ran | passed | `stop-9-a1` (killed `ci` watcher script) and `stop-9-a5` (killed pr-fix agent) delivered by `wait --any`, notification sent; `request retry` continued the task each time |
| `PR fix round` | ran | passed | PR #1037: inline comment, `flowy-pr-comments`, `request start-task` with `pr_round` (round 1) fixed it, pushed, done; rounds 2 and 3 ran only to get an agent to kill |
| `cleanup` | ran | passed | worktree, local and remote branch of task 9 removed by the automatic pass (gone at 00:11:18, cleanup status `done`); manual `cleanup --expect` not exercised (refused in an agent session by design) |

### Manual steps

| # | When | What | Why |
|---|---|---|---|
| 1 | task 9 | `request retry` after `stop-9-a1` and after `stop-9-a5` | part of the wait --any exercise |
| 2 | task 9 | `flowy-pr-comments` before the round request | the round needs a complete `pr/comments.json` |
| 3 | task 9 | marked PR #1037 ready, added the approval line to the PR body, resolved two review threads, squash-merged it | orchestrator merge; not a coordinator restart or state repair |
| 4 | task 10 | created sub-issue #1040 with `gh` and ran `flowy-state task 10 issue=1040` | `flowy-issues create` failed re-attaching #1006 (#1039); documented way, state was not damaged |

No manual coordinator restart and no hand repair of state.

### Failed or blocked tasks

| Task | Stop | Cause |
|---|---|---|
| 9 | `stop-9-a1` "retry limit" | the `ci` watcher killed twice on purpose (exercise) |
| 9 | `stop-9-a5` "retry limit" | the pr-fix agent killed twice on purpose (exercise) |

A planning defect in task 9 was found by plan review before the run and corrected before registration.

### Open gaps

| Gap | Issue |
|---|---|
| `flowy-issues create` fails on already attached sub-issues | #1039 |
| Rename of `flowy_tick_spec` and the `tick.*` keys (D6) | #1025 |

### Verdict

`go`

The rule: `go` when all four exercises ran and passed and no other step needed a manual coordinator restart or a hand repair of state; merge conflicts and defects of a task's own code or plan do not count; anything else is `fix`. All four exercises ran and passed, and no step needed a manual coordinator restart or a hand repair of state.
