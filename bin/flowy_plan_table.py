"""The `## Tasks` table of 1_plan.md and which of its rows are not registered in state.tasks."""
import pathlib
import re

import flowy_scope

ROW_NUM_RE = re.compile(r"\d+[a-z]*")


def parse_plan_table(plan_path):
    """Return ordered list of (task_num_str, summary) from `## Tasks` table in 1_plan.md."""
    plan_path = pathlib.Path(plan_path)
    if not plan_path.exists():
        return []
    body = flowy_scope.section(plan_path.read_text(encoding="utf-8"), "Tasks", exact=True)
    rows = []
    for cells in flowy_scope.table(body):
        if len(cells) >= 2 and ROW_NUM_RE.fullmatch(cells[0]):
            rows.append((cells[0], cells[1]))
    return rows


def unregistered_rows(fdir, state):
    """Row numbers of the plan table that are not keys of state.tasks."""
    registered = state.get("tasks") or {}
    return [num for num, _ in parse_plan_table(pathlib.Path(fdir) / "1_plan.md") if num not in registered]
