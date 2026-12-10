---
name: flowy-feature
description: Orchestrates a feature or fix in a repo with a flowy workspace, from a ticket (Jira key, GitHub issue) or an idea - specs, template match or planning with approval, split into tasks (one PR each) with an implementation plan per task, then runs each task through flowy-task (Sonnet coordinator, test-first, flowy-validate, review, draft PR). Resumable from <features>/<feature>/state.md (the workspace's features folder, ~/git/flowy/workspaces/<ws>/features). Use when asked to implement, fix, plan or continue a ticket or feature in such a repo.
---

# flowy-feature (orchestrator)

Arguments: a ticket (a key matching one of the workspace's `trackers`, or its URL) or a short idea text; optional `--type feature|fix|bugfix` (default from the ticket), `--name <short-name>` (without a ticket), `--review fast|standard|heavy` (override), `--plan-only`.

**Runtime:** the core path is Claude Code: subagents, background Bash, AskUserQuestion; each task coordinator runs as its own headless session via `flowy-spawn --headless`. Run `~/git/flowy/bin/flowy runtime` first: when it prints `agterm`, the optional agterm cookbook replaces single steps (companion sessions, `flowy-msg`, dialogs); the mapping is in `~/git/flowy/docs/runtime.md`. The workflow below is the same either way.

## Rules for this session
- **Feature folders live outside the repo** in the flowy workspace. Run `~/git/flowy/bin/flowy ws` in the repo first. It prints the workspace (`FLOWY_WS_DIR`) and `FLOWY_FEATURES=<absolute path>`; `<features>` below means that path. Write it out literally in every command (shell variables do not persist between commands). If `flowy ws` fails, stop and tell the user the repo has no flowy workspace (`flowy list`). Never write flow files into the repo.
- **Read rule** (enforced by a hook, `read_guard.max_lines` in flowy.yaml, default 300): never read more than that many lines of a file at once. Find the range with `grep -n` and read a slice, or ask the `locator` agent a precise question. Big diffs: `git diff --stat`, then slices or the locator.
- **Clean start** (enforced by the `flowy-fresh-guard.py` UserPromptSubmit hook): `/flowy-feature` is blocked in a session with prior conversation, also after `/compact`. Run `/clear` and submit again; there is no override. If you are running anyway (hook missing), stop and tell the user to `/clear`.
- You plan and verify; you never implement, run generation, lint or tests here (`flowy-run` for one narrow check is the exception).
- Every phase updates `state.md` (form: [forms/state.md](forms/state.md)). Before a long-running check, review, or delegation, save the task stage, existing session or artifact references, and a specific `Next`. On resume, reconcile `Next` with `state.json` and the live task artifacts before repeating work. If the current account cannot continue, the user can run `flowy resume <feature>` from the service repo.
- Things others see (tracker subtasks or comments, PR comments) need the user's OK first.
- **Board state** (read by `flowy/tui/board`): besides `state.md`, keep `state.json` current through `~/git/flowy/bin/flowy-state $F ...` (`F=<features>/<feature>`), never by hand. `state.json` is the source of truth ([stages](../../docs/stages.md)); `flowy-state` regenerates the `Phase:` line and the task table of `state.md` on every write, so edit by hand only the free-text sections (`AC → task`, verify checklist, `Next`). Whenever you wait for the user, add a need (`need <id> "<text>" [--task n]`); when answered, `done <id>`.
- Check `cost.md` of the feature after each task; over `budget_usd` × 1.5 → stop and ask. `budget_usd` covers the tasks plus this feature's orchestration (the report shows the orchestrator separately).
- **Two sessions (cost):** planning (Opus) and running (Sonnet) should not share one context. After plan approval, task files and analyze, set `state.md` Next to "run the tasks" and hand over **automatically** (the Short context rule below): tell the user to start `/flowy-feature <feature>` on a Sonnet model (extension point: when `flowy runtime` prints `agterm` a fresh Sonnet session is spawned for them, see `~/git/flowy/docs/runtime.md`). Skip this only when the user asks to continue in the same session.
- **Codex and Agy:** Use the provider's planning model for specs, plan approval, task plans, and analysis. See the [provider defaults](../../docs/config.md#resume-models). After 4b, use the saved checkpoint to start a fresh execution session with `flowy resume <feature>`. If the current planner was started by `flowy resume`, follow the resume skill's handoff instead of asking the user to run a second launcher.
- **Short context** (ADR 0011): end this session at two points and continue in a fresh one from `state.md`: after 4b (before the first task; this is the Two sessions rule above) and after each task is verified and closed. First write to `state.md` everything the next session needs (`Next`, the AC → task map, the per-task checklist), commit the folder, then hand over: by default tell the developer to run `/flowy-feature <feature>` again (or, if they prefer one session, run `/compact` and continue). Extension point, when `flowy runtime` prints `agterm`: write the brief (`<features>/<feature>/.run/resume.md`: "run `/flowy-feature <feature>`; resume from `state.md` `Next`"), then `FLOWY_TASK_DIR=<features>/<feature> ~/git/flowy/bin/flowy-spawn --top --role runner --step orchestrator --profile coordinator --brief <that file>` (role `runner` = `agents.runner` in flowy.yaml, a Sonnet model; when `agents.runner` is unset use `--role coordinator`, never `orchestrator`, which is the Opus planning model), `~/git/flowy/bin/flowy-state $F orchestrator <printed id>`, and end this session.

Cost tracking for this session: right after creating the feature folder run `echo "FLOWY-BIND=<features>/<feature> step=orchestrator"` (exactly that line, real folder name; it prints the absolute path). The cost hook finds it in the transcript and records this session under the feature, counting only usage after that line. The clean-start rule above guarantees a fresh session, so the bind comes early.

## 1. Folder and specs
1. Feature folder: `<features>/<KEY>_<slug>/` (ticket) or `<features>/<short-name>/` (idea). Create `state.md`, then `~/git/flowy/bin/flowy-state $F init --title "<one-line summary>" [--ticket <KEY>]` and `~/git/flowy/bin/flowy-state $F orchestrator` (also on every resume: the session changes).
2. Ticket: find the tracker whose `match` fits the key (`flowy ws trackers`) and read it as its adapter says (`~/git/flowy/trackers/<type>.md`: jira → the `jira-reader` agent, github → `gh issue view`). Idea: use the user's text; ask what is missing (max 4 questions in one AskUserQuestion).
3. Code context: launch independent `locator` calls in parallel in a single turn, one per area in question ("where is X decided, which callers, which tests cover it").
   - Linked workspaces: run `~/git/flowy/bin/flowy-linked list --json` before writing `0_specs.md`. Always process `diagnostics` independently of whether usable links exist (record any unavailable/broken linked workspaces with `~/git/flowy/bin/flowy-linked record <features>/<feature> --kind unresolved --workspace ... --reason ... --message ...` even when 0 usable links exist). When usable links exist, inspect relevant linked repos with `~/git/flowy/bin/flowy-linked grep ... --json` (capturing the full search `sha`), pass `--rev <sha>` to `~/git/flowy/bin/flowy-linked read ... --rev <sha>`, record citations with that same `sha` (`--kind citation --workspace ... --sha <sha> --path ... --lines ... --summary ...`) into `<features>/<feature>/linked-context.json`, and cite them in `## Linked workspace context` of `0_specs.md`.
4. ADRs: `~/git/flowy/bin/flowy-adr list` in the repo (accepted ADRs, no model). Read only the ones whose title touches the change (slices). Decisions on Confluence pages linked from the ticket come from the `jira-reader` brief. Record each that applies as number | title | the rule it imposes.
5. Write `0_specs.md` from [forms/0_specs.md](forms/0_specs.md): numbered acceptance criteria (AC-n, each with what to observe), scope, constraints, ADRs that apply, pointers.

6. Spec lint (every risk level, also before a template match): `~/git/flowy/bin/flowy-spec-lint <features>/<feature>` in the repo (Haiku, `agents.spec_lint`, reads only `0_specs.md`). Exit 1 → for each finding fix the spec or turn it into an open question; ask the open ones in one AskUserQuestion (at most 4; `need spec-lint "answer spec questions"`, `done spec-lint` after). Record every finding with its resolution (`fixed`, `Qn`, or `rejected: <reason>`) in `## Spec lint` of `0_specs.md`; rerun once after larger edits if useful. Exit 0 (`PASS`/`SKIP`) → go on. Exit 2 → note `spec lint failed: <line>` in `state.md` and go on.

## 2. Template or plan
Load the `flowy-templater` skill and run `match <feature-dir>`.
- **MATCH**: (`need params "confirm template parameters"`, `done params` after) confirm the `ask` parameters in one AskUserQuestion (recommended option first), then `apply`. The template's tier and review level are the defaults. Go to 4 (no plan review needed; get a quick OK on the plan as in 3.5).
- **NONE**: plan (3).

## 3. Plan (stop for approval)
1. Write `1_plan.md` from [forms/1_plan.md](forms/1_plan.md). Cite relevant linked-repo evidence (`workspace`, `SHA`, repo-relative path/line range) and unresolved checks from `linked-context.json`, and list any needed cross-repo changes under `## Cross-service follow-ups` (recording them with `~/git/flowy/bin/flowy-linked record <features>/<feature> --kind follow-up ...`, without executing tasks in linked repos). Risk tier → review level:
   | Risk | Typical change | Review |
   |---|---|---|
   | low | additive field, config, logging | fast |
   | medium | behaviour or logic change, new endpoint | standard |
   | high | auth, cross-tenant data, deletes, outbox/sync, money, concurrency | heavy |
2. Tasks: one PR each, testable and reviewable alone, under ~400 changed lines, ideally from the base branch (`git.base`). Mark dependencies; a dependent task stacks on its dependency's branch only when it cannot wait for the merge.
3. Decisions and ADRs: list every design choice in `## Decisions`. A choice needs an ADR when it adds a dependency, framework or infrastructure; changes a data model, API or event contract that other code or services rely on; introduces a cross-cutting pattern (retries, outbox, caching, auth, tenancy); or departs from or supersedes an accepted ADR. Naming, local refactors and anything the plan alone explains do not. For each one write `<features>/<feature>/adr/<NNNN>-<slug>.md` from [forms/adr.md](forms/adr.md) (`Status: Proposed`; `NNNN` from `~/git/flowy/bin/flowy-adr next`, counting up for several) and add it to the task that introduces the decision: a `Files` row `<flowy-adr dir>/<NNNN>-<slug>.md | new` and a step "copy the ADR from the feature folder, set Status: Accepted". The ADR then ships and is reviewed with the code. No ADR folder in the repo (`flowy-adr dir` prints `none in repo`) → ask once whether to create `docs/adr/` or keep the ADR in the feature folder only.
4. Plan review loop (medium/high; low skips it). Rounds and reviewers come from `planning` in flowy.yaml (`~/git/flowy/bin/flowy ws planning`; not set → these defaults):
   | Risk | Max rounds | Reviewers (lens, model) | Analysts (4b) |
   |---|---|---|---|
   | low | 0 | - | 0 (script only) |
   | medium | 2 | 1: technical + caller-trace (sonnet) | 1 |
   | high | 3 | 2: technical + caller-trace (opus); spec alignment + security (sonnet) | 2 |
   - Round 1: the `reviewer` agents in spec mode, in parallel, one lens each, on `0_specs.md`, `1_plan.md`, `linked-context.json` (when present) and the ADR drafts. The caller-trace lens answers: for each function whose result changes, all callers and what they do with it. Each ends with a verdict `APPROVE`, `REVISE` or `REJECT-APPROACH`.
   - Merge the findings (one row per issue, the higher severity wins) into `## Plan review`. Revise the plan for the accepted ones; reject the others with a reason. Record every merged finding in the ledger once its status is known: `~/git/flowy/bin/flowy-findings <features>/<feature> add --stage plan-r<k> --reviewer <agent> --lens <lens> --model <model> --severity <critical|major|minor> --status <accepted|rejected|dropped> --risk <low|medium|high>` (ADR 0007).
   - Commit the folder after each round (`git -C <features> commit -qm "<feature>: plan round <k>"`). Round k ≥ 2 is a delta review: give the reviewers the previous table and `git -C <features> diff HEAD~1 -- <feature>`; they check the resolutions and the changed parts only.
   - Stop when every reviewer says `APPROVE` or no critical/major finding is open; when a finding comes back after it was resolved (no progress); or at the max rounds. Only `REJECT-APPROACH` rewrites `## Approach` from scratch (it counts as a round); everything else is revised in place.
   - Open findings are not blockers: they go to the developer at approval. Set `plan_review:` in the frontmatter.
5. Approval (`~/git/flowy/bin/flowy-state $F init --budget <budget_usd>`, `need approve-plan "approve 1_plan.md"`; on approval `done approve-plan` and `stage decomposition`). `~/git/flowy/bin/flowy doc-review` picks how:
   - `annotate-document <dir>` (webrev cookbook, see `~/git/flowy/docs/runtime.md`; installed in `<dir>`): read `<dir>/SKILL.md` and follow its Launch and Process for `1_plan.md`, then for each ADR draft, with `<dir>` for `${CLAUDE_SKILL_DIR}` (the script is `<dir>/scripts/webrev.py`). Pass `--notes` with the open questions as `question` cards (options, the recommended one first) and the open or rejected review findings as `remark` cards. A clean submit approves; notes → apply them and relaunch with `change` cards until a review comes back clean; a cancel (exit 2) → not approved, ask in chat what to do.
   - `claude`: show a summary (approach, decisions, tasks, open findings, file paths) and ask in one AskUserQuestion: Approve / Request changes (described in chat) / I edited the file (re-read it). Loop until Approve.
   Then set `status: approved` and commit the folder: `git -C <features> add <feature> && git -C <features> commit -qm "<feature>: plan approved"`.
6. `--plan-only` → stop after 5 (and the task files and analyze, below).

## 4. Task files
For each task write `tasks/<n>/0_plan.md` ([forms/task_plan.md](forms/task_plan.md)), under 300 lines. `0_plan.md` must let the implementer work without exploring: exact files, anchors, test names with scenarios and expected values (one row per AC at least), generation steps. Fill pointers from the locator, not from memory. Before execution (on both template and planned paths), ensure any cross-service follow-ups identified during planning are recorded via `~/git/flowy/bin/flowy-linked record <features>/<feature> --kind follow-up --workspace ... --summary ...` (never execute tasks in linked repos).
Register each task: `~/git/flowy/bin/flowy-state $F task <n> stage=todo title="<summary>" branch=<branch> base=<base>`. A templated feature also moves to `stage decomposition` here.
Tracker subtasks: when `github.repo` is resolvable (`~/git/flowy/bin/flowy ws github.repo`), run `~/git/flowy/bin/flowy-issues plan <features>/<feature>` and ask the developer once in AskUserQuestion whether to create the GitHub parent and sub-issues; only after approval run `~/git/flowy/bin/flowy-issues create <features>/<feature> --ok` (for other trackers, only for a ticket, not templated, more than one task, and after the user agrees per the tracker adapter).

## 4b. Analyze (before any task runs)
The task plans are what the implementers follow, so check them before code exists.
1. `~/git/flowy/bin/flowy-analyze <features>/<feature>` in the repo (no model): AC coverage spec → plan → task plans → test rows, the Tasks table against the task folders, dependencies, `Files` rows against the repo. Fix every FAIL in the task files and rerun until PASS. Always, also for templates.
2. Medium/high, not templated, and more than 1 task (a 1-task feature already had plan review on the same scope; keep step 1's `flowy-analyze` script): run `planning.analysts` `reviewer` agents in tasks mode, in parallel, on `1_plan.md` and every `tasks/*/0_plan.md`. Lenses: (a) integration: anchors and callers exist as described, caller-trace across tasks, generation steps, two tasks changing the same file; (b) order and dependencies: stacked branches, a task that cannot be tested alone, migrations and contracts before their users. A single analyst covers both lenses. One round. Fix the task plans for accepted findings and rerun step 1; log the findings in `## Plan review` with round `analyze`, and in the ledger (`flowy-findings add ... --stage analyze`, as in step 3.4).
3. A finding that changes the approach, the tasks or a decision goes back to 3.5 for approval; everything else does not.
4. Hand over: fill `## AC → task` and the verify checklist in `state.md` from `0_specs.md` and the task plans, set `Next: run task 1`, and continue in a fresh session (Short context).

## 5. Run the tasks (one at a time, in dependency order)
Core path: fill `coordinator.md` with `scripts/fill.sh` (`ORCH=headless`), run `~/git/flowy/bin/flowy-state $F stage in-progress`, and launch the headless coordinator in a single background Bash call (never a polling loop; see `~/git/flowy/docs/runtime.md`):
```sh
F=<features>/<feature>; T=$F/tasks/<n>; mkdir -p $T/.run
~/.claude/skills/flowy-task/scripts/fill.sh ~/.claude/skills/flowy-task/coordinator.md $T/.run/coordinator.md \
  TASK_DIR=$T FEATURE_DIR=$F N=<n> BRANCH=<branch> BASE=<base> REVIEW=<level> ORCH=headless
~/git/flowy/bin/flowy-state $F stage in-progress
FLOWY_TASK_DIR=$T ~/git/flowy/bin/flowy-spawn --headless --name "<feature>#<n>" --role coordinator --step task-coordinator --profile coordinator --brief $T/.run/coordinator.md
```
When the background Bash call ends, read `$T/.run/status` (`DONE|FAILED|BLOCKED pr=<url or ->`) or `$T/.run/questions.md` (`QUESTION` or `ESCALATE`, per the table below). On `$T/.run/questions.md` (or a red CI check during `DONE` verification), answer from specs/plan or ask the user (`need`/`done`), then resume in a background Bash call:
```sh
FLOWY_TASK_DIR=$T ~/git/flowy/bin/flowy-spawn --headless --resume $(cat $T/.run/coordinator.session) --name "<feature>#<n>" --role coordinator --step task-coordinator --profile coordinator --prompt "<answer>"
```
Extension point (when `flowy runtime` prints `agterm`): use `flowy-spawn --top`, `flowy-msg` wait, and `CLOSE` instead (see `~/git/flowy/docs/runtime.md`):
```sh
F=<features>/<feature>; T=$F/tasks/<n>; export FLOWY_TASK_DIR=$T; mkdir -p $T/.run
~/.claude/skills/flowy-task/scripts/fill.sh ~/.claude/skills/flowy-task/coordinator.md $T/.run/coordinator.md \
  TASK_DIR=$T FEATURE_DIR=$F N=<n> BRANCH=<branch> BASE=<base> REVIEW=<level> ORCH="$AGTERM_SESSION_ID:$AGTERM_PANE_ID"
C=$(~/git/flowy/bin/flowy-spawn --top --name "<feature>#<n>" --role coordinator --step task-coordinator --profile coordinator --brief $T/.run/coordinator.md)
~/git/flowy/bin/flowy-state $F stage in-progress; ~/git/flowy/bin/flowy-state $F task <n> session=$C
```
Wait: `~/git/flowy/bin/flowy-msg read` (Bash timeout 285000; it waits 270 s so the prompt cache stays warm), loop while it exits 124 (after 3 consecutive timeouts check that the coordinator session is still alive via `flowy-state`; stop after 15 consecutive timeouts ≈ 70 min and alert the user so a dead companion never loops forever). It skips `PROGRESS` messages (they would wake you for nothing; the coordinator writes the stage to `state.json`), so you only wake for the rows below. Reply with `~/git/flowy/bin/flowy-msg send <address> "<text>"`. Messages:
| From coordinator | You do |
|---|---|
| `QUESTION <n> <k>: <text>` | answer from specs/plan; product or scope questions go to the user (`need q-<n>-<k> "<text>" --task <n>`, `done` after). Reply `ANSWER <n> <k>: <text>` to its address |
| `ESCALATE <n>: <what>` | a design problem: decide (update 0_plan.md) or ask the user, then reply |
| `TASK-RESULT <n> DONE\|FAILED\|BLOCKED pr=<url>` | verify (below) |

Verify a DONE: read `result.md`; `git diff --stat <base>...<branch>` matches the plan's files; `gh pr checks <pr> --watch --interval 30` (in one Bash call rather than polling; a red check → resume with `--resume` on the core path or send `ANSWER <n> ci: <failing step + error>` via `flowy-msg`); every AC of the task has a named test in result.md. Extension point (`flowy runtime` = `agterm`): send `CLOSE <n>` via `flowy-msg send` and close the coordinator with `agtermctl session close --target $C` (see `docs/runtime.md`).
Then hand over to a fresh orchestrator session (Short context, above) with `Next` = the next task, or step 6 after the last one.
FAILED/BLOCKED (or headless exit without `$T/.run/status` or `$T/.run/questions.md` — check `$T/.run/coordinator.log`): leave the session open under `agterm` (see `docs/runtime.md`), `need task-<n> "<FAILED|BLOCKED>: <what is needed>" --task <n>`, tell the user what is needed.

## 6. Report
`python3 -I ~/git/flowy/bin/flowy-cost.py render <features>/<feature>`. Report per task: draft PR link, validation (rounds, fixes), review outcome, deviations, cost; then the feature total vs budget. Run `~/git/flowy/bin/flowy-state <features>/<feature> sync` (reconcile PRs and stages), then `~/git/flowy/bin/flowy-state <features>/<feature> phase waiting-review`; set `Next` to "review the PRs; then /flowy-pr-fixer <pr>". In the report, also suggest per PR: optionally type `/steward` in that task's coordinator session (only the user can start it) with "fix CI failures and merge conflicts only; leave review comments for /flowy-pr-fixer". Commit the folder (`git -C <features> add <feature> && git -C <features> commit -qm "<feature>: <state>"`); the other skills commit the same way when they finish.
Run `~/git/flowy/bin/flowy-templates offer <features>/<feature>` (no model). `SAVE <n>` → offer `flowy-templater save` for that task; `UPDATE-CANDIDATE <template>: <reason>` → offer `flowy-templater save --update <template>` only when the reason is a parameter the template could take, otherwise ignore it; `NONE` → nothing. Always ask the developer before saving.
