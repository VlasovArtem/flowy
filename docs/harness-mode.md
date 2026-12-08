# Harness mode (no agterm)

flowy prefers external tools when they are installed and falls back to what the Claude Code harness provides when they are not:

| Tool | Installed | Not installed |
|---|---|---|
| agterm (`agtermctl`, session inside agterm) | companions in agterm panes, `agtermctl msg` between sessions | **harness mode**: subagents through the Agent tool, checks run in the session |
| revmux | `flowy-review run` (multi-agent review with synthesis and verification) | builtin review: `reviewer` (+ `security-reviewer`) subagents |

`~/git/flowy/bin/flowy runtime` prints `agterm` or `harness`; `~/git/flowy/bin/flowy-review engine` prints `revmux` or `builtin`. Both are decided per run, and `flowy.yaml` can force them (`runtime: auto | agterm | harness`, `review.engine: auto | revmux | builtin`); `FLOWY_RUNTIME` overrides `runtime` for one shell.

The workflow, the files per feature, `state.md`/`state.json`, the forms and the rules stay the same. Only *who runs a step* changes.

## Mapping

| Step | agterm | harness |
|---|---|---|
| Orchestrator (`flowy-feature`) | top-level session | the current session |
| Spec lint | `flowy-spec-lint` in Bash (a script calling `claude -p` on Haiku) | the same |
| Coordinator (`flowy-task`) | `flowy-spawn --top` session, `TASK-RESULT` by message | the orchestrator runs the coordinator brief itself, phase by phase |
| Implementer / fixer | companion (`--role implementer`/`fixer`) | `implementer` subagent with the filled brief as its prompt; `escalation` → the same with `model: opus` |
| Validation runners | `flowy-runner` companions | `flowy-run <check>` in Bash, the independent checks in parallel (background Bash); failures go to one `implementer` subagent as a batch, then rerun, up to `--rounds` |
| Review (revmux installed) | `flowy-review run` in a companion, `REVMUX-DONE` message | `flowy-review run --no-tui ...` in Bash (Bash timeout 600000, `run_in_background` for long profiles); read `.run/revmux-<round>.json` |
| Review (builtin) | `reviewer-claude` + `reviewer-second` sessions with the debate | `reviewer` subagent (`model: opus` for heavy) and, for standard/heavy, a second independent `reviewer` subagent; `security-reviewer` when auth, SQL or API code changes. Debate: send each the other's critical/major findings with SendMessage (CONFIRM / REFUTE / UNSURE) |
| Plan analyze (4b) | `flowy-analyze` + `reviewer` agents in tasks mode | the same: both are a script and subagents |
| Plan and ADR approval | annotate-document page (agterm cookbook recipe, when installed; else AskUserQuestion) | AskUserQuestion (approve / request changes / I edited the file) |
| Messages | `bin/flowy-msg send` / `read` (270 s wait, keeps the prompt cache warm) | none: `flowy-msg` and `flowy-spawn` refuse with exit 3; subagent results come back as tool results |
| Board | full (jumps, overlays) | read-only table; jumps and file overlays need agterm |

## Limits
- External `second_reviewer` providers (Codex, Agy, OpenAI) run as companion sessions with agterm. In harness mode, builtin review uses its own reviewer subagents. Install revmux to get a multi-provider review without agterm.
- There are no per-role companion sessions, so cost is recorded against the session that runs the feature.
- Keep the role boundaries anyway: only the implementer/fixer edits code, reviewers never edit, the orchestrator never fixes during validation.
