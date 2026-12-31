# revmux cookbook

## What it adds
A multi-agent code review: `flowy-review run` prepares the review context and drives revmux, which runs parallel reviewers with synthesis and verification. The flowy review level maps to a revmux profile: fast → `focused`, standard → `comprehensive`, heavy → `expert`.

## Requirements
- `revmux` on PATH, or `FLOWY_REVMUX_BIN=<path to the binary>`.

## Setup
Install revmux. With `review.engine: auto` (the default) flowy then uses it. Override in `flowy.yaml`:

```
review:
  engine: auto                # auto | revmux | builtin
  revmux:
    profiles: {fast: focused, standard: comprehensive, heavy: expert}
    followup_profile: final
    verify_fast: false
    auto_exit: 3s
    no_tui: false
    args: []
```

`review.engine: revmux` without the binary fails with `review.engine is 'revmux' but revmux is not on PATH`; `builtin` forces the built-in reviewers.

## How it works
`flowy-review engine` is the extension point and prints `revmux` or `builtin`. With revmux, `flowy-review run` stores the task under `<task>/.run/revmux` (the service repo stays untouched) and writes `.run/revmux-<round>.json` for the skills to read. Its `outcome` is `ok` (exit 0) when this run wrote a usable report and findings and no reviewer is missing, `degraded` (exit 0) when the report is usable but a reviewer in the manifest's `degraded` list is missing (the summary lists it under `missing`; `fallback` is `null` until a fallback run exists), `paused` (exit 3) when a Claude reviewer, or every reviewer, is out of usage (a board need `task-<n>` is raised and no retry should follow), else `failed` (exit 1) with a `reason`; `rc` is revmux's raw exit code (1 means findings). It runs in a companion pane with agterm (a `REVMUX-DONE` message follows), or with `--no-tui` in the session otherwise. To keep prompt and run cost down, `fast` passes `--no-verify` by default (`verify_fast: true` to enable), follow-up fix rounds (`r2+` with `--range`) downgrade to `followup_profile` (default `final`), `profile.md` references `CLAUDE.md`/`AGENTS.md` in the workdir instead of duplicating them, and `goal.md` inlines the task plan while pointing to `context/0_specs.md` for broader feature specs.

## Limits
- Review levels map to the three default profiles only; other profiles need `review.revmux.profiles`.
- The built-in verifier is not used with revmux; revmux's own synthesis and verification replace it. The burden-of-proof steps still apply.
- Follow-up rounds pass `--range <base-of-fixes>..HEAD` and `--accepted <file>` (the findings accepted so far, copied to `context/accepted-findings.md`).
- Without revmux, flowy falls back to the `code-reviewer` and `security-reviewer` subagents and the `verifier`.
