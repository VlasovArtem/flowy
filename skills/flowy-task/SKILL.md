---
name: flowy-task
description: Runs one task of a flowy-feature plan (<features>/<feature>/tasks/<n>/0_plan.md, outside the repo) to a draft PR - a coordinator session drives an implementer test-first, flowy-validate, reviewers at the plan's review level, then commits, pushes and opens a draft PR assigned to the developer. Started by flowy-feature; use directly to rerun or continue a single task.
---

# flowy-task

Normally flowy-feature starts it (its step 5). To run one task by hand, do exactly that step for the task: fill [coordinator.md](coordinator.md) with `scripts/fill.sh` and start a top-level session with `flowy-spawn --top --role coordinator --profile coordinator --step task-coordinator`, then wait for `TASK-RESULT`.

The core path: the current session follows coordinator.md itself, with the `implementer` subagent for the implementer and fixer and the review from [review.md](review.md). Extension point: when `~/git/flowy/bin/flowy runtime` prints `agterm`, the cookbook runs them as companion sessions; see `~/git/flowy/docs/runtime.md`.

Files:
- [coordinator.md](coordinator.md) - the coordinator's brief (phases, messages, ship rules).
- [implementer.md](implementer.md) - the implementer companion's brief.
- [review.md](review.md) - review levels, the debate protocol and burden of proof.
- [reviewer-claude.md](reviewer-claude.md), [reviewer-second.md](reviewer-second.md) - reviewer briefs.
- [result.md](result.md) - the result form the coordinator writes.
