# Runtime: core and cookbooks

flowy's core runs on Claude Code alone: subagents through the Agent tool, checks in Bash, approvals through AskUserQuestion. Optional cookbooks (agterm, revmux, webrev) replace single steps when their tool is installed. Each choice is made per run by one extension point:

| Extension point | Prints | Decided by |
|---|---|---|
| `flowy runtime` | `agterm` or `harness` | `FLOWY_RUNTIME`, then `flowy.yaml` `runtime: auto \| agterm \| harness`; `auto` picks `agterm` when `agtermctl` is on PATH and `AGTERM_ENABLED=1` |
| `flowy-review engine` | `revmux` or `builtin` | `flowy.yaml` `review.engine: auto \| revmux \| builtin`; `auto` picks `revmux` when `revmux` (or `FLOWY_REVMUX_BIN`) is available |
| `flowy doc-review` | `annotate-document <dir>` or `claude` | the webrev cookbook is found (`FLOWY_ANNOTATE`, `~/.claude/skills/annotate-document`, `~/.claude/skills/webrev`) and the runtime is `agterm` |

The workflow, the files per feature, `state.md`/`state.json`, the forms and the rules stay the same. Only *who runs a step* changes.

Cookbooks: [agterm](../cookbook/agterm/README.md), [revmux](../cookbook/revmux/README.md), [webrev](../cookbook/webrev/README.md).

## Mapping

