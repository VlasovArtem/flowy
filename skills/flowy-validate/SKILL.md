---
name: flowy-validate
description: Validate a change in a repo with a flowy workspace, run the workspace's generate steps first, then lint, unit and integration tests in parallel with `flowy-run` in background Bash, with one `fixer` subagent that fixes all failures in a batch, reruns until green. Use after implementing a task, or after PR-review fixes. In agterm, the runners and the fixer are companions (extension point, see `flowy runtime`).
---

# flowy-validate

Arguments: `--task-dir <features>/<feature>/tasks/<n>` (required, absolute; cost and logs go there), optional `--scope full|touched` (default `full` before a PR, `touched` for fix rounds), `--checks lint,unit,integration` (default all three), `--fixer-model default|opus` (`opus` uses the `escalation` role), `--rounds N` (default 3).

Tools live in `~/git/flowy/bin`: `flowy-run` (runs one check, prints one PASS line or FAIL + max 60 lines, full log under `<task-dir>/validate/logs/`). Do not fix in this session: failures go to the fixer.

## Core path
Run each check as `FLOWY_TASK_DIR=<task-dir> ~/git/flowy/bin/flowy-run <step>` in background Bash (independent checks in parallel, generate steps first; include `build` when configured). Give all failures in one batch to a `fixer` subagent (when that agent type is not available because `flowy init` was not run again, use `implementer`) with the filled `fixer.md` as its prompt on `agent_model.fixer`, or `agent_model.escalation` for `--fixer-model opus` or an escalation (no output → `opus`). Run `~/git/flowy/bin/flowy ws agent_model.<role>` and pass its output (`opus`, `sonnet`, `haiku` or `fable`) as `model` of the Agent call; no output → no `model` (never an empty string), the agent frontmatter applies; a non-zero exit is a config error: record it in log.md and report it, do not treat the role as unset. The `opus` fallback applies only to escalation, when the command prints nothing. Rerun the failed checks and stop after `--rounds` (see `~/git/flowy/docs/runtime.md`). On the core path MAIN is `none`: this session decides `VALIDATED` or `FAILED` itself and counts `--rounds` from its own `flowy-run` reruns; the subagent only reports its fixes or `ESCALATE`. Steps 1, 2 and 5 and the rules apply as written.

## Full pass before VALIDATED (`--scope full`, all checks)
Targeted reruns are fine while fixing. After the last fix run `~/git/flowy/bin/flowy-task-step gate --task-dir <task-dir> --repo <repo>` and run every listed step with the printed command until it prints `GATE-OK`; `VALIDATED` needs `GATE-OK`. Run them yourself (under `flowy runtime` agterm the fixer does, not through a runner, whose package list `RERUN` keeps).
- Generate steps first; if any changed a file, run them all again.
- A failure here is a normal fix round under `--rounds`. A step `gate` still lists after its run exited 0 also counts as a failed round (a generate step gets one repeat, then `FAILED` with the gate lines).
- A reason a run cannot clear (`no run command`, `no merge base`, a gate error) ends at once as `FAILED` with the reason.

`--scope touched` and a `--checks` subset cannot satisfy `ship`: their `VALIDATED` means the requested checks passed, with no gate run and no excluded check.

## Extension point: `flowy runtime` agterm
When `~/git/flowy/bin/flowy runtime` prints `agterm`, replace the core path by steps 3-4 below: runners are plain scripts (`flowy-runner`, no model) that wait for `START`, `RERUN [pkgs]` or `DONE` from the fixer companion, started with `flowy-spawn` (prints a session id; address is `<id>:left`), and the fixer talks to them with `flowy-msg`.

## 1. Decide what to run (main agent, cheap)
`git diff --name-only origin/<git.base>...HEAD` plus `git status --porcelain`, against `~/git/flowy/bin/flowy ws commands`:
- Generate: each `commands.generate` step whose `when` globs match a changed file, in config order (read its `note`); a step with only `pkgs` gets the changed packages.
- `--scope touched`: unit packages = the changed packages in the form `commands.packages` describes; integration packages = changed integration test packages plus those that cover changed code. If unsure, use `full` for integration.
- Read the `note` of every command you run (for example a lint that must never be swapped for another target).

## 2. Write the fixer brief
Copy `briefs/fixer.md` to `<task-dir>/validate/fixer.md`, filling the `{{...}}` fields (`{{SCOPE}}` is the `--scope` value, `{{CHECKS}}` the `--checks` list; spawn runners and run checks only for that list). Runners need no brief: they are plain scripts (`flowy-runner`), no model.

## 3. Spawn with `flowy-spawn`, agterm only (fixer first, the runners need its address)
```sh
export FLOWY_TASK_DIR=<task-dir>
B=~/git/flowy/bin
FIX=$($B/flowy-spawn --name fixer --role fixer --step validate-fixer --profile fixer --brief <task-dir>/validate/fixer.md)
GEN=$($B/flowy-spawn --name run-gen --step validate-runner --exec "$B/flowy-runner --check gen --fixer ${FIX}:left <generate step names, in order>")   # only if needed
LINT=$($B/flowy-spawn --name run-lint --step validate-runner --exec "$B/flowy-runner --check lint --fixer ${FIX}:left lint build")   # `build` only when configured
UNIT=$($B/flowy-spawn --name run-unit --step validate-runner --exec "$B/flowy-runner --check unit --fixer ${FIX}:left 'unit <pkgs or nothing for full>'")
INT=$($B/flowy-spawn --name run-integration --step validate-runner --exec "$B/flowy-runner --check integration --fixer ${FIX}:left 'integration <pkgs or nothing>'")
~/git/flowy/bin/flowy-msg send ${FIX}:left "RUNNERS gen=${GEN}:left lint=${LINT}:left unit=${UNIT}:left integration=${INT}:left"   # omit absent ones
```
`--fixer-model opus` → `--role escalation --step validate-fixer-escalated`.

## 4. Wait with `flowy-msg`, agterm only
`~/git/flowy/bin/flowy-msg read` (Bash timeout 285000), loop while it exits 124 (after 3 consecutive timeouts check that the fixer companion is still alive; stop after 15 consecutive timeouts ≈ 70 min and report stalled). The fixer replies with exactly one of:
- `VALIDATED rounds=<n>` + diff stat + one line per fix → done.
- `ESCALATE <reason>` (same failure twice, or a fix needs a design change) → close all companions and restart from step 3 with `--fixer-model opus`, or stop and ask the user if it already was the escalation role.
- `FAILED` + remaining failures after the last round → do not ship; report to the user.

## 5. Close and record
On `flowy runtime` agterm: `agtermctl session close --target <id>` for every companion (the core path has none). Append the result to `<task-dir>/log.md` (date, scope, rounds, result, fixes) and set the validation line in `state.md`. `python3 -I ~/git/flowy/bin/flowy-cost.py render <task-dir>` refreshes `cost.md`.

## Rules
- Only the fixer edits files. Runners never edit; the main agent does not fix during validation.
- No commit or push here.
- Integration tests run here because the workflow asks for them; nowhere else unless the user asks.
- Run only the commands from flowy.yaml, never a similar-looking target of your own choice.
