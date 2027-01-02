# flowy lead

## What it is

`flowy lead` runs a milestone's issues one by one while the developer is away. The developer drafts a plan, reads it
and confirms it; only a confirmed, unchanged plan can be run. This first version has `plan`, `confirm` and `status`;
`run` and `rules` come later and print "not available yet".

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
