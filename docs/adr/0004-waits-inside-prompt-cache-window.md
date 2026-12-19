# 4. Model sessions wait inside the prompt-cache window

Status: Accepted
Date: 2026-12-04
Supersedes: - | Superseded by: 0027 (in part), 0032 (under `runner: tick`; in full after its rollout step 7)

## Context
The orchestrator (Opus), the coordinator, implementer, fixer and reviewers (Sonnet) wait for messages with a blocking Bash call. The wait was `--timeout 580`. The default prompt cache lives 5 minutes and is refreshed by every request, so a session that wakes after 580 s finds its cache gone and pays a cache write for its whole context again.

With `pricing.json` and a 100k-token context:

| Session | Wake-up, cache warm (read) | Wake-up, cache gone (write 5m) |
|---|---|---|
| Opus orchestrator | 100k × $0.20/M = **$0.02** | 100k × $5.00/M = **$0.50** |
| Sonnet coordinator | 100k × $0.10/M = **$0.01** | 100k × $2.50/M = **$0.25** |

An orchestrator waiting 40 minutes for one task wakes about 4 times at 580 s (4 × $0.50 = $2.00) or about 9 times at 270 s (9 × $0.02 = $0.18). The coordinator waits on the implementer, the validation fixer and the reviewers in the same way.

## Decision
Every model session waits with `bin/flowy-msg read`, whose default timeout is 270 s, and loops on exit 124. Bash timeouts in the skills are 285 000 ms. Plain scripts (`flowy-runner`) cost nothing to wake and may wait longer.

## Alternatives considered
- The 1-hour cache (write 2× input instead of 1.25×) - pays more for every write and needs a client setting flowy does not control; worth it only for waits longer than 5 minutes that cannot be split.
- Event-driven wake-up (no polling) - the harness would have to re-invoke the session; not available for agterm messages.

## Consequences
- Good: a waiting session costs a cache read per wake-up instead of a full write; roughly 10× cheaper waiting for the orchestrator.
- Bad / cost: twice as many wake-ups; each still adds a small turn (a few hundred tokens of output).
- Follow-ups: 0007 measures what waiting actually costs per feature.
