# agterm cookbook

## What it adds
Every flowy role (coordinator, implementer, fixer, validation runners, reviewers) runs in its own agterm pane, called a companion, and the sessions talk to each other with `agtermctl msg` through `bin/flowy-msg`. The board can jump to sessions and open files as overlays.

## Requirements
- `agtermctl` on PATH.
- The shell runs inside an agterm session (`AGTERM_ENABLED=1`).
- macOS (agterm is a macOS terminal).

## Setup
Install agterm and start flowy from one of its sessions. With automatic detection, `flowy runtime` prints `agterm` when `agtermctl` is on PATH and `AGTERM_ENABLED=1`. Force a choice in `flowy.yaml` with `runtime: auto | agterm | harness`, or for one shell with `FLOWY_RUNTIME=harness`. With `runtime: agterm` and no agterm, flowy stops with an error instead of falling back. The coordinator is the exception: it then runs its actions headless and writes the reason to the task's `.run/tick.log`. Under agterm, actions whose provider is `openai` also run headless, so that they keep `OPENAI_API_KEY`.

Start the board in its own session:

```
agtermctl session new --name flowy-board --command "$HOME/git/flowy/bin/flowy board"
```

## Optional status hooks and skill

Run `flowy doctor` to check the session, socket, hooks and skill links. These diagnostics are advisory. Run `flowy init --agterm` for a preview and `flowy init --agterm --yes` to apply it. Restart the affected agent clients to pick up changes.

The installer uses the adapters bundled in `/Applications/agterm.app`. Keep the app there. Existing hook registrations are preserved. When adding entries to a config, the installer saves a backup beside it. Resolve custom or broken registrations through agterm’s **Help → Install Agent Status Hooks**. The lightweight [flowy-agterm skill](flowy-agterm/SKILL.md) loads on demand. Regular init skips this optional skill.

The default selection covers saved global accounts, including backups, or installed CLIs when no accounts are saved. Doctor also checks workspace profiles. To target specific profiles, repeat the account flags, for example `flowy init --agterm --codex-account default --codex-account ~/.codex-work --yes`. These flags leave the saved account order unchanged. OpenCode is detected separately and uses its v1 or v2 plugin when installed.

`flowy-status` targets the calling session and pane. A companion starts blinking active and returns to idle on process exit. During a peer wait the indicator stays active without blinking. Sending a coordinator question, escalation, failure or blocked event signals blocked. Sending a done event signals completed until visited. Native hooks also report turn and permission changes and can supersede these signals. Status is advisory. Use the durable task state and messages to decide what to do next.

