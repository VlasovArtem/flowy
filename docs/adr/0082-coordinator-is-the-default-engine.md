# 0082. Make the coordinator the default engine and remove the tick

Status: Accepted
Date: 2027-01-01
Feature: 771_coordinator-default
Supersedes: 0038, 0040, 0043 (in part), 0044 | Superseded by: -

## Context
Three engines run tasks (`model`, `tick`, `coordinator`), so each fix has to consider all of them. ADR 0057 named the default switch and the tick removal as the follow-up of the pilot. The tick's scheduling and recovery are in `bin/flowy-tick`; the coordinator also loads `flow_config` from it and runs `flowy_tick_spec`, `flowy_tick_report`, `flowy-tick-step` and `flowy-action`. A feature keeps the engine it started with (`flowy-state init`). The tick ADRs 0038, 0040, 0043 and 0044 describe the removed code.

## Decision
We will first give the coordinator what only the tick has: the per-task plan, PR fix rounds that start only on request (ADR 0041; the automatic rounds of #720 go), and close and cleanup whose outward actions stay in the calling command while only the coordinator writes state. Then we will make `coordinator` the default `engine` and delete `bin/flowy-tick`, its command and its tests. We will keep the `model` engine. We will not rename the modules both engines used. We will not move existing tick features automatically: `flowy-state <F> engine coordinator` moves one whose tasks are all `todo`, `merged`, `released` or `closed`; any other is finished with the last release that has the tick, or closed. A workspace setting `engine: tick` reads as `coordinator` with a warning, and `flowy workspace update` rewrites it. The engine of an existing feature and task comes from its state, never from the workspace setting.

## Alternatives considered
- Keep the tick as a fallback - every fix keeps paying for it; the reason for #771.
- Remove `model` too - it is the only path where a model coordinator handles open-ended steps; its removal belongs with #569.
- Adopt running tick features into the coordinator - two launch records and claim formats would need translation for a handful of features at most.

## Consequences
- Good: one scripted engine; about 1,450 lines of script and most tick tests go.
- Bad / cost: a tick feature in the middle of a task needs an older checkout to finish; kept modules are still named `tick`.
- Follow-ups: rename the kept modules and `tick.*` keys; #569, #935.
