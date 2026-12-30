# 0068. Name the planning role `planner` and give `orchestrator` the run

Status: Accepted
Date: 2026-12-30
Feature: 565_planner-orchestrator-split
Supersedes: - (amends 0011 and 0042: role names, and every planner hands over) | Superseded by: -

## Context
`agents.orchestrator` (Opus) names both the planning session and the run, and `agents.runner` (Sonnet) is the session that runs after a hand-over (bin/flowy_agents.py:12-33). Existing workspaces and `~/.config/flowy/agents.json` pin `orchestrator` to Opus, meaning "planner". `flowy resume` hands a planning session over to an execution session only when a non-Claude provider is involved (bin/flowy-resume.py:401).

## Decision
We will use `agents.planner` (Opus) for specs, plan, task plans and analyze, and `agents.orchestrator` (Sonnet) for the run; `runner` is an alias of `orchestrator`. Each roles layer (global, workspace) is read on its own before the merge: a layer with `orchestrator` and no `planner` is legacy, its `orchestrator` is the planner and its run role is its `runner`, else the inherited one, else the merged `coordinator`. `runner` is a read alias: setup saves layers in the new layout. `flowy doctor` warns about a legacy Opus `orchestrator`. No file is rewritten. Every planning resume hands over to a fresh execution session (the launcher change ships in the next PR of this feature).

## Alternatives considered
- Read a legacy `orchestrator` as the run role - pinned workspaces would silently run on Opus and plan on the default.
- Rewrite `flowy.yaml` and `agents.json` on upgrade - edits files the developer owns.
- Keep the names and only change the default - pinned `orchestrator: opus` would hide the saving.

## Consequences
- Good: the run is on Sonnet by default; legacy layouts keep their models.
- Bad / cost: a layer that sets only `orchestrator` to mean the run is read as planner until it adds `planner`.
- Follow-ups: #569 removes the resident session.
