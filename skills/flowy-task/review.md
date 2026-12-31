# Review (task coordinator)

Check the active review engine first: `~/git/flowy/bin/flowy-review engine` (prints `revmux` or `builtin`; see `~/git/flowy/docs/runtime.md`). Core path: with `revmux`, run it directly in Bash with `--no-tui` and without `--notify`, then read `{{TASK_DIR}}/.run/revmux-<round>.json` and use its report only when it has `outcome: ok` or `degraded` (else see **Start (revmux)** item 2); builtin reviewers are `code-reviewer` subagents (and `security-reviewer`) that review independently and once, and one verifier checks their critical/major findings. The agterm steps below apply only when `~/git/flowy/bin/flowy runtime` prints `agterm` (extension point).

| | fast | standard | heavy |
|---|---|---|---|
| Builtin reviewers | `code_reviewer` | `code_reviewer` + `second_reviewer` | `reviewer_heavy` + `second_reviewer` (high effort); plus the `security-reviewer` agent when auth, SQL or API code changes |
| `revmux` profile | `focused` | `comprehensive` | `expert` (plus optional `security-reviewer` when auth, SQL or API code changes); overrides in `review.revmux.profiles` |
| Verifier | when there are merged critical/major findings (builtin) | when there are merged critical/major findings (builtin) | when there are merged critical/major findings (builtin) |
| Synthesis | merge + verifier (builtin) / revmux synthesis (`--no-verify`) | merge + verifier (builtin) / revmux synthesis+verify | merge + verifier (builtin) / revmux synthesis+verify; every critical proved by a test |
| Rounds | 1 | 1 | up to 3 (stop when no critical/major) |

**Subagent models (both engines).** A `code-reviewer` subagent runs on `agent_model.code_reviewer` (`fast`, `standard`), on `agent_model.reviewer_heavy` on `heavy` (no output → `opus`). The `security-reviewer` subagent runs on `agent_model.reviewer_heavy` (no output → no `model`, its frontmatter is opus), also for the `security-reviewer` that `expert` may add under `revmux`. The second reviewer run as a subagent uses `agent_model.second_reviewer` (provider `none` still skips it). The `verifier` subagent uses `agent_model.verifier`. Run `~/git/flowy/bin/flowy ws agent_model.<role>` and pass its output (`opus`, `sonnet`, `haiku` or `fable`) as `model` of the Agent call; no output → no `model` (never an empty string), the agent frontmatter applies; a non-zero exit is a config error: record it in log.md and report it, do not treat the role as unset. The `opus` fallback applies only when the command prints nothing.

## Start (revmux)
When `flowy-review engine` prints `revmux`:
1. Start a companion pane so the TUI is visible (auto-exits on finish, or falls back to `--no-tui` when headless):
   ```sh
   FLOWY_TASK_DIR={{TASK_DIR}} ~/git/flowy/bin/flowy-spawn --name revmux-r1 --step review \
     --exec "~/git/flowy/bin/flowy-review run --level {{REVIEW}} --task-dir {{TASK_DIR}} --feature-dir {{FEATURE_DIR}} --base {{BASE}} --round r1 --notify $AGTERM_SESSION_ID:$AGTERM_PANE_ID"
   ```
   `flowy-review run` converts `{{REVIEW}}` to the configured `revmux` profile, populates `{{TASK_DIR}}/.run/revmux` with `0_plan.md`, `0_specs.md`, repo guides, the diff command, and the caller-trace rules below (never writing to the service repo), and runs `revmux`.
   When a round starts, record `git rev-parse HEAD`: it is the next round's base-of-fixes.
