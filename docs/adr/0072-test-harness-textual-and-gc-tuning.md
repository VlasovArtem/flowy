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

Lifetime: the patches are installed and undone per test. The cached rules live as long as the test process, in an LRU of at most 512 entries. Each call returns a new list; a result with rule errors, or a call that raised, is not stored; the `RuleSet` objects are shared and read only.

GC: a cleanup registered before the change restores the previous threshold and calls `gc.unfreeze()`, also when set-up fails part-way.

Private names used: `Stylesheet._parse_rules` and `Stylesheet._variables`. CI installs Textual unpinned, so installing a patch must raise when a name is missing.

Each patch is measured alone, serially, median of 3 runs, on `test_board_actions` and `test_board_screens`, with no other test run active (the load averages were 2.7 to 3.8 from idle sessions, recorded per run). A patch is kept only if it saves at least 3% in one of them; otherwise it is dropped from the code and from this record.

| Variant | actions, median s | screens, median s | Saving, actions | Saving, screens |
|---|---|---|---|---|
| neither (baseline) | 41.8 | 56.8 | - | - |
| CSS cache only | 39.8 | 54.7 | 4.8% | 3.7% |
| GC only | 38.8 | 52.9 | 7.2% | 6.9% |
| both | 37.1 | 49.9 | 11.2% | 12.1% |

The button press effect (`Button._start_active_affect`) was considered and dropped: its saving could not be shown, and without the effect a button no longer ignores a repeated press for 0.2 s, so two rapid clicks could dispatch twice in a test. It is neither patched nor tested.

Tests check that the same CSS parsed under two variable sets resolves differently, that an errored or raising parse is not cached, that the LRU is bounded, that an unhashable key bypasses the cache, and that GC state is restored after a failed set-up. Product code under `tui/` is not changed.

## Alternatives considered
- Reuse one app across tests - tests would share state and depend on order (ADR 0025).
- Move board tests to mocks - loses what they check; that was #681's scope.

## Consequences
- Good: about 11-12% less serial time in the two largest board files, same assertions.
- Bad / cost: depends on a private Textual method.
- Follow-ups: none.
