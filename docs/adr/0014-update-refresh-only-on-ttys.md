# 14. Run the update refresh only in interactive sessions

Status: Accepted
Date: 2026-12-08
Feature: release-and-update-check
Supersedes: - (narrows ADR 0012) | Superseded by: -

## Context
ADR 0012 runs the background update refresh (`git ls-remote --tags origin`) for `flowy board|doctor|list|init|workspace` unless `CI` is set, and prints the notice only when stdin and stderr are TTYs. Scripts, pipes, test suites and agent sessions also run these commands. In those runs the notice is never shown, but the refresh would still reach the network and write `~/.config/flowy/state.json`.

## Decision
- The whole update check, both the refresh and the notice, runs only when stdin and stderr are TTYs. Every other rule of ADR 0012 still holds: the command allow-list, `CI`, `FLOWY_NO_UPDATE_CHECK=1`, `update_check: false`, 24 h / 1 h, the 3 s timeout and the silent failure.

## Alternatives considered
- Refresh regardless of TTY, as ADR 0012 reads: the cache is warmer, but non-interactive runs make network calls whose result nobody sees, and tests would need `FLOWY_NO_UPDATE_CHECK` everywhere.

## Consequences
- Good: no network and no state writes from scripts or tests; the check is easy to reason about ("only when a person is looking").
- Bad / cost: a user who only runs flowy from scripts never gets a refreshed cache, which is the same as getting no notice.
- Follow-ups: none.
