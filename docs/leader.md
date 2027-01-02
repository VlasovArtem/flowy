# flowy lead

## What it is

`flowy lead` runs a milestone's issues one by one while the developer is away. The developer drafts a plan, reads it
and confirms it; only a confirmed, unchanged plan can be run. This version has `plan`, `confirm`, `status` and `run`;
`rules` prints the rules file of a live run.

## Commands

- `flowy lead plan <milestone> | <issue>... --budget USD [--max-added N] [--merge script|developer] [--approver developer|plan_approver] [--leader-model M]`
  writes `<workspace>/leader/<run>/plan.json` for every open issue of the scope (closed issues of a milestone are left
  out). An unknown milestone, an unknown or closed issue or an empty scope writes nothing and says which. It prints the
  required checks and warns when there are none or when `coordinator.merge_task_prs` or `cleanup.auto` is off. One
  short read-only `leader` session may propose only the order, dependencies and questions (`FLOWY_LEAD_DRAFT=off` skips it).
  Edit per-issue `approver` and `merge` in `plan.json` before confirming.
- `flowy lead confirm <run>` (a terminal outside an agent session) prints the whole plan and the required checks,
  asks for `yes` and records the plan hash, checks, base branch and leader model. Confirming again is the only way to
  change a plan or its budget.
- `flowy lead status <run>` prints the plan and its confirmation; it changes nothing.
- `flowy lead run <run> [--leader-model M] [--poll S]` runs a confirmed plan inside agterm (exit 2 elsewhere); see Running.

## Plan fields

| Field | Meaning |
|---|---|
| `run`, `workspace`, `scope` | run id, workspace name, the milestone or the issue numbers |
| `base` | the `git.base` branch |
| `issues` | in order: `number`, `title`, `depends`, `approver`, `merge` |
| `questions` | open questions with a default (`id`, `issue`, `text`, `default`) |
| `out_of_bounds` | what the run never does by itself |
| `stop_conditions` | scope done, red base CI, run budget spent, every remaining issue waiting or skipped |
| `max_added_issues` | most issues the run may add |
| `budget_usd` | run budget |
| `leader_model` | model of the `leader` role (`--leader-model` overrides) |
| `required_checks` | checks found at plan time |

## Files

- `<workspace>/leader/<run>/plan.json`: the plan, written only by `flowy lead plan`.
- `~/.config/flowy/leader/<workspace>-<run>.json`: the confirmation (hash, required checks, base, leader model),
  outside the workspace.

## Run state

Only the run process writes `<run>/state.json` and `<run>/decisions.jsonl` (under `RunLock`, a non-blocking flock on
`<run>/run.lock`; the holder is in `run.lock.json`). `load_state` is read-only. `flowy_lead_step.step(state, event,
now, plan)` is pure: it decides from facts only and never writes the plan.

Issue statuses: `todo`, `starting` (ff or start in flight), `planning`, `running`, `ready-for-merge`, `done`,
`waiting` (with `reason`, until the fact changes), `skipped` (with `reason`).

Facts: `checkout {on_base, clean}`, `base_ci` (`passed|failed|pending|none`), `cost`, and per issue a feature
`{folder, stage, planner_live, branch, all_tasks_merged, partial_plan, tasks, base_prs}`. A session's words are never
a fact.

Commands (intent saved in `state.json` before they run): `ff`, `start`, `rerun` (one per PR head), `report`.

Stop conditions, in order, once each: scope done (`done`), `stopped: red base CI`, `stopped: run budget spent`
(no active work), `stopped: every remaining issue waiting or skipped`. A stop emits one `report`.

## Running

`flowy lead run` verifies the confirmed plan (again before every pass; a change stops the run with `stopped: plan
changed`), takes the run lock (a second process exits 1 and names the holder), then loops: gather facts, `step`, save,
run the commands, feed each result back to `step`, sleep `--poll` seconds (default 60). It ends on `done` or
`stopped: ...` and writes `<run>/report.md` (status and one row per issue). `--leader-model` is kept with the run: a
resumed run keeps the stored model. Running a stopped run again (after the plan was confirmed again, for example with a
higher budget) sets it `running`; issues waiting for the checkout, a fast-forward or a start go back to `todo`.

Facts come from the feature folders (read-only; the folder is found by the ticket, not by its name), `gh pr view`
(state, head, CI with the Actions run and its attempt, conflict, behind), the workspace checkout and the agterm tree.
Nothing a session wrote is read as a fact.

Start: the checkout must be on `git.base` and clean; the leader fetches and fast-forwards it to `origin/<base>` (a
checkout without an `origin` remote has nothing to fast-forward), otherwise the issue waits with the reason. It then
starts one session with `flowy-spawn --top --unbound`; the brief holds the ticket only (`Run /flowy-feature <n>`
and `Rules: flowy lead rules <n>`), and the session binds its own cost to its feature. A failed start is tried 3
times, 60 s and then 300 s apart (`start_attempts`, `next_try`); after the third the issue waits for the developer
and the developer is notified. Once the stage is `in-progress` and the coordinator runs, the leader closes the
planning session it started (`started_by: lead`); it never closes another session.

