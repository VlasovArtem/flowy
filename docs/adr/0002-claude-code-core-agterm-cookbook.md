# 2. Claude Code as the core runtime, agterm features as an optional cookbook

Status: Proposed
Date: 2026-12-04

## Context
flowy started on agterm: companions in panes, `agtermctl msg` between sessions, dialogs, the board. Harness mode was added later as a fallback, so every skill carries two paths ("agterm → ..., harness → ..."), and the agterm path is the one written out. Most of the behaviour (specs, plan loop, analyze, test-first, validate, review, ADRs) does not depend on agterm. Claude Code alone now covers what flowy needs from a runtime: subagents with their own model, background Bash, AskUserQuestion, plan mode, hooks. agterm adds visibility (one pane per role), cheaper long waits for scripts, annotate-document pages and the board jumps.

## Decision
We will make the Claude Code harness the default, documented path of every skill, and move the agterm-only features into one optional layer: a flowy recipe for the agterm cookbook (companion panes and `flowy-msg`, annotate-document plan review, board jumps and overlays, revmux in a pane), installed on top of flowy.
- Skills describe each step once, in harness terms, and name an extension point where agterm can take over (`flowy runtime`, `flowy doc-review`, `flowy-msg`, `flowy-spawn`).
- The harness coordinator runs as its own Sonnet session (headless `claude -p --model sonnet`), not inside the Opus orchestrator, so harness mode keeps the cost split.

## Alternatives considered
- Keep both paths in every skill - two descriptions of every step drift apart (the missing approve-plan script was one such drift).
- agterm only - flowy would not run for anyone without macOS + agterm.

## Consequences
- Good: one path to read and test; flowy works anywhere Claude Code runs; agterm users opt in to a richer UI.
- Bad / cost: a migration of every skill; the agterm recipe must follow cookbook rules (README template, linted scripts).
- Follow-ups: decide where the recipe lives (agterm cookbook PR vs `flowy/cookbook/agterm`).
