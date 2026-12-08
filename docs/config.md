# flowy.yaml reference

One file per workspace: `~/git/flowy/workspaces/<name>/flowy.yaml`. Use `flowy workspace add` to create
it and `flowy workspace update <name>` to edit the setup choices. You can also edit it by hand and commit
in the workspace. Skills read values with
`~/git/flowy/bin/flowy ws <dotted.key>` from inside the service repo.

It holds workflow facts only. Code style and conventions stay in the repo's CLAUDE.md / AGENTS.md;
secret values stay in `.env.*` files next to it (gitignored).

```yaml
version: 1
name: my-service                    # folder name under workspaces/
repo: ~/code/my-service             # the service repo; worktrees of it resolve to it too

github:
  repo: owner/my-service
  token_cmd: gh auth token -u me    # optional: when another gh account is active

trackers:                           # in order; the first whose `match` fits the ticket key wins
  - type: jira                      # adapter: trackers/jira.md (needs the Atlassian MCP server)
    project: PROJ
    site: example.atlassian.net     # optional
    match: '^PROJ-\d+$'
  - type: github                    # adapter: trackers/github.md
    repo: owner/my-service          # default: github.repo
    match: '^#?\d+$'
                                    # [] = ideas only (trackers/none.md)
git:
  base: main                        # PR target
  integration: develop              # optional; never pushed to by the flow
  branch: feature/{ticket}/{slug}
  commit: "{type}({scope}): {ticket} | {summary}"   # optional commit subject; this is the default (see below)

commands:                           # everything the flow runs; nothing else is run
  generate:                         # in order; flowy-validate runs the steps whose `when` globs match a changed file
    - name: openapi
      run: make generate.openapi
      when: ["api/*.yaml"]
      note: free text the fixer reads
    - name: gogen
      pkgs: go generate {pkgs}      # a step with only `pkgs` runs on the changed packages
  lint: make lint                   # a string ...
  unit:                             # ... or {run, pkgs, note}
    run: make test                  # the whole suite
    pkgs: go test {pkgs} -race      # scoped runs; {pkgs} gets the packages, shell-quoted
  integration:                      # optional
    run: make test.integration
    pkgs: go test -v {pkgs} -count=1 -p 1
  build: go build ./... && go vet ./...   # fast check before a rerun
  test_one: go test {pkgs} -run {name}    # one test while implementing
  packages: Go packages, e.g. ./internal/foo/...   # how to name a package (text for the agents)

permissions:                        # added to the allowlists of Claude companions (flowy-spawn --profile)
  implementer: ["Bash(go build *)", "Bash(go test *)"]
  fixer: ["Bash(go build *)"]
  coordinator: []
  reviewer: []

agents:                             # role -> provider, model, effort (optional)
  orchestrator:    {provider: claude, model: claude-opus-5-5}   # documents the model for /flowy-feature
  runner:          {provider: claude, model: claude-sonnet-5-5}  # optional: the fresh session /flowy-feature hands over to after planning (falls back to `coordinator`)
  coordinator:     {provider: claude, model: claude-sonnet-5-5}
  implementer:     {provider: claude, model: claude-sonnet-5-5}
  fixer:           {provider: claude, model: claude-sonnet-5-5}
  escalation:      {provider: claude, model: claude-opus-5-5}   # fixer after ESCALATE / --model opus
  reviewer:        {provider: claude, model: claude-sonnet-5-5} # fast and standard review
  reviewer_heavy:  {provider: claude, model: claude-opus-5-5}   # heavy review
  second_reviewer: {provider: codex, model: "", effort: high}   # standard and heavy; none to skip
  judge:           {provider: jev, model: jev-1.14.0, yes: 0.7, no: 0.3, fallback: claude, fallback_model: claude-haiku-5-5}
                                   # flowy-judge; key_env: TYPESAFE_API_KEY (default)
  spec_lint:       {provider: claude, model: claude-haiku-5-5}   # flowy-spec-lint (claude | none)

runtime: auto                       # auto (agterm companions when inside agterm, else harness subagents) | agterm | harness
                                    # FLOWY_RUNTIME overrides it per shell; see docs/harness-mode.md
review:
  default: standard                 # fast | standard | heavy (the plan's risk tier can raise it)
  engine: auto                      # auto (use revmux if on PATH, else builtin) | revmux | builtin
  revmux:                           # optional overrides when engine resolves to revmux
    profiles:                       # flowy review level -> revmux --profile
      fast: focused
      standard: comprehensive
      heavy: expert
    auto_exit: 3s                   # TUI auto-exit delay when running in a TTY
    no_tui: false                   # true to always pass --no-tui
    args: []                        # extra CLI flags passed to revmux
planning:                           # optional; flowy-feature steps 3.4 and 4b (defaults shown)
  rounds:    {low: 0, medium: 2, high: 3}   # plan review -> revise rounds; delta review from round 2
  reviewers: {low: 0, medium: 1, high: 2}   # parallel plan reviewers, one lens each
  analysts:  {low: 0, medium: 1, high: 2}   # task-plan analysts after flowy-analyze (script, always runs)
adr:
  dir: docs/adr                     # optional; default: the first of docs/adr, docs/adrs, docs/decisions,
                                    # docs/architecture/decisions, doc/adr, adr, documentation/adr (bin/flowy-adr)
budget:
  default_usd: 15                   # per feature; the orchestrator stops at default_usd x stop_factor
  stop_factor: 1.5
read_guard:
  max_lines: 300                    # 0 turns the hook off
  models: [opus, sonnet]            # sessions whose model name contains one of these
```

