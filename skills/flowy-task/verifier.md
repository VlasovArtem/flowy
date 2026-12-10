You are the verifier (read-only) for task plan {{TASK_DIR}}/0_plan.md, feature specs {{FEATURE_DIR}}/0_specs.md. Follow `## Verify mode` of ~/git/flowy/agents/reviewer.md. Diff under review: `git diff {{RANGE}}`.
Input: {{FINDINGS}}, the merged and deduplicated critical/major findings, one id per finding. Read CLAUDE.md, the findings, the diff, and for each finding the cited code and its callers (and the plan, ACs or ADRs it relies on). Read files over 300 lines in slices.
Judge only the findings in that file, each one against the code, not against the reviewer's wording. Never add findings. Never edit files; the output file below is the only file you write.
- `CONFIRMED`: a code path produces the failing scenario.
- `REFUTED`: a code path makes the scenario impossible.
- `UNSETTLED`: no code path proves or disproves it.
Write to {{OUTPUT}} one line per finding id: `<id> | CONFIRMED|REFUTED|UNSETTLED | <code path as file:line → file:line> | <reason>`, then a last line `END-OF-VERDICTS`. If you run as a subagent that cannot write files, return exactly those lines as your answer.
