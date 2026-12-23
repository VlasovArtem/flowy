# Analyze backtest on the flowy workspace

Command: `flowy-analyze --backtest /Users/avlasov/git/flowy/workspaces/flowy/features` (run in the repo, date 2026-12-23).

`catch`: the task's merged PR changed the needed path; `false-alarm`: the merge exists and did not change it; `unknown`: no `pr` in `state.json` or no merge commit in local history (left out below, counted in the summary).

```
123_flowy-state-sync task 2 rules[1] docs/config.md false-alarm
182_versioned-handoff-events task 1 rules[2] docs/stages.md false-alarm
224_board-task-graph task 4 rules[2] docs/stages.md false-alarm
224_board-task-graph task 5 rules[2] docs/stages.md false-alarm
243_improve-task-page task 2 rules[2] docs/stages.md false-alarm
244_improve-feature-implementation task 3 rules[2] docs/stages.md false-alarm
309_feature-cleanup task 1 rules[2] docs/stages.md false-alarm
board-attention task 1 rules[2] docs/stages.md false-alarm
board-start-continue task 1 rules[2] docs/stages.md false-alarm
board-state-sync task 1 rules[2] docs/stages.md false-alarm
board-state-sync task 2 rules[2] docs/stages.md false-alarm
board-state-sync task 5 rules[1] docs/config.md false-alarm
board-state-sync task 5 rules[2] docs/stages.md false-alarm
event-driven-coordinator-3 task 4 rules[2] docs/stages.md false-alarm
event-driven-coordinator-4 task 1 rules[2] docs/stages.md false-alarm
event-driven-coordinator-5 task 2 rules[2] docs/stages.md false-alarm
event-driven-coordinator-5 task 4 rules[2] docs/stages.md false-alarm
event-driven-coordinator-5 task 6 rules[2] docs/stages.md false-alarm
event-driven-coordinator-5 task 8 rules[2] docs/stages.md false-alarm
event-driven-coordinator-5 task 14 rules[2] docs/stages.md false-alarm
event-driven-coordinator-5 task 15 rules[2] docs/stages.md false-alarm
flowy-small-fixes-2 task 1 rules[2] docs/stages.md false-alarm
flowy-state-small-fixes task 1 rules[2] docs/stages.md false-alarm
flowy-state-small-fixes task 3 rules[2] docs/stages.md false-alarm
resume-agent-flags task 1 rules[1] docs/config.md false-alarm
backtest: 166 plans, 0 catch, 25 false-alarm, 8 unknown
```

Per rule (catch / false-alarm):

- `adr-index`: 0 catch, 0 false-alarm (2 unknown)
- `rules[0]` (cookbook README): 0 catch, 0 false-alarm
- `rules[1]` (`bin/flowy-setup.py` needs `docs/config.md`): 0 catch, 3 false-alarm (2 unknown)
- `rules[2]` (`bin/flowy-state` needs `docs/stages.md`): 0 catch, 22 false-alarm (4 unknown)

Suggestion: `rules[1]` and `rules[2]` never caught a real omission here; consider narrowing `when` (for example to the commands whose change alters documented stages) or dropping them.
