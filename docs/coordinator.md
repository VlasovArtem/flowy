# Coordinator engine (`engine: coordinator`)

Status: accepted with [ADR 0057](adr/0057-run-each-feature-in-one-coordinator.md). The inbox and the store (`bin/flowy_inbox.py`, `bin/flowy_store.py`) are built; the rest is not. Every
later task of #720 follows these formats. The formats were checked against `bin/flowy_flow.py`, `bin/flowy_events.py`,
`bin/flowy_schedule.py`, `bin/flowy_actions.py`, `bin/flowy-state`, `bin/flowy-action` and `tui/board_model.py` at
`origin/main` 446c736.

One coordinator process runs one feature. It is a script, not a model.

```
inbox/<ts>-<id>.json -> step(state, input, now) -> (state', commands) -> save -> run commands -> delete input
```

## 1. Loop order and crash rules

Per input, in this order. A crash between two lines continues from the line it stopped at.

| # | Step | If the process dies right after |
|---|---|---|
| 1 | Take the first file in `inbox/` by name. Names start with the arrival time (section 2), so name order is arrival order. Ignore `*.tmp`. | nothing happened |
| 2 | `step(state, input, now)`. Pure: no file, clock or network. | nothing happened |
| 3 | Write `state.local.json` (only when it changes: `.tmp`, `fsync`, rename, `fsync` the folder), then `state.json` the same way. The local file holds the machine values (ADR 0076) and is complete before `state.json` changes. | before the rename: the old state and the input are still there, step 2 repeats. After: go to 4 |
| 4 | Delete the input file (the state that handled it is on disk, and its commands are in `state.outbox`). | the input is read again, its id is in `seen`, and `step` returns the same state and no commands; the outbox is run on restart |
| 5 | Run the commands in `state.outbox`, then save the state with them removed (`outbox_done`). | the outbox is run again on restart; commands are safe to repeat (section 4) |

Rules:

- `step` is the only code that decides. The loop only reads, saves and runs.
- The commands of step 2 are stored in `state.outbox` by step 3. That is how "save, then act" survives a crash: after
  a restart the coordinator runs the outbox first, then reads the inbox.
