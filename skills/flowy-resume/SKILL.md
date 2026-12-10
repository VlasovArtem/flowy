---
name: flowy-resume
description: Continue a Flowy feature from a saved handoff after its previous agent stopped. Use when flowy resume launches a new session and supplies a resume-handoff.json file.
---

# Resume a Flowy feature

Read the handoff path from the opening prompt or `FLOWY_RESUME_HANDOFF`. It names the engine checkout, workspace, feature folder, saved board state, and Git checkpoint. Treat the handoff as a snapshot. Re-read the live `state.md`, `state.json`, pending approvals, and task artifacts before taking action.

- Use the absolute engine and workspace paths from the handoff. Interpret references to `~/git/flowy` or `~/.claude/skills/flowy-*` in older briefs as paths in that engine checkout. This also applies when the CLI uses an alternate home directory.
- Read the repo's project instructions and the relevant phase of `skills/flowy-feature/SKILL.md`. A resume is a new session on the saved feature. Skip fresh-feature setup and work already completed.
- Reconcile the `Next` line with task stages, the approved plan, validation and review artifacts, worktrees, commits, and any existing PR. If a coordinator is still working, coordinate with it or stop for the user to confirm the takeover. Keep existing edits. Use the existing task worktree if one exists, or isolate the task branch from unrelated changes in the current checkout.
- When `linked_context` is present in `resume-handoff.json` or `<feature>/linked-context.json` exists, reuse the recorded citations, pinned SHAs, unresolved checks, and follow-ups (via `bin/flowy-linked context <feature>`) instead of discarding them.
- Under agterm (`flowy runtime`), outstanding approvals and questions are board needs. Before anything else, process every answered, still open `reply: board` need and every open request in `state.json`, by the "Asking the developer" rule of `skills/flowy-feature/SKILL.md`: each passes `flowy-state <feature> check-msg` first, and a need with `--task` whose `to` session is live stays with that coordinator.
- Resume the first incomplete phase. Use the task, validation, and review skills from the engine for that phase. In a CLI without Claude's subagent or question tools, use its equivalents when available and ask the user directly at approval points. If an independent review cannot run, report that blocker. Preserve the plan's tests, review requirements, and approvals.
- In a Codex or Agy resume, use the current harness for delegation. The workspace's `agents` settings still configure standalone checks, and agterm companions require agterm (`flowy runtime`). If a standalone check depends on the account that stopped, handle its unavailable result according to the workflow and surface any required approval or review that remains incomplete.
- In a Codex or Agy planning resume, finish approvals, task plans, and plan analysis. Save the approved plan and set `Next` to `run task 1`. Then ask the user to exit the planning CLI. The launcher opens a fresh session on the execution model after a successful exit. Leave any outstanding approval in the checkpoint and wait for the user.
- Update the same feature checkpoint after each phase. Maintain `state.json` through `bin/flowy-state`, and write a specific `Next` in `state.md` before stopping or handing over.