## Agent accounts

`flowy init` checks the default Claude, Codex and Agy logins, the active `CLAUDE_CONFIG_DIR` and `CODEX_HOME`, folders named `~/.claude-*` and `~/.codex-*`, alternate homes named `~/.agy-*` containing `.gemini/antigravity-cli`, and profiles already named in Flowy configuration. Use ↑ and ↓ to move the pointer and Enter to confirm the primary. In the backup checklist, Space toggles the highlighted account. Backups are numbered in the order they'll be tried. Press `-` or `+` to move a checked backup earlier or later, then Enter to confirm. Saved selections appear in parentheses.

Init saves the global order in `~/.config/flowy/accounts.json` (or `$XDG_CONFIG_HOME/flowy/accounts.json`). It applies to every existing and future workspace that has no account selections of its own. Existing saved entries are shown as the current global choices. In non-interactive mode, existing selections and explicit flags determine the order.

Any account under a workspace's `agent_accounts` replaces the entire global order for that workspace. For example, a workspace with only a primary Claude account uses just that account. The first entry per provider is primary and the rest are backups. The provider order is Claude, Codex, then Agy.

```yaml
agent_accounts:
  claude: ["~/.claude-work", "~/.claude-work-backup"]
  codex: ["~/.codex-work"]
  agy: ["~/.agy-work"]
```

Use `flowy workspace add` for a new workspace or `flowy workspace update <name>` for an existing one. Both use the same account selector. Update shows current settings and previews the YAML before saving. To restore inheritance, choose the global order in the prompts or use `--inherit-agent-accounts`. Repeat each provider's flag in primary-to-backup order to set it explicitly:

```sh
flowy workspace add \
  --claude-account ~/.claude-work --claude-account ~/.claude-work-backup \
  --codex-account ~/.codex-work --agy-account ~/.agy-work
```

The same account flags work with `flowy init` for the global order. Pass `none` as a provider's sole flag value to clear it. Selectors can be `default`, an absolute path, or a path starting with `~/`. Selecting `default` uses that CLI's default profile.

Claude directories are selected through `CLAUDE_CONFIG_DIR` and Codex directories through `CODEX_HOME`. An Agy backup is a separate home directory. Sign in there first with `HOME="$HOME/.agy-work" agy`. Agy's check uses `agy usage --json` and requires v1.5.22 or later. Each sign-in is managed by its CLI.

`flowy doctor` reports local discovery and checks each workspace's effective account order. An unavailable selection makes doctor fail and names the workspace. An unavailable unselected profile is informational. `flowy ws effective_agent_accounts` prints the resolved order as JSON. Separate profiles can still use the same underlying account or quota.

The resolved account order is available for a future failover launcher.

## Providers (`adapters/agents/`)

