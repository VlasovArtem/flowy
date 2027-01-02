# Changelog

**Unreleased**

- `flowy lead` checks base CI, closes the issues and the feature's sessions and runs the cleanup after a merge (#873).
- `flowy lead run` runs a confirmed plan's issues one at a time in agterm (#873).
- `flowy lead plan`, `confirm` and `status`: draft and confirm a milestone's away plan (#873).
- Roles `leader` and `advisor` and settings `leader.required_checks` (a list) and `leader.keep_awake` for the coming `flowy lead` (#873).
- Running coordinator tasks show elapsed time again: the coordinator records `run.started` on a task's first attempt (#1057).
- Under agterm a coordinator feature runs without an orchestrator session: the planning session opens the queue and ends, and the board starts a plan-only session for Revise plan as for Add task (#569).
- Opt-in merge of task PRs into the feature branch: `coordinator.merge_task_prs` (default false) lets the coordinator mark ready and squash-merge a finished, green, reviewed task PR (#569; ADR 0084).
- The coordinator cleans up merged tasks with `cleanup.auto` and does the wrap-up (feature PR ready, `cost.md`, `report.md`, commit, one notification) without a model (#569); a feature whose tasks are all merged gets one wrap-up at its next input.
- The coordinator starts one read-only need session per stop raise, applies its `retry` or `escalate`, and applies the developer's board answers to stop needs (`retry`, free text as a note, `close task <n>`, `leave it`) with no model; new keys `sessions.need` and `sessions.need_timeout_seconds` (#569; ADR 0083).
- Need session helper: one read-only `orchestrator` session per stop raise returns `retry` or `escalate`; cost per need in `cost.md` (#569; ADR 0083).
- The coordinator polls open task PRs every `coordinator.pr_poll_seconds` (default 120) and stays running while one is open (#569).
- The coordinator is the default engine and the tick is removed (#771; ADR 0082). `flowy tick`, `bin/flowy-tick` and the `flowy-state` commands only the tick used (`flow-start`, `decide`, `flow-continue`, `flow-pr-round`, `claim-next`, `claim-refuse`, `needs-plan`, `event --done`) are gone; a task's `runner=` accepts `model` only. Upgrade steps:
  - Finish or close every tick feature before updating (flowy 0.19.0 is the last release with the tick). An idle feature (every task `todo`, `merged`, `released` or `closed`) can move instead: `flowy-state <F> engine coordinator`.
  - `engine: tick` and `planning.runner: tick` are read as `coordinator` with a warning. Run `flowy workspace update <name>` for each workspace to rewrite the setting.
  - Remove the launchd job that runs `flowy tick` (`~/Library/LaunchAgents/dev.flowy.tick.plist`): `launchctl unload` it and delete the file.
  - Outside agterm the coordinator now runs 2 tasks at once; set `planning.max_parallel_tasks: 1` to keep one.
- Coordinator: PR fix rounds start only on request (`request start-task` with `pr_round`, checked like `flowy tick --pr-round`); the automatic rounds of #720 are removed (#771).
- Agent result data is checked against `docs/event-1.1.schema.json` when it is reported; data that breaks its rule becomes `agent-exited` with `rejected`, so the action is relaunched once instead of blocking the task; the decider footer says that a plan needs the key `answer` (#1023).
- `flowy-issues` creates sub-issues only for tasks already registered in `state.json`, and on a partial plan the feature PR body is `Part of #<parent>` with `Closes #<n>` per task issue, so the parent stays open (ADR 0081; #1024).

## 0.19.0 - 2027-01-01

- Feature folders can be shared through git and continued on another device: machine values live in the ignored `state.local.json`, shared records store `$REPO`-style tokens, and `flowy.local.yaml` can override `repo` for one device. A pulled feature starts nothing until `flowy-state <feature> adopt` (docs/config.md, Shared and local files; ADR 0076, ADR 0077; #869).
- New and updated workspaces ignore the local files of feature folders, and `flowy doctor` fails on a local file that is tracked or not ignored (#869).
- Away mode (off by default): `flowy away on --for 8h --budget 5 --approve-plans` gives a time-limited grant under which a `plan_approver` role reviews and approves plans, with approvals marked as made by AI (#872). It has not yet been tried against the real permission check.
- Rule-based routing decides which plans a leader or `plan_approver` may approve and which wait for you (`routing.sensitive_paths`, `routing.developer_paths`; ADR 0074), and `flowy away status` lists the decisions (#878).
- New `planner` role (Opus), separate from `orchestrator` (Sonnet), which now runs the tasks; planning hands over after plan approval. `flowy resume --planner-agent` replaces `--orchestrator-agent`, which still works (#565).
- The `reviewer` role is split into `plan_reviewer`, `code_reviewer` and `verifier` with matching agents; `reviewer` is still read as an alias. New `fixer` and `pr-fixer` agents (#770, #162).
- Headless subagents run on the model of their role (`flowy ws agent_model.<role>`) (#161).
- `tick.ci: false` skips the CI step for a repo without CI (#848).
- Cost reports give subagents their own rows and show the cache hit rate per step, and `flowy-cost explain` shows where a session's cost goes (sessions, subagents, wake-ups, tool kinds, compactions, cache rewrites) (#162, #156, #448).
- `flowy-judge` and `flowy-spec-lint` run without MCP servers, and `flowy-feature` loads only the planning or the running phase that it needs (#163, #159).
- Planner and orchestrator sessions are named `<feature>#<role>` (#877).
- A symlinked workspace, or one registered with `flowy workspace add --path`, keeps its registered name on every feature path (#868).
- Fixer and implementer briefs name the workspace test commands and may run them (#880).
- `revmux` review: a missing reviewer is reported (`degraded`), its lenses rerun once on `review.revmux.fallback_model`, a Claude usage limit pauses the round, and a heavy ship needs `flowy-task-step accept-review` (#921).
- A named feature branch `epic/<feature>` is created, and the queue holds after a stop at the branch step (#924).
- Fixed a macOS 26 kernel memory leak: flowy starts its own scripts through their interpreter. Restart the Mac to free memory that already leaked (#860).
- Docs and completions: away mode, `adopt` and other missing commands and options (#932, #949).
- The opt-in `coordinator` engine (`engine: coordinator` in a feature's state; #731) was first used on a real feature (#921); the report is in `docs/measurements/720-coordinator-pilot.md`.
- Coordinator engine (#720): a stopped coordinator is started again without a manual command, a blocked or failed task wakes `wait --any` and notifies, `init --budget` works and the budget is checked, `result.md` has Validation and Review, and `flowy-analyze` fails a Python test name without its package (ADR 0079).
- `bin/flowy-release` tags only a commit that is origin/main with green CI (every check run of it completed, at least one `ci` run successful); `--push` then creates the GitHub Release `vX.Y.Z` through the shared `gh` runner (workspace `github.token_cmd` where set, otherwise the maintainer's authenticated `gh`), and a rerun only adds a missing Release. `docs/releasing.md` checks the release with `tests/run-parallel --all` and waits for CI (ADR 0078; #927).
- `python3 tests/run-parallel --json FILE` writes the result and seconds of every test process as JSON, and `--from-log LOG --json FILE` does the same from a saved CI job log (#926).
- `python3 bin/flowy-flaky [--since YYYY-MM-DD]` lists CI tests that failed in attempt 1 of a run and passed on a rerun; what it cannot read is printed as `unknown` (#926).

### Upgrade
- Run `flowy init` to link the new `plan-reviewer`, `code-reviewer`, `verifier`, `fixer` and `pr-fixer` agents and remove the dangling `reviewer.md` link.
- Run `flowy workspace update <name>` for each workspace (`flowy list` names them): it adds the missing ignore lines to its `.gitignore`.
- Run `flowy doctor`. For each tracked local file that it names, run `git rm --cached <path>` (`-r` for a folder) in the workspace repo and commit.
- A feature that this device never ran now counts as another device's and starts nothing: run `flowy-state <feature> adopt` in a terminal, not in an agent session. Other features need no step for `state.local.json`.
- Restart a running `flowy board` and any open agent or orchestrator sessions.
- Optional: if a `flowy.yaml` or `~/.config/flowy/agents.json` sets `orchestrator` without `planner`, it keeps working; to split the roles, set `planner` to that model and `orchestrator` to a Sonnet model.

## 0.18.0 - 2026-12-30

- Settings can be set globally in `~/.config/flowy/config.yaml` and changed with `flowy config list|get|set|unset` or the board's config screen (`c`) (ADR 0049).
- `planning.runner` is renamed to the top-level `engine`; the old key is still read with a warning on stderr.
- The default test run and CI run every test file except the heaviest (`EXCLUDED_SLOW`, by total CPU); a scheduled `all-tests` CI job runs them all; slow files are sharded (ADR 0052).
- A test file or shard over 90 s now fails tests/run-parallel and CI (BUDGET_OVERRIDES for exceptions); ADR 0052 supersedes 0036.
- Prices for `gpt-5.5`, `gpt-6.3-astra` and `gpt-6.1-terra` are added to `pricing.json`, so their sessions show dollars and count in the budget check.
- A full `flowy-run integration` takes one lock per machine, so only one integration suite runs at a time; `FLOWY_RUN_LOCK_WAIT` (default 1800 s) limits the wait and `FLOWY_RUN_LOCK` moves the lock file. Scoped runs and other checks never wait (ADR 0062).
- `tests/run-parallel` starts one worker per core less one outside CI (at least 2); CI keeps two per core. `test_flowy_feature_branch` is sharded in two.
- A new agterm cookbook recipe, `usage-panel`, shows the weekly and 5-hour limits of Claude, Codex and Gemini (`agy`) in the agterm sidebar.
- `flowy panel` prints what waits on you and what runs now, over all workspaces, as JSON. The `usage-panel` recipe can show it above the limits, with a click to the session.
- The task coordinator runs each feature in one process (#720); a failed CI job is rerun once on an unchanged commit; resume and the gate recover from an extra or missing check instead of stopping with 'unexpected event'; the decider is skipped for no-json red and scope questions.
- The task page shows the task status with pause and start buttons, and `flowy tick` has a `pause` command for a running task. The board lists requested tasks, can start planning for one or withdraw it, and shows the stored reason of a start; a start continues after a dead agent.
- An approved scope answer adds the Files row and renews `plan_hash`, so the task no longer blocks at commit. `_grant` emits only allow rules that `--allowedTools` accepts, and a failure after the validation limit names the failing check and test.
- Plan approval is recorded and guarded: a feature cannot enter `in-progress` or claim a next task without it, and `init --origin automation` marks automation runs. `flowy-analyze` flags plan files that a repo guard test forbids and counts a Goal AC only when a Tests first row names a test.
- Fix rounds rerun only the touched tests and run the full suite once at the gate; a unit run takes a lock and warns locally when over budget.
- A feature PR uses a Part-of body, shows a feature-complete status and raises an early-merge need instead of closing sub-issues early.
- The design track adds visual checks for UI work in `flowy-feature`; `flowy-visual` scores screens by differing tiles (`--metric pixels` gives the old score). The cost report splits specs, planning and decomposition from the orchestrator step.
- A board answer reaches an idle orchestrator: the orchestrator waits without a limit and the board nudges an idle session. The default profile for provider `claude` enables only claude, so revmux starts with a single agent.
- Tests and CI: faster integration tests that do not collide, `*.lock` files are skipped in `clone_fixture`, `test_board_tick_queue` is repaired and nightly failures are visible, the zsh packages are cached in CI.

### Upgrade
- Run `flowy workspace update <name>` for each workspace that sets `planning.runner`: it rewrites the key to `engine`.
- Restart a running `flowy board` and any open feature orchestrator to load the new behaviour.

## 0.17.0 - 2026-12-23

- The event-driven task coordinator is complete (ADR 0032, ADR 0040, ADR 0043). With `planning.runner: tick`, `flowy tick <feature>` runs the whole queue: a plain pass syncs merges, starts every task whose dependencies are merged up to `planning.max_parallel_tasks` (default 2) and starts a dependent task at once after a merge. Tasks run in separate worktrees at the same time; a repository lock keeps their `worktree` and `branch` steps apart. The default runner stays `model` and both engines are supported.
- `flowy tick <feature> --pr-round <n>` runs a PR round as part of the task flow, and `flowy-pr-fixer` calls it. Comments on a merged PR become a follow-up task.
- The board queues task starts and retries, handles closed dependencies and a budget stop (1.5 x `budget_usd`), and the orchestrator reads answers and requests from `state.json` (`flowy-state <F> wait --any`) instead of `flowy-msg`. Actions of a tick task run as companions of one task session.
- Tick briefs carry the earlier questions and answers of the task. A refused agent result is reported to the agent with the reason and retried, so a question with a bad `k` is no longer dropped. `allow` on a plain question no longer blocks the task.
- `flowy-analyze` compares the tests with the Files table, accepts workspace-configured missing-row rules, backtests them on past plans, requires an ADR index row for a new ADR, and refuses `Tests first` rows whose Kind is not `unit` or `integration`.
- After plan approval a plan of 3 or more tasks is handed to a fresh planning session. Fixes: a need answer is applied under one lock, plan section readers skip fenced headings, `--task` hands an open start or retry request to the pass, and `flow-continue` refuses every terminal stage.
- README describes both task runners. `docs/runtime.md` records three pilots on real work with their known limits (follow-ups in #528).
- The tick flow counts fixes, not check rounds (ADR 0047). `tick.max_fixes` in `flowy.yaml` (integer 1 to 10, default 3) sets how many fixes a failed check gets; a targeted recheck is part of its fix, review fixes are not counted and CI fixes are. The flow state key `validation` is replaced by `fixes`, and `max_actions` grows by 6 per unit above 3.

### Upgrade
- Restart a running `flowy board` to load the new screens.
- Optional: set `planning.runner: tick` in `flowy.yaml` to run new tasks with `flowy tick`. Without it nothing changes.

## 0.16.0 - 2026-12-21

- A feature plan (`1_plan.md`) has three new sections: `## Consumers`, `## Invariants` and `## Complexity`. A `RAISED:` line in `## Complexity` is shown when the plan is approved in chat, and the automation log records the flag.
- A task plan (`0_plan.md`) has a `## Invariants` section. Implementers stop as blocked when a task adds a stored copy, repair pass or send path that the plan does not name.
- The plan reviewer checks the new sections and tries to break the invariants. Plans that are already approved are not rejected for lacking them.

### Upgrade
- none

## 0.15.0 - 2026-12-21

- `flowy tick` runs under agterm, the fourth part of the event-driven task coordinator (ADR 0032, ADR 0038). The launcher runs each action in its own agterm session and closes it when the action ends; when a session cannot be used it falls back to a child process. Agents of the `openai` provider always run as child processes, because a session does not receive `OPENAI_API_KEY`.
- Answers from the board no longer need a message. A need raised with `--reply board --poll` is recorded by the board and read with the new `flowy-state <feature> wait <id>`. A `tq-` question of a tick task can be answered in the Inbox, and the answer starts the next tick. Planning waits this way. The `model` runner and `flowy-msg` work as before.
- Board start and retry of a tick task run `flowy tick`, and the board's start of a new task honours `planning.runner`.
- Known limits of `tick` are listed in `docs/runtime.md`: a re-run of a step does not get an earlier answer, so the agent can ask again; a `Tests first` row that names a module is never found; action sessions do not get every launcher environment variable.

### Upgrade
- Restart a running `flowy board` to load the new screens.
- Optional: set `planning.runner: tick` in `flowy.yaml` to run new tasks with `flowy tick`.

## 0.14.0 - 2026-12-20

- Add `flowy tick <feature> --task <n>`, the third part of the event-driven task coordinator (ADR 0032). It runs one task on the core path, from branch to CI passed, without agterm: one lock per feature, and each tick recovers, decides events in log order and launches the open actions. Until the orchestrator answers questions on its own, the developer answers with `flowy-state` and runs `tick` again.
  - Script steps write result files, each agent step gets a brief and a spec, and there is a new `decider` role.
  - `planning.runner: model|tick` chooses who runs a task. The default is `model`, the choice is recorded per task, and running tasks are not migrated. The board's headless start ignores it, so do not start a `tick` task from the board.
- The feature branch `epic/<feature>` is used from 3 tasks that are not `closed`. The feature PR opens when the first task merges, becomes ready when every task is merged, and `release` refuses a branch with commits the PR does not hold.
- The Feature screen shows a stage timeline, and the board groups features by stage. The board Inbox and More menu work on a phone.
- The unit suite runs faster: board tests wait on messages instead of idle CPU, and the slowest test files are left out of the default run (ADR 0036).

### Upgrade
- Optional: set `planning.runner: tick` in `flowy.yaml` to run new tasks with `flowy tick`.
- Restart a running `flowy board` to load the new screens.

## 0.13.0 - 2026-12-20

- Dialog and Inbox form buttons show their shortcuts, and a click, the key and Enter on a focused button do the same thing once. "Force remove?" is confirmed with `⌃f`.
- One click or tap opens board rows, Feature key chips and Task files. On a short or narrow Feature screen, `m` opens an Actions menu.
- When a screen's footer does not fit, "F2 More" lists every footer action, usable by taps alone.
- New tasks record their creation time (ADR 0034). The Feature and Task screens show Created at and Updated at.
- The Workspace screen lists features in one list, newest first. It no longer groups them under Blocked, Processing, Open and Ready.

### Upgrade
- Restart a running `flowy board` to load the new screens.

## 0.12.0 - 2026-12-20

- Add the second part of the event-driven task coordinator (ADR 0032). Nothing starts it yet, so running tasks work as before.
  - `flowy-state flow-start`, `decide` and `flow-continue` store a task's flow. A task with an active flow takes only 1.1 events, and each decision is saved in one write.
  - `bin/flowy-action run` claims one action and runs its agent with a time limit and a result file, then records one event. `flowy-action recover` repairs actions left by a crash.
- Accept ADR 0033 (flowy owns action processes and continues scripted tasks).
- The Codex and agy adapters have a headless launch line, used when `FLOWY_HEADLESS=1`. The OpenAI runner accepts an `OUTPUT:` path that contains spaces.

### Upgrade
- none

## 0.11.0 - 2026-12-19

- Codex runs with full access. Flowy starts Codex sessions, companions, the judge and the spec lint with `-s danger-full-access -a never` instead of `--approve-for-me`: they use the filesystem and network with the permissions of your account and never ask for approval. The readiness probe stays read-only.
- A Codex selector (`FLOWY_AGENT=codex`, `flowy resume --agent codex`) keeps the whole flow on Codex. `flowy-judge` and `flowy-spec-lint` report an error instead of trying another provider, a `jev` judge moves to Codex, a second reviewer without a Codex model gets the Codex reviewer model, and an unknown Codex review profile fails the review. Other selectors keep their fallbacks.
- `/flowy-feature` accepts `--agent=<selector>` and `--orchestrator-agent=<selector>`.
- Accept ADR 0032 (an event-driven task coordinator without `flowy-msg`) and add its first part, `bin/flowy_flow.py` with event schema 1.1. Nothing uses it yet, so running tasks work as before.

### Upgrade
- Before you use Codex with flowy again, read "Codex permissions" in `docs/config.md`, and use it only in workspaces you trust. This also applies when Codex is set only for a role such as `second_reviewer`. To keep Codex out of a workspace, set its roles to another provider in `flowy.yaml`.
- If you run flowy with a Codex selector and set your own Codex profiles in `review.revmux.profiles_by_agent.codex`, check that revmux knows each one; an unknown profile now fails the review.
- Restart running Codex sessions to apply the new permissions; sessions that are already open keep the old ones.

## 0.10.0 - 2026-12-19

- Start and continue tasks from the board. Review dependencies, pass a note and choose a worktree or the current checkout. Independent tasks can run in parallel in agterm. Harness mode uses a separate headless coordinator.
- Preview cleanup of merged worktrees and branches, with optional automatic cleanup and checks for local changes, running agents and ignored files. View workspace statistics and request model suggestions from the board.
- Add optional agterm status hooks, OpenCode plugin detection, companion status updates and an on-demand skill. `flowy doctor` reports socket, session and profile setup.
- Choose separate agent accounts for the whole flow and the orchestrator on resume. Use the workspace GitHub account for issue and PR operations.
- Create GitHub parent and task issues automatically, base independent tasks on a feature branch and require the feature PR to merge before release.
- Add opt-in automation for labeled GitHub issues, run logs and bug drafts. Automated starts skip human plan approval. Filing a bug still requires approval.
- Record coordinator events durably. Guard task branches, restrict coordinator commits to planned paths, verify validation results before shipping and preserve blocked tasks during sync.
- Improve board navigation, attention signals and narrow layouts. Limit follow-up reviews to changed areas and account for long prompts in cost estimates.

- Add `flowy-task-step red`: runs `commands.unit.json` / `commands.integration.json` and judges the plan's new tests from the events (`RED-OK`, `RED-INVALID <reason>`, `RED-UNJUDGED <reason>`). The coordinator's RED phase uses it and falls back to `flowy-run` and `flowy-judge` on `RED-UNJUDGED`.
- Add `bin/flowy-unittest-json`, which prints `unittest` results as `go test -json`-shaped events with a `FailureKind`.
- `flowy workspace add` proposes `json` for the Go unit and integration commands; the implementer's stubs return errors and never panic.
- Accept ADR 0006.
- `flowy-pr-comments` reads every page of review threads, reviews and comments, or says it did not (`comments.json` has `complete` and `reason`, exit 3, and no old feedback stays beside an incomplete read).
- `flowy-pr-post` answers exactly the comments handed over: one reply per item, ending with a `<!-- flowy-reply ids -->` marker, so a second reply in a thread is posted and a lost confirmation is not answered twice.
- `flowy-pr-comments` hands the fixer only comments by the PR owner (the account the workspace acts as) and by accounts in `review.trusted_authors`. Others are listed by id, kind and author; their text goes to `<workspace>/trust/<feature>/`, and quoted lines (`>`) that repeat a line of it (12 characters or more) are replaced by `> [withheld]`.
- Add `flowy-pr-comments --show <pr> <task-dir>`, which prints the withheld comments on your own terminal.
- Each judged PR comment is logged in `trust/<feature>/audit.jsonl`, and `flowy doctor` checks `trust` and `review.trusted_authors`.

### Upgrade
- Run `flowy init` to refresh skill links and hooks, then `flowy doctor`. For optional agterm integration, preview `flowy init --agterm`, apply with `flowy init --agterm --yes` and restart affected agent clients.
- Check the workspace GitHub account and its issue permissions before starting a feature. Flowy now creates GitHub task issues without a separate confirmation.
- A /flowy-pr-fixer round in progress must be started again (the format of pr/comments.json changed). Comments answered together by one reply before the upgrade can show up once more; approve an empty reply to close them.
- PR comments by others are withheld until their account is listed in `flowy.yaml`, under `review:`, as `review.trusted_authors`, for example `trusted_authors: [{login: alice, id: 12345}]` (the id is in `https://api.github.com/users/<name>`).
- Keep using the same task folder for a PR.
- `flowy-pr-comments` needs a task folder (`features/<feature>/tasks/<n>`) of a registered workspace.
- Add `json` to `commands.unit` (and `commands.integration`) in `flowy.yaml` to enable `red`, e.g. `go test -json {pkgs} -race -short` or `python3 ~/git/flowy/bin/flowy-unittest-json {pkgs}`.

## 0.9.0 - 2026-12-09

- Count Codex and agy (Antigravity) sessions in `cost.md`: readers for their local logs, matched to the spawned session, with `partial` snapshots for unfinished turns.
- Add Codex and agy model prices to `pricing.json`; models without a price show as `unpriced` and the total is marked as a lower bound.
- Extend the cost report with by-provider and by-role tables, coverage, billing labels, and `flowy-cost.py render --sessions` / `--json`.
- Document the cost report and matching rules in `docs/config.md`.

### Upgrade
- none

## 0.8.0 - 2026-12-09

- Add optional, directional `linked_workspaces` configuration in `flowy.yaml`, deterministic resolution via `flowy ws linked_workspaces` (`bin/flowy_links.py`), and `flowy doctor` validation.
- Add `bin/flowy-linked` (`list`, `grep`, `read`, `record`, `context`) for read-only, bounded inspection of linked repositories at pinned local commit SHAs and atomic `<feature>/linked-context.json` evidence recording.
- Integrate cross-repo evidence, unresolved checks, and follow-ups into `flowy-feature`, `flowy-resume`, spec/plan forms, and `docs/config.md`.
- Add spawn ledger keys and shared cost-reader matcher (`bin/flowy-spawn`, `bin/flowy_cost_readers.py`, `bin/flowy-cost.py`).

### Upgrade
- none

## 0.7.0 - 2026-12-09

- Link GitHub issues and PRs on the board: `flowy-state link`, task `issue` field, PR URL/repo validation, and workspace `github_repo` resolution.
- Add `bin/flowy-issues` (`plan` and `create --ok [--parent-only]`) for idempotent native GitHub parent and sub-issue creation with `github.issue_labels` and `github.token_cmd`.
- Render clickable GitHub issue/PR links in `tui/board.py` (`tui/board_links.py`) and add the `u` keybinding to open the selected URL.
- Harden update refresh scheduling and cache writer (`bin/flowy_version.py`, ADR 0014); standardize task naming in ADR 0015.

### Upgrade
- none

## 0.6.0 - 2026-12-09

- Make board state reliable: `state.json` is the single source of truth and `flowy-state` regenerates the `Phase:` line and task table of `state.md`.
- Add `flowy-state sync`: reconciles task and feature stages from PR facts and agterm liveness (`stalled`), preserving manual `testing`/`release-ready` while a PR is open.
- Add `flowy-task-step branch|state|ship`: deterministic task steps used by the coordinator instead of prose state updates.
- Add Claude Code hooks that run `sync` after `git push`/`gh pr create` and mark `stalled` on `SessionEnd`.
- Mark stale tasks on the board and label `failed`, `blocked` and `stalled` stages.
- Add `docs/stages.md`, the canonical stages table; fix the invalid `flowy-state session=` call in `flowy-feature`; step 6 runs `sync` and `phase`.

### Upgrade
- Re-run `flowy init` (or the installer) to link the new hooks.

## 0.5.0 - 2026-12-08

- Add cookbooks for the optional tools: `cookbook/agterm`, `cookbook/revmux` and `cookbook/webrev`.
- Add `docs/runtime.md`: the core runtime (Claude Code alone), the extension points and the step-by-step mapping.
- Add cookbook lines to `flowy doctor`.
- Change the skills to a single Claude Code path with agterm extension points. `flowy-validate` and `flowy-pr-fixer` now have a core path.

### Upgrade
- none

## 0.4.0 - 2026-12-08

- Show a one-line "flowy X is available" notice from a cache in `flowy board|doctor|list|init|workspace`. The cache is refreshed by a detached, time-bounded `git ls-remote --tags origin` at most once a day; the notice appears one run after a new tag is published.
- The notice is silent when stdout is not a terminal, in CI, with `FLOWY_NO_UPDATE_CHECK=1`, or with `"update_check": false` in `~/.config/flowy`.

### Upgrade
- none

## 0.3.0 - 2026-12-08

- Add global and per-workspace multi-provider workflow role configuration (`agents:` in `~/.config/flowy/agents.json` and `flowy.yaml`, plus `--agent-role`) supporting Claude, Codex, and Agy, with a keyboard-driven setup and `flowy doctor` UI.
- Add Agy provider adapter (`adapters/agents/agy`) and multi-provider skill linking (`flowy init --skills-for`).
- Add `flowy resume <feature>` and `flowy features`: save a handoff checkpoint, probe configured accounts in fallback order, and resume in a fresh session using the workspace's configured `agents` role models (`orchestrator` for planning, `runner`/`coordinator` for execution, or provider defaults).
- Add Flowy icon and GitHub social preview assets and refresh README/configuration documentation.

### Upgrade
- Run `flowy init` from the updated Flowy checkout to link new skills (including `flowy-resume`) for your enabled providers and review global workflow roles.
- Optional: run `flowy workspace update <name>` on workspaces where you want to customize workflow role providers/models or add the `runner` role.
- Run `flowy doctor` to verify linked skills, role settings, and effective account sign-ins.

## 0.2.0 - 2026-12-08

- Discover local Claude, Codex, and Agy profiles in `flowy init`. Use the arrow keys to select a primary, Space to check backups, and `-` or `+` to adjust their order.
- Set a separate account order with `flowy workspace add` or `flowy workspace update <name>`. Any workspace account selection replaces the whole global order. `flowy doctor` verifies the effective selections, and `flowy ws effective_agent_accounts` prints them.
- Install a fresh-session guard for `/flowy-feature` so planning starts without prior conversation in context.
- Show pending upgrade steps in `flowy doctor` and provide an annotated-tag workflow for maintainers through `bin/flowy-release`.
- Fix agterm companion launch filenames derived from session names that contain shell characters.

Automatic switching on quota exhaustion remains a separate runtime feature.

### Upgrade
- Run `bin/flowy init` from the updated Flowy checkout to install the fresh-session hook and review the global agent account order.
- To give a workspace its own accounts, run `bin/flowy workspace update <name>`. Skip this step for workspaces that should inherit the global order.
- Run `bin/flowy doctor` to verify the hooks and effective account sign-ins.

## 0.1.0 - 2026-12-07

First versioned release: `flowy version` and `flowy upgrade-notes`.

### Upgrade
- none
