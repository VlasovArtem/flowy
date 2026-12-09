# Review (task coordinator)

Check the active review engine first: `~/git/flowy/bin/flowy-review engine` (prints `revmux` or `builtin`; see `~/git/flowy/docs/runtime.md`). Core path: with `revmux`, run it directly in Bash with `--no-tui` and without `--notify`, then read `{{TASK_DIR}}/.run/revmux-<round>.json`; builtin reviewers are `reviewer` subagents (and `security-reviewer`), with the debate done via SendMessage. The agterm steps below apply only when `~/git/flowy/bin/flowy runtime` prints `agterm` (extension point).

| | fast | standard | heavy |
|---|---|---|---|
| Builtin reviewers | `reviewer` | `reviewer` + `second_reviewer` | `reviewer_heavy` + `second_reviewer` (high effort); plus the `security-reviewer` agent when auth, SQL or API code changes |
| `revmux` profile | `focused` | `comprehensive` | `expert` (plus optional `security-reviewer` when auth, SQL or API code changes); overrides in `review.revmux.profiles` |
| Debate / synthesis | none (builtin) / revmux synthesis (`--no-verify`) | exchange + burden of proof (builtin) / revmux synthesis+verify | exchange + burden of proof (builtin) / revmux synthesis+verify; every critical proved by a test |
| Rounds | 1 | 1 | up to 3 (stop when no critical/major) |

## Start (revmux)
When `flowy-review engine` prints `revmux`:
1. Start a companion pane so the TUI is visible (auto-exits on finish, or falls back to `--no-tui` when headless):
   ```sh
   FLOWY_TASK_DIR={{TASK_DIR}} ~/git/flowy/bin/flowy-spawn --name revmux-r1 --step review \
     --exec "~/git/flowy/bin/flowy-review run --level {{REVIEW}} --task-dir {{TASK_DIR}} --feature-dir {{FEATURE_DIR}} --base {{BASE}} --round r1 --notify $AGTERM_SESSION_ID:$AGTERM_PANE_ID"
   ```
   `flowy-review run` converts `{{REVIEW}}` to the configured `revmux` profile, populates `{{TASK_DIR}}/.run/revmux` with `0_plan.md`, `0_specs.md`, repo guides, the diff command, and the caller-trace rules below (never writing to the service repo), and runs `revmux`.
2. Wait for `REVMUX-DONE round=r1 ... report=<report.md> findings=<findings.json>` (also recorded in `{{TASK_DIR}}/.run/revmux-r1.json`). On `REVMUX-FAILED`, check the pane or fall back to builtin reviewers.
3. Read `report.md` (and `findings.json` if needed). `revmux` already performs multi-lens review, synthesis, and code verification — skip the manual Debate section below and go straight to **Burden of proof**.
4. For follow-up rounds on `heavy` after fixes: rerun with `--round r2 --range <base-of-fixes>..HEAD` (up to 3 rounds; stop when no critical/major remain). `flowy-review` automatically switches follow-up fix rounds (`r2+` with `--range`) to `final` (or `review.revmux.followup_profile`) instead of re-running `expert`.

## Start (builtin)
When `flowy-review engine` prints `builtin`:
- Claude: fill reviewer-claude.md (TASK_DIR, FEATURE_DIR, BASE, COORD) and `flowy-spawn --name reviewer-claude --role <reviewer|reviewer_heavy> --step review --profile reviewer --brief <file>`. On `fast` (1 round, no debate), close it as soon as `FINDINGS` arrives so it does not sit in `flowy-msg read`.
- Second reviewer (skip when `agents.second_reviewer.provider` is `none`): fill reviewer-second.md (TASK_DIR, FEATURE_DIR, BASE) and `flowy-spawn --name reviewer-second --role second_reviewer --step review-second --brief <file>`. It writes `{{TASK_DIR}}/.run/second-findings.md` ending with `END-OF-FINDINGS`; poll the file. Codex: if its screen shows "Hooks need review", `agtermctl session type --target <id> "3"` (never "trust all").
- Scope: `git diff origin/<base>...HEAD` plus the blast radius (callers, sibling paths, tests). Not the whole repo.

## Caller-trace (every level, in every brief and revmux scope)
For every function whose result changes: all callers (repository and service, incl. transactional/locking variants) and what each does with the data (re-sync/cleanup sets, diffs against old state, outbox/event enqueues, API responses). Does a filter or semantic change make a caller under-report? What happens with concurrent writers? Reviewers must name each caller they checked.

## Debate (builtin: standard, heavy)
1. Each reviewer reviews independently with its lens (`reviewer-claude`: completeness/caller-trace/contracts/tests; `reviewer-second`: adversarial correctness/failure modes): severity (`critical`/`major`/`minor`), lens, `file:line`, issue, failing scenario (required for critical/major), fix.
2. Short-circuits before exchanging:
   - Neither reviewer has any `critical`/`major` findings → skip Debate.
   - Findings independently reported by both reviewers on the same root cause → mark `ACCEPTED` directly without exchanging them.
   - Only send uncorroborated `critical`/`major` findings to the other reviewer (if one side has none, skip sending an empty list).
3. Exchange uncorroborated critical/major findings: give reviewer-claude the second reviewer's findings (`PEER-FINDINGS <file>`). If the second reviewer is a session (claude, codex, agy) and reviewer-claude has uncorroborated findings: write them to `.run/peer-for-second.md` and type into it: "Label each finding in .run/peer-for-second.md CONFIRM, REFUTE (name the code path) or UNSURE; write .run/second-labels.md ending with END-OF-LABELS." Then `PEER-LABELS <file>` to reviewer-claude → `REVIEW-FINAL`. A one-shot reviewer (openai) cannot label: skip that exchange.
4. Status: ACCEPTED (corroborated or confirmed by either), DROPPED (reporter accepted the refutation), DISPUTED.

## Burden of proof
- DISPUTED critical/major: ask a fixer round to write a test reproducing the scenario. It fails → ACCEPTED (keep the test). It passes → DROPPED, noted in the PR.
- Auth bypass, cross-tenant data access, privilege escalation and data loss are never dropped without such a test or an explicit proof.
- Severity disagreement: the higher wins.
- Every ACCEPTED critical/major is fixed test-first. Minor: fix if cheap, else list as follow-up.
- Still open after the last round → `TASK-RESULT <n> BLOCKED` with the evidence.

## review.md
Each finding: severity, file:line, reviewer, status, resolution (commit or reason). Also append each to the feature's ledger (ADR 0007): `~/git/flowy/bin/flowy-findings {{FEATURE_DIR}} add --stage review-r<k> --task {{N}} --reviewer <reviewer> --lens <lens> --model <model> --severity <s> --status <accepted|rejected|dropped> [--proven]` (`--proven` when a test reproduced it). Close the reviewers.