## How it works
`flowy runtime` is the extension point. When it prints `agterm`, the skills spawn companions with `flowy-spawn`, wait for results with `flowy-msg read` (a 270 s wait that keeps the model's prompt cache warm) and receive messages such as `EVENT <id>` and `REVMUX-DONE`. The step-by-step mapping is in [docs/runtime.md](../../docs/runtime.md).

## Action sessions and board answers
With `engine: coordinator`, up to `planning.max_parallel_tasks` tasks run at once, so several action sessions can be open at the same time (one per running action). Each agent or script action under agterm runs in its own action session, which is closed when the action ends. Actions of the `openai` provider run headless instead, and an action whose session cannot be created runs as a child process; see [docs/runtime.md](../../docs/runtime.md#coordinator-engine).

Answers from the board reach the asker in one of two ways. A need raised with `--reply board` is sent to the asking session as a message. A need raised with `--poll` (planning questions and approvals, and the `tq-` questions of a coordinator task) is only recorded; the asker reads it with `flowy-state <feature folder> wait <id>`.

## Scripts
These scripts in `bin/` handle agterm sessions and setup.

- `flowy`: detects the runtime (`flowy runtime`) and opens the board; jumps to sessions through agtermctl.
- `flowy-action`: with spec `agterm: true`, runs an action's wrapper as the command of its own agterm session, closes it when the action ends or is recovered, and falls back to a headless child process when no session can be created.
- `flowy-exec`: the wrapper of the coordinator engine; inside agterm it shows each action as a companion of the task session (a follower of the action's `output.log`), keeps the process group and the result itself, closes the companion when the action ends and runs without a session when none can be made.
- `flowy_commands.py`: the `cleanup` command of the coordinator engine starts a background helper that closes the task's agterm sessions when the task ends; a failed close never blocks the loop.
- `flowy_step.py`: the coordinator engine's pure step; a task that reaches a terminal stage emits a `cleanup` command that closes its agterm sessions.
- `flowy_actions.py`: the `agtermctl` session helpers of `flowy-action` (create, list, close, `session.json`).
- `flowy_lead.py`: the `flowy lead` commands (plan, confirm, status, rules, run); `run` starts in agterm.
- `flowy_lead_step.py`: the pure step of the leader run; it decides starts, retries, restart recovery, closing the planning session and the permission-block pause.
- `flowy_lead_loop.py`: the loop of `flowy lead run`; it starts one feature session at a time with `flowy-spawn --top`, reads `agtermctl tree` for live and blocked sessions, and closes only the planning session it started.
- `flowy_lead_after.py`: what the leader run does after a merge into the base branch: base CI of the merge commit, closing the issues, closing the feature's recorded sessions and the cleanup.
- `flowy-status` updates the calling session and pane. Use `waiting` for a peer and `blocked` for human attention.
- `flowy-msg`: sends and waits for messages between sessions (`agtermctl msg`).
- `flowy-spawn`: starts a tagged companion session and prints its id.
- `flowy-review`: `notify_agterm` posts a notification when a review finishes.
- `flowy-state`: records the orchestrator's agterm session and pane for the board.
- `flowy_names.py`: builds the `<feature>#<role>` session names and renames the current session.
- `flowy_notify.py`: when the runtime is `agterm`, `flowy-state` notifies about new Inbox items with `agtermctl notify` through it.
- `flowy-state-hook.py`: Claude Code PostToolUse/SessionEnd hook; syncs the board after `git push`, `flowy gh pr create` (installed path or bare) or the legacy `gh pr create` and marks the active task stalled on session end. It always exits 0 and makes no model calls.
- `flowy-stop-guard.py`: Claude Code Stop hook; blocks the end of a turn while the session's bound feature has an open polled need and no `flowy-state ... wait` runs. It compares the need's `to` with `AGTERM_SESSION_ID`, always exits 0 and makes no model calls.
- `flowy_tick_spec.py`: writes that `agterm` key into the action spec.
- `flowy_config.py`: the settings key table and the `flowy config` command; its `runtime` key accepts `agterm`.
- `flowy_schedule.py`: the pure scheduling rules (which tasks may start, which requests end); the agterm runtime sets the cap.
- `flowy_schedule_inputs.py`: gathers the inputs of the scheduling rules that need a process: the workspace config (through `flowy`) and the task graph; the scheduling inputs list live agterm sessions only for model tasks.
- `flowy-tick-step`: runs one script action of a task and writes its result file; its children run without the agterm session.
- `flowy-task-step`: the coordinator's mechanical steps (`branch`, `commit`, `ship`, `state`); `branch` records the agterm session in `state.json`; `commit` commits only the plan's Files paths.
- `flowy-runner`: the plain-script validation runner that runs in a companion.
- `flowy_task_status.py`: the task page's agterm status, info and progress calls for the parent session (module of `flowy-task-view`).
- `flowy-setup.py` and `flowy_agterm.py` handle `flowy init --agterm` and the optional checks in `flowy doctor`.

## Recipes
- [usage-panel](usage-panel/README.md): the weekly and 5-hour limits of Claude, Codex and Gemini (`agy`) in the agterm sidebar, and optionally what waits on you and what runs in flowy.

## Limits
- External `second_reviewer` providers (Codex, Agy, OpenAI) run as companion sessions, and their sandboxes may not reach the agterm socket, so they answer through files.
- In harness mode, `flowy-msg` and companion launches exit with code 3. The coordinator can still run through `flowy-spawn --headless` and delegate to subagents.
