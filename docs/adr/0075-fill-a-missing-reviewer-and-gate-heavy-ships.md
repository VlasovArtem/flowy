# 0075. Report a missing reviewer, fill its lenses once, and gate a heavy ship on it

Status: Accepted
Date: 2026-12-31
Feature: 921_missing-reviewer-fallback
Supersedes: - (extends 0008) | Superseded by: -

## Context
revmux finishes a round when one reviewer cannot run and names it only in `manifest.json` (`degraded`). `bin/flowy-review` saved such rounds as `outcome: ok` (13 of 153 past rounds had no Codex review). ADR 0008 counts on two independent providers. The reason is in the round's `events.jsonl`: a usage limit, a stall or a crash. Claude also runs the task coordinator, so a Claude limit stops more than the review.

## Decision
- `flowy-review run` has four outcomes: `ok`, `degraded` (exit 0: usable, a reviewer was missing), `paused` (exit 3: Claude, or everyone, is out of usage) and `failed` (exit 1). The summary lists `missing` and `fallback`.
- A missing non-Claude reviewer is filled by exactly one extra revmux run, in its own revmux task so that it does not see the first findings, with only the missing lenses on `review.revmux.fallback_model`. Its verified findings and its report are appended to the first ones. If that run fails, the round is failed and is not retried automatically.
- When any Claude reviewer is out of usage the round is paused and the script itself raises the board need. No provider is changed automatically.
- `flowy-task-step ship` writes the single-provider line into the PR body, and refuses a `heavy` task until `flowy-task-step accept-review` recorded the developer's answer for exactly those round summaries (sha256). It also refuses a round that ended `paused` or `fallback_failed`, at every level, until a newer attempt of the same round replaces it (`r<k>-retry<m>`, started after the developer's answer). Under an active away grant it ships the draft with a line that it stays a draft.

## Alternatives considered
- Rerun the whole round on one provider - pays for finished reviewers again.
- A third model call that merges both lists - cost for a dedupe the reader does; a duplicate finding is harmless.
- Keep the ship rule in the skill text only - the silent `ok` came from exactly such an unread rule.

## Consequences
- Good: no silent single-provider review; the gap costs one reviewer, not a round.
- Bad / cost: the acceptance is a file any agent of the user can write (as in ADR 0073); it guards against mistakes only.
- Bad / cost: reviewers of the tick and coordinator engines do not use `flowy-review`, so this has no effect there until #536.
- Follow-ups: the builtin engine's second reviewer; a usage check before a round (#144).
