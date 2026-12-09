# Tracker adapter: github

Config: `{type: github, repo: owner/name (default: github.repo), match: '^#?\d+$'}`.
Uses `gh` (with `github.token_cmd` when set: `GH_TOKEN=$(<token_cmd>) gh ...`).

- **Read** an issue: `gh issue view <n> --repo <repo> --json title,body,labels,comments,url`.
  Acceptance criteria come from the body (a checklist or an "Acceptance" section); ask when none.
- **Link a PR**: `Closes #<sub-issue>` and `Part of #<parent>` in the PR body for linked task/feature issues (or `Closes #<n>` for a single issue).
- **Subtasks**: only after the user agrees; preview with `~/git/flowy/bin/flowy-issues plan <feature-dir>` and create/attach native GitHub sub-issues with `~/git/flowy/bin/flowy-issues create <feature-dir> --ok` (sets `Part of #<parent>` and records numbers in `state.json`).
- **Transitions**: none; GitHub closes the issue when the PR merges.
