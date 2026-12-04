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
| File | New / changed | What |
|---|---|---|

## Tests first
Every AC of this task maps to at least one row (`flowy-analyze` checks it). Write these before the code; they must fail on assertions first.
| # | AC | Test (package.Name/sub) | Kind | Scenario | Expected |
|---|---|---|---|---|---|

Stubs needed so the tests compile: <signatures>

## Steps
1. <file - change - anchor (function/struct/sibling), never line numbers>

## Generation
<names of commands.generate steps, in order | none>

## Review focus
<caller-trace targets: functions whose result changes and their callers; checklist items from the template; ADRs that apply (number + rule)>

## Out of scope
- ...

## Risks
- ...
