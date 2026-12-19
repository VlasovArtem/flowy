# 5. Harness mode keeps the cost split: the coordinator runs as its own Sonnet session

Status: Accepted
Date: 2026-12-04
Supersedes: - | Superseded by: 0032 (under `runner: tick`; in full after its rollout step 7)

## Context
flowy's cost model is "the strong model plans and checks, cheaper models do the rest". In agterm mode the coordinator is a top-level Sonnet session (`flowy-spawn --top --role coordinator`). In harness mode (docs/harness-mode.md) the orchestrator runs the coordinator brief itself, phase by phase, so the whole task - branch, RED/GREEN checks, validation loop, review, PR - runs on Opus, and its context keeps growing for every task of the feature. Opus costs 2× Sonnet per token (`pricing.json`: $4 vs $2 input, $20 vs $10 output). A subagent cannot be the coordinator, because subagents cannot start subagents of their own (the implementer, the fixer, the reviewers).

## Decision
In harness mode the orchestrator starts the coordinator as a separate headless Claude Code session on the coordinator role's model, and waits for its result file:
- `bin/flowy-spawn --headless` (new) runs `claude -p --model <agents.coordinator.model> --permission-mode auto --allowedTools <coordinator profile>` with the filled `coordinator.md` as the prompt, `FLOWY_TASK_DIR`/`FLOWY_STEP` set for the cost hook, output to `<task>/.run/coordinator.log`, in the background.
- The coordinator uses subagents (implementer, reviewer) as harness mode already describes. Instead of `TASK-RESULT` messages it writes `result.md` and a one-line `<task>/.run/status` (`DONE|FAILED|BLOCKED pr=...`); `QUESTION`s go to `<task>/.run/questions.md`, and the orchestrator answers them by resuming the session (`claude -p --resume <id>`).
- The orchestrator waits with a background Bash call (it is re-invoked when the call ends), never with a polling loop.

## Alternatives considered
- Keep running the coordinator in the orchestrator - simplest, but every harness-mode task is billed at Opus rates and the orchestrator's context grows per task.
- Run the orchestrator itself on Sonnet in harness mode - weaker planning and verification, which is where the strong model pays off.

## Consequences
- Good: harness mode costs about the same as agterm mode; the orchestrator's context stays small (one result per task).
- Bad / cost: questions from the coordinator take a resume instead of a message; a headless session is harder to watch (its log is the only view).
- Follow-ups: part of the Claude Code core in 0002; cost hook must bind the headless session to the task (it already reads `FLOWY_TASK_DIR`).
