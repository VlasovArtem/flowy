# 12. Release flowy with SemVer tags, upgrade steps and an update notice

Status: Accepted
Date: 2026-12-07
Feature: versioning
Supersedes: - | Superseded by: -

## Context
flowy is a git checkout linked into `~/.claude` by `install` (`bin/flowy-setup.py` `cmd_init`); an upgrade is `git pull`. There is no version, no tag and no record of what a user must do after pulling (`flowy init` to relink, new `flowy.yaml` keys, `flowy doctor`). Users do not learn that a newer release exists. Claude Code shows a notice when a new release is out; we want the same without running a service.

## Decision
- We will version flowy with SemVer. The `VERSION` file is the source of truth; a release is the annotated git tag `vX.Y.Z` created from it by `bin/flowy-release`. Before 1.0.0 a minor bump may be breaking and its Upgrade list says so; patch never needs a step.
- `CHANGELOG.md` has one section per release, newest first, with a mandatory `### Upgrade` list (the steps after `git pull`, or `none`). A docs test enforces it. `flowy upgrade-notes` prints the steps between two versions; `flowy doctor` prints them once after an upgrade.
- The acknowledged version and the update-check cache live in `~/.config/flowy/state.json` (per user, atomic writes), never in the repo or a workspace.
- The update check is a detached background process running `git ls-remote --tags origin` in the flowy checkout, at most once per 24 h, that writes the result to the cache; the notice is printed from the cache (so it shows on the run after the refresh), only when stdin and stderr are TTYs. Inside the refresh git has a 3 s timeout (process group killed, no prompts), only for the human-facing commands `board`, `doctor`, `list`, `init`, `workspace` (never for `ws`, `runtime` and the others whose stdout skills parse), and not when `CI` is set; any failure is silent and a failed check is retried after 1 h. It prints one stderr line when a strictly newer tag exists. `FLOWY_NO_UPDATE_CHECK=1` or `update_check: false` in `~/.config/flowy/config.json` turns it off.
- ADR 0014 narrows this check to interactive sessions and sets the attempt and retry scheduling behavior.

## Alternatives considered
- Version from `git describe` only - no place for upgrade steps; shallow clones lose tags.
- GitHub Releases API for the check - needs HTTP and rate limits, ties flowy to GitHub; tags work with any git remote.
- `flowy upgrade` that pulls and migrates - can overwrite local work; revisit once migrations exist.
- Notice from a Claude Code SessionStart hook - follow-up; the CLI check reaches doctor and board users first.

## Consequences
- Good: one number to quote in bugs; each release says what to do; users hear about releases without a service.
- Bad / cost: each release needs a hand-written Upgrade list; a network call (bounded) on interactive commands; users who never run `flowy` get no notice.
- Follow-ups: tag `v0.1.0` by hand after the first merge; SessionStart-hook notice; `flowy upgrade` when migrations appear.
