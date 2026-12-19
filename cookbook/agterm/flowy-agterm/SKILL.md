---
name: flowy-agterm
description: Manage Flowy companions, messages and status inside agterm.
---

Use ~/git/flowy/bin for the commands below. Check `flowy runtime` first. In harness mode use the role's subagent or file protocol.

- Set FLOWY_TASK_DIR to the assigned task. Start a child with `flowy-spawn --name NAME --step STEP --role ROLE --brief FILE`. Save the returned session ID. Use --top only for a task coordinator. Never type a launch command into a live pane.
- Use `flowy-msg send ADDRESS "MESSAGE"` and `flowy-msg read`. Exit 124 means timeout. Follow the role's retry limits. Keep file-based replies when specified.
- Lifecycle hooks signal working, permission prompts and completion. Peer waits stay active. If hooks are unavailable, use `flowy-status blocked` for human input, `flowy-status active` on resume and `flowy-status completed` when done.
- For direct agtermctl operations pass --socket "$AGTERM_SOCKET" when set. Target your own session with --target "$AGTERM_SESSION_ID" and --pane-id "$AGTERM_PANE_ID" where supported. The selected session may belong to someone else.
- Verify parent and child IDs with `agtermctl tree --json` before closing a finished companion you own with `agtermctl session close --target CHILD_ID`. Follow the workflow's retention rules.
