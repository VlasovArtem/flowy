# 3. Build, lint and test commands come from the service, not from stack presets

Status: Proposed
Date: 2026-12-04

## Context
`flowy workspace add` guesses commands from per-stack presets in `bin/flowy-setup.py` (Go, Flutter, Node, Python, Rust), such as `golangci-lint run ./...` or `pytest -q`. A preset is only right when the service happens to follow the default, and each new stack means more code in flowy. Services already say how they are built: Makefile/Taskfile/justfile targets, package.json scripts, CI workflows, CLAUDE.md/AGENTS.md. The `explorer` agent already reports "Project commands" with the file each was found in.

## Decision
We will drop the stack presets. `flowy workspace add` fills `commands:` either from flags or the developer's answers, or from discovery: it reads the service's Makefile/Taskfile/justfile targets, package.json scripts, CI workflow steps and CLAUDE.md, proposes each command with the file it came from, and writes only what the developer confirms. Nothing it cannot find is guessed; the key stays empty with a TODO, and `flowy doctor` flags it.

## Alternatives considered
- Keep presets as a fallback - still a guess, and they hide that the service has no documented command.
- Discover at every run - slower and costlier; commands rarely change, and flowy.yaml keeps them reviewable.

## Consequences
- Good: flowy has no knowledge of stacks; commands match what the service and CI actually run.
- Bad / cost: setup asks more, or runs one cheap discovery agent; generate steps (`when` globs) still need the developer.
- Follow-ups: remove `detect_commands`; keep `{pkgs}`/`{name}` placeholders as the only convention.
