# 0033. Record task creation time at first registration

Status: Accepted
Date: 2026-12-19
Feature: board-interactions
Supersedes: - | Superseded by: -

## Context
ADR 0013 makes state.json authoritative. The task command in bin/flowy-state:1482-1512
records updated on each write. The board cannot tell when a task was added.
An older task may have gone through several attempts before the current update.

## Decision
We will set tasks.<n>.created and updated to the same local ISO timestamp from now()
on first registration. Only flowy-state supplies those values. Existing tasks keep their
creation time, including its absence. Readers must tolerate missing timestamps.
The board displays a dash for unknown dates. Existing update triggers remain unchanged.

## Alternatives considered
- Inferring creation from updated, feature creation or file metadata could show a false date.

## Consequences
- New tasks carry one additional string. Existing files need no migration.
- Older tasks may have no known creation time. Document this in docs/stages.md.
