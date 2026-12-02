---
name: flowy-validate
description: Validate a change in a repo with a flowy workspace, with agterm companions - run the workspace's generate steps first, then lint, unit and integration tests in parallel on plain-script runners, with one fixer that fixes all failures in a batch and reruns until green. Use after implementing a task, after PR-review fixes, or after a devtest fix. Uses agterm companions when available, else harness subagents.
---

# flowy-validate

Arguments: `--task-dir <features>/<feature>/tasks/<n>` (required, absolute; cost and logs go there), optional `--scope full|touched` (default `full` before a PR, `touched` for fix rounds), `--checks lint,unit,integration` (default all three), `--fixer-model default|opus` (`opus` uses the `escalation` role), `--rounds N` (default 3).

Runners are plain scripts (no model, no cost): they wait for `START`, `RERUN [pkgs]` or `DONE` from the fixer. Tools live in `~/git/flowy/bin`: `flowy-run` (runs one check, prints one PASS line or FAIL + max 60 lines, full log under `<task-dir>/validate/logs/`) and `flowy-spawn` (starts a tagged companion and prints its session id; address is `<id>:left`). Do not run checks in this session: everything runs in companions.

**Runtime:** `~/git/flowy/bin/flowy runtime`. On `harness`, skip steps 3-4: run each check with `flowy-run` in Bash (independent checks in parallel, generate steps first), give all failures in one batch to an `implementer` subagent with the filled `fixer.md` as its prompt (`model: opus` for `--fixer-model opus`), rerun the failed checks, and stop after `--rounds` (see `~/git/flowy/docs/harness-mode.md`). Step 1, 2, 5 and the rules stay the same.

## 1. Decide what to run (main agent, cheap)
`git diff --name-only origin/<git.base>...HEAD` plus `git status --porcelain`, against `~/git/flowy/bin/flowy ws commands`:
- Generate: each `commands.generate` step whose `when` globs match a changed file, in config order (read its `note`); a step with only `pkgs` gets the changed packages.
- `--scope touched`: unit packages = the changed packages in the form `commands.packages` describes; integration packages = changed integration test packages plus those that cover changed code. If unsure, use `full` for integration.
- Read the `note` of every command you run (for example a lint that must never be swapped for another target).

## 2. Write the fixer brief
Copy `briefs/fixer.md` to `<task-dir>/validate/fixer.md`, filling the `{{...}}` fields. Runners need no brief: they are plain scripts (`flowy-runner`), no model.

## 3. Spawn (fixer first, the runners need its address)
```sh
export FLOWY_TASK_DIR=<task-dir>
B=~/git/flowy/bin
FIX=$($B/flowy-spawn --name fixer --role fixer --step validate-fixer --profile fixer --brief <task-dir>/validate/fixer.md)
GEN=$($B/flowy-spawn --name run-gen --step validate-runner --exec "$B/flowy-runner --check gen --fixer ${FIX}:left <generate step names, in order>")   # only if needed
LINT=$($B/flowy-spawn --name run-lint --step validate-runner --exec "$B/flowy-runner --check lint --fixer ${FIX}:left lint")
UNIT=$($B/flowy-spawn --name run-unit --step validate-runner --exec "$B/flowy-runner --check unit --fixer ${FIX}:left 'unit <pkgs or nothing for full>'")
INT=$($B/flowy-spawn --name run-integration --step validate-runner --exec "$B/flowy-runner --check integration --fixer ${FIX}:left 'integration <pkgs or nothing>'")
agtermctl msg send --to ${FIX}:left "RUNNERS gen=${GEN}:left lint=${LINT}:left unit=${UNIT}:left integration=${INT}:left"   # omit absent ones
```
`--fixer-model opus` → `--role escalation --step validate-fixer-escalated`.

## 4. Wait
`agtermctl msg read --ack --wait --timeout 580` (Bash timeout 595000), loop. The fixer replies with exactly one of:
- `VALIDATED rounds=<n>` + diff stat + one line per fix → done.
- `ESCALATE <reason>` (same failure twice, or a fix needs a design change) → close all companions and restart from step 3 with `--fixer-model opus`, or stop and ask the user if it already was the escalation role.
- `FAILED` + remaining failures after the last round → do not ship; report to the user.

## 5. Close and record
`agtermctl session close --target <id>` for every companion. Append the result to `<task-dir>/log.md` (date, scope, rounds, result, fixes) and set the validation line in `state.md`. `python3 -I ~/git/flowy/bin/flowy-cost.py render <task-dir>` refreshes `cost.md`.

## Rules
- Only the fixer edits files. Runners never edit; the main agent does not fix during validation.
- No commit or push here.
- Integration tests run here because the workflow asks for them; nowhere else unless the user asks.
- Run only the commands from flowy.yaml, never a similar-looking target of your own choice.
