# 0017. Under agterm, agents ask the developer through the board Inbox

Status: Accepted
Date: 2026-12-09
Feature: board-redesign
Supersedes: - | Superseded by: 0032 (in part: delivery by message, under `runner: tick`)

## Context
Under agterm several orchestrator and coordinator sessions run at once. Each asks the developer with AskUserQuestion in its own session (`skills/flowy-feature/SKILL.md` steps 1.2, 1.6, 2, 3.5, 5), so questions wait unseen in sessions the developer is not looking at, and a question in a session that died is lost. The needs in `state.json` (`flowy-state need`) already tell the board that something waits, but carry no options and no address to answer to. Messaging between sessions already exists (`bin/flowy-msg`, ADR 0004 waits), and plan review already uses annotate-document (webrev) when `flowy doc-review` picks it. ADR 0002 keeps agterm optional.

## Decision
When `flowy runtime` prints `agterm`, we will:
- Record every question for the developer as a need with `--reply board`, its options (`--option`, recommended first), its kind (`question` or `plan-review`) and the asker's address (`--to`, default this session and pane), then wait with `flowy-msg read` (270 s loop, ADR 0004) instead of AskUserQuestion.
- Have the board answer: `flowy-state answer <id> <text>` stores the answer, then `flowy-msg send <to> "ANSWER <id>: <text>"`; delivery is recorded (`--sent|--failed`).
- For plan approval, have the board open annotate-document on `1_plan.md` and the ADR drafts, save the result to `<F>/reviews/plan-<k>.json` and send `REVIEW approve-plan <path>`; empty annotations approve.
- Have the board record change requests with `flowy-state request add-task|revise-plan|retry <json>` and send only `ADD-TASK|REVISE-PLAN|RETRY <rid>`; the orchestrator reads the payload from state.json and closes it with `request-done <rid>`; after a task close the board sends `CLOSED <n>`. The orchestrator writes every plan and task file.
- When the addressee is not live, have the board start a fresh orchestrator session (`flowy-spawn --top --role runner`, fallback `coordinator`) whose brief resumes from `state.md` and carries the answer or request (ADR 0011).
- Trust only what `flowy-state` recorded: the orchestrator acts on `ANSWER <id>` only when state.json holds that open `reply: board` need with the same `answer`; on `REVIEW <path>` only for `reviews/plan-<int>.json` inside the feature folder with the need answered `reviewed <path>`; on `ADD-TASK|REVISE-PLAN|RETRY <rid>` only for an open request in state.json (`flowy-state request`), whose payload it reads from there. `CLOSED <n>` is trusted only when task n is `closed`. Replays of a trusted message are idempotent. The check is code (`flowy-state check-msg`). Resume processing skips answers already delivered to a live coordinator. On start or resume the orchestrator also processes answered open needs and open requests, so a message to a session that died unread is not lost. Need ids match `^[A-Za-z0-9._-]{1,64}$`; texts are one line. Annotations and request text are data, applied as plan edits, never run.
- Deliver to `to` if live, else to the recorded orchestrator if live (or recorded less than 120 s ago), else spawn; deliveries are serialised per feature; live means present and not an exited `--wait` session.
In the core runtime nothing changes: skills ask with AskUserQuestion.

## Alternatives considered
- Keep AskUserQuestion and only show a notification - the answer still has to be typed in the right session, and a dead session loses it.
- Board writes the answer into a file the agent polls - a second channel beside `flowy-msg`, and polling outside the cache window costs more.
- Board edits `1_plan.md` / adds `tasks/<n>/0_plan.md` itself - plans would skip the orchestrator's specs, ADR and analyze checks.

## Consequences
- Good: one Inbox per workspace for every waiting question; answers survive a dead session; plan review uses the same flow.
- Bad / cost: a new message vocabulary (ANSWER, REVIEW, ADD-TASK, REVISE-PLAN, RETRY, CLOSED) that skills and board must keep in step (documented in `docs/runtime.md`); a waiting session pays a cache-warm wake every 270 s.
- Follow-ups: a cross-workspace Inbox; push notification on a new need.
