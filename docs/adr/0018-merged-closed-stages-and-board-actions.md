# 0018. Record merge as `merged`, add `closed`, and let the board act through flowy-state

Status: Accepted
Date: 2026-12-09
Feature: board-redesign
Supersedes: 0013 (in part: "Merge means `released`" and "the board stays read-only and offline") | Superseded by: 0023 (in part)

## Context
ADR 0013 made `state.json` the source of truth and had `sync` map a merged PR to `released`. Nothing is released at merge: a feature ships when the developer decides, so `released` hides the "merged, not shipped" state the board most needs to show (`docs/stages.md`, `bin/flowy-state:174-185`, `:259-262`). There is also no stage for "we decided not to do this": abandoned work stays `failed` or `todo` forever. ADR 0013 kept the board read-only and offline, so every `gh` read came from per-PR `gh pr view` calls in `sync` (`bin/flowy-state:188-211`), triggered only by hooks and agents; GitHub state lags and a polling board would hit rate limits with one call per PR.

## Decision
We will:
- Add task stage `merged` (PR merged) and set it from `sync`; a feature is `release-ready` when every non-`closed` task is `merged` or `released` (at least one). `released` (task and feature) is set only by the explicit `flowy-state <F> release` command.
- Add stage `closed` (task and feature): "decided not to do". `flowy-state <F> close [--task n] [--reason T] [--delete-branch] [--dry-run]` owns the side effects (`gh pr close`, `gh issue close --reason "not planned"`, reason comment, stopping sessions, optional branch delete off by default) so the board, a skill and a developer get the same behaviour; `--dry-run` prints the exact actions the board shows for confirmation. Any failed `gh` action leaves the stages unchanged; reruns are idempotent. Jira is not touched.
- `sync`, `stall-branch` and auto-derivation never change `closed` items or `released` features, and `sync` never moves a task out of `merged|released|closed`. Only `sync`, `release` and `close` derive the feature stage. `stage released|closed` and `task stage=released|closed` are refused (use the commands). Manual task stages `testing`/`release-ready` no longer count toward a feature's `release-ready` (only merged/released do).
- `close` validates every argument it passes (`pr`/`issue` ints, `branch` a git ref, `-R <github_repo>` on every `gh` call), prints `expect <hash>` with `--dry-run` and refuses a run whose actions changed since (`--expect`). It runs the `gh` actions lock-free, then sets `closed` under the lock unconditionally, then stops sessions (never its own). Writes that change a `closed` task's stage/pr/branch or a `closed` feature's stage are refused, so a coordinator still running cannot reopen it.
- Add `sync --pr-states <file>`: sync reads PR states from one `gh pr list --state all` JSON per repo. The board runs it in a background worker every 10 s for features that are not `released|closed`.
- The board stays a non-writer of plans and task files. It writes state only through `flowy-state` commands (`sync`, `release`, `close`, `answer`, `request`, `orchestrator`) and talks to agents only through `flowy-msg` and `flowy-spawn`.

## Alternatives considered
- Keep merge → `released`, add a manual `shipped` flag - two words for one fact, and every existing reader already treats `released` as "done".
- Board calls `gh pr close`/`gh issue close` itself - a second writer of side effects that skills and tests cannot reuse.
- Board polls `gh pr view` per PR - 1 call per PR per tick; at 10 s and 20 open PRs that is 7200 calls/h, over the 5000/h limit.
- Delete closed features' folders - loses the cost and history record.

## Consequences
- Good: the board shows merged-not-shipped work; abandoned work has an end state; GitHub state is at most ~10 s old while the board runs, at one API call per repo per tick.
- Bad / cost: existing `released` tasks (merged under 0013) stay `released`; `docs/stages.md`, `flowy-state`, the board and tests change together; `close` runs irreversible `gh` actions (mitigated by dry-run + confirmation, branch delete off by default).
- Follow-ups: Jira transitions on close; a `released` hook (e.g. tag or changelog) if wanted.
