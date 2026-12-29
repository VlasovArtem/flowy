---
task: <n>
feature: <KEY or short-name>
title: <summary>
branch: <type>/<KEY or short-name>/<desc>
base: <git.base> | <branch of task k>
review: fast | standard | heavy
screens: <name>, <name> | none
red: none
red_reason: <why>
---
The `screens` line only in a workspace with `design.reference` (else delete it): one line, comma separated, the screens of `design.screens` this task changes; `none` when a Files row matches `design.paths` but nothing visible changes.

# Task <n>: <title>

For the implementer: everything needed is here. Do not explore beyond the files listed unless a step says so.

## Goal
<1-3 sentences; ACs covered: AC-1, AC-2>

## Files
One literal repo-relative file path per row, in backticks when it has a space; no globs or directories. Kind: `new`, `changed` or `deleted`. A rename is two rows (old `deleted`, new `new`). Generated files are listed like any other. Only these paths can be committed. List the companion files a change predictably needs (the ADR index for a new ADR, the docs of a changed config key, tests that pin the changed behaviour); `flowy-analyze` checks some of them (the ADR index, the workspace's `analyze.rules`).
| File | New / changed | What |
|---|---|---|

## Tests first
Every AC of this task maps to at least one table row with a test name (`flowy-analyze` checks it); a note under the table does not cover an AC, and the final gate blocks the task for it. Write these before the code; they must fail on assertions first, except `keep` rows, which must pass before and after.
A visual AC (`screen <name>: diff ≤ <score>`) needs no row: the visual step proves it. A task whose ACs are all visual and has no row needs `red: none` with `red_reason`.
Refactor or perf task whose tests already pass: add a test that fails on the old behaviour, or put `red: none` and `red_reason: <why no test can fail first>` in the front matter (no red check; validate and CI still run). The two `red` lines in the front matter above are optional: delete them unless the task needs the exemption.
Each row names one test: `module.Class.test_name` for Python, `pkg.TestName` or `pkg.TestName/sub` for Go, never a module, file or class (`flowy-analyze` refuses it).
Kind: `unit` or `integration`, nothing else (`flowy-analyze` refuses any other Kind).
Add as few tests as prove the ACs:
- Action: `extend` (a new case in the existing test the row names), `new: <why no existing test fits>`, `replace: <old test>` (deleted in this task; list its file under Files), `change: <old expectation -> new>` (an existing test whose expectation this task makes wrong) or `keep` (an existing test that already proves the AC and passes today). Look for an existing test first.
  - For every row ask whether it fails on today's code. If the old code already does it, the row is `keep`; red refuses any other row that passes.
  - Search the existing tests for the behaviour this task changes. Each one that asserts the old behaviour is a `change` row; red counts a failing test the plan does not list as a regression.
- Level: call the function directly by default, with table cases or subtests for variants of one rule. At most two rows per task run the whole program (a CLI process, a container, a full UI); for more, say why in Scenario.
- Unit decision tests: call the production decision function with small state/task factories and mock only stable external adapters, preferably with `autospec`. Do not launch subprocesses, make network calls or sleep in a unit case or fixture.
- Integration rows: start Scenario with `Boundary: <the real interaction>` (`flowy-analyze` WARNs on an integration or ui row without it, or with `n/a`) (for example process detection, CLI wiring, a Git operation, lock ownership or UI dispatch); keep one focused check per boundary and put decision combinations in unit rows.
  - Good unit row: Scenario `a task in stage merged, runner tick, flow done` / Expected `check_round refuses; state, plan and replies unchanged` (Cost `unit`, mocks at `git`, `gh`, locks).
  - Good integration row: Scenario `Boundary: a worktree behind origin fast-forwards in a real temporary repo` / Expected `HEAD equals origin; a diverged worktree refuses and keeps HEAD` (Cost `integration`; the decisions around it stay unit rows).
- No row that only checks the wording of a document. Text that a program or an agent depends on (a command, a message name) may be checked.
- Cost: `unit` (a function call, no process or UI), `integration` (a subprocess, git repo, tick spawn or several modules) or `ui` (the board app or another full UI). Pick the cheapest class that proves the AC: no board app or tick spawn where a pure function test does. `flowy-analyze` FAILs more than `limits.slow_tests_per_task` (default 2) ui and integration rows together, and more than `limits.new_tests_per_task` (default 12) rows.
- Reuse fixtures and helpers (`tests/helpers.py`, `tests/board_case.py`, the class's `setUp`/`setUpClass`) instead of building new ones.
- Extend an existing test file before adding a new one.
- Over a limit on purpose: add a line `Test budget reason: <why>` under the table (non-empty; `-` or `n/a` does not count).
| # | AC | Test (package.Name/sub) | Kind | Scenario | Expected | Action | Cost |
|---|---|---|---|---|---|---|---|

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
