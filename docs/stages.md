# Stages, phases and who sets them

Canonical reference (ADR 0013). The skills, the README and the board point here; keep this the only table.

**Source of truth.** `state.json` of a feature is the single source of truth. Agents and hooks write it only through `~/git/flowy/bin/flowy-state` (locked, atomic). Every write regenerates the `Phase:` line and the task table of `state.md`; its free-text sections (`AC → task`, `Verify checklist`, `Next`) are edited by hand and never touched. The board (`tui/board.py`) writes state only through `flowy-state` (`sync`, `release`, `close`, `answer`, `request`, `orchestrator`, `attempt`, `request-done`, `task`); it appends `stale?` to a stage for display only.

**Plan approval.** `init` without `--origin automation` sets `approval_required: true`. `flowy-state <F> done approve-plan` (need answered `reviewed <path>`) or `done plan-ok` (answered `Approve`) records `plan_approval: {need, answer, ts, approver}`; `approver` is `developer`, `leader` or a model name (a missing one means developer), and an AI approval also holds `plan_sha`, `review_sessions`, and the `route` and `rules` of the routing check that let it pass (ADR 0074). `flowy-state <F> approve --by NAME (--token T | --sha SHA)` records an AI approval only under a valid `approve-plans` away grant, from a session that did not write the plan, for an open unanswered `approve-plan` need and the plan files as reviewed (a model also needs the token of the open round, `leader` the grant's leader session and the sha); it closes the need itself. `reject --by NAME --token T --review PATH` ends the open round as rejected; `approval-round open|fail|show` keeps the round record `away_review` in `state.json`. While `away_review.open` no todo task starts (`flow-start`, `stage in-progress`, `claim-next` picks, tick) and `done` needs a developer answer; started tasks continue. Rounds count until an approval is recorded. Without it `stage in-progress` and `claim-next` exit 1 (`plan approval not recorded`). Features without `approval_required` are not guarded (an automation feature has none until `adopt` sets it; `adopt` also drops an AI approval and opens `approve-plan` again).

`state.json` also carries `origin`: `automation` when the feature was started by `flowy automation poll` (set once by `flowy-state init --origin automation` and kept on every later `init`; absent for a feature a developer started; `init` refuses `--origin automation` unless `FLOWY_AUTOMATION_RUN` names a run dir set by the poll). Only this marker lets flowy-feature skip plan approval.

## Feature stages

Set with `flowy-state <dir> stage <name>`, or derived by `flowy-state <dir> sync` and `close --task <n>`.

| Stage | Meaning | Set or derived by |
|---|---|---|
| `todo` | created, nothing started | default; set explicitly with `stage todo` |
| `planning` | specs and plan being written | `init`; flowy-feature, steps 1-3 |
| `decomposition` | plan approved, task files and analyze | flowy-feature after plan approval (also templated features at step 4) |
| `in-progress` | at least one task is running or open | flowy-feature when the first coordinator starts, or `flowy-state <F> stage in-progress` opens the queue of tick tasks (`claim-next` starts tasks without a request only then); the first `flowy tick --task` succeeds; `sync` |
| `release-ready` | every non-closed task is `merged` or `released` | `sync`; `close --task <n>` when the last open task is closed |
| `released` | shipped | `flowy-state release` |
| `closed` | decided not to do it | `flowy-state close` |

## Task stages

Set with `flowy-state <dir> task <n> stage=<name>` or `flowy-task-step state --task-dir <dir> <name>`.

**Dependencies.** `tasks.<n>.depends` is a list of task numbers, set with `flowy-state <dir> task <n> depends=1,2`. Every number must be a registered task (register tasks in table order), not the task itself, not repeated, and the graph must have no cycle; values are plain integers. An invalid value exits 2 and changes nothing. `depends=` (empty) stores `[]`. The cycle check covers stored `depends` only; tasks without the field are not in the graph. A task without the field makes the board fall back to the `Depends on` column of `1_plan.md`.

**Timestamps.** `tasks.<n>.created` (optional) and `tasks.<n>.updated` are local ISO timestamps written by `flowy-state`: `created` once, when the task is first registered ([ADR 0034](adr/0034-task-creation-time.md)). Tasks registered earlier have no `created`; the board shows "-".

**Attempts and events.** `tasks.<n>.attempt` counts the coordinator launches of a task (`flowy-state <dir> attempt <n>`, run before every launch; a `--resume` keeps the number). Coordinators record what happened with `flowy-task-step report`, which appends a task event to `events.jsonl` ([runtime.md](runtime.md#events)). `tasks.<n>.handled` lists the event ids the orchestrator processed (`flowy-state <dir> event-done <id>`). An event never sets a stage by itself.

**Scripted flow.** `tasks.<n>.flow` is the state of a task run by `flowy-state <dir> flow-start` and `decide` ([runtime.md](runtime.md#scripted-flow)): its attempt, step, open actions and config. It is active while its attempt equals `tasks.<n>.attempt`. `flow-start` also starts a new attempt, and `decide` adds the ids of the 1.1 events it handled to `handled`. `decide` never changes the stage of the task; `flowy tick` calls these commands and writes the stage (below).

**Continue of a task with a flow.** `flowy-state <dir> flow-continue <n>` continues the stored flow at a new attempt with nothing reset but the per-attempt limits ([runtime.md](runtime.md#recovery-and-continue)); `flowy-action recover` goes first when a launcher died. It changes no stage. `flowy tick` calls both; a start from the board calls neither.

| Stage | Meaning | Set by |
|---|---|---|
| `todo` | registered, not started | flowy-feature (step 4) |
| `implementation` | branch, tests, code, validation | `flowy-task-step branch` |
| `ai-review` | reviewers on the diff | `flowy-task-step state ... ai-review` |
| `pr-review` | draft PR open, waiting for the developer | `flowy-task-step ship` (with `pr=<N>`); `sync` (PR open, for `todo`, `implementation` and a `failed` task noted `PR #N closed unmerged`, see "Open PR precedence"); flowy-pr-fixer rounds keep it |
| `testing` | manual: the developer tests the change | by hand; preserved by `sync` while the PR is open |
| `release-ready` | manual: ready to ship | by hand; preserved by `sync` while the PR is open |
| `merged` | the PR is merged | `sync` |
| `released` | shipped | `flowy-state release` |
| `failed` | the task could not be finished | coordinator via `flowy-task-step state ... failed "<reason>"`; `sync` (PR closed unmerged) |
| `blocked` | needs something from the developer | `flowy-task-step` on a branch or ship failure, or the coordinator |
| `stalled` | the session behind an active task is gone | `sync` (agterm liveness) or the `SessionEnd` hook through `stall-branch`; never the `Stop` hook |
| `closed` | decided not to do it | `flowy-state close [--task <n>]` |

`stalled` applies to active tasks only (`implementation`, `ai-review`). While the coordinator of such a task runs (its recorded session is live, or `.run/coordinator.pid` names a live process), `sync` proposes no `failed`, `pr-review` or `stalled` for it.

A start (board `s` or `START`) accepts `todo`, `implementation`, `ai-review`, `blocked`, `failed` and `stalled`, never while a coordinator of the task runs or a `q-<n>-<k>` need of it is open. A started task (an attempt counted, or a stage other than `todo`) is continued in a new session with nothing reset ([ADR 0030](adr/0030-continue-started-tasks-in-a-new-session.md)). `pr-review`, `testing`, `release-ready`, `merged`, `released` and `closed` are refused.

`testing` and `release-ready` are notes for the developer: they no longer count towards the feature's `release-ready` (only `merged` and `released` do). `closed` tasks are ignored when the feature stage is derived.

**Stages of a tick task** (`engine: tick`, [runtime.md](runtime.md#tick)). The stages are the same as above; `flowy tick` and its script steps set them: `implementation` from the branch step until review (and for a fix, check or gate before there is a PR), `ai-review` while the flow reviews or verifies, `pr-review` once the draft PR is shipped. A flow that stops sets `blocked` or `failed` with its reason, once per attempt; `flowy tick <feature> --task <n>` continues it and clears the note. A pause (`flowy-state <F> pause <n>`, [ADR 0059](adr/0059-pause-a-running-task.md)) stops a running flow the same way: stage `blocked`, note `paused by the developer`, flow `paused: true`. It gives no final row and no `blocked` notification, and a `retry` request continues it. A waiting flow keeps its stage and raises the need `tq-<n>-<k>`.

**Stages of a PR round.** A round is a new attempt of the flow of a `done` task ([ADR 0041](adr/0041-run-pr-fix-rounds-in-the-task-flow.md)): the task stays `pr-review` during the round, because it always has a PR. A round that stops sets `blocked` or `failed` as any flow, and `--task <n>` continues it and returns it to `pr-review`. A running round counts against the cap only; the queue gate is the feature stage.

## Open PR precedence

What `sync` does with a task, by its local stage and the state of its PR:

| PR | Local stage | Result |
|---|---|---|
| open | `blocked`, `failed`, `stalled` | stage and note preserved |
| open | `ai-review` | preserved; a dead session still gives `stalled` |
| open | `todo`, `implementation` | `pr-review`; `implementation` with a running coordinator is preserved |
| open | `testing`, `release-ready`, `pr-review` | unchanged |
| merged | any but `merged`, `released`, `closed` | `merged`, over local stages and liveness |
| closed unmerged | any but `merged`, `released`, `closed` | `failed`, over local stages; `implementation` and `ai-review` with a running coordinator are preserved; an already `failed` task keeps its note |

One exception: a `failed` task whose note is the one `sync` wrote, `PR #N closed unmerged`, returns to `pr-review` when the PR is open again.

To recover a preserved task, run `flowy-state <dir> task <n> stage=pr-review note=` (`flowy-task-step ship` does the same).

## Feature phases

Set with `flowy-state <dir> phase <name>`; shown as `Phase:` in `state.md`.

| Phase | Meaning |
|---|---|
| `specs` | writing `0_specs.md` |
| `plan` | writing and reviewing `1_plan.md` |
| `approved` | plan approved, tasks decomposed |
| `running` | tasks are being run |
| `waiting-review` | PRs open, waiting for review (flowy-feature step 6) |
| `fixing` | flowy-pr-fixer is working on review comments |
| `merged` | PRs merged |
| `synced` | merged state reconciled |
| `done` | feature closed |

## Facts that move state

- `flowy-state <dir> sync` (or the shorthand `flowy-state <workspace> <feature> [<task>] sync`, where `<task>` scopes PR and liveness checks to one task) reconciles `state.json` with GitHub PRs recorded on the tasks, session liveness and the feature stage, then regenerates `state.md`.
- `flowy-state <dir> sync --pr-states <file>` reads the PR states from one `gh pr list --state all --limit 500 --json number,state,mergedAt` file instead of calling `gh`; a PR missing from the file is left as it is.
- `sync` never moves a task out of `merged`, `released` or `closed`, never sets `released`, and skips `released` and `closed` features entirely.
- With a feature branch, `sync` then runs `flowy-feature-pr` without the lock when the feature PR needs to be opened (a task is merged), marked ready (all are merged and `pr_issues` is out of date) or turned back into a draft (a task is unmerged again). It has 40 s; a failure prints `FEATURE-PR-FAILED <reason>` on stderr and leaves sync's result alone. It also writes the `flowy/feature-complete` commit status on the branch head and, when the feature PR was merged while a task is unmerged, raises the need `feature-pr-merged-<pr>` naming the issues to reopen. The state hook's sync skips it.
- `flowy-state <dir> release` sets every `merged` task and the feature to `released`; it refuses while any task is not `merged`, `released` or `closed`. With a feature branch (`epic/<feature>`) it also refuses until the feature PR (`flowy-feature-pr`, into `git.base`) is recorded and merged and covers the branch on origin (an absent branch passes; a failed `git ls-remote` refuses); it asks `gh` and origin without the lock. `stage` and `task` refuse `released` and `closed`.
- `flowy-state <dir> close [--task <n>] [--reason T] [--delete-branch] [--dry-run | --expect <hash>]` closes a feature or one task. It runs `gh` first without the lock (close open PRs and issues, post the reason (default `closed from the flowy board`), optionally delete the remote branch), then sets `closed` under the lock, then stops the sessions (never the one running it; `--task` also keeps a session that is the orchestrator's or another open task's). `gh` runs as the workspace's `github.token_cmd` account, and `github_repo` falls back to the workspace's `github.repo`. `--task` leaves the PR of a `merged` or `released` task alone; an already `closed` task's merged PR is left alone too. A merged PR on any other affected task refuses the close: `--dry-run` exits 1 (run `sync`, or `flowy-state <dir> task <n> stage=merged`), and a PR merged after the dry-run makes `--expect` exit 3. `close --task` also derives the feature stage, so closing the last open task can make it `release-ready`. A `gh` failure leaves the stages unchanged and a rerun skips what is already closed. `--dry-run` prints the actions and a hash; a real run needs `--expect <hash>` and is refused (exit 3) when the actions changed. A feature close also closes the open feature PR (a merged one is left alone and does not refuse the close), and `--delete-branch` deletes the feature branch after it. Jira is not touched.
- `flowy-state <dir> cleanup --dry-run [--json]` prints what the workspace's `cleanup:` settings would delete for `merged` and `released` tasks, and a hash. `cleanup --expect <hash>` plans again and, when the plan is unchanged (else exit 3), removes the task worktrees ([Task worktrees](runtime.md#task-worktrees)) and then deletes the local branches by compare-and-delete (`git update-ref --no-deref -d <ref> <sha>`), after checking again that the branch is not checked out in a worktree that stays and that no agent of its task is running (unknown liveness counts as running). It then deletes the remote branches by compare-and-delete (GraphQL `updateRefs` with `beforeOid` the planned tip), after reading the branch and checking its task's agent again; a branch that moved is refused by GitHub and logged as `failed`, with no unconditional retry, and one already gone is `gone`. Once the feature PR (`state.json` `pr`) is merged into `git.base`, the `epic/<feature>` branch is cleaned too, after the task branches, by the same toggles and the same protection, open-PR and unfinished-task checks; until then it is not listed. Each deletion, skip and failure is one JSON line in `<dir>/cleanup.log`. It changes no stage (it empties `tasks.<n>.worktree` and records the cleanup status), never holds `.state.lock` around git or `gh` calls, and holds `<dir>/.run/cleanup.lock` so a second cleanup of the feature exits 2 at once. `--expect` and `--auto` are refused inside an agent session (`FLOWY_AGENT_SESSION`, `CLAUDECODE`, `CODEX_SANDBOX` or `CODEX_THREAD_ID` set). A failed git or `gh` call, or a removed worktree whose record could not be cleared, makes it exit 1.
- `cleanup --status`, `--auto` and `--expect` record `tasks.<n>.cleanup` for `merged` and `released` tasks and a top-level `cleanup` for the feature: `{status, reason, fingerprint, items}`, written only when it changed. `status` is `off` (no target enabled), `pending` (something left to delete), `done` or `blocked` (with `reason`); the feature covers its tasks and the feature branch (blocked, else pending, else done). `fingerprint` is the settings and the feature PR state, so a `done` recorded under other settings, or before the feature PR merged, is computed again. `items` holds the blocked ones (`tip`, `pr`, `settings_hash`, `reason`, `blocked_by`, and `at`, the time of the GitHub read, for `rule` and `local` blocks); `tip` is the local branch tip, or the planned commit for an item refused at deletion time. `blocked_by` is `rule` (a safety rule refused), `local` (a condition on this machine, such as a checked-out branch, unknown liveness or an unfinished task) or `error` (a failed call or a refusal at deletion time). With no target enabled, `off` is recorded without reading the repo or GitHub. `--status` and `--auto` print settings warnings and exit 1 when the status was not written. `--dry-run` writes nothing.
- `cleanup --auto [--budget <s>]` is the board's automatic pass: every `cleanup.interval_minutes` it runs for each feature that is not `done` or `off`, released and closed ones included. With `cleanup.auto: true` it deletes without a hash, with the same checks as `--expect`; it keeps a worktree with an ignored file outside `cleanup.disposable`, logs with `auto: true`, does not log a block again while its reason is unchanged, and does not repeat the GitHub reads of a rule block (`blocked_by: rule`) while the local branch tip, the recorded PR and the settings (`cleanup:`, `git.base`, `git.integration`) are unchanged, for at most 24 hours. A `local` block is checked again on every pass without GitHub reads and reused on the same terms while a local condition still holds. Failed calls are always retried. With `auto: false` it only writes the status.
- A `closed` task refuses `stage`, `pr` and `branch` writes; a `closed` feature refuses `stage` and `release`.
- The `PostToolUse` hook (`git push`, `~/git/flowy/bin/flowy gh pr create` or bare `flowy gh pr create` with an optional `--task-dir <dir>` before the verb, and the legacy `gh pr create`, on a task branch) runs `sync` (reads such as `flowy gh pr view` never do); the `SessionEnd` hook runs `stall-branch`, which does nothing on a `released` or `closed` feature.
- `flowy-task-step branch|commit|state|ship|red` are the coordinator's mechanical steps (`red` judges the new tests and writes no state); a failure sets `blocked` with a one-line note. `ship` also blocks, without a push, when a required step has no full pass on HEAD. `commit` commits only the plan's Files paths; a commit block writes no state. On a `closed` task, `branch`, `commit` and `ship` exit 1 with `task <n> is closed` on stderr, print no result line and leave the stage unchanged.