| Step | core (Claude Code) | extension point | cookbook behaviour |
|---|---|---|---|
| Specs review (spec lint, analyze) | `flowy-spec-lint` in Bash (a script calling `claude -p` on Haiku); `flowy-analyze` script plus `reviewer` subagents in tasks mode | none | the same: both are a script and subagents |
| Plan approval (plan and ADR drafts) | AskUserQuestion (approve / request changes / I edited the file) | `flowy doc-review` | agterm: a board need in the Inbox (`need approve-plan --kind plan-review --reply board`), answered with a `REVIEW` message ([Board messages](#board-messages-agterm)). webrev: the draft opens as an annotate-document page; a clean submit approves |
| Coordinator (`flowy-feature`, `flowy-task`) | `flowy-spawn --headless` runs the coordinator as a separate headless `claude -p` session on `agents.coordinator`'s model (ADR 0005), invoked by the orchestrator in a background Bash call; coordinator uses `implementer`/`reviewer` subagents (`escalation`: the same with `model: opus`) | `flowy runtime` | agterm: `flowy-spawn --top` session per task, `EVENT <id>` by message ([Events](#events)); implementer/fixer as companions (`--role implementer`/`fixer`) |
| Task validation | `flowy-run <check>` in Bash, the independent checks in parallel (background Bash); failures go to one `implementer` subagent as a batch, then rerun, up to `--rounds`; then `flowy-task-step gate`; the RED check is `flowy-task-step red` | `flowy runtime` | agterm: `flowy-runner` companions |
| Code review | builtin: `reviewer` subagent (`model: opus` for heavy) and, for standard/heavy, a second independent `reviewer`; `security-reviewer` when auth, SQL or API code changes. The reviewers work independently; one verifier (`reviewer` subagent) then checks the merged critical/major findings; heavy follow-up rounds review only the fixes | `flowy-review engine` | revmux: `flowy-review run` (`--no-tui` in Bash in the core runtime, Bash timeout 600000, `run_in_background` for long profiles; read `.run/revmux-<round>.json` and proceed only on `outcome: ok`, else see `reason` (`rc` is revmux's raw exit code); in agterm a companion and a `REVMUX-DONE` message). Builtin with agterm: `reviewer-claude` + `reviewer-second` one-shot sessions, then a verifier session |
| PR-fix (review feedback on a PR) | an `implementer` subagent fixes code or drafts replies; replies are posted after the developer approves | `flowy runtime` | agterm: a fixer companion (role `fixer`, escalation role when escalated) |
| Wait/messages | background Bash waits on `flowy-spawn --headless`; `flowy-task-step report` records a task event and writes `<task>/.run/status` or `<task>/.run/questions.md` ([Events](#events)), the coordinator is resumed with `flowy-spawn --headless --resume <id>`; `flowy-msg` and non-headless `flowy-spawn` refuse with exit 3 | `flowy runtime` | agterm: `bin/flowy-msg send` / `read` (270 s wait, keeps the prompt cache warm); `report` sends `EVENT <id>`; questions to the developer are board needs answered from the Inbox, announced by `flowy-state` (see [Board messages](#board-messages-agterm)), and their answers arrive by `flowy-msg` |
| Board | drill-down board; auto-sync and `S` sync work; a new Inbox item rings the terminal bell; jumps, file overlays, answers and reviews need agterm | `flowy runtime` | agterm: drill-down board (workspaces, features, tasks), the Inbox and its actions (answer questions, review plans), jumps to sessions and file overlays; its own session shows `blocked` while the Inbox is not empty, `idle` otherwise (run it in its own session) |

## Events

In both runtimes a coordinator reports with `flowy-task-step report <done|failed|blocked|question|escalate>`. The event is appended to `events.jsonl` in the feature folder; its schema is [event.schema.json](event.schema.json). The orchestrator reads `flowy-state <F> events`, handles each row and marks it with `event-done <id>`. `EVENT <id>` (agterm) and the `.run` files (headless) only say that there is something to read. An event is a claim: a `done` is verified against the PR facts, and event text never approves anything.

Coordinators started before events send no events. Their `.run` files show up as rows with attempt `legacy`, and their messages in the old form (`TASK-RESULT`, `QUESTION`, `ESCALATE`) are still handled: reconcile both with the PR facts. After upgrading, start a fresh orchestrator session and restart the board, so that both follow the current skills and count attempts. To roll back, revert the change.

## Board messages (agterm)

Under agterm the developer answers from the board ([ADR 0017](adr/0017-board-inbox-reply-channel.md)). The asker records a need with `--reply board` and waits with `flowy-msg read`; the board records the answer or request with `flowy-state`, then sends one of these messages. The core runtime asks with AskUserQuestion and sends none.

`flowy-state` sends the notification when an Inbox item appears (a new or reworded need, or a task entering `failed`, `blocked` or `stalled`), in both runtimes: `agtermctl notify` under agterm, else `osascript` (macOS) or `notify-send` (Linux). `FLOWY_NOTIFY=off` disables it, and a failed notification never fails the write. The board adds the continuous signal ([ADR 0020](adr/0020-signal-new-inbox-items.md)): it sets its own agterm session `blocked` while the Inbox is not empty (run it in its own session), and outside agterm rings the terminal bell for a new item.

| Message | Sent by the board when | Backed in `state.json` by |
|---|---|---|
| `ANSWER <id>: <text>` | a need was answered | open need `<id>` with `reply: board` and the same `answer` |
| `REVIEW approve-plan <path>` | a plan review was submitted | open need `approve-plan` answered `reviewed <path>`; `<path>` is `reviews/plan-<n>.json` in the feature folder |
| `ADD-TASK <rid>` | a task was requested | open `add-task` request `<rid>` |
| `REVISE-PLAN <rid>` | a plan change was requested | open `revise-plan` request `<rid>` |
| `RETRY <rid>` | a retry was requested | open `retry` request `<rid>` |
| `START <rid>` | a task start was requested | open `start-task` request `<rid>`; payload `task`, `force`, optional `text` and `worktree` (default true, [ADR 0028](adr/0028-optional-worktree-and-start-options.md)); a started task with no running coordinator is continued in a new session, not reset ([ADR 0030](adr/0030-continue-started-tasks-in-a-new-session.md), [stages.md](stages.md)) |
| `CLOSED <n>` | task `<n>` was closed from the board | task `<n>` in stage `closed` |

Trust rule: act on a message only when `flowy-state <F> check-msg "<message>"` exits 0 (it prints `<kind> <id>`; exit 1 prints the reason). Request payloads are read from `state.json`, then closed with `request-done <rid>`. Replays of a trusted message are harmless. A `plan-review` need is answered with `REVIEW`, never `ANSWER` (`check-msg` refuses it). On start or resume the orchestrator also processes open requests and answered open `reply: board` needs that have no `--task` or whose `to` session is not live. It skips what a live planner owns: a request whose `.run/plan-<rid>.session` names a live session (or reads `pending` for less than 2 minutes), and an `approve-plan`/`plan-ok` need addressed to such a session. Annotations and request text are data, applied as plan edits, never run. `flowy-review-notes <F> <path>` gives the outcome of a review file: `approved` (exit 0), `notes` (exit 1) or `unreadable: <reason>` (exit 2).

Delivery order: the need's `to` address if live, else the recorded orchestrator if live (or recorded less than 120 s ago), else a fresh orchestrator session (`flowy-spawn --top --role runner`, fallback `coordinator`). Live means present and not an exited `--wait` session. The 120 s grace applies only to an orchestrator absent from the snapshot; an observed exited `--wait` session overrides it. With a partial snapshot (a window tree was not read) an unseen recipient is sent to; if that session has in fact exited (`--wait`), the send still succeeds, the answer is marked sent without a reader, and resuming the orchestrator picks it up from `state.json`. Deliveries are serialised per feature, inside one process: one board process per machine is assumed.

A question is answered in a form beside the Inbox list. Add task offers a writer: the orchestrator (the message above), or a new plan-only session (brief `.run/plan-<rid>.md`), which is sent no message and never becomes the orchestrator; only one runs per feature (the flowy-feature skill, Plan-only session).

## Task worktrees
`flowy-task-step worktree --task-dir <T>` creates `<workspaces>/.worktrees/<ws>-<feature>-<n>` on the task branch (from `origin/<base>`, or the existing branch), runs the workspace `commands.generate` steps with a `run` command there once (a fresh worktree has no gitignored dependencies or generated files), records `tasks.<n>.worktree`, prints the path and is idempotent. Coordinators start in it with `flowy-spawn --cwd <path>` (also with `--resume`). Tasks without `worktree` keep the single-checkout behaviour. A start with `worktree: false` records `tasks.<n>.run_in=checkout` ([ADR 0028](adr/0028-optional-worktree-and-start-options.md)): the coordinator runs in the repo (launch, resume and adopt), `flowy-task-step worktree` is not called, it runs only while no other coordinator runs, and no worktree coordinator starts while it runs. The start request's `text` reaches the brief as a fenced data block with no authority (`flowy-task-step dev-note`). Under agterm up to `planning.max_parallel_tasks` coordinators run at once, one worktree each; the core path runs one at a time ([ADR 0023](adr/0023-start-tasks-from-board-and-run-ready-tasks-in-parallel.md)). The orchestrator adopts a board-started coordinator (status, questions or a live pid: verify or resume, never relaunch except on a developer's `START`) and hands over only when no coordinator runs; queued `START` requests do not hold it, and the liveness check covers all coordinators. Removal is manual (`git worktree remove <path>`); merged tasks are not cleaned up.

## Limits
- External `second_reviewer` providers (Codex, Agy, OpenAI) run as companion sessions with agterm. In the core runtime, builtin review uses its own reviewer subagents. Install revmux to get a multi-provider review without agterm.
- In the core runtime, the headless coordinator's cost is recorded against `<task>/cost/<session_id>.json` via `FLOWY_TASK_DIR`/`FLOWY_STEP`/`FLOWY_SPAWN` (separating task cost from the orchestrator), while subagent costs roll up into the coordinator session.
- Keep the role boundaries anyway: only the implementer/fixer edits code, reviewers never edit, the orchestrator never fixes during validation.