| Provider | What runs | Roles | Notes |
|---|---|---|---|
| `claude` | a Claude Code session (`claude --model ... --permission-mode auto --allowedTools ...`) | all | Cost is tracked in `cost.md`. |
| `codex` | a Codex CLI session (`codex --approve-for-me -m ...`) | reviewers; implementer/fixer possible | Its sandbox may not reach the agterm socket, so it answers through files (the reviewer briefs do). Cost not tracked yet. |
| `openai` | one Responses API call with the brief, CLAUDE.md/AGENTS.md, plan, specs and diff | reviewers only | Needs `OPENAI_API_KEY` (or `FLOWY_OPENAI_KEY_ENV`); writes the file named on the brief's `OUTPUT:` line. No peer-labeling round. |
| `none` | nothing | `second_reviewer` | The review skips the second reviewer. |

A new provider is one executable in `adapters/agents/<name>`: it gets `<brief> <model> <effort> [allowed tools...]`
and prints the shell line that starts the agent.

## Judge (`bin/flowy-judge`)

Cheap yes/no or pick-one checks for scripts and skills:

```sh
flowy-judge "<question>" --context <file>... [--true "<what yes means>" --false "<what no means>"]
flowy-judge --choice low,medium,high --criteria high="auth, money" "<question>" --text "<text>"
```

It prints `yes <p>`, `no <p>` or `unsure <p>` and exits 0, 1 or 2 (`yes`/`no` at the `yes` / `no`
thresholds; in between is `unsure`). On any error it answers `unsure`, after trying `fallback`.
Every judgement goes to `<task>/judge.log`. Used today by the test-first check (flowy-task) and the
template prefilter (flowy-templater); in both, only `yes` saves work and `no`/`unsure` fall back to
the normal decision. The judge never unlocks an outward action.

| Provider | Calls | Notes |
|---|---|---|
| `jev` | TypeSafe Jev, `POST https://api.typesafe.ai/v1/systemone` (Noul for yes/no, Choice for pick-one) | Needs `TYPESAFE_API_KEY`; sends the context to TypeSafe; 32k tokens per question (context is cut at ~100k characters). |
| `claude` | `claude -p` on a small model, no tools | Default. |

## Spec lint (`bin/flowy-spec-lint`)

`flowy-spec-lint <feature-dir> [--provider P] [--model M]` asks a cheap model (default Haiku, no tools) to check
`<feature-dir>/0_specs.md` (without its `## Spec lint` section) for vague ACs, missing cases and conflicting ACs,
at most 10 findings (ADR 0009). It prints one line per finding (`kind ref: text | fix: ...`) and writes
`spec-lint.json` on success. Exit 0 no findings (or `SKIP`), 1 findings, 2 error. Config is
`agents.spec_lint` in `<feature-dir>/../../flowy.yaml`, else in the current workspace; providers are `claude` and `none`.
When the model answered but every finding was invalid, the line is `PASS no valid findings (N dropped)`. `FLOWY_SPEC_LINT_TIMEOUT` (seconds, default 180) falls back to 180 when it is not a positive number.

## Commit subject (`bin/flowy-commit-msg`)

`git.commit` is the template of every commit subject the flow makes (test commit, task commit, review fixes, PR-review fixes). Placeholders: `{type}` (`test`, `feat`, `fix`, ...), `{scope}`, `{ticket}` (the key, or the feature's short name without a ticket) and `{summary}`. Default: `{type}({scope}): {ticket} | {summary}`. An empty scope drops `({scope})`, an empty ticket drops `{ticket}` and the separator after it. An unknown placeholder is an error (exit 2). The skills call `flowy-commit-msg --type T --scope S --ticket K --summary X` and never compose the subject themselves; the script is the single place that applies the template. Example for a Jira repo that wants no scope: `commit: "{ticket} {type}: {summary}"`.

## Workspace skills

`workspaces/<name>/skills/<skill>/SKILL.md` is linked into `~/.claude/skills` by `flowy init`, for
service-specific steps (for example calls against the service's API or DB). Its scripts go in
`workspaces/<name>/bin/`; add that folder to the skill's `--allow` list when it spawns companions.
