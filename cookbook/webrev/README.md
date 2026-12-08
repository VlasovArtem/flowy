# webrev cookbook

## What it adds
Plans and ADR drafts open as a rendered page (annotate-document) where the developer adds notes on any line, sees the orchestrator's open questions and review findings as cards, and approves with a clean submit.

## Requirements
- A directory with `scripts/webrev.py` (executable), found at `FLOWY_ANNOTATE`, `~/.claude/skills/annotate-document` or `~/.claude/skills/webrev`.
- The agterm cookbook active: `flowy runtime` must print `agterm`.

## Setup
Copy the annotate-document recipe from the agterm repo with its three parts together (the script finds `assets/` next to itself):

```
mkdir -p ~/.claude/skills/annotate-document
cp -R ~/git/agterm/cookbook/annotate-document/{SKILL.md,scripts,assets} ~/.claude/skills/annotate-document/
```

Or point `FLOWY_ANNOTATE=<dir>` at another copy.

## How it works
`flowy doc-review` is the extension point: it prints `annotate-document <dir>` when the recipe is found and the runtime is `agterm`, else `claude`. The skills then open the draft in the page, or ask with AskUserQuestion (approve / request changes / I edited the file).

## Limits
- Needs agterm; with `runtime: harness` the approval always goes through AskUserQuestion.
- The directory must contain an executable `scripts/webrev.py`, otherwise flowy falls back to AskUserQuestion without a warning.
