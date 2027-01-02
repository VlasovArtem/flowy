# flowy.yaml reference

One file per workspace: `~/git/flowy/workspaces/<name>/flowy.yaml`. Use `flowy workspace add` to create
it and `flowy workspace update <name>` to edit the setup choices. You can also edit it by hand and commit
in the workspace. Skills read values with
`~/git/flowy/bin/flowy ws <dotted.key>` from inside the service repo.

`name:` is the workspace's name: what `flowy list`, `FLOWY_WS` and `linked_workspaces` use. Without it the name is the
entry name under `workspaces/` (a symlink keeps the name of the link, not of its target). A name matches
`[a-z0-9][a-z0-9._-]*` without `..`; an invalid or duplicated name, or two entries on one dir, resolves to nothing:
`flowy doctor` fails and names the entries (docs/adr/0071).

**Registry.** An entry under `workspaces/` is a folder, a symlink to one, or a pointer file `workspaces/<entry>.path`
holding one line: the workspace dir (absolute or `~/...`). Register a dir outside `workspaces/` with
`flowy workspace add --path <dir>`: it writes `<name>.path` (the `name:` of its `flowy.yaml`, else the folder name) and
adds that dir, never its parent, to Claude `permissions.additionalDirectories`. It refuses, writing nothing, a missing
dir, a dir without `flowy.yaml`, a dir already registered, a name already taken and a repo that already has a workspace.
A pointer whose target is missing, or that does not hold exactly one absolute path, is a broken entry: `flowy doctor`
fails, `flowy list` marks it `broken`, and the other workspaces keep working. Task worktrees of a `.path` workspace are
created in `workspaces/.worktrees/`; a symlinked workspace creates `.worktrees` next to its target.

To move a workspace from a symlink to a pointer, remove the link only (`rm workspaces/<entry>`, never its target), then
run `flowy workspace add --path <target>`.

It holds workflow facts only. Code style and conventions stay in the repo's CLAUDE.md / AGENTS.md;
secret values stay in `.env.*` files next to it (gitignored).

```yaml
version: 1
name: my-service                    # the workspace name (docs/adr/0071); without it, the folder name under workspaces/
repo: ~/code/my-service             # the service repo; worktrees of it resolve to it too

github:
  repo: owner/my-service            # also enables the flowy-feature issue-creation offer and flowy-state link
  token_cmd: gh auth token -u me    # optional: when another gh account is active (see GitHub credentials below)
  issue_labels: []                  # optional (github.issue_labels): list of labels for flowy-issues

trackers:                           # in order; the first whose `match` fits the ticket key wins
  - type: jira                      # adapter: trackers/jira.md (needs the Atlassian MCP server)
    project: PROJ
    site: example.atlassian.net     # optional
    match: '^PROJ-\d+$'
  - type: github                    # adapter: trackers/github.md
    repo: owner/my-service          # default: github.repo
    match: '^#?\d+$'
                                    # [] = ideas only (trackers/none.md)
git:
  base: main                        # PR target
  integration: develop              # optional; never pushed to by the flow
  branch: feature/{ticket}/{slug}
  commit: "{type}({scope}): {ticket} | {summary}"   # optional commit subject; this is the default (see below)

automation:                         # optional; unattended starts of flowy-feature (ADR 0024)
  enabled: false                    # automation.enabled: `flowy automation poll` does nothing unless true
  label: flowy-auto                 # open GitHub issues with this label are the backlog
  max_concurrent: 1                 # most automation runs in progress at once
  start_timeout: 30m                # how long to wait for a started run to register before giving up on it; <n>m or <n>h, default 30m
  interval: 15m                     # period between polls, <n>m or <n>h; the period to put in the scheduler

linked_workspaces:                  # optional; directional direct links to other Flowy workspaces
  - workspace: billing              # registered workspace name under workspaces/<name>/flowy.yaml
    context: event consumers        # optional planning hint

commands:                           # everything the flow runs; nothing else is run
                                    # required checks (see under this block): lint, build, unit, integration, generate
  generate:                         # in order; flowy-validate runs the steps whose `when` globs match a changed file
    - name: openapi
      run: make generate.openapi
      when: ["api/*.yaml"]
      note: free text the fixer reads
    - name: gogen
      pkgs: go generate {pkgs}      # a step with only `pkgs` runs on the changed packages
  lint: make lint                   # a string ...
  unit:                             # ... or {run, pkgs, note}
    run: make test                  # the whole suite
    pkgs: go test {pkgs} -race      # scoped runs; {pkgs} gets the packages, shell-quoted
    json: go test -json {pkgs} -race -short   # optional: the same tests as `go test -json` events (RED step)
  integration:                      # optional
    run: make test.integration
    pkgs: go test -v {pkgs} -count=1 -p 1
    json: go test -json {pkgs} -count=1 -p 1  # optional, as under unit
  build: go build ./...             # fast check before a rerun
  test_one: go test {pkgs} -run {name}    # one test while implementing
  packages: Go packages, e.g. ./internal/foo/...   # how to name a package (text for the agents)

For Flowy's own Python tests, `python3 tests/run-parallel --suite unit` and
`python3 tests/run-parallel --suite integration` are separate blocking checks in CI.
Each discovered `test*.py` module appears in the explicit `UNIT_FILES` and/or
`INTEGRATION_FILES` sets in `tests/run-parallel`. Most modules have one home.
For a mixed module, list its isolated methods in `MIXED_UNIT_TESTS`; integration
runs the remaining methods. Preserve their module and test names. Keep pure,
isolated decisions in unit tests. Put tests that launch a CLI or subprocess,
use Git or sockets, or drive a Textual app in integration. Update the inventory
when adding a test file, and keep `tests/test_runner_selection.py`'s coverage
check passing. The expensive board UI files are listed in `ALL_ONLY`:
`--suite integration` leaves them out, `--all` or naming a file runs them. For new decision branches, exercise real decision code with small
state fixtures and mock only external adapters. An integration test should name
the real boundary interaction it verifies. The runner's unqualified command and
`--all` run every test.

permissions:                        # added to the allowlists of Claude companions (flowy-spawn --profile); the `test_one`, `unit` and `integration` commands are added automatically (flow actions: implementer, fixer; spawn: also coordinator, without the first-word fallback of an unsafe `test_one`)
  implementer: ["Bash(go build *)", "Bash(go test *)"]
  fixer: ["Bash(go build *)"]
  coordinator: []
  reviewer: []

agents:                             # role -> provider, model, effort (optional)
  planner:         {provider: claude, model: claude-opus-5-5}   # plans: specs, plan, task plans, analyze; the session you start /flowy-feature in
  orchestrator:    {provider: claude, model: claude-sonnet-5-5}  # runs the tasks: the fresh session after planning (falls back to `coordinator` when unset); `runner` is an alias
  coordinator:     {provider: claude, model: claude-sonnet-5-5}
  implementer:     {provider: claude, model: claude-sonnet-5-5}
  fixer:           {provider: claude, model: claude-sonnet-5-5}
  escalation:      {provider: claude, model: claude-opus-5-5}   # fixer after ESCALATE / --model opus
  decider:         {provider: claude, model: claude-sonnet-5-5} # decides questions and blocks of a coordinator task
  plan_reviewer:   {provider: claude, model: claude-sonnet-5-5} # plan and task-plan review (subagents of the planner)
  plan_approver:   {provider: claude, model: claude-opus-5-5} # approves plans under an away grant (claude only)
  code_reviewer:   {provider: claude, model: claude-sonnet-5-5} # fast and standard code review; `reviewer` is an alias
  verifier:        {provider: claude, model: claude-sonnet-5-5} # checks merged critical/major findings (falls back to code_reviewer when unset)
  reviewer_heavy:  {provider: claude, model: claude-opus-5-5}   # heavy review
  second_reviewer: {provider: codex, model: "", effort: high}   # standard and heavy; none to skip
  judge:           {provider: jev, model: jev-1.14.0, yes: 0.7, no: 0.3, fallback: claude, fallback_model: claude-haiku-5-5}
                                   # flowy-judge; key_env: TYPESAFE_API_KEY (default)
  spec_lint:       {provider: claude, model: claude-haiku-5-5}   # flowy-spec-lint (claude | codex | agy | none)
  stats:           {provider: claude, model: claude-haiku-5-5}   # flowy-stats suggest (claude | none)

tick:                               # optional
  companion_layout: standard        # standard | tui: the task companion shows tail of tick.log, or the task page (docs/runtime.md#coordinator-engine)
  ci: true                          # false: skip the ci step (a repo without CI)
  max_fixes: 3                      # integer 1 to 10, default 3: fixes a failed check gets in the coordinator's flow (see below)
runtime: auto                       # auto (agterm companions when inside agterm, else harness subagents) | agterm | harness
                                    # FLOWY_RUNTIME overrides it per shell; see docs/runtime.md
review:
  default: standard                 # fast | standard | heavy (the plan's risk tier can raise it)
  engine: auto                      # auto (use revmux if on PATH, else builtin) | revmux | builtin
  revmux:                           # optional overrides when engine resolves to revmux
    profiles:                       # flowy review level -> revmux --profile
      fast: focused
      standard: comprehensive
      heavy: expert
    followup_profile: final         # profile used on follow-up fix rounds (r2+ with --range)
    verify_fast: false              # pass --no-verify on fast reviews unless true
    auto_exit: 3s                   # TUI auto-exit delay when running in a TTY
    no_tui: false                   # true to always pass --no-tui
    args: []                        # extra CLI flags passed to revmux (e.g. ["--stagger-delay=5s"])
    fallback_model: auto            # auto | none | <executor>/<model>[:<effort>]; reruns the lenses of a missing non-Claude reviewer (never codex)
  trusted_authors: []               # optional; accounts whose PR comments the fixer may act on besides the PR owner:
                                    # [{login: alice, id: 12345}, {login: ci-bot, id: 678}] (see Trusted authors)
trust:                              # optional; checked by `flowy doctor`
  mode: report                      # report | enforce; no effect before #273
  network: []                       # host names such as example.com or *.example.com; no effect before #273
cleanup:                            # optional; removal of merged tasks' leftovers (see Cleanup)
  delete_worktree: false            # true | false; anything else is reported and read as false
  delete_local_branch: false
  delete_remote_branch: false
  auto: false                       # for the board's automatic pass
  interval_minutes: 10              # minutes between automatic passes
  disposable: [__pycache__, "*.pyc", .pytest_cache, .ruff_cache, .mypy_cache, node_modules, .venv, build, dist, target]
                                    # glob patterns of ignored files that may go with a worktree
engine: coordinator                 # optional; coordinator (default) | model; tick is read as coordinator: who runs a task (see Task runner below)
planning:                           # optional; flowy-feature steps 3.4, 4b and 5 (defaults shown)
  rounds:    {low: 0, medium: 2, high: 3}   # plan review -> revise rounds; delta review from round 2
  reviewers: {low: 0, medium: 1, high: 2}   # parallel plan reviewers, one lens each
  analysts:  {low: 0, medium: 1, high: 2}   # task-plan analysts after flowy-analyze (script, always runs)
  max_parallel_tasks: 2   # agterm: tasks running at once (flowy-feature step 5; the coordinator reads it, 2 when not set, also outside agterm); the core path always runs one
adr:
  dir: docs/adr                     # optional; default: the first of docs/adr, docs/adrs, docs/decisions,
                                    # docs/architecture/decisions, doc/adr, adr, documentation/adr (bin/flowy-adr)
budget:
  default_usd: 15                   # per feature; the orchestrator stops at default_usd x stop_factor
  stop_factor: 1.5
read_guard:
  max_lines: 300                    # 0 turns the hook off
  models: [opus, sonnet]            # sessions whose model name contains one of these
board:
  stale_after: 30m                  # optional; s|m|h|d; the board flags implementation/ai-review tasks with a dead session older than this as stale? (display only); press `u` on the board to open the selected issue/PR URL
```

