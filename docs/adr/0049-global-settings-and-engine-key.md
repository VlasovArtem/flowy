# 0049. Read settings from a global file and a workspace file, and name the runner setting `engine`

Status: Accepted
Date: 2026-12-25
Feature: 432_config-setup
Supersedes: - | Superseded by: -

## Context
Settings live only in the workspace `flowy.yaml`; `cleanup` can only be changed by hand and has no global default ([ADR 0031](0031-safe-and-automatic-feature-cleanup.md): "settings come only from the `cleanup:` section"). Roles and accounts already merge a global file with the workspace (`bin/flowy_agents.py:274-283`). `planning.runner` (`bin/flowy_schedule_inputs.py:47-49`) chooses how the application runs a task, not how it plans.

## Decision
We will keep one key table (type, allowed values, default) in `bin/flowy_config.py` and read every whitelisted setting as workspace `flowy.yaml` over global `$XDG_CONFIG_HOME/flowy/config.yaml` over default. `flowy config` and the board edit both files through that module only. A global `cleanup.auto: true` is a recorded approval for every workspace that does not set `auto: false`, and the tools that set it show a notice. The runner setting becomes the top-level key `engine` (`model|tick`); `planning.runner` stays a read fallback (order: workspace `engine` > workspace `planning.runner` > global `engine` > default `model`) with a one-time stderr warning and is migrated by `flowy workspace update` and the upgrade step. `tasks.<n>.runner` and the `agents.runner` role keep their names.

## Alternatives considered
- Any key editable without a table - no validation, the board could write garbage.
- Keep `planning.runner` - the name is wrong for what it does.
- Global `cleanup.auto` forbidden - the developer chose global defaults.

## Consequences
- Good: one validated path for CLI and board; global defaults.
- Bad / cost: a global `auto: true` can delete for many workspaces; mitigated by the notice and the workspace `auto: false` override.
- Follow-ups: CHANGELOG and upgrade step; `docs/config.md` notes that `cleanup` may also be set globally and maps `planning.runner` to `engine` (accepted ADR texts, 0031 included, stay unchanged).
