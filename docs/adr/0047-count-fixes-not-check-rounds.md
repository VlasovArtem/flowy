# 0047. Count fixes, not check rounds, in the tick flow limit

Status: Accepted

## Context
The tick flow stops a task as `failed` (`validation limit`) when `validation >= 3`. `validation` counts check rounds, including each targeted recheck, and the test runs before a fix starts. The third failed round gets no fix, so a task gets 3 checks and 2 fixes. The literal 3 appears in three places and cannot be set (#562, features 492 tasks 2 and 4).

## Decision
- The flow counts fixes for failed checks in `fixes`. A failed check or gate tests `fixes >= max_fixes` and stops `failed` with `validation limit`, otherwise it grows `fixes` and emits the `fix`. The flow therefore always ends on a check: N fixes allow up to N+1 checks.
- Targeted rechecks and the gate belong to their fix. Review fixes are not counted; the review rounds bound the review loop. A CI fix after `ci-failed` is counted like a failures-fix, so an always-red CI ends `failed`.
- `tick.max_fixes` in `flowy.yaml` (integer 1 to 10, default 3) is read when a flow starts and stored in the flow config, with `max_actions` raised by 6 per unit above 3 so the action limit does not cut the fixes short. A continued flow keeps the stored value; `fixes` restarts at 0 with each attempt.
- The same-failure stop (ADR 0045) runs before the limit. The reason text `validation limit` stays; #542 words it.

## Consequences
A default task may use one more fix than before, and the last fix is always checked. A stored flow without `fixes` starts at 0. The key `validation` of the flow state is no longer written or read.
