# agterm cookbook

## What it adds
Every flowy role (coordinator, implementer, fixer, validation runners, reviewers) runs in its own agterm pane, called a companion, and the sessions talk to each other with `agtermctl msg` through `bin/flowy-msg`. The board can jump to sessions and open files as overlays.

## Requirements
- `agtermctl` on PATH.
- The shell runs inside an agterm session (`AGTERM_ENABLED=1`).
- macOS (agterm is a macOS terminal).

## Setup
Install agterm and start flowy from one of its sessions. Nothing else to configure: `flowy runtime` prints `agterm` when both requirements hold. Force a choice in `flowy.yaml` with `runtime: auto | agterm | harness`, or for one shell with `FLOWY_RUNTIME=harness`. With `runtime: agterm` and no agterm, flowy stops with an error instead of falling back.

Start the board in its own session:

```
agtermctl session new --name flowy-board --command "$HOME/git/flowy/bin/flowy board"
```

## How it works
`flowy runtime` is the extension point. When it prints `agterm`, the skills spawn companions with `flowy-spawn`, wait for results with `flowy-msg read` (a 270 s wait that keeps the model's prompt cache warm) and receive messages such as `TASK-RESULT` and `REVMUX-DONE`. The step-by-step mapping is in [docs/runtime.md](../../docs/runtime.md).

## Scripts
Every file in `bin/` that refers to agterm:
- `flowy`: detects the runtime (`flowy runtime`) and opens the board; jumps to sessions through agtermctl.
- `flowy-msg`: sends and waits for messages between sessions (`agtermctl msg`).
- `flowy-spawn`: starts a tagged companion session and prints its id.
- `flowy-review`: `notify_agterm` posts a notification when a review finishes.
- `flowy-state`: records the orchestrator's agterm session and pane for the board.
- `flowy_notify.py`: when the runtime is `agterm`, `flowy-state` notifies about new Inbox items with `agtermctl notify` through it.
- `flowy-state-hook.py`: Claude Code PostToolUse/SessionEnd hook; syncs the board after `git push`, `flowy gh pr create` (installed path or bare) or the legacy `gh pr create` and marks the active task stalled on session end. It always exits 0 and makes no model calls.
- `flowy-task-step`: the coordinator's mechanical steps (`branch`, `commit`, `ship`, `state`); `branch` records the agterm session in `state.json`; `commit` commits only the plan's Files paths.
- `flowy-runner`: the plain-script validation runner that runs in a companion.
- `flowy-setup.py`: the `runtime` setting in `flowy.yaml` and the agterm availability check in `flowy setup`.

## Limits
- External `second_reviewer` providers (Codex, Agy, OpenAI) run as companion sessions, and their sandboxes may not reach the agterm socket, so they answer through files.
- Without agterm, `flowy-msg` and `flowy-spawn` refuse with exit 3 and the core runtime uses subagents instead.
