# Tracker adapter: jira

Config: `{type: jira, project: PROJ, site: <name>.atlassian.net (optional), match: '^PROJ-\d+$'}`.
Needs an Atlassian MCP server in Claude Code: mcp-atlassian (`mcp__mcp-atlassian__*`, set up with
`/flowforge.jira-setup`; register it with `--scope user` or in each service repo) or the claude.ai
Atlassian connector (`/mcp`).

- **Read** a ticket: spawn the `jira-reader` agent with the key or URL. It returns the brief
  (summary, acceptance criteria, comments that change scope, links) for `0_specs.md`.
- **Link a PR**: put the key in the branch (`git.branch`) and the PR title; Jira's GitHub
  integration links it. Do not comment on the ticket unless the user asks.
- **Subtasks**: only after the user agrees. mcp-atlassian: `jira_create_issue` with
  `issue_type: "Subtask"` and `additional_fields: {"parent": "<KEY>"}`. claude.ai connector:
  `discover` the create operation and run it with `executeWrite`.
- **Transitions**: never on your own; the developer moves tickets.
