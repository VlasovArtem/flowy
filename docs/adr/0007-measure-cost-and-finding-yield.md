# 7. Measure cost and finding yield per stage

Status: Accepted
Date: 2026-12-04

## Context
`cost.md` sums tokens per session and step, for Claude Code sessions only. Any role can run on `claude`, `codex` or `openai` (`agents:` in flowy.yaml), but Codex sessions and OpenAI calls are not read (README "Status"): they count as $0. That is worse than a gap that shows, because the report looks complete, and the 1.5× budget stop can come too late. A comparison such as "is Codex worth it as second reviewer" cannot be made either. Dollars are also not always what is paid: Claude Code on a Max plan or Codex on a ChatGPT plan is not billed per token. Nothing records what a stage found: how many plan-review, analyze or code-review findings were accepted and how severe they were. Without that, the agent counts in `planning:` (0001) and the review levels are set by opinion. Feature costs are usually long-tailed: a few features drive most of the spend, and only per-stage numbers say why.

## Decision
- **Every provider, one snapshot format.** The per-session snapshot (`<task>/cost/<session>.json`: step, models, token fields, usd) stays as it is for all providers; only the reader differs, one per adapter:
  1. **No session is dropped silently.** `flowy-spawn` (and the harness equivalents) append each session it starts to `<task>/.run/sessions.jsonl`: name, step, role, provider, model, start time. `render` lists every spawned session that has no snapshot as `untracked (<provider>)`, and the feature total says "N sessions not counted"; the budget check then warns instead of trusting a low total.
  2. **OpenAI:** `adapters/agents/openai-run.py` writes the snapshot from the Responses API `usage` (input, cached input → `cache_read`, output) right after the call.
  3. **Codex:** a reader for the Codex session logs (`~/.codex/sessions/**/rollout-*.jsonl`, token-count events), matched to the spawn by working directory and start time. Built when Codex is in use, since the log format has to be checked against a real install; it fails soft, like the hook.
- **Phases of the orchestrator session.** The orchestrator session prints `FLOWY-BIND=<feature> step=<s>` at each phase (`specs`, `plan`, `decompose`, `orchestrator`). A session with two or more distinct steps gets one snapshot per step, `<task>/cost/<session>.<step>.json` (same format), and the total `<session>.json` is removed, so totals do not change. A request counts in the step of the last bind at or before its timestamp. Every recorded session also gets `cost/<session>.requests.jsonl`: one row per Claude request with `ts`, `phase`, `model`, `input`, `output`, `cache_read`, `cache_write`, `usd`, `agent` and `tools` (tool names only, no prompt text, arguments or output). The rows sum to the snapshots and are not read by the `cost/*.json` readers.
- **Matching Codex and agy logs to spawns.** A log is a candidate for a spawn when its working directory equals the spawn's and it starts 0 to 120 s after it; among several candidates, the one whose first prompt hashes to the spawn's brief wins. Ambiguity is judged against every spawn in the workspace (all features' ledgers): when it cannot be settled, or several logs fit one spawn, no snapshot is written or updated: an existing one is kept and still counted, otherwise the session stays `untracked`. A session that has not finished its last turn gets a `partial` snapshot, parsed again once its log changes. The readers run only from the CLI `render` (also called when a task is shipped), never from the Stop/SessionEnd hook.
- **Prices:** `pricing.json` gets the non-Claude models with their source and date. A model without a price is shown as `unpriced` with its tokens, never as $0, and counts as not counted in the budget check.
- **Wording:** `cost.md` says "API-equivalent cost" and always shows tokens next to dollars, since subscriptions are not billed per token.
- **Findings ledger:** every stage that produces findings appends to `<feature>/findings.jsonl`: stage (`plan-r1`, `analyze`, `review-r1`, `pr-round-2`), reviewer and lens, model, severity, status (`accepted`/`rejected`/`dropped`), and whether a test proved it.
- **Report:** `flowy-cost.py render` adds a table per stage: cost, findings accepted by severity, cost per accepted critical/major. `flowy report --since 30d` (new) aggregates across features of a workspace.
- **Tuning rule:** a lens or stage that finds no accepted critical/major in 20 consecutive features of a risk tier is a candidate to drop for that tier; one that finds them in >30% stays.

## Alternatives considered
- Keep estimating - the review counts would stay a guess.
- Use revmux's own run archive only - covers code review, not planning or analyze.
- A billing integration per provider (usage APIs, invoices) - exact, but needs accounts and keys per provider and still cannot split cost by step.
- Claude only, documented as such - simplest, but the budget stop stays blind to any role moved to another provider.

## Consequences
- Good: the budget stop sees the full cost; agent counts and review levels can be tuned from data.
- Bad / cost: one JSON line per finding and per spawned session; a Codex log format change breaks its reader (it fails soft and the session shows as untracked).
- Order: sessions ledger and OpenAI reader first (small, fix the silent $0), then the findings ledger and report, the Codex reader when Codex is used.

## Implementation status
- Done: sessions ledger and `untracked`/`unpriced` reporting, OpenAI snapshot, "API-equivalent" wording, findings ledger (`flowy-findings`), by-stage table in `render`, `flowy report`.
- Done: phase snapshots (`<session>.<step>.json`) and request rows (`<session>.requests.jsonl`) in `flowy-cost.py record`; the skill prints a bind line per phase; `flowy-cost.py backfill` splits old orchestrator snapshots into `planning` and `orchestrator`.
- Done: Codex and agy session-log readers, prices for Codex (OpenAI) and agy (Gemini) models in `pricing.json` with source and date, `render --sessions` and `--json`, billing labels and coverage.
- Done: mapped subagents (implementer, fixer, pr-fixer, code-reviewer, security-reviewer, verifier) get their own `<session>.<step>.json` with `role` and `subagent`; `fixer` and `pr-fixer` agents.
- Open: one model has no price (`codex-auto-review`), and long-context rates are applied for Claude Haiku 5.5 only, not for Codex and agy models.
- The tuning rule is applied by hand from `flowy report`; nothing drops a lens automatically.
