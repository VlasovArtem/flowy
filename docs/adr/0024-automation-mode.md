# 0024. Run automation as a one-shot poll with an explicit origin marker

Status: Accepted
Date: 2026-12-16
Feature: 142_automation-mode
Supersedes: - | Superseded by: -

## Context
Issue #142 asks for unattended starts of flowy-feature from a backlog, no plan approval, and bugs on failure. Plan approval is a `need approve-plan` with no skip (skills/flowy-feature/SKILL.md:63-67). The board timers (tui/board.py:72-75) run only while the TUI is open; there is no daemon. ADR 0013 makes state.json the source of truth; ADR 0017 routes questions through needs.

## Decision
We will implement automation as `flowy automation poll`, a one-shot command run by an external scheduler (launchd/cron) and guarded by a lock. The backlog is open GitHub issues with the configured label. A run started by poll sets `origin: automation` in its `state.json`; only that marker lets flowy-feature skip plan approval and write a summary to `<workspace>/automation/log.jsonl` (flock-appended). Questions still use needs. Failures produce local bug drafts; filing on GitHub needs developer approval and is deduplicated by a failure key.

We make an exception to ADR 0011 for `--automation` runs: no hand-off, one headless session, since no human can start the next one.

## Alternatives considered
- A daemon or board timer - runs only while open or needs supervision; a scheduler is simpler.
- Local queue of ticket keys / all open issues - rejected by the developer.
- Auto-filing bugs - rejected by the developer; drafts need approval.

## Consequences
- Good: no new long-running process; idempotent and testable; approval skip is explicit.
- Bad / cost: needs an external scheduler; automation-started plans are unreviewed by a human until the PR.
- Bad / cost: issue text steers an unattended session; it is untrusted data, the label is the only trust gate, and draft PRs plus task review remain.
- Follow-ups: document a launchd/cron example.
