# 0072. Cache Textual stylesheet parsing and relax GC in the board test base class

Status: Accepted
Date: 2026-12-31
Feature: 881_speed-up-test-suite
Supersedes: - | Superseded by: -

## Context
Board tests are CPU-bound inside one process (test_board_actions: 31.6 of 42 s in process, 5 child processes). Under cProfile, Textual `stylesheet.apply` and repeated CSS parsing for every new app, and about 6,600 GC collections, are a large part. ADR 0035 already patches Textual's idle wait from the test side (tests/textual_idle.py, tests/board_case.py).

## Decision
We will, in `BoardCase` only:
- cache `Stylesheet._parse_rules` results keyed by all its arguments and the stylesheet's theme variables (`_variables`, sorted), because parsing resolves them;
- freeze the objects present at set-up and raise the GC threshold for the test;
- skip the button press effect by patching `Button._start_active_affect` (`active_effect_duration` is set in `Button.__init__`, so a class attribute patch does nothing).

Lifetime: the patches are installed and undone per test. The cached rules live as long as the test process, in an LRU of at most 512 entries. Each call returns a new list; a result with rule errors, or a call that raised, is not stored; the `RuleSet` objects are shared and read only.

GC: a cleanup registered before the change restores the previous threshold and calls `gc.unfreeze()`, also when set-up fails part-way.

Private names used: `Stylesheet._parse_rules`, `Stylesheet._variables`, `Button._start_active_affect`. CI installs Textual unpinned, so installing a patch must raise when a name is missing.

Each patch is measured alone, serially, on `test_board_actions` and `test_board_screens` (median of 3). A patch is kept only if it saves at least 3% in one of them; otherwise it is dropped from the code and from this record.

| Patch | Saving, actions | Saving, screens |
|---|---|---|
| CSS cache | about 3% (41.5 s vs 42.7 s, first run) | about 5% (median 54.8 s vs 57.7 s) |
| GC | about 6% (median 39.9 s vs 42.7 s) | about 4% (median 55.6 s vs 57.7 s) |
| Button effect | not measurable: runs overlapped other sessions (load 3 to 11) | not measurable (61 s, same load); kept as a cheap no-op, to be re-measured on a quiet Mac |

Tests check that the same CSS parsed under two variable sets resolves differently and that a pressed button has no `-active` class. Product code under `tui/` is not changed. Without the effect a button no longer ignores a repeated key press for 0.2 s; no test relies on that.

## Alternatives considered
- Reuse one app across tests - tests would share state and depend on order (ADR 0025).
- Move board tests to mocks - loses what they check; that was #681's scope.

## Consequences
- Good: about 11-14% less serial time in the two largest board files, same assertions.
- Bad / cost: depends on a private Textual method; board tests no longer exercise the 0.2 s button press effect.
- Follow-ups: none.