`flowy.local.yaml` beside `flowy.yaml` may hold one key, `repo`, which overrides `repo:` above on this device (a clone in another folder). A missing or empty `repo` there uses `flowy.yaml`; any other key or an unreadable file is a `flowy doctor` FAIL. `~` is expanded and a relative path is read from the workspace folder. Keep the file out of git.

**Fix limit.** `tick.max_fixes` (integer 1 to 10, default 3; anything else makes `flowy-state init` refuse to build the coordinator's flow config) is read when a flow starts and stored in the flow config as `max_fixes`; `max_actions` is 40 plus 6 for every unit above 3. N fixes for failed checks allow up to N+1 check rounds: a targeted recheck is part of its fix and does not use up the count, review fixes are not counted, CI fixes are. The flow ends `failed` with `validation limit: <check>: <first failing test and message>` (the test part only when known; `gate` names its failed checks, `ci` is `ci`) when a check still fails after the Nth fix. A check that fails the same after a fix stops earlier ([ADR 0045](adr/0045-stop-when-a-check-fails-the-same-after-a-fix.md)). When a CI fix leaves the commit unchanged, the `ci` step reruns the failed GitHub Actions jobs once per task attempt instead of reporting the same failure again; a second unchanged failure stops the task ([ADR 0055](adr/0055-rerun-failed-ci-jobs-once-on-an-unchanged-head.md)). A changed setting applies to the next flow; a continued flow keeps its stored value.

**CI step.** `tick.ci: false` (bool, default `true`) makes the coordinator's flow go from `ship` straight to `signoff` or `final`, with no `ci` step; use it for a repo without CI. It is read and stored in the flow config as `ci: false` when a flow starts; a continued flow keeps its stored value. An open `ci` step reads the setting when it starts and, with `false`, reports `ci-passed` without asking GitHub. A feature with `engine: coordinator` reads it at `flowy-state init`, like `tick.max_fixes`. An invalid value refuses a new flow; an open `ci` step then prints a warning and watches CI. Local checks and the gate still run before `ship`; nothing remote checks the PR.

**Away review rounds.** `planning.approval_rounds` is the number of away review rounds (`flowy away review`) a feature may fail before it gets the label `plan-failed` and the developer approves.

**Task runner.** `engine` chooses who runs a task: `coordinator`, the default, runs the whole feature in one coordinator process ([ADR 0057](adr/0057-run-each-feature-in-one-coordinator.md), [coordinator.md](coordinator.md); `flowy coordinate <feature>` starts it), or `model` (a coordinator session). `tick` is the removed third engine (the `tick.*` keys below stay: the coordinator's flow reads them): a workspace or global `engine: tick` (or `planning.runner: tick`) is read as `coordinator` with one warning on stderr, and `flowy workspace update <name>` rewrites it. `flowy ws engine` prints the effective value, `coordinator` when no level sets it. `flowy-state init` stores the workspace's engine as `engine` in `state.json` when it creates the feature. The engine of an existing feature and of each of its tasks comes from `state.json` only (`bin/flowy_engine.py`); a later change of the setting never moves a started feature, and a feature without a stored engine (made before the setting) behaves as `model` unless a task has `runner: tick`. `flowy-state <feature> engine coordinator` moves an idle feature (every task `todo`, `merged`, `released` or `closed`, with no claim, open flow or live action) to the coordinator: it builds the coordinator block and fills missing `depends` from `1_plan.md`; otherwise it refuses and names the first other task. The coordinator cap is `planning.max_parallel_tasks`, else 2, stored at `init` in agterm and headless alike. `flowy coordinate` refuses any feature whose stored engine is not `coordinator`, or that has none (exit 2): a second writer would race `flowy-state`. `planning.runner` is the old name of `engine`: it is still read with a warning, and `flowy workspace update <name>` rewrites it. The budget stop: above 1.5 x the feature's `budget_usd` (a fixed factor, not `default_usd` or `stop_factor`; no stop when it is not set), or when the cost cannot be read, only tasks the developer requested start, and a `budget` need is raised ([runtime.md](runtime.md#coordinator-engine)). `tick.companion_layout` (default `standard`; `tui` shows the task page, see [runtime.md](runtime.md#coordinator-engine)) chooses what the task's parent session in agterm runs; any other value fails `flowy ws` validation.

## Global settings and `flowy config`

Whitelisted settings can also be set once for every workspace in the global file `$XDG_CONFIG_HOME/flowy/config.yaml` (default `~/.config/flowy/config.yaml`; [ADR 0049](adr/0049-global-settings-and-engine-key.md)). Per key the workspace `flowy.yaml` wins over the global file, which wins over the default. A missing global file means no global values; an unreadable or malformed one makes every command that reads it exit non-zero naming the file. Keys outside the table are ignored by readers.

| Key | Type | Allowed | Default |
|---|---|---|---|
| `cleanup.delete_worktree` | bool | true, false | false |
| `cleanup.delete_local_branch` | bool | true, false | false |
| `cleanup.delete_remote_branch` | bool | true, false | false |
| `cleanup.auto` | bool | true, false | false |
| `cleanup.interval_minutes` | int | >= 1 | 10 |
| `coordinator.pr_poll_seconds` | int | >= 30 | 120 |
| `coordinator.merge_task_prs` | bool | true, false | false |
| `leader.required_checks` | list | check names | empty |
| `leader.keep_awake` | bool | true, false | true |
| `engine` | enum | model, tick, coordinator | coordinator |
| `sessions.need` | enum | on, off | on |
| `sessions.need_timeout_seconds` | int | >= 60 | 900 |
| `planning.max_parallel_tasks` | int | >= 1 | 2 |
| `planning.approval_rounds` | int | >= 1 | 2 |
| `limits.new_tests_per_task` | int | >= 1 | 12 |
| `limits.slow_tests_per_task` | int | >= 1 | 2 |
| `runtime` | enum | auto, agterm, harness | auto |
| `board.stale_after` | duration | `^[0-9]+[smhd]$` | 30m |
| `tick.max_fixes` | int | 1 to 10 | 3 |
| `tick.companion_layout` | enum | standard, tui | standard |
| `tick.ci` | bool | true, false | true |

`coordinator.pr_poll_seconds`: while a task PR is open, the coordinator polls the open task PRs at this interval (at least 30 s and at most 86400 s; at least two `gh` calls per open PR: `gh pr view` and one `gh api graphql` per page of review threads) and starts the dependent task when one is merged.

`coordinator.merge_task_prs`: off by default. When true, the coordinator marks a task PR ready and squash-merges it (`--match-head-commit`) into the recorded feature branch, never into `git.base`, only when the PR is open with that base, checks passed (`none` is not passed), no unresolved review thread and no `CHANGES_REQUESTED`; the task flow is `done` at stage `pr-review` with no open action, request or need; the head is the one the flow finished with; the review left no open critical or major finding and did not stop at its round limit; and the ship gate does not ask for a draft. A missing fact means no merge. The rule is checked at each poll; one merge attempt per head commit, and a failed ready or merge is notified. See ADR 0084.

`leader.required_checks`: check names every PR into `git.base` must pass before `flowy lead` merges it, added to the base branch's GitHub rules or protection; a list (`flowy config set leader.required_checks "ci, lint"`). `leader.keep_awake`: `flowy lead run` keeps the Mac awake (`caffeinate -di`) while a run is active. Roles `leader` (Sonnet) and `advisor` (Opus) are set like other roles in `agents:` or the global roles file.

Need sessions: when a task of a coordinator feature stops (`stop-<n>-a<k>`), the coordinator starts one read-only headless `orchestrator` session for that raise (tools `Read`, `Grep`, `Glob` only) when `sessions.need` is `on`. The session returns `retry` (with an optional note) or `escalate`; the coordinator applies it. A task gets at most 2 need sessions; `sessions.need_timeout_seconds` is the time limit of one, and `sessions.budget_usd.orchestrator` caps its cost. No session starts, and the need goes straight to the developer, when `sessions.need` is `off`, the PR was closed unmerged, the stop has no stored flow to resume, a `budget` need is open or the cost is above the budget stop, the plan approval is held, the stop reason is `developer required`, or the provider cannot limit the session to read-only tools. The developer answers on the board with `retry` (free text is a retry with that text as the note), `close task <n>` or `leave it`; the coordinator applies the answer with no model session.

`engine` (who runs a task, see Task runner below) replaces `planning.runner`; the old key is still read (workspace `engine` > workspace `planning.runner` > global `engine` > `coordinator`) with a deprecation warning on stderr.

```
flowy config list                         every key with its effective value and source (global | workspace | default)
flowy config get <key>                    one effective value
flowy config set <key> <value>            change one level: --global or --workspace <name> (default: the workspace of the current repo)
flowy config unset <key>                  remove the key from that level; prints "not set" when it was not set
```

`set` validates the key and the value and leaves the file unchanged on an error; it changes only the named key (comments and other keys stay), takes a lock (waits up to 5 s) and replaces the file atomically. `flowy ws <key>` prints the effective value for the keys of the table. A global `cleanup.auto: true` is the recorded approval of automatic cleanup for every workspace that does not set `cleanup.auto: false`; `flowy config set --global cleanup.auto true` prints a notice saying so. The coordinator also runs this pass for merged tasks at each PR poll and at wrap-up.


**Feature branch.** With `github.repo` set and 3 or more tasks that are not `closed`, the first task creates `epic/<feature>` from `git.base` (an existing one is used when it shares history with `git.base`), and all tasks (also those with dependencies) base on it; an explicit stacked base (a dependency branch) stays. With fewer tasks there is no feature branch and task PRs go into `git.base`; a recorded feature branch is kept whatever the count becomes. A task whose base already names `epic/<feature>` (plan or `state.json`) creates it too, whatever the count. When the first task merges, `flowy-state <feature> sync` runs `bin/flowy-feature-pr <feature-dir>`, which opens one draft feature PR from it into `git.base`. While a task is unmerged the body has `Part of #<parent>` and a checklist of the task issues, never `Closes`. Once every task is merged it rewrites the body with the `Closes #` lines and marks the PR ready (when `1_plan.md` has `## Tasks` rows that are not registered yet, the body is `Part of #<parent>` and `Closes #<n>` per task issue, never `Closes #<parent>`, and `pr_issues` lists the task issues only; `flowy-issues` creates issues only for registered tasks and prints `task <n>: skip (not registered)` for the others), and you merge it; a task added or reopened after that turns it back into a draft. Each run also writes the commit status `flowy/feature-complete` on the branch head (`pending` while a task is unmerged, `success` when all are merged; a failed write is ignored, and a direct push leaves it stale until the next run). To block an early merge, require the status check `flowy/feature-complete` in Settings > Branches on `git.base` (the branch the feature PR targets; task PRs target `epic/<feature>` and never get the status, so do not require it there). A required check applies to every PR into `git.base`, and only the feature head gets the status: for any other PR (a hotfix) post it on that PR's head, e.g. `gh api repos/<owner>/<repo>/statuses/<sha> -f state=success -f context=flowy/feature-complete`, or merge as an admin that bypasses the rule. When the feature PR is merged early (task unmerged, branch head unchanged) the run raises the need `feature-pr-merged-<pr>` listing the issues to reopen and prints `FEATURE-PR-SKIP`. A failure prints `FEATURE-PR-FAILED` and never fails the sync. `flowy-state <feature> release` waits for that merge, refuses while the feature PR is not opened yet, and refuses when the branch holds commits the merged PR does not; `close` closes the open feature PR (and deletes the branch with `--delete-branch`). Without `github.repo` nothing changes.

In `commands`, `lint`, `build`, `unit`, `integration` and each matching `generate` step are required before ship: `flowy-task-step ship` pushes only when each has a full pass on HEAD, and `flowy-task-step gate` reports the missing ones. An empty command (missing, `""` or `{}`) is not required. A check with only `pkgs` is reported as `no run command`: add `run`. A tick fix-round recheck of a check with both `run` and `pkgs` (`unit`, `integration`) passes the touched and previously failed test modules to the `pkgs` form (scope `narrowed`, at most 12 modules, else the full command); the gate step then runs any check without a full pass in full (ADR 0063).

`flowy doctor` and `flowy-analyze` check each command without running it: a quote, `|`, `&&`, `;`, `$(`, a backtick or `(` (in the part before the first `{` for `{pkgs}`/`{name}` commands, else anywhere) breaks the allow rule built for it, so put such a one-liner in a tracked script (e.g. `scripts/build.sh`) and name that. The tick itself grants only `Bash(<first word> *)` for such a command, and no rule when it has no usable first word (a warning goes to stderr). A relative path or bare name must be tracked on the `git.base` branch (a script that is only untracked or staged is missing from a task worktree) or, for a bare name, be on PATH. An absolute path is not tracked: it must not point into a repo checkout or a `.worktrees` folder, which change or are removed. A failure prints `FAIL <key>: <problem> - <fix>` and exits 1; an empty or malformed entry, or a repo where git cannot answer, prints a `WARN` and leaves the exit code unchanged.

- `when` is matched against the files changed since the merge base with `origin/<base>`: `*` also crosses `/`, and `**/` matches zero or more folders. A `generate` step without `when` is always required; one with only `pkgs` is required only when its `when` matches.
- A full `unit` or `integration` run of `flowy-run` (not one over packages, and no other check) takes a lock shared by all workspaces of the user, so two suites do not slow each other down (ADR 0062). It waits up to `FLOWY_RUN_LOCK_WAIT` seconds (default 900 for `unit`, 1800 for `integration`) and then runs anyway; the lock file is `$FLOWY_RUN_LOCK` (default `${XDG_CACHE_HOME:-~/.cache}/flowy/integration.lock`). The wait is reported on stderr and in the log, the reported duration leaves it out, and a lock that cannot be used never fails the check. A suite that calls `flowy-run integration` itself does not wait for its own run. A test file or shard over its time budget only prints `WARN ... over budget` outside CI; with `GITHUB_ACTIONS` set it fails (ADR 0052).
- With a task folder, `flowy-run` records each of these checks and the tree it ran on in `<task-dir>/validate/results/` (`<step>.json`; for a step that also has `run`, a run over some packages goes to `<step>.narrowed.json` and does not count as a full pass; for a step with only `pkgs`, the package run is the full run and counts).
- A `generate` step must change nothing when rerun on the final code: a run that changes files does not count.
- `commands.unit.json` / `commands.integration.json` (optional) is a command that prints the tests' events as `go test -json` does: one JSON object per line with `Action`, `Package`, `Test` and `Output`; `{pkgs}` is replaced by the shell-quoted packages. `flowy-run` and the gate ignore the key. Red also reads plain `cargo test` output: a Rust workspace sets `json: cargo test -p {pkgs} --no-fail-fast`, where `{pkgs}` is the crate from the nearest `Cargo.toml`; a Rust test panic is a plain failure, an `ignored` test counts as missing, and output in no known format is `RED-UNJUDGED unreadable output`. Test names are `pkg.Class.test` (Python), `pkg.TestName` (Go) or `crate::mod::test` (Rust). A Python repo that uses `unittest` sets `json: python3 ~/git/flowy/bin/flowy-unittest-json {pkgs}`, where `{pkgs}` are test module names (`tests.test_foo`) and the runner puts the working directory on the import path. It prints `Action` `run|pass|fail|skip` per `Class.method` (with `Package` the test module), adds `FailureKind` `assert` (AssertionError, NotImplementedError) or `error` (any other exception, or any failure in `setUp`, `setUpClass` or `setUpModule`) to a failure, prints a `build-fail` event for a module that cannot be imported, and exits 0 when all tests pass or are skipped, else 1. `flowy-task-step red --kind unit|integration [pkgs...]` runs it before the code exists and judges the plan's new tests of that kind, printing one line: `RED-OK` (the new and changed tests fail for the right reason and the `keep` rows pass, exit 0), `RED-INVALID <build|error|regress|passes|missing> [name]` (a new test passes, is missing or crashes, a build or setup error, or an existing test or a `keep` row breaks; exit 1), or `RED-UNJUDGED <reason>` (no json command, no new tests, no packages, unreadable output, a failing exit without a failing test, ...; exit 3). After the verdict and its details it prints the duration of the new tests: `duration <s>s total, <n> tests`, a `WARN slow test` line per new test over 2 s and `WARN slow total` over 10 s (fixed, not configurable), or `duration unavailable` when the output has no timing (`flowy-unittest-json` adds `Elapsed`, seconds, to each final test event; plain cargo output has none); the verdict and exit code do not depend on them. It writes no state and no check result; its log is in `<task-dir>/validate/logs/`.

**Lean Claude sessions and the budget cap.** Claude sessions of `flowy-spawn` (not `--top`) and `flowy-action` start with `--strict-mcp-config --mcp-config '{"mcpServers":{}}'`, `--disable-slash-commands` and `--tools <names>` from the table in `bin/flowy_claude_tools.py` (keyed by spawn profile and tick action kind). A profile whose brief loads a skill (`coordinator`) keeps slash commands; a profile whose `permissions.<profile>` names an `mcp__` tool keeps the user's MCP config; a profile without an entry (`custom`) and `--top` sessions keep the flags of before. `--bare` is never passed. Tick actions `decider`, `tests`, `review` and `verify` run with `FORCE_PROMPT_CACHING_5M=1`, also under agterm. `sessions.budget_usd.<role>` (a number > 0) adds `--max-budget-usd` to headless sessions of that role (`code_reviewer` and `verifier` use `sessions.budget_usd.reviewer` of the same file when their own key is not set there); The need session (ADR 0083) always gets `--tools Read,Grep,Glob` without MCP or slash commands, and `sessions.budget_usd.orchestrator` caps it. A session ended by the cap is recorded as `budget cap reached` (in `tick.log` or `coordinator.log`) and a tick flow stops `failed` without the retry. See ADR 0054.

## Cleanup

`flowy-state <feature> cleanup --dry-run [--json]` shows what would be deleted for `merged` and `released` tasks. It deletes nothing. `cleanup --expect <hash>` removes the task worktrees, then the local and remote task branches (see [Task worktrees](runtime.md#task-worktrees)), and `epic/<feature>` once the feature PR is merged into `git.base`, and writes `<feature>/cleanup.log` (see [stages](stages.md#facts-that-move-state)). `cleanup --status` records the cleanup status. With `auto: true` the running board cleans every `interval_minutes` (default 10) without a confirmation (see [stages](stages.md#facts-that-move-state)). Settings come only from this `cleanup:` section, with no per-feature override.

A branch is listed as `delete` only when its PR is merged in `github.repo` from that branch into `epic/<feature>`, `git.base` or a chain of merged task PRs, its tip is in the PR head, and it is not protected (`git.base`, `git.integration`, `main`, the recorded feature branch, the default branch, GitHub protection; the recorded feature branch is protected from task cleanup only and is cleaned itself once its PR is merged into `git.base`), checked out in a worktree that stays, used by an open PR or by an unfinished task, and no agent of its task is running (unknown liveness counts as running). Anything that cannot be checked is `blocked`.

The keys `cleanup.delete_worktree`, `delete_local_branch`, `delete_remote_branch`, `auto` and `interval_minutes` may also be set globally (`flowy config set --global ...`); per key the workspace value wins over the global one over the default. A global `cleanup.auto: true` approves automatic cleanup for every workspace that does not set `cleanup.auto: false`. `cleanup.disposable` stays workspace only. An unreadable global file makes `flowy-state cleanup` exit 1 naming the file; the board shows it as a cleanup warning.

## Shared and local files

A feature folder can be committed and continued on another device (another home directory, another clone path). Shared files hold only portable facts; machine values live in the ignored `state.local.json` ([ADR 0076](adr/0076-shared-and-local-feature-data.md)), and paths in shared records are written as tokens ([ADR 0077](adr/0077-portable-paths-in-records.md)).

| Shared | Local (ignored) |
|---|---|
| `0_specs.md`, `1_plan.md`, `adr/`, `tasks/<n>/0_plan.md`, `reviews/` | `state.local.json`, `flowy.local.yaml` |
| `state.json`, `state.md`, `events.jsonl`, `answers.jsonl`, `findings.jsonl` | `.run/`, `inbox/`, `outcome/` |
| `result.md`, `review.md`, `log.md`, `pr-body.md`, fixer notes | `validate/logs/`, `visual/` |
| `validate/results/`, `cost.md`, `cleanup.log` | `cost/*.json`, `*.lock`, `*.tmp` |

The `.gitignore` of a workspace ignores the local files:

```
**/state.local.json
flowy.local.yaml
**/.run/
**/inbox/
**/outcome/
**/validate/logs/
**/visual/
**/cost/*.json
*.lock
*.tmp
```

`flowy workspace add` writes it from `examples/workspace.gitignore`; `flowy workspace update <name>` adds the missing lines to the `.gitignore` of an existing workspace. `flowy doctor` fails on a local file that is tracked or not ignored in a workspace that is in a git repo.

`flowy.local.yaml` sits beside `flowy.yaml` and holds only the key `repo:` (`~/...` or absolute). It wins over `repo:` of `flowy.yaml` on this device. Any other key, or an unreadable file, is a `flowy doctor` `FAIL`.

```yaml
repo: ~/src/my-service
```

**Path tokens.** Shared records store `$WORKTREE/...` (the task worktree), `$REPO/...` (the service repo), `$FEATURES/...` (the features folder of the workspace), `$FLOWY/...` (the flowy engine) and `~/...` (any other path under the home directory). The longest root wins, only at a path boundary; paths outside these roots (`/tmp`, `/opt`) stay as they are. A token is text to read, not a path to open. A validation result of another device counts when its command is equal raw or after normalization.

**Agent-written notes.** `flowy-portable check <feature>` prints `file:line` of each absolute home path in shared text files and exits 1. `flowy-portable fix <feature>` rewrites them, except in `0_specs.md`, `1_plan.md`, `tasks/*/0_plan.md`, `adr/` and `reviews/`, which it only reports. `flowy-analyze` fails on such a path in specs, ADR drafts and open plans.

**Already committed local files.** Run `git rm --cached <path>` (add `-r` for a folder) for each path `flowy doctor` names, then commit. The files stay on disk.

**Secrets.** Shared logs (`log.md`, `cleanup.log`, `events.jsonl`, `validate/results/`, fixer notes) can contain what a command printed. Scan them before you push, for example `git grep -n -I -E 'token|secret|password|BEGIN [A-Z ]*PRIVATE KEY' -- features/`, and never commit `.env.*` files.

**Second device.** A pulled feature is foreign: it can be read, but nothing starts until `flowy-state <feature> adopt` runs in a terminal (not in an agent session). `adopt` shows the kept approval, open requests, active flows and ready tasks and asks for a typed confirmation; an approval given by AI is dropped. A started task continues only when its last work was shipped. A task continues on a second device only when its `shipped` event was logged by the tick flow (`flowy-tick-step`); a task of a coordinator or model-runner feature must be shipped and finished on the device that ran it.

## GitHub credentials

`flowy gh [--task-dir DIR] <issue|pr|repo ...>` runs the GitHub CLI under the account of the workspace that owns the work. Supported verbs: `issue view|list|create|edit`, `pr view|list|create|checks`, `repo view`. Workflow prompts, `flowy-issues`, `flowy-task-step ship`, `flowy-pr-comments` and `flowy-pr-post` use this resolution; state close, `flowy-state cleanup`, board sync and `flowy doctor` still use the legacy `token_env` / `resolve_gh_env` handling and are covered by a follow-up. `github.token_cmd` is the only setting involved.

- **Owner precedence:** a task or feature artifact (`--task-dir`, or the feature directory a script passes) selects its registered workspace first; then `FLOWY_WS`; then the workspace of the current checkout or worktree. The artifact owner never changes the repository or the working directory: the caller still picks the target with `-R`, a PR URL, or the repo it runs in. A bare PR number runs against the caller's own checkout, so pass the saved PR URL, or run in the task's recorded service repo.
- **Token command:** `github.token_cmd` is a shell command evaluated for each invocation, privately, from the registered service checkout (its working directory), never from a worktree or the caller's directory. Its output becomes `GH_TOKEN` for that one `gh` process only. Flowy never exports it to sessions, companions or launchers, and the global `gh` login is left unchanged.
- **Targets:** configured credentials apply to github.com only (including SSH remotes that resolve to it). A host flag, a non-github.com repository reference or remote is refused. Only the supported built-in commands run: `auth` and `extension` commands are not exposed.
- **Absent setting:** when `github.token_cmd` is not set in a resolved workspace, `gh` runs natively with the ambient login, environment, arguments and exit status unchanged. `flowy gh` itself needs a registered workspace, `FLOWY_WS` or `--task-dir`; the standalone-checkout fallback (a checkout no workspace registers) applies only to scripts that opt in: `flowy-task-step ship` and `flowy-pr-post`.
- **Failures are safe:** a workspace that cannot be found, a failing, timed-out or empty token command, an unsupported host and similar problems exit with an error that names the workspace and never prints the token. A configuration error never falls back to the ambient account.
- **Check:** a read-only GitHub access check in `flowy doctor` is planned as a follow-up.

## Trusted authors

`review.trusted_authors` lists the accounts, besides the PR owner, whose PR comments the PR fixer may act on (ADR 0026). The PR owner counts only when it is the account the workspace acts as. Everyone else is withheld.

- **Both values must match.** An entry is `{login: <name>, id: <number>}`. A comment author matches only when the login (ignoring case) and the numeric id are both the same, so a renamed or re-registered account does not inherit trust. The id must be a positive integer; `true` and `"123"` are refused.
- **Bots** are listed the same way. The `[bot]` suffix of the login is optional (`ci-bot` matches `ci-bot[bot]`). A bot that is not listed is withheld.
- **Default:** empty. Without the key, only the PR owner's comments are used.
- **Find the id:** open `https://api.github.com/users/<name>` and copy the `id` field. For a bot, use `https://api.github.com/users/<name>[bot]`.
- **Checked by `flowy doctor`:** a `trusted_authors`, `trust` or `review` value of the wrong shape is reported as `FAIL`, and `trust.mode: enforce` is noted as not applied yet.

`trust.mode` and `trust.network` are accepted and checked, but have no effect before #273. The list is in effect: `flowy-pr-comments` hands the fixer only the comments of these accounts and of the PR owner. It needs a task folder of a registered workspace, and refuses any other folder.

**What this does not protect yet.** The withheld text is kept in `<workspace>/trust/<feature>/` for you (`flowy-pr-comments --show <pr> <task-dir>`). Until #273, an agent running as the same user can still read it, on disk under `trust/` and through GitHub. The terminal check of `--show` is a guard against mistakes, not a protection.

## Linked workspaces

`linked_workspaces` declares optional, directional direct links from the current workspace to other registered Flowy workspaces (`workspaces/<name>/flowy.yaml`). Links are not transitive or recursive. Each entry is a mapping with `workspace` (required) and optional `context` (a short planning hint).

`flowy doctor` validates every declared link (checking entry shape, duplicates, self-links, unknown workspaces, and that each linked `repo` is an existing git repository with at least one commit) and exits 1 with an actionable `FAIL` for any broken link while keeping other valid links usable. `flowy ws linked_workspaces` prints the resolved links and diagnostics as JSON.

During planning, `bin/flowy-linked` provides read-only inspection against committed git objects at a pinned SHA (never reading uncommitted files or running network commands):

- `flowy-linked list [--ws <dir>] [--json]` — list usable linked workspaces and diagnostics
- `flowy-linked grep <workspace> <pattern> [--rev <sha>] [--path <relpath>] [--json]` — bounded search at a commit SHA
- `flowy-linked read <workspace> <relpath> [--rev <sha>] [--start N] [--end M] [--json]` — bounded file read at a commit SHA
- `flowy-linked record <feature-dir> --kind citation|unresolved|follow-up ...` — atomically record citations (`workspace`, `SHA`, repo-relative path/line range), unresolved checks, and cross-service follow-ups into `<feature>/linked-context.json`
- `flowy-linked context <feature-dir> [--json]` — read `<feature>/linked-context.json`

When `<feature>/linked-context.json` exists, `flowy resume` preserves it under `linked_context` in `<feature>/.run/resume-handoff.json` across both initial resume and planning-to-execution handoff refreshes.

## Agent accounts

`flowy init` runs an interactive inline setup wizard on a terminal (or runs non-interactively with `--yes`). It detects installed `claude`, `codex`, and `agy` CLIs and their local logins (the default profiles, active `CLAUDE_CONFIG_DIR` and `CODEX_HOME`, folders named `~/.claude-*` and `~/.codex-*`, alternate homes named `~/.agy-*` containing `.gemini/antigravity-cli`, and profiles already named in Flowy configuration), asks which agents to enable globally, configures global workflow role defaults (`~/.config/flowy/agents.json`) with inline provider and model autocompletion, and lets you choose which agents receive Flowy skill links. All global settings are overwritten by workspace configuration in `flowy.yaml`.

Init saves the global account order in `~/.config/flowy/accounts.json` and global workflow role defaults in `~/.config/flowy/agents.json` (or under `$XDG_CONFIG_HOME/flowy/`). They apply to every existing and future workspace unless overridden in the workspace's `flowy.yaml`. Existing saved entries are loaded as the current global choices. In non-interactive mode, existing selections and explicit flags (`--claude-account`, `--codex-account`, `--agy-account`, `--agent-role`, `--skills-for`) determine the result.

Any account under a workspace's `agent_accounts` replaces the entire global order for that workspace. For example, a workspace with only a primary Claude account uses just that account. The first entry per provider is primary and the rest are backups. The provider order is Claude, Codex, then Agy.

```yaml
agent_accounts:
  claude: ["~/.claude-work", "~/.claude-work-backup"]
  codex: ["~/.codex-work"]
  agy: ["~/.agy-work"]
```

Use `flowy workspace add` for a new workspace or `flowy workspace update <name>` for an existing one. Both use the same account selector. Update shows current settings and previews the YAML before saving. To restore inheritance, choose the global order in the prompts or use `--inherit-agent-accounts`. Repeat each provider's flag in primary-to-backup order to set it explicitly:

```sh
flowy workspace add \
  --claude-account ~/.claude-work --claude-account ~/.claude-work-backup \
  --codex-account ~/.codex-work --agy-account ~/.agy-work
```

The same account flags work with `flowy init` for the global order. Pass `none` as a provider's sole flag value to clear it. Selectors can be `default`, an absolute path, or a path starting with `~/`. Selecting `default` uses that CLI's default profile.

Claude directories are selected through `CLAUDE_CONFIG_DIR` and Codex directories through `CODEX_HOME`. An Agy backup is a separate home directory. Sign in there first with `HOME="$HOME/.agy-work" agy`. Agy's check uses `agy usage --json` and requires v1.5.22 or later. Each sign-in is managed by its CLI.

`flowy doctor` reports local discovery and checks each workspace's effective account order. An unavailable selection makes doctor fail and names the workspace. An unavailable unselected profile is informational. `flowy ws effective_agent_accounts` prints the resolved order as JSON. Separate profiles can still use the same underlying account or quota.

`flowy init` links Flowy skills into Claude's profile skills folder, Codex's `~/.agents/skills`, and Agy's `~/.gemini/antigravity-cli/skills` in the selected home. It also links skills for alternate Claude and Agy profiles it finds. A resume launch ensures the chosen account has links for the engine and current workspace.

## Resume a feature

Pause the previous agent, including any scheduled retry, and run from the service repo or its worktree:

```sh
flowy resume ANON-8587_company-media-spend-cap
flowy resume ANON-8587_company-media-spend-cap --agent=codex
flowy resume ANON-8587_company-media-spend-cap --agent=codex_1
flowy resume ANON-8587_company-media-spend-cap --agent=codex --planner-agent=claude
```

By default Flowy checks accounts in the workspace's effective order. Each check sends a small generic prompt from a temporary directory to see whether the account can answer. The check can use a small amount of quota and does not include feature or repository data. Flowy starts the first ready account. An explicit selector checks only that account, with no fallback to another one. The bare provider name selects its primary, and suffixes `_1`, `_2`, and so on select its backups in order. Use `flowy resume --list-agents` to see valid selectors or `--dry-run` to see the candidate order without contacting providers.

Before checking accounts, Flowy saves `<feature>/.run/resume-handoff.json` with the persisted feature state, coordinator and task references, and a Git checkpoint. The new session reads the latest artifacts and reconciles the recorded phase with the live branch, review and PR state. It uses harness mode to keep delegation in the selected session. Chat history stays with the original CLI. Work saved only in that conversation still needs to be brought over manually. If every check fails, the handoff stays on disk. A later interruption in the new session can be handled by calling `flowy resume` again.

`flowy features` lists active feature folders in the current workspace. The zsh completion for `flowy resume` uses that list and completes `--agent` and `--planner-agent` from the workspace's configured accounts.

### Choosing the agent

**Codex permissions.** Flowy starts Codex sessions, companions and judge and spec-lint subprocesses with `-s danger-full-access -a never`. They can access the filesystem and network with the permissions of your account and run commands without approval. Use only in trusted workspaces. The readiness probe stays read-only. This leaves your global Codex settings and existing sessions unchanged.

- `--agent=<selector>` moves the whole flow to that account's provider: the top session and the roles it starts.
- `--planner-agent=<selector>` chooses the account for the planning phase and the `planner` role only. It defaults to `--agent`; `--agent` applies to every other role, `orchestrator` included. `--orchestrator-agent` is the old name of the same flag; both with different values are a usage error.

Both accept the selectors printed by `flowy resume --list-agents`. Their values are saved in the handoff and reused by the next resume; a flag overrides only its own saved value. The order is:

| Agent for | First one that is set |
|---|---|
| planning | `--planner-agent` (or `--orchestrator-agent`), saved `planner_agent` (a handoff saved with `orchestrator_agent` is still read), `--agent`, saved `agent`, the workspace's account order |
| execution | `--agent`, saved `agent`, the workspace's account order |

An unknown, empty or no longer configured selector, or one whose provider has no adapter or installed CLI, stops the resume with exit 2 before any provider call. After every planning resume, on any provider, Flowy saves the execution checkpoint and starts a fresh execution session on the `orchestrator` model when the planning session exits successfully and the plan is approved with task plans ready. The planning session itself hands over to no one. If the planning session fails, or the plan is not approved or not ready, no second session starts. If the execution session fails to start or fails, `flowy resume` returns its result and the execution checkpoint stays for the next `flowy resume`. Without `--agent`, and when neither phase has a flag or saved selector, execution prefers the planner's account; otherwise it follows the execution order above.

The session gets `FLOWY_AGENT` (execution selector) and `FLOWY_PLANNER_AGENT` (planning selector; `FLOWY_ORCHESTRATOR_AGENT` is set to the same value for old tools, and is read only when `FLOWY_PLANNER_AGENT` is not set), each only when set, and agterm companions inherit both. While they are set, `flowy ws agents.<role>` applies them:

- An overridden role takes `models.<provider>`, else the provider's default model for that role, and drops `effort`. A role with no model for the provider is an error. A `model` set for another provider is not reused.
- A role already on that provider keeps its settings, with `models.<provider>` taking precedence over `model`.
- `none` roles stay `none`. A `jev` judge under a non-Codex selector, a role that does not permit the provider, and a `second_reviewer` without a model for it keep their configured provider; `flowy resume` prints `kept <role>: <provider> (does not permit <X>)` on stderr. `--dry-run` lists the overridden and kept roles for each phase that has a selected account; with no execution selector, only the execution candidates are printed, without role lines.
- A Codex selector also moves a `jev` judge to Codex and uses the Codex reviewer model for a second reviewer without a Codex model. The judge and spec lint report errors without retrying on another provider.
- For other selectors, `flowy-judge` and `flowy-spec-lint` run on the chosen provider first. If that fails, they try the configured provider with `fallback_model`, then `fallback`, and print `fallback <judge|spec-lint>: <from> -> <to>`. `flowy-spec-lint` defaults `fallback` to `claude`; `flowy-judge` uses it only when configured.
- `flowy-review` with the revmux engine picks `review.revmux.profiles_by_agent.<provider>.<fast|standard|heavy|followup>`. Without that key, codex uses `codex-only`, claude uses `claude-only`, and other providers use the level's profile; precedence is `profiles_by_agent`, then the provider default, then `review.revmux.profiles`. An unknown Codex profile fails the review. Other providers, claude included, fall back to the level's profile.

`flowy doctor` and `flowy init` ignore both variables. Without the flags or saved values, nothing changes.

Limits:

- Resumed sessions use the harness runtime, so the override reaches skills that read `flowy ws agents.*`, harness delegation and agterm launches.
- `flowy-spawn --headless` supports only `claude`. With a non-Claude override it exits 2, `flowy resume` warns before launch, and the skill uses the harness's own delegation.
- A backup account such as `codex_1` selects its profile for the top session. Spawned companions get the provider but use its default profile. Subprocesses of the top session, such as `codex exec` in `flowy-judge` and `flowy-spec-lint`, inherit its environment and so use the backup profile.

### Resume models

`flowy resume` uses the workspace's configured `agents` roles without separate resume-model settings: `planner` for planning and `orchestrator` (then `coordinator`) for execution, including any per-provider `models` map on those roles.

Codex and Agy use a stronger model for specifications, planning, and decomposition, then a lower-cost model for implementation, validation, and review. A feature whose tasks are already in progress resumes directly on the execution model. When the planner saves an approved plan, task plans, and the next step as `run task 1`, exit the planning CLI. Flowy then opens a fresh execution session, starting with the same account. Pending approvals keep the handoff from starting.

When the selected provider has no matching role model configured, Flowy falls back to these defaults (or the Claude profile default for Claude):

| Provider | Planning | Execution |
|---|---|---|
| Codex | GPT-6.2 Astra | GPT-6 Luna |
| Agy | Gemini 4 Neon (XHigh), then Carbon (High) or Hydrogen (XHigh) if unavailable | Gemini 4 Hydrogen (Medium) |

The readiness check uses the same model as the session it would launch. This lets Flowy account for model-specific quota or plan availability. `flowy resume --dry-run <feature>` shows the phase and candidate models.

## Providers (`adapters/agents/`)

`flowy workspace add` writes every built-in workflow role under `agents`. Interactive `flowy workspace update <name>` shows those roles and adds missing entries. A layer that sets `orchestrator` and no `planner` is legacy: its `orchestrator` is read as the `planner` and its run role is its `runner`, else the other layer's, else `coordinator`. The wizard and `--agent-role` save such a layer as `planner` plus `orchestrator` with the models in use before, and never write `runner` or an `orchestrator` without a `planner`. `flowy doctor` warns about a legacy layer with an Opus `orchestrator`.

**Roles.** `planner` (Opus) plans; `orchestrator` (Sonnet) runs the tasks; `runner` is a read alias of `orchestrator` (`agents.runner` reads the same settings; with both set, `orchestrator` wins). Files are never rewritten when read. `reviewer` is a read alias too: in each layer (global or workspace) it fills `code_reviewer` and `verifier` where the layer does not set them, never `plan_reviewer`; a workspace `reviewer` wins over a global `code_reviewer` and `verifier`, and `agents.reviewer` reads `code_reviewer`. `verifier` falls back to `code_reviewer` when no layer sets it. `code_reviewer` is fast and standard code review, `reviewer_heavy` is heavy code review and the security lens, `plan_reviewer` is read by the planner for its subagents. A headless subagent runs on the model of its role: `flowy ws agent_model.<role>` prints the family (`opus`, `sonnet`, `haiku` or `fable`) of the role's Claude model (`model` for provider `claude`, else `models.claude`), and a pinned version is reduced to its family, not honoured. The roles are `implementer`, `fixer`, `escalation`, `code_reviewer`, `reviewer_heavy` (also the security-reviewer), `second_reviewer`, `verifier` and `plan_reviewer`. When it prints nothing (role unset, no Claude model, or a model without a family) the agent frontmatter applies. Setup saves `code_reviewer` plus `verifier`, never `reviewer`; `--agent-role reviewer:<provider>[:<model>]` sets both. See [ADR 0069](adr/0069-reviewer-roles.md).

**Upgrading.** Run `flowy init` once to link the new `plan-reviewer`, `code-reviewer` and `verifier` agents (it removes the dangling `reviewer.md` link), then restart open sessions. Where only `orchestrator` is set (workspace `flowy.yaml` or `~/.config/flowy/agents.json`), set `planner` to that model and `orchestrator` to a Sonnet model, then restart the board and any open orchestrator sessions. Custom role entries stay in the file. To edit a single role without the wizard, use `--agent-role ROLE:PROVIDER[:MODEL]`.

| Workflow roles | Provider choices |
|---|---|
| `planner`, `orchestrator`, `coordinator`, `escalation`, `reviewer_heavy`, `plan_approver` | Claude |
| `plan_reviewer`, `code_reviewer`, `verifier`, `reviewer` (alias) | Claude, Codex or Agy. The plan subagents of `plan_reviewer` always run on Claude: with another provider they use the role's `models.claude`, else Sonnet. |
| `decider` | Claude, Codex or Agy |
| `implementer`, `fixer` | Claude, or Codex when its companion can reach the agterm message socket |
| `second_reviewer` | Claude, Codex, Agy, OpenAI, or `none` |
| `judge` | Claude, Codex, Agy, or TypeSafe Jev |
| `spec_lint` | Claude, Codex, Agy, or `none` |
| `stats` | Claude or `none` |

`agents` configures workflow roles and their models (also used by `flowy resume`). `agent_accounts` configures the account fallback order used by `flowy resume`. Agy and Codex can resume a feature independently of their companion roles.

The workflow role wizard uses keyboard model suggestions and supports custom model IDs. `flowy doctor` checks saved role providers and rejects invalid model or effort values, including terminal key sequences. Catalog suggestions do not establish model access or quota. Resumed sessions run in harness mode using the selected provider and phase model. They keep the feature workflow but use the current harness's tools for delegation and approvals. Standalone checks such as `flowy-judge` and `flowy-spec-lint` use their configured providers unless [`--agent`](#choosing-the-agent) is set.

| Provider | What runs | Roles | Notes |
|---|---|---|---|
| `claude` | a Claude Code session (`claude --model ... --permission-mode auto --allowedTools ...`) | all | Cost is tracked in `cost.md`. |
| `codex` | a Codex CLI session (`codex -s danger-full-access -a never -m ...`) | reviewers, `decider`; implementer/fixer possible | The CLI can access the agterm socket. Reviewer briefs still use files. Cost is read from its session logs ([Cost](#cost-costmd)). |
| `agy` | a sandboxed Antigravity CLI session | reviewers, `decider`, `judge`, `spec_lint` | Writes findings through the file named in the brief, without agterm messages. Cost is read from its transcripts ([Cost](#cost-costmd)). |
| `openai` | one Responses API call with the brief, CLAUDE.md/AGENTS.md, plan, specs and diff | reviewers only | Needs `OPENAI_API_KEY` (or `FLOWY_OPENAI_KEY_ENV`); writes the file named on the brief's `OUTPUT:` line. Takes `RANGE:` and `ACCEPTED:` lines for delta rounds. |
| `none` | nothing | `second_reviewer` | The review skips the second reviewer. |

A new provider is one executable in `adapters/agents/<name>`: it gets `<brief> <model> <effort> [allowed tools...]`
and prints the shell line that starts the agent. With `FLOWY_HEADLESS=1` (set by `flowy-action`, with `FLOWY_TASK_DIR`) the line must run one job without a terminal and then exit.

## Cost (`cost.md`)

`flowy-cost.py render <task-or-feature-dir> [--sessions] [--json]` writes `cost.md` from the snapshots in `cost/*.json`. `--sessions` adds a table with one row per session. `startup` in a snapshot is the first request's input plus cache-write tokens (the session's startup size); the `--sessions` table shows it as `Startup`, `n/a` when the snapshot has none. `--json` prints `total`, `by_step`, `by_provider`, `by_role`, `by_model`, `sessions`, `coverage`, `before_bind` and `uncounted` instead of the path of `cost.md`. The by-step table of `cost.md` has a `Cache hit` column after `Cache read`, and each `by_step` row in `--json` has `cache_hit`: `cache_read / (input + cache_write_5m + cache_write_1h + cache_read)` as a percent (a whole percent in `cost.md`, one decimal in `--json`); a row with no input-side tokens shows `-` in `cost.md` and `null` in `cache_hit`.

All dollars are **API-equivalent**: tokens times the prices in `pricing.json`. The `Billing` column is `subscription` for a Codex session whose log names a plan other than `api`, `API-equivalent` otherwise, and `mixed` for a row that combines both.

**What a session is charged for.** A session started by `flowy-spawn` counts in full. A session that links itself by printing a `FLOWY-BIND` line counts from its first request when it was started for that one feature: `/flowy-feature` or `flowy resume` first, nothing else asked before the line, and one feature bound. Any other such session counts from its `FLOWY-BIND` line; its snapshot holds the rest in `before_bind`, and `cost.md` shows it as `Left out`, outside the total. Snapshots written before this change are not rebuilt.

**Phases.** The `flowy-feature` skill prints `FLOWY-BIND=<features>/<feature> step=<s>` for `specs` (after creating the folder), `plan` (step 2), `decompose` (after plan approval) and `orchestrator` (before the first task). A request counts in the step of the last bind line at or before its timestamp. A session with two or more distinct steps writes `cost/<session>.<step>.json` per step (and no `<session>.json`), so `cost.md` lists each step as its own row and the total is unchanged; a session with one step, a bind to an unknown step, or one started by `flowy-spawn` (`FLOWY_TASK_DIR`) with no mapped subagent keeps the single `<session>.json`. `cost/<session>.requests.jsonl` holds one row per Claude request: `ts`, `phase`, `model`, `input`, `output`, `cache_read`, `cache_write`, `usd` (null for an unpriced model), `agent` (`main`, the subagent type, or `unknown`) and `tools` (tool names only; no prompt text, arguments or output). `cost/*.json` readers do not read it.

**Subagent steps.** A subagent transcript whose `.meta.json` `agentType` is mapped counts in its own step and role: `implementer`, `template-implementer` → `implement` / `implementer`; `fixer` → `validate-fixer` / `fixer`; `pr-fixer` → `pr-fix` / `fixer`; `code-reviewer`, `security-reviewer` → `review` / `code_reviewer`; `verifier` → `review-verify` / `verifier`. A session with 2+ steps writes `<session>.<step>.json` files (no `<session>.json`); the parent's first step keeps `startup`. A file made only of mapped subagent requests has `role` and `"subagent": true`. A missing, unreadable or unmapped meta (`locator`, `plan-reviewer`, `general-purpose`) leaves the requests in the parent's step. Coverage counts a split session once; in By role, `own / spawned + k subagent` shows sessions that reach a role only through subagents.

**Explain.** `flowy-cost.py explain <feature-dir>` is read-only: it changes no file. For each session in `cost/` and `tasks/*/cost/` it prints the step, role, requests, average and maximum context, and the cost split into input, cache read, cache write (5m + 1h) and output (tokens and $); the parts add up to the session total. Subagents are listed apart from the main transcript, per agent type (`unknown` when `meta.json` is missing or unreadable). A model without a price shows its tokens, `unpriced` as its $, and the total is marked `partial`. Only the requests the snapshot counted are explained (the `FLOWY-BIND` window); when the total differs from the snapshot `usd`, the snapshot value is printed beside it as `differs from snapshot`. A session with no transcript is listed by id with its snapshot cost (`transcript missing`), one of another provider as `not explained (<provider>)`; a folder with no snapshot prints `no sessions`, a folder that does not exist exits 2. The output ends with the orchestrator cost, the task cost and their sum. It shows no message text, tool input, command argument, file path or tool result from a transcript.

**Explain: wake-ups, tool kinds, compactions.** For each session `explain` also lists the wake-ups of the main transcript in time order: time, reason, requests, $, and the context of the first and of the largest request, then totals per reason. A wake-up starts at a prompt record. A record with `origin.kind` is read first: `human` is `user`, `task-notification` is `task`, `peer` is `agent`, anything else (such as `auto-continuation`) is `other`; this holds for a `queued_command` attachment too and wins over `isMeta`. A record without origin starts nothing when it is `isMeta`, a compact summary or a tool result; otherwise the first one is `start` and later ones are `user`. A request belongs to the last wake-up at or before its time, none means `start`; a wake-up with no request is not listed. Cost per tool kind: a request's $ is divided equally between its tool calls; `Bash` is named by a fixed list of flowy programs (`Bash:flowy-state` and so on), any other command is plain `Bash`. Requests with no tool call are `text-only` replies; kinds plus text-only add up to the main transcript cost. Compactions inside the window are listed with the time and the context of the last request before and the first after. Cache rewrites are requests with 50,000 or more cache write tokens (5m + 1h): time, tokens and $, main and subagents. None of this prints message text, command arguments, paths or tool results.

**Backfill.** `flowy-cost.py backfill <feature-dir>` splits each old feature-level `orchestrator` snapshot (written before phases) whose transcript still exists into `cost/<session>.planning.json` (requests before the split point) and `cost/<session>.orchestrator.json` (from it on), then removes `<session>.json`. The split point is the first line of the feature's `events.jsonl`, else the first task start in `state.json`. The two files add up to the old snapshot (tokens, `messages`, `usd` within 1e-4); `startup` and `before_bind` go to `planning`, `spawn`, `partial` and `event` to both, and the rows of `<session>.requests.jsonl` get their `phase`. A session is left unchanged and listed with its reason: `no transcript`, `no split point`, `phase files` (it already has phase snapshots) or `sum differs` (the transcript no longer matches the snapshot). Safe to rerun; the exit code is 0.

**revmux.** `render` from the command line also writes one snapshot per finished review round, from the archive in `<task>/.run/revmux/`. The Claude finders are priced from their recorded usage. Synthesis, verify and the Codex finder have only a token total there: `cost.md` lists them as `Not counted`, and the total is then a lower bound.

**New model prices.** The same `render` fills in snapshots that were `unpriced` when written, once `pricing.json` has the model.

**Codex and agy.** Their logs are read only by `render` from the command line (which `flowy-task-step ship` also runs), not by the cost hook.

- Codex: the `rollout-*.jsonl` files under `sessions/` in the spawn's `CODEX_HOME`, else the default one.
- agy: the transcripts under `.gemini/antigravity-cli/` in the spawn's `HOME`, else the current one. Transcripts have no working directory, so it comes from `cache/conversation_metadata.json` and `history.jsonl` (best effort). Subagent conversations, linked by the sender of their first message, are summed into the parent.

**Matching rule.** A log belongs to a spawned session when the working directory is the same and the log starts 0 to 120 s after the spawn. If several spawns fit, the one with the same brief (hash of the first prompt) wins. The check covers the spawns of every feature in the workspace. If it stays ambiguous, or several logs fit one spawn, no snapshot is written or updated: a spawn that already has one keeps it and is still counted, one without shows as `untracked`.

**`partial`.** The snapshot is `partial` while the last turn has no final answer (for agy, also when a subagent transcript cannot be read). Its usage is counted as it stands; a later `render` reads the log again if it changed.

**Coverage.** Per provider, over the spawned sessions (custom commands excluded):

| Key | Sessions |
|---|---|
| `spawned` | started by `flowy-spawn` |
| `counted` | with a snapshot that has tokens |
| `priced` / `unpriced` | counted, with every model priced / at least one model without a price |
| `partial` | counted, with a `partial` snapshot |

**Prices.** Codex and agy models match `pricing.json` by exact name. agy thinking-level suffixes have their own entries at the base model's price (assumed). Claude Haiku 5.5 requests with a prompt over 100,000 tokens use the higher `long_context` rates; this is decided per request. Long-context rates of Codex and agy models are not applied. `codex-auto-review` has no price. A model without a price is `unpriced`, never $0, and the total is then marked as a lower bound. A snapshot written as unpriced stays unpriced after you add the price, as long as its log does not change; for Codex and agy, delete `cost/<spawn>.json` and render again. `render` cannot rebuild it if the source log was archived or removed, so keep a backup of the file until it is rebuilt.

**Board.** The board's feature cost sums the same snapshots, so it matches the total in the feature's `cost.md` after `render <feature-dir>`, until the snapshots change again: a task `render` (also run by ship) or the end of a Claude session does not rewrite that file. Rounding can differ by a cent.

## Judge (`bin/flowy-judge`)

Cheap yes/no or pick-one checks for scripts and skills:

```sh
flowy-judge "<question>" --context <file>... [--true "<what yes means>" --false "<what no means>"]
flowy-judge --choice low,medium,high --criteria high="auth, money" "<question>" --text "<text>"
```

It prints `yes <p>`, `no <p>` or `unsure <p>` and exits 0, 1 or 2 (`yes`/`no` at the `yes` / `no`
thresholds; in between is `unsure`). On any error it answers `unsure`, after trying `fallback`.
Every judgement goes to `<task>/judge.log`. Used today by the test-first check (flowy-task) and the
template prefilter (flowy-templater); in both, only `yes` saves work and `no`/`unsure` fall back to
the normal decision. The judge never unlocks an outward action.

| Provider | Calls | Notes |
|---|---|---|
| `jev` | TypeSafe Jev, `POST https://api.typesafe.ai/v1/systemone` (Noul for yes/no, Choice for pick-one) | Needs `TYPESAFE_API_KEY`; sends the context to TypeSafe; 32k tokens per question (context is cut at ~100k characters). |
| `claude` | `claude -p` on a small model, no tools | Default. Runs with `--strict-mcp-config`: no MCP server is loaded, and there is no opt-in. |

## Spec lint (`bin/flowy-spec-lint`)

`flowy-spec-lint <feature-dir> [--provider P] [--model M]` asks a cheap model (default Haiku, no tools) to check
`<feature-dir>/0_specs.md` (without its `## Spec lint` section) for vague ACs, missing cases and conflicting ACs,
at most 10 findings (ADR 0009). It prints one line per finding (`kind ref: text | fix: ...`) and writes
`spec-lint.json` on success. Exit 0 no findings (or `SKIP`), 1 findings, 2 error. Config is
`agents.spec_lint` in `<feature-dir>/../../flowy.yaml`, else in the current workspace; providers are `claude`, `codex`, `agy` and `none`.
The claude provider runs with `--strict-mcp-config`, so no MCP server is loaded and there is no opt-in.
When the model answered but every finding was invalid, the line is `PASS no valid findings (N dropped)`. `FLOWY_SPEC_LINT_TIMEOUT` (seconds, default 180) falls back to 180 when it is not a positive number.

In a workspace with `design.reference`, a fixed rule adds findings of kind `visual` without the model: an AC that says the result matches, looks like or is identical to a mockup, reference, design, Figma export or screenshot, or makes a visual comparison a manual or PR step, and has no `screen <name>: diff ≤ <score>` check. It also runs with `provider: none`, and the model prompt gets one more line for the kind. Without `design.reference` the rule does not run and the prompt is unchanged.

## Analyze rules (`bin/flowy-analyze`)

`flowy-analyze` checks the Files table of each open task plan (stage not `merged`, `released` or `closed`) for missing rows, before any task runs. The built-in rule: a `new` numbered ADR (`<adr dir>/<NNNN>-<slug>.md`) needs the row `<adr dir>/README.md` when that index exists; a miss is a FAIL.

Test count budget: an open task plan with more rows in "Tests first" than `limits.new_tests_per_task` (default 12) is a FAIL: `FAIL task <n>: <count> tests in 'Tests first' (limits.new_tests_per_task <limit>); write fewer tests or add a 'Test budget reason:' line`. A `Test budget reason: <text>` line in the plan turns it into `WARN ...; reason: <text>`; the text must be non-empty, and a placeholder (`-`, `n/a`) keeps the FAIL. An invalid `limits.*` value prints `FAIL flowy config: ...` naming the key. 

Cost column: the "Tests first" table may end with a `Cost` column (`unit`, `integration` or `ui`; found by its header name, case and backticks ignored; the Kind column is read as before). An unknown or empty cost is `FAIL task <n>: 'Tests first' row <#> (<test>) has Cost '<x>'; only unit, integration or ui is allowed`. More than `limits.slow_tests_per_task` (int, default 2) rows of cost `ui` or `integration` together is `FAIL task <n>: <count> ui/integration tests in 'Tests first' (limits.slow_tests_per_task <limit>); write cheaper tests or add a 'Test budget reason:' line`; a valid `Test budget reason:` line turns it into a WARN, as for the count budget. A plan without a Cost column only gets `WARN task <n>: 'Tests first' has no Cost column ...`; the slow-test budget is not checked. A row of cost `integration` or `ui` must say what only a real interaction proves: its Scenario starts with `Boundary: <the interaction>` (for example `Boundary: a Git fast-forward in a real repo`). Without it, or with `n/a`, `-`, `none` or another placeholder, it is `WARN task <n>: 'Tests first' row <#> (<test>) is <cost> but its Scenario names no real interaction ...`. A WARN, not a FAIL, so plans written before this check stay valid; a `Test budget reason:` line does not replace it, and plans without a Cost or Scenario column are not checked.

AC map: `WARN task <n>: 'Tests first' row <#> (<test>) names no AC` for a row without an AC id, and `WARN task <n>: <AC> has <count> tests in 'Tests first' (more than 2)` for an AC with more than 2 rows; both only warn and never change the exit code.

Visual rules (only in a workspace with `design.reference`): a visual AC (`screen <name>: diff ≤ <score>`) is a FAIL when it names a screen not in `design.screens`, when the screen is in no task's `screens`, when the screen has no `max_score`, or when the AC score is below the screen's `max_score` (the gate would pass a result that misses the AC). A task whose Files rows match `design.paths` and whose front matter has no `screens` is a FAIL (`screens: none` opts out). A visual AC needs no row in "Tests first"; a task whose ACs are all visual and has no row needs `red: none`.

Red judgeability: without a `json` command for `unit` or `integration`, analyze warns once per task, naming the rows red cannot judge.

A workspace adds its own rules in `<ws>/flowy.yaml` (the feature folder is `<ws>/features/<feature>`):

| Key | Meaning |
|---|---|
| `when` | glob over repo-relative paths of the Files rows; Python `fnmatch` semantics, `*` also matches `/` |
| `kind` | `new`, `changed`, `deleted` or `any` (default `any`) |
| `need` | repo-relative path that must also be in Files (any kind); `{dir}` is the matched row's folder, `{name}` its file name |
| `level` | `warn` (default) or `fail` |
| `why` | optional text shown in the line |

When a row matches `when` and `kind` and no row equals the expanded `need`, the task gets `WARN task <n>: <row> needs <need> in Files (<why>)` (a `FAIL` line with `level: fail`), once per task and needed path. A row equal to its own `need` never triggers the rule. WARN lines are for the planner to check and never block a task; use `level: fail` only for a rule that is always true. Config errors are FAIL lines `flowy.yaml analyze.rules[<i>]: ...`; the other rules still run.

```yaml
analyze:
  rules:
    - {when: "cookbook/*/*.md", kind: new, need: "{dir}/README.md", why: "a new cookbook page is listed in its README"}
```

### Routing lists

`routing.sensitive_paths` and `routing.developer_paths` (lists of non-empty strings, [ADR 0074](adr/0074-rule-based-routing-of-plan-approvals.md)) are matched with `fnmatch` against the entries of `## Paths` in `1_plan.md` (`*` also matches `/`). Each list replaces its defaults; an explicit empty list matches nothing. A path on `sensitive_paths` keeps the plan from route `leader` (a plan_approver may approve it); a path on `developer_paths` routes it to `developer`. A malformed value routes `developer` and `flowy-analyze` FAILs naming the key.

| Key | Default |
|---|---|
| `routing.sensitive_paths` | `*state*`, `*config*`, `*schema*`, `*flowy.yaml`, `*auth*`, `*settings*.json`, `*migrat*` |
| `routing.developer_paths` | `.claude/settings*.json`, `*/.claude/settings*.json`, `*perm*` |

### Guard markers

A repo test can declare what its files must not contain with a comment line in `tests/**/*.py`:

```python
# flowy-guard: forbid=flowy_flow in=bin/*,adapters/* except=bin/flowy_flow.py level=warn
```

`forbid` (a literal) and `in` (comma-separated globs of guarded files) are required; `except` (globs) and `level` (`warn` default, or `fail`) are optional. When a task plan's Files has a new or changed row matching `in` and not `except` (a `deleted` row never matches), and one line of the plan mentions both the file (path or file name) and the literal, `flowy-analyze` prints `WARN task <n>: <file> is forbidden to contain <literal> by the guard <test file>:<line>; a plan line names both` (`FAIL` with `level=fail`). A malformed marker is a FAIL line `flowy-guard: <file>:<line>: <why>`; the other checks still run. A repo without markers is unaffected.

`flowy-analyze --backtest <features-dir>` (run in the repo) applies the built-in rule and the rules of the `flowy.yaml` one level above `<features-dir>` to every `tasks/<n>/0_plan.md` under it, with no stage gating. It prints `<feature> task <n> <rule> <need> <verdict>` per finding (`<rule>` is `adr-index` or `rules[<i>]`), then `backtest: <k> plans, <c> catch, <f> false-alarm, <u> unknown`, and exits 0 (2 when the folder is missing or the cwd is not a git repo). `catch`: the task's merged PR changed the needed path; `false-alarm`: the merge exists and did not change it; `unknown`: no `pr` in `state.json` or no `Merge pull request #<pr> ` commit in the local history (squash and rebase merges). It reads local git history only, no `gh`. The result for the flowy workspace is in `docs/analyze-backtest.md`.

## Statistics suggestions (`bin/flowy-stats suggest`)

`flowy-stats suggest --ws-dir <dir>`, or `s` on the board's Statistics screen, asks the `stats` role model (default
Haiku, no tools, no MCP servers) how to lower cost and resource use. It runs only on request. The model gets the
statistics as numbers and fixed keys only: no titles, names, paths or block reasons. The answer is shown as plain
text and nothing is applied. Exit 0 with the answer, else 1 with the reason. Config is `agents.stats` in the
workspace's `flowy.yaml`, else in the global `agents.json`; providers are `claude` and `none`.
`FLOWY_STATS_TIMEOUT` (seconds, default 120) falls back to 120 when it is not a positive number.

## Design (`design`)

Workspace-only section of `flowy.yaml` for comparing the app with a design reference. `flowy doctor` validates it.

```yaml
design:
  reference: {html: docs/ade/design.html}   # or {pngs: docs/ade/reference/}; exactly one
  size: 1100x720                            # points, captured at scale 2
  paths: ["ui/**", "tui/**"]                # optional
  max_score: 0.05                           # optional; unset = report only
  out: target/visual/{screen}               # optional; this is the default
  screens:
    work:
      reference: {select: "#p-task", before: "document.getElementById('t-task').click()"}   # or {png: <file>}
      app: scripts/visual/capture.sh work {out}   # or {url: ..., select: ..., before: ...} or {html: ..., select: ..., before: ...}
      size: 1100x720        # optional override
      max_score: 0.05       # optional override
```

- `reference`: `html` (a page; screens capture an element with `select`) or `pngs` (a folder). With `pngs`, a screen without `reference` uses `<pngs>/<screen>.png`.
- `size`: `WxH`, needed when a capture uses a browser. `max_score`: a number from 0 to 1; a screen value wins; unset means scores are only reported. `out`: default `target/visual/{screen}`.
- `app`: a command that writes the PNG to `{out}`, or a mapping with `url` or `html`, plus `select` and `before`. Capture commands are trusted like `commands`: they come only from the workspace `flowy.yaml`.
- Paths are relative to the repo (worktree) root.

`flowy-visual run <screen>|all [--out dir] [--json]` captures both images for each screen, checks that they have the same size and prints `<screen> diff=<score>`. Exit 0 when every score is at or below `max_score` (or none is set), 1 when one is above it, 2 when a capture fails, a screen is unknown or there is no `design` section. With `all`, a failing screen does not stop the others. `--out` puts the images under `<dir>/<screen>/`; `--json` prints the entries instead of the lines. Run `flowy-visual setup` once for Pillow, Playwright and Chromium.

The score is the share of content tiles that differ. Both images are cut into tiles of 32 px (a last strip under 8 px joins the tile before it). A tile that is one colour on both sides is not content when the colours differ by at most 8 of 255; otherwise it is a content tile. A content tile differs when its mean difference stays above 8 after the app image is shifted by up to 4 px in x and y; pixels the shift moves out of the image are ignored. Tiles that differ get a red outline in `diff.png`, drawn on the greyed reference. The number is higher than a pixel share, so choose `max_score` from a first `run`. `flowy-visual compare --metric pixels` gives the old score, the share of pixels that differ by more than 16.

See [writing references](design.md).

## Commit subject (`bin/flowy-commit-msg`)

`git.commit` is the template of every commit subject the flow makes (test commit, task commit, review fixes, PR-review fixes). Placeholders: `{type}` (`test`, `feat`, `fix`, ...), `{scope}`, `{ticket}` (the key, or the feature's short name without a ticket) and `{summary}`. Default: `{type}({scope}): {ticket} | {summary}`. An empty scope drops `({scope})`, an empty ticket drops `{ticket}` and the separator after it. An unknown placeholder is an error (exit 2). The skills call `flowy-commit-msg --type T --scope S --ticket K --summary X` and never compose the subject themselves; the script is the single place that applies the template. Example for a Jira repo that wants no scope: `commit: "{ticket} {type}: {summary}"`.

`automation:` turns on `flowy automation poll`, a one-shot command that an external scheduler runs (there is no daemon). `start_timeout` and `interval` are durations written `<n>m` or `<n>h` (for example `30m`, `2h`); `start_timeout` defaults to 30m. `interval` is the period to configure in the scheduler: for example the cron line `*/15 * * * * PATH=/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin FLOWY_WS=<name> ~/git/flowy/bin/flowy automation poll`, or a launchd job with `StartInterval` 900 (the same 15m period in seconds) and `EnvironmentVariables` setting `FLOWY_WS` to the workspace name and `PATH`. Poll needs a workspace (`FLOWY_WS=<name>` or `--workspace <name>` before `poll`), and `PATH` must let it find `yq` and `gh`; cron's default `PATH` usually lacks Homebrew. A run started by poll records `origin: automation` in its `state.json`, skips plan approval and appends a summary to `<workspace>/automation/log.jsonl`. Questions still go through needs, and PRs stay drafts.

## Workspace skills

`workspaces/<name>/skills/<skill>/SKILL.md` is linked into `~/.claude/skills` by `flowy init`, for
service-specific steps (for example calls against the service's API or DB). Its scripts go in
`workspaces/<name>/bin/`; add that folder to the skill's `--allow` list when it spawns companions.

## `flowy-state` on a coordinator feature

For a feature whose stored engine is `coordinator`, only its coordinator writes `state.json`. Each writing `flowy-state` command (`task`, `stage`, `phase`, `feature`, `link`, `orchestrator`, `need`, `answer`, `done`, `request`, `request-done`, `release`, `sync`) runs as today up to its write, so a bad argument prints the same message and exits with the same code, and no input is written. The input is then checked with the coordinator's own rules (`flowy_step.step`, nothing is saved): a value it would reject (a title with a newline or over 2000 characters, `orchestrator` without a session, a missing flow config) exits 2 with its message, and a refusal it would give exits 1 with its reason, before anything is queued. Then the command writes an input into `<feature>/inbox/` ([coordinator.md](coordinator.md) section 2), starts `flowy-coordinator` detached when no coordinator holds `coordinator.lock`, and waits for `outcome/<id>.json`. An answer to a need that a flow waits for is an `answer` input. Read-only commands (`show`, `events`, `wait`, `check-msg`, `close --dry-run`, `cleanup --dry-run`) still read `state.json`.

- Wait: `FLOWY_STATE_WAIT` seconds (default 30; a value that is not a number above 0 means 30). The `flowy-state sync` hook of other commands can therefore wait up to that limit, and may start a coordinator.
- Outcome `ok`: the output and exit code of the command. Refused: the reason on stderr (without prefix, like the refusals of `release` and `done` today) and exit 1.
- No outcome in time: exit 124. The message names the input, says it is queued and that the command must not be run again (a second `request` would be a second request), and points to `flowy-state <feature> show` and `coordinator.log` in the feature folder. The input stays in the inbox and is handled when a coordinator runs. If the coordinator cannot be started, the message names `coordinator.log` and the command exits 1; the input stays queued.
- `answer`: the input id is fixed by the question, so the first answer wins, as for polled needs. A second answer, while the first is queued or after it was handled, exits 1 with `need <id> is already answered` (the reason of a refused first answer is added). A model feature overwrites the answer instead.
- `request` prints the id the coordinator gave (`r<seq>`), or `ok` when no request was recorded (a `start-task` that starts the task at once).
- `task <n> ...` for an unregistered task creates it (stage `todo`), as today. `pr=` and `issue=` with an empty value remove the field.
- `sync` becomes a feature-wide `sync` input; `--pr-states FILE` is checked as today and then ignored (the coordinator polls PRs). `sync <task>` checks the task as today (`unknown task <n>`, exit 2) and is then refused with exit 1: scoped sync is not available. A released or closed feature prints `ok` and writes nothing.
- `init` of a feature that exists changes nothing except `--budget N`, which sets `budget_usd` to the number N through the coordinator (`none` sets it to null, so there is no budget). A value that is not a number exits non-zero with `init --budget: not a number: '<value>'` and changes nothing. A changed `--title` or `--origin` is still refused (exit 2). `request --planner` is refused (exit 2). `stall-branch` prints `ok` and writes nothing.
- The command sends no Inbox notification; the coordinator sends it for a need it raises.
- With `budget_usd` set, `coordinator.cost` holds `{"total": usd}` or `{"error": why}`. A total above 1.5 x the budget, or an error, starts no task by itself (requested starts still run) and raises the `budget` need. Without a budget that need is never raised.
- `attempt` is refused with exit 1: it writes `state.json`, and the coordinator counts attempts itself.
