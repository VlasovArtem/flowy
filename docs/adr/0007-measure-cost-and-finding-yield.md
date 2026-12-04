# 7. Measure cost and finding yield per stage

Status: Proposed
Date: 2026-12-04

## Context
`cost.md` sums tokens per session and step, for Claude sessions only. Codex sessions are not parsed (README "Status"), so a feature with a Codex second reviewer reports less than it cost, and the 1.5× budget stop can come too late. Nothing records what a stage found: how many plan-review, analyze or code-review findings were accepted and how severe they were. Without that, the agent counts in `planning:` (0001) and the review levels are set by opinion. FlowForge on the same services shows how wide the spread is: median $3.72 per feature, p90 $44.61, max $195.57 (96 features) - a few features drive most of the spend, and only per-stage numbers say why.

## Decision
- **Codex cost:** `flowy-cost.py record` also reads Codex session logs (`~/.codex/sessions/**/rollout-*.jsonl`, token counts per turn) for sessions started by `flowy-spawn` (it records the Codex session id in `<task>/.run/`), priced from `pricing.json` (OpenAI models added).
- **Findings ledger:** every stage that produces findings appends to `<feature>/findings.jsonl`: stage (`plan-r1`, `analyze`, `review-r1`, `pr-round-2`), reviewer and lens, model, severity, status (`accepted`/`rejected`/`dropped`), and whether a test proved it.
- **Report:** `flowy-cost.py render` adds a table per stage: cost, findings accepted by severity, cost per accepted critical/major. `flowy report --since 30d` (new) aggregates across features of a workspace.
- **Tuning rule:** a lens or stage that finds no accepted critical/major in 20 consecutive features of a risk tier is a candidate to drop for that tier; one that finds them in >30% stays.

## Alternatives considered
- Keep estimating - the review counts would stay a guess.
- Use revmux's own run archive only - covers code review, not planning or analyze.

## Consequences
- Good: the budget stop sees the full cost; agent counts and review levels can be tuned from data.
- Bad / cost: one JSON line per finding; a Codex log format change breaks parsing (it must fail soft, like the hook).
