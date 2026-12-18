# Tracker adapter: github

Config: `{type: github, repo: owner/name (default: github.repo), match: '^#?\d+$'}`.
Uses `~/git/flowy/bin/flowy gh`, which runs `gh` with the owning workspace's `github.token_cmd` when set and the native `gh` login otherwise. Credential rules, supported hosts and failures: [GitHub credentials](~/git/flowy/docs/config.md#github-credentials).

- **Read** an issue: `~/git/flowy/bin/flowy gh issue view <n> --repo <repo> --json title,body,labels,comments,url`.
  Acceptance criteria come from the body (a checklist or an "Acceptance" section); ask when none.
- **Link a PR**: `Closes #<sub-issue>` and `Part of #<parent>` in the PR body for linked task/feature issues (or `Closes #<n>` for a single issue).
- **Issues**: always created on a GitHub repo, no consent needed; when the ticket is a GitHub issue of `github.repo` and `state.json` has no `issue`, first run `~/git/flowy/bin/flowy-state <feature-dir> link issue=<ticket number>` (the bare number, without `#`), so the ticket is the parent. Then preview with `~/git/flowy/bin/flowy-issues plan <feature-dir>` and create with `~/git/flowy/bin/flowy-issues create <feature-dir> --ok` (parent plus one native sub-issue per task, sets `Part of #<parent>`, records numbers in `state.json`). Only after `issue create failed for ...` and `failed to attach ...` errors is it safe to just rerun `create`: the issues created so far stay recorded and a rerun creates only the missing ones. After a gh timeout, `orphan issue: ...` or `flowy-state failed: ...`, the issue may exist without being recorded: first find the issue on GitHub and, if it is there, record it (`~/git/flowy/bin/flowy-state <feature-dir> link issue=<n>` for the parent, `~/git/flowy/bin/flowy-state <feature-dir> task <n> issue=<m>` for a task), then rerun.
- **Transitions**: none; GitHub closes the issue when the PR merges.
