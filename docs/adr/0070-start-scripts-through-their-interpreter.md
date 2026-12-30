# 0070. Start flowy's scripts through their interpreter, not by path

Status: Accepted
Date: 2026-12-30
Feature: -
Supersedes: - | Superseded by: -

## Context
macOS 26 leaks about 1 KB of kernel memory each time a `#!` script is started by path from the process tree of another script that was started by path. Only a restart frees it. The memory is wired and belongs to no process, so Activity Monitor does not show whose it is; `zprint data.kalloc.1024` counts the buffers. A development Mac (18 GB, macOS 26.7) held 11.5 million of them, 11.2 GB, after 11 days. Flowy's tools are `#!` scripts that call each other, and its test suite starts thousands of them. Measured there: a script that starts a second one leaks 1.4 buffers per run by path and none through `/bin/sh`; three test files (`test_flowy_tick_step`, `test_flowy_task_gate`, `test_flowy_repo_lock`) leaked 267 and 284 buffers per run before this change and none after it.

## Decision
We will start flowy's own scripts as `<interpreter> <path>`.
- Python code uses `script_argv(path)` of `bin/flowy_launch.py`, which reads the interpreter from the `#!` line, so a script keeps its own interpreter and arguments. A file that is not an executable script is started as before. `tests/test_flowy_launch.py` fails when a new call starts a flowy script by path.
- Shell scripts write `bash "$FL/bin/flowy"`.
- `tests/launch_shim.py` does the same for every script that a test starts.

## Alternatives considered
- Wait for a fix in macOS - Apple has not confirmed one; people report that macOS 27 does not leak.
- Name the interpreter at each call - repeats what the `#!` line says, and breaks when a script changes its language.
- Load the scripts as modules instead of starting them - a much larger change; processes isolate failures and timeouts.

## Consequences
- Good: a run of the tests or a flow no longer costs kernel memory in proportion to the scripts it starts.
- Bad / cost: one short file read per start; `ps` shows the interpreter first. The interpreter does not need the script's executable bit, so `script_argv` checks it.
- Not covered: provider adapters (any language, one start per session), the script of an agterm session, and what a user, an agent or a `flowy.yaml` command starts by path. Such a start puts its whole process tree at risk again, so write `python3 tests/run-parallel` in `commands`.
