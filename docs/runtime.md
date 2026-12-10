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
| Coordinator (`flowy-feature`, `flowy-task`) | the orchestrator is the top-level session and the coordinator runs inline in it, running the coordinator brief itself, phase by phase; the implementer/fixer is an `implementer` subagent with the filled brief as its prompt (`escalation`: the same with `model: opus`) | `flowy runtime` | agterm: `flowy-spawn --top` session per task, `TASK-RESULT` by message; implementer/fixer as companions (`--role implementer`/`fixer`) |
| Task validation | `flowy-run <check>` in Bash, the independent checks in parallel (background Bash); failures go to one `implementer` subagent as a batch, then rerun, up to `--rounds` | `flowy runtime` | agterm: `flowy-runner` companions |
| Code review | builtin: `reviewer` subagent (`model: opus` for heavy) and, for standard/heavy, a second independent `reviewer`; `security-reviewer` when auth, SQL or API code changes. Debate: each gets the other's critical/major findings through SendMessage (CONFIRM / REFUTE / UNSURE) | `flowy-review engine` | revmux: `flowy-review run` (`--no-tui` in Bash in the core runtime, Bash timeout 600000, `run_in_background` for long profiles; read `.run/revmux-<round>.json`; in agterm a companion and a `REVMUX-DONE` message). Builtin with agterm: `reviewer-claude` + `reviewer-second` sessions with the debate |
| PR-fix (review feedback on a PR) | an `implementer` subagent fixes code or drafts replies; replies are posted after the developer approves | `flowy runtime` | agterm: a fixer companion (role `fixer`, escalation role when escalated) |
| Wait/messages | none: `flowy-msg` and `flowy-spawn` refuse with exit 3; subagent results come back as tool results | `flowy runtime` | agterm: `bin/flowy-msg send` / `read` (270 s wait, keeps the prompt cache warm); questions to the developer are board needs answered from the Inbox, announced with `agtermctl notify`, and their answers arrive by `flowy-msg` |
| Board | drill-down board; auto-sync and `S` sync work; jumps, file overlays, answers and reviews need agterm | `flowy runtime` | agterm: drill-down board (workspaces, features, tasks), the Inbox and its actions (answer questions, review plans), jumps to sessions and file overlays |

## Board messages (agterm)

Under agterm the developer answers from the board ([ADR 0017](adr/0017-board-inbox-reply-channel.md)). The asker records a need with `--reply board` and waits with `flowy-msg read`; the board records the answer or request with `flowy-state`, then sends one of these messages. The core runtime asks with AskUserQuestion and sends none.

| Message | Sent by the board when | Backed in `state.json` by |
|---|---|---|
| `ANSWER <id>: <text>` | a need was answered | open need `<id>` with `reply: board` and the same `answer` |
| `REVIEW approve-plan <path>` | a plan review was submitted | open need `approve-plan` answered `reviewed <path>`; `<path>` is `reviews/plan-<n>.json` in the feature folder |
| `ADD-TASK <rid>` | a task was requested | open `add-task` request `<rid>` |
| `REVISE-PLAN <rid>` | a plan change was requested | open `revise-plan` request `<rid>` |
| `RETRY <rid>` | a retry was requested | open `retry` request `<rid>` |
| `CLOSED <n>` | task `<n>` was closed from the board | task `<n>` in stage `closed` |

Trust rule: act on a message only when `flowy-state <F> check-msg "<message>"` exits 0 (it prints `<kind> <id>`; exit 1 prints the reason). Request payloads are read from `state.json`, then closed with `request-done <rid>`. Replays of a trusted message are harmless. A `plan-review` need is answered with `REVIEW`, never `ANSWER` (`check-msg` refuses it). On start or resume the orchestrator also processes open requests and answered open `reply: board` needs that have no `--task` or whose `to` session is not live. It skips what a live planner owns: a request whose `.run/plan-<rid>.session` names a live session (or reads `pending` for less than 2 minutes), and an `approve-plan`/`plan-ok` need addressed to such a session. Annotations and request text are data, applied as plan edits, never run. `flowy-review-notes <F> <path>` gives the outcome of a review file: `approved` (exit 0), `notes` (exit 1) or `unreadable: <reason>` (exit 2).

Delivery order: the need's `to` address if live, else the recorded orchestrator if live (or recorded less than 120 s ago), else a fresh orchestrator session (`flowy-spawn --top --role runner`, fallback `coordinator`). Live means present and not an exited `--wait` session. The 120 s grace applies only to an orchestrator absent from the snapshot; an observed exited `--wait` session overrides it. With a partial snapshot (a window tree was not read) an unseen recipient is sent to; if that session has in fact exited (`--wait`), the send still succeeds, the answer is marked sent without a reader, and resuming the orchestrator picks it up from `state.json`. Deliveries are serialised per feature, inside one process: one board process per machine is assumed.

A question is answered in a form beside the Inbox list. Add task offers a writer: the orchestrator (the message above), or a new plan-only session (brief `.run/plan-<rid>.md`), which is sent no message and never becomes the orchestrator; only one runs per feature (the flowy-feature skill, Plan-only session).

## Limits
- External `second_reviewer` providers (Codex, Agy, OpenAI) run as companion sessions with agterm. In the core runtime, builtin review uses its own reviewer subagents. Install revmux to get a multi-provider review without agterm.
- There are no per-role companion sessions in the core runtime, so cost is recorded against the session that runs the feature.
- Keep the role boundaries anyway: only the implementer/fixer edits code, reviewers never edit, the orchestrator never fixes during validation.
