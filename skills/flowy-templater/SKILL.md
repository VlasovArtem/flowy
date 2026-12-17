---
name: flowy-templater
description: Owns the implementation templates of a flowy workspace - finds a template that fits a feature spec (match), turns a template plus confirmed parameters into the feature's plan and task files (apply), and writes a new template or improves an existing one from a finished task (save). Use from flowy-feature, or when the user asks to store a task as a template or to list templates.
---

# flowy-templater

Modes: `match <feature-dir>`, `apply <template> <feature-dir>`, `save <task-dir> [--name <n>] [--update <template>]`, `list`.
Templates: `<ws>/templates/*.md`, where `<ws>` is the `FLOWY_WS_DIR` printed by `~/git/flowy/bin/flowy ws` (run it in the repo; templates are per workspace), in the format of [_format.md](_format.md). Read only the frontmatter of each template for `match` and `list` (`sed -n '1,/^---$/p'` after the first line); read a whole template only after a match.

## match
1. Read `<feature-dir>/0_specs.md` (acceptance criteria and scope).
2. Prefilter each template: `~/git/flowy/bin/flowy-judge "Is this change only the kind described by 'when', with none of 'not_when'?" --context <feature-dir>/0_specs.md --true "<the template's when>" --false "<its not_when>"`. `no` → skip that template; `yes` or `unsure` → compare it yourself (below). The judge only removes candidates; a MATCH is always your decision and the user confirms the parameters.
   Compare with each remaining template's `when` and `not_when`. Match only when the change is clearly and only that kind of change; anything extra (new endpoint, behaviour change, other tables, business logic) means `none`.
3. Return: `MATCH <name>` with each parameter's value from the spec, marking the ones the spec does not answer as `ask`, or `NONE <one-line reason>`. On `NONE`, record each template whose prefilter verdict was `yes` or `unsure` as a near miss: `~/git/flowy/bin/flowy-templates miss <template> --feature <feature folder name> --verdict <yes|unsure> --reason "<the NONE reason>"` (it appends to `<ws>/templates/.misses.jsonl`).

## apply
Input: the template name and the confirmed parameters (flowy-feature asked the user).
1. `1_plan.md` from `../flowy-feature/forms/1_plan.md`: approach = "template <name>" + parameters, one task, risk tier and review level from the template frontmatter.
2. `tasks/1/0_plan.md` from `../flowy-feature/forms/task_plan.md`: copy the template's **Steps** and **Tests** with the parameters substituted (derived names written out: snake_case, GoName, camelCase); **Review checklist** goes into the plan's review section; **Pitfalls** into risks. Fill the **Files** table with every file the task creates, changes or deletes, generated ones included (the form's notation).
3. Write the template's expected cost (`cost:` frontmatter) into `1_plan.md` as the budget.

## save
Input: a finished task folder (merged or at least approved PR). Ask the user before writing.
1. Read `0_plan.md`, `log.md`, `review.md`, `cost.md` of the task and the PR diff stat (`~/git/flowy/bin/flowy gh --task-dir <task-dir> pr view <pr-url> --json files`). Pass the saved PR URL when the task records one; the task context selects the workspace credential only and never retargets the PR. When only a number is known, run it in the task's recorded service repo. See [GitHub credentials](~/git/flowy/docs/config.md#github-credentials). Use the `locator` agent for files over 300 lines; do not read big diffs yourself.
2. Generalise: what varies becomes a **Parameter** (with values and default, "ask" when it must be confirmed); what stays is **Steps**; tests become **Tests**; review findings and fixer fixes become **Pitfalls** and **Review checklist** items.
3. Anchor steps on code structure ("after the current last sibling"), never on line numbers.
4. `--update <template>`: only append pitfalls/checklist items and refresh `cost`; show the diff to the user first.
5. `cost` in the frontmatter: running average of the tasks that used the template (`uses` counts them).
6. Show the new template to the user and write it only after approval.
7. The workspace is a git repo. After writing, commit only that file: `git -C <ws> add templates/<name>.md && git -C <ws> commit -m "template <name>: <new|update from <feature>/<task>>" -- templates/<name>.md`.

## list
Run `~/git/flowy/bin/flowy-templates list` (name, when, uses, average cost, near misses) and show its output.