2. Wait for `REVMUX-DONE round=<round> ... report=<report.md> findings=<findings.json>`, and proceed only when `{{TASK_DIR}}/.run/revmux-<round>.json` has `outcome: ok` or `degraded` (revmux exiting 1 means findings; the wrapper handles that). `degraded`: use the report and name the missing reviewer (summary `missing`) in the result. `paused` (exit 3, `REVMUX-PAUSED`): do not retry; report the task blocked with the `missing` names and the reset time (the orchestrator's need `task-<n>` replaces the script's, so repeat the reset time). `failed` with reason `fallback_failed`: no automatic retry; report the task blocked, and after the developer's answer run the same round again as `r<k>-retry<m>` with the same `--range` and `--accepted`. Any other failed round (`REVMUX-FAILED`, a non-zero `flowy-review run` exit or no summary; exits before the round name is chosen write none): retry once with `--round r<k>-retry` and the same `--range` / `--accepted`; if that fails too, use the builtin review for the round. Never read a report from a failed round, nor from a paused one. The retry is not a new round for the 3-round limit. In agterm (see `flowy runtime`), on a `flowy-msg read` timeout, if the companion session is absent or has no foreground command left (the session stays after the command exits), read that attempt's summary; a missing one is a failed round.
3. Read `report.md` (and `findings.json` if needed). `revmux` already performs multi-lens review, synthesis, and code verification — skip **Merge and verify** below and go straight to **Burden of proof**.
4. For follow-up rounds on `heavy` after fixes: write the accepted findings to `{{TASK_DIR}}/.run/accepted-r<k>.md` and rerun with `--round r<k> --range <base-of-fixes>..HEAD --accepted {{TASK_DIR}}/.run/accepted-r<k>.md` (at most 3 rounds; a `degraded` round counts as a round; stop when no critical/major remain). `flowy-review` automatically switches follow-up fix rounds (`r2+` with `--range`) to `final` (or `review.revmux.followup_profile`) instead of re-running `expert`.

## Start (builtin)
When `flowy-review engine` prints `builtin`. Round 1 fills the briefs with `scripts/fill.sh`, `RANGE=origin/{{BASE}}...HEAD`, `ACCEPTED=none` and `OUTPUT={{TASK_DIR}}/.run/second-findings-r1.md`. Reviewers are one-shot: close each one when its output arrives. In the core runtime, run them as `code-reviewer` subagents with the same filled briefs and the models of **Subagent models**; for the second reviewer, save its answer to the OUTPUT file if it did not write it.
- Claude: fill reviewer-claude.md (TASK_DIR, FEATURE_DIR, RANGE, ACCEPTED, COORD) and `flowy-spawn --name reviewer-claude --role <code_reviewer|reviewer_heavy> --step review --profile reviewer --brief <file>`. It sends `FINDINGS`.
- Second reviewer (skip when `agents.second_reviewer.provider` is `none`): fill reviewer-second.md (TASK_DIR, FEATURE_DIR, RANGE, ACCEPTED, OUTPUT) and `flowy-spawn --name reviewer-second --role second_reviewer --step review-second --brief <file>`. It writes the OUTPUT file ending with `END-OF-FINDINGS`; poll the file. Codex: if its screen shows "Hooks need review", `agtermctl session type --target <id> "3"` (never "trust all").
- Scope: the round's range plus the blast radius (callers, sibling paths, tests). Not the whole repo.

## Caller-trace (every level, in every brief and revmux scope)
For every function whose result changes: all callers (repository and service, incl. transactional/locking variants) and what each does with the data (re-sync/cleanup sets, diffs against old state, outbox/event enqueues, API responses). Does a filter or semantic change make a caller under-report? What happens with concurrent writers? Reviewers must name each caller they checked.

