# 0026. Give authority only to recorded approvals and enforce role permissions outside the model

Status: Accepted
Date: 2026-12-17
Feature: 190_agent-trust-boundaries
Supersedes: 0019 (in part: the commit scope is read from the approval, not from the live Files table) (narrows ADR 0024) | Superseded by: 0031 (in part)

## Context
flowy feeds text written by other people (tickets, PR comments, linked repos, documents) to sessions that edit code, run Bash, push and reply. The input channels and today's gaps are listed in [trust boundaries](../trust-boundaries.md).
- Most limits are prompt rules. Reviewers and scouts have Bash and are read-only by prompt; raw `git` and `gh` bypass the checks in `flowy-task-step` (ADR 0019, ADR 0021).
- `flowy-spawn` passes `--allowedTools`. Claude Code documents that flag as pre-approval, not as an exclusive list: in auto mode an unlisted call goes to a classifier.
- Claude Code documents that Bash prefix rules are not a security boundary, that a hook that crashes or times out lets the call proceed by default, and that its sandbox covers child processes and subagents. Codex, Agy and OpenAI do not run flowy's hooks.
- `flowy-pr-fixer` pushes before the developer sees the replies. `flowy-pr-post` trusts an `approved` flag in a file that an agent writes.
- Plan approval is the line `status: approved`; it names no plan revision. The commit scope is read from a task plan that the implementer can edit.

## Decision
We will hold the capability to push and reply in a few scripts, and confine agent sessions with the provider's sandbox.

1. **Authority.** We will treat all external text as data. It can be *eligible* to suggest a fix inside the approved scope; it never has *authority* to change the scope. Only administrator-controlled policy and an approval recorded for one exact revision have authority. A summary of external text is still external text.
2. **Eligible authors.** The PR fixer will act without asking only on comments by the PR owner or an account in `review.trusted_authors` (default empty). The PR owner counts only when it is the account the workspace acts as. The text of other comments goes to the developer, not to the fixer, until the developer selects it.
3. **Scope.** The scope is what the developer approved: the ACs and the list of paths per task. The approval stores a copy, and scripts read the copy, never the live plan files. A new file, dependency, command, network host, policy change or authentication change needs a new approval, also when the PR owner asks with `/fix`.
4. **Remote writes.** Only flowy scripts will push or post. They decide from recorded approvals and evidence, not from which agent calls them. The first push needs the plan approval (or the automation record of point 6) and the gate of ADR 0021. A later push by the task's own coordinator, such as a CI fix, is covered by the same approval while the PR is a draft. Every PR-fixer push needs one approval covering the destination, the commit and the replies; a change to any of them voids it. Closing a PR or issue and deleting a branch need an approval of the exact list of actions.
5. **Approvals.** Only the board or `flowy approve`, run by the developer outside agent sessions, will write an approval. The one other authority record is that of an automation run (point 6); it is not an approval. The approving program builds what it shows from Git and the files themselves, not from an agent's summary. `flowy-state answer` is not an approval.
6. **Automation.** For a run started by the poll (ADR 0024) the label is the authority, and only for a draft PR. The poll records the run, and a script stores the planned paths once, before any implementer starts; `ship` reads that record instead of a plan approval. Such a run cannot touch policy files, files that run code, or dependency manifests, and cannot push a PR-fixer round.
7. **Enforcement.** Scripts guard remote writes; the sandbox guards files, network and credentials; hooks and deny rules give early, readable refusals. Prompt labels mark the source of text and are never counted as enforcement.
8. **Unavailable enforcement.** `trust.mode: enforce` will refuse to start a role whose required protection is missing. `trust.mode: report` will start it without the sandbox limits, warn and write an audit record. Remote writes through the scripts fail closed in both modes.

The role matrix, thread rules, audit record, doctor output and fixtures in [trust boundaries](../trust-boundaries.md) are part of this decision.

## Relation to other ADRs
- 0013: `state.json` stays the source of truth for progress. Approvals are kept apart because agents can write `state.json`; it stores only the approval id.
- 0017: board answers work as before for questions. A plan or push approval is a separate record that the board writes.
- 0019 and 0021: scoped commit and the ship gate stay. The commit scope is read from the approval instead of the live task plan.
- 0022: tokens stay inside one `gh` process, and the caller still chooses the repository. Two things change: `flowy gh` is split into a read and a write command, and scripts outside the sandbox take the workspace only from the registered workspaces, not from an argument, `FLOWY_WS` or the checkout.
- 0024: narrowed by point 6. The skipped plan approval stays.

## Assumptions
- The developer's machine, account and the board process are trusted. Agent sessions run as the same OS user, so without a sandbox an approval can be forged; `flowy doctor` says so.
- To verify in the first task of #187, before any guarantee is claimed, because the documentation does not settle it:
  - sandbox settings can be set per session, and can withhold the ssh agent, the keychain, Git credential helpers and the agterm socket;
  - a script can be excluded from the sandbox by its exact path, and a compound command cannot use that exclusion;
  - settings hooks run in `-p` mode, and which input each hook sees when another hook (rtk) rewrites the command;
  - what `codex --approve-for-me` and `agy --sandbox` block.
- If credentials cannot be withheld, the fallback is a push credential that only the scripts hold, or isolated execution.
- #181 binds plan approval to a plan revision, and #182 carries source and producer fields in events. Until #181 lands, the approval record holds the revision. Until #182 lands, the fields travel in the brief.

## Alternatives considered
- Prompt annotations only - cheap and works for every provider, but a model may still follow a buried instruction; kept as labelling, not as protection.
- Provider permissions and hooks only - readable refusals and no new runtime, but prefix rules miss wrappers and scripts, hooks fail open by default, and three of the four providers do not run them; kept as the early layer.
- Isolated execution with centrally enforced capabilities (a container or VM per role and a credential broker) - the strongest, and the same for every provider, but it needs images, toolchains and a service on every developer machine; rejected for now. We take its central idea, capabilities held outside the agent, in scripts.
- Trust all repo collaborators by default - less asking, but a compromised or careless account could steer edits; rejected by the developer.
- Keep pushing before approval - faster rounds, but publishes code steered by comments that nobody checked; rejected by the developer.

## Consequences
- Good: once the assumptions are verified, an injected instruction that fools a model still cannot push, reply, reach an unlisted host or change policy while the sandbox is active.
- Good: one rule set for headless and agterm; a provider without hooks is judged by the same matrix.
- Bad / cost: one more approval per PR-fixer round; teams must list trusted reviewers.
- Bad / cost: builds that download packages need `trust.network` entries; platforms without a sandbox stay in `report`.
- Bad / cost: a reviewer or scout that runs as a subagent has its parent's sandbox; its read-only limit rests on a hook there.
- Bad / cost: local edits by a fooled model inside the approved files are still possible; tests, review and the draft PR remain the protection.
- Follow-ups: the ordered tasks for #187 in [trust boundaries](../trust-boundaries.md#implementation-order-for-187).

## Rollout
1. Verification of the assumptions, then scripts: approval records, the PR-fixer push gate and author filter. They need no provider support and apply to every workspace.
2. Labelling, audit records and the `trust` settings in every workspace.
3. Sandbox, deny rules and hooks in `report` mode. Existing workspaces stay in `report` until the developer changes them; workspaces created after the release start in `enforce` when the sandbox check passes.

## Rollback
Set `trust.mode: report` to stop blocking launches. The push approval has no switch; reverting it means installing the previous release. Approval and audit files are additive, and older releases ignore them.
