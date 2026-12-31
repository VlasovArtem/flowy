# 0074. Route plan approvals by fixed rules and log every decision

Status: Accepted
Date: 2026-12-31
Feature: 878_routing-rules-decision-log
Supersedes: - (narrows 0073) | Superseded by: -

## Context
ADR 0073 accepts a plan approval from the grant's leader or a plan_approver for any plan (bin/flowy_approval.py:112-176). A model judging its own difficulty is unreliable and no record shows why an approver was used.

## Decision
We will compute a route (`leader`, `plan_approver`, `developer`) with a script (bin/flowy_route.py) from declared plan facts, path lists in flowy.yaml and the grant budget, and enforce it in the approval path. A missing or unreadable fact never widens the route to `leader`. A token approval or rejection is accepted only from the open round's session. Each recorded approval and model rejection appends a line to `<feature>/answers.jsonl`, using the answer record fields of #658 plus route, rules and cost.

## Alternatives considered
- A 1-5 difficulty score - one fact usually decides and a sum dilutes it.
- Let the leader decide in its brief - not enforceable and costs context.
- A separate decisions file format - #658 would need a second reader.

## Consequences
- Good: same inputs give the same route; no model tokens.
- Bad / cost: the facts (`developer_only`, `## Paths`) are declared by the planner; the analyze check catches only listed task files missing from `## Paths`. A wildcard in `## Paths` only blocks `leader`; a plan_approver may approve it, and analyze catches a listed file later. Any session that can edit flowy.yaml can empty the lists: like 0073, this is a rule, not a security boundary.
- Follow-ups: #658 reads answers.jsonl and must never reuse kind `plan-approval`.
