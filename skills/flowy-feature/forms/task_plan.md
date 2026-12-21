---
task: <n>
feature: <KEY or short-name>
title: <summary>
branch: <type>/<KEY or short-name>/<desc>
base: <git.base> | <branch of task k>
review: fast | standard | heavy
---

# Task <n>: <title>

For the implementer: everything needed is here. Do not explore beyond the files listed unless a step says so.

## Goal
<1-3 sentences; ACs covered: AC-1, AC-2>

## Files
One literal repo-relative file path per row, in backticks when it has a space; no globs or directories. Kind: `new`, `changed` or `deleted`. A rename is two rows (old `deleted`, new `new`). Generated files are listed like any other. Only these paths can be committed.
| File | New / changed | What |
|---|---|---|

## Tests first
Every AC of this task maps to at least one row (`flowy-analyze` checks it). Write these before the code; they must fail on assertions first.
Each row names one test: `module.Class.test_name` for Python, `pkg.TestName` or `pkg.TestName/sub` for Go, never a module, file or class (`flowy-analyze` refuses it).
| # | AC | Test (package.Name/sub) | Kind | Scenario | Expected |
|---|---|---|---|---|---|

Stubs needed so the tests compile: <signatures>

## Steps
1. <file - change - anchor (function/struct/sibling), never line numbers>

## Generation
<names of commands.generate steps, in order | none>

## Invariants
Owns and Must keep come from `1_plan.md`. Use `none: <reason>` only when the task also adds no stored copy, repair pass or send path. List every one under Adds: the implementer reports blocked when the work needs one that this plan does not name.
- Owns: <invariants this task introduces>
- Must keep: <invariants of other tasks>
- Adds: <every stored copy, repair pass or send path this task adds>

## Review focus
<caller-trace targets: functions whose result changes and their callers; checklist items from the template; ADRs that apply (number + rule)>

## Out of scope
- ...

## Risks
- ...