## Merge and verify (builtin)
1. Record `git rev-parse HEAD` as the round's reviewed commit.
2. The reviewers (plus `security-reviewer` on `heavy` for auth, SQL or API code) work independently with their own lenses (`reviewer-claude`: completeness/caller-trace/contracts/tests; `reviewer-second`: adversarial correctness/failure modes) and never see each other's findings. Each finding: severity (`critical`/`major`/`minor`), lens, `file:line`, issue, failing scenario (required for critical/major), fix.
3. A reviewer output that is missing, failed or unterminated (no verdict line; no `END-OF-FINDINGS` from the second reviewer) is not an approval: retry that reviewer once, then `ESCALATE`.
4. Merge and dedupe by root cause (the higher severity wins), give each finding an id, and write the critical/major ones to `{{TASK_DIR}}/.run/findings-r<k>.md`. None → no verifier.
5. One verifier for all of them. Fill verifier.md (TASK_DIR, FEATURE_DIR, RANGE, FINDINGS, OUTPUT) with `OUTPUT={{TASK_DIR}}/.run/verdicts-r<k>.md`. Core: a `verifier` subagent (`agent_model.verifier`) with the filled brief; save its answer to that file if it did not write it. agterm: `flowy-spawn --name verifier-r<k> --role verifier --step review-verify --profile reviewer --allow Write --brief <file>`, poll the file for `END-OF-VERDICTS`; after 3 timeouts of `flowy-msg read` without it, close the verifier.
6. Status: `CONFIRMED` → ACCEPTED, `REFUTED` → DROPPED, `UNSETTLED` → DISPUTED (protected findings: see **Burden of proof**).

A verdict that is missing or omitted (verifier failed, unterminated file, id left out) or given without a code path is `UNSETTLED`.

### Delta rounds (heavy)
After the fixes of round `k-1` are committed, review only the fixes:
- base-of-fixes is the previous round's reviewed commit: `RANGE=<base-of-fixes>..HEAD`.
- First write the findings accepted so far to `{{TASK_DIR}}/.run/accepted-r<k>.md`, then fill `ACCEPTED={{TASK_DIR}}/.run/accepted-r<k>.md`.
- Fresh reviewers with newly filled briefs and the same models (`code_reviewer` or `reviewer_heavy`, `second_reviewer`, `verifier`; `security-reviewer` only when the delta touches auth, SQL or API code), output `{{TASK_DIR}}/.run/second-findings-r<k>.md`.
- New critical/major findings, and accepted ones a fix does not close, go to the verifier (`{{TASK_DIR}}/.run/verdicts-r<k>.md`).

No new fix commit → no further round. There are at most 3 rounds; stop when a round leaves no critical/major. One still open after the last round → the task is BLOCKED: `flowy-task-step report blocked` (coordinator.md, Messages).

## Burden of proof
- DISPUTED critical/major: ask a `fixer` round (prompt marked `TEST-ONLY`: test only, production code unchanged, original result reported) to write a test reproducing the scenario. It fails → ACCEPTED (keep the test). It passes → DROPPED, noted in the PR.
- Protected findings (auth bypass, cross-tenant data access, privilege escalation, data loss): `REFUTED alone` never drops them, they become DISPUTED. They are dropped only by a passing reproducing test or by a written file:line proof in review.md.
- A disputed finding that nothing settles stays open and blocks.
- A finding reported by both reviewers still goes to the verifier.
- Severity disagreement: the higher wins.
- Every ACCEPTED critical/major is fixed test-first, on the core path by a `fixer` subagent (never the warm implementer; when the type is not available, use `implementer`), by extending an existing test when one fits. Minor: fix if cheap, else list as follow-up.
- Still open after the last round → keep the full evidence in review.md or result.md and run `flowy-task-step report blocked`; `--text` is a one-line, credential-free summary of at most 2,000 characters.

## review.md
Each finding, in these columns: `severity | file:line | reviewer | status | verdict | proof | resolution` (resolution: commit or reason). Also append each to the feature's ledger (ADR 0007): `~/git/flowy/bin/flowy-findings add {{FEATURE_DIR}} --stage review-r<k> --task {{N}} --reviewer <reviewer> --lens <lens> --model <model> --severity <s> --status <accepted|rejected|dropped> [--proven] [--verdict <confirmed|refuted|unsettled>]` (`--proven` when a test reproduced it; `--verdict` for the findings the verifier saw).
