# usage-panel: flowy status and agent limits in the agterm sidebar

## What it adds
A panel at the bottom of the agterm sidebar with the limits of the Claude, Codex and Gemini (`agy`) accounts:

- A weekly bar split into seven day segments, filled by the share of the limit used, with a line at the current moment. A fill that ends before the line is under pace.
- When the week resets, with a countdown, and where the current pace leads: the share used at reset, or the time the limit runs out.
- The 5-hour limit and the other weekly limits of the account (one model or model group).

The bar is blue on or under pace, yellow ahead of pace and red from 90% used. The segments divide the weekly total evenly; they are not the usage of each day, which the CLIs do not report.

With the optional flowy status, the top of the panel shows, over all workspaces:

- **Waiting on you:** the items of the board's Inbox (plan reviews, questions, failed, blocked and stalled tasks), oldest first. Answered questions are left out.
- **Running now:** each feature with a live session or an update in the last day: merged tasks out of all, the stage of its current tasks and when their attempt started. Quieter features are only counted.

A click on a line selects its agterm session: the one that asked, else the feature's orchestrator. A line without a live session cannot be clicked.

The limits help to choose the agent for the next feature, or for `flowy resume`, before a limit stops a run.

## Requirements
- agterm 0.49.1 or later (built and checked on that version).
- Python 3.11 or later.
- `claude`, `codex` and `agy`, signed in. One that is missing or fails shows its error; the others still work.

## Setup
Copy the folder, so that updating flowy does not change a page that can run agterm commands:

```sh
D=~/.config/agterm/panels/agent-usage
mkdir -p "$D"
cp ~/git/flowy/cookbook/agterm/usage-panel/{collect.py,index.html} "$D/"
```

Add the refresh command to `~/.config/agterm/keymap.conf`. Keep the name: the page starts it by that name. agterm runs it with the short `PATH` of a GUI app, so give the full path of your Python (`command -v python3`):

```
command "Agent usage: refresh" /opt/homebrew/bin/python3 "$HOME/.config/agterm/panels/agent-usage/collect.py"
```

Load it, collect once and open the panel in every open window:

```sh
agtermctl keymap reload
python3 "$D/collect.py"
agtermctl sidebar panel open --html "$D/index.html" --cwd "$D" --js --height 315 --all-windows
```

For the flowy status, add a second command, reload the keymap and collect once. The page shows the section as soon as `flowy.js` exists:

```
command "Flowy status: refresh" /opt/homebrew/bin/python3 "$HOME/.config/agterm/panels/agent-usage/collect.py" --flowy
```

```sh
agtermctl keymap reload
python3 "$D/collect.py" --flowy
agtermctl sidebar panel height 430
```

agterm saves the panel with its window. A window opened later needs the last command again, with `--window <id>` in place of `--all-windows`. To remove the panel, run `agtermctl sidebar panel close`.

## How it works
`collect.py` asks each CLI for its own numbers. It sends no prompt and reads no credentials:

| Agent | Source |
|---|---|
| Claude | `claude -p /usage`, without saving a session or loading user settings and hooks |
| Codex | `account/rateLimits/read` of `codex app-server` |
| Gemini | `agy usage --json` |

It writes `data.js` next to itself. The page reads that file every 30 seconds and starts the refresh command when the numbers are over 5 minutes old, or on **Refresh**. An agent that fails keeps its last numbers, with the error and their time.

With `--flowy` the script runs `flowy panel` instead and writes `flowy.js`; the page asks for that every minute. `flowy panel` prints one JSON object from the board's own model, reads only local state and makes no model calls.

## Limits
- flowy's state does not record when a task entered its stage, so the panel shows when the current attempt started.
- `flowy` is taken from the folders below, else from `~/git/flowy/bin/flowy`.
- The Claude numbers are parsed from text, so a change in the wording of `/usage` shows as `no weekly limit in claude /usage`.
- One account per agent: the default profile of each CLI, not the accounts of a workspace's `agent_accounts`.
- Refreshing needs a selected session in the window; the footer shows the error otherwise.
- `collect.py` looks for the CLIs in `~/.local/bin`, `/opt/homebrew/bin`, `/usr/local/bin`, `/usr/bin` and `/bin`.
