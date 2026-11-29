# Review (task coordinator)

| | fast | standard | heavy |
|---|---|---|---|
| Reviewers | `reviewer` | `reviewer` + `second_reviewer` | `reviewer_heavy` + `second_reviewer` (high effort); plus the `security-reviewer` agent when auth, SQL or API code changes |
| Debate | none | exchange + burden of proof | exchange + burden of proof; every critical proved by a test |
| Rounds | 1 | 1 | up to 3 (stop when no critical/major) |

## Start
- Claude: fill reviewer-claude.md (TASK_DIR, FEATURE_DIR, BASE, COORD) and `flowy-spawn --name reviewer-claude --role <reviewer|reviewer_heavy> --step review --profile reviewer --brief <file>`.
- Second reviewer (skip when `agents.second_reviewer.provider` is `none`): fill reviewer-second.md (TASK_DIR, FEATURE_DIR, BASE) and `flowy-spawn --name reviewer-second --role second_reviewer --step review-second --brief <file>`. It writes `{{TASK_DIR}}/.run/second-findings.md` ending with `END-OF-FINDINGS`; poll the file. Codex: if its screen shows "Hooks need review", `agtermctl session type --target <id> "3"` (never "trust all").
- Scope: `git diff origin/<base>...HEAD` plus the blast radius (callers, sibling paths, tests). Not the whole repo.

## Caller-trace (every level, in every brief)
For every function whose result changes: all callers (repository and service, incl. transactional/locking variants) and what each does with the data (re-sync/cleanup sets, diffs against old state, outbox/event enqueues, API responses). Does a filter or semantic change make a caller under-report? What happens with concurrent writers? Reviewers must name each caller they checked.

## Debate (standard, heavy)
1. Each reviewer reviews independently: severity (critical/major/minor), file:line, reason, fix, and a concrete failing scenario for critical/major.
2. Give reviewer-claude the second reviewer's findings (`PEER-FINDINGS <file>`). If the second reviewer is a session (claude, codex): write reviewer-claude's critical/major to `.run/peer-for-second.md` and type into it: "Label each finding in .run/peer-for-second.md CONFIRM, REFUTE (name the code path) or UNSURE; write .run/second-labels.md ending with END-OF-LABELS." Then `PEER-LABELS <file>` to reviewer-claude → `REVIEW-FINAL`. A one-shot reviewer (openai) cannot label: skip that exchange.
3. Status: ACCEPTED (confirmed by either), DROPPED (reporter accepted the refutation), DISPUTED.

## Burden of proof
- DISPUTED critical/major: ask a fixer round to write a test reproducing the scenario. It fails → ACCEPTED (keep the test). It passes → DROPPED, noted in the PR.
- Auth bypass, cross-tenant data access, privilege escalation and data loss are never dropped without such a test or an explicit proof.
- Severity disagreement: the higher wins.
- Every ACCEPTED critical/major is fixed test-first. Minor: fix if cheap, else list as follow-up.
- Still open after the last round → `TASK-RESULT <n> BLOCKED` with the evidence.

## review.md
Each finding: severity, file:line, reviewer, status, resolution (commit or reason). Close the reviewers.
