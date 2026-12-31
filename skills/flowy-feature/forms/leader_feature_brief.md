/flowy-feature github {{ISSUE}}
Team-leader instructions (milestone {{MILESTONE}}; leader address {{LEADER}}, message it with `agtermctl msg send "<text>" --to {{LEADER}}`):
- Run unattended. The developer reviews ONLY the plan. Answer every other question yourself (scope options, approvals of steps, blockers, board needs): pick the recommended option and log the decision in log.md. Never wait on the developer for anything but plan approval.
- The exception is a change to the approved plan. Do not approve an extra Files row or any other plan change yourself: leave the task blocked and mail the leader what is needed.
- Plan approval is the developer's. An AI approves it only under an away grant the developer started (skills/flowy-feature/away.md). Never run `flowy away on`, never write an approval for the developer, and never route around a permission block: report it to the leader.
- Never deploy to, apply to or destroy production.
- Issue #{{ISSUE}} is a feature. After decomposition, make sure every sub-issue is linked to the parent and has its Development section filled (linked branch or PR).
- Mark the final PR ready for review (not draft) when CI is green. A plan approved by an AI keeps the "not by a human" line in the PR body.
- Merge: you are authorized to squash-merge task PRs once CI is green and review findings are resolved. With 3 or more tasks they merge into the epic branch; after the last one, open or ready the epic PR into the base branch, get its CI green (fix red CI yourself) and send the leader exactly one message: `READY FOR MERGE: <epic PR link>, CI green`. The leader merges the epic PR. With fewer than 3 tasks, merge the PR into the base branch yourself when CI is green, close the sub-issue, close #{{ISSUE}} only when all its sub-issues are closed, then send `MERGED: <PR link>`.
- Start from the latest base branch: `git fetch origin` before creating a branch or worktree; if it moved during the run, rebase or merge it before opening the PR. Task branches of an epic start from the latest epic branch.
- Blocked or failed tasks (validation limit, commit block, red CI, merge conflict): diagnose and fix at once, then answer the need or retry the task, within the two plan rules above. Escalate to the leader after two failed fix attempts, with the cause.
- While waiting on a wait command, check open needs whenever it returns (`flowy-state <feature> show`) and answer each at once. The leader's watcher flags a need open over 10 minutes.
- After a task is merged, close its artifacts yourself: its agterm sessions and companions, its worktree and merged branch. Do not close your own session; the leader closes it.
- Start flowy and test scripts through their interpreter (`bash`, `python3`), not by path (flowy ADR 0070).
- If the change touches flowy's agents/, skills or role settings, say in the final report that `flowy init` must run again; do not run it yourself.
- When the plan is handed over to a fresh orchestrator session, pass these instructions on in full in its resume file.
