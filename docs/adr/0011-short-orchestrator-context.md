# 11. Keep the orchestrator's context short

Status: Accepted
Date: 2026-12-04
Supersedes: - | Superseded by: 0027 (in part)

## Context
The orchestrator is one long Opus session for the whole feature: specs, plan rounds, approval, analyze, then a wait-verify loop per task. Each turn re-reads everything before it, so the later tasks of a multi-task feature are the most expensive turns of the run, though they need only `state.md`, the task plan and the result. `state.md` already holds a resume point (`Next`) and the skill resumes from it. The read guard (`read_guard.models`, default `[opus]`) keeps large files out of Opus sessions only; Sonnet sessions may read files whole.

## Decision
- The orchestrator ends its session at two points and continues in a fresh one from `state.md`: after plan approval and analyze (before the first task), and after each task is verified. In agterm it starts the next orchestrator session itself (`flowy-spawn --top --role orchestrator`, brief: "resume <feature>"); in harness mode it tells the developer to run `/flowy-feature <feature>` again, or continues after `/compact` when the developer prefers one session.
- `state.md` gets what a fresh session needs to verify a task: the AC → task map and the per-task checklist from step 5.
- `read_guard.models` defaults to `[opus, sonnet]`.

## Alternatives considered
- Rely on automatic context compaction - it summarizes unpredictably and late; the cost has been paid by then.
- One session per task for the orchestrator only in big features - adds a rule to remember; resuming from state.md is already supported.

## Consequences
- Good: per-task orchestrator turns cost the same for task 5 as for task 1; resume is exercised on every feature, so it stays working.
- Bad / cost: a new session re-reads specs and state (small, cached for the rest of the session); one more step for the developer in harness mode.
