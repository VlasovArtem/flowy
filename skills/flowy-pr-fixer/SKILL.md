---
name: flowy-pr-fixer
description: Handles review feedback on a PR made by flowy-task (or any PR in a repo with a flowy workspace) - collects unresolved review threads and comments, starts a fixer (an `implementer` subagent; a `flowy-spawn` companion in agterm) that fixes code or drafts replies, validates with flowy-validate, pushes, and posts the replies only after the developer approves them. Use when asked to address, fix or answer PR comments or review feedback.
---

# flowy-pr-fixer

Arguments: PR number (default: the PR of the current branch), optional `--model opus` (start with the escalation role), `--only C1,C3` (subset). Runtime: `~/git/flowy/bin/flowy runtime` (see `~/git/flowy/docs/runtime.md`). This session coordinates only: it never reads code or comments in full; the fixer does.

## 1. Locate
0. Task folders are in the flowy workspace, outside the repo. Run `~/git/flowy/bin/flowy ws` in the repo first. It prints the workspace (`FLOWY_WS_DIR`) and `FLOWY_FEATURES=<absolute path>`; `<features>` below means that path. Write it out literally in every command (shell variables do not persist between commands). If `flowy ws` fails, stop and tell the user the repo has no flowy workspace (`flowy list`).
1. `~/git/flowy/bin/flowy gh pr view <pr> --json number,headRefName,baseRefName,isDraft,state` (the account follows the workspace; see [GitHub credentials](~/git/flowy/docs/config.md#github-credentials)). Closed → stop. Merged → step 1.2, then the Merged task PR paragraph for a flowy task; a merged PR not from flowy stops as today.
2. Task folder: the `tasks/<n>` whose `0_plan.md` frontmatter has `branch: <headRefName>` (`grep -l "branch: <head>" <features>/*/tasks/*/0_plan.md`). None and the PR is merged → stop (no `pr-<n>` folder). None otherwise (PR not from flowy-task) → create `<features>/pr-<n>/tasks/1/` with a two-line `0_plan.md` (PR title and link) and say so. A task of a feature run by the tick has `tasks.<n>.runner: tick` in `state.json` (`~/git/flowy/bin/flowy-state <feature-dir> show`, or read the file): follow the tick-task paragraph at the end of this step for it.
3. `git fetch origin && git switch <head> && git pull --ff-only`. Tracked changes in the working tree → stop and ask.
4. `~/git/flowy/bin/flowy-pr-comments <pr> <task-dir>` (it reads every page; it skips resolved threads and comments already answered; the PR owner's own reviews and top-level comments are notes unless they start with `/fix`). It hands over only comments by the PR owner, when that is the account the workspace acts as, and by accounts in `review.trusted_authors`; the others are withheld ([Trusted authors](~/git/flowy/docs/config.md#trusted-authors)). Exit 3: the read is incomplete: stop the round, report the printed reason, push and post nothing; run the command again later. Exit 1: report the message and stop. Exit 0 has three outcomes, by the summary line:
   - 0 items and 0 withheld → report "nothing open" and stop.
   - Any new withheld comment (`k new` above 0) → show their ids (the printed `new withheld ids` line) and authors (`withheld` in `<task-dir>/pr/comments.json`), give the developer the printed `--show` command to run in their own terminal, never read the files under `trust/` yourself, and ask once: continue without them / stop. First record the need with `~/git/flowy/bin/flowy-state <feature-dir> need withheld-<pr> "withheld comments on PR #<pr>" --task <n>` (a new `pr-<n>` folder is initialised before that, step 5), then ask with AskUserQuestion, and after the answer mark it done with `~/git/flowy/bin/flowy-state <feature-dir> done withheld-<pr>`. Where `flowy runtime` prints `agterm`, the need shows in the board Inbox as "answer in session"; the question is still asked here. Stop → end the round; continue with 0 items → report the withheld count and stop.
   - Otherwise → go on with the items; 0 items → report the withheld count and stop.
5. Board: a new `pr-<n>` folder first gets `~/git/flowy/bin/flowy-state <feature-dir> init --title "<PR title>"` and `task 1 branch=<head> base=<base> pr=<pr>`; then run `~/git/flowy/bin/flowy-state <feature-dir> phase fixing` (it regenerates `state.md`'s `Phase:` line; it needs `state.json`, so `init` comes first) and log the item count; then `~/git/flowy/bin/flowy-state <feature-dir> task <n> stage=pr-review note="fixing round <k>: <count> items"`.

**Tick task** (`tasks.<n>.runner: tick`, flow at `done` with a PR). Skip step 1.3: the tick fast-forwards the task's worktree itself, and this session never changes branch. Collect the comments (step 1.4) and ask about withheld ones as above. Then run `~/git/flowy/bin/flowy tick <feature> --pr-round <n>` with the arguments of this skill (`--only C1,C3`, `--escalate` for `--model opus`; `<feature>` is the bare feature name), and wait with `~/git/flowy/bin/flowy tick <feature> --wait <n>` (Bash timeout 285000; loop while it exits 124). The fixer, generate, checks, gate, commit, push and CI run in the flow ([ADR 0041](~/git/flowy/docs/adr/0041-run-pr-fix-rounds-in-the-task-flow.md)): leave out steps 2 and 3. Exit 1 of `--pr-round` (a round or action already runs, no PR, no round to run): tell the developer the reason on stderr. A flow that stops continues with `flowy tick <feature> --task <n>`. A need `tq-<n>-<k>` is answered as in step 5 of `skills/flowy-feature/SKILL.md` (Runner `tick`). When the wait prints `step: done`, continue with the replies as in step 4; on `step: blocked` or `step: failed` show the printed reason, post nothing, and continue the round with `flowy tick <feature> --task <n>`: the drafts are not approved until the developer says so, and `flowy-pr-post` runs only after that approval. Then step 5.

**Merged task PR** (state MERGED, task folder found). A round would push to a merged branch (D18), so the comments become one added task, planned in this session:
- a. Feature stage `closed` or `released` (`~/git/flowy/bin/flowy-state <feature-dir> show`), or the feature PR (`pr` of the feature in `state.json`) is merged (`~/git/flowy/bin/flowy gh pr view <pr> --json state`): tell the developer the follow-up needs a new feature; stop.
- b. Leave out steps 1.3 and 1.5: write no stage, phase or note of the merged task, and never switch branch.
- c. Collect the comments as step 1.4 (withheld ones as there; 0 items → as there). Show the items (C-id, path, one line each).
- d. Ask once (AskUserQuestion): plan a follow-up task / stop.
- e. The payload: `{"title": "Review comments of PR #<pr>", "what": "items <C-ids> of <task-dir>/pr/comments.md; <k> withheld", "depends_on": []}`. No comment text; for withheld comments only the count.
- f. `flowy runtime` prints `agterm`: run `~/git/flowy/bin/flowy-state <feature-dir> request add-task '<payload>' --planner "$AGTERM_SESSION_ID:$AGTERM_PANE_ID"`. Exit 3 (another planner of the feature is live): tell the developer once that it waits, then make one `~/git/flowy/bin/flowy-state ...` call per try, about 30 s apart (no shell `sleep` or loop). Exit 0 prints `<rid>`: follow "Plan-only session" of `skills/flowy-feature/SKILL.md` for `<rid>` from its step 1 (it deletes the marker when it ends). The orchestrator never lists this request (`wait --any` leaves out a request with a live planner).
- g. Other runtimes: record no request and write no marker; plan the task directly as steps 2 to 5 of "Plan-only session" say, without `check-msg` and `request-done`. If the session dies, the comments are still open and the skill can run again.
- h. Replies that name the follow-up are posted (step 4, `flowy-pr-post`) only after its plan is approved; then step 5 (ledger, log) for the merged task's folder.

## 2. Fixer
Fill the brief (the `fill.sh` call below), then:
```sh
export FLOWY_TASK_DIR=<absolute task dir>; k=<round: 1 + number of existing pr/round-*.md>
mkdir -p $FLOWY_TASK_DIR/.run
~/.claude/skills/flowy-task/scripts/fill.sh ~/.claude/skills/flowy-pr-fixer/fixer.md $FLOWY_TASK_DIR/.run/pr-fixer.md \
  TASK_DIR=$FLOWY_TASK_DIR PR=<pr> ROUND=$k ONLY="<ids or all>" MAIN="none"
```
**Core path:** start an `implementer` subagent with `$FLOWY_TASK_DIR/.run/pr-fixer.md` as its prompt (`model: opus` for `--model opus` or escalation). Its final reply is the result; there is no `flowy-msg` wait.
- `PR-FIXED <round file>` → 3.
- `ESCALATE <reason>` → rerun this step with `model: opus` and the same round (it continues from the round file). Already escalated → show the reason to the user and stop.
- `ASK C<i>: <text>` → a question only the developer can answer (intent, product, scope): ask the user, then rerun the subagent with the answer appended to the brief.

**Extension point: agterm.** When `flowy runtime` prints `agterm`, fill `MAIN="$AGTERM_SESSION_ID:$AGTERM_PANE_ID"` and start the companion instead:
```sh
FX=$(~/git/flowy/bin/flowy-spawn --name pr-fixer --role fixer --step pr-fix --profile implementer --brief $FLOWY_TASK_DIR/.run/pr-fixer.md)
```
`--model opus` or escalation → `--role escalation --step pr-fix-escalated`. Wait with `~/git/flowy/bin/flowy-msg read` (loop; after 3 consecutive timeouts check that the fixer companion is still alive, and stop after 15 consecutive timeouts ≈ 70 min) for the same three messages; reply to `ASK` with `ANSWER <text>` and close the companion when escalating.

## 3. Validate and push
1. If the round changed code: load `flowy-validate` with `--task-dir <task-dir> --scope touched`, then once more with `--scope full` when the fixes touched shared code (shared packages, repositories, migrations, `api/`). `FAILED` → stop, report.
2. Agterm only: send `DONE` to the fixer and close it.
3. Both paths: `git add -A && git commit -m "$(~/git/flowy/bin/flowy-commit-msg --type fix --scope <scope> --ticket <KEY> --summary 'address review comments (round <k>)')"`, `git push` (never force). Then `~/git/flowy/bin/flowy-state <feature-dir> sync` reconciles the state (the `PostToolUse` hook does it too after a push).

## 4. Replies (the developer approves first)
Show the round file's table (C-id, decision, one-line summary) and the draft replies; `~/git/flowy/bin/flowy-state <feature-dir> need replies-<pr> "approve PR #<pr> replies" --task <n>` (`done` after the answer); ask in one AskUserQuestion: post all / let me edit (`<task-dir>/pr/replies.json`, set `approved`) / post none. "Post all" → set `approved: true` on every entry. Then `~/git/flowy/bin/flowy-pr-post <pr> <task-dir>`. It answers only the items of the last complete read, one reply per item; a `not posted` line on stderr means the comments of that item changed: start a new round (step 1.4) instead of posting it. Any other failure of `flowy-pr-post` (a timeout, no comment id back): run `flowy-pr-comments` again (step 1.4) before posting anything, because the reply may already be on the PR. Never resolve threads, request reviewers or mark ready-for-review unless the user says so.

## 5. Record
Append each review comment you acted on to the ledger: `~/git/flowy/bin/flowy-findings <feature-dir> add --stage pr-round-<k> --reviewer human --severity <critical|major|minor> --status <accepted|rejected>` (`rejected` = replied without a change). `log.md`: round, items by decision, commits, validation, replies posted. `state.md`: review column `round <k>: <fixed>/<replied>/<asked>`, Next: "wait for review". `python3 -I ~/git/flowy/bin/flowy-cost.py render <task-dir>`. Report: commits, replies posted, withheld comments (count), follow-ups, cost of the round.
Recurring review themes (the same kind of comment twice across PRs) → suggest `flowy-templater save --update` or a pitfall in `flowy-task/review.md`.