- A restart also compares open actions with their claims (today's `flowy-action recover`). An open action without a
  claim gets a `launch` command again.
- An input that fails `step` (malformed, unknown task) is moved to `inbox/rejected/` with a `<name>.reason` (`<name>` is the input's file name) file, and
  blocks only its task (AC-4). It never stops the loop.
- One coordinator per feature: an exclusive `flock` on `coordinator.lock` in the feature folder. After the last input
  the coordinator releases the lock and then looks at `inbox/` again. If a file is there, it takes the lock again
  (non-blocking) and continues; if the lock is taken, the new holder handles it. A look before the release is not
  enough: a producer that arrives between that look and the release finds the lock held and starts nothing, so the
  input would wait for the next start (AC-5).
- The coordinator exits when no action is open, no timer is set and the inbox is empty.
- Only the coordinator writes `state.json` and `state.local.json`. Everything else writes a file into `inbox/`: write `<ts>-<id>.json.tmp`,
  `fsync` it, rename to `<ts>-<id>.json`, `fsync` the folder.

## 2. Inputs

Every input is one JSON object in `inbox/<ts>-<id>.json`. `<ts>` is the producer's `time_ns()` at write time, zero-padded
to 20 digits, so sorting the names gives arrival order (ids start with hashes and types, so the id alone does not). The order is by
the producer's timestamp, not by the moment the file lands: a producer that stalls between taking `<ts>` and the rename,
or a clock that steps back, can land a file behind one already handled. It is still handled once.
The `id` inside the file is unchanged. Envelope:

| Field | Type | Meaning |
|---|---|---|
| `v` | string | `"coord-1"` |
| `id` | string, `[A-Za-z0-9._-]{1,100}` | unique per feature; a repeat of an id in `seen` is a no-op whatever its payload. Producers must not reuse an id for different data. The producer's own check is best effort (two producers can race); `step` is the authority through `seen` |
| `type` | string | one of the seven below |
| `feature` | string | the feature folder name |
| `ts` | string | ISO time of the producer (information only; the decision uses `now`) |
| `task` | string | task number, where the type has one |
| `attempt` | int >= 0 | must equal the task's attempt, else the input is stale and is ignored |
| `data` | object | per type; text values are one line, at most 2000 characters (`MAX_TEXT`), whole file at most 16384 bytes (`MAX_BYTES`), no secrets |

Text, size and secret rules are the ones of `flowy_events.validate`. `id` is checked by `ID_RE` of `flowy_events`.

| `type` | Producer | Id rule | `data` |
|---|---|---|---|
| `result` | the action wrapper (task 5), from `result.json` or when the process exits | `flowy_events.action_event_id(task, attempt, action, "result")` = `t<n>-a<attempt>-<16 hex>` | `{"action": "<action id>", "type": "<result type>", "data": {...}}` |
| `answer` | `flowy-state` (board, task page) | `action_event_id(task, attempt, action, "answered")` | `{"action": "<action id>", "k": int, "text": str}` |
| `request` | `flowy-state request` (board) | `req-<uuid4 hex>`, chosen by the producer | `{"kind": "add-task" or "revise-plan" or "retry" or "start-task", "payload": {...}}` |
| `pr-state` | the PR-state action (task 7) | `pr-<task>-<pr>-<obs>`, `<obs>` = first 16 hex of sha256 over `head`, `state`, `ci`, `unresolved`, the PR's GitHub `updatedAt`, the id and attempt of the latest CI run, and `base`, `draft`, `review` when present | `{"pr": int, "state": "open" or "merged" or "closed", "head": str, "ci": "pending" or "passed" or "failed" or "none", "unresolved": int}`, optional `"base": str`, `"draft": bool`, `"review": str` (`reviewDecision`, may be empty; a wrong type is rejected) |
| `state-change` | `flowy-state` (every write that is not one of the types above) | `sc-<uuid4 hex>` | `{"op": str, ...}`, see below |
| `timer` | the coordinator, for a timer in `state.timers` that is due | `timer-<timer id>-<digits of its due time>` (cut and hashed above 100 characters) | `{"timer": "<timer id>", "kind": "action-timeout" or "wake"}` |
| `need-result` | the `need-session` helper (`bin/flowy_need.py`) | `need-<task>-<need id>-<8 hex of sha256(since)>`, the same for one raise | `{"need": str, "since": str, "decision": "retry" or "escalate", "note"?: str (retry, at most 2000), "reason"?: str (escalate), "spawn"?: str, "session"?: str}`; `step` applies it (task 3 of #569); the loop sets its `ts` to the time the file was written (the name's time_ns), and a result written after the owner's deadline escalates |

`result.type` is one of the values of `flowy_flow.RESULTS[kind]` for the open action (`branch-ready`, `tests-written`,
`red-ok`, `red-invalid`, `red-unjudged`, `committed`, `implemented`, `generated`, `checks-passed`, `checks-failed`,
`fixed`, `review-done`, `verified`, `shipped`, `visual-done`, `visual-failed`, `ci-passed`, `ci-failed`, `final-checked`, `signed-off`, `changes-requested`, `decided`, `pr-fixed`, plus
`question`, `blocked` and `step-failed` for every kind except `decider`), or `agent-exited` (written by the wrapper
when the process ends without a result). `result.data` is what `flowy_flow.decide` reads today (for example
`checks-failed` needs `failed`, `shipped` needs `pr`, `decided` needs `decision`).
A `visual-ok` question waits without a decider, and only the answer to that need starts `signoff` with `signoff_answer`.

Why `pr-state` carries `updatedAt` and the CI run: an id built from `state` and `ci` alone repeats when a PR is
closed, reopened and closed again, or when CI is rerun on the same head, and `seen` would drop the real change.
`unresolved` is part of the hash for the same reason. `step` also ignores an observation that equals the one stored
in the task (`head`, `state`, `ci`, `unresolved`), so extra ids from a harmless `updatedAt` change cost nothing.

Replay rules:

- The id of an input already in `state.seen` changes nothing (AC-2). `seen` keeps the last 500 ids.
- An older replay is stopped by the checks that do not need `seen`: the attempt is not the task's, or the action is
  not open (`flowy_events.open_action`), or the answer is not expected (`flowy_events.waiting_for`).

`state-change` `op` values (the writes of `flowy-state` that exist today):

| `op` | Fields | Today's command |
|---|---|---|
| `task` | `task`, `set`: object of `stage`, `title`, `issue`, `pr`, `branch`, `base`, `session`, `note`, `worktree`, `depends`, `run_in`, `runner`, `plan_hash` | `flowy-state <F> task <n> k=v` |
| `stage` | `stage` | `flowy-state <F> stage <stage>` |
| `phase` | `phase` | `flowy-state <F> phase <name>` |
| `event-done` | `task`, `event`: the row id | `flowy-state <F> event-done <id>`; adds the id once to `tasks.<n>.handled` |
| `feature` | `set`: object of `branch`, `pr`, `pr_issues` | `flowy-state <F> feature k=v` |
| `link` | `issue`, `repo`, `force` | `flowy-state <F> link` |
| `orchestrator` | `session`, `pane` | `flowy-state <F> orchestrator` |
| `budget` | `budget`: a number, or null to clear it; sets `budget_usd` | `flowy-state <F> init --budget N` (`none` sends null; only when the value differs) |
| `config` | `config`: the flow config | `flowy-state <F> init` (only when the rebuilt config differs; refused while a task has a flow) |
| `need` | `need`: `{id, text, task, options?, reply?, to?, poll?, kind?}` | `flowy-state <F> need ...` |
| `answer` | `id`, and `text`, or `delivery` (`sent` or `failed`) with `reason` | `flowy-state <F> answer <id> ...` |
| `done` | `id` | `flowy-state <F> done <id>` |
| `request-done` | `rid` | `flowy-state <F> request-done <rid>` |
| `pause` | `task` | `flowy-state <F> pause <n>` |
| `release` | none | `flowy-state <F> release` |
| `close-hold` | `tasks` (task numbers), `feature` (bool) | `flowy-state <F> close` and the answer `close task <m>`: stops the open actions and holds scheduling of the tasks (`coordinator.closing`); no stage changes; sent before the first `gh` call |
| `close` | `tasks`, `feature`, `task`, `reason` | the same command, after every `gh` call succeeded: records `closed` and drops the hold |
| `close-release` | `tasks`, `reason` | the same command when a `gh` call failed: drops the hold; a task it stopped is `blocked` with the reason |
| `cleanup` | `feature`, `tasks` (statuses), `worktrees` (`{task: path}` cleared) | `flowy-state <F> cleanup`: records the cleanup statuses and clears a task's `worktree` only when it still holds the named path |
| `sync` | none; the coordinator reads merged PRs through `pr-state` inputs | `flowy-state <F> sync` |

An `answer` to a need that belongs to an open question of a flow is sent as an `answer` input instead (id rule above),
so the flow takes it. `flowy-state request` is the `request` input. Read-only commands (`wait`, `events`, `show`,
`check-msg`) keep reading `state.json` and write no input.

A caller of `flowy-state` waits for the outcome: the coordinator writes `outcome/<id>.json` (`{"ok": true}` or
`{"ok": false, "reason": str}`) after the save, and the caller reads it with a time limit (task 9).

The `need-session` helper (`python -I flowy_commands.py need-session <feature dir> <task> <need id> <since> <timeout>`,
[ADR 0083](adr/0083-no-resident-model-session-one-short-session-per-need.md)) claims the raise, then runs one headless
`orchestrator` session with the tools `Read`, `Grep` and `Glob` only (no MCP, no slash commands) and the cap
`sessions.budget_usd.orchestrator`. The brief is at most 8000 characters: the need text as data, the task fields and
paths, no file content. The session ends with one line `FLOWY-NEED-DECISION {json}`: `retry` (optional `note`, at
most 2000 characters) or `escalate` (`reason`). No provider other than `claude`, a need that is not open, a failed
budget lookup, a budget cap, a non-zero exit, a timeout or unreadable output each give an `escalate` input with the
reason. The ledger row (with `need` and `since`) is written before the launch and the cost snapshot before the input;
`cost.md` lists the sessions per need. The helper never writes `state.json`.

Examples:

```json
{"v":"coord-1","id":"t1-a1-3f9c2b7a41d0e855","type":"result","feature":"720_feature-coordinator","task":"1","attempt":1,
 "ts":"2026-12-27T14:02:11","data":{"action":"t1-a1-9a0c1d2e3f405162.0","type":"checks-failed","data":{"failed":["lint"]}}}
```

```json
{"v":"coord-1","id":"t2-a1-77aa10cc92be4d01","type":"answer","feature":"720_feature-coordinator","task":"2","attempt":1,
 "ts":"2026-12-27T14:05:40","data":{"action":"t2-a1-0b1c2d3e4f5a6978.1","k":1,"text":"use the shared fixture"}}
```

```json
{"v":"coord-1","id":"req-5c1f0e9d7a3b4c2e8d6f1a0b9c8d7e6f","type":"request","feature":"720_feature-coordinator","ts":"2026-12-27T14:06:00",
 "data":{"kind":"start-task","payload":{"task":4,"force":false}}}
```

```json
{"v":"coord-1","id":"pr-3-731-9c41e07b5a2d8f13","type":"pr-state","feature":"720_feature-coordinator","task":"3","attempt":1,
 "ts":"2026-12-27T14:10:02","data":{"pr":731,"state":"open","head":"4be1f09a77c2d3e4f5a6b7c8d9e0f1a2b3c4d5e6","ci":"pending","unresolved":0}}
```

```json
{"v":"coord-1","id":"sc-0f8e7d6c5b4a39281706f5e4d3c2b1a0","type":"state-change","feature":"720_feature-coordinator","ts":"2026-12-27T14:11:30",
 "data":{"op":"task","task":"1","set":{"stage":"pr-review","pr":721}}}
```

```json
{"v":"coord-1","id":"timer-t3-a1-1a2b3c4d5e6f7081.0","type":"timer","feature":"720_feature-coordinator","task":"3","attempt":1,
 "ts":"2026-12-27T15:02:00","data":{"timer":"t3-a1-1a2b3c4d5e6f7081.0","kind":"action-timeout"}}
```

## 3. State

`state.json` keeps the shape that exists today. The coordinator adds one block and does not rename or move a field,
so the readers (`flowy-state`, the board, the task page, hooks, stats, cost, cleanup) keep working (AC-7).

Feature level (set by `flowy-state init`, `bin/flowy-state` around line 2166):

| Field | Type | Read by the board |
|---|---|---|
| `feature` | string | fallback name, sort key |
| `title` | string | header |
| `ticket` | string or null | no |
| `stage` | `todo`, `planning`, `decomposition`, `in-progress`, `release-ready`, `released`, `closed` | groups and sections |
| `phase` | `specs`, `plan`, `approved`, `running`, `waiting-review`, `fixing`, `merged`, `synced`, `done` | header |
| `repo` | string or null | no |
| `budget_usd` | number or null | header and budget line |
| `orchestrator` | `{session, pane}` or null | no |
| `needs` | list of needs | inbox, counts |
| `tasks` | object keyed by task number as a string | counts, inbox, timeline |
| `created`, `updated` | ISO time | order, header |
| `engine` | `"coordinator"`, new, set once at the start of the feature | no (AC-6) |
| `coordinator` | object, new, see below | no |

A need is `{id, text, task, since}` plus the optional `options` (list), `reply` (`"board"`), `to` (`"<session>[:<pane>]"`),
`poll` (bool), `kind` (`"question"`, `"plan-review"` or `"visual-ok"`), `answer`, `answered`, `delivery` and `delivery_error`.
A request is `{id: "r<k>", kind, payload, status: "open" or "done", since}`; the coordinator assigns `k`.

Task level:

| Field | Type | Read by the board |
|---|---|---|
| `stage` | `todo`, `implementation`, `ai-review`, `pr-review`, `testing`, `release-ready`, `merged`, `released`, `failed`, `blocked`, `stalled`, `closed` | groups, stale check, timeline |
| `title`, `note`, `runner`, `branch`, `base`, `worktree`, `issue` | strings (`issue` int) | no |
| `depends` | list of task numbers | task graph |
| `updated` | ISO time | stale age |
| `session` | string | stale check against live sessions |
| `pr` | int | timeline (truthy means PR review was reached) |
| `attempt` | int | no |
| `flow` | the flow object of `flowy_flow.decide` (task, step, open, counters), as today | no |
| `run` | `{attempt, started, request?}` kept in old states, unused; the coordinator does not write it | no |

The `flow` task fields that `decide` keeps are listed in `bin/flowy_flow.py` (`step`, `open`, `count`, `round`,
`fixes`, `reviewed`, `retries`, `continuation`, `question`, `findings`, ...). `open` is a list of
`{kind, id, status: "pending" or "started"}`; action ids are `<input id>.<i>`.

New block (`state.coordinator`):

| Field | Type | Meaning |
|---|---|---|
| `seen` | list of strings | the last 500 input ids handled |
| `outbox` | list of commands | commands saved but not yet confirmed as run |
| `timers` | list of `{id, due, kind, task}` | `due` is an ISO time; `action-timeout` per open action, `wake` for a retry delay, `pr-poll`, `wrapup` (the timeout of a wrap-up helper, `WRAPUP_TIMEOUT` 1200 s, and the retry after a failure, `WRAPUP_RETRY` 300 s, at most `WRAPUP_MAX` 5 attempts; see `coordinator.wrapup`) and `need-session` (`{id, due, task, need, since}`: the deadline of a need session, due = start + `sessions.need_timeout_seconds`; it fires once and escalates the need) |
| `seq` | int | number of inputs handled; used for the `updated` order; request ids are `r<k>` with k above `seq` and every stored request number |
| `need_session` | `{on, timeout}` or `{on: false, why}` | a fact the loop hands to `step` (from `sessions.need`, `sessions.need_timeout_seconds` and the provider check); never saved |

Need sessions (ADR 0083): a stop need `stop-<n>-a<k>` that `step` raises gets an `owner` (`{since, started, timeout}`, later `decision: "retry"` or `ended: <reason>`) when a session starts; the task counts it in `need_sessions` (at most 2). While the `owner` is set and not ended, the need has no `reply`, so `flowy-state wait --any` does not list it. A decision `escalate`, a bad or late result, a timeout (the `need-session` timer) or a refused retry ends the owner and sets `reply: board`, `options` (`retry`, `close task <n>`, `leave it`; a closed PR and a stop that cannot start again offer no `retry`), and one `notify`. Stops that get no session (closed PR, no stored flow, open `budget` need or cost above the stop, held plan approval, `developer required`, `sessions.need` off, a provider without read-only tools, or 2 sessions already) get the same `reply` and `options` at once, with the reason in the `why` field. The board answer is applied by `step` with no model: `retry` or free text (a note) is a `retry` request with `need` in its payload (`start-task` for a stop with no flow), `close task <n>` goes through `flowy-state` (close inputs), `leave it` drops the need. A refused or closed retry raises the need again with the reason.

`step` takes `now` as an argument and stamps `updated`, `since` and `due` from it.

## 4. Commands

`step` returns a list of commands. Each has an `id` (`<input id>.c<i>`, or the action id for `launch`), a `type` and a
`task`. The loop runs them after the save. Every command must be safe to repeat, because the outbox is run again after
a crash.

| `type` | Fields | What it does | Why a repeat is safe |
|---|---|---|---|
| `launch` | `action` (id), `kind`, `task`, `attempt`, `timeout`, kind fields (`name`, `failures`, `findings`, ...) | starts the wrapper of the action | the wrapper creates `.run/actions/<id>/claim.json` exclusively (`flowy_actions.claim`); a second launch finds the claim and does nothing |
| `stop` | `action` | stops the process group recorded in `proc.json` | stopping a group that is gone is a no-op |
| `poll-pr` | `task`, `pr` | background action: reads the PR with `gh` and writes a `pr-state` input | read only; the input id is a hash of the observation, so the same observation is a duplicate and a real change is not |
| `need-session` | `task`, `need`, `since`, `timeout` | background helper: one read-only session for one stop raise, writes one `need-result` input | the helper's exclusive claim per raise (`tasks/<n>/.run/need/<need>-<hash>/claim.json`); a second start writes nothing |
| `merge-pr` | `task`, `pr`, `head`, `base` | background action (`coordinator.merge_task_prs`, ADR 0084): `python -I bin/flowy_commands.py merge-pr <feature dir> <task> <pr> <head> <base>` (log `tasks/<n>/.run/merge.log`) re-reads the PR live and refuses on any difference (head, base, checks, threads, review decision, ship gate, `git.base`); else `gh pr ready` (a draft) and `gh pr merge --squash --match-head-commit <head>`; a failure is one notification; then a fresh `poll` writes the merged `pr-state` | one attempt per head (`task.merge_tried`, and a `merge-<pr>-<head>.launch` marker in `tasks/<n>/.run` that starts one helper per head, removed when the start fails; the CLI takes a `merge-<pr>-<head>.claim` before its first write, so no entry path tries a head twice); right before each write the saved state, the setting, the finished head and the review evidence are checked again under the feature's `.close.lock`, held through the write, so a close, a need or the setting turned off meanwhile wins (a `flowy-state close` that starts while a ready or merge call runs waits at most `FLOWY_STATE_LOCK_TIMEOUT`, then exits `lock busy` and must be retried); the base is checked again in the last live read (the threads query), so a retarget up to then refuses; a retarget between that read and the merge call is not closed client-side (`gh pr merge` takes no base constraint, accepted limit of ADR 0084): a protection or ruleset on `git.base` is the operator's control; a refusal after a `gh pr ready` that worked is notified; any review summary that is unreadable or names no known outcome, or an unknown review level, refuses; never writes `state.json`; no branch is deleted |
| `feature-pr` | none (`task` is the task that merged) | background action: runs `bin/flowy-feature-pr <feature dir>`, which opens the feature PR, rewrites its body and marks it ready, as `flowy-state sync` does today | the script reuses the PR it finds; `step` emits it only when `flowy_feature_pr_state.needs_run(state)` is true, after a task became `merged`; runs of one feature (also of the wrap-up, and across coordinator restarts) hold one flock and never overlap |
| `notify` | `need` (a need object) | writes a log line and sends one desktop notification through `flowy_notify` (`FLOWY_NOTIFY=off` disables it); a failure is only logged | keyed by the need id; the log line repeats, and a repeat of a notification is harmless |
| `outcome` | `input`, `ok`, `reason?` | writes `outcome/<input>.json` for a waiting `flowy-state` caller | the file is written by rename and the content is the same |
| `cleanup` | `task`, `what` (`worktree`, `session` or `merged`) | removes what a finished task left; `merged`: with `cleanup.auto`, runs `flowy-state <F> cleanup --auto` in a helper (its child has no agent-session variables) once no `close-session` or `cleanup` helper runs | removing what is gone is a no-op |
| `wrapup` | `task`, `signature`, `attempt` | the model-free wrap-up (`bin/flowy_wrapup.py`): cleanup pass, feature PR ready, `cost.md`, `report.md` with a `templates:` line, the feature path committed in the workspace repo; waits for the `feature-pr`, `cleanup` and `close-session` helpers; sends one `wrapup` state-change input | a step marker per signature in `.run/wrapup.json` skips the steps that are done |

Examples:

```json
{"id":"t1-a1-9a0c1d2e3f405162.0","type":"launch","task":"1","attempt":1,"action":"t1-a1-9a0c1d2e3f405162.0","kind":"check","name":"lint","timeout":1800}
```

```json
{"id":"t3-a1-5e6f7a8b9c0d1e2f.c0","type":"stop","task":"3","action":"t3-a1-1a2b3c4d5e6f7081.0"}
```

```json
{"id":"pr-3-731-9c41e07b5a2d8f13.c0","type":"poll-pr","task":"3","pr":731}
```

Both PR commands start `python -I bin/flowy_commands.py poll-pr <feature dir> <task> <pr>` or `... feature-pr <feature dir>`
as a detached process (Popen and forget; output in `tasks/<n>/.run/poll.log` or `<feature dir>/feature-pr.log`). The loop
never runs `gh`, git or waits.

`poll-pr` runs `gh pr view <pr> --json state,mergedAt,headRefOid,updatedAt,url,statusCheckRollup` in the feature's
`repo` folder, with the token of `github.token_cmd`, and for an open PR one `gh api graphql` call that counts the
unresolved review threads (100 per page, at most 10 pages; more is a failure). `ci` is `pending` when any check is not completed, else `failed` when any check
did not succeed (`SUCCESS`, `NEUTRAL`, `SKIPPED` do), else `passed`; `none` without checks. The input has the `attempt` of
the task in `state.json` and the id of section 2. A `gh` failure, a timeout (`FLOWY_GH_TIMEOUT`, 20 s), an answer that is
not JSON, or a PR that is not found: nothing is written, one line goes to the log, the exit code is 1 and the state is
untouched. The next poll (a `sync`, a restart) is the retry. `feature-pr` has the same rule (limit
`FLOWY_FEATURE_PR_TIMEOUT`, 120 s); the script records the feature `pr` and `pr_issues` through `flowy-state ... feature`.

### A task PR that conflicts with its base ([ADR 0080](adr/0080-merge-the-base-into-a-conflicting-task-branch.md))

The CI wait of a task (`flowy-tick-step ci`) asks `gh pr view <pr> --json mergeable,headRefOid,baseRefName` at every
poll. When GitHub says `CONFLICTING` for the local head, the wait ends with `ci-conflict` whatever the checks show;
`UNKNOWN` is polled again and a failed view is ignored. Both engines run the same flow step:

1. `merge-base` fetches `origin/<base>` and merges it (`--no-ff`, never a rebase, never a push). A clean merge gives
   `base-merged`, and the task goes through generate, the checks, the gate and commit again before `ship` pushes
   and `ci` waits anew. No review round runs.
2. Text conflicts give `merge-conflicted` and a `fix` action with `source: conflict`; the agent edits the listed files,
   then `merge-base --conclude` checks that no conflict marker is left, adds only those files and commits.
3. A failed fetch, tracked changes in the worktree, a refused merge, a conflict without text markers (modify/delete,
   binary, rename) or markers left end in `blocked` with cause `conflict` (after `git merge --abort` when a merge was
   started). The task stops with "merge conflict with <base> (PR <n>): <reason>"; `retry` runs the recovery again.

At most 2 recoveries run per attempt; a third `ci-conflict` stops the task. The journal has one `merge-base` line per
recovery (`conflict: <base> merged cleanly`, `... agent to resolve <files>`, `... merged after resolution`).

When polls start (`step` is the only place that decides):

- `state-change` `sync`: one `poll-pr` per task that has a `pr` and is not `merged`, `released` or `closed`.
- A restart of the coordinator: `recover` (run by the loop at every start) adds the same polls, with the ids
  `recover-poll-<task>-<pr>`. So a coordinator that starts for any reason first looks at the open PRs.
- `feature-pr` is also emitted by `sync` and by `recover` whenever `needs_run(state)` is true (a failed or timed out
  update is tried again; the helper checks `needs_run` itself, so a repeat is harmless). It is not started while a
  previous `feature-pr` helper of the feature still runs; the next `sync` or start asks again.
- State-change op `wrapup` (`signature`, `attempt`, `ok`, `reason`, `report`): the result of the wrap-up helper; it counts only for the stored `coordinator.wrapup` record `{signature, attempts, status (running, waiting, done, failed, dropped), reason}` with that signature and attempt while it runs, and only while every live task is still merged with that signature. `ok` ends it and sends one notification (the detached sender writes `.run/notified-<key>` only after the notifier confirmed the send, and checks, sends and marks under an flock on `.run/notified-<key>.lock`, so a replayed outbox does not send it twice); a failure or the timeout waits for the retry timer. A record whose set changed (a task added, the feature ended) or whose plan approval is missing again becomes `dropped` with no timer; a deferred or running helper of it stops before its next step. Attempt numbers of a signature are never reused: `coordinator.wrapup_history` keeps every signature's attempts, status and reason (no eviction), so a set that comes back goes on from there; a `done` or `failed` set gets its record back and never runs again, and one whose `WRAPUP_MAX` attempts are used up (its last one dropped) fails with one notification. The signature is a hash of the task numbers and PRs of the non-closed tasks; a wrap-up starts when all of them are `merged` or `released` and no record has the signature.
- The `pr-poll` timer: while a task has an open PR, `coordinator.timers` holds one `pr-poll` timer (armed by every `step` and by the restart, also while a plan approval is held). It fires every `coordinator.pr_poll_seconds` (default 120, at least 30; the loop reads it once per process and hands it to `step` as the fact `coordinator.pr_poll`, which is never saved). A firing runs one `poll-pr` per open task PR and the timer is armed again; a failed poll writes nothing and is tried again at the next firing. Firings are not kept in `seen`; the `due` of the input must match the stored timer, so a replay does nothing.

A command never decides. If a command fails, the wrapper or the poller reports through the inbox (`result` with
`step-failed`, or `agent-exited`), and `step` decides what follows.

## 5. What stays as it is

- `decide()` and its fixtures (`tests/fixtures/flow/transitions.json`, 84 cases) stay the core of the task flow.
  `step` calls it for a `result` or `answer` input and adds scheduling (`flowy_schedule.plan`: the cap, dependencies
  that are `merged` or `released`, request order), recovery and timers around it.
- Briefs, workflow steps, mechanical scripts and the review policy do not change.
- There are two engines: `coordinator` (the default) and `model`, which keeps its own path. A feature keeps the engine it started with (`flowy-state <F> engine coordinator` moves an idle old one).
- `events.jsonl` stays as the log of accepted 1.1 events; the coordinator appends to it after the save, skipping ids
  already there. It is a record, not the source of truth.

## 6. Open points for the review

- `coord-1` as the envelope version.
- `seen` is capped at 500 ids; older replays rely on the attempt and open-action checks.
- `flowy-exec` of the plan's consumers table is the action wrapper of task 5; no command of that name exists on main.

## 7. Fields added by `step` (task 3)

Fields the pure `step` reads or writes that sections 2-4 did not list. The module docstring of `bin/flowy_step.py` has the rules.

- `state.coordinator.cap` (whole number from 1, default 2): the cap on running tasks. `state.coordinator.cost` (`{total}` or `{error}`): kept by the loop; with `budget_usd` set and no readable cost, automatic starts stop and a `budget` need is raised (as `flowy_schedule.budget_stop`). `state.coordinator.config`: the fallback flow config for `start-task`, used only when a task has no plan fact; it carries `visual: true` when the workspace has `design.reference`, and `flowy-state <F> init` sends a rebuilt config while no task has a flow. The flow config of a task comes from its own `tasks/<n>/0_plan.md` (`review` level and its reviewers) at start, retry and PR round (section 9).
- `state.coordinator.outbox`: `step` appends its commands itself, without duplicate ids, so state and commands are one value. The loop removes confirmed ones with `outbox_done`.
- `timers`: `action-timeout` entries have id `to-<action>` and an extra `action` field. A due timer stops the action and records `agent-exited {timeout: true}`. `due_inputs(state, now)` builds the `timer` inputs. Nothing creates `wake` timers yet. Input ids over 100 characters are cut to a prefix plus a hash.
- `now` must be a naive ISO time.
- `request` records are `r<seq>` with the number of inputs handled including this one (the first is `r1`), and can carry `waiting` and `refused`. `start-task` may carry `config` and `pr_round: {round, only, escalate, ci, id, checks}`.
- `coordinator.merge_task_prs`: the setting, a fact the loop hands to `step` and never saves. `task.merge` (`{head, ts}`): the last head a `merge-pr` was emitted for; `task.merge_tried`: every such head. A task held by `coordinator.closing` is not merged. `task.finished` (`{attempt, open}`): set when the flow ends `done` at `final-checked`, with the ids of the critical or major findings still open. `task.review_limit`: true once the flow stopped with a `review limit` reason. Merge rule: see the module docstring of `bin/flowy_step.py`.
- `pr-state`: an observation equal to `task.pr_state` is ignored. Merged -> `merged`; closed -> `failed`; otherwise unchanged. An observation never starts a PR round, whatever the CI or the threads say ([ADR 0041](adr/0041-run-pr-fix-rounds-in-the-task-flow.md)); a round starts on request (section 9).
- Recovery: `recovery(state, facts)` and `recover(state, facts, now)` take, per open action, `{claim, alive, result, age, code, unproven, pending, capped, recorded, refused}` and give `record`, `stop`, `relaunch` or `leave`.
- An input that fails for one task blocks that task only (stage `blocked`, a need `stop-<n>-a<attempt>`); a malformed envelope raises `ValueError` and the loop moves it aside.
- `seen` holds ids only. A repeat of a handled id is a no-op whatever its payload (decided: no payload hash). The `answer` field `k` is ignored.
- `bin/flowy-exec` (task 5): `flowy-exec run <feature dir> <launch.json|-> [--grace S]` and `flowy-exec stop <action folder>` or `stop <feature dir> <task> <action id>`. The `launch` command also needs `argv` (run without a shell) and optional `cwd` and `grace`; the loop that builds the command adds them. The agent gets `FLOWY_RESULT` and `FLOWY_ACTION` and the wrapper's environment. `proc.json` holds `pid` (= `pgid`), `boot`, `started`, `wrapper`, `wrapper_started`. A result that cannot be delivered, or does not fit the kind, becomes `agent-exited` with `rejected`; a timeout or a stop always reports `agent-exited` with `timeout` or `stopped`. A `stop` marker is written only for a running or not yet started agent and is never removed, so recovery must not relaunch a stopped action.
- `bin/flowy-coordinator` (task 6, `flowy coordinate <feature>`): the loop never builds an agent spec. The `launch` command it writes (`tasks/<n>/.run/specs/<action>.launch.json`) runs the shim `flowy-coordinator agent <feature dir> <task> <action>` inside `flowy-exec`; the shim builds the spec (`flowy ws`, `yq`, `git`) and execs the script or the agent. A spec that cannot be built exits with code 3 and is reported as `agent-exited`. The agent runs headless; inside agterm `flowy-exec` also shows it in a companion session (task 8, [runtime.md](runtime.md)), and `cleanup` with `what: session` closes the task's sessions in a background helper. `cleanup` with `what: worktree` is only logged: the coordinator removes no worktree itself. With `cleanup.auto` it runs `flowy-state <F> cleanup --auto` as a child (`what: merged`, at each PR poll and at wrap-up). `flowy-state <F> cleanup` removes it in the calling command and sends the result as a `cleanup` input, which only records the status (section 9).
- The loop exits when no flow has an open action and no timer is set; an open task PR keeps the `pr-poll` timer. A task that waits for an answer has no open action, so a starter of section 8 starts the coordinator again. A failing command is logged and counted as run; it never stops the loop. A refused `request`, `answer` or `state-change` input gets `outcome/<id>.json` with `ok: false` and a one-line reason. A refused timer input is written once per process; the timer stays in `state.json`.
- Test hook: `FLOWY_TEST=1` with `FLOWY_COORDINATOR_AGENT=<script>` replaces the agent only when the script lies inside the feature folder; `FLOWY_PR_POLL=off` (with `FLOWY_TEST=1`) arms no `pr-poll` timer.

## 8. What starts the coordinator again

The coordinator exits when no action is open, no timer is set, no background helper is running and the inbox is empty
(section 1). A background helper (`poll-pr`, `feature-pr`, `need-session`) counts as running until its process exits, which is bounded
by its gh time limit (`FLOWY_GH_TIMEOUT`, `FLOWY_FEATURE_PR_TIMEOUT`). The loop keeps reading the inbox meanwhile, and
once the last helper has exited it reads the inbox once more before it releases the lock. So a start that polls the
open PRs handles the answers in the same run: a merge starts the dependent task before the process exits.

`need-session` calls `wake` once after it wrote its `need-result` input (one start per raise, so it cannot loop).

While a task PR is open the `pr-poll` timer keeps the coordinator running, so a merge is noticed within one `coordinator.pr_poll_seconds` interval (plus one loop step). After a kill, the stored timer makes `wake` start it again. No daemon polls while no coordinator runs (#935).

`wake` (`bin/flowy_wake.py`, [ADR 0079](adr/0079-wake-the-coordinator-and-the-orchestrator.md)) starts a coordinator only
for an `engine: coordinator` feature whose `coordinator.lock` is free and that has an inbox input, an open action, a
timer or an unrun command. While a plan approval is held, only inbox inputs, timers other than `action-timeout` and
commands that are not held count. The lock stays the one guard against a second coordinator, so a live one is never
doubled. `FLOWY_WAKE=off` disables `wake`.

| Starter | When | Limit |
|---|---|---|
| `flowy-exec` | after it delivers a result | none |
| `flowy-state <F> wait --any` and the board sync pass | while they wait or run, through `wake` | at most once per 60 s per feature |
| a writing `flowy-state` command (board, task page, hooks, `sync`) | after it writes its input | none |
| the board's auto-sync | queues `sync` only with an open PR to poll or a feature PR still to open or update | at most once per 60 s |
| `flowy coordinate <feature>` | by hand or from automation | none |

A helper (`poll-pr`, `feature-pr`) never starts the coordinator (a start polls again, which would loop).

When a person is still needed: nothing runs by itself, so a coordinator killed with no living `flowy-exec` wrapper, no
`wait --any` and no board stays stopped until one of the starters runs. A merge is noticed only at the next start that
polls; no timer or daemon polls GitHub while nothing runs. A coordinator that crashes on start is started again by each
later starter; see `coordinator.log` in the feature folder. What the coordinator does not do itself (`release`, saving
templates, escalated stops and questions, which go to the developer on the board) is listed in [runtime.md](runtime.md).

## 9. Plans, PR rounds, close and cleanup

**Task plan.** The flow config of a task comes from its own `tasks/<n>/0_plan.md` (`review` level and its reviewers), not from the feature default, at start, retry and PR round.

- `plan_hash` is stored on the task at start. A plan changed mid-run stops the final step.
- An approved scope answer adds the `Files` row to `0_plan.md` and stores the new `plan_hash`.
- The text of a `start-task` request is added to the plan as a developer note, so the implementer gets it.
- `worktree: false` is refused: `a coordinator task always uses a worktree`.
- A plan that cannot be read is refused with its error (`task <n>: <error>`); `coordinator.config` is used only when there is no plan fact.

**PR fix round.** A round starts only on request ([ADR 0041](adr/0041-run-pr-fix-rounds-in-the-task-flow.md)); no poll starts one. Request it with `flowy-state <F> request start-task '{"task":n,"pr_round":{"only":[...],"escalate":false}}'`; for a CI-only round add `"ci": true` inside `pr_round`.

- It is refused unless `tasks/<n>/pr/comments.json` is a complete read of this PR and is newer than the last `pr/round-<k>.md` (the `round_items` rules of `bin/flowy_pr_round.py`). With `"ci": true` a complete read with no items is accepted when the PR has a failed check, and the fixer gets the failed checks.
- Before the fixer, once per round (not again when that round is relaunched), the worktree is brought to the PR branch head and every row of `pr/replies.json` is set to `approved: false` ([ADR 0026](adr/0026-agent-trust-boundaries-and-role-permissions.md)): a reply is posted only with an approval given after the round that wrote it. A missing file is no error; a file that is not a list of objects is.
- A preparation failure, and an Antigravity PR fix inside agterm, leave the task `blocked` with the reason in its need `stop-<n>-a<k>`.
- A retry of a shipped task also brings the worktree to the branch head.

**Close and cleanup.** `close`, `close --task <n>` and the `dep-<m>` answer `close task <m>` are run by the calling command, which does the outward actions and refusals of `flowy-state close` (a merged PR is refused, `--expect` is checked). The coordinator gets two inputs. The first (`close-hold`) stops the open actions and holds the scheduling of the closed tasks; no stage changes. The second (`close`) records `closed` after every `gh` call succeeded. A failed `gh` call sends `close-release`, which releases the hold. A rerun finishes a partial or interrupted close and leaves no hold behind.

`cleanup` (also `cleanup --auto` and the board's pass) removes what it removes for a `model` feature, with the same refusals ([ADR 0031](adr/0031-safe-and-automatic-feature-cleanup.md)). The agent-session refusal is checked by the calling command before anything is queued. The removal is done by the calling command; the `cleanup` input only records the result. Only the coordinator writes `state.json` ([ADR 0057](adr/0057-run-each-feature-in-one-coordinator.md)); nobody edits it by hand.
