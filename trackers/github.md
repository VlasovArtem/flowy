# Tracker adapter: github

Config: `{type: github, repo: owner/name (default: github.repo), match: '^#?\d+$'}`.
Uses `gh` (with `github.token_cmd` when set: `GH_TOKEN=$(<token_cmd>) gh ...`).

- **Read** an issue: `gh issue view <n> --repo <repo> --json title,body,labels,comments,url`.
  Acceptance criteria come from the body (a checklist or an "Acceptance" section); ask when none.
- **Link a PR**: `Closes #<n>` in the PR body.
- **Subtasks**: only after the user agrees; `gh issue create` with a "Part of #<n>" line, or a task list in the parent issue.
- **Transitions**: none; GitHub closes the issue when the PR merges.
