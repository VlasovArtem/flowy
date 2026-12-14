# 0020. flowy-state notifies when an Inbox item appears; the board shows the status

Status: Accepted
Date: 2026-12-14
Feature: board-attention
Supersedes: - | Superseded by: -

## Context
Under agterm agents ask through the board Inbox (ADR 0017), but the only notification is a line of skill text
(`agtermctl notify`) a model has to run, and nothing marks the board session. Outside agterm there is no signal.
Every need and task stage is written by `bin/flowy-state` (ADR 0013), through `write_state` and `sync_feature`.

## Decision
We will send the notification from `bin/flowy-state`, when a write adds an Inbox item (a new or reworded need, or a
task entering `failed|blocked|stalled`), comparing inside the state lock and sending after it is released. The
channel follows `flowy runtime`: `agtermctl notify`, else `osascript` or `notify-send`. A notifier failure never
fails the write. Skills do not call a notifier themselves. The board owns only the continuous signal: the status of
its own agterm session, or the terminal bell outside agterm.

## Alternatives considered
- The board sends the notification - nothing arrives while the board is closed.
- The skill text keeps asking the model to notify - depends on the model and covers neither failed tasks nor non-agterm.
- A Claude Code Notification hook - it does not fire for a board need.

## Consequences
- Good: one signal per item from any writer, with or without the board.
- Bad / cost: `flowy-state` now runs an external program; tests must switch it off (`FLOWY_NOTIFY=off`).
- Follow-ups: in the core runtime a desktop notification may accompany Claude Code's own for the same question.
