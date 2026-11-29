---
task: <n>
env: local | dev | both
priorities: P0 | P0-P1 | P0-P2
db_writes: none | <list, each needs approval in the plan>
---

# Dev testing: task <n> - <title>

For the dev tester. Use the workspace's env profile (api base, DB DSN variable, login); never paste credentials here.

## Preconditions
- Deployed: <commit/tag the env must run; how to check>
- Test data: <disposable entities, named qa-<KEY>-...; how to create them through the API>

## Scenarios
### DT-01 · P0 · both · <title> (AC-1)
- Steps:
  1. <METHOD path, body (JSON), expected status>
- SQL check:
  ```sql
  SELECT ... ;  -- expect ...
  ```
- Expected: <observable result>
- Pass when: <exact condition>

## Cleanup (always run, even after a failure)
1. <API calls or approved SQL to remove/restore test data>
2. <check that nothing is left>

## Not testable here
- <what and why>
