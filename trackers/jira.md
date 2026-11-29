# Tracker adapter: jira

Config: `{type: jira, project: PROJ, site: <name>.atlassian.net (optional), match: '^PROJ-\d+$'}`.
Needs the Atlassian MCP server connected in Claude Code (`/mcp`).

- **Read** a ticket: spawn the `jira-reader` agent with the key or URL. It returns the brief
  (summary, acceptance criteria, comments that change scope, links) for `0_specs.md`.
- **Link a PR**: put the key in the branch (`git.branch`) and the PR title; Jira's GitHub
  integration links it. Do not comment on the ticket unless the user asks.
- **Subtasks**: only after the user agrees; `discover` the create operation in the Atlassian MCP
  and run it with `executeWrite`.
- **Transitions**: never on your own; the developer moves tickets.
