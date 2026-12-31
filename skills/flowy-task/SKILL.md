---
name: flowy-task
description: Runs one task of a flowy-feature plan (<features>/<feature>/tasks/<n>/0_plan.md, outside the repo) to a draft PR - a coordinator session drives an implementer test-first, flowy-validate, reviewers at the plan's review level, then commits, pushes and opens a draft PR assigned to the developer. Started by flowy-feature; use directly to rerun or continue a single task.
---

# flowy-task

Normally flowy-feature starts it (its step 5, in `running.md`). To run one task by hand, do exactly that step for the task: count the attempt with `~/git/flowy/bin/flowy-state <feature folder> attempt <n>` (stop if it fails), fill [coordinator.md](coordinator.md) with `scripts/fill.sh` (`ORCH=headless`, `ATTEMPT=<the printed number>`, `CONTINUE_NOTE=` the output of `~/git/flowy/bin/flowy-task-step continue-note --task-dir <task folder>`, empty on a first start, and `DEV_NOTE=`) and start a headless coordinator session with `flowy-spawn --headless --role coordinator --profile coordinator --step task-coordinator`, then, when it finishes, read `~/git/flowy/bin/flowy-state <feature folder> events` (with `.run/status` or `.run/questions.md`) and run `event-done <id>` for each row you handled.

The core path: `flowy-spawn --headless --role coordinator --profile coordinator --step task-coordinator` runs the coordinator as a headless session on `agents.coordinator`'s model, using `implementer`, `code-reviewer` and `verifier` subagents and the review from [review.md](review.md). Extension point: when `~/git/flowy/bin/flowy runtime` prints `agterm`, the cookbook runs the coordinator (`flowy-spawn --top`) and workers as companion sessions; see `~/git/flowy/docs/runtime.md`.

Files:
- [coordinator.md](coordinator.md) - the coordinator's brief (phases, messages, ship rules).
- [implementer.md](implementer.md) - the implementer companion's brief.
- [review.md](review.md) - review levels, the verifier, delta rounds and burden of proof.
- [reviewer-claude.md](reviewer-claude.md), [reviewer-second.md](reviewer-second.md), [verifier.md](verifier.md) - reviewer and verifier briefs.
- [result.md](result.md) - the result form the coordinator writes.
