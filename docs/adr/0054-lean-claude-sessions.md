# 0054. Start Claude companions without the user's MCP servers and skills

Status: Accepted
Date: 2026-12-26
Feature: 657_cheaper-feature-runs
Supersedes: - | Superseded by: -

## Context
Companions and headless sessions start with the user's MCP servers, skills and every tool (`adapters/agents/claude:10-21` passes only `--model`, `--permission-mode`, `--effort`, `--allowedTools`). A one-line prompt on Sonnet costs 34,154 startup tokens, 8,717 with `--strict-mcp-config --disable-slash-commands --tools` (#657, #163); cache writes of short companions cost about $35 over 20 tasks at the 1-hour price. The one-shot helpers already pass `--tools ""` and `--strict-mcp-config` (`bin/flowy-judge:147`). `--bare` needs an API key.

## Decision
We will start the Claude sessions of `flowy-spawn` and `flowy-action` lean. The caller passes `FLOWY_CLAUDE_LEAN=1` and `FLOWY_CLAUDE_TOOLS=<names>` to `adapters/agents/claude`, which then adds `--strict-mcp-config --mcp-config '{"mcpServers":{}}'`, `--disable-slash-commands` and `--tools <names>`.
- The tool names come from an explicit table keyed by spawn profile and tick action kind, separate from the permission grants (`Bash(x *)` grants map to the `Bash` tool). Every session that writes a file gets `Write`: the reviewer profile (second reviewer, verifier) and every tick action (its `result.json`; the decider gets `Read,Grep,Glob,Write`). The coordinator gets the background-task tools. The names are checked against a real session's tool list recorded with the CLI version.
- Top-level sessions (`flowy-spawn --top`, such as the orchestrator hand-over) keep today's flags.
- A profile whose brief loads a skill keeps slash commands. A profile whose `permissions.<profile>` names an `mcp__` tool keeps the user's MCP config. A profile without a table entry keeps today's flags.
- Tick actions `decider`, `tests`, `review` and `verify` get `FORCE_PROMPT_CACHING_5M=1`, forwarded under agterm too. The task coordinator, implement and fix actions and top-level sessions keep the 1-hour cache.
- Headless sessions get `--max-budget-usd` only when `sessions.budget_usd.<role>` is set; a session the cap ends is recorded as a failed action with `budget cap reached`, and the flow stops without the `agent-exited` retry.
- We never pass `--bare`. Hooks keep running (settings are still loaded). Interactive companions stay the default under agterm. `flowy-resume.py` keeps its own command line.

## Alternatives considered
- `--bare` - needs an API key.
- Keep MCP and trim tools only - MCP tool schemas are most of the startup tokens.

## Consequences
- Good: about half of startup tokens gone per session (measured in task 6).
- Bad / cost: a brief that relies on a skill or an MCP tool breaks; a test checks every brief.
- Follow-ups: docs/config.md `sessions` keys; doctor shows the flags.
