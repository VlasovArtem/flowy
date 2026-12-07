# 9. A cheap spec check before planning

Status: Accepted
Date: 2026-12-04

## Context
Every later stage traces the `AC-n` of `0_specs.md`: the plan, the task plans, the tests, the review. An AC that is vague ("handles errors correctly"), untestable, or missing (the negative case, a limit, idempotency) is only noticed in plan review on medium/high risk, or not at all on low risk, and then shows up as a review finding or a PR comment. Checking an AC list is a small, well-defined job that a small model does well.

## Decision
After writing `0_specs.md` and before the template match, the orchestrator runs one Haiku-class check (`agents.spec_lint`, default `claude-haiku-5-5`, read-only) on the spec alone. It returns at most 10 findings in three kinds: `vague` (an AC with no observable result), `missing` (an expected negative, limit, error or non-functional case), `conflict` (two ACs or an AC and the scope disagree). The orchestrator fixes the spec or turns a finding into an open question for the developer (at most 4, one AskUserQuestion). It runs at every risk level, including templated changes. It is `bin/flowy-spec-lint <feature-dir>`, a script that runs `claude -p --tools ""` (providers `claude | none`), writes `spec-lint.json` and exits 0/1/2 for none/findings/error; errors never block planning.

## Alternatives considered
- Leave it to plan review - skipped on low risk and costs an Opus/Sonnet reviewer.
- Several spec agents (ambiguity, completeness, edge cases, privacy) - more cost; start with one and let 0007 show whether more pay off.

## Consequences
- Good: better ACs feed every later stage; costs cents per feature.
- Bad / cost: up to 4 more questions for the developer before planning.
