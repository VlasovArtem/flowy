# Architecture decisions

New ones use the form in `skills/flowy-feature/forms/adr.md`.

| # | Decision | Status | Area |
|---|---|---|---|
| [0001](0001-bounded-plan-review-and-analyze.md) | Bounded plan-review loop and an analyze step before tasks run | Accepted | quality |
| [0002](0002-claude-code-harness-with-cookbooks.md) | flowy is a Claude Code feature harness; agterm, revmux and webrev are optional cookbooks | Accepted | structure |
| [0003](0003-commands-provided-or-discovered.md) | Build, lint and test commands come from the service, not from stack presets | Proposed | structure |
| [0004](0004-waits-inside-prompt-cache-window.md) | Model sessions wait inside the prompt-cache window | Superseded in part by 0027 and 0032 | cost |
| [0005](0005-harness-mode-keeps-cost-split.md) | Harness mode keeps the cost split: the coordinator runs as its own Sonnet session | Superseded in part by 0032 | cost |
| [0006](0006-deterministic-coordinator-steps.md) | Deterministic coordinator steps run as scripts | Superseded in part by 0032 | cost |
| [0007](0007-measure-cost-and-finding-yield.md) | Measure cost and finding yield per stage | Accepted | cost, quality |
| [0008](0008-review-independent-reviewers-and-verifier.md) | Code review: independent reviewers plus a verifier, delta review after fixes | Accepted | cost, quality |
| [0009](0009-spec-lint-before-planning.md) | A cheap spec check before planning | Accepted | quality |
| [0010](0010-templates-earlier-and-more-often.md) | Offer templates earlier and more often | Accepted | cost |
| [0011](0011-short-orchestrator-context.md) | Keep the orchestrator's context short | Superseded in part by 0027 | cost |
| [0012](0012-semver-releases-with-upgrade-steps.md) | Release flowy with SemVer tags, upgrade steps and an update notice | Accepted | structure |
| [0013](0013-state-json-is-the-source-of-truth.md) | state.json is the source of truth; board stages follow facts | Superseded in part by 0018 | structure |
| [0014](0014-update-refresh-only-on-ttys.md) | Run the update refresh only in interactive sessions | Accepted | structure |
| [0015](0015-task-naming.md) | Derive task identifiers, sub-issue titles, and branch names from one task summary | Accepted | structure |
| [0016](0016-ci-on-github-actions.md) | Run CI on GitHub Actions, on Linux, and fail on skipped tests | Accepted | quality |
| [0017](0017-board-inbox-reply-channel.md) | Under agterm, agents ask the developer through the board Inbox | Superseded in part by 0032 | structure |
| [0018](0018-merged-closed-stages-and-board-actions.md) | Record merge as `merged`, add `closed`, and let the board act through flowy-state | Superseded in part by 0023 | structure |
| [0019](0019-commit-only-plan-files.md) | Commit only the paths in the task plan's Files table | Superseded in part by 0026 | quality |
| [0020](0020-signal-new-inbox-items.md) | flowy-state notifies when an Inbox item appears; the board shows the status | Accepted | structure |
| [0021](0021-ship-only-a-fully-validated-tree.md) | Ship only a tree that every required check passed in full | Accepted | quality |
| [0022](0022-workspace-github-credentials.md) | Resolve GitHub CLI credentials for the owning workspace | Accepted | quality |
| [0023](0023-start-tasks-from-board-and-run-ready-tasks-in-parallel.md) | Start tasks from the board and run ready tasks in parallel (start options: see 0028; which stages start and no reset: see 0030) | Superseded in part by 0027 | structure |
| [0024](0024-automation-mode.md) | Run automation as a one-shot poll with an explicit origin marker | Accepted | structure |
| [0025](0025-test-writing-rules.md) | Write tests that run fast, alone and in parallel | Accepted | quality |
| [0026](0026-agent-trust-boundaries-and-role-permissions.md) | Give authority only to recorded approvals and enforce role permissions outside the model | Superseded in part by 0031 | structure |
| [0027](0027-durable-events-and-task-queue-tick.md) | Record agent events in the feature folder and run ready tasks from a one-shot tick | Superseded in part by 0032 | structure |
| [0028](0028-optional-worktree-and-start-options.md) | Optional worktree, start options and a shared start gate | Accepted | structure |
| [0029](0029-feature-branch-and-task-links.md) | Create issues always, verify the task link at ship, and base tasks on a feature branch | Accepted | structure |
| [0030](0030-continue-started-tasks-in-a-new-session.md) | Continue a started task in a new session, never start a second one | Accepted | structure |
| [0031](0031-safe-and-automatic-feature-cleanup.md) | Delete only what the merged PR contains, and let the board clean automatically on opt-in | Accepted | structure |
| [0032](0032-event-driven-task-coordinator.md) | Run each task with a scripted, event-driven coordinator and remove flowy-msg | Superseded in part by 0033 | structure |
| [0033](0033-own-action-processes-and-continue-scripted-tasks.md) | Own action processes through locks, and continue a scripted task from its interrupted actions | Accepted | structure |
| [0034](0034-task-creation-time.md) | Record task creation time at first registration | Accepted | structure |
| [0035](0035-board-tests-wait-on-messages.md) | Board tests wait for pending messages instead of CPU idle | Accepted | quality |
| [0036](0036-exclude-slowest-test-files.md) | Leave the slowest test files out of the default run | Superseded by 0052 | quality |
| [0037](0037-feature-branch-threshold-and-early-feature-pr.md) | Make a feature branch only for three or more tasks, and open its PR at the first task merge | Accepted | structure |
| [0038](0038-tick-actions-in-agterm-sessions-and-polled-answers.md) | Run tick actions in agterm sessions and deliver board answers by state | Superseded by 0082 | structure |
| [0039](0039-stop-when-red-repeats-missing-tests.md) | Stop a tick flow when red repeats the same missing tests | Accepted | structure |
| [0040](0040-schedule-tick-tasks-with-claims.md) | Schedule the tick tasks of a feature with claims in state.json | Superseded by 0082 | structure |
| [0041](0041-run-pr-fix-rounds-in-the-task-flow.md) | Run a PR fix round as a new attempt of the task's flow | Accepted | structure |
| [0042](0042-hand-over-after-plan-approval.md) | Hand over to a fresh planning session after plan approval | Accepted | cost |
| [0043](0043-orchestrator-reads-answers-from-state.md) | The orchestrator of a tick feature reads answers and requests from the state | Superseded in part by 0082 | structure |
| [0044](0044-tick-actions-as-companions-of-a-task-session.md) | Run a tick task's action sessions as companions of one task session | Superseded by 0082 | structure |
| [0045](0045-stop-when-a-check-fails-the-same-after-a-fix.md) | Stop a fix loop when a check fails the same after a fix | Accepted | structure |
| [0046](0046-task-companion-status-view.md) | Show a tick task's status in its companion from the task files | Accepted | structure |
| [0047](0047-count-fixes-not-check-rounds.md) | Count fixes, not check rounds, in the tick flow limit | Accepted | structure |
| [0048](0048-task-page-journal-and-manual-close.md) | Show a step journal in the task page and close the companion only by hand | Accepted | structure |
| [0049](0049-global-settings-and-engine-key.md) | Read settings from a global file and a workspace file, and name the runner setting engine | Accepted | config |
| [0050](0050-stop-on-repeated-passing-red.md) | Stop a scripted task when red reports the same passing tests twice | Accepted | structure |
| [0051](0051-answer-needs-from-the-task-page.md) | Let the task page record the developer's answer through the board's answer path | Accepted | tui |
| [0052](0052-test-suite-limits.md) | Keep every test file under a failing time budget and cap tests created by planning | Accepted | quality |
| [0053](0053-red-judges-shared-runs-and-stops-on-any-repeat.md) | Judge red rows in the run that executes them, and stop on any repeated red reason | Accepted | structure |
| [0054](0054-lean-claude-sessions.md) | Start Claude companions without the user's MCP servers and skills | Accepted | structure |
| [0055](0055-rerun-failed-ci-jobs-once-on-an-unchanged-head.md) | Rerun the failed CI jobs once when a fix left the head unchanged | Accepted | structure |
| [0056](0056-split-integration-tests-across-ci-runners.md) | Run the integration suite as four partitions on separate CI runners | Accepted | quality |
| [0057](0057-run-each-feature-in-one-coordinator.md) | Run each feature in one coordinator process around a pure step function | Accepted | structure |
| [0058](0058-expected-result-per-planned-test.md) | Give each planned test an expected result before the code | Accepted | quality |
| [0059](0059-pause-a-running-task.md) | Pause a running task as a stopped flow that the developer continues | Accepted | structure |
| [0060](0060-visual-harness-dependencies.md) | Compare screens with Pillow and Playwright in a venv of their own | Superseded in part by 0067 | structure |
| [0061](0061-visual-step-and-sign-off.md) | Check screens after the commit and let the developer sign them off in the task flow | Accepted | structure |
| [0062](0062-one-full-integration-run-at-a-time.md) | Run one full integration suite at a time per machine and one worker per core | Accepted | quality |
| [0063](0063-narrow-fix-round-rechecks.md) | Narrow fix-round rechecks to touched and failed test files and run the full suite at the gate | Accepted | quality |
| [0064](0064-continue-a-task-whose-agent-was-dead-at-the-start.md) | Continue a task whose agent was already dead when the start was requested | Accepted | quality |
| [0065](0065-waits-without-limit-and-waiter-records.md) | Wait for board answers without a time limit and record who waits | Accepted | structure |
| [0066](0066-nudge-an-idle-session.md) | Nudge an idle session that does not wait for its answer | Accepted | structure |
| [0067](0067-tile-score-for-screens.md) | Score screens by differing tiles, not by differing pixels | Accepted | quality |
| [0068](0068-planner-and-orchestrator-roles.md) | Name the planning role `planner` and give `orchestrator` the run | Accepted | structure |
| [0069](0069-reviewer-roles.md) | Split the reviewer role into plan reviewer, code reviewer and verifier | Accepted | structure |
| [0070](0070-start-scripts-through-their-interpreter.md) | Start flowy's scripts through their interpreter, not by path | Accepted | structure |
| [0071](0071-workspace-name-and-registry.md) | Read the workspace name from flowy.yaml and register outside workspaces by a pointer file | Accepted | structure |
| [0072](0072-test-harness-textual-and-gc-tuning.md) | Cache Textual stylesheet parsing and relax GC in the board test base class | Accepted | structure |
| [0073](0073-away-mode-grant.md) | Accept AI plan approval only under a developer-started, expiring away grant | Accepted | structure |
| [0074](0074-rule-based-routing-of-plan-approvals.md) | Route plan approvals by fixed rules and log every decision | Accepted | structure |
| [0075](0075-fill-a-missing-reviewer-and-gate-heavy-ships.md) | Report a missing reviewer, fill its lenses once, and gate a heavy ship on it | Accepted | structure |
| [0076](0076-shared-and-local-feature-data.md) | Keep machine values of a feature in state.local.json and resolve the repo at read time | Accepted | structure |
| [0077](0077-portable-paths-in-records.md) | Write paths in shared records as tokens or ~ | Accepted | structure |
| [0078](0078-release-only-a-green-origin-main.md) | Release only a green origin/main commit and publish the GitHub Release | Accepted | structure |
| [0079](0079-wake-the-coordinator-and-the-orchestrator.md) | Start a stopped coordinator from its producers and waiters, and report stopped tasks through wait --any | Accepted | structure |
| [0080](0080-merge-the-base-into-a-conflicting-task-branch.md) | Merge the base into a task branch whose PR conflicts | Accepted | structure |
| [0081](0081-partial-plans-keep-the-parent-open.md) | Partial plans keep the parent issue open | Accepted | structure |
| [0082](0082-coordinator-is-the-default-engine.md) | Make the coordinator the default engine and remove the tick | Accepted | structure |
| [0083](0083-no-resident-model-session-one-short-session-per-need.md) | Run a feature without a resident model; start one short session per stop | Accepted | structure |
| [0084](0084-opt-in-merge-of-task-prs-into-the-feature-branch.md) | Merge task PRs into the feature branch only on opt-in, never into the base branch | Accepted | structure |
| [0085](0085-script-driven-team-leader.md) | Run a milestone with a script-driven leader, not a leader model session | Accepted | structure |
| [0086](0086-leader-merge-and-model-answers.md) | Let the leader script merge into the base branch under the merge grant, and let models answer only allow-listed questions | Accepted | structure |

## Cost levers, by expected effect

| Lever | ADR | Effect | Effort |
|---|---|---|---|
| Waits inside the cache window | 0004 | ~10× cheaper waiting for every model session | done |
| Coordinator off Opus in harness mode | 0005 | whole task at Sonnet instead of Opus rates (about half) | done |
| Short orchestrator context | 0011 | later tasks no longer pay for earlier ones | small |
| Templates more often | 0010 | skips planning, plan review and analysts for routine changes | small |
| Verifier instead of debate, delta rounds | 0008 | fewer review turns; rounds 2-3 review only the fixes | done |
| Scripted coordinator steps | 0006 | fewer coordinator turns; RED check without a model | done |
| Measure per stage, every provider | 0007 | no direct saving; no silent $0 for Codex/OpenAI; tells which stages to cut | medium |

Suggested order: 0011 and 0010 (small), 0007 (so the rest can be measured), then 0005, 0008, 0006. 0002 and 0003 are a direction and decide how 0005 is built.
