# 0045. Show a tick task's status in its companion from the task files

Status: Accepted
Date: 2026-12-23
Feature: 492_task-companion-status
Supersedes: - | Amends: 0032, 0033, 0044 | Superseded by: -

## Context
- Under tick, actions run without a model session (ADR 0032, 0033); the developer sees no stage, step, attempt, PR, need or cost of a running task (issue #492; pilot of event-driven-coordinator-5, task 11).
- ADR 0044 gives each task one parent session whose view is `tail -F tick.log`.
- Only the non-agterm launcher path writes `.run/actions/<id>/output.log` (bin/flowy-action:237); under agterm output stays in the pty.

## Decision
0. **Layout.** `tick.companion_layout: standard|tui`, default `standard` (ADR 0044 as it is; every action still writes `output.log`). `tui` makes the page below the parent's command.
1. **View.** The parent's command is `bin/flowy-task-view <feature-dir> <n>`, a Textual page (the board's dependency): task header (widget shared with the board), buttons Plan | Implementation | Validate | Review | PR review | PR fixes with keys, a log area that follows the active stage or a pinned one, delimiters between combined logs, a narrow layout under 80 columns. It only reads `state.json`, `cost/*.json`, `.run/actions/*`, `.run/tick.log` and `.run/revmux*`, and writes nothing in them (its only write is an error line in `tick.log`). It makes no `flowy-msg` call.
2. **Logs.** Every action, the fixer included, writes `.run/actions/<id>/output.log`, also under agterm (a pty relay in `wrap`, not a pipe: the command keeps a TTY, exit code and `go` handshake unchanged). The stage of a log is the action's kind from the flow. Logs stay after the companion closes.
3. **Status.** The view sets the parent's state (`session status`), text (`session info`) and a progress bar by the `OSC 9;4` escape as revmux draws it (umputun/revmux PR 72: to `/dev/tty`, only under agterm or Ghostty 1.2.0+, indeterminate under 1%, re-sent every 5 s; fallback `n/m` in the header and text). It clears them on graceful exit. Only Ghostty and agterm are supported for the bar. The view's only write is one error line in `tick.log`. A tick pass restarts a dead view (`tree --json` shows no foreground; `session restart --pane-id`, pane id in `task-session.json`) at most 3 times per task, counted under the task lock.
4. **Close.** A `blocked` or `failed` flow keeps its parent open, so the page shows the blocked state and the need; only a `done` flow or a `merged`, `released` or `closed` task closes it (amends ADR 0044's close rule; a retry reuses the parent).
5. ADR 0044's get-or-create and lock rules do not change.

## Alternatives considered
- A model-driven companion - brings back a model session per task.
- Board-only status - the issue asks for an agterm companion; the board can still reopen the view with `--once`.
- A new log layout per stage - action folders already hold the files.
- A revmux review pane - the tick review is one reviewer agent, not revmux; its log shows in the Review tab.

## Consequences
- Good: a running tick task is visible; logs survive.
- Bad / cost: one more script and a tee on every agterm action; a view dead more than 3 times stays dark.
