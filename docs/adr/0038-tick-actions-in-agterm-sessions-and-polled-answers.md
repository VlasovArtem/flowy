# 0038. Run tick actions in agterm sessions and deliver board answers by state

Status: Superseded
Date: 2026-12-20
Feature: event-driven-coordinator-4
Supersedes: 0033 (in part: point 4, the wrapper as the launcher's child, its stdin pipe and `waitid`, when the action runs in an agterm session) | Amends: 0017 (in part: a polled need is not delivered by message) | Superseded by: 0082
Amended by: 0040 (point 6: the board records the request and runs a plain pass)

## Context
- ADR 0032 rollout step 4: under agterm each action runs in its own session, and the board records answers and requests with `flowy-state`, then triggers the tick; planning waits with `flowy-state wait` (points 11 and 12).
- ADR 0033 point 4: a wrapper leads the agent's process group and is the launcher's child; the launcher and the wrapper share a stdin pipe, and the launcher checks the child with `waitid` (bin/flowy-action `start_wrapper`, `wrap`, `watch`, `stop_group`). A process inside an agterm session is not a child of the launcher.
- ADR 0017: the board sends `ANSWER` by `flowy-msg` to the asker or the orchestrator, or spawns a session (tui/agterm.py `deliver`, `_route`). A `tq-` need of a tick flow has no `reply`, so the Inbox does not offer it (tui/board_model.py `inbox_items`).
- `flowy-state answer` overwrites an earlier answer (bin/flowy-state `answer_need`).

## Decision
We will run the wrapper of ADR 0033 as the command of an agterm session, and deliver answers to polling askers by state only.
1. **Session per action.** When the spec has `agterm: true`, the launcher creates the session with `agtermctl session new --no-select --name <feature>#<n>.<attempt> <kind> --cwd <cwd> --command <wrapper line> --json` and stores its id in `session.json` in the action folder (a pending marker with the name goes first; `recover` finds an orphan by name). The command line is quoted with `shlex.quote`. `flowy tick` sets the key when `flowy runtime` prints `agterm`; if the session cannot be created the action runs as a child, as in step 3, and the reason goes to `tick.log`.
2. **Ownership without a child.** The wrapper still leads its process group and records `proc.json`. The wrapper opens the read end of a FIFO `go` in the action folder, then writes `proc.json`; the launcher opens the write end only after `proc.json` exists, with a launch nonce in the wrapper's argv that the wrapper must match. The FIFO replaces the stdin pipe; the launcher no longer calls `waitid` on the wrapper but reads `proc.json`, `exit` and `group_state` (0033 point 4 unchanged: boot id, pid and start time must match before a signal). A wrapper that sees no launcher (the FIFO writer is gone or never came within 30 s) or gets SIGHUP stops its group (TERM, KILL after 5 s). It never calls `setsid`: it keeps the pty as controlling terminal.
3. **Closing.** The session closes itself when the wrapper ends. When the action ends, is closed, times out or is repaired, the launcher or `recover` stops the group as before and then runs `agtermctl session close --target <id>` (once more after a failure; a leftover session is reported in `tick.log` and retried by the next pass, and never blocks the flow).
4. **Polled needs.** `flowy-state need ... --reply board --poll` marks a need whose asker reads its answer with `flowy-state <F> wait <id>`. The board records the answer and sends no message and starts no session for it. The first answer of a polled need is kept; a second `answer` is refused (exit 1). Other needs keep the overwrite rule of 0017.
5. **Tick questions.** `flowy tick` raises `tq-<n>-<k>` as a polled need with `--reply board --kind question`. After the board records the answer it starts a detached `flowy tick <feature>`. No message is sent for a tick task.
6. **Board start.** The board's start and retry of a task with `runner: tick`, or of a `todo` task while `planning.runner` is `tick`, run `flowy tick <feature> --task <n>` and send no message.

## Alternatives considered
- Keep the stdin pipe by making the launcher the session's parent - an agterm session is a child of the app, not of the launcher.
- Poll `agtermctl tree` for liveness - slow, and a stale record would still need the process record of 0033.
- A message to the tick asker (`flowy-msg`) - the tick has no asker session; the flow is stored.
- A `--poll` for every need - the orchestrator's model path still waits on `flowy-msg`.

## Consequences
- Good: the developer sees every action; a tick task needs no live session of ours between actions; answers survive a dead asker.
- Bad / cost: one more file protocol (FIFO) in the launcher; an agterm session that cannot be closed stays until the next pass.
- Bad / cost: a polled need answered by the wrong person is final (first answer wins); the board shows the stored answer.
- Follow-ups: step 5 (scheduling, `flowy-pr-fixer` on the launcher) reuses the session mode; step 7 removes `flowy-msg`, after which `--poll` becomes the default.
