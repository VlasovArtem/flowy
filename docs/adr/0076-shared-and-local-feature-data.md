# 0076. Keep machine values of a feature in state.local.json and resolve the repo at read time

Status: Accepted
Date: 2026-12-31
Feature: 869_device-independent-data
Supersedes: - | Superseded by: -

## Context
`state.json` ([ADR 0013](0013-state-json-is-the-source-of-truth.md)) mixes portable facts with values that mean something on one machine: the absolute `repo` and worktree paths, and the agterm ids of sessions and askers. A feature folder committed to git therefore cannot be used on another device. Three code paths write the file and about 40 read it, each with its own `json.loads`. Once the repo resolves on every device, a pulled feature also becomes runnable there, with approvals somebody gave elsewhere ([ADR 0073](0073-away-mode-grant.md)).

## Decision
We will split the stored record, not the record in memory. `bin/flowy_statefile.py` owns the two files:
- `state.json` (shared) never holds `repo`, `orchestrator`, `orchestrator_since`, `tasks.<n>.session`, `tasks.<n>.worktree` or `needs[].to`.
- `state.local.json` (ignored by git, same folder) holds these keys plus `dir` (real path of the folder), `device` (random id from `~/.config/flowy/device-id`) and `adopted`. It is valid only when `dir` and `device` match.
- `load(fdir)` returns one merged dict of the old shape, reading `state.json` first and the local file second. Nothing else parses `state.json`. A valid local file is the only source of these keys; its entries for unknown tasks or needs are dropped.
- `save(fdir, state)` writes the complete local file first, then `state.json`, both by tmp and rename under the writer's lock (the state lock, or `coordinator.lock` for a coordinator feature). The coordinator store passes its fsync. In a foreign feature it writes only `state.json`; only `init` of a new folder, the move of old keys and `adopt` create the local file. A corrupt local file refuses the write. An old `state.json` whose Git probe cannot run (no git, an unreadable index) reads as foreign but also refuses every write, so values that no local file holds yet are never stripped.
- Without a valid local file, keys left in `state.json` by an older version count only when this device has run the feature (an untracked `sessions.jsonl` in a `.run/` of the folder) and `repo` is empty or shares the git common dir of the workspace repo. A path match alone proves nothing: two devices can use the same path. In every other case the feature is foreign: machine keys are ignored.

A foreign feature starts nothing (tick, coordinator, board, requests) until the developer runs `flowy-state <F> adopt`. It has the checks of `flowy away on` (a terminal, no agent session), shows what it enables, asks for a typed confirmation and closes open requests. It writes directly under both locks, never through the coordinator inbox. Adopting keeps a developer's plan approval, drops an AI approval and asks for approval again.

Session ids that are approval evidence (`plan_authors`, `away_review`, `pending_decisions`, `plan_approval`) stay shared on purpose.

`repo` is not stored for a feature of a registered workspace: `load` fills it from `flowy_config.workspace_repo(ws_dir)`, which reads `repo` from `flowy.local.yaml`, else from `flowy.yaml`. `flowy.local.yaml` accepts no other key. For a feature folder outside any registered workspace `repo` is kept in `state.local.json`.

## Alternatives considered
- Store `$REPO` tokens in `state.json` - session and pane ids stay shared, and every commit changes them.
- Start pulled features without a question - agents would run on this machine under an approval from another one.
- Put the local file in `.run/` - teams that commit parts of `.run/` would commit it too.
- One machine-wide file in `~/.config/flowy` - it grows without cleanup and is lost from view of the feature.
- The override in the global `config.yaml` - keyed by workspace name, which may differ per device.

## Consequences
- Good: a clone reads and continues a feature; commits of state show only real progress; one loader.
- Bad / cost: one extra command per feature and device; a moved feature folder must be adopted again; a lock-free reader can see a new local file with the previous `state.json` for a moment.
- Follow-ups: CHANGELOG, an `### Upgrade` item and `flowy workspace update` for `.gitignore`, `docs/trust-boundaries.md`, `docs/config.md`, `examples/workspace.gitignore`.
