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
    auto_exit: 3s
    no_tui: false
    args: []
```

`review.engine: revmux` without the binary fails with `review.engine is 'revmux' but revmux is not on PATH`; `builtin` forces the built-in reviewers.

## How it works
`flowy-review engine` is the extension point and prints `revmux` or `builtin`. With revmux, `flowy-review run` stores the task under `<task>/.run/revmux` (the service repo stays untouched) and writes `.run/revmux-<round>.json` for the skills to read. It runs in a companion pane with agterm (a `REVMUX-DONE` message follows), or with `--no-tui` in the session otherwise.

## Limits
- Review levels map to the three default profiles only; other profiles need `review.revmux.profiles`.
- The built-in debate and burden-of-proof steps are not used with revmux; revmux's own synthesis and verification replace them.
- Without revmux, flowy falls back to the `reviewer` and `security-reviewer` subagents.