Restart: the intent is saved before a command runs. After a restart the leader looks for the feature folder of the
ticket with its recorded session, then the stored start result, then a live session named `lead-<run>-<n>`, and adopts
it. With no session list (unknown liveness) it starts nothing and keeps the issue held; only when none is found does
it start once. A persisted `ff` is retried, a persisted `rerun` is not repeated.
A session found only by its name is never closed by the leader. A start after a retry or a restart fetches and
fast-forwards the checkout again first, and waits for the pause and the budget like any other start. A persisted
`rerun` makes the issue wait for the developer (nobody knows whether `gh` ran).

Pause: a feature session whose agterm status is `blocked` (a permission prompt) for 10 minutes pauses the run
(`paused: permission block <session>`): no session starts, the developer is notified once. It goes on when nothing is
blocked. The pause cannot trigger when agterm reports no session status.

## Merging

Under a live `merge` grant, for an issue whose merge rule is `script`, the run merges each PR into `git.base` (the
feature PR, or each task PR of a feature with fewer than 3 tasks): it marks a draft ready, reads the PR again and runs
`gh pr merge --squash --match-head-commit <head>`. Every condition must hold, checked again right before the write
with the feature state read under `.close.lock`; the first one that fails is recorded as the reason and nothing is
written:

- the grant is live with budget left; the recorded plan approval fits the issue's approver (an issue for the
  `developer` approved by a model is not merged and the run pauses and says so);
- `0_specs.md`, `1_plan.md` and the ADR drafts equal the baseline taken when the stage first is `in-progress`, and each
  task plan matches its `plan_hash`;
- the flow of the task (task PR) or of every live task (feature PR) is `done` with nothing open; the review is clean;
- the head is the finished head of the task; for a feature PR every commit is the merge of a recorded task PR at its
  finished head; head and base branches are as recorded, same repository;
- the changed paths are inside the `Files` tables and `## Paths` (approved scope rows count for both), none under
  `.github/workflows/`, no `flowy.yaml`;
- the confirmed required checks are not empty and all successful on the head; no open thread or change request.

Each (PR, head) is tried once; a failed or interrupted merge makes the issue wait for the developer until the head
changes. Without a grant the issue stays `ready-for-merge` (reason `no merge grant: <why>`) and independent issues
go on. A rule `developer` is never merged by the run.

## After a merge

For every PR into `git.base` that is merged (by the run, or by someone else: a decision `merged outside the run` and a
notification) the run reads the check runs of the merge commit until they are not pending. Red stops the run
(`stopped: red base CI`, also before `done`); `unknown` (gh cannot be read) never stops it: after 3 unreadable checks
the run records one decision and goes on, still checking. While a merged PR's CI is pending no merge and no new issue
starts.

When every base PR of an issue is merged (the issue is `done`) the run closes the sub-issues linked to the parent
issue on GitHub and then the parent when all of them are closed (a linked sub-issue that `state.json` does not know
keeps the parent open), then closes the sessions the feature recorded (orchestrator, task sessions) and the one the
leader started. It never closes another session, nor its own. Then it runs `flowy-state cleanup --auto` when
`cleanup.auto` allows it; for a task PR only once the coordinator recorded the merge (task stage `merged`). A failed
step is tried 3 times, then a decision `gave up` and a notification; the run goes on. The run is `done` only after
these steps.

## Questions

Only a plain task question goes to a model: the task flow waits on a `question` need, and the newest question event of
that task has no `kind` (no `scope`, no `test-change`). Every other need (`test-change`, `blocked`, `step-failed`,
scope, visual sign-off, spec and parameter questions, plan approval, budget, dependency, stop) stays with the developer.

The run starts one short read-only `leader` session (tools Read, Grep, Glob; turn limit 8). Its last line is one
decision, `FLOWY-LEAD-ANSWER {json}`: `answer` (with `cite` as `path:line`), `advisor` (one question; one `advisor`
session with turn limit 4 answers in the same shape, and may not ask again) or `developer` (with a reason; required
for destructive data, deletes, security, permissions, budget and scope). Nothing else of the output is used.

An answer is recorded with `flowy-state answer` and starts with `[leader model answer, cites <cite>]`
(`(advisor)` when the advisor gave it); it never starts with `allow`.

A failed, timed-out, invalid session, or one that reports 100K context tokens or more, is not retried: the need stays
with the developer, who is notified. Each need is asked once. A question blocks the loop for at most 10 minutes
(300 s per session). Leader and advisor cost is kept in `<run>/cost/`, counts against the away budget, and each
session's context tokens are in `<run>/sessions.jsonl`.

## Rules for feature sessions

`flowy lead run` writes `<run>/rules.md` at every start: the shipped `skills/flowy-lead/rules.md` plus a `## This run`
section (run id, approver and merge rule per issue, the questions with defaults, out of bounds). `flowy lead rules
<ticket>` prints its path when the ticket belongs to a run with status `running` or `paused` (the newest started if
several; a warning on stderr), else nothing (exit 0). Planning, hand-over and orchestrator sessions run it on start
(one bullet in the flowy-feature skill); a need session's brief carries a DATA line `rules: <path>`. The start brief
stays the ticket only.

## Keep awake

While the run loops, `caffeinate -di -w <pid>` keeps the Mac awake when `leader.keep_awake` is true (default; macOS only).
