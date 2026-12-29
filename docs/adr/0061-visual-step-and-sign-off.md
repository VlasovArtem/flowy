# 0061. Check screens after the commit and let the developer sign them off in the task flow

Status: Accepted
Date: 2026-12-28
Feature: 752_design-track
Supersedes: - (extends 0032, 0047, 0057) | Superseded by: -

## Context
A task can pass every check and still not look like its reference. The `tick` and `coordinator` engines share one decider, `flowy_flow`. The coordinator stores one flow config per feature, not per task. A waiting flow continues by starting its stored action again with the answer.

## Decision
1. In a workspace with `design.reference` every commit of the task's work is followed by a script step `visual`. It compares the screens that the task plan lists in `screens`. A score above `max_score` goes to a fix, which counts against `planning.max_fixes`. Only a passing or unlimited result goes on to review or ship.
2. When there are screens, the review has one more reviewer, `design`, which reads the images.
3. When there are screens, a script step `signoff` runs after CI. It asks a question of kind `visual-ok`. The flow waits at once, without a decider, and only the developer's answer to that need counts as a sign-off (ADR 0026): "Approve" and "Accept as is" lead to `final`, "Request changes" to a fix with the fix and action counters at 0.
4. The need has kind `visual-ok` and the id that the engine gives every question.
5. The flow config holds only `visual: true`. A flow started without it has no visual step.

The `model` engine does not run these steps.

## Alternatives considered
- One more entry in `commands` - it runs for every task, before the commit, and gives the review no images.
- The flow reads the answer itself - a second way to continue a waiting flow.
- A need id `visual-ok-<n>` - every place that routes answers by id would need a new case.

## Consequences
- Good: engine-specific code only for the need kind; the images reviewed belong to the commit that ships.
- Bad / cost: one more action per commit, also for tasks without screens; a task waits for the developer after CI.
- Neutral: a developer who merges the PR first ends the flow without a sign-off.
- Follow-ups: the `model` engine, if it stays in use for UI work.
