# 10. Offer templates earlier and more often

Status: Accepted
Date: 2026-12-04

## Context
A template match skips the plan, the plan review loop and the LLM analysts (0001): the plan comes from the template, and its tier, review level and budget are known. It is the cheapest path flowy has. Today `flowy-templater save` is offered only when a task "looks reusable (routine plumbing, done twice)", so a routine change is planned from scratch at least twice before it can become a template, and a template that almost matched (`NONE <reason>`) leaves no trace.

## Decision
- `match` records each near miss (`NONE` where the judge said `yes` or `unsure`) in `<ws>/templates/.misses.jsonl` with the reason.
- At the report, the orchestrator offers `save` when a finished task was low or medium risk with a single task and no accepted critical/major review finding, and offers `save --update <template>` when a near miss of that template was planned and its reason is a parameter the template could take.
- `flowy-templater list` shows uses, average cost and near misses per template.

The bookkeeping is `bin/flowy-templates` (`miss`, `list`, `offer`), a script with no model; whether a near miss's reason is a parameter the template could take stays with the orchestrator.

## Alternatives considered
- Save every task as a template - noise; most features are not repeated.
- Looser matching - a wrong match skips plan review, which is the risk this path takes.

## Consequences
- Good: more changes take the cheapest path; templates grow parameters from real misses.
- Bad / cost: one question at the end of eligible features; the developer still approves every template.
