# 1. Bounded plan-review loop and an analyze step before tasks run

Status: Accepted
Date: 2026-12-04

## Context
Plans were reviewed once (one `reviewer`, medium/high risk only), and the task plans (`tasks/<n>/0_plan.md`), the files implementers actually follow, were written after approval and never checked. A plan error found in code review costs a RED/GREEN/validate/review cycle; found in the plan it costs one reviewer call. In FlowForge runs on the same services, the pre-implementation gap analysis found at least one verified critical gap in 35% of features (324 of 934 reports; 39% on the fast lane, 17% on express). More review rounds help less each time: after two or three, reviewers drift into nitpicks or send the plan back and forth, and same-model reviewers share blind spots.

## Decision
We will review the plan in a bounded loop and analyze the task plans before any task runs.
- Plan review: up to `planning.rounds` rounds (low 0, medium 2, high 3) with `planning.reviewers` parallel reviewers, one lens each (technical + caller-trace; spec alignment + security). Verdict `APPROVE | REVISE | REJECT-APPROACH`. Round 2+ is a delta review (previous findings + plan diff). Stop on no open critical/major, on no progress (a resolved finding comes back), or at the limit. Only `REJECT-APPROACH` rewrites the approach; everything else is revised in place. Open findings go to the developer at approval, who stays the last gate.
- Analyze (step 4b): `bin/flowy-analyze` (a script, always) checks AC coverage, tasks, dependencies and files; then `planning.analysts` reviewer agents in tasks mode (medium/high, not templated) check the task plans against the code. One round.

## Alternatives considered
- Regenerate the plan from scratch each round - throws away resolved findings and costs a full plan each time.
- Unbounded loop until a reviewer approves - no guarantee to end; quality flattens after round 2-3.
- More reviewers with the same prompt - correlated findings; lenses and different models add more than count.

## Consequences
- Good: plan and task-plan errors are caught before code; the loop always ends; the script part costs nothing.
- Bad / cost: 1-2 extra reviewer calls on medium plans, up to 6 plan-review plus 2 analyst calls on high ones.
- Follow-ups: record accepted findings per stage in cost.md so the counts can be tuned from data.
