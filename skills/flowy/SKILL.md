---
name: flowy
description: Set up and use flowy, the agent workflow engine in ~/git/flowy - install it (link skills, hooks), add a workspace for a service repo (trackers Jira/GitHub/none, git rules, build/lint/test commands, AI models per role with Claude, Codex or OpenAI), check the setup, open the board, and pick the right flowy-* skill. Use when the user asks to install or configure flowy, add or change a workspace, change models or trackers, or asks how flowy works.
---

# flowy

Engine: `~/git/flowy` (skills, agents, `bin/`, `adapters/`, `trackers/`, board). Workspaces:
`~/git/flowy/workspaces/<name>/` (one per service repo, each its own git repo: `flowy.yaml`,
`features/`, `templates/`, `scripts/`, optional `skills/`). Config reference: `~/git/flowy/docs/config.md`.

## Install (once)
`~/git/flowy/bin/flowy init` shows what it will do (link skills and agents into ~/.claude, add the
read-guard, cost and board-state hooks and the engine folder to `~/.claude/settings.json`, with a backup). Show
that summary to the user and run `flowy init --yes` only after they agree. Then `flowy doctor`.
Optional tools (agterm, revmux, webrev) are cookbooks: `flowy runtime` and `flowy-review engine` show what is used, and without them flowy runs on Claude Code alone. See `~/git/flowy/docs/runtime.md` and `~/git/flowy/cookbook/*/README.md`.

For agterm session setup, preview `flowy init --agterm` and apply with `--yes`. For companion control or status questions, load only `~/git/flowy/cookbook/agterm/flowy-agterm/SKILL.md` on demand.

## Add a workspace
1. In the service repo, preview: `~/git/flowy/bin/flowy workspace add --yes --print`. It detects the
   GitHub repo, base branch, stack and commands (Go, Flutter, Node, Python, Rust; first-level folders for a monorepo).
2. Ask the user what detection cannot know, in one AskUserQuestion: trackers (Jira project key, GitHub
   issues, none), integration branch, second reviewer (codex | openai | claude | none), and whether
   implementers should run on another provider. If the user wants a fallback account order, get the
   Claude, Codex and Agy profiles they want this workspace to use. Recommended defaults first.
3. Run it with the answers as flags (`--tracker jira:PROJ` / `--tracker github` (repeatable),
   `--integration`, `--branch`, `--second-reviewer`, `--second-model`, `--implementer provider:model`,
   `--gh-account`, `--budget`, and repeat `--claude-account`, `--codex-account` or `--agy-account`
   for selected profiles in primary-to-backup order), still with `--print`; show the YAML, then
   without `--print` after an OK.
4. Read the generated `flowy.yaml`, fill each `TODO` with the user (commands you could not detect), and
   commit in the workspace. `flowy init --yes` again if the workspace has its own `skills/`. `flowy doctor`.

## Change models, trackers or account order
Edit `agents:` / `trackers:` in the workspace's `flowy.yaml` (see docs/config.md) and commit in the
workspace. Providers: `claude` (Claude Code session, any role), `codex` (Codex CLI session; best for
reviewers and implementers, answers through files), `openai` (one-shot API call, reviewers only,
needs `OPENAI_API_KEY`), `none` (role off; only `second_reviewer`). The `judge` role (`flowy-judge`) takes `jev` (TypeSafe Jev, needs `TYPESAFE_API_KEY`, sends context to TypeSafe: ask before enabling it on employer code) or `claude`.

Use `flowy workspace update <name>` to review current setup choices and select a workspace account order.
For previews with flags, also pass `--yes --print`. Use `flowy init` to scan local profiles and choose
the global order. Any workspace account selection replaces the whole global order. Use `flowy doctor`
to verify the selections.

## Which skill
| Goal | Skill |
|---|---|
| Ticket or idea → planned tasks → draft PRs | `/flowy-feature <KEY or "idea">` |
| Rerun one task | `/flowy-task <features>/<feature>/tasks/<n>` |
| Lint + tests with a fixer | `/flowy-validate --task-dir <dir>` |
| Review comments on a PR | `/flowy-pr-fixer <pr>` |
| Templates: list, save a finished task | `/flowy-templater list`, `save <task-dir>` |
| Board of all features | `~/git/flowy/bin/flowy board` (in its own session; see `~/git/flowy/docs/runtime.md`) |

`<features>` is the path from `~/git/flowy/bin/flowy ws features`, run in the service repo.

## Rules
- Never put service data (tickets, URLs, credentials) into the engine repo; it belongs in the workspace.
- Secrets go to `.env.*` in the workspace (gitignored); flowy.yaml only names variables.
