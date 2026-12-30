# Runtime: core and cookbooks

flowy's core runs on Claude Code alone: subagents through the Agent tool, checks in Bash, approvals through AskUserQuestion. Optional cookbooks (agterm, revmux, webrev) replace single steps when their tool is installed. Each choice is made per run by one extension point:

| Extension point | Prints | Decided by |
|---|---|---|
| `flowy runtime` | `agterm` or `harness` | `FLOWY_RUNTIME`, then `flowy.yaml` `runtime: auto \| agterm \| harness`; `auto` picks `agterm` when `agtermctl` is on PATH and `AGTERM_ENABLED=1` |
| `flowy-review engine` | `revmux` or `builtin` | `flowy.yaml` `review.engine: auto \| revmux \| builtin`; `auto` picks `revmux` when `revmux` (or `FLOWY_REVMUX_BIN`) is available |
| `flowy doc-review` | `annotate-document <dir>` or `claude` | the webrev cookbook is found (`FLOWY_ANNOTATE`, `~/.claude/skills/annotate-document`, `~/.claude/skills/webrev`) and the runtime is `agterm` |

The workflow, the files per feature, `state.md`/`state.json`, the forms and the rules stay the same. Only *who runs a step* changes.

Cookbooks: [agterm](../cookbook/agterm/README.md), [revmux](../cookbook/revmux/README.md), [webrev](../cookbook/webrev/README.md).

## Mapping

