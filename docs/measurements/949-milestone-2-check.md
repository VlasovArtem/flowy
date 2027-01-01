# Milestone 2 check (#949), 2027-01-01, main a4710cd

Run by hand before release 0.19.0. `unknown` means the check could not give an answer.

## Tests
- `tests/run-parallel --all` on a4710cd, local macOS: OK, 238 processes, exit 0, no skips.
- CI on main: green for a4710cd (run 53095400405). The last nightly (3abcdec, run 53080357307): OK=236. Nightly on a4710cd: unknown.
- The nightlies of 12-27, 12-28 and 12-29 are marked success but their logs hold failed tests. The last three have none.
- Failed, then passed on a CI rerun since 12-26 (run ids):
  - `test_flowy_tick` one_call_reaches_done: 52172536548, 52241222011, 52385181596, 52477647796. Closed in #931.
  - `test_flowy_coordinator` coordinator_approval_logged (temp dir not empty): 53048430017, 12-31. **Open, not filed.**
  - `test_flowy_cleanup`: 52523772137 (12-29), 52000465447, 51901682893 (12-26); three different tests.
  - `test_flowy_action` (two tests) 51906930703; `test_flowy_tick` wait and `test_flowy_pr_round` 51886480410 (12-26).
  - No recurrence of the 12-26 to 12-29 ones was seen in the rerun runs; whether they are fixed is unknown.

## Speed
- Slowest file or shard in the nightly: 58.4 s (12-30: 105.1 s). CI budget: 90 s x 1.5 = 135 s.
- Per-file times saved in `test-times-2027-01-01.json`. There is no earlier saved set to compare per file.

## Cost and quality
`flowy-stats --compare`: baseline-2026-12-26 (20 tasks) against 46 tasks of 21 milestone 2 features.

| Metric | Baseline | Milestone 2 |
|---|---|---|
| Cost per task, median / mean | $2.31 / $2.58 | $1.62 / $2.57 |
| Startup tokens, median | 23.7k | 13.2k |
| Invalid RED runs | 56 of 76 | 33 of 75 |
| RED retry cost, total | $11.32 | $2.26 |
| CI failures / failed unit checks | 8 / 15 | 3 / 21 |
| Fix rounds (from state.json) | 9 in 21 tasks | 16 in 46 tasks |
| Accepted critical and major findings | 30 | 242 |
| of them plan reviews / task reviews | 8 / 22 | 87 / 155 |
| per standard-level task | 1.4 | 3.5 |
| Planning share of cost | 23.8% | 41.6% |
| Developer questions per task | 0.55 | 0.62 |

- Recorded cost of the 21 features: about $246 ($118 in tasks, $128 at feature level). Largest: #869 $88, #872 $31, #868 $19.
- Findings rose at the same review level too. Why (weaker code, stricter review, other work): **unknown**.
- Bugs after merge: 0 counted, but weak: no issue created since 12-30 has the `bug` label, though the #924 fix merged.
- Not counted: leader sessions, `gpt-6.3-astra` (unpriced). Overruled small-model answers: no source.

## Docs
- Fixed in this PR: `adopt` and other commands missing from completions; `config`, `automation`, `gh`, `--agterm`, `--path`
  completions; a duplicate `tick:` key in docs/config.md; runtime.md subagent names and revmux outcomes; role table,
  engines, local files and adopt in README; the closed-#872 sentence; the adopt case in stages.md.
- Not checked in full: docs/coordinator.md, docs/trust-boundaries.md, `flowy-cost explain` text, releasing.md against `flowy-release`.

## For #948: CHANGELOG gaps since v0.18.0
- `Unreleased` covers #869, #921 and the coordinator pilot (#731) only.
- Missing: #848, #565, #770, #860 (PR), #161, #162, #868, #880, #156, #448, #163, #877, #872, #878, #924, #932.
- Internal only, may be left out: #864, #881.
- Check for `### Upgrade`: `flowy init` (skills and agents changed), besides `flowy workspace update <name>`.

## Leftovers
- Milestone 2: 23 issues closed; open are #949 (this) and #948.
- #872 was closed without a recorded run of the permission test: away mode is **unproven**.
