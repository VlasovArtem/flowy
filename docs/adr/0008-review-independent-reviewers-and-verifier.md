# 8. Code review: independent reviewers plus a verifier, delta review after fixes

Status: Accepted
Date: 2026-12-04

## Context
The builtin review (skills/flowy-task/review.md) runs two reviewers and then a debate: each labels the other's critical/major findings CONFIRM, REFUTE or UNSURE, then reviewer-claude answers the labels with REVIEW-FINAL. That is three extra exchanges, each re-reading the diff context, and the one-shot `openai` provider cannot take part. revmux already does the common pattern instead: independent reviewers with different lenses, then synthesis (dedupe) and verification of each finding against the code. Heavy review repeats up to 3 full rounds after fixes.

## Decision
- The builtin engine follows the same shape as revmux: N independent reviewers (by level: fast 1, standard 2 with different models, heavy 2 + security-reviewer), then one **verifier** (`reviewer` in a verify mode, Sonnet) that gets the merged, deduplicated critical/major findings and returns, per finding, `CONFIRMED`, `REFUTED` or `UNSETTLED` (no code path proves or disproves it) with the code path. The verifier runs on all levels. The debate messages (`PEER-FINDINGS`, `PEER-LABELS`, `REVIEW-FINAL`) go away.
- Burden of proof stays: an `UNSETTLED` finding is proved or dropped by a test. Auth bypass, cross-tenant access, privilege escalation and data loss findings are dropped only by a passing reproducing test or a written file:line proof, never by `REFUTED` alone.
- Rounds 2 and 3 are delta reviews: the fix commits (`<base-of-fixes>..HEAD`) plus the accepted findings, not the whole diff again. This applies to revmux follow-up rounds too.

## Alternatives considered
- Keep the debate - more turns and context re-reads for the same filtering a verifier does once.
- revmux only - flowy should still review without it installed.

## Consequences
- Good: fewer review turns, the openai provider counts fully, one shape for both engines; later rounds cost a fraction of the first.
- Bad / cost: the verifier is a single point of judgement; mitigated by burden of proof on disputed findings.
- Follow-ups: 0007's ledger records verifier outcomes, so its accuracy can be checked.
