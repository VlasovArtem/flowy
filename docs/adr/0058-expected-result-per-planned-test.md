# 0058. Give each planned test an expected result before the code

Status: Proposed
Date: 2026-12-28
Feature: -
Supersedes: - (extends 0006, 0050, 0053) | Superseded by: -

## Context
Red has one rule: every planned test fails and no other test does. Two common cases cannot satisfy it. A row whose behaviour the old code already has is `passes`; an existing test that asserts the behaviour the task changes is `regress` unless the plan lists it. In feature 568 one plan had both, so no rewrite of the tests could go red. The decider answered `allow` for the contradicted test, but red never read that answer. `red: none` turns the check off for the whole task.

## Decision
We will give each "Tests first" row an expected result, taken from its Action, and let red judge each row against it.
1. `new`, `extend`, `replace` and the new `change` (an existing test whose expectation the task replaces) must fail on an assertion. `change` differs from `extend` only for the writer: the old expectation goes.
2. `keep` (new) must pass. A kept test that fails is `regress`. A subtest that another row names is judged by that row, not by its kept parent. A name with a `keep` row and another row is not kept.
3. A `test-change` question lists the tests in `data.tests`. On `allow`, from the decider or as the first word of the developer's answer, the flow stores them as `approved_tests`, and a resume as a new attempt keeps them. Red gets them as `--approved` and treats them as `change` rows. No other unplanned failure is accepted.
4. A plan with only `keep` rows proves nothing first: `flowy-analyze` FAILs it and red is `RED-UNJUDGED`. Such a task uses `red: none`.

## Alternatives considered
- Accept any failing test in a file the plan lists - hides real regressions.
- Drop a row that already passes - the AC loses its test in the plan, and nothing checks that it still passes.
- Read the test names from the question's text - a guess about what was approved.

## Consequences
- Good: a correct plan exists for tasks that change or preserve tested behaviour, and an allowed change ends the red loop.
- Bad / cost: a wrong `keep` hides a test that should fail first; the plan review must question it.
- Neutral: `data.tests` is optional, so an older question still works but approves nothing in red.
- Follow-ups: repeat detection per test instead of per signature; the traceback line in the refusal; plan-review questions.
