# 2. flowy is a Claude Code feature harness; agterm, revmux and webrev are optional cookbooks

Status: Proposed
Date: 2026-12-04

## Context
flowy started on agterm: companions in panes, `agtermctl msg` between sessions, dialogs, the board. Harness mode was added later as a fallback, so every skill carries two paths ("agterm → ..., harness → ..."), and the agterm path is the one written out. revmux (multi-agent review) and webrev (agterm's annotate-document recipe, for plan and ADR approval) were wired in the same way, each with its own detection and fallback spread over the skills. Most of the behaviour (specs, plan loop, analyze, test-first, validate, review, ADRs) needs none of them. Claude Code alone covers what flowy needs from a runtime: subagents with their own model, background Bash, AskUserQuestion, hooks.

## Decision
flowy is the feature implementation harness, and it runs on Claude Code alone. Each extra tool is an optional cookbook in `cookbook/<tool>/` of this repo, installed on top:

| Cookbook | Adds | Extension point | Without it |
|---|---|---|---|
| `agterm` | coordinator and roles in their own panes, `flowy-msg` between sessions, board jumps and overlays | `flowy runtime`, `flowy-spawn`, `flowy-msg` | subagents; the coordinator as a headless session (0005) |
| `revmux` | multi-agent review with synthesis and verification | `flowy-review engine` | builtin reviewers plus a verifier (0008) |
| `webrev` | the plan and ADR drafts as an annotation page (agterm's annotate-document recipe; needs the agterm cookbook) | `flowy doc-review` | AskUserQuestion |

- Skills describe each step once, in Claude Code terms, and name the extension point where a cookbook takes over. The mapping lives in one place (`docs/runtime.md`), not in every skill.
- A cookbook is a README (what it adds, requirements, setup, how it works, limits) plus the scripts only it needs. `flowy doctor` reports which cookbooks are active.

## Alternatives considered
- Keep both paths in every skill - two descriptions of every step drift apart (the missing approve-plan script was one such drift).
- agterm only - flowy would not run for anyone without macOS and agterm.
- One combined "agterm layer" - revmux works without agterm, so it is its own cookbook.

## Consequences
- Good: one path to read and test; flowy runs anywhere Claude Code runs; each tool is opt-in and documented in one place.
- Bad / cost: a migration of every skill; three cookbooks to keep in step with their tools.
- Follow-ups: 0005 (headless coordinator) is the core path for the coordinator; decide whether roles under the coordinator keep their own panes in the agterm cookbook.
