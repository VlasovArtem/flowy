# 0066. Nudge an idle session that does not wait for its answer

Status: Accepted
Date: 2026-12-30
Feature: 825
Amends: 0043 (the rejected alternative "type the answer into the idle session") | Supersedes: - | Superseded by: -

## Context
- With ADR 0065 an answer wakes the session through its waiter. A session that ended its turn without one (no Stop hook, a second stop in one turn, a killed command) stays idle, and the board starts no second orchestrator while it lives (ADR 0017).
- ADR 0043 rejected `agtermctl session type` because text typed into a dialog acts as input and an answer can be lost.
- Probed with Claude Code 2.1.358: status `active` while busy, `blocked` at a permission prompt or question, `idle` or `completed` otherwise. Unsent text does not change the status, but `agtermctl session text` shows it between the two rules of the prompt box.

## Decision
We will let the board type one fixed line that names the need, never the answer, into the target session when nobody waits for a polled planning answer and it was not picked up. The target is the asker when it is a live plan-only session or the live coordinator of the need's task, else the recorded orchestrator, else the asker: after a hand-over the old orchestrator is not nudged. Needs that a task flow or the tick applies are never nudged.
1. It types only when a fresh listing shows the session with status `idle` (agterm omits it then) or `completed` and `claude` in the foreground, and the prompt box is recognised and empty. The screen is read from the same explicit pane that is typed into (`--pane-id <token>`, or `--pane left` when none is stored); a token that agterm does not know holds the nudge. Everything else holds the nudge.
2. The line is a pointer: `flowy: need <id> of <feature> was answered. Read it with: <flowy-state> <F> wait <id>`. The answer stays in the state, and `done` acknowledges it, so a repeat is harmless.
3. At most 3 nudges per answer, 5 minutes apart, counted in `<F>/.run/waiters/nudge-<id>.json` before typing and under a lock, so two boards do not double them.
4. Codex and Agy sessions are not nudged: their prompt shows placeholder text that cannot be told from typed text. The board shows what the developer has to do.

## Alternatives considered
- Type the answer - lost or taken as input when the screen changed (ADR 0043).
- `flowy-msg` - an idle session does not read its mailbox.
- Start a second orchestrator - two sessions would act on one feature.
- Trust the status only - it is `idle` with unsent text.

## Consequences
- Good: an answer reaches an open session even when its waiter is gone.
- Bad / cost: it reads Claude Code's screen, so a changed prompt box stops the nudges (held, never typed blindly); a keystroke in the moment between the check and the typing can still mix with the line.
