<p align="center">
  <img src="docs/assets/social-preview.png" alt="flowy — Multi-agent engineering workflow" width="100%" />
</p>

# flowy: multi-agent engineering workflow

flowy takes a change from a ticket (or a short idea) to reviewed, validated draft PRs. After the PRs are open, it handles review comments and tests the change on local or dev.

It is made of Claude Code skills, agents, small scripts and hooks. One strong model (default Opus) plans and checks the work; cheaper sessions (default Sonnet, optionally Codex or the OpenAI API) write and review the code. Plain scripts run generation, lint and tests at no model cost. With agterm, each session runs in its own agterm pane ("companion"), and the sessions talk to each other with `agtermctl msg`. Without agterm, flowy runs the same steps with the subagents of the Claude Code harness (see [Optional tools](#optional-tools-agterm-and-revmux) and [docs/runtime.md](docs/runtime.md)). Coordinator tasks also get a status companion in agterm: a task page with journal, logs and progress ([docs/runtime.md](docs/runtime.md#coordinator-engine)).

## Install

Requirements: Claude Code, `git`, `gh` (logged in), `yq` (mikefarah), `jq`, Python 3.11+.
Optional: [agterm](cookbook/agterm/README.md) (macOS; companion panes), [revmux](cookbook/revmux/README.md) (multi-agent review), [webrev / annotate-document](cookbook/webrev/README.md) (plan review in a page, with agterm); see [docs/runtime.md](docs/runtime.md), Codex CLI, `OPENAI_API_KEY`, the Atlassian MCP server for Jira.

annotate-document is an agterm cookbook recipe. Copy its three parts together (the script finds `assets/` next to itself). flowy reads `SKILL.md` from that folder and runs `scripts/webrev.py`; it also finds the recipe in `~/.claude/skills/webrev`, where the recipe's own Setup puts it, or in `FLOWY_ANNOTATE=<dir>`:

```sh
mkdir -p ~/.claude/skills/annotate-document
cp -R ~/git/agterm/cookbook/annotate-document/{SKILL.md,scripts,assets} ~/.claude/skills/annotate-document/
```

```sh
git clone <this repo> ~/git/flowy
~/git/flowy/install          # links skills and agents into ~/.claude, adds hooks to ~/.claude/settings.json (asks first, keeps a backup); if zsh is installed it also offers to add completion to ~/.zshrc (default no; `--zsh-completion` says yes)
export PATH="$HOME/git/flowy/bin:$PATH"   # optional, for the `flowy` command

cd ~/code/my-service
flowy workspace add          # asks: name, GitHub repo, trackers, branches, commands, AI models, account order
flowy workspace update <name> # edit workspace settings, with current values as defaults
flowy doctor                 # checks tools, agent accounts, hooks and workspaces
flowy version                # the installed version (VERSION); history in CHANGELOG.md
flowy upgrade-notes          # the `### Upgrade` steps of CHANGELOG.md between two versions, oldest first (`--from`, `--to`)
```

Or let Claude do it: run `/flowy` in the service repo; it previews the detected config, asks the rest and runs the same commands.

`flowy init` links skills for Claude Code, Codex, and Agy and lets you choose global primaries and backups. Any workspace can replace the whole global order with its own selection. Use `flowy doctor` to recheck the effective selections. [Agent account setup](docs/config.md#agent-accounts)

If an agent runs out of quota, pause its session and run `flowy resume <feature>` from the service repo. Flowy saves a handoff, checks the configured accounts in order, and starts a fresh session with the first ready account using the workspace's configured `agents` models (`planner` for planning, `orchestrator`/`coordinator` for execution, or provider defaults). Tab completion offers active features from the current workspace. [Resume details](docs/config.md#resume-a-feature)

Run `flowy resume --list-agents` to see account names. Use `--agent=codex` for the whole flow or `--agent=codex_1` for the first Codex backup. To choose a separate account for planning (the `planner` role), add `--planner-agent=<selector>` (`--orchestrator-agent` is the old name). Flowy saves both choices for the next resume. [Agent selection order](docs/config.md#choosing-the-agent)

`flowy workspace add` detects the GitHub repo, the base branch and the stack (Go, Flutter, Node, Python, Rust; first-level folders for a monorepo) and writes `workspaces/<name>/flowy.yaml` as a new git repo. Every question has a flag (`flowy workspace add --help`), and `--print` shows the config without writing it. All keys are described in [docs/config.md](docs/config.md).

Then start a feature in the service repo: `/flowy-feature PROJ-123` (or a GitHub issue number, or `"idea text" --name foo`), and watch it with `flowy board`.

### Optional tools: agterm and revmux

By default, flowy detects the runtime and review engine automatically. Run `flowy doctor` to see which tools are active. Companion sessions work without the optional [agterm status hooks and skill](#agterm-status-hooks-and-skill).

| | Installed | Not installed (fallback) |
|---|---|---|
| **agterm** (`agtermctl` on PATH, session inside agterm) | every role in its own pane; messages via `bin/flowy-msg` (`agtermctl msg`); the board can jump to sessions | **harness mode:** the orchestrator starts a separate headless Claude Code coordinator, which delegates to subagents and runs checks with `flowy-run`. The orchestrator handles approvals through AskUserQuestion |
| **annotate-document** (agterm cookbook recipe [annotate-document](https://github.com/umputun/agterm/tree/master/cookbook/annotate-document), installed in `~/.claude/skills/annotate-document`; needs agterm) | the plan and ADR drafts open as a page: notes on any line, the orchestrator's open questions and review findings as cards; a clean submit approves | AskUserQuestion: approve / request changes / I edited the file |
| **revmux** (`revmux` on PATH) | `bin/flowy-review run` does the review: the flowy level maps to a revmux profile (fast → `focused` with `--no-verify`, standard → `comprehensive`, heavy → `expert`, follow-up fix rounds → `final`) | builtin review: independent reviewers, one verifier and the burden-of-proof steps |

```sh
flowy runtime                     # agterm | harness
~/git/flowy/bin/flowy-review engine   # revmux | builtin
```

Force either one in `flowy.yaml` (`runtime: auto | agterm | harness`, `review.engine: auto | revmux | builtin`) or for one shell with `FLOWY_RUNTIME=harness`. The step-by-step mapping is in [docs/runtime.md](docs/runtime.md). Setup per tool: [cookbook/agterm](cookbook/agterm/README.md), [cookbook/revmux](cookbook/revmux/README.md), [cookbook/webrev](cookbook/webrev/README.md).

#### agterm status hooks and skill

Run these commands from an agterm session on macOS. Regular `flowy init` skips this optional setup.

```sh
flowy init --agterm          # preview missing hooks, plugins and skill links
flowy init --agterm --yes    # install the missing components
flowy doctor                 # check the session, pane, socket and registrations
```

Restart affected agent clients after installation. The installer uses the adapters in `/Applications/agterm.app` for Claude Code, Codex and Agy. It also detects OpenCode and selects its v1 or v2 status plugin. For backup accounts and workspace-specific profiles, see the [agterm cookbook](cookbook/agterm/README.md#optional-status-hooks-and-skill).

A blinking **active** indicator means work is underway. A steady **active** indicator during `flowy-msg read` means the agent is waiting for a peer. **Blocked** signals that a question, permission request or problem needs attention. **Completed** marks a finished turn or a coordinator’s done report. Check the board for the task’s recorded stage.

Status updates run outside the model. Agents can load the short `flowy-agterm` skill on demand without adding the full agterm manual to every request.

## Versions and upgrading

flowy is versioned with SemVer ([ADR 0012](docs/adr/0012-semver-releases-with-upgrade-steps.md)). The `VERSION` file is the source of truth and a release is the git tag `vX.Y.Z`. Before 1.0.0 a minor bump may be breaking; a patch never needs a step. Every release has a section in `CHANGELOG.md` with an `### Upgrade` list (the single item `none` when nothing is needed).

- `flowy version` prints the installed version (with `+<sha>` when the checkout is not on the release tag).
- `flowy upgrade-notes [--from A] [--to B]` prints the Upgrade steps of the releases after A up to B, oldest first. Default: from the acknowledged version to the installed one.
- `flowy doctor` compares the installed version with the one it acknowledged last time (`~/.config/flowy/state.json`, key `acked`). After an upgrade it prints `note upgraded A -> B` and the pending steps, and records B only when all checks pass, so the steps repeat until doctor is green. The first run prints no steps and just records the version.

**Update notice.** On each eligible interactive run, `flowy board`, `doctor`, `list`, `init`, `workspace add` and `workspace update` print `flowy: X is available (installed Y); run git -C <root> pull, then flowy doctor` to stderr when the cache contains a newer release tag. The cache is in `~/.config/flowy/state.json`. A detached background process runs `git ls-remote --tags origin` on the first check and again after 24 hours. An attempt that has yet to succeed can retry after an hour. The check runs only when stdin and stderr are terminals and `CI` is empty or unset. The board notice may be hidden by its full-screen terminal display. Other commands, including `ws`, `runtime`, `report` and unrecognized workspace subcommands, skip the check. Turn it off with `FLOWY_NO_UPDATE_CHECK=1` or `{"update_check": false}` in `~/.config/flowy/config.json`.

Releasing (maintainers): bump `VERSION`, add its `CHANGELOG.md` section, commit on `main`, then run `bin/flowy-release` (it checks the tree and creates the annotated tag `vX.Y.Z` with the section as its message). `--dry-run` only runs the checks; `--push` also pushes the tag to `origin`, and rerunning it after a failed push pushes the existing tag. `--push` needs non-interactive access to `origin` (credential helper or ssh-agent), because the tag check on `origin` cannot prompt. Every mode refuses unless HEAD is the tip of `origin/main` and its CI is green (no pending or failed check run, and a successful `ci` run); wait for CI on the pushed commit first. `--push` then creates the GitHub Release through the shared `gh` runner (the workspace `github.token_cmd` where set, otherwise the maintainer's authenticated `gh`); rerunning it while HEAD is still the tag commit only adds a missing Release. See [docs/releasing.md](docs/releasing.md) for the full release checklist.

After `git pull`, run `flowy doctor` and do the listed steps.

## Layout and workspaces

```
~/git/flowy/                 engine (this repo)
  bin/        flowy (CLI), flowy-state, flowy-spawn, flowy-run, flowy-cost.py, ...
  skills/     flowy-feature, flowy-task, flowy-validate, flowy-pr-fixer, flowy-templater
  agents/     implementer, fixer, pr-fixer, plan-reviewer, code-reviewer, verifier, locator, jira-reader, ...
  tui/        the board
  docs/adr/   flowy's own architecture decisions
  trackers/   tracker adapters: jira, github, none
  adapters/   agent providers: claude, codex, openai
  completions/ zsh completion (_flowy, _flowy-state)
  install     links skills/ and agents/ into ~/.claude
  workspaces/ gitignored here; each workspace is its own git repo
    my-service/
      flowy.yaml   repo, GitHub repo, trackers, git rules, commands, models
      skills/      optional service-specific skills
      features/    feature and task folders
      trust/       withheld PR comments and audit logs per feature (ignored by git)
      templates/   implementation templates (flowy-templater)
      scripts/     service-specific scripts (test-user)
      sessions/    session logs
      .env.*       secrets (gitignored)
```

A skill finds its workspace with `~/git/flowy/bin/flowy ws`, run in the service repo (worktrees too): it matches the repo against `repo:` in each `workspaces/*/flowy.yaml` and prints `FLOWY_WS`, `FLOWY_WS_DIR`, `FLOWY_FEATURES` and `FLOWY_REPO`. `flowy ws <key>` prints one value (`flowy ws github.repo`); `FLOWY_WS=<name>` picks a workspace outside a repo. `flowy list` lists the workspaces.

Workspaces hold service data (tickets, plans, dev URLs), so they never go into this repo: the engine can be shared on its own.


A worked example is in [flow.mmd](flow.mmd), a Mermaid sequence diagram of one ticket going through every step.

## Goals

- **Cut cost.** The strong model only plans and checks. Cheaper models do the coding and reviewing, and scripts run the checks. Every session's tokens are written to `cost.md`.
- **Keep quality.** Each acceptance criterion (`AC-n`) is traced through the plan, the tests and the review. Tests are written first. Review uses two models, and findings are settled by evidence.
- **Keep the developer in control.** The developer approves the plan and PR replies. The flow never merges, force-pushes or marks a PR ready.

## Overview

```mermaid
flowchart LR
    J[ticket / idea] --> F[flowy-feature<br/>orchestrator]
    F --> T{flowy-templater<br/>match}
    T -- MATCH --> A[apply template]
    T -- NONE --> P[plan + review<br/>+ approval]
    A --> TK[tasks/n<br/>0_plan]
    P --> TK
    TK --> C[flowy-task<br/>coordinator]
    C --> V[flowy-validate<br/>script runners + fixer]
    V --> R[review<br/>code reviewer + second reviewer]
    R --> PR[draft PR]
    PR --> PF[flowy-pr-fixer]
    PF --> V
    PR -. reusable .-> S[flowy-templater save]
```

## Components

### Skills

| Skill | Runs as | What it does |
|---|---|---|
| `flowy-feature` | main session (orchestrator) | Orchestrator. Writes the specs, matches a template or writes a plan, splits the work into tasks, starts one coordinator per task, checks each result, reports. Can resume from `state.md`. |
| `flowy-templater` | inside flowy-feature | `match`, `apply`, `save` and `list` for implementation templates The templates live in the workspace's `templates/`; each `save` is a commit there. |
| `flowy-task` | role `coordinator`, top-level session | Coordinator for one task: branch, test-first implementation, validation, review, draft PR. It never writes code itself. |
| `flowy-validate` | coordinator / pr-fixer | Generation, lint, unit and integration tests in script runners, with one fixer (role `fixer`, `escalation` when stuck). |
| `flowy-pr-fixer` | main session | Collects open review threads, a fixer fixes code or drafts replies, the change is validated and pushed, and replies are posted after approval. |
| [`flowy-agterm`](cookbook/agterm/flowy-agterm/SKILL.md) | optional, inside agterm | Guides agents through companion sessions, messaging and status updates. |
| `flowy` | main session | Setup and help: install, add a workspace, change models or trackers. |

A workspace can bring its own skills in `workspaces/<name>/skills/` (linked by `flowy init`), for steps that need knowledge of the service (its API, DB or deploy target).

### Agents (`~/.claude/agents/`)

| Agent | Model | Used for |
|---|---|---|
| `jira-reader` | cheap | Reads the ticket, comments, links and Confluence pages, and returns a brief. |
| `locator` | Haiku | Answers precise "where is X / who calls Y" questions with `file:line` ranges, so the orchestrator never reads large files. |
| `plan-reviewer` | Sonnet / Opus | Spec mode for the plan review, tasks mode for the analysts. |
| `code-reviewer` | Sonnet / Opus | Code mode for the diff review. |
| `verifier` | Sonnet | Verify mode: checks the merged critical/major findings against the code; writes only its output file. |
| `security-reviewer` | Opus | Heavy reviews that touch auth, SQL or API code. |
| `implementer`, `template-implementer` | Sonnet | Writing tests and code. |
| `fixer`, `pr-fixer` | Sonnet | Fix rounds: validation failures and review findings, PR feedback. |

### Scripts (`~/git/flowy/bin/`)

| Script | Purpose |
|---|---|
| `flowy-spawn` | Starts a tagged companion: an agent session for a role (`--role`, provider and model from `agents:` in flowy.yaml, launched by `adapters/agents/<provider>`) or `--exec` for a plain script. `--top` starts a top-level session. Prints the session id; the address is `<id>:left`. Logs every session to `<task>/.run/sessions.jsonl` and sets `FLOWY_SPAWN` so its cost snapshot can be matched. |
| `flowy-run` | Runs one check from `commands:` in flowy.yaml (`lint`, `unit`, `integration`, or a `generate` step). Prints one PASS line, or FAIL plus at most 60 lines. The full log goes to `<task>/validate/logs/`. |
| `flowy-msg` | `send` / `read` between sessions; works only when `flowy runtime` is `agterm` (exit 3 otherwise). `read` waits 270 s so a waiting model session keeps its prompt cache. |
| `flowy-status` | Updates the calling agterm session and pane. Accepts `active`, `waiting`, `blocked`, `completed` or `idle`. |
| `flowy-analyze` | Checks the plan and task files before any task runs (AC coverage, tasks, dependencies, files, one test per test row). No model. |
| `flowy-commit-msg` | Renders the commit subject from `git.commit` in flowy.yaml (`{type} {scope} {ticket} {summary}`; empty scope or ticket is dropped). Used by the coordinator and the PR fixer. No model. |
| `flowy-adr` | `dir`, `list [--all]`, `next`: the repo's ADR folder, its accepted ADRs and the next number. No model. |
| `flowy-templates` | `miss` records a template near miss in `<ws>/templates/.misses.jsonl`, `list` shows uses, average cost and near misses per template, `offer <feature>` says at the report whether to `save` or `save --update` a template. No model. |
| `flowy-runner` | Script runner with no model. Waits for `START` / `RERUN [pkgs]` / `DONE` from the fixer and sends back the `flowy-run` output. |
| `flowy-cost.py` | `record` is the Stop/SessionEnd hook that snapshots token usage per session. `render` builds `cost.md` for a task or a feature: API-equivalent dollars with tokens, sessions spawned but without a snapshot as `untracked (<provider>)`, models without a price in `pricing.json` as `unpriced` (never $0), and a by-stage findings table. The total says when it is a lower bound. `explain <feature-dir>` is read-only and shows per session the cost split (input, cache read, cache write, output), subagents by type, and the orchestrator and task totals. |
| `flowy-read-guard.py` | PreToolUse hook: in a workspace repo, sessions on `read_guard.models` (default opus and sonnet) read at most `read_guard.max_lines` lines at once. Image files are not counted. |
| `flowy-fresh-guard.py` | UserPromptSubmit hook: blocks `/flowy-feature` in a session with prior chat (also after `/compact`); run `/clear` first. |
| `flowy-stop-guard.py` | Stop hook: blocks ending the turn while the bound feature has an open polled need and no `flowy-state <dir> wait` process runs; tells the session to start `wait --any --timeout 0` in the background. Needed for waits without a time limit; `flowy init` installs it. |
| `flowy-findings` | `add` appends a finding (stage, reviewer, lens, severity, status) to `<feature>/findings.jsonl`; `report` (or `flowy report --since 30d`) aggregates per stage and lens across features and flags drop candidates. `cost.md` gets a by-stage table from it. |
| `flowy-judge` | Cheap yes/no or pick-one check (TypeSafe Jev or Claude Haiku); exit 0/1/2 for yes/no/unsure. See docs/config.md. |
| `flowy-spec-lint` | Haiku check of a feature's `0_specs.md` before planning (vague, missing, conflicting ACs; at most 10). Writes `spec-lint.json`; exit 0/1/2 for none/findings/error. See docs/config.md. |
| `flowy-visual` | `compare <reference> <actual> --out <dir> [--name] [--max] [--metric tiles|pixels]` writes `side-by-side.png` and `diff.png` and prints `<screen> diff=<score>` (the share of content tiles of 32 px that differ after a shift of up to 4 px; `--metric pixels` gives the share of pixels that differ by more than 16); exit 0/1/2. `capture-html <file>` / `capture-url <url>` with `--select <css> --size WxH [--scale 2] [--before <js>] --out <png>` capture one element with headless Chromium (fonts loaded, animations off); exit 2 for a missing file, selector, unreachable URL or one-colour capture, each within 30 s. `run <screen>|all [--out dir] [--json]` captures the reference and the app of the configured `design` screens, compares them and prints one line per screen; exit 0/1/2, one failing screen does not stop `all`. `setup` makes the venv `~/.local/share/flowy/visual-venv` (or under `XDG_DATA_HOME`) with Pillow, Playwright and Chromium. No model. |
| `flowy-review` | Runs the code review: `revmux` when installed, else the builtin engine (`engine` prints which). |
| `flowy-state` | Writes `state.json`, the machine-readable state the board reads (locked, atomic). Includes `sync` and `stall-branch <branch>` (used by the hooks). |
| `flowy-state-hook.py` | PostToolUse (Bash `git push` / `flowy gh pr create` / legacy `gh pr create`) and SessionEnd hook: keeps the board state in step with the session through `flowy-state`. Best effort, no model, always exits 0. |
| `flowy-task-step` | `branch`, `commit`, `ship`, `state`, `red`: the coordinator's mechanical steps (task branch, commit, push + draft PR, stage, the RED verdict). `commit` commits only the plan's Files paths. Progress goes through `flowy-state`; a failure sets `blocked` with the error as the note, except a commit block and `red`, which write no state. No model. |
| `flowy`, `flowy-setup.py` | `ws` (workspace of the current repo), `list`, `board`, `init`, `init --agterm`, `workspace add`, `workspace update <name>`, `doctor`, `runtime`, `doc-review`, `away` (see [Away mode](#away-mode)), `lead` (plan, confirm and show a milestone run, see [docs/leader.md](docs/leader.md)), `report [--since 30d]` (findings per stage and lens across the workspace). |
| `flowy resume`, `flowy features` | Resume a saved feature on an available account and list active features in the current workspace. |
| `flowy-pr-comments`, `flowy-pr-post` | Collect unresolved PR feedback of the PR owner and `review.trusted_authors`, skipping items already handled; the rest is withheld (`--show` prints it on your terminal). Post only the replies marked approved, and never resolve threads. |

### Hooks (`~/.claude/settings.json`)

- **PreToolUse (Read)** runs `flowy-read-guard.py` to enforce the 300-line rule.
- **UserPromptSubmit** runs `flowy-fresh-guard.py`: blocks `/flowy-feature` in a session with prior chat.
- **Stop** also runs `flowy-stop-guard.py`: blocks the end of a turn while the bound feature has an open polled need and no waiter runs (once per turn, `stop_hook_active` allows).
- **Stop / SessionEnd** run `flowy-cost.py record`. A session is linked to a task by the `FLOWY_TASK_DIR` and `FLOWY_STEP` env vars that `flowy-spawn` sets. The orchestrator links itself by echoing `FLOWY-BIND=<features>/<feature> step=<phase>` (`specs|plan|decompose|orchestrator`, one line per phase; the cost is split per phase). It counts from its first request when it was started for that one feature and asked nothing else before the line; otherwise it counts from the line on and `cost.md` shows the rest as `Left out`.
- **PostToolUse (Bash, async)** runs `flowy-state-hook.py`: after `git push`, `flowy gh pr create` (installed path or bare) or the legacy `gh pr create` on a task branch it runs `flowy-state <feature> sync`. Sync only reconciles PRs already recorded on the task (`flowy-task-step ship` records the number); it does not discover a PR created by hand. **SessionEnd** also runs it: the task on that branch goes to `stalled` through `stall-branch` (only `implementation` and `ai-review`, only the same agterm session). `FLOWY_STATE_HOOK=off` disables it (set for helper `claude -p` calls).

## Steps in detail

### 1. Specs (`flowy-feature`, orchestrator)
1. Creates the feature folder `$FLOWY_FEATURES/<KEY>_<slug>/` and `state.md` (see [Files per feature](#files-per-feature)).
2. `jira-reader` summarises the ticket. For an idea, it asks at most 4 questions.
3. Asks `locator` once per code area that matters.
4. `bin/flowy-adr list` lists the repo's accepted ADRs (no model); the ones that apply, plus decisions on Confluence pages linked from the ticket, go into the specs.
5. Writes `0_specs.md` with numbered acceptance criteria `AC-n` (each says what to observe), scope, constraints, ADRs that apply and code pointers.
6. `bin/flowy-spec-lint` (Haiku, `agents.spec_lint`) checks the ACs for vague, missing and conflicting cases (at most 10 findings, at every risk level). The orchestrator fixes the spec or asks at most 4 questions, and logs the resolutions in `## Spec lint`.

### 2. Template or plan
- `flowy-templater match` compares the specs with each template's `when` / `not_when`. It matches only when the change is purely that kind of change.
- **MATCH:** the developer confirms the template's parameters, then `apply` writes `1_plan.md` and `tasks/1/*`. The tier, review level and budget come from the template.
- **NONE:** the orchestrator writes `1_plan.md` and picks a risk tier:

| Risk | Typical change | Review |
|---|---|---|
| low | additive field, config, logging | fast |
| medium | behaviour change, new endpoint | standard |
| high | auth, cross-tenant data, deletes, outbox/sync, money, concurrency | heavy |

The plan lists its **decisions**. One that adds a dependency, changes a data model or contract others rely on, introduces a cross-cutting pattern, or departs from an accepted ADR gets an ADR draft (`adr/<NNNN>-<slug>.md` in the feature folder, numbered by `flowy-adr next`). The task that introduces the decision copies it into the repo's ADR folder, so the ADR ships and is reviewed with the code.

The plan also names the **consumers** of what changes, the **invariants** of shared state, and its **complexity**. Each section can be `none: <reason>`. A raised complexity flag names the cheapest cut that keeps the goal, is shown at approval, and is logged in automation runs.

**Plan review loop** (medium and high risk): reviewers in spec mode run in parallel, one lens each, and end with `APPROVE`, `REVISE` or `REJECT-APPROACH`. The plan is revised in place and reviewed again, from round 2 as a delta review (previous findings + the plan diff). It stops when no critical/major finding is open, when a resolved finding comes back (no progress), or at the max rounds. Only `REJECT-APPROACH` rewrites the approach. Open findings go to the developer with the plan.

| Risk | Max rounds | Plan reviewers (lenses) | Task-plan analysts |
|---|---|---|---|
| low | 0 | - | script only |
| medium | 2 | 1: technical + caller-trace | 1 |
| high | 3 | 2: technical + caller-trace; spec alignment + security | 2 |

Change it per workspace with `planning:` in flowy.yaml. The caller-trace question: for each function whose result changes, every caller and what it does with the result.

**Approval:** with annotate-document the plan and the ADR drafts open as pages (see [Optional tools](#optional-tools-agterm-and-revmux)); otherwise AskUserQuestion. `--plan-only` stops after the task files and analyze.

### 3. Task files
Each task gets one independently reviewable PR, usually under 400 changed lines. On GitHub, Flowy reuses or creates a parent issue and creates task issues automatically. With 3 or more tasks, independent tasks branch from `epic/<feature>`; with fewer they branch from `git.base`. A stacked task can branch from its dependency. Each task gets `tasks/<n>/0_plan.md`: exact files, anchors, a "Tests first" table (names, scenarios, expected values) and generation steps. The implementer can work from it without exploring the code.

**Analyze** (before any task runs): `bin/flowy-analyze` checks AC coverage from the specs to the plan, the task plans and their test rows (each row names one test), the task list against the task folders, dependencies (no cycles), and that `changed` files exist in the repo. For tasks not merged, released or closed, the Files table must have rows, each one literal file path (no globs, directories or multiple paths). It is a script with no model and always runs. For medium and high risk multi-task features, analyst `plan-reviewer` agents in tasks mode then check the task plans against the code: anchors and callers, two tasks changing the same file, order of migrations and contracts (1-task features skip the LLM analyst since plan review already covered the scope). A finding that changes the approach goes back to approval.

### 4. Task run (`flowy-task`, coordinator)
`flowy-feature` fills `coordinator.md` for each ready task. In agterm, it starts coordinators with `flowy-spawn --top`, each in its own worktree. Set `planning.max_parallel_tasks` in `flowy.yaml` to limit concurrent coordinators (default 2). Harness mode runs one coordinator at a time with `flowy-spawn --headless`. You can also [start or continue a task from the board](#starting-and-continuing-tasks).

**Orchestrator handoff.** The orchestrator records the next step, acceptance criteria and verification checklist in `state.md`. With 3 or more tasks it also hands off once after plan approval, so the task plans are written in a short context. It waits for all running coordinators before handing off to a fresh session. In agterm it starts that session itself. In harness mode it prompts you to run `/flowy-feature <feature>` again or continue after `/compact`. See [task worktrees](docs/runtime.md#task-worktrees) and [ADR 0011](docs/adr/0011-short-orchestrator-context.md) and [ADR 0042](docs/adr/0042-hand-over-after-plan-approval.md).

**Task runner.** `engine` in `flowy.yaml` chooses who runs a task: `coordinator` (the default; see [docs/coordinator.md](docs/coordinator.md)) or `model`. `flowy ws engine` prints the effective value. `engine: tick` and `planning.runner: tick` are read as `coordinator` with a warning; `flowy workspace update <name>` rewrites them (upgrade steps in [CHANGELOG.md](CHANGELOG.md)).

| | `coordinator` (default) | `model` |
|---|---|---|
| Who runs a task | one coordinator process per feature (`flowy coordinate <feature>`) advances the stored flows with no coordinator session; the orchestrator handles only the final row and the stops | a coordinator session (a top-level agterm session, or a headless `claude -p` in harness mode) that drives the phases below |
| Start | `flowy-state <F> stage in-progress`: the queue starts every task whose dependencies are merged, up to `planning.max_parallel_tasks` (default 2); a `start-task` request starts one by hand | the orchestrator launches the coordinator |
| Messages | none: the board and `flowy-state <F> wait --any` carry questions and answers | `flowy-msg` (agterm) or `.run` files (harness) |
| After a merge | the coordinator starts the next task | the orchestrator starts the next task |
| PR feedback | `flowy-pr-fixer` requests a round with `flowy-state <F> request start-task` and `pr_round` | `flowy-pr-fixer` runs a fixer |

A feature keeps the engine it started with; `flowy-state <F> engine coordinator` moves an idle old one. The phases below are the `model` path; the `coordinator` flow runs the same steps as scripted actions.

The coordinator works through these phases:

1. **Branch** from `origin/<base>`.
2. **Implementer** companion (role `implementer`).
3. **RED:** `WRITE-TESTS`. The coordinator checks the tests against the plan's table, then runs `flowy-task-step red`, which runs `commands.unit.json` (or `integration.json`) and judges the plan's new tests: `RED-OK`, `RED-INVALID <reason>` (sent back as `FIX-TESTS`) or `RED-UNJUDGED` (no `json` command or unreadable output: the coordinator falls back to `flowy-run unit` and `flowy-judge`). RED counts only if the code compiles and every new or changed test fails on an assertion and every `keep` row passes; stubs return errors, never panic. It then commits `test(...): failing tests` with `flowy-task-step commit`, which commits only the plan's Files paths.
4. **GREEN:** `IMPLEMENT`. The implementer may change a test's expectations only after `TEST-CHANGE?` is approved.
5. **Validate:** `flowy-validate --scope full`, then `flowy-task-step commit`, which commits only the plan's Files paths.
6. **Review** at the plan's level (below). Fixes go through a fixer round and are committed as `review fixes`.
7. **Ship.** For GitHub features, `flowy-task-step ship` requires an open task issue. It pushes and opens the draft PR under the [workspace’s GitHub account](docs/config.md#github-credentials), linking the task and parent issues. The coordinator writes `result.md`, renders the cost report and runs `flowy-task-step report done`.

The coordinator reports with `flowy-task-step report` (`done`, `failed`, `blocked`, `question`, `escalate`), which records a task event ([docs/runtime.md](docs/runtime.md#events)); the orchestrator reads `flowy-state events` and answers a question with `ANSWER`. The orchestrator checks the result against `git diff --stat`, CI (`flowy gh pr checks`) and an AC→test mapping, then sends `CLOSE`.

### 5. Validation (`flowy-validate`)
- Works out the generate steps from the diff: `api/*.yaml` → `openapi`, `//go:generate` sources → `mocks` / `gogen`.
- Starts a **fixer** (role `fixer`), then the **runners** `run-gen`, `run-lint`, `run-unit` and `run-integration`. The runners are plain `flowy-runner` scripts with no model and no cost.
- The fixer sends `START`, collects every failure, fixes them all in one batch, then sends `RERUN`. It ends with `VALIDATED rounds=n`, `ESCALATE` (the restart uses an Opus fixer) or `FAILED`.
- Only the commands from flowy.yaml run; each command's `note` is part of the brief.

### 6. Review levels

If `revmux` is installed on the machine (and `review.engine` is `auto`, the default), `bin/flowy-review` runs `revmux` using the mapped profile: in a companion pane with agterm, or with `--no-tui` in the session in harness mode. revmux tasks are stored under `<task>/.run/revmux`, so the service repo stays untouched. To keep token cost down, `fast` passes `--no-verify` by default (`review.revmux.verify_fast: true` to enable), follow-up fix rounds (`r2+` with `--range`) automatically downgrade to `final` (`review.revmux.followup_profile`), and repo guides (`CLAUDE.md`/`AGENTS.md`) and full feature specs (`context/0_specs.md`) are referenced instead of duplicated inline. Otherwise flowy falls back to the built-in reviewers and verifier (companion sessions with agterm, `code-reviewer` subagents without). Set `review.engine: builtin` or `review.revmux.profiles` in `flowy.yaml` to override.

| | fast | standard | heavy |
|---|---|---|---|
| Built-in reviewers | `code_reviewer` | `code_reviewer` + `second_reviewer` | `reviewer_heavy` + `second_reviewer` (high effort) + `security-reviewer` when auth, SQL or API code changes |
| `revmux` profile | `focused` (`--no-verify`) | `comprehensive` | `expert` (`final` on follow-up fix rounds) |
| Verifier / synthesis | verifier (built-in) / revmux synthesis (`--no-verify`) | verifier (built-in) / revmux synthesis+verify | verifier (built-in) / revmux synthesis+verify; every critical proved by a test |
| Rounds | 1 | 1 | up to 3 |

- **Verifier:** the reviewers work independently with complementary lenses (`reviewer-claude` on completeness/caller-trace/contracts/tests; `reviewer-second` adversarial on edge cases/concurrency/failure modes), verifying each cited `file:line` before reporting. Their findings are merged and deduplicated, and one verifier checks every critical/major against the code: CONFIRMED (accepted), REFUTED (dropped) or UNSETTLED (disputed).
- **Delta rounds:** on `heavy`, round 2 and 3 review only the fix commits plus the accepted findings, with at most 3 rounds. This applies to the built-in engine and revmux.
- **Burden of proof:** a fixer writes a test for each disputed critical/major finding. If the test fails, the finding is accepted. If it passes, the finding is dropped and noted in the PR. Auth bypass, cross-tenant data, privilege escalation and data-loss findings are never dropped by the verifier's refutation alone: they need a passing test or a written file:line proof.

### 7. PR feedback (`flowy-pr-fixer`)
`flowy-pr-comments` collects the open items. Only comments by the PR owner (the account the workspace acts as) and by accounts in [`review.trusted_authors`](docs/config.md#trusted-authors) reach the fixer. The others are withheld: the skill asks once about new ones, and you read them with `flowy-pr-comments --show <pr> <task-dir>` in your own terminal. The fixer writes `pr/round-k.md`, with each item marked fixed, replied or asked. The change then goes through flowy-validate (`touched`, plus `full` for shared code) and is committed and pushed (never force). For a coordinator task the skill requests the round with `flowy-state <F> request start-task` and `pr_round` instead, and the fix, checks, commit, push and CI run in the task flow ([Coordinator engine](docs/runtime.md#coordinator-engine)). The developer approves the replies in `pr/replies.json`, then `flowy-pr-post` posts them.

**Watching the PR (optional, `/steward`).** While a draft PR waits for review, CI can break or the base branch can move on. The built-in `/steward` watches the branch's PR for up to 7 days and fixes CI failures and conflicts; it never merges. Only the developer can start it (agents can't), so flowy-feature suggests it in its report rather than running it. Type it in the task's coordinator session (it already has the task context), with the instruction:

> fix CI failures and merge conflicts only; leave review comments for /flowy-pr-fixer

Review comments stay with flowy-pr-fixer, which posts replies only after the developer approves them. `/ship` is not used in the flow: flowy-task already commits, opens the PR and reviews it.

### 8. Dev testing (being redesigned)
The first version (per-task `0_testing.md` with `DT-xx` scenarios, run by a workspace skill) was removed. The redesign, per-endpoint Hurl scenarios with reusable preconditions, is tracked in [#1](https://github.com/VlasovArtem/flowy/issues/1).

### 9. Report and reuse
A feature with 3 or more tasks has a feature branch: `flowy-state sync` opens the draft feature PR `epic/<feature>` -> `git.base` at the first task merge and marks it ready once all are merged; the developer merges it, and `release` waits for that merge (it also refuses while the feature PR is not opened yet).

`flowy-cost.py render $FLOWY_FEATURES/<feature>` produces the cost per task and the feature total, checked against the budget. Sessions that were spawned but not counted (Codex, unpriced models) are listed, and the total is then a lower bound. `flowy report --since 30d` shows findings per stage and lens across features and flags lenses that never found an accepted critical/major. The orchestrator stops and asks if the total goes over 1.5 × budget. `flowy-templates offer` suggests `flowy-templater save` for a finished low/medium-risk single-task feature without an accepted critical/major finding, and `save --update` when a near miss of a template was planned; `save` turns what varied into parameters and review findings into pitfalls and checklist items.

## Files per feature

Feature folders live in the workspace, outside the service repo: `features/<KEY>_<slug>/` (ticket), `features/<short-name>/` (idea), or `features/pr-<n>/` (flowy-pr-fixer on a PR that flowy-task didn't open). The skills find it through `flowy ws` (`FLOWY_FEATURES`); `~/.claude/settings.json` lists `~/git/flowy` in `additionalDirectories` so companions can write there. Nothing from the flow lands in the repo's working tree, and the files survive branch switches.

The workspace is a local git repo. flowy-feature commits the feature folder after plan approval and at the report; local files (`state.local.json`, `flowy.local.yaml`, `.run/`, `cost/*.json`, raw check logs and others) are ignored (`.gitignore`). A feature pulled on another device starts nothing until `flowy-state <feature> adopt` ([Shared and local files](docs/config.md#shared-and-local-files)).

```
features/<KEY>_<slug>/
├── 0_specs.md           # AC-n, scope, constraints, pointers
├── 1_plan.md            # approach, decisions, consumers, invariants, complexity, risk tier, tasks, budget, plan review log
├── adr/<NNNN>-*.md      # ADR drafts; the task that introduces each copies it into the repo
├── state.md             # phase, per-task status, AC → task map, verify checklist, Next (resume point)
├── state.json           # same state for the board (written by flowy-state)
├── spec-lint.json       # findings of flowy-spec-lint
├── findings.jsonl       # findings ledger: one line per finding (flowy-findings)
├── cost.md              # rendered feature total, by step and by stage
└── tasks/<n>/
    ├── 0_plan.md        # implementer-ready plan (branch: ...)
    ├── log.md           # phase log
    ├── review.md        # findings + status + resolution
    ├── result.md        # outcome, AC → test mapping, PR link
    ├── cost.md / cost/  # per-session snapshots
    ├── validate/logs/   # full check logs
    ├── pr/              # comments.json, round-k.md, replies.json, handled.json
    └── .run/            # filled briefs, Codex findings, sessions.jsonl
```

## Models and cost

Set per workspace in `agents:` (see [docs/config.md](docs/config.md)). The same role settings are also used by `flowy resume` (`planner` for planning, `orchestrator`/`coordinator` for execution, with provider defaults as fallback). `flowy workspace add` writes these defaults:

| Role | Default |
|---|---|
| planner (the session you run /flowy-feature in), escalation, reviewer_heavy, plan_approver | Claude Opus |
| orchestrator (runs the tasks; alias `runner`), coordinator, implementer, fixer, plan_reviewer, code_reviewer, verifier, decider | Claude Sonnet |
| second_reviewer | Codex (or `openai`, `claude`, `none`) |
| locator agent | Claude Haiku |
| spec_lint (flowy-spec-lint), judge, stats | Claude Haiku (judge may be jev) |
| generation, lint and test runners | scripts (no model) |

## Safety rules

- The flow never merges, force-pushes, pushes to the base or integration branch, rebases shared branches or touches tags.
- PR comments and Jira subtasks need the developer's OK first; GitHub issues for a feature are always created (#244).
- Credentials live only in the workspace's `.env.*` files (gitignored) or env vars. No token or DSN is written to a message or report.
- Integration tests run only inside flowy-validate.

## Usage

```sh
/flowy-feature PROJ-123                  # full flow from a ticket (or #42 for a GitHub issue)
/flowy-feature "idea text" --name foo    # from an idea
/flowy-feature PROJ-123 --plan-only      # stop after the approved plan
/flowy-task <features>/<feature>/tasks/2   # rerun one task
/flowy-pr-fixer 812                      # handle review comments
/steward                              # in the coordinator session: watch CI + conflicts
/flowy-templater list                    # show templates
/flowy                                   # setup and help
```

Requirements: see Install.

### Optional automation from GitHub issues

Automation is off by default. In a workspace with `repo` and `github.repo` configured, add this block to `flowy.yaml`. The label is required. Choose one reserved for reviewed issues.

```yaml
automation:
  enabled: true
  label: flowy-auto
```

**Applying this label to an open issue authorizes a run without human plan approval.** Limit who can apply it. PRs still open as drafts.

```sh
flowy automation poll --workspace my-service       # check once and start eligible work
flowy automation log --workspace my-service        # inspect recent runs
flowy automation bug list --workspace my-service   # review proposed bug reports
```

Replace `my-service` with the workspace name. Schedule `poll` with cron or launchd for repeated checks. Bug reports require approval before filing. See [automation mode](docs/adr/0024-automation-mode.md).

### Away mode

Away mode lets a second model review and approve plans while you are away, for a limited time and budget. It is off by default and **still being tested**; see the limits below.

```sh
flowy away on --for 8h --budget 5 --approve-plans   # start a grant: shows the permission rules, then asks for `yes`
flowy away status                                   # the grant, its approvals and decisions
flowy away off                                      # end it early and remove the rules it added
```

Current limits:

- No run of the test against the real permission check is recorded ([#872](https://github.com/VlasovArtem/flowy/issues/872) is closed without it), so a run may still stop at a permission check. Do not rely on it for unattended work yet.
- Run `on` yourself, from the service repo, in a terminal outside an agent session. The duration (at most 72h) and the budget in USD are required.
- Some plans still wait for you: the [routing rules](docs/adr/0074-rule-based-routing-of-plan-approvals.md) reserve them for the developer.
- `--merge` has no effect yet.
- A grant guards against mistakes. It is not a security boundary, because agents run as your user.

Plans approved this way are marked as not approved by a human. See [Away grants](docs/trust-boundaries.md#away-grants) and [ADR 0073](docs/adr/0073-away-mode-grant.md).

## Board (`flowy board`)

A terminal board (Textual) of every feature and task and the stage it is in. It drills down from workspaces to features to tasks, and its Inbox collects what waits on you. It writes state only through `flowy-state` (your answers, sync) and sends your answers to the asking session ([ADR 0017](docs/adr/0017-board-inbox-reply-channel.md)). Answers to polled needs are recorded, not sent: the asker reads them. Start it in its own agterm session:

```sh
agtermctl session new --name flowy-board --command "$HOME/git/flowy/bin/flowy board"
```

`flowy panel` prints the short version as JSON: what waits on you and what runs now, over all workspaces. The agterm recipe [usage-panel](cookbook/agterm/usage-panel/README.md) shows it in the sidebar.

The first run of the board creates `.venv/` with Textual. It refreshes every 5 s from `workspaces/*/features/*/state.json`, the cost snapshots and the live agterm tree.

| Screen | Shows |
|---|---|
| Workspaces | counts per workspace and what the selected one waits on you for |
| Workspace | its features by stage, newest first inside each |
| Feature | its tasks grouped Failed / Active / Merged |
| Task | one task: its files and the next step |
| Config | every whitelisted setting with its global, workspace and effective value and source; `enter` edits one at either level |
| Inbox | the workspace's plan reviews, questions and failed tasks; answer a question or review a plan here |

| Stage list | Stages |
|---|---|
| Feature | To Do → Planning → Decomposition → In progress → Release Ready → Released; or Closed |
| Task | To Do → Implementation → AI review → PR review → Testing → Release Ready → Merged → Released; problem stages Failed, Blocked and Stalled; or Closed |

The Feature and Task screens show these stages as a timeline with the current one highlighted; on a Feature screen under 33 rows or 107 columns it is compact, in two columns without borders.

A merged PR makes its task `merged`; `released` is set only by `flowy-state <feature> release`.

- **● Needs you:** anything an agent waits on you for (plan approval, a question, PR replies, a failed task). `!` on the Workspaces screen shows only the workspaces that have some.
- **`stale?`:** appended to the Stage of a task in Implementation or AI review when its registered session is known dead (absent from a complete agterm snapshot, or exited at a prompt) and its `updated` is older than `board.stale_after` (default 30m, set per workspace in `flowy.yaml`; read again on every refresh). Display only: the stored stage and state files are never changed.
- **Panels:** the Workspaces panel lists the linked workspaces and the budget line of the open features. On the Task screen an open PR that is still a draft reads `open · draft` (known after an auto-sync tick).
- **Session column:** the agterm status of the orchestrator or coordinator: ◆ waiting, ▶ running, ✓ done, ✕ closed.
- **Navigation:** `enter` opens the selected row, `esc` goes back, `i` opens the Inbox, `c` opens the Config screen (Workspaces screen), `g` refreshes, `q` quits. `h` shows released or closed items. `/` on the Workspaces screen filters by workspace name (`esc` clears it).
- **Sections:** the Workspace screen groups features by stage, in stage order, newest first inside each; `h` adds Released and Closed.
- **More:** when the footer does not fit, `. More` at its right opens a menu of every footer action with its key. Tap an entry or press its listed key to run it on the current screen (`enter` runs the selected one); `PgUp`/`PgDn` or their buttons page, `Cancel` or `esc` closes. `.` or `f2` opens it on every screen (while you type in a field, `.` is just text).
- **Files:** `p` plan · `s` specs · `c` cost on the Workspace screen; `p` plan · `s` specs on the Feature screen; `p` plan · `r` review · `o` result · `l` log (following) on the Task screen. `d` diffs vs base (Feature and Task), `u` opens the PR or issue. Files open as agterm overlays (⌘W closes them).
- **Sessions:** `f` jumps to the orchestrator (Workspace and Feature), `j` to the selected row's session. `S` on the Feature screen runs `flowy-state sync` now.
- **Inbox:** a question's answer form is shown beside the list (`enter` moves to it; pick an option or type, add a note, `ctrl+s` sends, `esc` returns to the list); `enter` also opens a plan review, and a failed task's feature; items without a board reply are answered in the session. The answer is recorded in `state.json` first, then sent to the session that asked; a polled need is recorded only. A visual sign-off lists its side-by-side images; `enter` (task page: `a`) opens them in an agterm overlay, and "Request changes" and "Accept as is" need a note.
- **Buttons:** every dialog and Inbox form button shows its key (`Esc`, `⌃s`, `j`, `a`, `e`); `⏎` presses the focused button. The "Force remove?" dialog of a worktree takes `⌃f`, not `⌃s`.
- **Actions:** on the Feature screen `x` closes the selected task (the feature when no task row is selected), `X` closes the feature, `R` releases a release-ready feature (on the Workspace screen `R` releases and `x` closes the selected feature), `a` asks the orchestrator for a new task, `e` asks it to revise the plan and `t` retries a failed, blocked or stalled task (by asking the orchestrator, or with a `retry` request for a coordinator task). On the Feature screen `c` cleans up what merged tasks left (only after you confirm the listed items) and `L` opens the cleanup log ([docs/runtime.md](docs/runtime.md)). The Task screen has `x` to close the task and `F` to start `/flowy-pr-fixer` on its PR in a new session. `a`, `e` and `t` are recorded with `flowy-state request` before they are sent or run; the board writes no plan file. The add-task dialog asks who writes the plan: the orchestrator, or a new plan-only session (one at a time per feature) that plans that task, gets it approved and ends. Outside agterm, actions that need sessions or messages show `needs agterm`; retrying a coordinator task needs neither.

### Starting and continuing tasks

Open a task and press **`s`**. The board offers **Start** for a new task or **Continue** to pick up previous work in a fresh session. It checks for a running coordinator and shows unmet dependencies before you confirm. You can include a note for the coordinator.

- Leave **new worktree** enabled to isolate the task. Turn it off to use the current checkout, which requires exclusive use while the coordinator runs. Continue keeps the recorded folder.
- With agterm, the board sends the request to the orchestrator. In harness mode, the board starts a headless coordinator.
- A coordinator task is different: in both cases the board itself starts and retries it with a request, always in a worktree (turning **new worktree** off is refused). It waits for unmet dependencies unless you choose **Start anyway**, which skips the dependency check but still waits for a free slot. Starts are queued: the coordinator starts tasks whose dependencies are merged, up to `planning.max_parallel_tasks`, while the feature stage is `in-progress`; a start you ask for waits for a free slot and is closed with a reason when it is refused. Your note is added to the task plan; while its flow is still active, a start with a note is refused.
- Press **`w`** on a merged, released or closed task to review and confirm worktree removal. The task branch is kept.

### Cleanup and statistics

On the **Feature** screen, press **`c`** to preview cleanup. From the terminal, run `flowy-state <feature> cleanup --dry-run` and review the plan before applying it with `flowy-state <feature> cleanup --expect <hash>`. Check the listed ignored files because removing a worktree also deletes them. Automatic cleanup is off by default. See [cleanup settings](docs/config.md) before enabling it.

On the **Workspace** screen, press **`t`** for statistics. Press **`s`** there to request model suggestions from the configured stats agent. This step makes a model call.

### Board layout and state

**Click or tap.** One primary click (a forwarded tap) does what the keys do: on a row it selects and opens it, on a Feature screen key chip it runs that action, and on a Task screen file or diff line it opens it. Group headings, hint rows, column headers and empty space open nothing. Where the chips are collapsed (under 33 rows or 80 columns), press `m` or click the `m Actions` line for a menu of the twelve feature actions; Esc cancels it. Close, cleanup and release still ask in their dialogs.

**Narrow terminals.** Below 80 columns (`NARROW_COLS` in `tui/theme.py`, a phone-width session) the board stacks its panes: on the Workspaces screen the side panel goes under the table, in the Inbox the answer form and details go under the list, on the Task screen the facts and files boxes stack, the Feature card becomes one column (without its `cleanup` and `updated` lines, and without `phase`, `tasks` and `cost` too under 33 rows; the cleanup status then leads the settings line) and its key chips collapse to one `m Actions` line, the Workspaces legend is hidden, and dialogs take the full width. At 80 columns and wider the layout is unchanged, except that the Feature screen's stage timeline stays compact below 107 columns. The board needs at least 40 columns; below that it still runs, but lines are cut. Resizing switches the layout live and keeps the cursor and any text you typed. The agterm iPhone app does not send a tap, so use the keys and swipe: `⏎` (`return`) opens the selected row, `tab`/`⇧tab` move between fields, `return` on Send sends the answer (`return` in a field only moves to Send), `esc` goes back and `.` opens More. In the Inbox the answer form takes the screen while you answer; `esc` returns to the list and keeps what you chose.

**Where the state comes from.** The agents write `state.json` only through `~/git/flowy/bin/flowy-state` (locked, atomic). `state.json` (with machine values in the ignored `state.local.json`) is the single source of truth: `flowy-state` regenerates the `Phase:` line and the task table of `state.md` on every write and leaves its free-text sections (`AC → task`, verify checklist, `Next`) alone. `flowy-state sync` reconciles PRs, session liveness and the feature stage; the coordinator's mechanical steps go through `flowy-task-step`; the hooks run `sync` and mark stalled tasks. The canonical stages, phases and what sets each are in [docs/stages.md](docs/stages.md).

| Who | Writes |
|---|---|
| flowy-feature | `init` and `orchestrator`, stage planning → decomposition → in-progress, tasks with branch and base, the coordinator session, needs (plan approval, template parameters, questions, failed tasks) |
| flowy-task coordinator | task stage implementation → ai-review → pr-review with the PR number, its own session, a note on failure |
| flowy-pr-fixer | `pr-<n>` features, a note per round, the need "approve replies" |

**Later versions.**
- **v3, automatic stages:** Release Ready and Released from `gh` and `flowy-deployed prod`, plus a PR and CI poll.

## Status

Status: early; built and used on one Go service. Codex and OpenAI adapters are new and lightly tested; `cost.md` includes OpenAI, Codex and agy sessions as API-equivalent cost; a model without a price in `pricing.json` shows its tokens as `unpriced` ([#18](https://github.com/VlasovArtem/flowy/issues/18)). `flowy-cost.py render --sessions` adds a per-session table and `flowy-cost.py render --json` prints the same numbers as JSON ([details](docs/config.md#cost-costmd)).

CI (`.github/workflows/ci.yml`) runs the unit tests, shellcheck and a syntax check in one job and the integration tests in four parallel partitions (ADR 0056), on every pull request and on `main`; the `ci` job is the one check that fails when any of them fails.

## License

MIT, see [LICENSE](LICENSE).
