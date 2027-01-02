# Rules for a feature session in a `flowy lead` run

You are in a `flowy lead` run. The leader is a script: it has no mail address; never wait for a message from it.
It reads your feature's state.json and PRs, never your words.

## Planning
- For your own spec and parameter questions take the recommended option and list each as an assumption in
  `1_plan.md` (`## Open questions`, `assumed: <option>`).
- An assumption that changes scope or touches destructive data, deletes, security or permissions: add its topic to
  `developer_only:` in the plan front matter, so its approval goes to the developer.
- Plan approval stays on the board (or away mode's `plan_approver`). Never approve your own plan.

## Merging
- Never merge into `git.base`; the leader script merges under the developer's `merge` grant.
- Task PRs into the feature branch follow `coordinator.merge_task_prs`.

## Sessions
- Do not start another feature. Do not close sessions you did not start.
- Do not widen the scope or the acceptance criteria to get past a question: ask on the board.

## Hand-over
- Pass this line on at every hand-over: `Rules: flowy lead rules <ticket>`.
