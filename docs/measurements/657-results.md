# #657 results: RED replay, session size, hooks, comparison

Measured on 2026-12-26 at commit `5fc020b` plus the replay script of this task (branch `feature/657/replay-and-measurements`). Methods are listed with each number so a rerun is possible. No number here comes from a hand edit.

## Replay of saved RED logs (AC-37)

`bin/flowy-red-replay` reads every `features/*/tasks/*/validate/logs/red-<kind>-*.log` with its task's `0_plan.md` and runs each log through two checks:

- old: `flowy_red.verdict` with only the rows of the log's kind (one kind per run);
- new: for a `unit` log, `verdict` over the unit and integration rows, with the integration rows as `adopted` (the adopting run, same arguments as `flowy-task-step red`); an `integration` log counts as `adopted` on the new side (its rows are judged in the unit run).

A log's exit code is taken as non-zero when it holds a failing test or a build failure, zero otherwise. Planned rows named in no log of the task are counted `absent` (the same number on both sides). A log with no test events counts as `unreadable`.

Command and result over `workspaces/flowy/features`:

```
bin/flowy-red-replay --features <workspace>/features          # --json for the counts
```

| reason | old | new |
|---|---:|---:|
| ok | 33 | 47 |
| passes | 20 | 28 |
| regress | 37 | 10 |
| error | 9 | 9 |
| missing | 4 | 4 |
| unjudged | 0 | 5 |
| adopted (integration logs) | 0 | 0 |
| absent (planned rows in no log) | 1609 | 1609 |

103 logs replayed, 0 unreadable. The `regress` count drops from 37 to 10 and `ok` rises from 33 to 47: the rows of the other kind in a shared run are judged, not counted as regressions. `absent` is large because most planned rows of older tasks have no saved log at all.

## Session size (AC-9)

Method: the `tests` action brief of task 1 of this feature (`tasks/1/.run/actions/t1-a1-085d336fd384cfd8.0/brief.md`), commit `5fc020b`, model `claude-sonnet-5-6`, run from an empty temp directory with `claude -p ... --max-turns 1`. The command line comes from `adapters/agents/claude` with `FLOWY_CLAUDE_HEADLESS=1`; the lean side adds `FLOWY_CLAUDE_LEAN=1 FLOWY_CLAUDE_TOOLS=Read,Grep,Glob,Edit,Write,Bash` (the table entry of the `tests` action: `--tools`, `--strict-mcp-config --mcp-config '{"mcpServers":{}}'`, `--disable-slash-commands`). Three runs each way. Startup tokens are read from the first request of the session transcript.

The cost files record `flowy_cost_readers.startup_tokens` (input plus cache writes). Only the first run of each side wrote the cache (the later runs found it warm, so that reader gives 2 for them). The size of the first request is therefore also given as input plus cache writes plus cache reads, the number that is the same cold or warm:

| run | today: input + cache writes | today: whole first request | lean: input + cache writes | lean: whole first request |
|---|---:|---:|---:|---:|
| 1 (cold) | 23,161 | 35,183 | 4,409 | 9,746 |
| 2 (warm) | 2 | 35,183 | 2 | 9,746 |
| 3 (warm) | 2 | 35,183 | 2 | 9,746 |
| median | | 35,183 | | 9,746 |

Ratio lean to today (whole first request): 9,746 / 35,183 = 0.28, which meets the target of at most half. On the cold runs the cost-file number is 4,409 against 23,161 (0.19).

## Hooks (AC-10)

- Spawned session: `bin/flowy-spawn --headless --model claude-sonnet-5-6 --profile implementer` with `FLOWY_TASK_DIR` set to a temp task directory and a one-line brief. The launch line carried `--tools Read,Grep,Glob,Edit,Write,Bash --strict-mcp-config --mcp-config {"mcpServers":{}} --disable-slash-commands`. `<task dir>/cost/<session>.json` exists with `event: SessionEnd`, so the Stop/SessionEnd hooks fired under the lean flags. The state hook (`flowy-state-hook.py`) is best effort and prints nothing by design, so no state line is observable in a headless run; I did not check it separately.
- Action path: one real `tests` action through `bin/flowy-action run` on a scratch feature (a copy of the plan and `state.json` of task 1 with one open `tests` action) with the branch code. `launch.sh` carried the same lean flags (`--tools Read,Grep,Glob,Edit,Write,Bash`, strict empty MCP config, no slash commands), the event `tests-written` was recorded, and `tasks/1/cost/<session>.json` of the action session exists. The scratch directory is not a workspace, so the budget lookup printed `unknown workspace` and the session ran without a cap, as for a workspace with no `sessions.budget_usd` set.

## Comparison (AC-33, method)

Method, model-free (`docs/measurements/README.md` lists the metric sources):

```
bin/flowy-stats --ws-dir <workspace> --compare - <tasks after the merge> --baseline docs/measurements/baseline-2026-12-26.json
```

The baseline holds the last 20 tasks before the change (features 606, 614, 621, 631). Tasks are grouped by review level and diff-size band (changed lines from the task PR: under 100, 100-400, over 400); only groups with the same level and band are compared, each group shows its task count on both sides, and a group with fewer than 5 tasks on a side is flagged as too small. The real-task comparison runs after the feature PR merges and before feature 2 starts; its numbers are not in this file yet.