| Step | core (Claude Code) | extension point | cookbook behaviour |
|---|---|---|---|
| Specs review (spec lint, analyze) | `flowy-spec-lint` in Bash (a script calling `claude -p` on Haiku); `flowy-analyze` script plus `plan-reviewer` subagents in tasks mode | none | the same: both are a script and subagents |
| Plan approval (plan and ADR drafts) | AskUserQuestion (approve / request changes / I edited the file) | `flowy doc-review` | agterm: a board need in the Inbox (`need approve-plan --kind plan-review --reply board`), answered with a `REVIEW` message ([Board messages](#board-messages-agterm)). webrev: the draft opens as an annotate-document page; a clean submit approves |
| Coordinator (`flowy-feature`, `flowy-task`) | `flowy-spawn --headless` runs the coordinator as a separate headless `claude -p` session on `agents.coordinator`'s model (ADR 0005), invoked by the orchestrator in a background Bash call; coordinator uses `implementer`/`code-reviewer`/`verifier` subagents (`escalation`: the same with `model: opus`) | `flowy runtime` | agterm: `flowy-spawn --top` session per task, `EVENT <id>` by message ([Events](#events)); implementer/fixer as companions (`--role implementer`/`fixer`) |
| Task validation | `flowy-run <check>` in Bash, the independent checks in parallel (background Bash); failures go to one `implementer` subagent as a batch, then rerun, up to `--rounds`; then `flowy-task-step gate`; the RED check is `flowy-task-step red` | `flowy runtime` | agterm: `flowy-runner` companions |
| Code review | builtin: `code-reviewer` subagent (`model: opus` for heavy) and, for standard/heavy, a second independent `code-reviewer`; `security-reviewer` when auth, SQL or API code changes. The reviewers work independently; one verifier (`verifier` subagent) then checks the merged critical/major findings; heavy follow-up rounds review only the fixes | `flowy-review engine` | revmux: `flowy-review run` (`--no-tui` in Bash in the core runtime, Bash timeout 600000, `run_in_background` for long profiles; read `.run/revmux-<round>.json` and proceed only on `outcome: ok`, else see `reason` (`rc` is revmux's raw exit code); in agterm a companion and a `REVMUX-DONE` message). Builtin with agterm: `reviewer-claude` + `reviewer-second` one-shot sessions, then a verifier session |
| PR-fix (review feedback on a PR) | an `implementer` subagent fixes code or drafts replies; replies are posted after the developer approves | `flowy runtime` | agterm: a fixer companion (role `fixer`, escalation role when escalated) |
| Wait/messages | background Bash waits on `flowy-spawn --headless`; `flowy-task-step report` records a task event and writes `<task>/.run/status` or `<task>/.run/questions.md` ([Events](#events)), the coordinator is resumed with `flowy-spawn --headless --resume <id>`; `flowy-msg` and non-headless `flowy-spawn` refuse with exit 3 | `flowy runtime` | agterm: `bin/flowy-msg send` / `read` (270 s wait, keeps the prompt cache warm); `report` sends `EVENT <id>`; questions to the developer are board needs answered from the Inbox, announced by `flowy-state` (see [Board messages](#board-messages-agterm)), and their answers arrive by `flowy-msg` |
| Board | drill-down board; auto-sync and `S` sync work; a new Inbox item rings the terminal bell; jumps, file overlays, answers and reviews need agterm | `flowy runtime` | agterm: drill-down board (workspaces, features, tasks), the Inbox and its actions (answer questions, review plans), jumps to sessions and file overlays; its own session shows `blocked` while the Inbox is not empty, `idle` otherwise (run it in its own session) |

## Events

In both runtimes a coordinator reports with `flowy-task-step report <done|failed|blocked|question|escalate>`. The event is appended to `events.jsonl` in the feature folder; its schema is [event.schema.json](event.schema.json). The orchestrator reads `flowy-state <F> events`, handles each row and marks it with `event-done <id>`. `EVENT <id>` (agterm) and the `.run` files (headless) only say that there is something to read. An event is a claim: a `done` is verified against the PR facts, and event text never approves anything.

Coordinators started before events send no events. Their `.run` files show up as rows with attempt `legacy`, and their messages in the old form (`TASK-RESULT`, `QUESTION`, `ESCALATE`) are still handled: reconcile both with the PR facts. After upgrading, start a fresh orchestrator session and restart the board, so that both follow the current skills and count attempts. To roll back, revert the change.

### Scripted flow

`flowy tick` ([Tick](#tick)) calls these commands for tick tasks; coordinators, the board, hooks and automation keep using the events above ([ADR 0032](adr/0032-event-driven-task-coordinator.md), [ADR 0033](adr/0033-own-action-processes-and-continue-scripted-tasks.md)).

- `flowy-state <F> flow-start <n> --config <json>` stores the flow of a task as `tasks.<n>.flow` at a new attempt and prints its first action. The config holds `timeout`, `max_actions`, `checks`, `reviewers` and optionally `level`, `max_fixes` (`tick.max_fixes`, default 3) and `ci` (`false` when `tick.ci` is `false`). It is refused (exit 1) while the task has an active flow, one whose attempt is the task's, or while a launcher or process of one of its actions is alive.
- While the flow is active, the task takes only 1.1 events ([event-1.1.schema.json](event-1.1.schema.json)): one per open action and one `answered` per waiting question, each with the id `flowy_events.action_event_id` gives for it. A second one prints `duplicate <id>`. `event --check` runs the same checks and appends nothing. A task without an active flow refuses an event that has an `action` field (exit 1).
- `flowy-state <F> decide <n>` applies the oldest unhandled event to the flow and saves flow, handled id and new actions in one write, then appends a `decision` line; a line a crash left out is added by the next `decide`, `flow-start` or `flow-continue`. An event whose action is no longer open is marked handled with a `refused` decision line. A blocked or failed flow keeps the flow from before that decision as `before`.
- `events` does not list the 1.1 events and decision lines of a task with a flow, and `event-done` refuses them.
- When `red` reports the same missing tests as the run before it, `decide` blocks the flow and names them instead of starting `tests` again ([ADR 0039](adr/0039-stop-when-red-repeats-missing-tests.md)). The reason is one line of `;`-separated segments: the names, `log <path>` of the red log (absent when the names were not found in the source, so no red run happened) and the accepted name forms: Python `pkg.Class.test`, Go `pkg.TestName`, Rust `crate::mod::test` or `mod::tests::test` (found as `fn <name>` in the `.rs` files of `Files`), or a bare name; an `#[ignore]` Rust test counts as missing. Fix their rows in "Tests first" of `0_plan.md`, then run `flowy tick <feature> --task <n>`.
- When `check` fails again with the same failure signature (`sig` of `checks-failed`: the first line of output after the `FAIL:` header, digits as `N`) after a `fix`, `decide` blocks the flow with `<name> fails the same after a fix: <sig>` instead of starting `fix` again ([ADR 0045](adr/0045-stop-when-a-check-fails-the-same-after-a-fix.md)). `gate` sends no `sig`. `checks-failed` of a `check` may also carry `detail` (one line, at most 300 characters: the first failing test and the next message line); the `validation limit` reason shows it.

### Action launcher

`flowy-action run <feature dir> <n> <action> --spec <file>` runs one open action and records exactly one event for it ([ADR 0033](adr/0033-own-action-processes-and-continue-scripted-tasks.md)). `flowy tick` calls it for each open action. It prints `RECORDED <event id> <type>`, or `NOT-OPEN`, `ALREADY-CLAIMED` (the action was claimed before; its launcher may be gone) or `STOPPED` (the action was closed while it ran; no event), all with exit 0. Exit 1: the state lock stayed busy, or the event was refused or could not be written. Exit 2: bad arguments, spec or task. After an exit 1 once the action is claimed, the claim and the files stay, so a second `run` neither repeats the action nor records its result.

The spec is a JSON object written by the caller, outside `.run/actions`. It has either `argv` (a list of strings, run without a shell) or `provider` (an adapter of `adapters/agents/`), `model` (required for `claude` and `openai`), `effort`, `brief` (a file without an `OUTPUT:` line) and `allow` (extra allowed tools, `claude` only). Both forms take `cwd`, `grace` (0-600 seconds, default 30: the time left for a voluntary exit after the result), `role` and `name`. Any other key is refused.

A refused result is reported, not lost. When `flowy-state` refuses the result file (a type or field the action kind does not allow, a text over the limit, a file that is not valid), `flowy-action` writes `result refused: <reason>` to `.run/tick.log`, once per version of the file; a file written again with the same content is not judged again. The agent may then write a valid file: the first valid one still counts. When none arrives within `grace` seconds after the first refusal (the grace is not restarted by a later refusal, and the action time limit still applies), the event is `agent-exited` with `rejected: <reason>`. The reason goes only into the brief of the next action ("Your last result was refused"), as data, and never the rejected file. A second refusal ends the flow `failed`, and the task note names the refusal.

The agent gets the brief with a footer that names the result file and the result types of the action kind, and `FLOWY_TASK_DIR`, `FLOWY_STEP`, `FLOWY_SPAWN` (`<name>-<feature folder name>-<action id>`, unique across features), `FLOWY_AGENT_SESSION=1`, `FLOWY_STATE_HOOK=off` and `FLOWY_RESULT`. Each start adds a row to `.run/sessions.jsonl` for cost tracking. The result is one object `{"type", "data"}` in a regular file of at most 16 KiB, optionally in one code fence. The first valid read counts. Without one, the event is `agent-exited` with `code` (the exit code; negative for a signal, -1 when unknown), and `timeout: true` when the action's time limit passed.

The process group of the action is stopped (TERM, then KILL as soon as the command has ended, at the latest after 5 seconds) when it ends, when the action is no longer open, and when the launcher dies.

Files of `tasks/<n>/.run/actions/<action id>/` (mode 0700):

| File | Holds |
|---|---|
| `claim.json` | task, attempt, action, spawn. Created once; the launcher holds a lock on it while it lives |
| `brief.md` | the brief the agent got |
| `launch.sh` | the adapter's launch line (not for `argv`) |
| `proc.json` | pid, boot id and start time of the wrapper that leads the process group |
| `exit` | exit code of the command |
| `output.log` | output of the command |
| `result.json` | written by the agent |
| `accepted.json` | the result that counts |

### Recovery and continue

`flowy tick` runs `recover` on every pass, and `flow-continue` when `--task` continues a stopped flow (rollout step 3 of [ADR 0032](adr/0032-event-driven-task-coordinator.md)).

`flowy-action recover <feature dir> [<n>]` repairs what a dead launcher left, for every task with a flow. A second run changes nothing. It never launches.

| An action | `recover` does |
|---|---|
| open, without a claim | prints `LAUNCH <n> <action>` |
| claimed, launcher alive (or another `recover` repairs it) | nothing |
| claimed, launcher gone, process group left with its leader | stops the group (TERM, up to 5 seconds, KILL), then as below |
| claimed, launcher gone, nothing left: no `proc.json`, another boot id, no such group, or a leader with another start time | signals nothing; while the action is open and has no event, records `accepted.json`, else `result.json`, else `agent-exited` with the code in `exit` or -1 and `recovered: true` (`RECORDED <event id> <type>`) |
| claimed, launcher gone, group members left without their leader | waits up to 5 seconds, then prints `UNPROVEN <n> <action> pgid=<id>`, signals nothing, records nothing and exits 1. End that group yourself, then run it again |
| no longer open (task blocked, failed, closed or at a new attempt), launcher gone | only stops its process (`STOPPED` when there was one); no event |

Exit 1 also when the state lock stayed busy or an event could not be checked or recorded.

`flowy-state <F> flow-continue <n>` starts a new attempt from the stored flow in one write ([ADR 0030](adr/0030-continue-started-tasks-in-a-new-session.md)) and prints the pending actions, `[]` for a flow that waits for an answer. A blocked or failed flow continues from `before`, any other from itself. The open actions get new ids; `count` restarts at their number, `fixes` and `round` at 0, `retries` is emptied and the remembered missing tests (`missing_tests`) and check failure signatures (`fail_sigs`, `repeats`) are dropped. Step, continuation, question, queued questions, findings, unresolved issues, failures, `reviewed` and `pr` are kept, so finished steps are not repeated and the gate and review still apply. It is refused (exit 1) without an active flow, on a closed task or a `done` flow, while a launcher or process of the task is alive, and while a claimed action has no event or a logged event is undecided (run `recover` and `decide` first). Events of the earlier attempt are refused from then on.

`attempt <n>` only raises the attempt: the flow becomes inactive and `flow-start` begins again from the first step. `flow-continue` raises it and keeps the flow active where it stopped.

## Tick

With `engine: tick` ([config.md](config.md)) no coordinator session runs a task: `flowy tick` (`bin/flowy-tick`) advances the stored flow. The default, `model`, is unchanged. A tick task has `tasks.<n>.runner: tick`, and `flowy-state attempt` is refused for it.

| Command | Does |
|---|---|
| `flowy tick <feature>` | one pass: `flowy-state sync` (only this form runs it, so a merge is seen), then every task with an active flow: recover, decide the unhandled events, write the task stage, start a detached runner for each open action without a claim; then the needs of the queue, then `flowy-state claim-next` picks the tasks to start (see Claims), so a flow that ends in this pass frees its slot for the pick. A second caller leaves `.run/tick.again` and exits 0 |
| `flowy tick <feature> --task <n>` | start task `<n>`, or continue its stopped flow, then a pass. Refused (exit 1) with the reason on stderr when the task is not ready (an unmet dependency, a flow that runs, or the cap is reached: `N of M tasks are running`) |
| `flowy tick <feature> --pr-round <n> [--only C1,C3] [--escalate]` | run a PR round of the finished flow of task `<n>`: a new attempt that begins with `pr-fix` ([ADR 0041](adr/0041-run-pr-fix-rounds-in-the-task-flow.md)); `flowy-pr-fixer` calls it. It is not refused by the cap but counts as a running task |
| `flowy tick <feature> --wait <n>` | a pass, then wait (`FLOWY_WAIT` seconds, 270) until the flow ends or asks; prints step, reason and PR. Exit 124: it still runs |

An approved scope answer (`yes`, `allow`, `approve` or `ok`) to a question with a valid `data.path` adds that path to the Files table of `0_plan.md` and renews `plan_hash`.

The orchestrator handles only the final row (`flow-<n>-<attempt>` in `flowy-state <F> events`) and the `tq-<n>-<k>` needs of a waiting flow. No `flowy-msg` is involved. The developer answers a `tq-` need on the board, which records it and starts `flowy tick <feature>`; the orchestrator may wait for the answer with `flowy-state <F> wait <id>`; exit 1 with `wait: no need <id>` there means the tick already took the answer, so it goes back to `--wait <n>`. The first answer wins, so a `tq-` need with an answer is skipped, unless the tick cannot record it (for example over 2000 characters): then a replacement is recorded with `flowy-state <F> answer`. Without the board, the answer is recorded with `flowy-state <F> answer`, then `flowy tick <feature>`. A `done` is verified as for a `model` task. To move a task to `model`, set `runner=model` with `flowy-state <F> task <n>` (refused while the flow runs or waits).

A `refused` row is a start the tick refused for a `todo` tick task (`<row id> task <n>: start refused: <reason>`): the orchestrator tells the developer the reason with a polled need `task-<n>` on the board, then runs `flowy-state <F> event-done <row id>`. `flowy tick <feature> --wait` with nothing left to wait for prints `nothing to wait for`; the orchestrator then stops waiting.

**The orchestrator's waits.** In a feature whose open tasks are all tick tasks, the orchestrator of the board runtime ([ADR 0043](adr/0043-orchestrator-reads-answers-from-state.md)) uses no `flowy-msg`. Every need it raises is polled (`--poll`), and it runs two commands in the background: `wait --any --timeout 0` has no limit (it ends with its session or the feature) and the tick wait is bounded, so it starts that one again when it ends; it also starts `wait --any` again after it printed items and they are handled: `flowy-state <F> wait --any --timeout 0` and `FLOWY_WAIT=3600 flowy tick <feature> --wait`. `wait --any [--timeout <seconds 0-3600>]` (default 270; 0 = no limit, exit 1 when the session or the feature is gone) never writes `state.json` and takes no state lock (it does lock its own waiter record in `<F>/.run/waiters/` and can write a pick-up record, ADR 0065); it prints the same JSON array until an item is closed (`done` for a need, `request-done` for a request), so an answer is acted on once. Exit 0 prints the array, 124 means nothing came before the timeout, 1 means `state.json` was never readable or has no needs list, or the workspace's `engine` cannot be read (an invalid value), 2 is a usage error. The items:

- `{"kind":"answer","id":<need>,"task":<n>,"answer":<text>}` for each need with `reply: board` and a string answer (`task` only when the need has one), except the `tq-` needs and `budget`, and the `dep-<m>` needs of a tick task (the tick applies those). Answers come in the order of `needs`.
- `{"kind":"request","id":<rid>,"request":{...}}` for each open `add-task` and `revise-plan` request at least 10 s old (the planner marker of a plan-only session is written just after the request is recorded). `start-task` and `retry` requests are the tick's and are never listed.

Under agterm it also leaves out what a session handles: a request whose plan-only session is live (`.run/plan-<rid>.session` reads `pending` for less than 120 s, or names a live session, as `<sid>` or `<sid>:<pane>`), every need addressed to that session, and a `--task <n>` need addressed to the live coordinator of a model task `<n>`. The live sessions are read with `agtermctl` only when an item depends on one, at most every 10 s; when the list cannot be read, a session counts as live, so items stay hidden until `agtermctl` works again. Outside agterm the markers and sessions are ignored and every item is listed. With an open model task the orchestrator keeps `flowy-msg read`.

**Claims and the queue.** `flowy-state <F> claim-next` is the only place that picks tick tasks ([ADR 0040](adr/0040-schedule-tick-tasks-with-claims.md)): it stores a claim for each task to start, in this order: open claims, open `start-task` and `retry` requests, then `todo` tasks in plan order. A new start without `force` is picked only when its dependencies are `merged` or `released`; a request with `force: true` (the board's **Start anyway**) skips that check, and the continue of a stopped flow has none. Tasks without a request start only while the feature stage is `in-progress`: the orchestrator opens the queue once with `flowy-state <F> stage in-progress`, after the plan is approved and the task plans are checked, so registering tasks starts nothing before that (once the queue is open, raise the approval need before you register a task). The cap is `planning.max_parallel_tasks` (2 when not set; the core path and any runtime but agterm run 1); a model coordinator, a PR round and a flow that waits for the developer count. `claim-next` itself closes or refuses requests (a terminal task, a finished flow, a PR closed unmerged; the reason shows in the task note), and `claim-refuse` ends a claim whose start then failed. A request that ends without a start stores why in `closed` (`already running (step <step>)`, `it waits for an answer`, `the task stopped after this request: start it again`, ...); an open one stores `waiting` with the scheduler's reason, and `waiting` is removed when the request ends. A start that saw a dead agent (`payload.seen.dead`: every open action claimed, launcher and process group gone, no valid result) continues the stop that its death caused ([ADR 0064](adr/0064-continue-a-task-whose-agent-was-dead-at-the-start.md)). Two tasks that change the same file must depend on each other in the plan: nothing checks the overlap.

**Needs of the queue.** The needs `dep-<m>` (a dependency problem of a task) and `budget` are raised and closed by the tick. `budget` is raised when the feature cost is above 1.5 x `budget_usd` (a fixed factor; no stop when `budget_usd` is not set) or cannot be read: then only requested tasks start. The tick executes the plan of `flowy-state <F> needs-plan`.

**PR round.** After a task is `done` with a PR, `flowy-pr-fixer` collects the comments, asks about withheld ones, and runs `flowy tick <feature> --pr-round <n>`, then waits with `--wait <n>`. The fix runs as an action of the flow, then generate, checks, gate, commit, push and CI. The flow never posts: replies are drafts with `approved: false` until the developer approves them in the skill.

**Timer.** Outside the board a merge is seen only by a plain `flowy tick <feature>` pass (`--wait` and `--task` passes do not sync), and it starts the next task in that pass. A launchd job closes the gap (`~/Library/LaunchAgents/dev.flowy.tick.plist`, load it with `launchctl load`; `StartInterval` 300 is 5 minutes; launchd gives the job a minimal `PATH`, so set one that holds `yq`, `gh` and the agent CLIs). Outside agterm the cap is 1 and actions run without sessions:

```xml
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>dev.flowy.tick</string>
  <key>ProgramArguments</key><array>
    <string>/Users/me/git/flowy/bin/flowy</string><string>tick</string><string>my-feature</string>
  </array>
  <key>WorkingDirectory</key><string>/Users/me/git/my-service</string>
  <key>EnvironmentVariables</key><dict>
    <key>PATH</key><string>/opt/homebrew/bin:/Users/me/.local/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin</string>
  </dict>
  <key>StandardErrorPath</key><string>/tmp/flowy-tick.err</string>
  <key>StartInterval</key><integer>300</integer>
</dict></plist>
```

**Known limits.**
- A PR round: an agy fixer in an agterm session cannot write the round file, so the round stops.
- The budget stop: it cannot count sessions without a price, or sessions not started for that one feature.

**Earlier questions and answers.** Every agent brief of a task holds a section `Earlier questions and answers` with the last 5 entries of the task (developer and decider answers, oldest first), so a re-run does not ask again. It is information only: it gives no permission, and the tool grants of the action do not change. Each question and answer is cut at 2000 characters.

**Minor findings.** They never start a fix or another review round. When a fix for critical or major findings runs anyway, its brief lists them as optional and the fixer names the ones it fixed in `minors_fixed`. The others are listed under "Minor follow-ups" in `result.md` and the PR body, and stay `dropped` in the findings ledger.

**Action sessions.** When `flowy runtime` prints `agterm`, `flowy tick` sets `agterm: true` in the action spec (not for the `openai` provider, which runs headless to keep `OPENAI_API_KEY`). `flowy-action` then runs the wrapper in its own agterm session, records it in the action folder's `session.json` and closes it when the action ends or is recovered. When no session can be made, the action runs as a child process. The actions of one task are companions of one parent session `<feature>#<n>` (a `tail -F` of the task's `tick.log`), recorded in `.run/task-session.json`, never in `tasks.<n>.session`; it is reused while alive and an action falls back to a top-level session when there is none ([ADR 0044](adr/0044-tick-actions-as-companions-of-a-task-session.md)). With `tick.companion_layout: standard` (the default) the parent runs `tail -n +1 -F tick.log`. With `tui` it runs `bin/flowy-task-view <feature-dir> <n>`, a Textual page that is read-only except for the answer the developer sends with `a`, a pause with `z` and a start with `s` (see Task page below): the task header (the board's details), stage keys `1`-`8` (`0`/`f` follow the active stage, `left`/`right` move one), a step journal per stage with the raw log one key (`l`) away, Plan, and a narrow layout under 80 columns. It sets the agterm status and info text and draws the `OSC 9;4` progress bar (agterm, Ghostty 1.2.0+ only); a tick pass restarts a dead view up to 3 times ([ADR 0046](adr/0046-task-companion-status-view.md)). Every action writes `.run/actions/<id>/output.log`, also under agterm. The tick pass never closes it: it stays through PR review and PR fixes and closes only when the developer closes it ([ADR 0048](adr/0048-task-page-journal-and-manual-close.md)). A parent that is gone from `agtermctl tree` is recorded as `closed` in `task-session.json` (also with the `standard` layout) and is not recreated by the restart pass; the next action makes a new one. Key `v` on the board's task screen, or `flowy-task-view <feature-dir> <n> --open`, makes or finds the parent of any task, also one whose flow ended, and shows the page in it. When the flow reaches PR review the tick pass writes `.run/page.txt` once (header, facts, journal, no raw log), and `flowy-task-view --once` prints it when no live stage log exists. **Task page.** `flowy-task-view` shows one task. Keys: `a` answers a `tq-` or `dep-` need of the tick scheduler in a dialog (it records the answer with `flowy-state answer`, then starts `flowy tick`; any other need opens where it is answered), `p` opens the PR in the browser, `l` shows the raw log, `z` pauses a running task (after a confirmation: the current step stops and runs again from its beginning on Start), `s` starts a paused or blocked task again (it records a `retry` and starts the engine; on a task waiting for response it does what `a` does), `q` quits; both keys are also the buttons `Pause` and `Start` under the header, and a `model` task is controlled from the board; a hint row at the bottom has the same entries as taps. On the board the key `v` "Task page" opens the page of the task, on the task screen and on the feature screen (the task under the cursor). The page shows one status by the first row that matches: `Completed` (blue: merged, released or closed), `Paused` (yellow), `Blocked` (red), `Waiting for response` (yellow: the flow waits or the task has an open need without an answer), `Waiting for review` (yellow: PR review, testing or release-ready with a done flow), `Running` (green) and `Not started` (default colour); the header has the colour of the status. Pause is enabled only for Running, Start only for Paused, Blocked and Waiting for response. A model without a price (codex on a subscription) shows its tokens as `sub <in> in / <out> out` instead of a dollar amount. See [ADR 0051](adr/0051-answer-needs-from-the-task-page.md) and [ADR 0059](adr/0059-pause-a-running-task.md).

**Polled needs.** `need <id> <text> --reply board --poll` marks a need that nobody delivers: the board records the answer and the asker reads it with `flowy-state <F> wait <id> [--timeout <seconds>]` (default 270; `--timeout 0` waits without limit; exit 0 prints the answer, 124 times out, 1 when it can never come). A running wait keeps a locked record in `<F>/.run/waiters/` and leaves a pick-up record `read-<id>.json` after it prints a planning answer (ADR 0065). `tq-` needs are always polled.

**Coordinator engine sessions.** With `engine: coordinator` ([coordinator.md](coordinator.md)) `flowy-exec run` shows each action inside agterm the way the tick does ([ADR 0044](adr/0044-tick-actions-as-companions-of-a-task-session.md)): one parent session `<feature>#<n>` per task (made or reused through `.run/task-session.json`, so a restart of the coordinator or a later action finds the same one) and one companion of it per action, named `<feature>#<n>.<attempt> <kind>` and recorded in the action's `session.json`. It is "inside agterm" when `AGTERM_ENABLED=1` and `FLOWY_RUNTIME` is not `harness`. The companion runs `flowy-exec view`, which prints the action's `output.log` as it grows and ends when the wrapper ends: the agent itself stays the wrapper's child in its own process group, so the time limit, TERM/KILL, the exit code, `result.json` and the `result` input are the same inside and outside a session (an interactive agent in a terminal is not part of this engine). The sessions are made by a thread of the wrapper while the agent already runs; the loop (`flowy-coordinator`) never calls `agtermctl`, and every call is bounded (`FLOWY_AGTERMCTL_TIMEOUT` may only shorten the limit). When no session can be made (`agtermctl` missing, refused or silent) the action runs without one and `tick.log` gets one line, `no agterm session, running without: <why>`; a companion that is refused under the parent is made at the top level. The wrapper closes its companion after it wrote the input, also after a timeout or a stop; a close that fails is one line in `tick.log` and changes nothing else. The task session is closed by the `cleanup` command with `what: session`, which the loop turns into a background helper (`flowy_commands.py close-session <feature dir> <task>`, no wait): it closes the companions of wrappers that are gone, waits up to 20 s for a running wrapper, then closes the task session unless an action is still alive. A session that is already gone counts as closed; a failed close is a line in `tick.log` and the helper exits 0.

Pilot: task `tick-usage-flags` (name `tick --task/--wait` in usage and completion; 3 files, risk low), PR #415, outcome `done` with CI green. The `tick` run cost $1.64 in total in its `cost.md` (there is no coordinator session, and the orchestrator session that drove it is not counted). Comparable `model` tasks (review `fast`, at most 3 files) cost $0.74, $1.02 and $1.35. Review differs: the tick review is one reviewer, not revmux. It was not a clean single run: script steps inherited `FLOWY_STATE_HOOK=off`, so hook tests failed and the flow looped (fixed by PR #413). The run was stopped twice by hand (once for that bug, once because it had been restarted on the old engine) and then continued with `flowy tick <feature> --task <n>`.

Pilot with a board answer (2026-12-21): task `flaky-fifo-test` task 1 (atomic `state.json` write in `FifoTest`; 1 file, risk low), PR #438, CI green, merged into the epic branch.

- Cost: $2.10 API-equivalent (the task's `cost.md`).
- Sessions: 27 agterm action sessions (`.run/actions/*/session.json`).
- Questions: `tq-1-1` and `tq-1-2` (the same question), both answered by the developer from the board Inbox (`override`). `flowy-msg` calls for the task: 0.
- Not one clean run: a Tests-first row of the plan named a whole module, so `red` reported missing tests and looped. The orchestrator edited the plan mid-run, the flow blocked (`0_plan.md changed after the task started`) and was continued with `flowy tick flaky-fifo-test --task 1` (attempt 2). The orchestrator drove the board start in the board's TUI.

Known limits found by this pilot:

1. An agent wrote its test before asking the question the plan asked for first.
2. Both pilot questions were free text because the agent supplied no options.
3. Action sessions do not get every launcher environment variable.

Pilots of step 5 (the tick scheduler opens the queue; 2026-12-22 and 2026-12-23). Sources: each pilot feature's `pilot-facts.md` or `state.md`, `cost.md`, `events.jsonl` and `.run/actions/*/{claim,session}.json`.

Pilot 1 `flowy-state-small-fixes`: ran on `main` with the old tick, a baseline. One task at a time: a plain `flowy tick <feature>` started nothing, each task needed `flowy tick --task <n>`, and task 2 was refused while task 1 ran, so the tasks did not overlap. PRs #489, #490, #491; after #489 and #490 merged, task 3 was started with `--task 3`. The developer's review of #491 had nothing to fix, so no PR round ran. Cost $5.33 of $12 (tasks $2.83, orchestrator $2.50; a lower bound).

Pilot 2 `flowy-small-fixes-2`: PRs #498, #499, #501 and feature PR #500. It proved that one plain `flowy tick` opens the queue without `--task`, that tasks 1 and 2 overlap, that a retry continues without `--task`, and a PR round on an open PR (#501: commit 6af47af, CI green, reply approved and posted). Cost $4.77 of $12 (lower bound). Failures, with the task of this feature that fixed each:

- No pass runs on a merge: the dependent task waited for the next `flowy tick` (task 12).
- A refused agent result (a non-integer question `k`) was dropped silently and the agent waited an hour (task 13).
- `allow` on a plain question ended `blocked` (task 13).
- A merged PR refused a review round with no way on (task 14).
- A board answer reached the orchestrator late and twice, and parallel `flowy-msg read` loops read one queue (task 15).
- A test file missing from the Files table passed analyze (task 16).

Pilot 3 `analyze-missing-rows` (issue #450; three low-risk tick tasks based on `epic/event-driven-coordinator-5`): PRs #519 (task 1), #518 (task 2) and #520 (task 3, depends on 1 and 2), all merged. The queue was opened once (`flowy-state <F> stage in-progress`, one plain `flowy tick <feature>`); no task was started by hand.

- Overlapping sessions: tasks 1 and 2 ran at once in attempt 1 (`claim.json` and `session.json`: task 1 actions 23:30:38–23:47:24, task 2 23:30:39–23:43:32 local, `branch` claims within 1 s).
- The dependent start: #518 merged 05:03:10Z, #519 05:03:24Z; task 3 was claimed at 05:03:31Z with no command. The feature wait printed `task 3: started`; whether the board or the feature wait ran the claiming pass is not recorded (`.run/tick.log` is empty).
- PR round (`--pr-round`): no comment was left on pilot 3's own PRs, so the round ran on a second tick feature, `analyze-test-kinds` (PR #523). The developer left one comment (`bin/flowy-analyze:392`); `/flowy-pr-fixer 523` changed no code, so there was no commit; the reply was approved by the developer and posted; CI green; the tick recorded `pr-fixed` (`changed: false`) and `final-checked` as attempt 2; the round cost $0.42.
- `flowy-msg` calls: 0 in the tasks' `.run` files of both features, 0 in pilot 3's orchestrator (it waited with `flowy-state <F> wait --any` and `flowy tick <feature> --wait`, 26 waits).
- Cost: $6.40 of $12 for `analyze-missing-rows` (tasks $4.04, orchestration $2.36); $4.16 of $5 for `analyze-test-kinds`.

Pilot 2 failures in pilot 3:

- No pass on a merge (12): did not come back; task 3 was claimed 7 s after #519 merged.
- Refused agent result dropped silently (13): did not come back; not exercised, no agent result was refused.
- `allow` on a plain question ended blocked (13): did not come back; task 3 attempt 3 asked a `test-change` question, the decider answered `allow` and the task shipped.
- Merged PR refused a round (14): did not come back; not exercised, the round on #523 ran before the merge.
- Board answer late and twice (15): did not come back; the `retry` and `automate` answers for task 3 each reached the orchestrator once through `wait --any`, with no `flowy-msg`.
- Test file not in Files passed analyze (16): did not come back; not exercised, no such row in the plans.

Known limits found by pilots 1 to 3:

1. `flowy-analyze` passed `Tests first` rows whose Kind was `manual`, which the red step runs as unit tests, so task 3 stopped at red twice (fixed by #523: analyze now refuses Kinds other than `unit` and `integration`).
2. With no `commands.unit.json`, red is not run (`red-ok`, logged as "no json command") and `flowy doctor` notes it.
3. A hand-over session can end without finishing its step, and nothing records why; the runner left `Next` stale.
4. A feature based on another feature's epic branch has no feature PR, so its issues must be closed by hand or by `Closes` lines in that epic's PR.
5. `.run/tick.log` does not say which process ran a claiming pass.
6. Not exercised: a PR round that commits a fix, a round on a merged PR, a refused agent result.

## Coordinator engine

With `engine: coordinator` ([coordinator.md](coordinator.md), [ADR 0057](adr/0057-run-each-feature-in-one-coordinator.md)) one process per feature, `flowy coordinate <feature>` (`bin/flowy-coordinator`), is the only writer of `state.json`. Set `engine: coordinator` in `flowy.yaml` before the feature is created (`flowy-state <F> init` stores it once); `flowy coordinate <feature>` refuses a feature with another engine.

Nothing runs it all the time. It exits when no flow has an open action and no timer is set, and whoever adds an input starts it again when `coordinator.lock` is free:

| Producer | What it does for a coordinator feature |
|---|---|
| `flowy-state <F> <command>` (answer, request, task, need, release, sync, ...) | adds an input to `inbox/`, starts `flowy-coordinator`, waits up to `FLOWY_STATE_WAIT` seconds (30) for `outcome/<id>.json`; `close`, `cleanup` and the tick commands are refused |
| the board (start, retry, answer, change request, task page answer) | the same `flowy-state` commands; the board then starts `flowy coordinate <feature>` detached when no coordinator runs, and never `flowy tick` |
| the board's auto-sync | `flowy-state sync` is an input; when an input waits in `inbox/` and no coordinator runs, the pass starts it |
| the `PostToolUse` hook (`git push`, `gh pr create`) | `flowy-state <F> sync` with a 2 s outcome wait (the input stays queued); SessionEnd `stall-branch` writes nothing |
| `flowy coordinate <feature>` by hand | starts it, for example after a crash |

The board shows `coordinator running` or `coordinator stopped` in the feature card (instead of the orchestrator session), read from `coordinator.lock` with a non-blocking probe that lets go at once. `f` on the feature page starts a stopped coordinator (detached, no wait). The model and tick engines are unchanged. `close` of a coordinator feature stays refused by `flowy-state` (the board's close dialog shows the refusal; a close input is a follow-up after the pilot), and `cleanup --status` is not run for it (the card shows `n/a (coordinator)`).

`skills/flowy-pr-fixer`, `skills/flowy-resume` and the README still describe tick-only starts (`flowy tick`); a coordinator feature uses `flowy coordinate <feature>` instead, and those files are not rewritten here.

## Board messages (agterm)

Under agterm the developer answers from the board ([ADR 0017](adr/0017-board-inbox-reply-channel.md)). The asker records a need with `--reply board` and waits with `flowy-msg read`; the board records the answer or request with `flowy-state`, then sends one of these messages. A polled need (`--poll`, see [Tick](#tick)) is recorded only: no message is sent, but a new orchestrator starts when the asker and the recorded orchestrator are both gone (tick needs start a pass instead); the asker reads it with `flowy-state <F> wait <id>` or `wait --any`. The core runtime asks with AskUserQuestion and sends none.

Under agterm the board also nudges ([ADR 0066](adr/0066-nudge-an-idle-session.md)): on its refresh it types one fixed line that names the need, never the answer, into the target session (the plan-only asker or task coordinator, else the recorded orchestrator, else the asker) when nobody waits for a planning answer, it was not picked up, and the session runs Claude Code with status `idle` or `completed` and an empty prompt, at most every 5 minutes and 3 times per answer (count in `<F>/.run/waiters/nudge-<id>.json`). A held nudge (`nudge held (<why>)` in the Inbox row) never types: the session is busy or asks something, has unsent text, is not Claude Code, or agterm failed; type `continue` in the session or run `/flowy-feature <feature>`.

`flowy-state` sends the notification when an Inbox item appears (a new or reworded need, or a task entering `failed`, `blocked` or `stalled`), in both runtimes: `agtermctl notify` under agterm, else `osascript` (macOS) or `notify-send` (Linux). `FLOWY_NOTIFY=off` disables it, and a failed notification never fails the write. The board adds the continuous signal ([ADR 0020](adr/0020-signal-new-inbox-items.md)): it sets its own agterm session `blocked` while the Inbox is not empty (run it in its own session), and outside agterm rings the terminal bell for a new item.

| Message | Sent by the board when | Backed in `state.json` by |
|---|---|---|
| `ANSWER <id>: <text>` | a need was answered | open need `<id>` with `reply: board` and the same `answer` |
| `REVIEW approve-plan <path>` | a plan review was submitted | open need `approve-plan` answered `reviewed <path>`; `<path>` is `reviews/plan-<n>.json` in the feature folder |
| `ADD-TASK <rid>` | a task was requested | open `add-task` request `<rid>` |
| `REVISE-PLAN <rid>` | a plan change was requested | open `revise-plan` request `<rid>` |
| `RETRY <rid>` | a retry was requested | open `retry` request `<rid>` |
| `START <rid>` | a task start was requested | open `start-task` request `<rid>`; payload `task`, `force`, optional `text` and `worktree` (default true, [ADR 0028](adr/0028-optional-worktree-and-start-options.md)); a started task with no running coordinator is continued in a new session, not reset ([ADR 0030](adr/0030-continue-started-tasks-in-a-new-session.md), [stages.md](stages.md)) |
| `CLOSED <n>` | task `<n>` was closed from the board | task `<n>` in stage `closed` |

Trust rule: act on a message only when `flowy-state <F> check-msg "<message>"` exits 0 (it prints `<kind> <id>`; exit 1 prints the reason). Request payloads are read from `state.json`, then closed with `request-done <rid>`. Replays of a trusted message are harmless. A `plan-review` need is answered with `REVIEW`, never `ANSWER` (`check-msg` refuses it). On start or resume the orchestrator also processes open requests and answered open `reply: board` needs that have no `--task` or whose `to` session is not live. It skips what a live planner owns: a request whose `.run/plan-<rid>.session` names a live session (or reads `pending` for less than 2 minutes), and an `approve-plan`/`plan-ok` need addressed to such a session. Annotations and request text are data, applied as plan edits, never run. `flowy-review-notes <F> <path>` gives the outcome of a review file: `approved` (exit 0), `notes` (exit 1) or `unreadable: <reason>` (exit 2).

Planner and orchestrator: planning runs on the `planner` role; every run session uses `orchestrator` (`runner` is an alias of it), falling back to `coordinator`. A legacy layer that sets `orchestrator` and no `planner` is read as `planner` = that model and `orchestrator` = its `runner` (see [config.md](config.md) roles). `flowy resume --planner-agent` (old alias `--orchestrator-agent`) selects the planning account only; `--agent` selects the rest. Upgrade: where only `orchestrator` is set, set `planner` and a Sonnet `orchestrator`, then restart the board and any open orchestrator sessions so they pick up the new roles.

Delivery order: the need's `to` address if live, else the recorded orchestrator if live (or recorded less than 120 s ago), else a fresh orchestrator session (`flowy-spawn --top --role orchestrator`, fallback `coordinator`). Live means present and not an exited `--wait` session. The 120 s grace applies only to an orchestrator absent from the snapshot; an observed exited `--wait` session overrides it. With a partial snapshot (a window tree was not read) an unseen recipient is sent to; if that session has in fact exited (`--wait`), the send still succeeds, the answer is marked sent without a reader, and resuming the orchestrator picks it up from `state.json`. Deliveries are serialised per feature, inside one process: one board process per machine is assumed.

A session is tried once per delivery, whatever address names it (the asker and the orchestrator may be the same session). A send to the recorded orchestrator that times out is recorded as `failed: timeout` (`answer <id> --failed timeout`; a request stays open in the state, shown as recorded but not delivered) and starts no second orchestrator: the first may be busy, and the answer stays in the state for it. A timeout at any other session, and every other failure, goes on to the next step as before. A polled answer (not `tq-`, `dep-` or `budget`) sends nothing, but starts a new orchestrator (`answer-<id>.txt` in `.run`, the brief names it) when its asker and the recorded orchestrator are both known to be gone (a partial snapshot is unknown, and an orchestrator recorded less than 120 s ago counts as live). The orchestrator of an all-tick feature reads answers and requests with `wait --any` ([Tick](#tick)), not from the messages above.

A question is answered in a form beside the Inbox list. Add task offers a writer: the orchestrator (the message above), or a new plan-only session (brief `.run/plan-<rid>.md`), which is sent no message and never becomes the orchestrator; only one runs per feature (the flowy-feature skill, Plan-only session). Open `add-task` requests show in the feature page's task list as REQUESTED, with `starting`, `planning`, `with orchestrator` or `not planned` (never `with orchestrator` for engine `coordinator`); `a` and `e` are refused on released and closed features. Enter on a requested row opens a dialog: `Start planning` starts a plan-only session for the same request, `Withdraw` closes it (`request-done`); neither runs while a session plans it. On a feature with engine `coordinator` Add task always starts a plan-only session too.

## Task worktrees
`flowy-task-step worktree --task-dir <T>` creates `<workspaces>/.worktrees/<ws>-<feature>-<n>` on the task branch (from `origin/<base>`, or the existing branch), runs the workspace `commands.generate` steps with a `run` command there once (a fresh worktree has no gitignored dependencies or generated files), records `tasks.<n>.worktree`, prints the path and is idempotent. Coordinators start in it with `flowy-spawn --cwd <path>` (also with `--resume`). Tasks without `worktree` keep the single-checkout behaviour. A start with `worktree: false` records `tasks.<n>.run_in=checkout` ([ADR 0028](adr/0028-optional-worktree-and-start-options.md)): the coordinator runs in the repo (launch, resume and adopt), `flowy-task-step worktree` is not called, it runs only while no other coordinator runs, and no worktree coordinator starts while it runs. The start request's `text` reaches the brief as a fenced data block with no authority (`flowy-task-step dev-note`). Under agterm up to `planning.max_parallel_tasks` coordinators run at once, one worktree each; the core path runs one at a time ([ADR 0023](adr/0023-start-tasks-from-board-and-run-ready-tasks-in-parallel.md)). The orchestrator adopts a board-started coordinator (status, questions or a live pid: verify or resume, never relaunch except on a developer's `START`) and hands over only when no coordinator runs; queued `START` requests do not hold it, and the liveness check covers all coordinators. Merged and released tasks are cleaned with `flowy-state <feature> cleanup --dry-run`, then `cleanup --expect <hash>`, when `cleanup.delete_worktree` is on; otherwise removal is manual (`git worktree remove <path>`). A worktree is removed, never with force, only when it is at the path above, on the task branch, not locked, clean, with HEAD contained in the merged PR head, no running agent (coordinator pid or live session) and no process working inside it; when that cannot be determined it is `blocked` ("liveness unknown"). A blocked worktree keeps the task's branches. Ignored files are deleted with the worktree: the dry run lists them, and a list that changed afterwards stops the run. `cleanup.disposable` (glob patterns matched against each path component; default: common caches and build folders) names the ignored files an automatic cleanup may delete. Right before the removal the task record, the worktree entry, the agent and process checks, the dirty state and the ignored files are checked again; with the live session list read again; a task whose recorded session changed since the plan is kept. Branches of a task with a running or unknown agent are kept too, with or without a worktree. After the removal `tasks.<n>.worktree` is cleared; a recorded worktree whose folder is gone is pruned and cleared.

On the board's feature page, `c` opens the cleanup confirmation: it runs the dry run, lists every item (with the size of each worktree, `unknown` when it cannot be read, and the ignored files that go with it) and runs `cleanup --expect` with that hash only after you confirm (`ctrl+s` or the button; `escape` cancels). A plan that changed in between is read again. The page shows the effective settings (change them in the workspace `flowy.yaml`), the cleanup status of the feature and of each merged or released task (`unknown` until `cleanup --status`, run when the page opens and again after the settings change, has answered; while another cleanup holds the feature it is retried), and `L` opens `cleanup.log`. Items a run failed on or skipped are listed, and a `flowy.yaml` value that cannot be used is named on the settings line. With every target off or no merged task, `c` only says why.

## Statistics
`bin/flowy-stats --ws-dir <workspace> [--json] [--board-pid <pid>]` reads, and changes nothing: the number of features and tasks; total and average cost per feature type (`type:` of `1_plan.md`: `feature`, `fix`, `bugfix`, else `unknown`), from `cost/*.json`, the average over the features that have a cost record; bytes of the feature folders and of their task worktrees (symlinks are not followed); resident memory of the board (`--board-pid`) and of the `claude`, `codex` and `agy` processes whose working directory is under the workspace folder, the repo or a task worktree; and the recorded cleanup statuses of the tasks. A value that cannot be read is `null` in JSON and `unknown` in the text. On the board's workspace screen `t` shows the same text (`g` reads it again).

`bin/flowy-stats --ws-dir <workspace> --compare <A> <B> [--save FILE] [--baseline FILE] [--json]` compares two task sets (a feature name, `feature#n,...` or `YYYY-MM-DD..YYYY-MM-DD`; `-` as B is no set, `-` as A takes set A from `--baseline`) on the #657 Part 7 metrics, grouped by review level and diff-size band, with no model call; a metric with no source prints `n/a` and models without a price are flagged as left out of dollar totals. `--save` writes the report as JSON. The method and the saved baseline are in `docs/measurements/`.

## Limits
- External `second_reviewer` providers (Codex, Agy, OpenAI) run as companion sessions with agterm. In the core runtime, builtin review uses its own reviewer subagents. Install revmux to get a multi-provider review without agterm.
- In the core runtime, the headless coordinator's cost is recorded against `<task>/cost/<session_id>.json` via `FLOWY_TASK_DIR`/`FLOWY_STEP`/`FLOWY_SPAWN` (separating task cost from the orchestrator), while subagent costs roll up into the coordinator session.
- Keep the role boundaries anyway: only the implementer/fixer edits code, reviewers never edit, the orchestrator never fixes during validation.
