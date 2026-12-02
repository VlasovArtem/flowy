---
name: flowy-feature
description: Orchestrates a feature or fix in a repo with a flowy workspace, from a ticket (Jira key, GitHub issue) or an idea - specs, template match or planning with approval, split into tasks (one PR each) with an implementation plan and a dev-testing plan per task, then runs each task through flowy-task (Sonnet coordinator, test-first, flowy-validate, review, draft PR). Resumable from <features>/<feature>/state.md (the workspace's features folder, ~/git/flowy/workspaces/<ws>/features). Use when asked to implement, fix, plan or continue a ticket or feature in such a repo.
---

# flowy-feature (orchestrator)

Arguments: a ticket (a key matching one of the workspace's `trackers`, or its URL) or a short idea text; optional `--type feature|fix|bugfix` (default from the ticket), `--name <short-name>` (without a ticket), `--review fast|standard|heavy` (override), `--plan-only`.

**Runtime:** run `~/git/flowy/bin/flowy runtime` first. `agterm` → follow this file as written. `harness` (agterm not installed or not inside agterm) → same phases, but run the coordinator brief yourself and use subagents and AskUserQuestion instead of companions, messages and dialogs, as mapped in `~/git/flowy/docs/harness-mode.md`.

## Rules for this session
- **Feature folders live outside the repo** in the flowy workspace. Run `~/git/flowy/bin/flowy ws` in the repo first. It prints the workspace (`FLOWY_WS_DIR`) and `FLOWY_FEATURES=<absolute path>`; `<features>` below means that path. Write it out literally in every command (shell variables do not persist between commands). If `flowy ws` fails, stop and tell the user the repo has no flowy workspace (`flowy list`). Never write flow files into the repo.
- **Read rule** (enforced by a hook, `read_guard.max_lines` in flowy.yaml, default 300): never read more than that many lines of a file at once. Find the range with `grep -n` and read a slice, or ask the `locator` agent a precise question. Big diffs: `git diff --stat`, then slices or the locator.
- You plan and verify; you never implement, run generation, lint or tests here (`flowy-run` for one narrow check is the exception).
- Every phase updates `state.md` (form: [forms/state.md](forms/state.md)). On start, if `<features>/<feature>/state.md` exists, read it and resume from `Next`.
- Things others see (tracker subtasks or comments, PR comments) need the user's OK first.
- **Board state** (read by `flowy/tui/board`): besides `state.md`, keep `state.json` current through `~/git/flowy/bin/flowy-state $F ...` (`F=<features>/<feature>`), never by hand. Whenever you wait for the user, add a need (`need <id> "<text>" [--task n]`); when answered, `done <id>`.
- Check `cost.md` of the feature after each task; over `budget_usd` × 1.5 → stop and ask.

Cost tracking for this session: right after creating the feature folder run `echo "FLOWY-BIND=<features>/<feature> step=orchestrator"` (exactly that line, real folder name; it prints the absolute path). The cost hook finds it in the transcript and records this session under the feature.

## 1. Folder and specs
1. Feature folder: `<features>/<KEY>_<slug>/` (ticket) or `<features>/<short-name>/` (idea). Create `state.md`, then `~/git/flowy/bin/flowy-state $F init --title "<one-line summary>" [--ticket <KEY>]` and `~/git/flowy/bin/flowy-state $F orchestrator` (also on every resume: the session changes).
2. Ticket: find the tracker whose `match` fits the key (`flowy ws trackers`) and read it as its adapter says (`~/git/flowy/trackers/<type>.md`: jira → the `jira-reader` agent, github → `gh issue view`). Idea: use the user's text; ask what is missing (max 4 questions in one AskUserQuestion).
3. Code context: one `locator` call per area in question ("where is X decided, which callers, which tests cover it").
4. Write `0_specs.md` from [forms/0_specs.md](forms/0_specs.md): numbered acceptance criteria (AC-n), scope, constraints, pointers.

## 2. Template or plan
Load the `flowy-templater` skill and run `match <feature-dir>`.
- **MATCH**: (`need params "confirm template parameters"`, `done params` after) confirm the `ask` parameters in one AskUserQuestion (recommended option first), then `apply`. The template's tier, review level and devtest cut are the defaults. Go to 4 (no plan review needed; show the plan for a quick OK).
- **NONE**: plan (3).

## 3. Plan (stop for approval)
1. Write `1_plan.md` from [forms/1_plan.md](forms/1_plan.md). Risk tier → review level and devtest cut:
   | Risk | Typical change | Review | Devtest |
   |---|---|---|---|
   | low | additive field, config, logging | fast | P0 |
   | medium | behaviour or logic change, new endpoint | standard | P0-P1 |
   | high | auth, cross-tenant data, deletes, outbox/sync, money, concurrency | heavy | P0-P2 + fail-closed |
2. Tasks: one PR each, testable and reviewable alone, under ~400 changed lines, ideally from the base branch (`git.base`). Mark dependencies; a dependent task stacks on its dependency's branch only when it cannot wait for the merge.
3. Plan review (medium/high): `reviewer` agent in spec mode on `0_specs.md` + `1_plan.md` (model sonnet for medium, opus for high), including the caller-trace question: for each function whose result changes, all callers and what they do with it. Fix the plan, note rejected findings.
4. Approval (`~/git/flowy/bin/flowy-state $F init --budget <budget_usd>`, `need approve-plan "approve 1_plan.md"`; on approval `done approve-plan` and `stage decomposition`): `~/.claude/skills/tdd-step/scripts/approve-plan.sh open <features>/<feature>/1_plan.md <feature>` then `... wait <ask-id>` (repeat on exit 124); `changes` → apply and reopen. If dialogs fail, ask in chat. Set `status: approved`. Commit the folder: `git -C <features> add <feature> && git -C <features> commit -qm "<feature>: plan approved"`.
5. `--plan-only` → stop after 4 (and the task files, below).

## 4. Task files
For each task write `tasks/<n>/0_plan.md` ([forms/task_plan.md](forms/task_plan.md)) and `tasks/<n>/0_testing.md` ([forms/task_testing.md](forms/task_testing.md)), each under 300 lines. `0_plan.md` must let the implementer work without exploring: exact files, anchors, test names with scenarios and expected values, generation steps. Fill pointers from the locator, not from memory.
Register each task: `~/git/flowy/bin/flowy-state $F task <n> stage=todo title="<summary>" branch=<branch> base=<base>`. A templated feature also moves to `stage decomposition` here.
Tracker subtasks: only for a ticket, not templated, more than one task, and after the user agrees (how: the tracker adapter).

## 5. Run the tasks (one at a time, in dependency order)
```sh
F=<features>/<feature>; T=$F/tasks/<n>; export FLOWY_TASK_DIR=$T; mkdir -p $T/.run
~/.claude/skills/flowy-task/scripts/fill.sh ~/.claude/skills/flowy-task/coordinator.md $T/.run/coordinator.md \
  TASK_DIR=$T FEATURE_DIR=$F N=<n> BRANCH=<branch> BASE=<base> REVIEW=<level> ORCH="$AGTERM_SESSION_ID:$AGTERM_PANE_ID"
C=$(~/git/flowy/bin/flowy-spawn --top --name "<feature>#<n>" --role coordinator --step task-coordinator --profile coordinator --brief $T/.run/coordinator.md)
~/git/flowy/bin/flowy-state $F stage in-progress; ~/git/flowy/bin/flowy-state $F task <n> session=$C
```
Wait: `agtermctl msg read --ack --wait --timeout 580` (Bash timeout 595000), loop. Messages:
| From coordinator | You do |
|---|---|
| `PROGRESS <n>: <phase>` | update state.md (the coordinator updates the task's stage in state.json itself); keep waiting |
| `QUESTION <n> <k>: <text>` | answer from specs/plan; product or scope questions go to the user (`need q-<n>-<k> "<text>" --task <n>`, `done` after). Reply `ANSWER <n> <k>: <text>` to its address |
| `ESCALATE <n>: <what>` | a design problem: decide (update 0_plan.md) or ask the user, then reply |
| `TASK-RESULT <n> DONE\|FAILED\|BLOCKED pr=<url>` | verify (below) |

Verify a DONE: read `result.md`; `git diff --stat <base>...<branch>` matches the plan's files; `gh pr checks <pr>` (wait for CI; a red check → `ANSWER <n> ci: <failing step + error>`); every AC of the task has a named test in result.md. Then `CLOSE <n>` to the coordinator and `agtermctl session close --target $C`.
FAILED/BLOCKED: leave the session open, `need task-<n> "<FAILED|BLOCKED>: <what is needed>" --task <n>`, tell the user what is needed.

## 6. Report
`python3 -I ~/git/flowy/bin/flowy-cost.py render <features>/<feature>`. Report per task: draft PR link, validation (rounds, fixes), review outcome, deviations, cost; then the feature total vs budget. Set `state.md` → `waiting-review`, Next: "review the PRs; then /flowy-pr-fixer <pr>, sync-develop, flowy-devtest". In the report, also suggest per PR: optionally type `/steward` in that task's coordinator session (only the user can start it) with "fix CI failures and merge conflicts only; leave review comments for /flowy-pr-fixer". Commit the folder (`git -C <features> add <feature> && git -C <features> commit -qm "<feature>: <state>"`); the other skills commit the same way when they finish.
Offer `flowy-templater save` when a task looks reusable (routine plumbing, done twice).
