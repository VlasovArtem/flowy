# #720 coordinator pilot: feature 921 on `engine: coordinator`

First feature run on the opt-in coordinator engine (#731). Numbers come from the feature's cost report, its state and the orchestrator's pilot notes. Where a number was not recorded it says `not measured` and why; nothing is estimated.

## What ran

| Item | Value |
|---|---|
| Feature | 921_missing-reviewer-fallback, 4 tasks (tasks 1 and 2 in parallel, then 3, then 4) |
| Engine | `coordinator` (set in the feature's state) |
| Date | 2026-12-31 (start about 15:45, local) |
| Task PRs | #941 (task 1), #942 (task 2), #944 (task 3), task 4: this PR |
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
| 5 | 16:30 | `flowy coordinate` restart after the kill | no auto-respawn | restart |
| 6 | 2026-12-31 | Hand check of the cost against the 35 USD budget | `init --budget` is refused on a coordinator feature | budget |

## Orchestrator model turns

Counted after `stage in-progress`. Planning turns (specs, plan, approval, task files) are the same on every engine and are not counted.

| # | When | Trigger | What was done |
|---|---|---|---|
| 1 | 16:01 | leader message (not the board) | open stop needs for tasks 1 and 2; fixed the plans, retried both tasks |
| 2 | 16:2x | watcher notice: task 1 PR green | merged #941 and #942, synced, cleaned up |

Count recorded in the notes: 2. Turns after the notes end (task 3 and 4 merges) are `not measured`.

## Kill tests

| During | Pid | Action id | Recovered |
|---|---|---|---|
| agent run (task 3 `tests`, implementer running), 16:27:57 | 62506 (kill -9) | t3-a1-e88ba728f390e72a.0 | yes, by hand: a manual `flowy coordinate` restart (new lock holder 36673, 30 s later); the same action id stayed pending and went on, step unchanged, no second launch, no retry |
| check | `not measured`: no kill during a check was recorded | `not measured` | `not measured` |

The first kill meets the recovery rule only with a manual restart; the engine does not respawn itself. The kill during a check is an open item.

## Failed or blocked tasks

- Tasks 1 and 2 were blocked at red about 15:56 (planned test names lacked the `tests.` package prefix; a planning error). The orchestrator noticed only at 16:01 after a leader message, fixed the plans and retried both; both flows then went on. Time blocked: about 5 min.
- No other failed or blocked task was recorded.

## Comparison with 878_routing-rules-decision-log (tick)

| Measure | 878 (tick) | 921 (coordinator) |
|---|---|---|
| Tasks | 2 | 4 |
| Cost | 10.60 USD (tasks 6.93 + orchestrator 3.68) | 13.76 USD so far (tasks 4.77 + orchestrator 8.99) |
| Sessions | 24 | 27 |
| Unit check time per run | about 10 s | `not measured` (not collected for the pilot) |
| Integration check time per full run | 188-196 s | `not measured` |
| Integration test rows planned | 3 | `not measured` |
| Failed checks | 4 (task 1, integration), 0 (task 2) | `not measured`; two red stops (tasks 1 and 2) |
| Task attempts | 5 | `not measured` |

The two features differ in size, so the cost columns are not a like-for-like comparison.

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

## Verdict

`fix`

The coordinator ran the feature through implementation, red, CI and merge without a model turn per step, and recovered a killed agent run once. It is not ready for default use: it needs a manual restart, it does not wake the orchestrator on stop needs, `init --budget` is refused, the kill during a check was not tested, and the unit and integration numbers were not collected.
