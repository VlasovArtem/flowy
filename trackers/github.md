# Tracker adapter: github

Config: `{type: github, repo: owner/name (default: github.repo), match: '^#?\d+$'}`.
Uses `~/git/flowy/bin/flowy gh`, which runs `gh` with the owning workspace's `github.token_cmd` when set and the native `gh` login otherwise. Credential rules, supported hosts and failures: [GitHub credentials](~/git/flowy/docs/config.md#github-credentials).

- **Read** an issue: `~/git/flowy/bin/flowy gh issue view <n> --repo <repo> --json title,body,labels,comments,url`.
  Acceptance criteria come from the body (a checklist or an "Acceptance" section); ask when none.
- **Link a PR**: `Closes #<sub-issue>` and `Part of #<parent>` in the PR body for linked task/feature issues (or `Closes #<n>` for a single issue). With a feature branch, the feature PR into `git.base` carries `Closes #<parent>` and `Closes #<n>` per task issue (closed tasks excluded).
- **Subtasks**: only after the user agrees; preview with `~/git/flowy/bin/flowy-issues plan <feature-dir>` and create/attach native GitHub sub-issues with `~/git/flowy/bin/flowy-issues create <feature-dir> --ok` (sets `Part of #<parent>` and records numbers in `state.json`).
- **Transitions**: none; GitHub closes the issue when the PR merges into the default branch. Task PRs into the feature branch close nothing; the merge of the feature PR does.
