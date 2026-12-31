# Team leader

A team leader is a Claude session that takes the issues of one milestone through `/flowy-feature`, one at a time. It starts the feature sessions, watches them, merges what is its to merge and cleans up. It is an interim kit of scripts and briefs, not an engine feature. **One leader per milestone.**

## Prerequisites on a new device

- flowy installed (`install`, [README](../README.md#install)) with a workspace for the repo (`flowy workspace add`), and `flowy doctor` read.
- macOS with agterm and `zsh`; `claude` on the login shell's PATH; `gh auth status` succeeds for the repo.
- An up-to-date checkout of the repo.

Workspaces and feature state are local. A leader on another device does not see features that run on this one: finish or stop them first.

Below, `M` is a short milestone label such as `m3` (it prefixes the session names) and `$F` is the flowy folder, for example `~/git/flowy`.

## Start

From an agterm session, in the checkout:

```sh
python3 $F/bin/flowy-leader-start.py leader --milestone M --title "<GitHub milestone title>" --model sonnet
```

This starts the session `M-leader` from [leader_brief.md](../skills/flowy-feature/forms/leader_brief.md). It refuses while one exists.

The leader starts one feature at a time, after `git pull`:

```sh
python3 $F/bin/flowy-leader-start.py feature --milestone M <issue> "<one line of context>"
```

This starts the session `M-<issue>` with [leader_feature_brief.md](../skills/flowy-feature/forms/leader_feature_brief.md); the leader's pane is the reply address. Check the printed line: `cmd` is `claude`. Do not add `--automation`: it may skip plan review. Briefs, watcher state and notes are in `<workspace>/leader/M/.run/`.

## Watch

While work runs, one Monitor (timeout 1800000, start it again when it ends):

```sh
exec python3 -u $F/bin/flowy-leader-watch.py --milestone M --checkout <checkout>
```

It prints a line only for: a red, conflicting, merged or closed PR; a green, non-draft PR into the base branch; a need open over 10 minutes or a plan review; a session blocked over 10 minutes or gone; mail. It reads and acks the leader's mail, so run no second mail reader. A mail line is cut at 600 characters.

- Answer every question that is not plan approval or a plan change: pick the recommended option and log it.
- Mail (`agtermctl msg send`) does not wake an idle session. Use `agtermctl session type` when it must act.
- A feature may hand over from its planning session to a fresh orchestrator (`orchestrator.session` in `state.json`, ADR 0042). Check that `<feature>/.run/resume.md` carries the brief; if not, type it into the new session.
- After a reboot, add a recovery note to `<feature>/.run/resume.md`, then start `<feature>/.run/launch-orchestrator.sh` with `bash` in a new agterm session.

## Approvals

These stay with the developer:

- **Plan approval.** The only exception: the developer says they are away **and** starts a grant themselves, outside an agent session: `flowy away on --for 8h --budget 5 --approve-plans` (add `--leader <the leader's $CLAUDE_CODE_SESSION_ID>` to let the leader approve plans routed to it, [ADR 0074](adr/0074-rule-based-routing-of-plan-approvals.md)). Then approvals follow [away.md](../skills/flowy-feature/away.md): at most 2 review rounds (`planning.approval_rounds`), and each is marked as not by a human ([Away grants](trust-boundaries.md#away-grants)). Saying "away" without a grant approves nothing: plans wait.
- **Plan changes.** An extra `Files` row or any other change to an approved plan is not approved by an orchestrator for itself, or by the leader. The leader asks the developer.
- **Release.** Tagging and publishing, and merging a release PR.
- Any PR the developer said they merge themselves.

The leader never runs `flowy away on`, never writes an approval record by hand and never routes around a permission block: it reports the block and waits. A plan that fails its review rounds gets the label `plan-failed`; leave it for the developer and take the next issue.

## Merging

Starting a feature with this kit authorizes its session to squash-merge as below. Do not start a leader where that is not wanted.

- Fewer than 3 tasks: the feature session merges its PR into the base branch, closes the issues and mails `MERGED: <link>`.
- 3 or more tasks: tasks merge into the epic branch; the session mails `READY FOR MERGE: <link>, CI green`. The leader checks the epic PR body against the spec's acceptance criteria, squash-merges it with the repo's commit subject format and closes the issue.
- After a merge into the base branch, check its CI.

## Cleanup

Orchestrators close their task sessions, companions, worktrees and merged branches. When a feature is finished, the leader closes its planning and orchestrator sessions, pulls, and only then starts the next one. Never close sessions that belong to other work.

## Handover

A long leader session gets expensive. After a few finished features (3 is a good default), after a long design discussion, or when the developer asks:

1. Write `<workspace>/leader/M/.run/notes.md`: issue order, done and open issues, what runs now, open PRs and questions, what the developer decided. Short facts and paths, no copied text.
2. Stop the Monitor.
3. Run the `leader` command with `--handover`. The new leader reads the notes and closes the old session.

## Stop

Stop the Monitor, finish or name the running features in the notes file, then close the `M-leader` session. Feature sessions keep running without it, but their mail stays unread.
